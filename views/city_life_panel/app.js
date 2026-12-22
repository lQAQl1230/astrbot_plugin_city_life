"use strict";
(() => {
  const canvas = document.getElementById("city-map");
  const ctx = canvas.getContext("2d");
  const categories = {
    home: {label: "家", color: "#d96b52", icon: "🏠"},
    metro: {label: "地铁站", color: "#2e6fd8", icon: "M"},
    bus_stop: {label: "公交站", color: "#1a948a", icon: "B"},
    train_station: {label: "火车站", color: "#617d97", icon: "铁"},
    airport: {label: "机场", color: "#786da0", icon: "✈"},
    park: {label: "公园", color: "#3b9a57", icon: "✦"},
    mall: {label: "商圈", color: "#b45491", icon: "◆"},
    food_street: {label: "小吃街", color: "#d97c38", icon: "食"},
    campus: {label: "校园", color: "#4d8fa3", icon: "校"},
    other: {label: "展馆或其它", color: "#64748b", icon: "·"},
  };
  const dailyShopCategories = new Set(["cafe", "coffee", "bookstore", "fruit_tea", "milk_tea", "tea_shop", "snack", "small_shop"]);
  const statusText = {completed: "已完成", active: "进行中", modified: "已调整", cancelled: "已取消", planned: "待开始"};
  const labelFont = "10px -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif";
  const el = (id) => document.getElementById(id);
  const safe = (value, fallback = "暂无信息") => typeof value === "string" && value.trim() ? value : fallback;
  // 同源代理契约：/api/settings、/api/map/auto_import、/api/map/poi、/api/map/poi/delete、
  // /api/plan/generate、/api/plan/reject、/api/backup；直接引擎模式会去掉 /api 前缀。
  let mapData = null;
  let stateData = null;
  let settingsData = null;
  let selectedId = "hajimi";
  let weekRequestVersion = 0;
  const defaultWeekHint = el("week-hint")?.textContent;
  let lastPoints = [];
  let animation = 0;
  let refreshTimer = null;
  let hoveredPoiId = null;
  let selectedPoiId = null;
  let activeBase = "";
  const camera = {zoom: 1, x: 0, y: 0};
  let gesture = null;
  let ownerSchedule = null;
  let economyData = null;
  let careerData = null;
  let careerBusy = false;
  let refreshVersion = 0;
  let connectionVersion = 0;
  let transportData = null;
  let managementVersion = 0;
  let routePreview = "";
  let zoomFrame = 0;
  let routeLabelRect = null;

  let placesBase = null;
  const homePanel = el("tab-home");
  let homeVersion = 0;

  function homeNode(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  }

  function homeName(cid) {
    const name = companionName(cid);
    return cid === "dafeiyu" && name === "大肥鱼" ? "澜" : name;
  }

  function eventList(events) {
    const list = homeNode("ol", "", "home-events");
    for (const event of events) {
      const row = homeNode("li");
      row.append(homeNode("time", event.occurred_at.slice(5, 16).replace("T", " ")), event.summary);
      if (event.event_type === "owner_interaction") row.prepend(homeNode("span", "陪伴", "owner-pill"));
      list.append(row);
    }
    if (!events.length) list.textContent = "还没有留下足迹";
    return list;
  }

  function setAtmosphere(panel, condition) {
    const weather = stateData?.weather || {};
    const sky = condition || weather.condition || weather.description || "";
    const hour = new Date().getHours();
    panel.dataset.sky = /雪|snow/i.test(sky) ? "snow" :
      /雨|rain/i.test(sky) || weather.has_rain ? "rain" :
      /夜|night/i.test(sky) || hour < 6 || hour >= 18 ? "night" : "day";
  }

  function ownerCard(owner, send) {
    const card = homeNode("section", "", "owner-card");
    const title = homeNode("h3", "👑 主人此刻状态");
    title.append(homeNode("span", owner.is_home ? "在家" : "在外", "owner-pill"));
    const source = {manual:"手动设置", chat:"聊天自动观测"}[owner.source] || "默认";
    const time = owner.updated_at ? owner.updated_at.slice(0, 16).replace("T", " ") + " 更新" : "尚未更新";
    const actions = homeNode("div", "", "owner-actions");
    for (const [label, activity, mood] of [
      ["在写代码", "写代码", "专注"], ["在剪视频", "剪视频", "专注"],
      ["出门上课", "上课", "平静"], ["在休息", "休息", "放松"], ["准备睡觉", "准备睡觉", "困倦"]
    ]) {
      const button = homeNode("button", label);
      const home = activity !== "上课";
      button.onclick = () => send("owner/state", {is_home:home, location:home ? "家" : "学校", activity, mood});
      actions.append(button);
    }
    const form = homeNode("form", "", "home-line");
    function field(label, value) {
      const input = homeNode("input");
      input.value = value || "";
      input.placeholder = label;
      input.setAttribute("aria-label", label);
      input.maxLength = 500;
      input.required = true;
      input.pattern = ".*\\S.*";
      form.append(input);
      return input;
    }
    const place = field("所在地点", owner.location);
    const task = field("正在做什么", owner.activity);
    const check = homeNode("input");
    check.type = "checkbox";
    check.checked = owner.is_home;
    const label = homeNode("label", "在家");
    label.prepend(check);
    form.append(label, homeNode("button", "更新状态", "primary"));
    form.onsubmit = event => {
      event.preventDefault();
      const activity = task.value.trim();
      send("owner/state", {location:place.value.trim(), activity, is_home:check.checked,
        mood:activity === owner.activity ? owner.mood : ""});
    };
    card.append(title, homeNode("p", [owner.location || "位置未知", owner.activity || "暂无活动",
      "心情 · " + (owner.mood || "未设置")].join("　/　")), homeNode("small", source + " · " + time), actions, form);
    return card;
  }

  const snapshot = el("snapshot-dialog");
  const retryPhoto = el("snapshot-retry");
  let unreadPhoto = null;
  async function takePhoto(cid) {
    if (!snapshot.open) snapshot.showModal();
    if (retryPhoto.disabled) return;
    const pending = unreadPhoto;
    unreadPhoto = null;
    if (pending?.cid === cid && pending.target === window.cityLifeV2Target()) return;
    retryPhoto.disabled = true;
    retryPhoto.onclick = () => takePhoto(cid);
    const target = window.cityLifeV2Target();
    const status = el("snapshot-status"), reason = el("snapshot-reason"), images = el("snapshot-images");
    el("snapshot-title").textContent = homeName(cid) + " · 今日照";
    images.replaceChildren();
    status.textContent = "拍摄中";
    reason.textContent = "正在准备画面，可先关闭窗口。";
    try {
      const result = await window.cityLifeV2Fetch("/api/v2/today/photo", {
        target, method:"POST", body:JSON.stringify({character_id:cid})
      });
      const labels = {rendered:"已生成", cache_hit:"已有照片", policy_skipped:"策略跳过", render_failed:"生成失败"};
      status.textContent = labels[result.render_status] || result.render_status || "状态未知";
      status.title = result.render_status || "";
      reason.textContent = result.reason || "服务未提供原因";
      function addImage(label, url) {
        const figure = homeNode("figure"), image = homeNode("img");
        image.alt = label;
        image.onerror = () => image.replaceWith(homeNode("p", "图片加载失败，请重试"));
        image.src = url;
        figure.append(homeNode("figcaption", label), image);
        images.append(figure);
      }
      if (result.character_photo_url?.startsWith("/media?"))
        addImage("2D 角色日常照", target.baseUrl + result.character_photo_url);
      if (result.dual_mode && result.real_place_photo_url)
        addImage("真实地点实景图", window.cityLifeV2Url(result.real_place_photo_url, target));
      if (!images.childElementCount) images.textContent = "本次没有可展示的照片";
    } catch (error) {
      status.textContent = "请求失败";
      reason.textContent = error.message;
    } finally {
      retryPhoto.disabled = false;
      if (!snapshot.open) {
        unreadPhoto = {cid, target};
        showToast(homeName(cid) + " · " + status.textContent + "，点击拍照按钮查看");
      }
    }
  }
  el("snapshot").onclick = () => takePhoto(selectedId);

  async function loadHome() {
    const version = ++homeVersion;
    const target = window.cityLifeV2Target();
    if (!target?.serverId) {
      homePanel.textContent = "等待连接本机引擎，请在目标引擎的 /panel/ 打开。";
      return;
    }
    const current = () => version === homeVersion && target === window.cityLifeV2Target();
    try {
      const [hub, wishes, today] = await Promise.all(["home/hub", "wishes", "today"].map(
        path => window.cityLifeV2Fetch("/api/v2/" + path, {target})));
      if (!current()) return;
      renderHome(hub, wishes, today, target, current);
    } catch (error) {
      if (!current()) return;
      const retry = homeNode("button", "重新加载");
      retry.onclick = loadHome;
      homePanel.replaceChildren("小窝加载失败 · " + error.message, retry);
    }
  }

  function renderHome(hub, wishes, today, target, current) {
    const ids = Object.keys(hub.members);
    const zones = Object.values(hub.public_zones);
    const light = hub.light;
    const away = light.waiting_for;
    const inside = ids.filter(cid => hub.members[cid].is_home);
    const names = group => group.map(homeName).join("、") || "无人";
    const status = !light.is_on ? "灯已熄灭" : away.length ? "留灯等人" : "暖灯亮着";
    const header = homeNode("header", "", "home-light" + (light.is_on ? " lit" : ""));
    const overview = homeNode("div");
    overview.append(homeNode("strong", status + (light.turned_on_by ? " · " + homeName(light.turned_on_by) + "开的灯" : "")),
      homeNode("p", "在家 · " + names(inside) + "　 在外 · " + names(away)), homeNode("small", today.weather));
    const refresh = homeNode("button", "刷新小窝");
    refresh.onclick = loadHome;
    header.append(overview, refresh);

    let busy = false;
    async function send(path, data, onResult) {
      if (busy || !current()) return;
      busy = true;
      const buttons = homePanel.querySelectorAll("button");
      buttons.forEach(button => button.disabled = true);
      try {
        const result = await window.cityLifeV2Fetch("/api/v2/" + path, {
          target, method: data ? "POST" : "DELETE", body: data && JSON.stringify(data)
        });
        if (!current()) return;
        if (onResult) onResult(result);
        else await loadHome();
      } catch (error) {
        if (current()) showToast(error.message);
      } finally {
        busy = false;
        buttons.forEach(button => button.disabled = false);
      }
    }

    function removeButton(path, title) {
      const button = homeNode("button", "移除", "home-remove");
      button.type = "button";
      button.onclick = () => { if (confirm("确认移除「" + title + "」？")) send(path); };
      return button;
    }

    function items(card, room) {
      card.append(homeNode("small", room.character_id ? "私人物品" : "新添了啥"));
      if (!room.items.length) card.append(homeNode("span", "还没有放东西", "empty-state"));
      for (const item of room.items) {
        const line = homeNode("div", item.name, "home-line");
        line.append(removeButton("home/items/" + encodeURIComponent(item.id), item.name));
        card.append(line);
      }
      const form = homeNode("form", "", "home-line");
      form.innerHTML = '<input required maxlength="60" placeholder="小物名称" aria-label="小物名称"><button>添加</button>';
      form.onsubmit = event => {
        event.preventDefault();
        const name = form.elements[0].value.trim();
        if (name) send("home/items", {name, zone_id: room.zone_id,
          scope: room.character_id ? "private" : "public", owner_character_id: room.character_id || ""});
      };
      card.append(form);
    }

    function progress(card, label, value, max) {
      card.append(homeNode("p", label));
      const bar = homeNode("progress");
      bar.setAttribute("aria-label", label);
      bar.max = max;
      bar.value = Math.min(value, max);
      card.append(bar);
    }

    const shared = homeNode("div", "", "nest-grid shared");
    for (const zone of zones) {
      const card = homeNode("article");
      card.append(homeNode("h3", zone.name), homeNode("p", zone.members.map(member =>
        homeName(member.character_id) + " · " + (member.activity || "尚未记录活动")).join("，") || "暂时没人"));
      items(card, zone);
      shared.append(card);
    }

    const rooms = homeNode("div", "", "nest-grid rooms");
    const doors = {open: "门开着", ajar: "虚掩", dnd: "勿扰", sleeping: "睡了"};
    for (const room of Object.values(hub.bedrooms)) {
      const card = homeNode("article");
      const title = homeNode("h3", homeName(room.character_id) + "的卧室", "home-line");
      title.append(homeNode("span", doors[room.door_state], "door " + room.door_state));
      card.append(title, homeNode("p", room.corner + " · " + (room.present ? room.activity || "尚未记录活动" : "不在房间")));
      if (room.ongoing_task) progress(card, room.ongoing_task + " · " + room.ongoing_progress + "%", room.ongoing_progress, 100);
      else card.append(homeNode("small", "没有待继续的小事"));
      items(card, room);
      rooms.append(card);
    }

    function picker(label) {
      const select = homeNode("select");
      select.setAttribute("aria-label", label);
      ids.forEach(cid => select.add(new Option(homeName(cid), cid)));
      return select;
    }
    const plans = homeNode("div", "", "nest-grid plans");
    const goals = homeNode("article");
    goals.append(homeNode("h3", "心愿目标"));
    for (const wish of wishes) {
      const line = homeNode("div", homeName(wish.character_id) + " · " + wish.narrative, "home-line");
      line.append(removeButton("wishes/" + encodeURIComponent(wish.id), wish.title));
      goals.append(line);
      if (wish.target_amount) progress(goals, "¥" + wish.progress + " / " + wish.target_amount, wish.progress, wish.target_amount);
    }
    const wishForm = homeNode("form", "", "home-line");
    wishForm.innerHTML = '<input required maxlength="80" aria-label="心愿" placeholder="想攒钱做什么"><input type="number" min="0" step="0.01" placeholder="目标金额" aria-label="目标金额"><button>新增心愿</button>';
    const owner = picker("谁的心愿");
    wishForm.prepend(owner);
    wishForm.onsubmit = event => {
      event.preventDefault();
      const title = wishForm.elements[1].value.trim();
      if (title) send("wishes", {character_id: owner.value, title, target_amount: Number(wishForm.elements[2].value)});
    };
    goals.append(wishForm);

    const route = homeNode("article");
    const who = picker("归家伙伴");
    who.value = away[0] || ids[0];
    const generate = homeNode("button", "生成顺路建议");
    const stops = homeNode("p");
    const arrival = homeNode("form", "", "home-line");
    arrival.innerHTML = '<input maxlength="60" placeholder="带回的小物（选填）" aria-label="带回的小物"><select aria-label="放到哪里"></select><button>记录归家与带回小物</button>';
    const destination = arrival.querySelector("select");
    zones.forEach(zone => destination.add(new Option(zone.name, zone.zone_id)));
    destination.add(new Option("自己卧室", "private"));
    destination.value = "kitchen";
    who.onchange = () => { stops.textContent = ""; arrival.querySelector("input").value = ""; };
    generate.onclick = () => send("routes/homebound", {character_id: who.value}, result => {
      if (who.value === result.character_id) stops.textContent = result.stops.map(stop =>
        stop.name + (stop.hypothetical ? "（假设）" : "") + " · " + stop.suggested_item).concat(result.destination.name).join(" → ");
    });
    arrival.onsubmit = event => {
      event.preventDefault();
      send("home/homecoming", {character_id: who.value, brought_item: arrival.elements[0].value.trim() || null,
        item_zone: destination.value === "private" ? "bedroom:" + who.value : destination.value});
    };
    const controls = homeNode("div", "", "home-line");
    controls.append(who, generate);
    route.append(homeNode("h3", "今晚回家顺路"), controls, stops, homeNode("small", "建议不会购买物品，记录归家也不会扣钱。"), arrival);
    plans.append(goals, route);

    const v240Post = async (path, body) => {
      const base = (placesBase || "").replace(/\/$/, "");
      const res = await fetch(`${base}${path}`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) throw new Error(data.error || `HTTP ${res.status}`);
      await loadHome();
    };

    const lifestyleGrid = homeNode("div", "", "nest-grid plans");
    const furnCard = homeNode("article");
    furnCard.append(homeNode("h3", "🛋️ 小屋功能家具"));
    const furnZones = hub?.furniture?.zones || {};
    const furnCatalog = (Array.isArray(hub?.furniture?.catalog) ? hub.furniture.catalog : []).filter(item => item && item.item_id);
    const zoneLabel = (zid) => hub?.public_zones?.[zid]?.name || (zid.startsWith("bedroom:") ? homeName(zid.slice(8)) + "的卧室" : zid);
    let furnCount = 0;
    for (const [zid, list] of Object.entries(furnZones)) {
      const placed = (Array.isArray(list) ? list : []).filter(f => f && Boolean(f.placed));
      if (!placed.length) continue;
      furnCount += placed.length;
      furnCard.append(homeNode("p", `${zoneLabel(zid)}：${placed.map(f => `${f.icon || "🛋️"}${f.name || ""}`).join("、")}`));
    }
    if (!furnCount) furnCard.append(homeNode("span", "还没有摆放功能家具", "empty-state"));
    if (furnCatalog.length) {
      const fForm = homeNode("form", "", "home-line");
      const zSel = homeNode("select");
      Object.keys(hub?.public_zones || {}).forEach(z => zSel.add(new Option(zoneLabel(z), z)));
      ids.forEach(cid => zSel.add(new Option(homeName(cid) + "的卧室", "bedroom:" + cid)));
      const iSel = homeNode("select");
      furnCatalog.forEach(item => iSel.add(new Option(`${item.icon || ""} ${item.name || item.item_id}（${item.function_desc || "功能家具"}）`, item.item_id)));
      const fBtn = homeNode("button", "添置/摆放");
      fForm.append(zSel, iSel, fBtn);
      fForm.onsubmit = async (ev) => {
        ev.preventDefault();
        try {
          await v240Post("/v240/home/furniture", {action: "place", zone_id: zSel.value, item_id: iSel.value});
          showToast("家具已摆进小屋");
        } catch (e) { showToast("摆放家具失败：" + e.message); }
      };
      furnCard.append(fForm);
    }

    const wardCard = homeNode("article");
    wardCard.append(homeNode("h3", "👗 今日穿搭与衣柜（联动出图）"));
    const wardMembers = hub?.wardrobes?.members || {};
    const outfitCatalog = (Array.isArray(hub?.wardrobes?.outfit_catalog) ? hub.wardrobes.outfit_catalog : []).filter(o => o && (o.outfit_id || o.item_id));
    for (const cid of ids) {
      const w = wardMembers[cid];
      if (!w) continue;
      const ootd = w.ootd || {};
      const rawAcc = ootd.accessories;
      const accList = Array.isArray(rawAcc) ? rawAcc : (rawAcc && typeof rawAcc === "object" ? Object.values(rawAcc) : []);
      const accNames = accList.map(a => a?.name).filter(Boolean);
      const ootdName = ootd.outfit_name || ootd.outfit?.name || "默认穿搭";
      const row = homeNode("div", "", "home-line");
      row.append(homeNode("span", `${homeName(cid)}：${ootdName}${accNames.length ? " + " + accNames.join(" / ") : ""}`));
      const ownedOutfits = (Array.isArray(w.outfits) ? w.outfits : []).filter(o => o && (o.outfit_id || o.item_id));
      if (ownedOutfits.length) {
        const oSel = homeNode("select");
        ownedOutfits.forEach(o => {
          const oid = o.outfit_id || o.item_id;
          const opt = new Option(o.name || oid, oid);
          if (oid === ootd.outfit_id) opt.selected = true;
          oSel.add(opt);
        });
        oSel.onchange = async () => {
          try {
            await v240Post("/v240/wardrobe/ootd", {character_id: cid, outfit_id: oSel.value});
            showToast(`已为${homeName(cid)}换装，下次出图自动生效`);
          } catch (e) { showToast("换装失败：" + e.message); }
        };
        row.append(oSel);
      }
      wardCard.append(row);
    }
    if (outfitCatalog.length && ids.length) {
      const buyForm = homeNode("form", "", "home-line");
      const cSel = picker("送衣对象");
      const oCatalogSel = homeNode("select");
      outfitCatalog.forEach(o => {
        const oid = o.outfit_id || o.item_id;
        oCatalogSel.add(new Option(`${o.name || oid}（${o.category || o.occasion || "日常"}）`, oid));
      });
      buyForm.append(cSel, oCatalogSel, homeNode("button", "添置新衣"));
      buyForm.onsubmit = async (ev) => {
        ev.preventDefault();
        try {
          await v240Post("/v240/wardrobe/acquire", {character_id: cSel.value, item_id: oCatalogSel.value, item_kind: "outfit"});
          showToast("新衣已放进衣柜");
        } catch (e) { showToast("添置新衣失败：" + e.message); }
      };
      wardCard.append(buyForm);
    }
    lifestyleGrid.append(furnCard, wardCard);

    setAtmosphere(homePanel, today.weather);
    homePanel.replaceChildren(ownerCard(hub.owner || {is_home:true}, send), header, homeNode("h2", "公共区域"), shared, homeNode("h2", "私人卧室"), rooms,
      homeNode("h2", "小屋家具与衣柜"), lifestyleGrid, plans, homeNode("h2", "小窝近况"), eventList(hub.timeline));
  }

  let placesVersion = 0;
  const environment = document.createElement("div");
  environment.className = "environment-status";
  environment.setAttribute("role", "status");
  document.querySelector(".window-tools").after(environment);
  const placesSection = document.createElement("section");
  placesSection.className = "real-world settings-card";
  placesSection.setAttribute("aria-label", "真实世界地点");
  placesSection.innerHTML = `<div class="section-heading"><h2>真实世界</h2><button type="button" id="places-refresh">刷新地点</button></div>
    <form id="place-create" class="place-form">
      <label>地点名称<input name="name" required maxlength="120"></label>
      <label>类型<select name="kind"><option value="resident">常居</option><option value="temp">临时</option></select></label>
      <label>纬度（选填）<input name="lat" type="number" min="-90" max="90" step="any"></label>
      <label>经度（选填）<input name="lon" type="number" min="-180" max="180" step="any"></label>
      <button type="submit" class="primary">新增地点</button>
    </form><p id="places-message" role="status" aria-live="polite"></p><div id="places-list" class="places-grid"></div>`;
  el("tab-places").append(placesSection);
  el("place-create").before(el("rw-map"));
  const world = window.createRealWorldMap(loadPlaces, runPlaceAction);
  let placesRequest = 0;

  async function connectPlaces(base, force = false) {
    if (placesBase === base && !force) return;
    if (placesBase !== base) el("place-create").reset();
    placesBase = base;
    world.reset();
    const version = ++placesVersion;
    el("places-list").replaceChildren();
    environment.textContent = "正在检查地点服务";
    try {
      const health = await window.cityLifeV2Lock(base);
      if (version !== placesVersion) return;
      if (!el("tab-digital").hidden || !el("tab-settings").hidden) syncPhone();
      const notices = [];
      if (health.degraded) notices.push(health.degradation_reason || "引擎已降级");
      if (health.port !== health.requested_port) notices.push(`端口已调整为 ${health.port}`);
      if (!health.comfyui?.enabled) notices.push("ComfyUI 生图未开启");
      else if (!["ready", "connected"].includes(health.comfyui.connectivity)) notices.push("ComfyUI 就绪状态未确认");
      environment.classList.toggle("is-ready", !notices.length);
      environment.textContent = `${notices.length ? "" : "● "}引擎 ${health.engine_mode} · ${notices.join(" · ") || "环境正常"}`;
      if (!homePanel.hidden) loadHome();
      await loadPlaces(version);
    } catch (error) {
      if (version !== placesVersion) return;
      environment.classList.remove("is-ready");
      environment.textContent = `地点服务不可用 · ${error.message}`;
      el("places-message").textContent = error.message;
    }
  }

  async function loadPlaces(version = placesVersion) {
    const request = ++placesRequest;
    const target = window.cityLifeV2Target();
    const [places, config] = await Promise.all([
      window.cityLifeV2Fetch("/api/v2/places", {target}),
      window.cityLifeV2Fetch("/api/v2/map/client-config", {target}).catch(() => null),
    ]);
    if (request !== placesRequest || version !== placesVersion) return;
    const cards = await Promise.all(places.map(async (place) => {
      const path = `/api/v2/places/${encodeURIComponent(place.id)}`;
      const card = document.createElement("article");
      card.className = "place-card";
      const heading = document.createElement("h3");
      heading.textContent = place.name;
      const kind = document.createElement("span");
      kind.className = "place-kind";
      kind.textContent = place.kind === "resident" ? "常居" : "临时";
      heading.append(kind);
      const coordinates = document.createElement("p");
      coordinates.textContent = [place.lat != null ? `纬度 ${place.lat}` : "", place.lon != null ? `经度 ${place.lon}` : ""].filter(Boolean).join(" · ") || "未设置经纬度";
      const photos = document.createElement("div");
      photos.className = "place-photos";
      let photoId = "";
      try {
        const items = await window.cityLifeV2Fetch(`${path}/photos`, {target});
        photoId = items[0]?.id || "";
        for (const photo of items) {
          const image = document.createElement("img");
          image.src = window.cityLifeV2Url(`${path}/photos/${encodeURIComponent(photo.id)}`, target);
          image.alt = `${place.name}实景参考图`;
          image.loading = "lazy";
          const removePhoto = document.createElement("button");
          removePhoto.type = "button";
          removePhoto.textContent = "删除照片";
          removePhoto.onclick = () => {
            if (confirm("删除这张参考图？")) runPlaceAction(removePhoto, target, () =>
              window.cityLifeV2Fetch(`${path}/photos/${encodeURIComponent(photo.id)}`, {method: "DELETE", target}));
          };
          photos.append(image, removePhoto);
        }
      } catch (error) {
        photos.textContent = `照片加载失败 · ${error.message}`;
      }
      const label = document.createElement("label");
      label.textContent = "上传实景参考图（JPEG / PNG / WebP，最大 10 MB）";
      const upload = document.createElement("input");
      upload.type = "file";
      upload.accept = "image/jpeg,image/png,image/webp";
      label.append(upload);
      upload.addEventListener("change", () => runPlaceAction(upload, target, async () => {
        const file = upload.files[0];
        if (!file) return;
        if (file.size > 10 * 1024 * 1024 || !["image/jpeg", "image/png", "image/webp"].includes(file.type)) throw new Error("请选择 10 MB 以内的 JPEG、PNG 或 WebP 图片");
        const encoded = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = () => reject(new Error("图片读取失败"));
          reader.readAsDataURL(file);
        });
        await window.cityLifeV2Fetch(`${path}/photos`, {method: "POST", target, body: JSON.stringify({base64: encoded})});
      }));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "删除地点";
      remove.addEventListener("click", () => {
        if (confirm(`删除“${place.name}”及其全部参考图？`)) runPlaceAction(remove, target, () => window.cityLifeV2Fetch(path, {method: "DELETE", target}));
      });
      const prompt = homeNode("p", place.scene_prompt || "还没有场景词", "scene-preview");
      const refreshScene = homeNode("button", "刷新场景词");
      refreshScene.onclick = () => runPlaceAction(refreshScene, target, () =>
        window.cityLifeV2Fetch(path + "/scene-prompt", {method: "POST", target,
          body: JSON.stringify({ref_photo_id: photoId})}));
      const history = homeNode("div");
      history.append(homeNode("strong", "清醒时间线"));
      try {
        const events = await window.cityLifeV2Fetch(path + "/timeline?limit=3", {target});
        history.append(eventList(events));
      } catch (error) {
        history.append(homeNode("p", error.message));
      }
      card.append(heading, coordinates, photos, label, prompt, refreshScene, history, remove);
      world.addStreetActions(place, coordinates, path, target);
      return card;
    }));
    if (request !== placesRequest || version !== placesVersion || target !== window.cityLifeV2Target()) return;
    el("places-list").replaceChildren(...cards);
    world.update(config, places, cards, target);
    el("places-message").textContent = places.length ? "" : "还没有地点，添加一个常去的地方吧。";
  }

  async function runPlaceAction(control, target, action) {
    control.disabled = true;
    const version = placesVersion;
    try {
      if (!target?.serverId || target !== window.cityLifeV2Target()) throw new Error("连接已切换，请刷新地点");
      await action();
      if (version !== placesVersion) return;
      el("places-message").textContent = "已保存";
      await loadPlaces(version);
    } catch (error) {
      if (version === placesVersion) el("places-message").textContent = error.message;
    } finally {
      control.disabled = false;
    }
  }

  el("places-refresh").addEventListener("click", () => connectPlaces(activeBase || candidateBases()[0], true));
  el("place-create").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const payload = {name: fields.get("name").trim(), kind: fields.get("kind")};
    for (const key of ["lat", "lon"]) payload[key] = fields.get(key).trim() === "" ? null : Number(fields.get(key));
    if ((payload.lat === null) !== (payload.lon === null)) {
      el("places-message").textContent = "经纬度请同时填写或同时留空";
      return;
    }
    const target = window.cityLifeV2Target();
    runPlaceAction(form.querySelector("button"), target, async () => {
      await window.cityLifeV2Fetch("/api/v2/places", {method: "POST", target, body: JSON.stringify(payload)});
      if (target === window.cityLifeV2Target()) form.reset();
    });
  });


  // 缩放锚点始终使用屏幕坐标，保证鼠标指向的街角不会漂移。
  function zoomAt(zoom, x, y) {
    const p = projection();
    const worldX = (x - p.x) / p.s, worldY = (y - p.y) / p.s;
    camera.zoom = Math.max(.65, Math.min(4.5, zoom));
    const next = projection();
    camera.x += x - (next.x + worldX * next.s);
    camera.y += y - (next.y + worldY * next.s);
    el("map-tip").hidden = true;
    draw();
  }

  function animateZoom(target, x, y) {
    cancelAnimationFrame(zoomFrame);
    animateZoom.target = Math.max(.65, Math.min(4.5, target));
    const start = camera.zoom, end = animateZoom.target, at = performance.now();
    const step = (now) => {
      const t = Math.min(1, (now - at) / 160);
      zoomAt(start + (end - start) * (1 - (1 - t) ** 3), x, y);
      if (t < 1) zoomFrame = requestAnimationFrame(step);
      else animateZoom.target = null;
    };
    zoomFrame = requestAnimationFrame(step);
  }

  function resolveMapPoi(id, name, pois = [...rawPois(), ...dailyShops()]) {
    const exact = (id && pois.find((item) => item.poi_id === id || item.shop_id === id))
      || (name && pois.find((item) => item.name === name))
      || (id === "home" && pois.find((item) => item.is_home || item.category === "home"));
    if (exact) return exact;
    if (typeof id === "string" && id.startsWith("workplace:")) {
      return pois.find((item) => item.category === "workplace" || item.category === "office")
        || pois.find((item) => /办公|写字楼|公司/.test(item.name || ""))
        || pois.find((item) => item.category === "mall" || item.category === "other")
        || pois.find((item) => item.is_home || item.category === "home")
        || pois[0]
        || null;
    }
    return null;
  }

  function drawRoute(p, detailed) {
    const route = stateData?.route;
    if (!detailed || !el("show-route").checked || !route) return;
    const pois = [...rawPois(), ...dailyShops()];
    const a = resolveMapPoi(route.from_poi_id, "", pois);
    const b = resolveMapPoi(route.to_poi_id, "", pois);
    if (!a || !b) return;
    const transport = transportData?.find((t) => t.id === (routePreview || route.transport_id));
    if (transport && (!transport.enabled || (stateData?.weather?.has_rain && !transport.rain_available))) return;
    const first = pointFor(a, p), last = pointFor(b, p);
    const distance = Math.hypot(a.norm_x - b.norm_x, a.norm_y - b.norm_y) / 1000 * (mapData?.city_map?.map_width_km || 7);
    if (transport?.id === "walk" && distance > Number(transport.max_walk_km)) return;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(first.x, first.y);
    ctx.lineTo(last.x, last.y);
    const isWalk = (routePreview || route.transport_id) === "walk";
    ctx.lineCap = "round";
    ctx.setLineDash(isWalk ? [5, 7] : []);
    ctx.strokeStyle = "#1557c0";
    ctx.lineWidth = isWalk ? 4.5 : 6;
    ctx.stroke();
    ctx.strokeStyle = "#4d94ff";
    ctx.lineWidth = isWalk ? 2.5 : 3.6;
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();
    const label = transport?.name || route.transport_name || "🚇 地铁";
    const minutes = routePreview && transport ? Math.max(1, Math.round(distance / Number(transport.speed_kmh) * 60)) : route.minutes;
    const cost = routePreview && transport ? transport.cost : route.cost;
    const text = `${label} · ${minutes ?? "—"}分钟 · ¥${cost ?? 0}`;
    ctx.font = labelFont;
    const width = ctx.measureText(text).width + 14;
    const rect = {x: (first.x + last.x) / 2 - width / 2, y: (first.y + last.y) / 2 - 30, width, height: 24};
    routeLabelRect = rect;
    drawLabel({point: first, rect, text, leader: false}, {background: "#eef4ff", color: "#1b4b9c", borderColor: "#9cc0f8"});
  }

  // 表单使用 DOM 属性与 textContent，用户输入不会变成 HTML。
  function field(row, label, value, change, type = "text") {
    const wrapper = document.createElement("label");
    wrapper.textContent = label;
    const input = document.createElement("input");
    input.type = type;
    if (type === "checkbox") { wrapper.className = "check-row"; input.checked = Boolean(value); }
    else input.value = value ?? "";
    if (type === "number") { input.min = "0"; input.step = "0.1"; }
    input.addEventListener("input", () => change(type === "checkbox" ? input.checked : type === "number" ? Number(input.value) : input.value));
    wrapper.append(input); row.append(wrapper); return input;
  }

  function choice(row, label, value, options, change) {
    const wrapper = document.createElement("label"); wrapper.textContent = label;
    const select = document.createElement("select");
    for (const [key, name] of options) select.add(new Option(name, key));
    select.value = value;
    select.addEventListener("change", () => change(select.value));
    wrapper.append(select); row.append(wrapper); return select;
  }

  function removeButton(row, action) {
    const button = Object.assign(document.createElement("button"), {type: "button", textContent: "删除", className: "danger"});
    button.addEventListener("click", action); row.append(button);
  }

  function renderSchedule() {
    const list = el("owner-rows"); list.replaceChildren();
    if (!ownerSchedule) return;
    const rows = ownerSchedule[el("schedule-kind").value] || [];
    rows.forEach((block, index) => {
      const row = Object.assign(document.createElement("div"), {className: "schedule-editor"});
      field(row, "开始", block.start, (v) => { block.start = v; }, "time");
      const endInput = field(row, "结束", block.end === "24:00" ? "23:59" : block.end, (v) => { block.end = v; }, "time");
      endInput.disabled = block.end === "24:00";
      field(row, "到午夜 24:00", block.end === "24:00", (v) => { block.end = v ? "24:00" : endInput.value; endInput.disabled = v; }, "checkbox");
      choice(row, "状态", block.status, [["work", "工作学习"], ["free", "空闲"], ["rest", "休息"]], (v) => { block.status = v; });
      choice(row, "关联地点", block.poi_id || "", [["", "不指定地点"], ...mainPois().map((poi) => [poi.poi_id, poi.name])], (v) => { block.poi_id = v; });
      removeButton(row, () => { rows.splice(index, 1); renderSchedule(); });
      list.append(row);
    });
  }

  function renderEconomy() {
    renderWalletBalance();
    el("daily-allowance").value = economyData?.daily_allowance ?? "";
    const ledger = el("wallet-ledger"); ledger.replaceChildren();
    for (const entry of (economyData?.transactions || []).slice(0, 12)) ledger.append(Object.assign(document.createElement("li"), {textContent: `${entry.at || ""} · ${entry.note || "收支"} · ${Number(entry.amount) > 0 ? "+" : ""}¥${Number(entry.amount).toFixed(2)}`}));
    const gifts = el("gift-list"); gifts.replaceChildren();
    for (const gift of economyData?.gifts || []) {
      const row = Object.assign(document.createElement("div"), {className: "gift-row"});
      row.append(Object.assign(document.createElement("span"), {textContent: gift.name}));
      const button = Object.assign(document.createElement("button"), {type: "button", textContent: gift.delivered ? "已送出" : "标记送出", disabled: Boolean(gift.delivered)});
      button.addEventListener("click", () => saveManagement("economy", "/gifts/deliver", {character_id: selectedId, gift_id: gift.gift_id}));
      row.append(button); gifts.append(row);
    }
    if (economyData && !economyData.gifts?.length) gifts.textContent = "背包暂时没有礼物";
  }

  function normaliseSchedule(rawSchedule, todayDate = "") {
    if (!rawSchedule || typeof rawSchedule !== "object") return null;
    const statusMap = {busy: "work", free: "free", sleep: "rest"};
    const normSlot = (slot) => {
      if (!slot || typeof slot !== "object") return null;
      const start = String(slot.start ?? slot.start_hhmm ?? "00:00");
      const rawEnd = String(slot.end ?? slot.end_hhmm ?? "24:00");
      const end = rawEnd === "00:00" && start > "00:00" ? "24:00" : rawEnd;
      const rawState = String(slot.status ?? slot.state ?? "free");
      return {start, end, status: statusMap[rawState] || (["work", "free", "rest"].includes(rawState) ? rawState : "free"), poi_id: String(slot.poi_id || ""), note: String(slot.note || "")};
    };
    const overrides = rawSchedule.overrides || {};
    const todayKey = todayDate || new Date().toISOString().slice(0, 10);
    const todayRaw = Array.isArray(rawSchedule.today) ? rawSchedule.today : (overrides[todayKey] || []);
    return {
      weekday: (rawSchedule.weekday || []).map(normSlot).filter(Boolean),
      weekend: (rawSchedule.weekend || []).map(normSlot).filter(Boolean),
      today: todayRaw.map(normSlot).filter(Boolean),
      city_name: String(rawSchedule.city_name || ""),
    };
  }

  const money = (value) => `¥${Number(value).toFixed(2)}`;
  const percent = (value) => `${(Number(value) * 100).toFixed(2)}%`;
  const travelModes = {train: "火车", flight: "飞机"};
  const travelStages = {
    traveling: ["去程在途", "抵达", "arrival_at"],
    visiting: ["目的地停留", "返程出发", "return_at"],
    returning: ["返程在途", "行程结束", "completed_at"],
    completed: ["已结束"],
  };
  const weeklyDecisions = {stay: "继续当前岗位", switch: "更换岗位", focus_dream: "专注梦想"};
  const workButtons = [
    "save-job", "run-gig", "settle-week", "switch-dream", "practice-dream",
    "attempt-dream", "imagine-job", "apply-job", "imagine-dream", "save-custom-dream",
  ];
  const careerButtons = [
    ...workButtons, "bank-borrow", "bank-repay", "start-travel", "resolve-world-dest", "imagine-travel",
    "trigger-unexpected-event",
  ].map(el);
  let resolvedDestination = null;
  let travelQueryVersion = 0;
  const worldQuery = () => el("travel-world-query").value.trim();
  const companionInputs = [...document.querySelectorAll(".travel-companion")];
  const selectedCompanions = () => companionInputs
    .filter((input) => input.checked && input.value !== selectedId)
    .map((input) => input.value);

  function renderWalletBalance(balance = careerData?.wallet?.balance ?? economyData?.balance) {
    el("wallet-balance").textContent = balance == null ? "—" : money(balance);
    el("wallet-balance").classList.toggle("is-negative", Number(balance) < 0);
  }

  function renderMeta(list, rows) {
    list.replaceChildren(...rows.map(([label, value]) => {
      const item = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = label;
      detail.textContent = value;
      item.append(term, detail);
      return item;
    }));
  }

  function fillSelect(select, entries, preferred = select.value) {
    select.replaceChildren(...entries.map(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      return option;
    }));
    if (entries.some(([value]) => value === preferred)) select.value = preferred;
  }

  function travelDestination() {
    return worldQuery() ? resolvedDestination : careerData?.travel?.destinations?.[el("travel-dest").value];
  }

  function renderTravelModes(preferred = el("travel-mode").value) {
    el("travel-dest").disabled = Boolean(worldQuery());
    const destination = travelDestination();
    fillSelect(el("travel-mode"), Object.keys(destination?.routes ?? {})
      .map((mode) => [mode, travelModes[mode] ?? mode]), preferred);
    renderTravelPreview();
  }

  function renderTravelPreview() {
    const mode = el("travel-mode").value;
    const destination = travelDestination();
    const route = destination?.routes?.[mode];
    const count = 1 + selectedCompanions().length;
    const details = worldQuery() && destination
      ? `${destination.name} · ${destination.country || "国家未知"}（${destination.is_domestic ? "国内" : "海外"}） · 直线约 ${Math.round(destination.distance_km)} km。实况天气：${destination.weather_is_live ? destination.weather : "暂不可用"}。`
      : "";
    const transitHours = route?.transit_hours ?? Math.round((route?.real_hours ?? 0) / 3 * 100) / 100;
    el("travel-preview").textContent = details + (route
      ? `每人往返 ${money(route.cost * 2)} · ${count} 人合计 ${money(route.cost * 2 * count)}。` +
        `单程现实 ${route.real_hours} 小时，按 1/3 压缩为 ${transitHours} 小时。`
      : worldQuery() && !destination ? "请先查询天气与路程" : "暂无可用线路");
    el("resolve-world-dest").disabled = !careerData || careerBusy || !worldQuery();
    el("imagine-travel").disabled = !careerData || careerBusy;
    el("start-travel").disabled = !careerData || !route || careerBusy || Boolean(careerData.travel?.active_trip);
  }

  function updateTripCountdown() {
    const countdown = el("travel-countdown");
    if (!countdown) return;
    const seconds = Math.max(0, Math.ceil((Number(countdown.dataset.until) - Date.now()) / 1000));
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor(seconds % 3600 / 60);
    countdown.textContent = seconds > 0 ? `${hours} 小时 ${minutes} 分 ${seconds % 60} 秒` : "等待行程状态更新";
  }

  function renderTrip(travel) {
    const box = el("travel-active");
    const trip = travel?.active_trip ?? travel?.recent_trips?.[0];
    if (!trip) {
      box.textContent = travel ? "暂无远行记录" : "暂无远行数据";
      return;
    }
    const [stage, nextStage, endField] = travelStages[trip.status] ?? [trip.status];
    const participants = trip.participants ?? [];
    const names = participants.map((id) => [...el("character").options]
      .find((option) => option.value === id)?.textContent ?? id);
    const details = document.createElement("dl");
    details.className = "career-meta";
    const rows = [
      ["行程", `${participants.length > 1 ? "结伴" : "独自"}远行 · ${stage}`],
      ["目的地", `${trip.destination_name} · ${travelModes[trip.mode] ?? trip.mode}`],
      ["景点", trip.attraction], ["天气", trip.local_weather], ["伴手礼", trip.souvenir],
      ["参与角色", names.join("、")],
    ];
    if (endField) rows.push([`距离${nextStage}`, ""]);
    renderMeta(details, rows);
    box.replaceChildren(details);
    if (endField) {
      const countdown = details.lastElementChild.lastElementChild;
      countdown.id = "travel-countdown";
      countdown.dataset.until = String(Date.parse(trip[endField]) ||
        (Date.now() + trip.remaining_seconds * 1000));
      updateTripCountdown();
    }
  }

  function renderCareerPanel() {
    const {career, loan, travel} = careerData ?? {};
    const jobSelect = el("career-job-select");
    const dreamSelect = el("dream-track-select");
    const jobChoice = jobSelect.value === jobSelect.dataset.current ? career?.job_id : jobSelect.value;
    const dreamChoice = dreamSelect.value === dreamSelect.dataset.current ? career?.dream_track : dreamSelect.value;
    jobSelect.dataset.current = career?.job_id ?? "";
    dreamSelect.dataset.current = career?.dream_track ?? "";
    const jobs = Object.entries(career?.jobs ?? {});
    const jobOptions = (weekly) => jobs.filter(([, job]) => job.weekly === weekly)
      .map(([id, job]) => [id, `${job.name} · ¥${weekly ? job.hourly_rate : job.hourly_rate * job.hours}${weekly ? "/时" : "/次"} · ${job.hours}h`]);
    fillSelect(jobSelect, jobOptions(true), jobChoice || career?.job_id);
    fillSelect(el("career-gig-select"), jobOptions(false));
    fillSelect(dreamSelect, Object.entries(career?.dream_tracks ?? {})
      .map(([id, track]) => [id, track.name]), dreamChoice || career?.dream_track);

    const duration = career?.job?.hours ?? 8;
    const workRows = career ? [
      ["当前长工", career.job_name],
      ["工作日进度", `${career.worked_hours} / ${duration * 5} 小时（每天 ${duration} 小时）`],
      ["待结算工资", money(career.pending_weekly_wage)],
      ["上次结算", weeklyDecisions[career.last_weekly_decision] ?? "尚未结算"],
    ] : [["职业状态", "暂不可用"]];
    const lastAction = careerData?.last_autonomous_action;
    const actionSummary = lastAction?.summary || (lastAction?.action && lastAction.action !== "none"
      ? `${lastAction.action}${lastAction.detail?.amount ? ` · ¥${lastAction.detail.amount}` : ""}`
      : "");
    const lastActionLine = el("last-autonomous-action");
    lastActionLine.textContent = actionSummary ? `最近自主决策：${actionSummary}` : "";
    lastActionLine.hidden = !actionSummary;
    el("run-autonomy-tick").disabled = !careerData || careerBusy;
    el("trigger-unexpected-event").disabled = !careerData || careerBusy;
    const interview = career?.last_interview;
    if (interview) workRows.push([
      "最近面试",
      `${interview.passed ? "通过" : "未通过"} · 通过率 ${percent(interview.probability)} · ${interview.reason}`,
    ]);
    if (career?.last_settled_week) workRows.push(
      ["上次工时", `${career.last_weekly_hours} 小时`],
      ["上次工资", money(career.last_weekly_wage)],
      ["上次梦想收入", money(career.last_weekly_dream_payout)],
      ["上次自动还款", money(career.last_weekly_repayment)],
    );
    renderMeta(el("career-summary"), workRows);

    renderMeta(el("bank-summary"), loan ? [
      ["当前欠款", money(loan.debt)], ["日利率", `${(loan.daily_rate * 100).toFixed(2)}%`],
      ["信用额度", money(loan.credit_limit)], ["可借额度", money(loan.available_credit)],
      ["还款状态", loan.overdue ? "已逾期" : loan.debt > 0 ? "待还款" : "无欠款"],
    ] : [["借贷状态", "暂不可用"]]);
    const bankHints = el("bank-hints");
    bankHints.textContent = (loan?.hints ?? []).join("；");
    bankHints.hidden = !bankHints.textContent;

    const effort=career?.effort || 0;
    el("practice-progress").value=Math.min(50,effort);
    el("practice-effect").textContent=!career?"":!career.breakthrough_probability?"已达最高等级":
      "练习加成 +"+(Math.min(50,effort)/25).toFixed(2)+" 个百分点 · "+
      (effort>=50?"已达到上限":"再练 "+Number((50-effort).toFixed(2))+" 小时达到上限");
    const lastPractice=career?.last_practice;
    el("practice-last").textContent=lastPractice ? lastPractice.at.slice(5,16).replace("T"," ")+"　"+lastPractice.text : "下次练习后会在这里显示结果";
    renderMeta(el("dream-summary"), career ? [
      ["当前赛道", career.dream_name], ["等级", career.dream_tier],
      ["当前等级每周收入", money(career.dream_weekly_rate * career.dream_tier)],
      ["累计练习", `${career.effort} 小时`],
      ["突破基础概率（含练习）", percent(career.breakthrough_probability)],
    ] : [["梦想状态", "暂不可用"]]);

    for (const id of workButtons) {
      el(id).disabled = !career || careerBusy;
    }
    el("attempt-dream").disabled ||= career?.breakthrough_probability === 0;
    for (const id of ["bank-borrow", "bank-repay"]) el(id).disabled = !loan || careerBusy;

    for (const input of companionInputs) {
      input.disabled = input.value === selectedId;
      if (input.disabled) input.checked = false;
    }
    fillSelect(el("travel-dest"), Object.entries(travel?.destinations ?? {})
      .map(([id, destination]) => [id, `${destination.name}（${destination.country}）`]));
    renderTravelModes();
    renderTrip(travel);
    renderWalletBalance();
  }

  function normaliseEconomy(data) {
    if (data?.economy && typeof data.economy === "object") {
      return {
        ...data.economy,
        gifts: (data.economy.gifts || []).map((g) => ({...g, delivered: Boolean(g.delivered ?? g.status === "delivered")})),
      };
    }
    if (data?.wallet && typeof data.wallet === "object") {
      return {
        balance: Number(data.wallet.balance ?? 0),
        daily_allowance: Number(data.wallet.allowance_daily ?? data.wallet.daily_allowance ?? 0),
        transactions: (data.ledger_entries || []).map((entry) => ({
          at: entry.at || entry.created_at || "",
          note: entry.note || entry.kind || "收支",
          amount: Number(entry.amount ?? 0),
        })),
        gifts: (data.gifts || []).map((g) => ({
          gift_id: g.gift_id,
          name: g.name,
          delivered: Boolean(g.delivered ?? g.status === "delivered"),
        })),
      };
    }
    return null;
  }

  function normaliseTransports(data) {
    const raw = Array.isArray(data?.transports) ? data.transports : Array.isArray(data?.transport_modes) ? data.transport_modes : null;
    if (!raw) return null;
    return raw.map((item) => ({
      ...item,
      id: String(item.id ?? item.mode_id ?? ""),
      mode_id: String(item.mode_id ?? item.id ?? ""),
      name: String(item.name || ""),
      speed_kmh: Number(item.speed_kmh ?? 5),
      max_walk_km: Number(item.max_walk_km ?? item.max_distance_km ?? 1.5),
      cost: Number(item.cost ?? item.base_cost ?? 0),
      enabled: Boolean(item.enabled ?? true),
      rain_available: Boolean(item.rain_available ?? item.rain_allowed ?? true),
    }));
  }

  function renderUnlocked(modes = []) {
    const box = el("unlocked-transports");
    box.replaceChildren();
    const title = document.createElement("h3");
    title.textContent = "已由个人物品解锁的专属交通工具";
    box.append(title);
    if (!modes.length) box.append("暂无 · 购买自行车、折叠滑板车或小电驴后自动解锁");
    for (const mode of modes) {
      const badge = document.createElement("span");
      badge.className = "tomorrow-badge is-ready";
      badge.textContent = `${mode.name} · ¥${mode.base_cost} · ${mode.max_distance_km} km 内 · 雨天停用`;
      box.append(badge, " ");
    }
  }

  function renderTransports() {
    const list = el("transport-rows"); list.replaceChildren();
    (transportData || []).forEach((transport, index) => {
      const row = Object.assign(document.createElement("div"), {className: "transport-editor"});
      field(row, "名称", transport.name, (v) => { transport.name = v; });
      const speed = field(row, "速度 km/h", transport.speed_kmh, (v) => { transport.speed_kmh = v; }, "number"); speed.min = ".1";
      const maxDist = field(row, "距离上限 km", transport.max_walk_km, (v) => { transport.max_walk_km = v; }, "number"); maxDist.min = ".1";
      field(row, "费用 ¥", transport.cost, (v) => { transport.cost = v; }, "number");
      field(row, "启用", transport.enabled, (v) => { transport.enabled = v; }, "checkbox");
      field(row, "雨天可用", transport.rain_available, (v) => { transport.rain_available = v; }, "checkbox");
      removeButton(row, () => { transportData.splice(index, 1); renderTransports(); });
      list.append(row);
    });
    const select = el("route-mode"); select.replaceChildren(new Option("当前引擎路线", ""));
    for (const transport of transportData || []) if (transport.enabled) select.add(new Option(transport.name, transport.id));
    select.value = routePreview;
    if (select.selectedIndex < 0) { select.value = ""; routePreview = ""; }
  }

  const managementStatus = (name) => el(name === "owner" ? "owner-status" : name === "economy" ? "economy-status" : "transports-status");
  async function loadManagement(name, force = false) {
    if (!force && (name === "owner" ? ownerSchedule : name === "economy" ? economyData : transportData)) return;
    const version = ++managementVersion, cid = selectedId;
    managementStatus(name).textContent = "正在读取…";
    if (name === "economy") renderEconomy();
    try {
      const data = await fetchJson(name === "owner" ? "/owner_schedule" : name === "economy" ? `/economy?character_id=${encodeURIComponent(cid)}` : `/transports?character_id=${encodeURIComponent(cid)}`);
      if (version !== managementVersion || cid !== selectedId) return;
      if (name === "owner") {
        const parsed = normaliseSchedule(data.owner_schedule, data.today_date);
        if (!parsed) throw new Error("后端时间表格式不兼容");
        ownerSchedule = parsed;
        renderSchedule();
      } else if (name === "economy") {
        const parsed = normaliseEconomy(data);
        if (!parsed) throw new Error("后端钱包格式不兼容");
        economyData = parsed;
        if (careerData?.wallet) careerData.wallet.balance = parsed.balance;
        renderEconomy();
      } else {
        const parsed = normaliseTransports(data);
        if (!parsed) throw new Error("后端交通方式格式不兼容");
        transportData = parsed;
        renderUnlocked(data.unlocked_transports);
        renderTransports();
      }
      managementStatus(name).textContent = data.demo_mode ? "离线 Demo · 保存于当前预览进程" : "已连接后端";
    } catch (error) { if (version === managementVersion) managementStatus(name).textContent = `读取失败：${error.message}`; }
  }

  async function saveManagement(name, path, payload) {
    if (name === "owner" && !ownerSchedule || name === "economy" && !economyData || name === "transports" && !transportData) { showToast("请先成功读取数据"); return; }
    if (saveManagement.busy) return;
    const cid = selectedId;
    saveManagement.busy = true;
    managementStatus(name).textContent = "正在保存…";
    try {
      await postJson(path, payload);
      if (cid === selectedId) { await loadManagement(name, true); showToast("已保存"); }
    } catch (error) { managementStatus(name).textContent = `保存失败：${error.message}`; }
    finally { saveManagement.busy = false; }
  }

  function normaliseBase(value) {
    return String(value || "").trim().replace(/\/$/, "");
  }

  function candidateBases() {
    const queryBase = normaliseBase(new URLSearchParams(window.location.search).get("engine"));
    const entered = normaliseBase(el("engine-url").value);
    const panelOrigin = window.location.protocol.startsWith("http") && (window.location.pathname.startsWith("/panel") || document.querySelector('base[href="/panel/"]'))
      ? normaliseBase(window.location.origin)
      : "";
    const bases = [queryBase || entered, panelOrigin, "", "http://127.0.0.1:8765"].filter((v, i, a) => (i < 2 ? Boolean(v) : true) && a.indexOf(v) === i);
    return [...new Set(bases)];
  }

  function endpoint(base, path) {
    if (!base) return `/api${path}`;
    return base.endsWith("/api") ? `${base}${path}` : `${base}${path}`;
  }

  function resolveMediaUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return "";
    if (/^(data:|https?:)/.test(rawUrl)) return rawUrl;
    return endpoint(activeBase, rawUrl.startsWith("/") ? rawUrl : `/${rawUrl}`);
  }

  function openPhotoDialog(block, mediaUrl) {
    const dlg = el("photo-dialog");
    if (!dlg || !mediaUrl) return;
    const title = el("photo-dialog-title");
    const img = el("photo-dialog-img");
    const meta = el("photo-dialog-meta");
    if (title) title.textContent = safe(block.poi_name || block.location, "生活现场照");
    if (img) img.src = mediaUrl;
    if (meta) {
      const start = hhmm(block.start_at || block.start_time || block.start);
      const end = hhmm(block.end_at || block.end_time || block.end);
      meta.textContent = `${start} – ${end} · ${safe(block.activity || block.title, "日常记录")}`;
    }
    if (typeof dlg.showModal === "function") dlg.showModal();
  }

  async function fetchJson(path, options = {}) {
    // 管理操作绑定当前连接，不在失败后换服务器重发发钱或送礼请求。
    const management = path.startsWith("/economy") || path === "/owner_schedule" ||
      path.startsWith("/transports") || path.startsWith("/travel/resolve?");
    const writing = !["GET", "HEAD", "OPTIONS"].includes((options.method || "GET").toUpperCase());
    const connection = connectionVersion;
    const bases = writing || management || path.startsWith("/plan/status?") ? [activeBase] : candidateBases();
    let lastError = new Error("接口暂不可用");
    for (const base of bases) {
      const controller = new AbortController();
      const slowRequest = path.startsWith("/plan/") || path === "/map/auto_import" ||
        path === "/career/imagine" || path.startsWith("/travel/resolve?");
      let timeoutMs = slowRequest ? 30000 : 8000;
      if (path === "/plan/generate" && typeof options.body === "string" && options.body.includes('"with_images":true')) timeoutMs = 360000;
      const timer = window.setTimeout(() => controller.abort(), timeoutMs);
      try {
        const response = await fetch(endpoint(base, path), {cache: "no-store", ...options, signal: controller.signal, headers: {"Content-Type": "application/json", ...(options.headers || {})}});
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          lastError = new Error(data.error || `接口返回 ${response.status}`);
          if (response.status < 500 && response.status !== 404) throw lastError;
          continue;
        }
        if (connection !== connectionVersion) throw new Error("连接已切换");
        if (!writing && !management) {
          activeBase = base;
          connectPlaces(activeBase || candidateBases()[0]);
          el("engine-url").dataset.active = base;
        }
        return data;
      } catch (error) {
        lastError = error;
      } finally {
        window.clearTimeout(timer);
      }
    }
    throw lastError;
  }

  function postJson(path, payload) {
    return fetchJson(path, {method: "POST", body: JSON.stringify(payload)});
  }

  function projection() {
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    const padX = 48, padTop = 26, padBottom = 68;
    const scale = Math.max(0.1, Math.min((w - 2 * padX) / 1000, (h - padTop - padBottom) / 1000));
    const s = scale * camera.zoom;
    return {x: (w - 1000 * s) / 2 + camera.x, y: padTop + ((h - padTop - padBottom) - 1000 * s) / 2 + camera.y, s, w, h};
  }

  function resize() {
    const box = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.round(box.width * dpr));
    canvas.height = Math.max(1, Math.round(box.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }

  function drawPath(p, coords) {
    ctx.beginPath();
    coords.forEach(([x, y], index) => index ? ctx.lineTo(p.x + x * p.s, p.y + y * p.s) : ctx.moveTo(p.x + x * p.s, p.y + y * p.s));
  }

  function drawRoadLabel(p, a, b, text) {
    const x1 = p.x + a[0] * p.s, y1 = p.y + a[1] * p.s;
    const x2 = p.x + b[0] * p.s, y2 = p.y + b[1] * p.s;
    if (Math.hypot(x2 - x1, y2 - y1) < 58) return;
    let angle = Math.atan2(y2 - y1, x2 - x1);
    if (angle > Math.PI / 2 || angle < -Math.PI / 2) angle += Math.PI;
    ctx.save();
    ctx.translate((x1 + x2) / 2, (y1 + y2) / 2);
    ctx.rotate(angle);
    ctx.font = "600 9.5px -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineJoin = "round";
    ctx.lineWidth = 3.2;
    ctx.strokeStyle = "rgba(255,255,255,.94)";
    ctx.strokeText(text, 0, 0);
    ctx.fillStyle = "#526071";
    ctx.fillText(text, 0, 0);
    ctx.restore();
  }

  function drawRoads(p, detailed) {
    // 高德风格城市次干道（跨视口延展，冷灰描边 + 明亮白芯）
    const streets = [
      [[-900, 145], [0, 120], [210, 145], [450, 118], [765, 138], [1000, 105], [1900, 88]],
      [[-900, 440], [0, 415], [160, 395], [455, 378], [740, 392], [1000, 355], [1900, 330]],
      [[-900, 710], [35, 675], [220, 645], [495, 640], [725, 665], [1000, 610], [1900, 585]],
      [[85, -700], [115, 0], [165, 200], [145, 410], [210, 610], [180, 1000], [160, 1700]],
      [[310, -700], [325, 0], [340, 220], [360, 520], [330, 820], [355, 1000], [365, 1700]],
      [[645, -700], [630, 0], [610, 240], [645, 515], [615, 780], [640, 1000], [650, 1700]],
      [[920, -700], [905, 0], [885, 260], [915, 525], [890, 810], [910, 1000], [925, 1700]],
      [[-240, -700], [-210, 180], [-235, 560], [-190, 1000], [-200, 1700]],
      [[1240, -700], [1220, 200], [1260, 620], [1210, 1000], [1230, 1700]],
    ];
    // 高德标志性城市快速路/主干道（橙棕外框 + 暖黄内芯）
    const highways = [
      {name: "祥云大道", pts: [[-900, 220], [0, 242], [190, 262], [340, 226], [505, 268], [685, 224], [1000, 258], [1900, 278]]},
      {name: "西站大街", pts: [[-900, 595], [20, 565], [235, 528], [468, 535], [610, 502], [790, 532], [1000, 472], [1900, 442]]},
      {name: "上饶大街", pts: [[-900, 855], [0, 822], [205, 768], [390, 804], [595, 738], [820, 822], [1000, 762], [1900, 725]]},
      {name: "九龙大道", pts: [[438, -700], [455, 0], [472, 195], [455, 405], [492, 622], [470, 1000], [455, 1700]]},
      {name: "学府南路", pts: [[815, -700], [785, 0], [742, 195], [768, 358], [712, 588], [754, 795], [724, 1000], [705, 1700]]},
    ];
    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    for (const path of streets) {
      drawPath(p, path);
      ctx.strokeStyle = "#cbd4e1";
      ctx.lineWidth = Math.max(3, 6.8 * p.s + 2.2);
      ctx.stroke();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = Math.max(1.6, 6.8 * p.s);
      ctx.stroke();
    }
    for (const road of highways) {
      drawPath(p, road.pts);
      ctx.strokeStyle = "#df9d3d";
      ctx.lineWidth = Math.max(4.8, 10.6 * p.s + 2.8);
      ctx.stroke();
      ctx.strokeStyle = "#ffe087";
      ctx.lineWidth = Math.max(2.8, 10.6 * p.s);
      ctx.stroke();
      if (camera.zoom >= 1.25) {
        ctx.setLineDash([7, 7]);
        ctx.strokeStyle = "rgba(229,165,64,.55)";
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.setLineDash([]);
      }
    }
    // 地铁轨道线（串联地铁站 POI 与主轴线，增强交通可辨识度）
    const metros = mainPois().filter((poi) => poi.category === "metro").sort((a, b) => Number(a.norm_x) - Number(b.norm_x));
    const railPts = metros.length >= 2 ? metros.map((m) => [Number(m.norm_x), Number(m.norm_y)]) : [[-300, 495], [180, 485], [472, 480], [585, 475], [742, 468], [955, 430], [1400, 410]];
    drawPath(p, railPts);
    ctx.strokeStyle = "#2b7de9";
    ctx.lineWidth = Math.max(1.8, 2.6 * p.s);
    ctx.stroke();
    ctx.setLineDash([6, 6]);
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = Math.max(1, 1.4 * p.s);
    ctx.stroke();
    ctx.setLineDash([]);
    if (detailed || camera.zoom >= 1.1) {
      for (const road of highways) {
        const mid = Math.floor((road.pts.length - 1) / 2);
        drawRoadLabel(p, road.pts[mid], road.pts[mid + 1], road.name);
      }
    }
    ctx.restore();
  }

  function drawParks(p) {
    // 高德风格浅灰底色 + 跨视口地块分区 + 水系 + 公园/高校/商圈染色
    ctx.save();
    ctx.fillStyle = "#f2f4f7";
    ctx.fillRect(0, 0, p.w, p.h);
    const parcels = [
      [-460, 60, 260, 210, "#eceff4"], [-180, 290, 250, 210, "#eaedf2"], [-420, 560, 240, 200, "#eceff4"],
      [185, 45, 245, 165, "#eaedf2"], [505, 40, 215, 175, "#eceff4"],
      [195, 285, 225, 190, "#eceff4"], [515, 280, 210, 185, "#eaedf2"],
      [215, 575, 220, 175, "#eceff4"], [525, 565, 190, 165, "#eaedf2"],
      [1045, 80, 260, 230, "#eaedf2"], [1055, 380, 240, 220, "#eceff4"], [1040, 660, 250, 210, "#eaedf2"],
    ];
    for (const [x, y, w, h, color] of parcels) {
      roundedRect(p.x + x * p.s, p.y + y * p.s, w * p.s, h * p.s, 12 * p.s);
      ctx.fillStyle = color;
      ctx.fill();
    }
    // 高德蓝水系（赣江/九龙湖水岸，无缝延伸出视口边缘）
    drawPath(p, [[920, -700], [935, -40], [975, 180], [995, 430], [965, 690], [995, 1040], [1025, 1700]]);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.strokeStyle = "#89bfe8";
    ctx.lineWidth = Math.max(18, 68 * p.s);
    ctx.stroke();
    ctx.strokeStyle = "#a3d4fa";
    ctx.lineWidth = Math.max(14, 62 * p.s);
    ctx.stroke();
    ctx.beginPath();
    ctx.ellipse(p.x + 485 * p.s, p.y + 735 * p.s, 96 * p.s, 48 * p.s, -0.18, 0, Math.PI * 2);
    ctx.fillStyle = "#a3d4fa";
    ctx.fill();
    ctx.strokeStyle = "#89bfe8";
    ctx.lineWidth = 1.4;
    ctx.stroke();
    // 公园与绿地（高德薄荷绿）
    const parks = [[-130, 480, 120, 78], [145, 335, 125, 86], [285, 690, 118, 88], [525, 435, 145, 76], [855, 705, 92, 118], [545, 892, 185, 52], [1180, 420, 130, 95]];
    for (const [x, y, rx, ry] of parks) {
      ctx.beginPath();
      ctx.ellipse(p.x + x * p.s, p.y + y * p.s, rx * p.s, ry * p.s, -0.18, 0, Math.PI * 2);
      ctx.fillStyle = "#bae8c2";
      ctx.fill();
      ctx.strokeStyle = "#9ad4a4";
      ctx.lineWidth = 1.2;
      ctx.stroke();
    }
    // 按当前地图 POI 类型自动染色功能地块（支持高德/OSM 任意城市导图）
    const zoneColors = {
      park: ["#bae8c2", "#9ad4a4", 72],
      campus: ["#fcf5dc", "#eae0bd", 78],
      mall: ["#f5ecf6", "#e4d3e7", 56],
      food_street: ["#fbefe2", "#ecd8c2", 52],
      other: ["#e7eef8", "#d3dfee", 58],
    };
    for (const poi of mainPois()) {
      const style = zoneColors[poi.category];
      const x = Number(poi.norm_x), y = Number(poi.norm_y);
      if (!style || !Number.isFinite(x) || !Number.isFinite(y)) continue;
      const [fill, stroke, size] = style;
      roundedRect(p.x + (x - size / 2) * p.s, p.y + (y - size * 0.42) * p.s, size * p.s, size * 0.84 * p.s, 14 * p.s);
      ctx.fillStyle = fill;
      ctx.fill();
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.restore();
  }

  function rawPois() {
    return Array.isArray(mapData?.city_map?.pois) ? mapData.city_map.pois : [];
  }

  function mainPois() {
    return rawPois().filter((poi) => !dailyShopCategories.has(poi.category));
  }

  function dailyShops() {
    return Array.isArray(stateData?.daily_shops) ? stateData.daily_shops : [];
  }

  function pointFor(poi, p, isShop = false) {
    const x = Number(poi?.norm_x);
    const y = Number(poi?.norm_y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return {x: p.x + x * p.s, y: p.y + y * p.s, poi, isShop};
  }

  function drawHouseIcon(x, y) {
    ctx.save();
    ctx.translate(x, y);
    // 地面柔光底座
    ctx.beginPath();
    ctx.ellipse(0, 9.5, 11, 4, 0, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(182,110,82,.20)";
    ctx.fill();
    // 烟囱与小炊烟
    ctx.fillStyle = "#d97a5e";
    ctx.strokeStyle = "#a34a31";
    ctx.lineWidth = 1.1;
    roundedRect(4.5, -10.5, 3.6, 5.5, 1);
    ctx.fill();
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(7.2, -13, 1.5, 0, Math.PI * 2);
    ctx.arc(9.4, -15.2, 1.9, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(255,255,255,.88)";
    ctx.fill();
    // 奶油小屋墙体
    ctx.fillStyle = "#fff9ef";
    ctx.strokeStyle = "#b96a4d";
    ctx.lineWidth = 1.3;
    roundedRect(-8.5, -2.5, 17, 11.5, 2.2);
    ctx.fill();
    ctx.stroke();
    // 暖珊瑚坡屋顶
    ctx.beginPath();
    ctx.moveTo(-11, -1.5);
    ctx.lineTo(0, -11);
    ctx.lineTo(11, -1.5);
    ctx.closePath();
    ctx.fillStyle = "#e56b4e";
    ctx.fill();
    ctx.strokeStyle = "#ad442b";
    ctx.lineWidth = 1.3;
    ctx.stroke();
    // 木门与暖光小窗
    ctx.fillStyle = "#c06e4d";
    roundedRect(-2.2, 2.5, 4.4, 6.5, 1.4);
    ctx.fill();
    ctx.fillStyle = "#ffe082";
    ctx.strokeStyle = "#c48c3e";
    ctx.lineWidth = .9;
    roundedRect(-6.8, .5, 3.3, 3.3, .8);
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }

  function drawPointIcon(point) {
    const category = point.poi.category || "other";
    const style = categories[category] || categories.other;
    if (category === "home") {
      drawHouseIcon(point.x, point.y);
      return;
    }
    if (category === "metro" || category === "bus_stop") {
      ctx.fillStyle = style.color;
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1.5;
      roundedRect(point.x - 8, point.y - 8, 16, 16, 4);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#fff";
      ctx.font = "700 9px sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(style.icon, point.x, point.y + .5);
      return;
    }
    ctx.beginPath();
    ctx.arc(point.x, point.y, 6, 0, Math.PI * 2);
    ctx.fillStyle = style.color;
    ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,.9)";
    ctx.lineWidth = 1.4;
    ctx.stroke();
  }

  function drawMainPoint(point) {
    drawPointIcon(point);
    if (point.poi.poi_id === hoveredPoiId || point.poi.poi_id === selectedPoiId) {
      ctx.beginPath();
      ctx.arc(point.x, point.y, 12, 0, Math.PI * 2);
      ctx.strokeStyle = "rgba(68,112,82,.55)";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }

  function drawDailyShop(point) {
    ctx.beginPath();
    ctx.arc(point.x, point.y, 5, 0, Math.PI * 2);
    ctx.setLineDash([2, 2]);
    ctx.fillStyle = "#fffaf2";
    ctx.fill();
    ctx.strokeStyle = "#b98b62";
    ctx.stroke();
    ctx.setLineDash([]);
  }

  function roundedRect(x, y, width, height, radius) {
    const r = Math.min(radius, width / 2, height / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + width, y, x + width, y + height, r);
    ctx.arcTo(x + width, y + height, x, y + height, r);
    ctx.arcTo(x, y + height, x, y, r);
    ctx.arcTo(x, y, x + width, y, r);
    ctx.closePath();
  }

  function rectsOverlap(a, b, padding = 2) {
    return a.x < b.x + b.width + padding && a.x + a.width > b.x - padding && a.y < b.y + b.height + padding && a.y + a.height > b.y - padding;
  }

  function rectIntersectsCircle(rect, point, padding = 3) {
    const x = Math.max(rect.x, Math.min(point.x, rect.x + rect.width));
    const y = Math.max(rect.y, Math.min(point.y, rect.y + rect.height));
    return Math.hypot(point.x - x, point.y - y) < 12 + padding;
  }

  function collisionZones(p) {
    const canvasRect = canvas.getBoundingClientRect();
    const zones = [];
    if (routeLabelRect) zones.push(routeLabelRect);
    // 图例胶囊区和比例尺区是明确的碰撞禁止框，避免左下角小吃街被标签遮挡。
    for (const selector of [".map-legend", ".map-scale", ".map-controls"]) {
      const node = document.querySelector(selector);
      if (!node) continue;
      const rect = node.getBoundingClientRect();
      zones.push({x: rect.left - canvasRect.left, y: rect.top - canvasRect.top, width: rect.width, height: rect.height});
    }
    if (!zones.length) {
      zones.push({x: 8, y: p.h - 54, width: Math.min(p.w * .78, 360), height: 46});
      zones.push({x: p.w - 74, y: p.h - 42, width: 66, height: 34});
    }
    return zones;
  }

  function labelCandidates(point, width, height) {
    const gap = 8;
    return [
      {x: point.x + gap, y: point.y - height - gap}, {x: point.x + gap, y: point.y + gap},
      {x: point.x - width - gap, y: point.y - height - gap}, {x: point.x - width - gap, y: point.y + gap},
      {x: point.x - width / 2, y: point.y - height - 15}, {x: point.x - width / 2, y: point.y + 15},
    ];
  }

  function placeLabel(point, text, p, placed, circles, blocked) {
    ctx.font = labelFont;
    const width = Math.max(28, Math.ceil(ctx.measureText(text).width) + 12);
    const height = 21;
    const candidates = labelCandidates(point, width, height);
    const inCanvas = (rect) => rect.x >= 5 && rect.y >= 5 && rect.x + rect.width <= p.w - 5 && rect.y + rect.height <= p.h - 5;
    const free = candidates.find((candidate) => {
      const rect = {...candidate, width, height};
      return inCanvas(rect) && !placed.some((other) => rectsOverlap(rect, other)) && !blocked.some((zone) => rectsOverlap(rect, zone)) && !circles.some((circle) => circle !== point && rectIntersectsCircle(rect, circle));
    });
    // Search further away before omitting a label; never paint over an existing one.
    let fallback = free;
    for (let offset = 36; !fallback && offset <= 144; offset += 27) {
      for (const dx of [0, -width - 12, 12]) {
        const rect = {x: point.x + dx, y: point.y - offset - height, width, height};
        if (inCanvas(rect) && !placed.some((r) => rectsOverlap(rect, r)) && !blocked.some((r) => rectsOverlap(rect, r)) && !circles.some((c) => rectIntersectsCircle(rect, c))) { fallback = rect; break; }
      }
    }
    if (!fallback) return null;
    const rect = {...fallback, width, height};
    placed.push(rect);
    return {point, text, rect, leader: Math.hypot(rect.x + width / 2 - point.x, rect.y + height / 2 - point.y) > 55};
  }

  function drawLabel(label, options = {}) {
    if (!label) return;
    const {point, rect, text, leader} = label;
    if (leader) {
      const targetX = Math.max(rect.x, Math.min(point.x, rect.x + rect.width));
      const targetY = Math.max(rect.y, Math.min(point.y, rect.y + rect.height));
      ctx.beginPath();
      ctx.moveTo(point.x, point.y);
      ctx.lineTo(targetX, targetY);
      ctx.strokeStyle = options.lineColor || "rgba(124,151,126,.65)";
      ctx.lineWidth = options.lineWidth || .8;
      ctx.stroke();
    }
    roundedRect(rect.x, rect.y, rect.width, rect.height, options.radius || 5);
    ctx.fillStyle = options.background || "rgba(255,255,255,.94)";
    ctx.fill();
    ctx.strokeStyle = options.borderColor || "#d5dde7";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = options.color || "#2c3642";
    ctx.font = options.font || labelFont;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, rect.x + 5, rect.y + rect.height / 2);
  }

  function drawHajimiChibi(x, y, scale, isCurrent, pulse) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    // 选中高亮光环
    ctx.beginPath();
    ctx.arc(0, 0, (isCurrent ? 21 : 17) + pulse * 1.8, 0, Math.PI * 2);
    ctx.fillStyle = isCurrent ? "rgba(244,142,107,.16)" : "rgba(244,142,107,.08)";
    ctx.fill();
    ctx.strokeStyle = isCurrent ? "rgba(229,116,84,.65)" : "rgba(229,116,84,.32)";
    ctx.lineWidth = isCurrent ? 1.6 : 1;
    ctx.stroke();
    // 阴影
    ctx.beginPath();
    ctx.ellipse(0, 14.5, 10, 3.5, 0, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(124,77,53,.18)";
    ctx.fill();
    // 猫耳朵（左/右）
    for (const dir of [-1, 1]) {
      ctx.beginPath();
      ctx.moveTo(dir * 4.5, -9);
      ctx.lineTo(dir * 12, -16.5);
      ctx.lineTo(dir * 13, -3.5);
      ctx.closePath();
      ctx.fillStyle = "#ffe6c7";
      ctx.fill();
      ctx.strokeStyle = "#7c4d35";
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(dir * 6.4, -8.8);
      ctx.lineTo(dir * 10.8, -13.6);
      ctx.lineTo(dir * 11.2, -5.5);
      ctx.closePath();
      ctx.fillStyle = "#f9aeb8";
      ctx.fill();
    }
    // 圆滚滚猫猫头
    ctx.beginPath();
    ctx.ellipse(0, 0, 13.5, 11.8, 0, 0, Math.PI * 2);
    ctx.fillStyle = "#fff8ef";
    ctx.fill();
    ctx.strokeStyle = "#7c4d35";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    // 额头橘色虎斑三道纹
    ctx.strokeStyle = "#df9a67";
    ctx.lineWidth = 1.4;
    ctx.lineCap = "round";
    for (const dx of [-3, 0, 3]) {
      ctx.beginPath();
      ctx.moveTo(dx, -10.5);
      ctx.lineTo(dx * 0.8, -7.2);
      ctx.stroke();
    }
    // 腮红
    ctx.fillStyle = "rgba(248,150,170,.72)";
    ctx.beginPath();
    ctx.ellipse(-7.4, 2.8, 2.8, 1.7, 0, 0, Math.PI * 2);
    ctx.ellipse(7.4, 2.8, 2.8, 1.7, 0, 0, Math.PI * 2);
    ctx.fill();
    // 大眼睛 + 高光
    for (const dx of [-5, 5]) {
      ctx.beginPath();
      ctx.arc(dx, -0.5, 2.3, 0, Math.PI * 2);
      ctx.fillStyle = "#2b211c";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(dx - 0.7, -1.2, 0.85, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
    }
    // 小鼻子 & w 嘴
    ctx.beginPath();
    ctx.arc(0, 2.2, 1.1, 0, Math.PI * 2);
    ctx.fillStyle = "#ee8593";
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(-2.8, 4.2);
    ctx.quadraticCurveTo(-1.3, 5.8, 0, 4);
    ctx.quadraticCurveTo(1.3, 5.8, 2.8, 4.2);
    ctx.strokeStyle = "#7c4d35";
    ctx.lineWidth = 1.1;
    ctx.stroke();
    // 小铃铛项圈
    ctx.beginPath();
    ctx.moveTo(-7, 10.6);
    ctx.quadraticCurveTo(0, 12.6, 7, 10.6);
    ctx.strokeStyle = "#4d9d7a";
    ctx.lineWidth = 2.6;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(0, 12.6, 2.4, 0, Math.PI * 2);
    ctx.fillStyle = "#ffd166";
    ctx.fill();
    ctx.strokeStyle = "#a3701d";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.restore();
  }

  function drawFeiyuChibi(x, y, scale, isCurrent, pulse) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    // 选中水波光环
    ctx.beginPath();
    ctx.arc(0, 0, (isCurrent ? 21 : 17) + pulse * 1.8, 0, Math.PI * 2);
    ctx.fillStyle = isCurrent ? "rgba(67,160,232,.16)" : "rgba(67,160,232,.08)";
    ctx.fill();
    ctx.strokeStyle = isCurrent ? "rgba(43,125,233,.65)" : "rgba(43,125,233,.32)";
    ctx.lineWidth = isCurrent ? 1.6 : 1;
    ctx.stroke();
    // 阴影
    ctx.beginPath();
    ctx.ellipse(0, 14, 10.5, 3.4, 0, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(38,106,166,.18)";
    ctx.fill();
    // 胖嘟嘟鱼尾鳍（左侧摆动）
    ctx.beginPath();
    ctx.moveTo(-11, 0);
    ctx.quadraticCurveTo(-18.5, -7.5, -17.5, -1);
    ctx.quadraticCurveTo(-18.5, 7.5, -11, 1);
    ctx.closePath();
    ctx.fillStyle = "#4fa8eb";
    ctx.fill();
    ctx.strokeStyle = "#266aa6";
    ctx.lineWidth = 1.3;
    ctx.stroke();
    // 头顶小背鳍
    ctx.beginPath();
    ctx.moveTo(-4, -10.5);
    ctx.quadraticCurveTo(0, -16.5, 5, -10.5);
    ctx.closePath();
    ctx.fillStyle = "#62baf8";
    ctx.fill();
    ctx.stroke();
    // 圆滚滚胖鱼身体
    ctx.beginPath();
    ctx.ellipse(0.5, 0, 13.8, 11.4, 0, 0, Math.PI * 2);
    ctx.fillStyle = "#7dd3fc";
    ctx.fill();
    ctx.strokeStyle = "#266aa6";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    // 奶白肚皮
    ctx.beginPath();
    ctx.ellipse(1.5, 4.4, 9.8, 5.8, 0, 0, Math.PI * 2);
    ctx.fillStyle = "#fffdf6";
    ctx.fill();
    // 小侧鳍
    ctx.beginPath();
    ctx.ellipse(-2.5, 4.2, 4.2, 2.3, 0.35, 0, Math.PI * 2);
    ctx.fillStyle = "#5cb4f5";
    ctx.fill();
    ctx.strokeStyle = "#266aa6";
    ctx.lineWidth = 1.1;
    ctx.stroke();
    // 粉红腮红
    ctx.fillStyle = "rgba(252,155,165,.78)";
    ctx.beginPath();
    ctx.ellipse(1.2, 2.6, 2.5, 1.6, 0, 0, Math.PI * 2);
    ctx.ellipse(10.5, 2.3, 2.1, 1.5, 0, 0, Math.PI * 2);
    ctx.fill();
    // 亮晶晶眼睛
    for (const dx of [3.8, 9.6]) {
      ctx.beginPath();
      ctx.arc(dx, -1.6, 2.1, 0, Math.PI * 2);
      ctx.fillStyle = "#1d3557";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(dx - 0.6, -2.2, 0.8, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
    }
    // 开心小嘴
    ctx.beginPath();
    ctx.arc(7, 2.4, 1.8, 0.1 * Math.PI, 0.9 * Math.PI);
    ctx.strokeStyle = "#266aa6";
    ctx.lineWidth = 1.2;
    ctx.stroke();
    // 浮动小水泡
    const bob = pulse * 1.6;
    for (const [bx, by, br] of [[13, -11.5 - bob, 2.4], [16.5, -16 - bob * 1.2, 1.6]]) {
      ctx.beginPath();
      ctx.arc(bx, by, br, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(224,244,255,.88)";
      ctx.fill();
      ctx.strokeStyle = "#5baee8";
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.restore();
  }

  const PET_SPRITE_META = {
    coo_pet: {
      imgId: "sprite-hajimi",
      avatarId: "sprite-hajimi-avatar",
      avatarFile: "pet_hajimi_avatar.png",
      themeClass: "is-hajimi",
      ringActive: "rgba(154,106,255,.16)",
      ringIdle: "rgba(154,106,255,.08)",
      strokeActive: "rgba(154,106,255,.72)",
      strokeIdle: "rgba(154,106,255,.32)",
    },
    whale_pet: {
      imgId: "sprite-dafeiyu",
      avatarId: "sprite-dafeiyu-avatar",
      avatarFile: "pet_dafeiyu_avatar.png",
      themeClass: "is-dafeiyu",
      ringActive: "rgba(77,107,254,.15)",
      ringIdle: "rgba(77,107,254,.08)",
      strokeActive: "rgba(77,107,254,.68)",
      strokeIdle: "rgba(77,107,254,.30)",
    },
    dragon_pet: {
      imgId: "sprite-gpt",
      avatarId: "sprite-gpt-avatar",
      avatarFile: "pet_gpt_avatar.png",
      themeClass: "is-gpt",
      ringActive: "rgba(130,104,226,.17)",
      ringIdle: "rgba(130,104,226,.09)",
      strokeActive: "rgba(130,104,226,.74)",
      strokeIdle: "rgba(130,104,226,.34)",
    },
    mang_pet: {
      imgId: "sprite-mang",
      avatarId: "sprite-mang-avatar",
      avatarFile: "pet_mang_avatar.png",
      themeClass: "is-mang",
      ringActive: "rgba(234,116,44,.18)",
      ringIdle: "rgba(234,116,44,.09)",
      strokeActive: "rgba(234,116,44,.76)",
      strokeIdle: "rgba(234,116,44,.36)",
    },
  };

  function defaultCompanionName(cid) {
    if (cid === "dafeiyu") return "大肥鱼";
    if (cid === "gpt") return "GPT";
    if (cid === "mang") return "芒";
    return "哈基米";
  }

  function defaultCompanionSprite(cid) {
    if (cid === "dafeiyu") return "whale_pet";
    if (cid === "gpt") return "dragon_pet";
    if (cid === "mang") return "mang_pet";
    return "coo_pet";
  }

  function companionName(cid) {
    const custom = settingsData?.companion_profiles?.[cid]?.name;
    if (typeof custom === "string" && custom.trim()) return custom.trim();
    const fromComp = Array.isArray(stateData?.companions) ? stateData.companions.find((c) => c.character_id === cid)?.display_name : "";
    if (typeof fromComp === "string" && fromComp.trim()) return fromComp.trim();
    return defaultCompanionName(cid);
  }

  function companionSprite(cid) {
    const choice = settingsData?.companion_profiles?.[cid]?.sprite || (Array.isArray(stateData?.companions) ? stateData.companions.find((c) => c.character_id === cid)?.sprite : "");
    if (PET_SPRITE_META[choice]) return choice;
    return defaultCompanionSprite(cid);
  }

  const customSprites = new Map();
  const spriteKey = cid => "city-life:custom-image:v1:" + encodeURIComponent(cid);
  function customImage(cid) {
    if (!customSprites.has(cid)) {
      let raw;
      try { raw = localStorage.getItem(spriteKey(cid)); } catch {}
      const img = new Image();
      if (raw && raw.length < 700000 && /^data:image\/png;base64,[a-zA-Z0-9+/=]+$/.test(raw)) img.src = raw;
      customSprites.set(cid, img);
    }
    return customSprites.get(cid);
  }
  const upload = el("custom-pet-file");
  let imageSequence = 0;
  upload.addEventListener("change", async () => {
    const file = upload.files[0], cid = selectedId, seq = ++imageSequence;
    upload.value = "";
    if (!file || !cid) return;
    if (!["image/jpeg","image/png","image/webp"].includes(file.type) || file.size > 5*1024*1024)
      return showToast("请选择不超过 5 MB 的 PNG、JPEG 或 WebP 图片");
    let bitmap;
    try {
      bitmap = await createImageBitmap(file);
      if (seq !== imageSequence || cid !== selectedId) return;
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 320;
      const ratio = 320 / Math.max(bitmap.width, bitmap.height);
      const w = bitmap.width * ratio, h = bitmap.height * ratio;
      canvas.getContext("2d").drawImage(bitmap,(320-w)/2,(320-h)/2,w,h);
      localStorage.setItem(spriteKey(cid),canvas.toDataURL("image/png"));
      customSprites.delete(cid);
      renderCompanions();
      showToast("已在本机保存当前伙伴头像和地图形象");
    } catch { showToast("图片解码或本地保存失败，请换一张较小的图片"); }
    finally { bitmap?.close(); }
  });
  el("reset-pet-file").addEventListener("click", () => {
    ++imageSequence;
    try { localStorage.removeItem(spriteKey(selectedId)); }
    catch { return showToast("浏览器未允许清除本地数据"); }
    customSprites.delete(selectedId);
    renderCompanions();
    showToast("已恢复预设形象");
  });

  function drawPetSprite(cid, x, y, scale, isCurrent, pulse, spriteOverride = "") {
    const sprite = spriteOverride || companionSprite(cid);
    const meta = PET_SPRITE_META[sprite] || PET_SPRITE_META.coo_pet;
    const custom = customImage(cid);
    const img = custom.naturalWidth ? custom : el(meta.imgId);
    if (img && img.complete && img.naturalWidth > 0) {
      const size = 46 * scale;
      ctx.save();
      ctx.beginPath();
      ctx.arc(x, y, (isCurrent ? 23 : 19) * scale + pulse * 1.6, 0, Math.PI * 2);
      ctx.fillStyle = isCurrent ? meta.ringActive : meta.ringIdle;
      ctx.fill();
      ctx.strokeStyle = isCurrent ? meta.strokeActive : meta.strokeIdle;
      ctx.lineWidth = isCurrent ? 1.6 : 1;
      ctx.stroke();
      ctx.beginPath();
      ctx.ellipse(x, y + size * 0.34, size * 0.28, size * 0.1, 0, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(38,52,68,.20)";
      ctx.fill();
      ctx.drawImage(img, x - size / 2, y - size * 0.56, size, size);
      ctx.restore();
      return;
    }
    if (sprite === "whale_pet") drawFeiyuChibi(x, y, scale, isCurrent, pulse);
    else drawHajimiChibi(x, y, scale, isCurrent, pulse);
  }

  function badgeStyleForCharacter(cid) {
    if (cid === "dafeiyu") {
      return {font: "600 10px sans-serif", color: "#225a8f", background: "#f2f9ff", borderColor: "#b4daf7", radius: 8, lineColor: "rgba(59,154,225,.45)"};
    }
    if (cid === "gpt") {
      return {font: "600 10px sans-serif", color: "#4f3d85", background: "#f7f4ff", borderColor: "#cfc2f7", radius: 8, lineColor: "rgba(130,104,226,.45)"};
    }
    if (cid === "mang") {
      return {font: "600 10px sans-serif", color: "#8a4319", background: "#fff7f0", borderColor: "#f4c295", radius: 8, lineColor: "rgba(234,116,44,.45)"};
    }
    return {font: "600 10px sans-serif", color: "#1c3b6b", background: "#f4f7fd", borderColor: "#bdd0f2", radius: 8, lineColor: "rgba(31,111,224,.45)"};
  }

  function drawCharacter(p, placed, circles, blocked) {
    const pois = [...rawPois(), ...dailyShops()];
    let items = Array.isArray(stateData?.companions) ? stateData.companions : [];
    if (!items.length && stateData?.active_block) {
      items = [{character_id: selectedId, display_name: characterName(), poi_id: stateData.active_block.poi_id, poi_name: stateData.active_block.poi_name, is_current: true}];
    }
    const located = items.filter(Boolean).map((comp) => {
      if (comp.character_id === selectedId && stateData?.transit?.in_transit) {
        const tr = stateData.transit;
        const ix = Number(tr.interp_x ?? 500);
        const iy = Number(tr.interp_y ?? 500);
        const fakePoi = {
          poi_id: `transit:${tr.incident_id || "now"}`,
          name: tr.status_text || `前往${tr.destination_poi || tr.to_name || "目的地"}`,
          norm_x: Number.isFinite(ix) ? ix : 500,
          norm_y: Number.isFinite(iy) ? iy : 500,
          lat: tr.interp_lat,
          lon: tr.interp_lon,
        };
        const pt = pointFor(fakePoi, p, false);
        return pt ? {...comp, poi: fakePoi, pt, in_transit: true} : null;
      }
      const poi = resolveMapPoi(comp.poi_id, comp.poi_name, pois);
      const pt = poi && pointFor(poi, p, Boolean(poi.shop_id));
      return pt ? {...comp, poi, pt} : null;
    }).filter(Boolean);
    if (!located.length) return;
    const pulse = Math.sin(performance.now() / 750);
    // 按当前所在地点分组；两位或三位伙伴同处一地时分开站位并连起同城碰面小爱心
    const groups = new Map();
    for (const entry of located) {
      const key = entry.poi.poi_id || entry.poi.shop_id || entry.poi.name;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(entry);
    }
    for (const group of groups.values()) {
      if (group.length >= 2) {
        const shown = group.slice(0, 4);
        const center = shown[0].pt;
        const offsets = shown.length === 2 ? [-21, 21] : (shown.length === 3 ? [-28, 0, 28] : [-36, -12, 12, 36]);
        ctx.save();
        ctx.beginPath();
        ctx.setLineDash([3, 3]);
        ctx.moveTo(center.x + offsets[0] * 0.58, center.y - 4);
        ctx.lineTo(center.x + offsets[offsets.length - 1] * 0.58, center.y - 4);
        ctx.strokeStyle = "#eb7591";
        ctx.lineWidth = 1.6;
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#e85d7f";
        ctx.font = "700 11px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("♥", center.x, center.y - 20 + pulse * 1.4);
        ctx.restore();
        shown.forEach((entry, idx) => {
          const px = entry.pt.x + offsets[idx];
          const py = entry.pt.y - 6;
          const scale = entry.character_id === selectedId ? 1.02 : 0.88;
          drawPetSprite(entry.character_id, px, py, scale, entry.character_id === selectedId, pulse);
        });
        const text = `${shown.map((e) => companionName(e.character_id)).join(" & ")} · ${safe(shown[0].poi.name, "同城碰面")}`;
        drawLabel(placeLabel(center, text, p, placed, circles, blocked), {font: "600 10px sans-serif", color: "#9c3853", background: "#fff5f7", borderColor: "#f2bac8", radius: 8, lineColor: "rgba(232,93,127,.45)"});
        continue;
      }
      const entry = group[0];
      const isCurrent = entry.character_id === selectedId;
      const py = entry.pt.y - (isCurrent ? 10 : 6);
      const scale = isCurrent ? 1.06 : 0.88;
      drawPetSprite(entry.character_id, entry.pt.x, py, scale, isCurrent, pulse);
      const nameText = entry.in_transit
        ? `${companionName(entry.character_id)} · 路上：${safe(entry.poi.name, "移动中")}`
        : `${companionName(entry.character_id)} · ${safe(entry.poi.name, "附近")}`;
      drawLabel(placeLabel(entry.pt, nameText, p, placed, circles, blocked), badgeStyleForCharacter(entry.character_id));
    }
  }

  function draw() {
    if (!ctx || el("tab-map").hidden || !canvas.clientWidth) return;
    const p = projection();
    ctx.clearRect(0, 0, p.w, p.h);
    routeLabelRect = null;
    const detailed = camera.zoom >= 1.2;
    drawParks(p);
    drawRoads(p, detailed);
    const shopList = Array.isArray(stateData?.shops) ? stateData.shops : [];
    const residentIds = new Set(shopList.filter((s) => s && s.tier === "resident").map((s) => String(s.shop_id)));
    const mainPoints = mainPois().filter((poi) => detailed || !["metro", "bus_stop"].includes(poi.category)).map((poi) => pointFor(poi, p)).filter(Boolean);
    const shopPoints = dailyShops()
      .filter((shop) => detailed || residentIds.has(String(shop.shop_id)) || shop.shop_id === stateData?.active_block?.poi_id || shop.shop_id === hoveredPoiId || shop.shop_id === selectedPoiId)
      .map((shop) => pointFor(shop, p, true)).filter(Boolean);
    const circles = [...mainPoints, ...shopPoints];
    lastPoints = circles;
    drawRoute(p, detailed);
    mainPoints.forEach(drawMainPoint);
    shopPoints.forEach(drawDailyShop);
    const placed = [];
    const blocked = collisionZones(p);
    mainPoints.map((point) => placeLabel(point, (residentIds.has(String(point.poi.poi_id)) ? "⭐ " : "") + safe(point.poi.name) + (detailed && point.poi.price_min != null ? ` · ¥${point.poi.price_min}–${point.poi.price_max ?? point.poi.price_min}` : ""), p, placed, circles, blocked)).forEach((label) => drawLabel(label));
    for (const point of shopPoints) {
      if (detailed || residentIds.has(String(point.poi.shop_id)) || point.poi.shop_id === stateData?.active_block?.poi_id || point.poi.shop_id === hoveredPoiId || point.poi.shop_id === selectedPoiId) {
        const prefix = residentIds.has(String(point.poi.shop_id)) ? "⭐ " : "";
        drawLabel(placeLabel(point, prefix + safe(point.poi.name, "今日小店"), p, placed, circles, blocked), {color: "#8b654e", background: "rgba(255,250,242,.95)", lineColor: "rgba(185,139,98,.7)"});
      }
    }
    drawCharacter(p, placed, circles, blocked);
    el("zoom-level").textContent = `${camera.zoom.toFixed(1)}x`;
    const km = Number(mapData?.city_map?.map_width_km) || 7;
    document.querySelector(".map-scale span").style.width = `${Math.max(10, p.s * 1000 / km)}px`;
    if (mapData?.demo_mode || stateData?.demo_mode) {
      ctx.fillStyle = "rgba(91,112,97,.55)";
      ctx.font = "9px sans-serif";
      ctx.textAlign = "right";
      ctx.fillText("OFFLINE PREVIEW", p.w - 12, 17);
    }
  }

  function characterName() {
    return companionName(selectedId);
  }

  function hhmm(value) {
    if (typeof value !== "string") return "?";
    return value.includes("T") ? value.slice(11, 16) : value.slice(0, 5);
  }

  function renderBlocks(container, blocks, emptyText) {
    if (!container) return;
    if (!Array.isArray(blocks) || !blocks.length) {
      container.replaceChildren(Object.assign(document.createElement("p"), {className: "empty-state", textContent: emptyText}));
      return;
    }
    container.replaceChildren(...blocks.map((block) => {
      const row = document.createElement("div");
      const status = statusText[block.status] ? block.status : "planned";
      row.className = `timeline-row ${status}`;
      const start = hhmm(block.start_at || block.start_time || block.start);
      const end = hhmm(block.end_at || block.end_time || block.end);
      const time = Object.assign(document.createElement("div"), {className: "timeline-time", textContent: start});
      const mark = Object.assign(document.createElement("div"), {className: "timeline-mark"});
      const copy = Object.assign(document.createElement("div"), {className: "timeline-copy"});
      const title = Object.assign(document.createElement("strong"), {textContent: safe(block.activity || block.title, "自由安排")});
      title.append(Object.assign(document.createElement("span"), {className: "status-text", textContent: statusText[status] || "待开始"}));
      copy.append(title, Object.assign(document.createElement("small"), {textContent: `${start} – ${end} · ${safe(block.poi_name || block.location, "附近")}`}));
      if (block.free_time?.start && block.free_time?.end) {
        copy.append(Object.assign(document.createElement("small"), {
          className:"interest-idea", textContent:"自主时间 · " + block.free_time.start + " – " + block.free_time.end
        }));
      }
      if (block.interest_idea) {
        copy.append(Object.assign(document.createElement("small"), {
          className:"interest-idea", textContent:"可选灵感 · " + block.interest_idea
        }));
      }
      row.append(time, mark, copy);
      const mediaUrl = resolveMediaUrl(block.image_url);
      if (mediaUrl) {
        const thumbBtn = Object.assign(document.createElement("button"), {type: "button", className: "timeline-thumb", title: "点击查看大图"});
        thumbBtn.setAttribute("aria-label", `查看 ${safe(block.poi_name || block.activity, "生活")} 配图`);
        const thumbImg = Object.assign(document.createElement("img"), {src: mediaUrl, alt: "", loading: "lazy"});
        thumbBtn.append(thumbImg);
        thumbBtn.addEventListener("click", () => openPhotoDialog(block, mediaUrl));
        row.append(thumbBtn);
      }
      return row;
    }));
  }

  function renderTimeline() {
    const plan = stateData?.plan;
    const blocks = stateData?.blocks || plan?.blocks || [];
    el("plan-date").textContent = plan?.date || "今天";
    renderBlocks(el("timeline"), blocks, "今天还没有排好的行程。");
  }

  function renderTomorrowPlan() {
    const plan = stateData?.tomorrow_plan;
    const dateNode = el("tomorrow-date");
    const badge = el("tomorrow-badge");
    const note = el("tomorrow-meetup");
    if (dateNode) dateNode.textContent = plan?.date || stateData?.tomorrow_date || "明天";
    const blocks = plan?.blocks || [];
    el("generate-tomorrow").textContent = blocks.length ? "刷新明日剧本" : "提前准备明日剧本";
    if (badge) {
      badge.textContent = blocks.length ? `已准备 ${blocks.length} 段` : "尚未提前准备";
      badge.className = `tomorrow-badge${blocks.length ? " is-ready" : ""}`;
    }
    if (note) {
      const meetupText = stateData?.tomorrow_meetup || plan?.meetup_note;
      note.textContent = meetupText ? `同城联动：${meetupText}` : blocks.length ? "明日草稿已生成，如有需要可点上方「驳回微调意见」调整。" : "可随时点击上方「提前准备明日剧本」，先生成明天的双伙伴行程和同城偶遇草稿，再按需驳回微调。";
    }
    renderBlocks(el("tomorrow-timeline"), blocks, "明天的剧本还未提前生成，默认会在每晚 22:30 自动准备，也可以现在提前生成。");
  }

  function renderList(id, items, fallback) {
    const list = el(id);
    list.replaceChildren();
    const values = Array.isArray(items) ? items : [];
    if (!values.length) {
      list.append(Object.assign(document.createElement("li"), {textContent: fallback}));
      return;
    }
    values.slice(0, 4).forEach((item) => list.append(Object.assign(document.createElement("li"), {textContent: typeof item === "string" ? item : (item.summary || item.title || item.content || fallback) + (item.occurrences > 1 ? " · 共 " + item.occurrences + " 次" : "")})));
  }

  function renderPoiList() {
    const list = el("poi-list");
    const pois = mainPois();
    el("poi-count").textContent = `${pois.length} 个`;
    list.replaceChildren();
    pois.forEach((poi) => {
      const row = document.createElement("li");
      row.className = "poi-row";
      const style = categories[poi.category] || categories.other;
      const icon = Object.assign(document.createElement("span"), {className: `poi-icon ${poi.category}`, textContent: style.icon});
      const copy = document.createElement("div");
      copy.className = "poi-copy";
      const shopList = Array.isArray(stateData?.shops) ? stateData.shops : [];
      const shopMeta = shopList.find((s) => s && String(s.shop_id) === String(poi.poi_id || poi.shop_id || ""));
      const isResident = shopMeta?.tier === "resident";
      copy.append(Object.assign(document.createElement("strong"), {textContent: (isResident ? "⭐ " : "") + safe(poi.name)}), Object.assign(document.createElement("small"), {textContent: `${style.label} · ${poi.is_indoor ? "室内" : "室外"}`}));
      const tags = Array.isArray(poi.tags) ? poi.tags : [];
      const source = isResident ? "熟客常驻"
        : tags.includes("用户创建或编辑") ? "老板自设"
        : String(poi.poi_id || "").startsWith("script:") || poi.note === "剧本动态生成" ? "剧本自生" : "";
      if (source) copy.lastElementChild.append(Object.assign(document.createElement("span"), {
        className: "poi-source", textContent: source,
      }));
      const edit = Object.assign(document.createElement("button"), {className: "poi-edit", type: "button", textContent: "编辑"});
      edit.addEventListener("click", () => openPoiDialog(Number(poi.norm_x), Number(poi.norm_y), poi));
      row.append(icon, copy, edit);
      list.append(row);
    });
  }

  function spriteUrlForChoice(choice, isAvatar = false) {
    const meta = PET_SPRITE_META[choice] || PET_SPRITE_META.coo_pet;
    return (isAvatar ? el(meta.avatarId)?.src : el(meta.imgId)?.src) || el(meta.imgId)?.src || meta.avatarFile;
  }

  function spriteThemeClass(choice) {
    return (PET_SPRITE_META[choice] || PET_SPRITE_META.coo_pet).themeClass;
  }

  function syncCharacterSelectOptions() {
    const select = el("character");
    if (!select) return;
    Array.from(select.options || []).forEach((opt) => {
      if (opt.value === "hajimi" || opt.value === "dafeiyu" || opt.value === "gpt" || opt.value === "mang") opt.textContent = companionName(opt.value);
    });
  }

  function renderCompanions() {
    syncCharacterSelectOptions();
    const avatar = el("topbar-chibi");
    const avatarImg = el("topbar-chibi-img");
    el("custom-pet-name").textContent = characterName() || selectedId;
    const currentSprite = companionSprite(selectedId);
    if (avatar) {
      avatar.className = `chibi-avatar ${spriteThemeClass(currentSprite)}`;
      if (avatarImg) avatarImg.src = customImage(selectedId).src || spriteUrlForChoice(currentSprite, true);
    }
    const strip = el("companion-strip");
    if (!strip) return;
    const comps = Array.isArray(stateData?.companions) ? stateData.companions : [];
    if (!comps.length) { strip.replaceChildren(); return; }
    const poiList = comps.map((c) => c.poi_id).filter(Boolean);
    const samePlace = poiList.length >= 2 && new Set(poiList).size < poiList.length;
    const nodes = comps.map((c) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const sprite = companionSprite(c.character_id);
      btn.className = `companion-chip ${spriteThemeClass(sprite)}${c.character_id === selectedId ? " is-active" : ""}`;
      const icon = document.createElement("img");
      icon.src = customImage(c.character_id).src || spriteUrlForChoice(sprite, true);
      icon.alt = "";
      btn.append(icon, document.createTextNode(`${companionName(c.character_id)} · ${safe(c.poi_name, "自由活动")}`));
      btn.addEventListener("click", () => switchCharacter(c.character_id));
      return btn;
    });
    if (samePlace) {
      nodes.push(Object.assign(document.createElement("span"), {className: "companion-chip is-meetup", textContent: "♥ 同城碰面中"}));
    }
    strip.replaceChildren(...nodes);
  }

  function render() {
    setAtmosphere(homePanel);
    setAtmosphere(el("tab-places"));
    const weather = stateData?.weather || {};
    const temp = weather.temp_c ?? weather.temperature;
    el("city-title").textContent = safe(mapData?.city_map?.city_name, "城市生活控制台");
    el("weather-city").textContent = safe(weather.condition || weather.description, "天气等待更新");
    el("temperature").textContent = Number.isFinite(Number(temp)) ? `${temp}°C` : "—°C";
    el("rain-status").textContent = weather.has_rain === true ? "有雨" : weather.has_rain === false ? "无雨" : "降雨等待更新";
    el("weather-detail").textContent = weather.temp_min_c != null && weather.temp_max_c != null ? `${weather.temp_min_c}–${weather.temp_max_c}°C · 降水概率 ${weather.precip_prob ?? "—"}%` : "日温差等待更新";
    el("companion-name").textContent = characterName();
    const tr = stateData?.transit;
    const latestTrpg = Array.isArray(stateData?.trpg?.recent_stories) ? stateData.trpg.recent_stories[0] : null;
    const trDest = safe(tr?.destination_poi || tr?.to_name, "目的地");
    const trEtaRaw = Number(tr?.eta_minutes ?? tr?.remaining_min);
    const trEta = Number.isFinite(trEtaRaw) ? Math.max(1, Math.round(trEtaRaw)) : 1;
    el("current-place").textContent = (tr && tr.in_transit)
      ? `路上 · ${trDest}（剩 ${trEta} 分钟）`
      : (stateData?.active_block?.poi_name || "自由活动中");
    el("compact-weather").textContent = `${el("temperature").textContent} · ${el("rain-status").textContent}`;
    el("compact-summary").textContent = (tr && tr.in_transit)
      ? safe(tr.incident?.causal_text || tr.status_text, "正在赶路中")
      : (latestTrpg?.causal_text
        ? `${stateData?.active_block?.activity ? stateData.active_block.activity + " · " : ""}${latestTrpg.causal_text}`
        : (stateData?.active_block?.activity || safe(stateData?.meetup_summary, "今天慢慢生活")));
    const demo = mapData?.demo_mode || stateData?.demo_mode;
    el("source-badge").textContent = demo ? "离线示例 · Demo" : "已连接城市引擎";
    el("source-badge").className = `source-badge ${demo ? "demo" : "engine"}`;
    el("updated-at").textContent = `刚刚更新 · ${demo ? "可离线编辑" : "引擎数据"}`;
    renderCompanions();
    renderTimeline();
    renderTomorrowPlan();
    renderList("memories-location", stateData?.memories?.location, "还没有记录最近去过的地方。");
    renderList("memories-relation", stateData?.memories?.relation, "还没有记录最近的同行与交往。");
    renderList("memories-mood", stateData?.memories?.mood, "还没有记录最近的心情与小事。");
    el("meetup-summary").textContent = safe(stateData?.meetup_summary, "今天各自慢慢逛，暂时没有新的同城约定。");
    renderList("city-updates", stateData?.city_updates, "今天暂时没有新的同城动态。");
    renderPoiList();
    draw();
  }

  function syncComfySubsettings() {
    const enabled = Boolean(el("enable-comfy")?.checked);
    const box = el("comfy-subsettings");
    if (box) box.classList.toggle("is-disabled", !enabled);
    ["image-window-start", "image-window-end", "auto-fill-images", "model-family"].forEach((id) => {
      const node = el(id);
      if (node) node.disabled = !enabled;
    });
  }

  function applySettings(settings) {
    settingsData = settings || {};
    if (el("enable-comfy")) el("enable-comfy").checked = Boolean(settingsData.enable_comfy_render);
    if (el("enable-ai-autonomy")) el("enable-ai-autonomy").checked = settingsData.enable_ai_autonomy !== false;
    el("rain-to-indoor").checked = settingsData.rain_to_indoor !== false;
    el("image-window-start").value = settingsData.image_window_start || "07:00";
    el("image-window-end").value = settingsData.image_window_end || "22:00";
    el("auto-fill-images").checked = Boolean(settingsData.auto_fill_images);
    if (el("plan-with-images")) el("plan-with-images").checked = Boolean(settingsData.prepare_images_with_plan);
    el("model-family").value = String(settingsData.model_family || "").toLowerCase() === "sdxl" ? "SDXL" : "Anima";
    const cp = settingsData.companion_profiles || {};
    if (el("name-hajimi")) el("name-hajimi").value = cp.hajimi?.name || "哈基米";
    if (el("sprite-hajimi-choice")) el("sprite-hajimi-choice").value = PET_SPRITE_META[cp.hajimi?.sprite] ? cp.hajimi.sprite : "coo_pet";
    if (el("name-dafeiyu")) el("name-dafeiyu").value = cp.dafeiyu?.name || "大肥鱼";
    if (el("sprite-dafeiyu-choice")) el("sprite-dafeiyu-choice").value = PET_SPRITE_META[cp.dafeiyu?.sprite] ? cp.dafeiyu.sprite : "whale_pet";
    if (el("name-gpt")) el("name-gpt").value = cp.gpt?.name || "GPT";
    if (el("sprite-gpt-choice")) el("sprite-gpt-choice").value = PET_SPRITE_META[cp.gpt?.sprite] ? cp.gpt.sprite : "dragon_pet";
    if (el("name-mang")) el("name-mang").value = cp.mang?.name || "芒";
    if (el("sprite-mang-choice")) el("sprite-mang-choice").value = PET_SPRITE_META[cp.mang?.sprite] ? cp.mang.sprite : "mang_pet";
    syncComfySubsettings();
    syncCharacterSelectOptions();
  }

  function renderDailyLifePanel(dailyLife) {
    const root = el("dl-title");
    if (!root) return;

    const data = dailyLife && typeof dailyLife === "object" && !Array.isArray(dailyLife)
      ? dailyLife
      : null;
    const finite = (value) => typeof value === "number" && Number.isFinite(value);
    const nonnegative = (value) => finite(value) && value >= 0;
    const clamp = (value) => Math.min(100, Math.max(0, value));
    const text = (value) => typeof value === "string" ? value.trim() : "";
    const number = (value) => value.toLocaleString("zh-CN", {
      maximumFractionDigits: 2
    });
    const money = (value) => `¥${number(value)}`;
    const setText = (id, value) => {
      el(id).textContent = value;
    };
    const show = (id, visible) => {
      el(id).hidden = !visible;
    };
    const appendItem = (parent, value, className) => {
      const item = document.createElement("li");
      if (className) item.className = className;
      item.textContent = value;
      parent.appendChild(item);
      return item;
    };
    const timestamp = (event) => [text(event.day), text(event.time)]
      .filter(Boolean).join(" ");
    const eventText = (event) => {
      const parts = [timestamp(event), text(event.text)].filter(Boolean);
      if (nonnegative(event.cost) && event.cost > 0) parts.push(money(event.cost));
      return parts.join(" · ");
    };

    ["dl-favorites", "dl-effects", "dl-expenses", "dl-assets", "dl-events"]
      .forEach((id) => el(id).replaceChildren());

    const fullness = data?.fullness;
    const hasFullness = finite(fullness);
    setText("dl-fullness-text", hasFullness ? `${number(clamp(fullness))}%` : "待更新");
    show("dl-fullness", hasFullness);
    if (hasFullness) el("dl-fullness").value = clamp(fullness);
    else el("dl-fullness").removeAttribute("value");

    const health = data?.health && typeof data.health === "object"
      ? data.health
      : null;
    const healthElement = el("dl-health");
    healthElement.className = "dl-health";
    if (data?.health_enabled === false) {
      healthElement.textContent = "健康功能未开启";
    } else if (data?.health_enabled === true && health) {
      const label = text(health.label);
      healthElement.textContent = label || (
        health.sick === true ? "身体需要休息" :
        health.sick === false ? "身体状态良好" : "健康状态待更新"
      );
      if (health.sick === true) healthElement.classList.add("dl-soothing");
      if (health.sick === false) healthElement.classList.add("dl-positive");
    } else {
      healthElement.textContent = "健康状态待更新";
    }

    const meals = data?.meals_today;
    setText("dl-meals", Number.isInteger(meals) && meals >= 0
      ? `今日用餐记录：${number(meals)} 次`
      : "今日用餐记录待更新");

    const recovery = health?.recovery;
    const recoveryText = text(recovery) || (
      nonnegative(recovery) ? number(recovery) : ""
    );
    const hasRecovery = data?.health_enabled === true && Boolean(recoveryText);
    show("dl-recovery", hasRecovery);
    setText("dl-recovery", hasRecovery ? `恢复记录：${recoveryText}` : "");

    const favorites = Array.isArray(data?.favorites)
      ? data.favorites.map(text).filter(Boolean)
      : [];
    favorites.slice(0, 8).forEach((favorite) => {
      appendItem(el("dl-favorites"), favorite);
    });
    if (!favorites.length) {
      appendItem(el("dl-favorites"), data ? "饮食偏好还在慢慢了解中" : "饮食偏好待更新", "dl-empty");
    }

    const events = Array.isArray(data?.events)
      ? data.events.filter((event) => event && typeof event === "object" && !Array.isArray(event))
      : [];
    const recentEvents = events.slice().reverse();
    const effectKinds = new Set([
      "temperature", "temperature_effect", "diet", "diet_effect", "meal", "health"
    ]);
    const effects = recentEvents.filter((event) => effectKinds.has(text(event.kind)) && text(event.text));
    effects.slice(0, 4).forEach((event) => {
      appendItem(el("dl-effects"), eventText(event));
    });
    if (!effects.length) {
      appendItem(el("dl-effects"), data ? "暂时没有温差或饮食影响记录" : "影响记录待更新", "dl-empty");
    }

    const cost = data?.today_cost;
    setText("dl-cost", nonnegative(cost) ? money(cost) : "—");
    show("dl-cost-empty", !nonnegative(cost) || cost === 0);
    setText("dl-cost-empty", nonnegative(cost) && cost === 0
      ? "今天还没有开销记录，慢慢安排就好"
      : "开销记录待更新");
    if (nonnegative(cost) && cost > 0) {
      recentEvents.filter((event) => nonnegative(event.cost) && event.cost > 0)
        .slice(0, 3).forEach((event) => {
          appendItem(el("dl-expenses"), eventText(event));
        });
    }

    const wish = data?.wish && typeof data.wish === "object" && !Array.isArray(data.wish)
      ? data.wish
      : null;
    const wishName = text(wish?.name);
    const hasWish = Boolean(wishName);
    const target = wish?.price;
    const savings = data?.available_savings;
    const hasSavings = hasWish && finite(target) && target > 0 && nonnegative(savings);
    show("dl-wish-name", hasWish);
    setText("dl-wish-name", wishName);
    show("dl-wish-empty", !hasWish);
    setText("dl-wish-empty", data ? "小愿望清单是空的呢" : "小愿望清单待更新");
    show("dl-savings-text", hasWish);
    show("dl-savings", hasSavings);
    if (hasSavings) {
      const progress = savings >= target ? 100 : clamp((savings / target) * 100);
      const percentage = Math.floor(progress);
      el("dl-savings").value = progress;
      setText("dl-savings-text", `已存 ${number(savings)}/${number(target)} 元（${percentage}%）`);
    } else {
      el("dl-savings").removeAttribute("value");
      setText("dl-savings-text", hasWish ? "储蓄进度待更新" : "");
    }

    const wallet = el("dl-funds"), budget = data?.budget;
    wallet.replaceChildren();
    wallet.hidden = !Array.isArray(budget?.rows);
    if (!wallet.hidden) {
      ["dl-wish-name","dl-savings-text","dl-savings","dl-wish-empty"].forEach(id => show(id,false));
      function line(box, label, amount) {
        const row = document.createElement("div");
        const name = document.createElement("span"), value = document.createElement("span");
        name.textContent = label;
        value.textContent = amount;
        row.append(name,value);
        box.append(row);
      }
      line(wallet,"生活预留 " + number(budget.reserve) + " 元","自由 " + number(budget.free) + " 元");
      for (const goal of budget.rows) {
        const box = document.createElement("section");
        box.dataset.goal = goal.key;
        line(box, goal.label + (goal.name ? " · " + goal.name : ""), budget.focus === goal.key ? "优先" : "");
        const bar = document.createElement("progress");
        bar.className = "dl-progress dl-savings-progress";
        bar.setAttribute("aria-label",goal.label + "储蓄进度");
        bar.max = goal.price || 1;
        bar.value = goal.saved;
        box.append(bar);
        line(box,goal.status,goal.price ? number(goal.saved) + " / " + number(goal.price) + " 元" : "");
        wallet.append(box);
      }
      const hint = document.createElement("p");
      hint.className = "dl-hint";
      hint.textContent = "先留 " + budget.reserve_target + " 元生活费，旅行按往返火车票估算。攒够后由伙伴决定是否花钱。";
      wallet.append(hint);
      if (budget.last) line(wallet,budget.last,"");
    }

    const assets = Array.isArray(data?.assets)
      ? data.assets.filter((asset) => asset && typeof asset === "object" && text(asset.name))
      : [];
    show("dl-assets-empty", assets.length === 0);
    setText("dl-assets-empty", data ? "还没有个人物品，慢慢添置就好" : "物品记录待更新");
    assets.forEach((asset) => {
      const item = document.createElement("li");
      item.className = "dl-asset";
      const icon = document.createElement("span");
      icon.className = "dl-asset-icon";
      icon.setAttribute("aria-hidden", "true");
      const assetIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      assetIcon.setAttribute("viewBox", "0 0 24 24");
      assetIcon.setAttribute("width", "16");
      assetIcon.setAttribute("height", "16");
      assetIcon.setAttribute("fill", "none");
      assetIcon.setAttribute("stroke", "currentColor");
      assetIcon.setAttribute("stroke-width", "1.5");
      assetIcon.setAttribute("stroke-linecap", "round");
      assetIcon.setAttribute("stroke-linejoin", "round");
      assetIcon.setAttribute("aria-hidden", "true");
      assetIcon.setAttribute("focusable", "false");
      const assetName = text(asset.name);
      let assetIconPath = "m3 7 9-4 9 4v10l-9 4-9-4Zm0 0 9 4 9-4m-9 4v10M7 5l10 4";
      if (/自行车|单车|脚踏车/.test(assetName)) {
        assetIconPath = "M8 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm14 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM5 16l4-8 5 8H5l8-8h3m3 8-4-11h-3M7 8h4";
      } else if (/游戏机|掌机|手柄/.test(assetName)) {
        assetIconPath = "M7 7h10c2 0 3 2 4 5l1 5c0 2-2 3-3 2l-4-3H9l-4 3c-1 1-3 0-3-2l1-5c1-3 2-5 4-5Zm0 3v4m-2-2h4m7-1h.01M18 13h.01";
      } else if (/书架|书柜/.test(assetName)) {
        assetIconPath = "M4 3h16v18M4 3v18m0-10h16M4 19h16M7 5v6m3-6v6m3-5 2 5m2-6v6M7 13v6m3-6v6m3-6v6m3-5 2 5";
      } else if (/舒适椅|椅|座椅|沙发/.test(assetName)) {
        assetIconPath = "M6 11V6a3 3 0 0 1 3-3h6a3 3 0 0 1 3 3v5M5 10a2 2 0 0 1 2 2v3h10v-3a2 2 0 0 1 4 0v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2Zm1 9v2m12-2v2";
      }
      const assetPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
      assetPath.setAttribute("d", assetIconPath);
      assetIcon.appendChild(assetPath);
      icon.appendChild(assetIcon);
      const name = document.createElement("strong");
      name.textContent = text(asset.name);
      item.append(icon, name);
      const lastUse = text(asset.last_use);
      if (lastUse) {
        const last = document.createElement("small");
        last.textContent = `最近使用：${lastUse}`;
        item.appendChild(last);
      }
      el("dl-assets").appendChild(item);
    });

    document.getElementById("dl-assets-hint")?.remove();
    if (assets.length > 0) {
      const hint = document.createElement("p");
      hint.id = "dl-assets-hint";
      hint.className = "dl-hint";
      hint.textContent = "角色会按需自主使用";
      el("dl-assets").after(hint);
    }

    const visibleEvents = recentEvents.filter((event) => text(event.text)).slice(0, 8);
    show("dl-events-empty", visibleEvents.length === 0);
    setText("dl-events-empty", data
      ? "生活的小片段，会慢慢留在这里"
      : "生活记录待更新");
    const positiveKinds = new Set(["positive", "happy", "joy"]);
    const soothingKinds = new Set(["negative", "sad", "low"]);
    visibleEvents.forEach((event) => {
      const item = document.createElement("li");
      item.className = "dl-event";
      const timeText = timestamp(event);
      if (timeText) {
        const time = document.createElement("span");
        time.className = "dl-event-time";
        time.textContent = timeText;
        item.appendChild(time);
      }
      const bubble = document.createElement("p");
      bubble.className = "dl-bubble";
      const kind = text(event.kind);
      if (positiveKinds.has(kind)) bubble.classList.add("dl-positive");
      if (soothingKinds.has(kind)) bubble.classList.add("dl-soothing");
      bubble.textContent = text(event.text);
      item.appendChild(bubble);
      if (nonnegative(event.cost) && event.cost > 0) {
        const costLabel = document.createElement("small");
        costLabel.className = "dl-event-cost";
        costLabel.textContent = `开销 ${money(event.cost)}`;
        item.appendChild(costLabel);
      }
      el("dl-events").appendChild(item);
    });

    renderDailyWardrobeCard();
  }

  function renderDailyWardrobeCard() {
    const calendar = el("dl-calendar"), journal = el("dl-journal");
    if (calendar) calendar.textContent = stateData?.calendar?.hint || "";
    if (journal) {
      const card = stateData?.journal;
      journal.hidden = !card;
      journal.replaceChildren();
      if (card) {
        journal.append(homeNode("strong", "睡前手账 · " + card.day));
        for (const line of card.lines) journal.append(homeNode("p", line));
        if (card.changes.length) journal.append(homeNode("small",card.changes.join("  ")));
        if (card.image_url?.startsWith("/media?")) {
          const img = document.createElement("img");
          img.src = card.image_url; img.alt = "今日留影"; img.loading = "lazy";
          journal.append(img);
        }
      }
    }
    const banner = el("dl-ootd-banner");
    const oSel = el("dl-ootd-select");
    const applyBtn = el("dl-ootd-apply");
    const list = el("dl-wardrobe-list");
    const catSel = el("dl-wardrobe-catalog");
    const buyBtn = el("dl-wardrobe-buy");
    if (!banner || !oSel || !list || !catSel) return;

    const w = stateData?.wardrobe || {};
    const ootd = w.ootd || stateData?.ootd || {};
    const owned = (Array.isArray(w.outfits) ? w.outfits : []).filter(o => o && (o.outfit_id || o.item_id));
    const catalog = (Array.isArray(w.outfit_catalog) ? w.outfit_catalog : []).filter(o => o && (o.outfit_id || o.item_id));
    const rawAcc = ootd.accessories;
    const accList = Array.isArray(rawAcc) ? rawAcc : (rawAcc && typeof rawAcc === "object" ? Object.values(rawAcc) : []);
    const accNames = accList.map(a => a?.name).filter(Boolean);
    const ootdName = ootd.outfit_name || ootd.outfit?.name || (owned[0]?.name || "待自动选装");
    const rainTag = ootd.rain_shield ? " · 🌧️防雨" : "";
    banner.textContent = `今日穿搭：${ootdName}${accNames.length ? " + " + accNames.join(" / ") : ""}${rainTag}`;

    oSel.replaceChildren();
    const selItems = owned.length ? owned : catalog.slice(0, 6);
    selItems.forEach(o => {
      const oid = o.outfit_id || o.item_id;
      const opt = new Option(o.name || oid, oid);
      if (oid === ootd.outfit_id) opt.selected = true;
      oSel.add(opt);
    });

    list.replaceChildren();
    owned.forEach(o => {
      const oid = o.outfit_id || o.item_id;
      const li = document.createElement("li");
      li.className = "dl-asset-item";
      const strong = document.createElement("strong");
      strong.textContent = (oid === ootd.outfit_id ? "✨ " : "") + (o.name || oid);
      const small = document.createElement("small");
      small.textContent = o.category || o.occasion || "日常";
      li.append(strong, small);
      list.appendChild(li);
    });
    if (!owned.length) {
      const empty = document.createElement("li");
      empty.className = "dl-asset-item";
      empty.textContent = "等待桌宠整理衣柜…";
      list.appendChild(empty);
    }

    const ownedIds = new Set(owned.map(o => o.outfit_id || o.item_id));
    catSel.replaceChildren();
    const unowned = catalog.filter(o => !ownedIds.has(o.outfit_id || o.item_id));
    (unowned.length ? unowned : catalog).forEach(o => {
      const oid = o.outfit_id || o.item_id;
      catSel.add(new Option(`${o.name || oid}（${o.category || "穿搭"}）`, oid));
    });

    const postWardrobe = async (path, body, okMsg) => {
      const base = (placesBase || "").replace(/\/$/, "");
      const res = await fetch(`${base}${path}`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) throw new Error(data.error || `HTTP ${res.status}`);
      showToast(okMsg);
      await loadAll();
    };

    if (applyBtn) {
      applyBtn.onclick = async () => {
        if (!oSel.value) return;
        try {
          await postWardrobe("/v240/wardrobe/ootd", {character_id: selectedId, outfit_id: oSel.value}, "已换装，下次出图自动生效");
        } catch (e) { showToast("换装失败：" + e.message); }
      };
    }
    if (buyBtn) {
      buyBtn.onclick = async () => {
        if (!catSel.value) return;
        try {
          await postWardrobe("/v240/wardrobe/acquire", {character_id: selectedId, item_id: catSel.value, item_kind: "outfit"}, "新衣已放进个人衣柜");
        } catch (e) { showToast("添置失败：" + e.message); }
      };
    }
  }

  function renderPartnerPanel(social, characterId) {
    const panel = el("partner-panel-title").closest(".partner-panel");
    const activeNode = el("partner-active");
    const eventsNode = el("partner-events");
    const relationsNode = el("partner-relations");
    const giftsNode = el("partner-gifts");

    panel.hidden = true;
    activeNode.textContent = "";
    activeNode.hidden = true;
    eventsNode.replaceChildren();
    relationsNode.replaceChildren();
    giftsNode.replaceChildren();
    el("partner-active-empty").hidden = false;
    el("partner-events-empty").hidden = false;
    el("partner-relations-empty").hidden = false;
    el("partner-gifts-empty").hidden = false;

    if (!social || typeof social !== "object" || social.enabled !== true) return;

    const isRecord = (value) =>
      value !== null && typeof value === "object" && !Array.isArray(value);
    const cleanText = (value) =>
      typeof value === "string" ? value.trim() : "";
    const peerName = (id) => {
      const name = companionName(String(id));
      return cleanText(name) || String(id);
    };
    const appendText = (parent, tag, className, text) => {
      const node = document.createElement(tag);
      node.className = className;
      node.textContent = text;
      parent.appendChild(node);
      return node;
    };
    const now = Date.now();
    const appendTime = (parent, value) => {
      const source = cleanText(value);
      if (!source) return;
      const timestamp = Date.parse(source);
      if (!Number.isFinite(timestamp)) return;

      const difference = now - timestamp;
      const absolute = Math.abs(difference);
      let label;
      if (absolute < 60000) {
        label = difference >= 0 ? "刚刚" : "即将";
      } else {
        let amount;
        let unit;
        if (absolute < 3600000) {
          amount = Math.floor(absolute / 60000);
          unit = "分钟";
        } else if (absolute < 86400000) {
          amount = Math.floor(absolute / 3600000);
          unit = "小时";
        } else {
          amount = Math.floor(absolute / 86400000);
          unit = "天";
        }
        label = `${amount} ${unit}${difference >= 0 ? "前" : "后"}`;
      }

      const date = new Date(timestamp);
      const node = appendText(parent, "time", "partner-date", label);
      node.dateTime = date.toISOString();
      node.title = date.toLocaleString("zh-CN");
    };

    const active = cleanText(social.active);
    if (active) {
      activeNode.textContent = active;
      activeNode.hidden = false;
      el("partner-active-empty").hidden = true;
    }

    const statusLabels = new Map([
      ["done", "已接受 ✓"],
      ["rejected", "已拒绝 ✗"],
      ["expired", "已过期 ○"],
    ]);
    const events = Array.isArray(social.events) ? social.events : [];
    events.forEach((event) => {
      if (!isRecord(event)) return;
      const text = cleanText(event.text);
      if (!text) return;

      const item = document.createElement("li");
      appendText(item, "p", "partner-event-text", text);
      const meta = document.createElement("div");
      meta.className = "partner-meta";
      if (statusLabels.has(event.status)) {
        appendText(
          meta,
          "span",
          `partner-status partner-status-${event.status}`,
          statusLabels.get(event.status),
        );
      }
      appendTime(meta, event.time);
      if (meta.childElementCount) item.appendChild(meta);
      eventsNode.appendChild(item);
    });
    el("partner-events-empty").hidden = eventsNode.childElementCount > 0;

    if (isRecord(social.relations)) {
      Object.entries(social.relations).forEach(([id, affection]) => {
        if (!id.trim() || !Number.isInteger(affection) ||
            affection < 0 || affection > 100) return;

        const item = document.createElement("li");
        item.className = "partner-relation";
        appendText(item, "span", "partner-peer", peerName(id));
        const filled = Math.round(affection / 20);
        const dots = appendText(
          item,
          "span",
          "partner-affection",
          "●".repeat(filled) + "○".repeat(5 - filled),
        );
        dots.setAttribute("role", "img");
        dots.setAttribute("aria-label", `好感度 ${affection} / 100`);
        dots.title = `好感度 ${affection} / 100`;
        relationsNode.appendChild(item);
      });
    }
    el("partner-relations-empty").hidden = relationsNode.childElementCount > 0;

    const gifts = Array.isArray(social.gifts) ? social.gifts : [];
    gifts.forEach((gift) => {
      if (!isRecord(gift)) return;
      const name = cleanText(gift.name);
      const from = typeof gift.from === "string"
        ? gift.from.trim()
        : Number.isSafeInteger(gift.from) ? String(gift.from) : "";
      if (!name || !from || from === String(characterId)) return;

      const item = document.createElement("li");
      item.className = "partner-gift";
      appendText(item, "span", "partner-direction", "↓ 已收到");
      appendText(item, "span", "partner-gift-name", name);
      appendText(
        item,
        "span",
        "partner-peer",
        cleanText(gift.from_name) || peerName(from),
      );

      const day = cleanText(gift.day);
      if (day) {
        appendText(item, "span", "partner-date", day);
      } else if (Number.isSafeInteger(gift.day) && gift.day >= 0) {
        appendText(item, "span", "partner-date", `第 ${gift.day} 天`);
      } else {
        appendTime(item, gift.time);
      }
      giftsNode.appendChild(item);
    });
    el("partner-gifts-empty").hidden = giftsNode.childElementCount > 0;

    panel.hidden = false;
  }

  async function refresh() {
    const version = ++refreshVersion;
    const cid = selectedId;
    el("refresh").disabled = true;
    try {
      const [mapResponse, stateResponse, settingsResponse] = await Promise.all([fetchJson("/map"), fetchJson(`/state?character_id=${encodeURIComponent(cid)}`), fetchJson("/settings")]);
      if (version !== refreshVersion) return;
      careerData = stateResponse.career_state ?? null;
      renderCareerPanel();
      if (!el("tab-economy").hidden && !economyData) loadManagement("economy");
      mapData = mapResponse;
      stateData = stateResponse;
      if (!planning) {
        for (const draft of [stateData.plan, stateData.tomorrow_plan]) {
          if (!draft?.date) continue;
          const key = draft.date + "/" + cid;
          if (!draft.locked && draft.review_feedback?.startsWith("待审 · ")) {
            planRetries.set(key, {date: draft.date, cid, review: true,
              issue: {stage: "审阅", reason: draft.review_feedback.slice(5)}});
          } else if (planRetries.get(key)?.review) planRetries.delete(key);
        }
        renderPlanRetries();
      }
      if (!el("tab-digital").hidden || !el("tab-settings").hidden) syncPhone();
      if (Array.isArray(stateData.unlocked_transports)) renderUnlocked(stateData.unlocked_transports);
      renderDailyLifePanel(stateResponse.daily_life);
      renderPartnerPanel(stateResponse.social, cid);
      applySettings(settingsResponse.settings);
      render();
    } catch (error) {
      if (version !== refreshVersion) return;
      el("source-badge").textContent = "暂时无法连接";
      el("source-badge").className = "source-badge demo";
      showToast(error.message || "接口暂时不可用");
    } finally {
      if (version === refreshVersion) el("refresh").disabled = false;
    }
  }

  function showToast(message) {
    const toast = el("toast");
    toast.textContent = message;
    toast.hidden = false;
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => { toast.hidden = true; }, 3600);
  }

  function hitAt(event) {
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    return {x, y, hit: [...lastPoints].reverse().find((point) => Math.hypot(point.x - x, point.y - y) < (point.isShop ? 18 : 17))};
  }

  function placeTip(event) {
    const {x, y, hit} = hitAt(event);
    const tip = el("map-tip");
    hoveredPoiId = hit?.poi.poi_id || hit?.poi.shop_id || null;
    if (!hit) { tip.hidden = true; draw(); return; }
    const category = categories[hit.poi.category] || {label: hit.poi.category || "其它", icon: "·"};
    tip.textContent = hit.isShop ? `今日小店：${safe(hit.poi.name)}` : `${safe(hit.poi.name)} · ${category.icon} ${category.label}`;
    const rect = canvas.getBoundingClientRect();
    tip.style.left = `${Math.max(8, Math.min(rect.width - 220, x + 12))}px`;
    tip.style.top = `${Math.max(8, y - 24)}px`;
    tip.hidden = false;
    draw();
  }

  function openPoiDialog(x, y, poi = null) {
    el("poi-id").value = poi?.poi_id || "";
    el("poi-x").value = String(Math.max(0, Math.min(1000, Math.round(x))));
    el("poi-y").value = String(Math.max(0, Math.min(1000, Math.round(y))));
    el("poi-name").value = poi?.name || "";
    el("poi-category").value = categories[poi?.category] ? poi.category : "other";
    el("poi-services").value = (poi?.services || []).join("，");
    el("poi-price-min").value = poi?.price_min ?? 0;
    el("poi-price-max").value = poi?.price_max ?? 0;
    el("poi-gifts").value = (poi?.gift_candidates || []).join("，");
    el("poi-indoor").checked = Boolean(poi?.is_indoor);
    el("poi-home").checked = Boolean(poi?.is_home || poi?.category === "home");
    el("poi-dialog-title").textContent = poi ? "编辑地点" : "设定一个地点";
    el("poi-coordinates").textContent = `地图坐标 ${Math.round(x)} / ${Math.round(y)}`;
    el("poi-delete").hidden = !poi;
    el("poi-dialog").showModal();
  }

  async function savePoi(event) {
    event.preventDefault();
    const payload = {poi: {poi_id: el("poi-id").value || undefined, name: el("poi-name").value.trim(), category: el("poi-category").value, is_indoor: el("poi-indoor").checked, norm_x: Number(el("poi-x").value), norm_y: Number(el("poi-y").value)}, set_home: el("poi-home").checked};
    payload.poi.services = el("poi-services").value.split(/[,，]/).map((v) => v.trim()).filter(Boolean);
    payload.poi.gift_candidates = el("poi-gifts").value.split(/[,，]/).map((v) => v.trim()).filter(Boolean);
    payload.poi.price_min = Number(el("poi-price-min").value);
    payload.poi.price_max = Number(el("poi-price-max").value);
    if (payload.poi.price_max < payload.poi.price_min) { showToast("最高价格不能低于最低价格"); return; }
    if (!payload.poi.name) { showToast("请先填写地点名称"); return; }
    try {
      const result = await postJson("/map/poi", payload);
      mapData = {city_map: result.city_map, demo_mode: result.demo_mode};
      el("poi-dialog").close();
      renderPoiList();
      draw();
      showToast("地点已保存");
    } catch (error) { showToast(error.message || "保存地点失败"); }
  }

  async function deletePoi() {
    const poiId = el("poi-id").value;
    if (!poiId) return;
    try {
      const result = await postJson("/map/poi/delete", {poi_id: poiId});
      mapData = {city_map: result.city_map, demo_mode: result.demo_mode};
      el("poi-dialog").close();
      renderPoiList();
      draw();
      showToast(result.deleted ? "地点已删除" : "这个地点已经不存在");
    } catch (error) { showToast(error.message || "删除地点失败"); }
  }

  let planning = false;
  const planRetries = new Map();

  function renderPlanRetries() {
    const box = el("plan-retries");
    box.replaceChildren();
    for (const {date, cid, review, issue} of planRetries.values()) {
      const button = document.createElement("button");
      button.type = "button";
      button.disabled = planning;
      button.textContent = date.slice(5) + " " + companionName(cid) + " · " +
        (review ? "待审" : issue.stage + "失败") + "（" + issue.reason + "） · " +
        (review ? "重新审阅" : "单独重试");
      button.onclick = () => generatePlan(date, cid, review);
      box.append(button);
    }
  }

  async function generatePlan(targetDate = "", cid = "", review = false) {
    if (planning) return;
    planning = true;
    const controls = [el("generate-plan"), el("generate-tomorrow")].filter(Boolean);
    controls.forEach(b => b.disabled = true);
    renderPlanRetries();
    const base = activeBase;
    const started = Date.now();
    setActionStatus("正在提交剧本任务…");
    try {
      const body = {
        character_ids: cid ? [cid] : ["hajimi", "dafeiyu", "gpt", "mang"],
        with_images: !review && Boolean(el("plan-with-images")?.checked),
        retry: Boolean(cid), review_only: review
      };
      if (targetDate) body.date = targetDate;
      const job = await postJson("/plan/start", body);
      if (!job.job_id) throw new Error("未收到任务编号，请检查城市服务版本");
      let misses = 0;
      while (true) {
        if (activeBase !== base) throw new Error("连接已切换，原服务仍可能在生成");
        let state;
        try {
          state = await fetchJson("/plan/status?id=" + encodeURIComponent(job.job_id));
          misses = 0;
        } catch (error) {
          if (++misses >= 3) throw new Error("暂时无法获取进度，请先刷新查看已保存的剧本");
          await new Promise(resolve => setTimeout(resolve, 1500));
          continue;
        }
        const {cid: who, stage} = state.progress || {};
        const label = (who ? companionName(who) + " · " : "") + (stage || "准备");
        if (state.status === "failed") throw new Error(label + "失败（" + state.error + "）");
        if (state.status === "completed") {
          const result = state.result;
          for (const id of result.requested) {
            const key = result.date + "/" + id;
            const issue = result.issues[id];
            if (issue) planRetries.set(key, {date: result.date, cid: id, issue,
              review: issue.stage === "审阅" && result.saved.includes(id)});
            else planRetries.delete(key);
          }
          const pending = result.saved.filter(id => result.issues[id]).length;
          renderPlanRetries();
          setActionStatus(result.date + " · 已保存 " + result.saved.length + "/" + result.requested.length +
            " 份剧本" + (Object.keys(result.preserved_until || {}).length ? " · 已保留当前及过去的安排" : "") + (pending ? "，其中 " + pending + " 份待审" : "") +
            (result.image_failed ? "，配图未全部完成" : result.images ? "，配图 " + result.images + " 张" : ""));
          await refresh();
          break;
        }
        setActionStatus((job.busy ? "已有任务进行中，本次未重复提交 · " : "") +
          label + " · " + Math.floor((Date.now() - started) / 1000) + " 秒");
        await new Promise(resolve => setTimeout(resolve, 1200));
      }
    } catch (error) {
      setActionStatus(error.message || "未能获取剧本结果，请刷新检查");
    } finally {
      planning = false;
      controls.forEach(b => b.disabled = false);
      renderPlanRetries();
    }
  }

  function setActionStatus(value) { el("action-status").textContent = value; }

  async function submitFeedback() {
    setActionStatus("正在提交微调意见…");
    try { await postJson("/plan/reject", {character_id: selectedId, feedback: el("feedback").value.trim()}); el("feedback-dialog").hidden = true; el("feedback").value = ""; setActionStatus("微调意见已记录"); }
    catch (error) { setActionStatus(error.message || "提交失败"); }
  }

  async function backup() {
    setActionStatus("正在准备异地备份…");
    try { const result = await postJson("/backup", {}); setActionStatus(`备份已完成：${safe(result.backup_path, "已交给引擎")}`); }
    catch (error) { setActionStatus(error.message || "备份失败"); }
  }

  async function autoImport() {
    el("auto-import").disabled = true;
    try {
      const result = await postJson("/map/auto_import", {address_or_city: el("import-address").value.trim(), radius_km: Number(el("import-radius").value), amap_web_key: el("amap-key").value.trim()});
      mapData = {city_map: result.city_map, demo_mode: result.demo_mode};
      renderPoiList();
      draw();
      showToast("地图已抓图入库并刷新");
    } catch (error) { showToast(error.message || "导图失败"); }
    finally { el("auto-import").disabled = false; }
  }

  async function saveSettings() {
    const patch = {
      enable_comfy_render: Boolean(el("enable-comfy")?.checked),
      enable_ai_autonomy: Boolean(el("enable-ai-autonomy")?.checked),
      rain_to_indoor: el("rain-to-indoor").checked,
      image_window_start: el("image-window-start").value,
      image_window_end: el("image-window-end").value,
      auto_fill_images: el("auto-fill-images").checked,
      prepare_images_with_plan: Boolean(el("plan-with-images")?.checked),
      model_family: el("model-family").value,
      companion_profiles: {
        hajimi: {name: el("name-hajimi")?.value.trim() || "哈基米", sprite: el("sprite-hajimi-choice")?.value || "coo_pet"},
        dafeiyu: {name: el("name-dafeiyu")?.value.trim() || "大肥鱼", sprite: el("sprite-dafeiyu-choice")?.value || "whale_pet"},
        gpt: {name: el("name-gpt")?.value.trim() || "GPT", sprite: el("sprite-gpt-choice")?.value || "dragon_pet"},
        mang: {name: el("name-mang")?.value.trim() || "芒", sprite: el("sprite-mang-choice")?.value || "mang_pet"},
      },
    };
    try { const result = await postJson("/settings", {patch}); applySettings(result.settings); render(); showToast("伙伴与可视化设置已保存"); }
    catch (error) { showToast(error.message || "设置保存失败"); }
  }

  let phoneData = null, phoneTarget = null, phoneVersion = 0, phoneBusy = false;
  const phoneSwitches = document.querySelectorAll(".phone-power");
  function renderPhone(data, error = "") {
    const vid = el("video-url");
    if(data && (phoneData?.review_scope!==data.review_scope||phoneData?.vision_scope!==data.vision_scope)){
      for(const id of ["video-review","video-link","video-mix","video-media","video-cloud"])el(id).checked=false;
    }
    if (!data || phoneData?.character_id !== data.character_id) {
      vid.value = "";
      el("video-trial").open = false;
      el("video-auto").checked = false;
      el("video-review").checked = false;
      el("video-proof").open = false;
    }
    const queued = data?.video_active || data?.video_queue;
    vid.disabled = phoneBusy || !data?.enabled || !!queued || data.attempts >= (data.film?.daily||2) || !("video_queue" in data);
    const auto = el("video-auto");
    auto.disabled = vid.disabled || !data?.video_discovery;
    if (queued) auto.checked = queued === "auto-bili";
    vid.hidden = el("video-label").hidden = auto.checked;
    el("video-explain").hidden = !auto.checked;
    el("video-once").textContent = auto.checked ? "授权搜索并试播一次" : "授权试播一次";
    el("video-once").disabled = vid.disabled;
    el("video-review").disabled = vid.disabled || !data?.video_configured;
    if (queued || !data?.video_configured) el("video-review").checked = false;
    const media = el("video-media");
    media.disabled = !el("video-review").checked || el("video-review").disabled || !("local_media" in (data || {}));
    el("video-media-row").hidden = el("video-media-info").hidden = media.disabled;
    if (media.disabled || queued || media.dataset.owner !== selectedId) media.checked = false;
    media.dataset.owner = selectedId;
    const cloud = el("video-cloud");
    cloud.disabled = media.disabled || !data?.cloud_ready;
    el("video-cloud-row").hidden = el("video-cloud-info").hidden = cloud.disabled;
    if (cloud.disabled || queued || cloud.dataset.owner !== selectedId) cloud.checked = false;
    cloud.dataset.owner = selectedId;
    const mix = el("video-mix");
    mix.disabled = cloud.disabled || !("combined" in (data || {}));
    if (mix.disabled || queued || mix.dataset.owner !== selectedId) mix.checked = false;
    mix.dataset.owner = selectedId;
    el("video-mix-row").hidden = el("video-mix-info").hidden = mix.disabled;
    if (mix.checked) {
      media.disabled = cloud.disabled = true;
      media.checked = cloud.checked = false;
      for (const id of ["video-media-row","video-media-info","video-cloud-row","video-cloud-info"]) el(id).hidden = true;
    }
    el("video-link-row").hidden = el("video-link-info").hidden = !el("video-review").checked || !("video_link" in (data || {}));
    el("video-link").disabled = el("video-link-row").hidden || el("video-review").disabled;
    if (!el("video-review").checked || queued) el("video-link").checked = false;
    el("video-privacy").textContent = queued
      ? (data?.combined ? "本次已授权综合理解（按档位最多 1 / 4 / 8 帧）" + (data.video_link ? "和心情回忆联动" : "") : data?.cloud_frame ? "本次已授权云端看图" + (data.local_media ? "和本机转写" : "") + (data.video_link ? "及心情回忆联动" : "") : data?.local_media ? "本次已授权本机语音转写" + (data.video_link ? "和心情回忆联动" : "") : data?.video_link ? "本次已授权文字分析和心情回忆联动" : data?.video_review ? "本次已授权文字分析" : "本次仅记录播放")
      : data?.video_configured ? "默认仅将实播字幕或画面识字发给所选云端文字模型。可另选本机转写或云端看图。每次最多发送 360 字。"
      : "主端尚未配置可用的观后感模型，可仅试播。";
    el("video-cancel").disabled = phoneBusy || !queued;
    el("video-state").textContent = queued
      ? (data.video_active ? "进行中 · " : "等待空闲时段 · ") + (queued === "auto-bili" ? "自主选片" : queued)
      : data?.attempts >= (data?.film?.daily||2) ? "今日额度已用完" : "未安排试播";
    const rec = data?.video_record;
    el("video-record").hidden = !rec;
    el("video-feedback").hidden = !rec?.feedback;
    el("video-feedback").textContent = rec?.feedback || "";
    el("video-choice").hidden = !rec?.query;
    el("video-choice").textContent = rec?.query ? "搜索「" + rec.query + "」 · " + rec.why +
      (rec.title ? "。从 " + rec.matches + " 条候选中选了《" + rec.title + "》" : "") : "";
    const note = rec?.note;
    const ev = note?.evidence;
    el("video-note").hidden = !note;
    el("video-kind").textContent = note?.notice || (ev ? (note.model || "观后感模型")+" · " + note.source + (note.sources ? " · " + note.sources.join("、") + " · 采用 " + note.frames + " 帧" : "") : "");
    el("video-summary").textContent = note?.summary || "";
    el("video-thought").textContent = note?.thought ? "“" + note.thought + "”" : "";
    el("video-proof").hidden = !ev;
    el("video-evidence").textContent = ev ? (ev.kind ? ev.kind + " · " : "") + ev.from.toFixed(1) + " 秒附近 · " + ev.content : "";
    el("video-limit").textContent = ev ? "基于片段文字，识别与理解可能有误。" : "仅记录实际播放区间。";
    const total = list => (list || []).reduce((n,[a,b]) => n+b-a,0).toFixed(1);
    el("video-result").textContent = rec ? (rec.key ? rec.key + " · " : "") + (rec.error || "本次播放 " + total(rec.last) + " 秒") : "";
    el("video-ranges").textContent = rec?.ranges?.length ? "累计去重 " + total(rec.ranges) + " 秒 · " +
      rec.ranges.map(([a,b])=>a.toFixed(1)+"–"+b.toFixed(1)+" 秒").join("，") : "";
    const interest = el("phone-interest");
    if (!data || phoneData?.character_id !== data.character_id || !interest.dataset.dirty) {
      interest.value = data?.interests || "";
      delete interest.dataset.dirty;
    }
    phoneData = data;
    if (!data) resetDevices();
    renderShelf(data);
    renderPc(data);
    renderInvites(data);
    el("phone-name").textContent = (el("character").selectedOptions[0]?.text || selectedId) + "的手机";
    const intentLabel = {read:"想读点东西",video:"想看视频",game:"想玩游戏",invite:"想约伙伴"}[data?.leisure_choice];
    el("phone-status").textContent = error || ((intentLabel ? "自主选择 · "+intentLabel+" ｜ " : "") + (data?.status || "正在读取设备"));
    el("phone-time").textContent = data?.video_active ? "最多 90 秒" : data?.active ? "本次还剩 " + Math.ceil(data.remaining / 60) + " 分钟" : "";
    el("phone-window").textContent = data?.free_seconds ? "当前空闲还剩 " + Math.ceil(data.free_seconds / 60) + " 分钟" : "";
    el("phone-note").textContent = error;
    el("phone-mode").textContent = queued ? "视频 · 单次授权" : data?.online_access ? "网页阅读 · 已授权" : "离线模式";
    el("phone-online").checked = !!data?.online_access;
    el("phone-online").disabled = !data?.enabled || phoneBusy;
    const picker = el("phone-topic");
    picker.replaceChildren(new Option("轮流阅读","auto"), new Option("按兴趣探索","explore"));
    for (const [id, name] of Object.entries(data?.sources || {})) picker.add(new Option(name,id));
    picker.value = data?.topic || "auto";
    picker.disabled = !data?.enabled || phoneBusy;
    el("interest-row").hidden = picker.value !== "explore" && !auto.checked;
    interest.disabled = el("save-interest").disabled = picker.disabled;
    el("phone-reflect").disabled = !data?.online_access || !data?.read_scope || phoneBusy;
    el("phone-reflect").checked = !!data?.reflect;
    el("phone-budget").textContent = "今日已尝试 " + (data?.attempts || 0) + " / "+(data?.film?.daily||2);
    renderFilmBook(data);
    el("phone-guard").textContent = data?.starpost_guard ? "已关联星邮状态，忙碌时暂缓阅读。" : "未关联星邮。若另有 B 站浏览任务，建议先配置星邮目录。";
    const article = data?.article;
    el("reading-card").hidden = !article;
    el("reading-why").textContent = article?.query ? "搜索「" + article.query + "」 · " + article.why : "";
    el("reading-notes").hidden = !article?.thought && !article?.note_error;
    el("reading-summary").textContent = article?.summary || article?.note_error || "";
    el("reading-thought").textContent = article?.thought || "";
    el("reading-cite").hidden = !article?.evidence;
    el("reading-evidence").textContent = article?.evidence || "";
    el("reading-title").textContent = article?.error || article?.title || (article ? data.sources[article.page] : "");
    el("reading-text").textContent = article?.excerpt || "";
    el("reading-meta").textContent = article ? (article.error ? "读取失败" : "原文片段") + " · " + new Date(article.at*1000).toLocaleString() : "";
    const link = el("reading-source");
    link.removeAttribute("href");
    link.hidden = !article?.url?.startsWith("https://");
    if (!link.hidden) link.href = article.url;
    el("phone-forget").disabled = phoneBusy;
    phoneSwitches.forEach(box => {
      box.checked = Boolean(data?.enabled);
      box.disabled = !data || phoneBusy;
    });
    el("phone-stop").disabled = !data?.active || phoneBusy;
    updateDesk(error);
  }
  const bay=el("bay"), sheet=el("bay-permit");
  let selectedGame=null, pendingAccess=null;
  const pages={phone:"home",tv:"room",pc:"library"}, offsets={};
  const icons={
    phone:"M6 2h12v20H6zM11 18h2",tv:"M2 4h20v14H2zM8 22h8",pc:"M4 4h16v13H4zM2 20h20",
    read:"M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5Q17 3 12 6v14",
    video:"M3 6h18v15H3zM8 2l4 4 4-4M8 12v2m8-2v2",shelf:"M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z",
    me:"M8 8a4 4 0 1 0 8 0 4 4 0 1 0-8 0M4 21a8 7 0 0 1 16 0",
    invite:"M2 5h20v15H2zM2 6l10 8L22 6",diary:"M6 3h14v18H6zM3 7h5m-5 5h5m-5 5h5M12 8h4",
    home:"M2 11l10-9 10 9M5 9v12h5v-7h4v7h5V9",room:"M3 4h18v16H3zM10 9v6l5-3z",
    library:"M7 6h10q4 0 5 12-1 4-6-2H8q-5 6-6 2Q3 6 7 6M6 11h4M8 9v4m7-1h.2m2-2h.2",
    history:"M3 20h18M5 16v-5m7 5V4m7 12V8",prefs:"M3 7h7m4 0h7M3 17h12m4 0h2M10 5h4v4h-4zM15 15h4v4h-4z"
  };
  const names={home:"首页",read:"阅读",video:"视频",me:"我",shelf:"收藏",invite:"邀约",diary:"手记",room:"放映室",tv:"电视",pc:"电脑",library:"游戏库",history:"战绩",prefs:"偏好"};
  function glyph(key){
    return '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="'+icons[key]+'"/></svg>';
  }
  function deviceSummary(data){
    const n=data?.attempts;
    return {status:!data?"未知":!data.enabled?"未启用":data.online_access?"已授权":"未授权",
      quota:Number.isInteger(n)&&n>=0?Math.max(0,(data?.film?.daily||2)-n)+" 次":"未知"};
  }
  function updateDesk(error=""){
    const data=phoneData, summary=deviceSummary(data), pane=bay.dataset.pane;
    el("bay-access").textContent=summary.status;
    el("bay-quota").textContent=summary.quota;
    el("desk-message").textContent=error ||
      (["invite","diary"].includes(pane)&&el("invite-box").hidden?"伙伴邀约与手记暂不可用，请检查数字生活开关。":
       pane==="shelf"&&!data?.shelf?"暂无收藏数据。":
       pane==="read"&&!data?.online_access?"网页阅读未授权，可在「我」中开启。":
       pane==="video"&&!data?.enabled?"请先在「我」中启用数字生活。":"");
    bay.querySelectorAll("button[data-app]").forEach(b=>{
      const k=b.dataset.app;
      b.setAttribute("aria-pressed",String(k===pane));
      b.disabled=k==="pc"&&!data?.pc;
      const state=!data?.enabled?"关":k==="read"&&!data.online_access?"待确认":
        k==="video"&&!data.video_active&&!data.video_queue?"待确认":
        k==="pc"&&!data.pc?.enabled?"关":k==="diary"&&el("diary-mode").value==="off"?"关":
        k==="invite"&&el("invite-mode").value==="off"?"关":"开";
      b.dataset.state=state;
      b.title=b.closest("#desk-apps")&&bay.dataset.device==="phone"?b.textContent+" · "+state:b.textContent;
    });
  }
  function openPane(key){
    pages[bay.dataset.device]=bay.dataset.pane=key;
    bay.querySelectorAll("[data-view]").forEach(n=>n.classList.toggle("bay-away",!n.dataset.view.split(" ").includes(key)));
    if(key==="video")el("video-trial").open=true;
    if(key==="shelf")el("life-shelf").open=true;
    el("bay-body").scrollTop=0;
    updateDesk();
  }
  function launch(key){
    if(key==="tv"||key==="pc")return showDevice(key==="pc",key==="tv");
    const data=phoneData;
    if(data&&!phoneBusy&&bay.dataset.device==="phone"&&
      ((!data.enabled&&["read","video","invite","diary"].includes(key))||(key==="read"&&!data.online_access))){
      const web=data.enabled;
      pendingAccess={key,web,cid:selectedId,version:phoneVersion};
      el("permit-title").textContent=web?"允许真实网页阅读？":"启用数字生活？";
      el("permit-info").textContent=web?"空闲时会访问公开站点，站点可见网络出口。兴趣探索只向中文维基发送预设主题词。与视频共用档位额度，网页每天最多两次。":"仅为当前伙伴开启数字生活。网页阅读和视频需要另行授权。";
      el("permit-label").textContent=web?"允许这位伙伴阅读网页":"启用这位伙伴的数字生活";
      el("permit-toggle").checked=false;
      el("permit-yes").disabled=true;
      sheet.showModal();
    }else openPane(key);
  }
  el("permit-toggle").onchange=e=>el("permit-yes").disabled=!e.target.checked;
  function resolvePermit(allow){
    const p=pendingAccess;
    pendingAccess=null;
    sheet.close();
    if(!p||p.cid!==selectedId||p.version!==phoneVersion)return;
    openPane(p.key);
    if(allow&&el("permit-toggle").checked&&!phoneBusy)syncPhone(p.web?"online":"enable");
  }
  el("permit-no").onclick=()=>resolvePermit(false);
  el("permit-yes").onclick=()=>resolvePermit(true);
  sheet.oncancel=()=>{pendingAccess=null;};
  function menu(id,keys){
    const nav=el(id);
    nav.replaceChildren();
    nav.hidden=!keys.length;
    for(const k of keys){
      const b=document.createElement("button");
      b.type="button";b.dataset.app=k;
      b.innerHTML="<i>"+glyph(k)+"</i>"+(id==="desk-apps"&&k==="me"?"权限":names[k]);
      b.onclick=()=>launch(k);
      nav.append(b);
    }
  }
function validate(raw) {
  const games = ["garden", "beacon", "beat"];
  const exact = (value, keys) =>
    value !== null &&
    typeof value === "object" &&
    Object.getPrototypeOf(value) === Object.prototype &&
    Reflect.ownKeys(value).length === keys.length &&
    keys.every(key => {
      const d = Object.getOwnPropertyDescriptor(value, key);
      return d && d.enumerable && Object.hasOwn(d, "value");
    });
  const integer = (value, max) =>
    Number.isInteger(value) && value >= 0 && value <= max;

  if (!exact(raw, ["schema", "favorite", "saves"])) return false;
  if (raw.schema !== "city-pc/1") return false;
  if (!["auto", ...games].includes(raw.favorite)) return false;
  if (!exact(raw.saves, games)) return false;

  return games.every(game => {
    const save = raw.saves[game];
    return exact(save, ["rounds", "wins", "best"]) &&
      integer(save.rounds, 1000000) &&
      integer(save.wins, save.rounds) &&
      integer(save.best, 100);
  });
}
function renderPort(root,pc,send,busy){
  const box=root.querySelector("textarea"), preview=root.querySelector("[data-port=preview]");
  const btn=k=>root.querySelector("[data-port="+k+"]");
  const copy=btn("copy"),apply=btn("apply"),undo=btn("undo");
  const before=pc.portable, blocked=busy||pc.enabled||pc.active||pc.games.some(g=>g.progress>0);
  undo.hidden=!pc.canUndo;
  undo.disabled=!!blocked;
  copy.disabled=!before;
  copy.onclick=async()=>{
    const text=JSON.stringify(before);
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent="已复制 ✓";
      setTimeout(()=>copy.textContent="复制 JSON",2000);
    }catch{
      box.value=text; box.select(); apply.disabled=true;
      preview.textContent="请手动复制选中的存档。";
    }
  };
  function check(){
    apply.disabled=true;
    const hint=blocked?"请先完成对局并关闭游戏。":"";
    if(!box.value.trim()){preview.textContent=hint;return;}
    try{
      const data=JSON.parse(box.value);
      if(!validate(data))throw Error();
      const sum=x=>Object.values(x.saves).reduce((n,g)=>n+g.rounds,0);
      const same=before.favorite===data.favorite && Object.keys(before.saves).every(k=>
        ["rounds","wins","best"].every(f=>before.saves[k][f]===data.saves[k][f]));
      preview.textContent="检测到 3 款游戏 · "+sum(data)+" 局，当前 "+sum(before)+" 局。"+
        (same?"存档相同。":hint);
      apply.disabled=!!blocked||same;
      apply.onclick=()=>{
        if(apply.disabled || !confirm("替换当前角色的累计战绩和偏好？仅保留最近一次导入前的备份。"))return;
        apply.disabled=true;
        send("pc_import",{before,data});
      };
    }catch{preview.textContent="内容无法识别，请重新粘贴。";}
  }
  undo.onclick=()=>{
    if(!undo.disabled && confirm("恢复当前角色上次导入前的战绩和偏好？")){
      undo.disabled=true;
      send("pc_undo",{before});
    }
  };
  box.oninput=check;
  check();
}
  function resetDevices(){
    el("pc-port").open=false;
    el("pc-port").querySelector("textarea").value="";
    if(sheet.open)sheet.close();
    pendingAccess=selectedGame=null;
    el("game-detail").replaceChildren();
    el("life-shelf").open=false;
    Object.assign(pages,{phone:"home",tv:"room",pc:"library"});
    for(const key of Object.keys(pages))offsets[key]=0;
    el("bay-body").scrollTop=0;
  }
  function showDevice(pc,tv=false){
    const device=tv?"tv":pc?"pc":"phone";
    offsets[bay.dataset.device]=el("bay-body").scrollTop;
    bay.dataset.device=device;
    for(const key of Object.keys(pages))el("show-"+key).setAttribute("aria-pressed",String(device===key));
    el("phone-scene").hidden=pc||tv;
    el("pc-desk").hidden=!pc;
    el("device-home").hidden=pc;
    el("bay-brand").textContent=tv?"客厅影院":"";
    menu("desk-apps",tv?["room","invite","diary"]:pc?[]:["read","video","shelf","me","invite","diary","tv","pc"]);
    menu("bay-dock",pc?["library","history","prefs","room","invite","diary"]:tv?[]:["home","video","read","me"]);
    renderInvites(phoneData);
    openPane(pages[device]);
    el("bay-body").scrollTop=offsets[device]||0;
  }
  for(const key of Object.keys(pages)){
    const b=el("show-"+key);
    b.insertAdjacentHTML("afterbegin",glyph(key));
    b.onclick=()=>showDevice(key==="pc",key==="tv");
  }
  for(const id of ["device-switch","desk-apps","bay-dock"]){
    el(id).onkeydown=e=>{
      const step={ArrowUp:-1,ArrowLeft:-1,ArrowDown:1,ArrowRight:1}[e.key];
      if(!step)return;
      e.preventDefault();
      const btns=[...el(id).querySelectorAll("button:not(:disabled)")];
      const stride=id==="desk-apps"&&bay.dataset.device==="phone"&&["ArrowUp","ArrowDown"].includes(e.key)?4:1;
      btns[(btns.indexOf(e.target)+step*stride+btns.length)%btns.length]?.focus();
    };
  }
  showDevice(false);

  el("pc-power").onchange = e => syncPhone(e.target.checked ? "pc_on":"pc_off");
  el("pc-link").onchange = e => syncPhone(e.target.checked ? "pc_link":"pc_unlink");
  el("pc-fav").onchange = e => syncPhone("pc_auto",e.target.value);
  el("pc-cancel").onclick = () => syncPhone("pc_cancel");
  el("pc-stop").onclick = () => syncPhone("stop");
  el("pc-reset").onclick = () => {
    if (confirm("结束本局并清除当前伙伴的全部游戏进度、偏好、预约和战绩？手机收藏会保留。")) syncPhone("pc_reset");
  };

  const pcArt = {
    garden:'<path d="M0 102 Q58 35 147 85 T300 59 V135 H0Z" fill="#5ba888"/><path d="M0 116 Q85 145 174 90 T300 91 V140 H0Z" fill="#316d68"/><path d="M105 109V58L151 22 197 58V109Z" fill="#f4ffdf85" stroke="ivory" stroke-width="4"/><path d="M151 23V108 M104 59H198 M125 108V44 M177 108V44" stroke="ivory" stroke-width="3"/><g fill="#ffd57e"><circle cx="92" cy="93" r="13"/><circle cx="213" cy="105" r="17"/><circle cx="137" cy="108" r="10"/></g><g fill="#ffada0"><circle cx="114" cy="100" r="13"/><circle cx="183" cy="111" r="16"/></g>',
    beacon:'<circle cx="215" cy="44" r="28" fill="#f8df9f"/><ellipse cx="215" cy="44" rx="47" ry="8" transform="rotate(-22 215 44)" fill="none" stroke="#fff1cf" stroke-width="3"/><path d="M0 110L54 78 130 101 193 82 300 115V140H0Z" fill="#585688"/><path d="M0 130L84 93 198 120 300 92V140H0Z" fill="#322e61"/><path d="M85 56L8 26V66Z" fill="#fff0cb70"/><path d="M72 107L81 61H98L107 107Z" fill="#fff2d8"/><path d="M80 60V44H99V60Z" fill="#ffcc60"/><path d="M74 45L89 31 105 45Z M76 81H102" stroke="#e97785" stroke-width="7" fill="#e97785"/><path d="M26 87l5-11 4 11-4 9Z M151 36l4-11 4 11-4 10Z M257 78l4-11 4 11-4 10Z" fill="white"/>',
    beat:'<path d="M0 108V68H37V44H69V94H208V59H240V27H274V59H300V140H0Z" fill="#874d76"/><path d="M0 124Q61 82 149 119T300 105" fill="none" stroke="#ffc795" stroke-width="5"/><g stroke="#fff2ca" stroke-width="8" stroke-linecap="round"><path d="M117 90V40L180 24V74" fill="none"/><path d="M18 80V91 M51 56V68 M223 74V86 M256 44V53"/></g><g fill="#fff2ca"><ellipse cx="106" cy="91" rx="15" ry="11"/><ellipse cx="169" cy="76" rx="15" ry="11"/></g>'
  };
  function renderWatchChat(id,card) {
    const box=el(id);
    box.replaceChildren();
    box.hidden=!card?.talk?.length;
    if(box.hidden) return;
    let phase="";
    for(const row of card.talk){
      if(phase!==row.phase){
        phase=row.phase;
        const heading=document.createElement("strong");
        heading.textContent=phase==="watch"?"观影悄悄话":"散场聊两句";
        box.append(heading);
      }
      const line=document.createElement("div"), label=document.createElement("b");
      label.textContent=row.name+(row.source==="model"?" · 模型":" · 模拟")+(row.tone?" · "+row.tone:"")+(row.target?" 回 "+row.target:"");
      const time=document.createElement("small");
      time.textContent=phase==="watch"?row.at+" 秒":"";
      line.append(label,time,document.createTextNode(row.text));
      const reason={no_caption:"没有可用字幕",not_ready:"同伴未就绪",expired:"请求已失效",
        timeout:"等待超时",error:"模型调用失败",empty:"模型未返回内容",skip:"模型选择跳过",
        filtered:"回复未通过检查",repeat:"与上文重复"}[row.reason];
      if(row.source==="local" && reason){
        const why=document.createElement("small");
        why.style.gridColumn="1 / -1";
        why.textContent=reason+"，使用本地短句";
        line.append(why);
      }
      box.append(line);
    }
    const hint=document.createElement("small");
    hint.textContent="仅在本次邀约内展示 · 模拟为本地短句";
    box.append(hint);
  }

  function renderRoom(data) {
    const room=el("movie-room"), tv=el("show-tv").getAttribute("aria-pressed")==="true";
    room.hidden=!tv && el("pc-desk").hidden;
    if(room.hidden) return;
    const place=tv?"tv":"pc", info=data?.social, card=info?.card;
    room.dataset.place=place;
    const choice=el("cinema-mode");
    choice.value=info?.cinema || "off";
    choice.disabled=phoneBusy || !data?.enabled || !data.online_access || !info ||
      info.mode==="off" || (card?.status==="screening" && choice.value==="off");
    el("cinema-hint").textContent=!data?.online_access?"先在手机页开启联网，才能自主约看。":
      "每人每天最多一场自主放映，按兴趣决定。仅使用近 24 小时看过的影片。";
    choice.onchange=()=>{
      const value=choice.value;
      choice.value=info.cinema;
      if(value!=="off" && card?.status==="screening")return;
      if(value!=="off" && !window.confirm("允许这位伙伴在所选设备自主邀请和赴约？每场会播放一次公开视频并占用一次额度。若全员开启模型接话，还会发送短字幕及上句评论给各自模型。"))return;
      syncPhone("cinema_mode",value);
    };
    renderWatchChat("movie-chat",card?.members && card.room===place ? card : null);
    const seats=el("movie-seats"), note=el("movie-note"), buttons=el("movie-buttons");
    const sameOwner=room.dataset.owner===data?.character_id;
    const choosing=sameOwner && room.querySelector("details[open]");
    const selected=sameOwner?[...room.querySelectorAll("input:checked")].map(x=>x.value):[];
    room.dataset.owner=data?.character_id || "";
    seats.replaceChildren();buttons.replaceChildren();
    el("movie-title").textContent=tv?"客厅电视":"卧室电脑";
    const button=(text,fn)=>{
      const b=document.createElement("button");b.type="button";b.disabled=phoneBusy;
      b.textContent=text;b.onclick=fn;buttons.append(b);return b;
    };
    if(!data?.enabled || !info || info.mode==="off"){
      note.textContent="请先在手机页开启数字生活与伙伴邀约。";return;
    }
    const portrait=id=>{
      const img=document.createElement("img");
      img.alt="";img.width=40;img.height=40;
      img.src=customImage(id).src || spriteUrlForChoice(companionSprite(id),true);
      return img;
    };
    const live=card && ["pending","accepted","started","finishing","screening"].includes(card.status);
    if(card?.members && card.room===place) {
      const labels={left:"已单独离席",pending:"等候回应",accepted:"全员已同意，等待共同空闲",screening:"正在一起看",ended_early:"放映中止",declined:"伙伴婉拒，本次散场",cancelled:"已取消",together:"共同看过 "+(card.seconds||0)+" 秒"};
      el("movie-title").textContent=tv?"客厅电视":card.peer+"的卧室电脑";
      note.textContent=(card.automatic?"自主约看 · ":"")+card.key+" · "+labels[card.status]+(card.quiet?" · 有伙伴离席，已停止讨论":"");
      card.members.forEach((id,i)=>{
        const seat=document.createElement("span");
        const yes=card.accepted.includes(id);
        seat.dataset.ready=String(yes);
        const label=document.createElement("b");
        label.textContent=card.names[i];
        const state=document.createElement("small");
        state.textContent=card.status==="left"?(id===data.character_id?"已离席":"原同伴"):card.status==="together"?"一起看过":card.status==="screening"?"观影中":
          !live?"已散场":id===card.sender?"发起人":yes?"✓ 已同意":"等待回应";
        seat.append(portrait(id),label,state);
        seats.append(seat);
      });
      if(card.status==="pending" && !card.accepted.includes(data.character_id)){
        button("同意本次放映",()=>syncPhone("party_watch",card.id));
        button("婉拒",()=>syncPhone("invite_decline",card.id));return;
      }
      if(live){
        if(card.status==="screening"){
          if(info.can_leave)button("单独离席",()=>syncPhone("cinema_leave",card.id));
          button("停止放映",()=>syncPhone("video_cancel"));
        }
        else button("取消放映",()=>syncPhone("invite_cancel",card.id));
        return;
      }
    } else if(live) {
      note.textContent=card.members?"请到"+(card.room==="tv"?"客厅电视":"卧室电脑")+"查看邀请。":"已有其他邀约。";return;
    } else note.textContent="选择两到三位伙伴。";
    if(!tv && !data.pc.enabled){note.textContent+=" 请先开启电脑。";return;}
    if(!info.shareable || !data.video_record?.key){note.textContent+=" 需先有 24 小时内的有效试播记录。";return;}
    if(info.peers.length<2){note.textContent+=" 还需要至少两位已开启数字生活和邀约的伙伴。";return;}
    const key=data.video_record.key;
    const launch=button("发起放映",()=>{
      const guests=[...room.querySelectorAll("input:checked")].map(x=>x.value);
      if(guests.length<2||guests.length>3)return;
      if(window.confirm("邀请 "+guests.length+" 位伙伴在"+(tv?"客厅电视":"自己的卧室电脑")+"同屏试播 "+key+"？全员同意后各用一次额度。"))
        syncPhone("party_send",{guests,room:place,key});
    });
    const count=()=>{
      const n=room.querySelectorAll("input:checked").length;
      launch.disabled=phoneBusy||n<2||n>3;
      launch.textContent="发起放映 · 已选 "+n+" 位伙伴";
    };
    for(const peer of info.peers){
      const label=document.createElement("label"), check=document.createElement("input");
      check.type="checkbox";check.value=peer.id;check.checked=selected.includes(peer.id);check.onchange=count;
      label.append(check,portrait(peer.id),document.createTextNode(peer.name));seats.append(label);
    }
    if(card?.members && card.room===place){
      const next=document.createElement("details"), heading=document.createElement("summary");
      heading.textContent="再约一场";
      next.open=!!choosing;
      next.append(heading,...seats.querySelectorAll("label"),launch);
      buttons.append(next);
    }
    count();
  }
  function renderDiary(data) {
    const mode=el("diary-mode"), list=el("diary-list"), current=data.diary_mode || "off";
    mode.value=current;
    mode.disabled=phoneBusy || !("diary_mode" in data);
    const playing=data.social?.card?.status==="screening";
    for(const option of mode.options)option.disabled=playing && option.value!=="off";
    mode.onchange=()=>{
      const next=mode.value;
      mode.value=current;
      if(next==="off" && !confirm("关闭并清除此角色的本地观影手记？已送达情绪中枢的记录和原邀约卡不受影响。"))return;
      if(next==="link" && !confirm("允许此角色将明确的个人感受作为低档事件发给本机情绪中枢？管理员私聊问起时，聊天模型可参考同伴、分集、时长、主题和本人的情绪标签。不会从手记转发原台词或字幕。"))return;
      syncPhone("diary_mode",next);
    };
    el("diary-hint").textContent=current==="off"?"单独开启后，记录这位伙伴的同屏经历和个人感受。":
      "只保留近 24 小时的手记。模拟台词不影响心情。"+(playing?"放映中只能关闭。":"");
    list.replaceChildren();
    if(current==="off")return;
    for(const item of [...(data.watch_diary || [])].reverse()){
      const entry=document.createElement("article"), title=document.createElement("b"),
        line=document.createElement("div"), note=document.createElement("small");
      title.textContent=({tv:"客厅电视",pc:"卧室电脑",phone:"双人同屏"}[item.room] || "同屏")+
        " · "+item.peers.map(id=>data.social.peers.find(p=>p.id===id)?.name || companionName(id)||id).join("、");
      line.textContent=(item.topic?item.topic+" · ":"")+item.key+" · "+item.seconds+" 秒"+
        (item.count>1?" · 共 "+item.count+" 次":"");
      note.textContent=(item.mood?(item.count>1?"初看时":"")+"我感到"+item.mood:"未记录明确情绪")+
        (item.status?" · "+item.status.split(" · ")[0]:"");
      entry.append(title,line,note);
      list.append(entry);
    }
    if(!list.childElementCount)list.textContent="暂无记录。成功同屏满 6 秒后可在这里查看。";
  }

  function renderInvites(data) {
    renderRoom(data);
    const box=el("invite-box"), info=data?.social;
    box.hidden=!info || !data.enabled;
    if(box.hidden) return;
    renderDiary(data);
    const mode=el("invite-mode"), tools=el("invite-tools"), note=el("invite-note");
    mode.value=info.mode;
    mode.disabled=phoneBusy;
    mode.onchange=()=>syncPhone("invite_mode",mode.value);
    const remembered=[...tools.querySelectorAll("select")].map(x=>x.value);
    tools.replaceChildren();
    const button=(label,fn,disabled=false)=>{
      const b=document.createElement("button");
      b.type="button"; b.textContent=label; b.disabled=phoneBusy||disabled;
      b.onclick=fn; tools.append(b);
    };
    const picker=(label,items,i)=>{
      const s=document.createElement("select");
      s.setAttribute("aria-label",label);
      items.forEach(([k,t])=>s.add(new Option(t,k)));
      if(box.dataset.owner===data.character_id && items.some(([k])=>k===remembered[i])) s.value=remembered[i];
      s.disabled=phoneBusy; tools.append(s); return s;
    };
    const c=info.card;
    renderWatchChat("invite-chat",c?.screen && !c.members ? c : null);
    note.textContent=info.mode==="off"?"已关闭邀约":info.mode==="auto"?"根据兴趣主动约局或回应游戏邀请。分享视频仍需手动确认。":"手动发送和回应，邀请保留 24 小时。";
    if(info.mode==="off") return;
    if(c?.members && ["pending","accepted","screening"].includes(c.status)){
      note.textContent="多人放映 · 请前往"+(c.room==="tv"?"客厅电视":"卧室电脑")+"查看。";
      return;
    }
    if(c && !c.members){
      const label=c.game==="video"?"视频 "+c.key:data.pc.games.find(g=>g.key===c.game)?.title;
      const status={pending:"等待回应",accepted:c.game==="video"?"已接受，试播需另行授权":"已约好，等双方在家空闲至少 7 分钟",started:"已一起开局，进度分别保存",finishing:"一方已完成，等待另一方结算",completed:"双方已完成本局，战绩分别保存",interrupted:"结伴中断，按个人偏好续玩或暂停",declined:"已婉拒",cancelled:"已取消",watched:"对方分享的视频双方都已试播"};
      if(c.screen) Object.assign(status,{
        pending:"同屏邀请 · 对方需单独同意。双方各用一次额度，不上传画面。若双方配置模型接话，会向各自模型发送短字幕与上句评论",
        accepted:"等待双方在线、空闲且有额度，最长静音试播 90 秒",
        screening:"共同观影中 · 任一方停止即结束",
        ended_early:"本次未核实共同播放，未生成共同经历",
        together:"共同看过 "+Number(c.seconds || 0).toFixed(1)+" 秒 · "+(c.segments||[]).map(([a,b])=>a.toFixed(1)+"–"+b.toFixed(1)+" 秒").join("、")
      });
      note.textContent=(c.incoming?c.peer+" 邀请我":"我邀请 "+c.peer)+" · "+label+" · "+status[c.status];
      if(c.status==="screening"){button("停止共同观影",()=>syncPhone("video_cancel"));return;}
      if(c.status==="started" || c.status==="finishing") return;
      if(c.status==="pending" && c.incoming){
        if(c.screen) button("同意一次共同试播",()=>syncPhone("invite_watch",c.id));
        else button("接受",()=>syncPhone("invite_accept",c.id));
        button("婉拒",()=>syncPhone("invite_decline",c.id));
        return;
      }
      if(c.status==="pending" || c.status==="accepted"){
        if(c.key && c.incoming && !c.screen) button("填入手机试播栏",()=>{
          showDevice(false);
          openPane("video");
          el("video-trial").open=true;
          ["video-auto","video-review","video-link","video-mix","video-media","video-cloud"].forEach(id=>{if(el(id)) el(id).checked=false;});
          const field=el("video-url");
          field.value=c.key; field.dispatchEvent(new Event("input")); field.focus();
        },el("video-url").disabled);
        button("取消邀约",()=>syncPhone("invite_cancel",c.id));
        return;
      }
    }
    if(!info.peers.length){note.textContent+=" 暂无开启数字生活和邀约的伙伴。";return;}
    const items=data.pc.enabled?data.pc.games.map(g=>[g.key,g.title]):[];
    if(info.shareable) items.push(["video","分享最近试播的视频"]);
    if(info.shareable && data.video_record?.key) items.push(["screen","邀请共同试播 · 各用一次额度"]);
    if(!items.length){note.textContent+=" 请启用模拟游戏或先试播视频。";return;}
    const peer=picker("邀请对象",info.peers.map(p=>[p.id,p.name]),0);
    const game=picker("活动",items,1);
    box.dataset.owner=data.character_id;
    const send=()=>{
      if(game.value!=="screen") return syncPhone("invite_send",{to:peer.value,game:game.value});
      const key=data.video_record.key;
      if(window.confirm("邀请对方共同静音试播 "+key+"？对方同意后，24 小时内双方空闲时联网一次，各用一次额度。不会调用观后感模型。"))
        syncPhone("invite_send",{to:peer.value,game:"video",screen:true,key});
    };
    button("发出邀请",send);
  }

  function renderPc(data) {
    const pc=data?.pc;
    el("show-pc").disabled=!pc;
    const grid=el("pc-library"), history=el("pc-history"), fav=el("pc-fav");
    grid.replaceChildren();
    history.replaceChildren();
    if (!pc) {showDevice(false);return;}
    const title=k=>pc.games.find(g=>g.key===k)?.title || "";
    const disabled=phoneBusy || !data.enabled || !pc.enabled;
    el("pc-title").textContent=(el("character").selectedOptions[0]?.text || selectedId)+"的电脑";
    renderPort(el("pc-port"),{...pc,enabled:pc.enabled && data.enabled},syncPhone,phoneBusy);
    el("pc-power").checked=pc.enabled;
    el("pc-power").disabled=phoneBusy || !data.enabled;
    el("pc-link").checked=pc.link;
    el("pc-link").disabled=fav.disabled=disabled;
    el("pc-status").textContent=!data.enabled ? "请先在手机页启用数字生活" : !pc.enabled ? "模拟游戏已关闭" :
      pc.active ? "正在模拟 · "+title(pc.active) : data.active ? "正在使用手机" : "游戏库 · 休闲模拟";
    el("pc-count").textContent="今日开玩 "+pc.starts+" / 2";
    el("pc-note").textContent=pc.queue ? "下次预约 · "+title(pc.queue) : "没有预约时，伙伴可以按兴趣自行选择。";
    el("pc-cancel").hidden=!pc.queue;
    el("pc-stop").hidden=!pc.active;
    for (const id of ["pc-reset","pc-cancel","pc-stop"]) el(id).disabled=phoneBusy;
    function node(parent,tag,text) {
      const n=document.createElement(tag);
      n.textContent=text;
      parent.append(n);
      return n;
    }
    el("game-detail").replaceChildren();
    el("game-detail").hidden=true;
    for (const g of pc.games) {
      if (!Array.from(fav.options).some(o=>o.value===g.key)) fav.add(new Option(g.title,g.key));
      const card=node(grid,"article","");
      card.dataset.game=g.key;
      const art=node(card,"button","");
      art.type="button";
      art.className="pc-art";
      art.innerHTML='<svg viewBox="0 0 300 135" aria-hidden="true">'+pcArt[g.key]+'</svg>';
      node(art,"strong",g.title);
      const body=document.createElement("div");
      const close=node(body,"button","收起详情");
      close.type="button";
      const display=()=>{
        const detail=el("game-detail");
        detail.replaceChildren(body);
        detail.hidden=false;
        selectedGame=g.key;
        grid.querySelectorAll("button").forEach(btn=>btn.setAttribute("aria-expanded",String(btn===art)));
      };
      close.onclick=()=>{selectedGame=null;el("game-detail").hidden=true;art.setAttribute("aria-expanded","false");art.focus();};
      art.setAttribute("aria-controls","game-detail");
      art.setAttribute("aria-expanded","false");
      art.onclick=()=>{display();close.focus();};
      if(selectedGame===g.key) display();
      node(body,"small",g.genre+"　·　"+(g.key===pc.active ? "进行中" : g.progress ? "有存档" : "免费"));
      node(body,"h3",g.title);
      node(body,"p",g.description);
      const bar=node(body,"progress","");
      bar.max=pc.duration; bar.value=g.progress;
      bar.setAttribute("aria-label",g.title+" 存档进度");
      node(body,"small",Math.floor(g.progress/pc.duration*100)+"%　"+g.wins+" 胜 / "+g.rounds+" 局　最佳 "+g.best+"　偏好 "+(g.taste || 0));
      const b=node(body,"button",pc.queue===g.key ? "已预约" : g.progress ? "预约续玩" : pc.queue ? "改约这款" : "预约下一局");
      b.disabled=disabled || pc.queue===g.key || !!pc.active;
      b.type="button";
      b.onclick=()=>syncPhone("pc_pick",g.key);
    }
    fav.value=pc.favorite;
    if (!pc.history.length) history.textContent="还没有完成的对局";
    for (const r of pc.history) {
      const row=node(history,"div","");
      node(row,"span",title(r.key));
      node(row,"strong",(r.won?"过关":"未过关")+" · "+r.score+" 分");
      node(row,"small",new Date(r.at*1000).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}));
    }
  }

  function renderShelf(data) {
    const s = data?.shelf;
    const share = el("share-ideas");
    share.checked=!!s?.share_ideas;
    share.disabled=phoneBusy || !data?.enabled || !s?.day_ideas;
    share.onchange=()=>syncPhone(share.checked ? "share_on":"share_off");
    el("life-shelf").hidden = !s;
    const actions = el("shelf-actions"), topics = el("shelf-topics"), list = el("shelf-items");
    for (const box of [actions, topics, list]) box.replaceChildren();
    el("shelf-count").textContent = s ? s.items.length + " / 50" : "";
    if (!s) return;
    function button(box, label, action, arg, disabled = false) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.disabled = phoneBusy || disabled;
      b.addEventListener("click", () => syncPhone(action, arg));
      box.append(b);
      return b;
    }
    for (const [kind, label] of [["web","网页"],["video","视频"]]) {
      const id = s.current[kind], saved = s.items.some(i => i.id === id);
      button(actions, saved ? label + "已收藏" : "收藏最近" + label, "save_" + kind, null,
        !data.enabled || saved || !id || s.items.length >= 50);
    }
    const toggle = button(actions,s.day_ideas ? "明日灵感 · 已开启" : "开启明日灵感",
      s.day_ideas ? "ideas_off" : "ideas_on", null, !s.day_ideas && !data.enabled);
    toggle.id = "day-ideas";
    toggle.setAttribute("aria-pressed",String(!!s.day_ideas));
    const keys = Object.keys(s.topics).sort((a,b) => (s.scores[b] || 0) - (s.scores[a] || 0));
    for (const k of keys) {
      const paused = s.rest.includes(k);
      const b = button(topics, s.topics[k] + (paused ? " · 已暂停" : " · " + (s.scores[k] || 0)),
        paused ? "resume_topic" : "rest_topic", k, !paused && keys.length - s.rest.length <= 1);
      b.setAttribute("aria-pressed", String(paused));
      b.title = paused ? "恢复推荐" : "暂停推荐三天，至少保留一个主题";
    }
    if (!s.items.length) list.textContent = "还没有收藏";
    for (const entry of s.items) {
      const row = document.createElement("div"), link = document.createElement("a");
      link.textContent = (entry.kind === "web" ? "网页 · " : "视频 · ") + entry.title;
      if (["zh.wikipedia.org","science.nasa.gov","docs.python.org","developer.mozilla.org","www.bilibili.com"]
          .some(host => entry.url.startsWith("https://" + host + "/"))) {
        link.href = entry.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.title = "在浏览器打开，不计入桌宠回访";
      }
      row.append(link);
      button(row,"取消收藏","unsave",entry.id);
      list.append(row);
    }
  }

  let filmTab='all', filmPage=0, filmOwner='';
  function pageFilms(rows,tab,page){
    const list=rows.filter(r=>tab==='stars'?r.favorite:tab==='rated'?r.rating:true);
    list.sort((a,b)=>Number(b.favorite)-Number(a.favorite));
    const pages=Math.max(1,Math.ceil(list.length/8));
    page=Math.min(pages-1,Math.max(0,page));
    return {items:list.slice(page*8,page*8+8),page,pages};
  }
  function renderFilmBook(data){
    const root=el('film-book');if(!root)return;
    const f=data?.film;
    if(filmOwner!==data?.character_id){filmTab='all';filmPage=0;filmOwner=data?.character_id}
    const rows=f?.entries||[],list=pageFilms(rows,filmTab,filmPage);
    filmPage=list.page;
    const tag=JSON.stringify([filmOwner,f?.enabled,f?.profile,f?.source,f?.learning,data?.enabled,data?.attempts,
      !!(data?.video_active||data?.video_queue),filmTab,list,rows.length,rows.filter(x=>x.favorite).length,rows.filter(x=>x.rating).length]);
    if(root._tag===tag)return;
    root._tag=tag;root.replaceChildren();if(!f)return;
    const add=(kind,label,node=root)=>{const child=document.createElement(kind);child.textContent=label;node.append(child);return child};
    const button=(label,fn,node=root)=>{const b=add('button',label,node);b.type='button';b.onclick=()=>{if(data.character_id===selectedId)fn()};return b};
    const locked=!!(data.video_active||data.video_queue);
    const bar=()=>{const b=add('div','');b.className='fb-row';return b};
    const quota=add('strong','今日剩余 '+Math.max(0,f.daily-(data.attempts||0))+' / '+f.daily+' 次');
    quota.className='fb-quota';quota.dataset.low=String(f.daily-(data.attempts||0)<=1);
    const modes=bar();
    for(const [id,name] of [['eco','节能 3 分钟'],['standard','标准 15 分钟'],['immersive','沉浸 60 分钟']]){
      button(name,()=>{if(confirm('变更每天尝试上限？当日已用次数保留，原有联网和模型授权不变。'))syncPhone('video_profile',id)},modes).disabled=locked||!data.enabled||f.profile===id;
    }
    add('p','每条最多 90 秒，网页每天最多两次。手记只在本机保存，实播满 6 秒收录。');
    button(f.enabled?'暂停手记':'开启手记',()=>syncPhone(f.enabled?'journal_off':'journal_on')).disabled=!f.enabled&&!data.enabled;
    add('small','自动选片来源');const feeds=bar();
    for(const [id,label] of [['search','兴趣搜索'],['home','公开首页'],['popular','热门'],['related','相关推荐']]){
      button(label,()=>{if(id==='search'||confirm('允许读取公开候选？相关推荐会把最近视频的 BV 号提交给 B 站。'))syncPhone('film_source',id)},feeds).disabled=locked||!data.enabled||f.source===id;
    }
    button(f.learning?'停止从手记学习':'从手记学习兴趣',()=>{if(f.learning||confirm('允许根据近期手记形成兴趣？个人评分与批注不会参与。'))syncPhone('film_learning',!f.learning)}).disabled=locked||!data.enabled||!f.enabled;
    add('p','学习参考伙伴评分、收藏和重看次数。开启明日灵感后可影响空闲安排。个人评分与批注不参与。');
    add('p','管理员私聊 /citylife bili 帮助 可查看登录、关注、热评和分享选项。');
    button('清空手记' ,()=>{if(confirm('清空所有本机观影手记与评分？'))syncPhone('journal_clear')});
    const tabs=bar();
    const navigate=(tab,page)=>{filmTab=tab;filmPage=page;renderFilmBook(data)};
    for(const [id,label,n] of [['all','历史',rows.length],['stars','收藏',rows.filter(v=>v.favorite).length],['rated','已评分',rows.filter(v=>v.rating).length]]){
      const b=button(label+' '+n,()=>navigate(id,0),tabs);b.setAttribute('aria-pressed',String(id===filmTab));
    }
    const pane=add('div','');pane.className='fb-list';
    if(!list.items.length)add('p',filmTab==='rated'?'还没有个人评分。':filmTab==='stars'?'还没有收藏。':'开启手记后，实播满 6 秒的片段会留在这里。',pane);
    if(list.pages>1){
      const nav=bar();
      button('上一页',()=>navigate(filmTab,filmPage-1),nav).disabled=!filmPage;
      add('span',(filmPage+1)+' / '+list.pages,nav);
      button('下一页',()=>navigate(filmTab,filmPage+1),nav).disabled=filmPage+1>=list.pages;
    }
    for(const v of list.items){
      const card=add('details','',pane),key=v.key;
      add('summary',(v.favorite?'♥ ':'')+v.title+' · '+v.count+' 次',card);
      add('p',new Date(v.at*1000).toLocaleString()+' · '+key+' · '+(v.group?'同看':'独看')+' '+v.seconds+' 秒',card);
      if(v.group&&v.companions)add('p','与 '+v.companions+' 位伙伴同看'+(v.mood?' · 我的感受 '+v.mood:''),card);
      button('填入试播',()=>{
        if(el('video-url').disabled)return;
        showDevice(false);openPane('video');
        for(const id of ['video-auto','video-review','video-link','video-mix','video-media','video-cloud'])el(id).checked=false;
        const input=el('video-url');input.value=key;input.dispatchEvent(new Event('input'));renderPhone(phoneData);input.focus();
      },card).disabled=locked||!data.enabled||data.attempts>=f.daily;
      button('分享草稿',()=>{
        card.querySelector('textarea[readonly]')?.remove();
        const field=add('textarea','',card);field.readOnly=true;field.setAttribute('aria-label','本地草稿，未发送');
        field.value='想一起看看这段视频吗？ https://www.bilibili.com/video/'+key.replace('?','/?');field.select()
      },card);
      if(v.rating)add('small','我的评分 '+v.rating+'/10',card);
      if(v.thought)add('p',v.thought+(v.score?' · 伙伴评分 '+v.score+'/10':''),card);
      button(v.favorite?'取消收藏':'收藏',()=>syncPhone('journal_star',{key}),card);
      const score=add('select','',card);score.setAttribute('aria-label','个人评分');score.add(new Option('未评分',''));
      for(let n=1;n<=10;n++)score.add(new Option(n+'/10',String(n)));
      score.value=String(v.rating||'');
      const memo=add('textarea','',card);memo.placeholder='个人批注';memo.value=v.memo||'';memo.maxLength=160;
      button('保存',()=>syncPhone('journal_edit',{key,rating:Number(score.value)||null,memo:memo.value}),card);
      button('删除',()=>{if(confirm('删除这条手记？'))syncPhone('journal_delete',{key})},card);
    }
  }
  async function syncPhone(action = "read", shelfArg = null) {
    const target = window.cityLifeV2Target(), cid = selectedId;
    if (phoneBusy) return;
    const writing = action !== "read";
    if (!target?.serverId) return renderPhone(null, "请连接本机城市服务后刷新");
    if (writing && (!phoneData || phoneData.character_id !== cid || phoneTarget !== target)) {
      return renderPhone(null, "连接已切换，请刷新");
    }
    const version = ++phoneVersion;
    const payload = {character_id:cid, action};
    if (shelfArg !== null) payload.topic = shelfArg;
    if (["video_review","video_auto_review","video_link","video_auto_link"].includes(action)
        && el("video-mix").checked && !el("video-mix").disabled) {
      payload.combined = true;
      el("video-mix").checked = false;
    }
    if (["video_review","video_auto_review","video_link","video_auto_link"].includes(action)
        && el("video-media").checked && !el("video-media").disabled) {
      payload.local_media = true;
      el("video-media").checked = false;
    }
    if (["video_review","video_auto_review","video_link","video_auto_link"].includes(action)
        && el("video-cloud").checked && !el("video-cloud").disabled) {
      payload.cloud_frame = true;
      el("video-cloud").checked = false;
    }
    if (["video_once","video_review","video_link"].includes(action)) payload.topic = el("video-url").value.trim();
    if(["video_review","video_auto_review","video_link","video_auto_link"].includes(action)){
      payload.model_scope=[phoneData.review_scope,(payload.cloud_frame||payload.combined)?phoneData.vision_scope:""];
    }
    if (action === "topic") payload.topic = el("phone-topic").value;
    if (action === "interests") payload.topic = el("phone-interest").value;
    if (writing) {
      payload.version = phoneData.version;
      phoneBusy = true;
      renderPhone(phoneData);
    }
    try {
      const data = await window.cityLifeV2Fetch("/api/v2/digital", {
        target,method:"POST",body:JSON.stringify(payload)
      });
      if (version !== phoneVersion || cid !== selectedId) return;
      if (target !== window.cityLifeV2Target() || data.character_id !== cid) throw new Error("请刷新角色");
      phoneBusy = false;
      if (["video_once","video_review","video_link"].includes(action)) el("video-url").value = "";
      if (action === "interests") {
        delete el("phone-interest").dataset.dirty;
        showToast("兴趣已保存，下次探索生效");
      }
      phoneTarget = target;
      renderPhone(data);
      if (["ideas_on","ideas_off","save_web","save_video","unsave","rest_topic","resume_topic","forget","disable","enable"].includes(action)) {
        refresh();
      }
    } catch (e) {
      if (version !== phoneVersion) return;
      phoneBusy = false;
      renderPhone(null, e.message || "设备暂不可用");
    }
  }
  phoneSwitches.forEach(box => box.addEventListener("change", () => syncPhone(box.checked ? "enable" : "disable")));
  el("phone-interest").addEventListener("input", e => {e.target.dataset.dirty = "1";});
  el("save-interest").addEventListener("click", () => syncPhone("interests"));
  el("phone-reflect").addEventListener("change", e => {
    if(e.target.checked&&!confirm("允许将本角色今后阅读的公开网页摘录和主题发送给主端所选云端模型？可能计费，可随时关闭。")){e.target.checked=false;return}
    syncPhone(e.target.checked?"reflect_on":"reflect_off",e.target.checked?phoneData.read_scope:null)
  });
  el("phone-online").addEventListener("change", e => syncPhone(e.target.checked ? "online" : "offline"));
  el("phone-topic").addEventListener("change", () => syncPhone("topic"));
  el("phone-forget").addEventListener("click", () => {
    if (confirm("清除当前角色的数字生活记录、收藏、兴趣分、主题暂停设置及游戏存档？手填兴趣会保留。")) syncPhone("forget");
  });
  el("phone-stop").addEventListener("click", () => syncPhone("stop"));
  el("video-mix").addEventListener("change", () => renderPhone(phoneData));
  el("video-review").addEventListener("change", () => renderPhone(phoneData));
  el("video-url").addEventListener("input", () => {
    el("video-review").checked = false;
    renderPhone(phoneData);
  });
  el("video-auto").addEventListener("change", () => {
    el("video-review").checked = false;
    renderPhone(phoneData);
  });
  el("video-once").addEventListener("click", () => {
    if (el("video-auto").checked) {
      if (el("phone-interest").dataset.dirty) return showToast("请先保存兴趣关键词");
      return syncPhone(el("video-link").checked && el("video-review").checked ? "video_auto_link" : el("video-review").checked ? "video_auto_review" : "video_auto");
    }
    const value = el("video-url").value.trim();
    if (!/^(?:https:\/\/www\.bilibili\.com\/video\/)?BV[a-zA-Z0-9]{10}\/?(?:\?[^#]*)?(?:#.*)?$/.test(value))
      return showToast("请输入 BV 号或完整的 B 站视频链接");
    syncPhone(el("video-link").checked && el("video-review").checked ? "video_link" : el("video-review").checked ? "video_review" : "video_once");
  });
  el("video-cancel").addEventListener("click", () => syncPhone("video_cancel"));
  el("phone-refresh").addEventListener("click", () => syncPhone());

  function setTab(name) {
    document.querySelectorAll(".tab").forEach((tab) => { const active = tab.dataset.tab === name; tab.classList.toggle("is-active", active); tab.setAttribute("aria-selected", String(active)); });
    document.querySelectorAll(".tab-panel").forEach((panel) => { panel.hidden = panel.id !== `tab-${name}`; panel.classList.toggle("is-active", !panel.hidden); });
    if (name === "digital" || name === "settings") syncPhone();
    if (name === "home") loadHome();
    if (name === "places" && window.cityLifeV2Target()?.serverId) {
      loadPlaces().catch(error => { el("places-message").textContent = error.message; });
    }
    if (name === "map") requestAnimationFrame(resize);
    if (["owner", "economy", "transports"].includes(name)) loadManagement(name);
  }

  function setCollapsed(collapsed) {
    el("widget-content").hidden = collapsed;
    document.querySelector(".app-shell").classList.toggle("is-collapsed", collapsed);
    el("toggle-window").textContent = collapsed ? "展开小窗" : "收起成一条";
    el("toggle-window").setAttribute("aria-expanded", String(!collapsed));
    try { localStorage.setItem("city-life-collapsed", String(collapsed)); } catch (_error) { /* private browsing */ }
    if (!collapsed) requestAnimationFrame(resize);
  }

  el("toggle-window").addEventListener("click", () => setCollapsed(!el("widget-content").hidden));
  document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => setTab(tab.dataset.tab)));
  function switchCharacter(characterId) {
    if (selectedId === characterId) return;
    travelQueryVersion++;
    selectedId = characterId;
    phoneVersion++; phoneBusy = false; phoneTarget = null; renderPhone(null);
    el("character").value = selectedId;
    selectedPoiId = null;
    economyData = null;
    careerData = null;
    renderEconomy();
    renderCareerPanel();
    managementVersion++;
    weekRequestVersion++;
    const weekButton = el("week-generate");
    if (weekButton) {
      weekButton.disabled = false;
      el("week-range").textContent = "";
      el("week-content").replaceChildren();
      el("week-hint").textContent = defaultWeekHint;
    }
    refresh();
  }

  el("character").addEventListener("change", (event) => switchCharacter(event.target.value));
  el("engine-url").addEventListener("change", async () => {
    window.cityLifeV2Reset();
    world.reset();
    homePanel.replaceChildren();
    el("place-create").reset();
    placesBase = null;
    placesVersion++;
    el("places-list").replaceChildren();
    connectionVersion++;
    resolvedDestination = null;
    ownerSchedule = economyData = careerData = transportData = null;
    el("unlocked-transports").replaceChildren();
    managementVersion++;
    renderEconomy();
    renderCareerPanel();
    await refresh();
    const active = document.querySelector(".tab.is-active")?.dataset.tab;
    if (["owner", "transports"].includes(active)) loadManagement(active);
  });
  el("refresh").addEventListener("click", refresh);
  el("recenter").addEventListener("click", () => { cancelAnimationFrame(zoomFrame); animateZoom.target = null; Object.assign(camera, {zoom: 1, x: 0, y: 0}); draw(); el("map-tip").hidden = true; });
  el("zoom-in").addEventListener("click", () => animateZoom(camera.zoom * 1.3, canvas.clientWidth / 2, canvas.clientHeight / 2));
  el("zoom-out").addEventListener("click", () => animateZoom(camera.zoom / 1.3, canvas.clientWidth / 2, canvas.clientHeight / 2));
  el("add-poi-toggle").addEventListener("change", () => { el("map-tip").hidden = true; showToast(el("add-poi-toggle").checked ? "轻点地图设地点，按住拖动仍可挪动地图" : "已退出点图设地点"); });
  canvas.addEventListener("wheel", (event) => {
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? canvas.clientHeight : 1);
    animateZoom((animateZoom.target || camera.zoom) * Math.exp(-delta * .0018), event.clientX - rect.left, event.clientY - rect.top);
  }, {passive: false});
  canvas.addEventListener("pointerdown", (event) => {
    if (gesture || (event.pointerType === "mouse" && event.button !== 0)) return;
    cancelAnimationFrame(zoomFrame); animateZoom.target = null;
    gesture = {id: event.pointerId, x: event.clientX, y: event.clientY, panX: camera.x, panY: camera.y, dragged: false};
    canvas.setPointerCapture(event.pointerId);
    el("map-tip").hidden = true;
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!gesture) { placeTip(event); return; }
    if (event.pointerId !== gesture.id) return;
    const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
    if (Math.hypot(dx, dy) > 5) gesture.dragged = true;
    if (gesture.dragged) { camera.x = gesture.panX + dx; camera.y = gesture.panY + dy; canvas.classList.add("is-dragging"); draw(); }
  });
  canvas.addEventListener("pointerup", (event) => {
    if (!gesture || gesture.id !== event.pointerId) return;
    const dragged = gesture.dragged || Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) > 5;
    gesture = null; canvas.classList.remove("is-dragging");
    if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
    if (dragged) return;
    const {x, y, hit} = hitAt(event), p = projection();
    const nx = (x - p.x) / p.s, ny = (y - p.y) / p.s;
    if (hit && !hit.isShop) { selectedPoiId = hit.poi.poi_id; openPoiDialog(hit.poi.norm_x, hit.poi.norm_y, hit.poi); }
    else if (el("add-poi-toggle").checked && nx >= 0 && nx <= 1000 && ny >= 0 && ny <= 1000) openPoiDialog(nx, ny);
    else { selectedPoiId = hit?.poi.shop_id || null; draw(); }
  });
  const cancelGesture = () => { gesture = null; canvas.classList.remove("is-dragging"); };
  canvas.addEventListener("pointercancel", cancelGesture);
  canvas.addEventListener("lostpointercapture", cancelGesture);
  canvas.addEventListener("pointerleave", () => { hoveredPoiId = null; el("map-tip").hidden = true; draw(); });
  el("poi-form").addEventListener("submit", savePoi);
  el("poi-close").addEventListener("click", () => el("poi-dialog").close());
  el("photo-close")?.addEventListener("click", () => el("photo-dialog")?.close());
  el("photo-dialog")?.addEventListener("click", (event) => {
    if (event.target === el("photo-dialog")) el("photo-dialog").close();
  });
  el("poi-delete").addEventListener("click", deletePoi);
  el("generate-plan").addEventListener("click", () => generatePlan());
  el("generate-tomorrow")?.addEventListener("click", () => {
    const d = new Date(Date.now() + 86400000);
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    generatePlan(stateData?.tomorrow_date || iso);
  });
  el("reject-plan").addEventListener("click", () => { el("feedback-dialog").hidden = false; el("feedback").focus(); });
  el("feedback-submit").addEventListener("click", submitFeedback);
  el("feedback-cancel").addEventListener("click", () => { el("feedback-dialog").hidden = true; });
  el("week-generate")?.addEventListener("click", () => {
    const btn = el("week-generate");
    const requestVersion = ++weekRequestVersion;
    btn.disabled = true;
    el("week-hint").textContent = "正在整理这周的生活…";
    fetchJson(`/week/summary?character_id=${encodeURIComponent(selectedId)}`)
      .then((res) => {
        if (requestVersion !== weekRequestVersion) return;
        const summary = res?.summary;
        if (!summary) throw new Error("没有数据");
        el("week-range").textContent = `${summary.week_start} — ${summary.week_end}`;
        el("week-content").innerHTML = summary.card_html || "";
        el("week-hint").textContent =
          `去过 ${summary.stats.places} 个地方 · 花了 ¥${summary.stats.spend} · 碰面 ${summary.stats.meetups} 次`;
      })
      .catch((err) => {
        if (requestVersion !== weekRequestVersion) return;
        el("week-hint").textContent = `生成失败：${err?.message || err}`;
      })
      .finally(() => {
        if (requestVersion === weekRequestVersion) btn.disabled = false;
      });
  });
  el("backup").addEventListener("click", backup);
  el("auto-import").addEventListener("click", autoImport);
  el("enable-comfy")?.addEventListener("change", syncComfySubsettings);
  el("plan-with-images")?.addEventListener("change", (event) => {
    postJson("/settings", {patch: {prepare_images_with_plan: Boolean(event.target.checked)}}).catch(() => {});
  });
  el("save-profiles")?.addEventListener("click", saveSettings);
  el("save-settings").addEventListener("click", saveSettings);
  el("schedule-kind").addEventListener("change", renderSchedule);
  el("add-schedule").addEventListener("click", () => { if (!ownerSchedule) return; const rows = ownerSchedule[el("schedule-kind").value]; rows.push({start: rows.at(-1)?.end === "24:00" ? "00:00" : rows.at(-1)?.end || "09:00", end: "24:00", status: "free", poi_id: ""}); renderSchedule(); });
  el("save-schedule").addEventListener("click", () => saveManagement("owner", "/owner_schedule", {owner_schedule: ownerSchedule}));
  async function withCareerBusy(action) {
    if (!careerData || careerBusy) return;
    const cid = selectedId;
    const connection = connectionVersion;
    const isCurrent = () => cid === selectedId && connection === connectionVersion;
    careerBusy = true;
    careerButtons.forEach((button) => { button.disabled = true; });
    try {
      await action(cid, isCurrent);
    } catch (error) {
      if (isCurrent()) showToast(error.message || "操作失败");
    } finally {
      careerBusy = false;
      renderCareerPanel();
    }
  }

  el("run-autonomy-tick").addEventListener("click", () => withCareerBusy(async () => {
    const result = await postJson("/career/autonomy_tick", {character_id: selectedId});
    careerData = result;
    await refresh();
    await loadManagement("economy", true);
    showToast(result.result?.acted ? "自主巡检已完成一项决策" : `自主巡检完成：${result.result?.reason || "今天无需行动"}`);
  }));

  el("trigger-unexpected-event").addEventListener("click", () => withCareerBusy(async (cid, isCurrent) => {
    const result = await postJson("/plan/unexpected_event", {character_id: cid, force: true});
    if (!isCurrent()) return;
    if (result.triggered) {
      await Promise.all([refresh(), loadManagement("economy", true)]);
    }
    if (isCurrent()) showToast(result.triggered ? `突发事件：${result.reason}` : result.reason);
  }));

  async function runCareerAction(path, payload, feedback, controls = []) {
    if (!careerData || careerBusy) return;
    if (controls.some((id) => !el(id).reportValidity())) return;
    if (Object.values(payload).some((value) => typeof value === "number" && (!Number.isFinite(value) || value <= 0))) {
      showToast("请输入有效的正数");
      return;
    }
    await withCareerBusy(async (cid, isCurrent) => {
      const result = await postJson(path, {character_id: cid, ...payload});
      if (isCurrent()) {
        careerData = result;
        await Promise.all([refresh(), loadManagement("economy", true)]);
        if (isCurrent()) {
          showToast(typeof feedback === "function" ? feedback(result) : feedback);
        }
      }
    });
  }

  function runJobAction(kind, path, selectId, feedback) {
    const name = el(`custom-${kind}-name`).value.trim();
    if (!name) {
      return runCareerAction(path, {job_id: el(selectId).value}, feedback);
    }
    const rate = el(`custom-${kind}-rate`);
    return runCareerAction(path, {custom_job: {name, hourly_rate: rate.valueAsNumber}}, feedback, [rate.id]);
  }

  async function resolveWorldDestination(isCurrent) {
    const query = worldQuery();
    const version = travelQueryVersion;
    const {destination} = await fetchJson(`/travel/resolve?query=${encodeURIComponent(query)}`);
    if (!isCurrent() || version !== travelQueryVersion) return;
    resolvedDestination = destination;
    renderTravelModes(destination.is_domestic ? "train" : "flight");
  }

  function imagineCareer(kind) {
    return withCareerBusy(async (character_id, isCurrent) => {
      const version = travelQueryVersion;
      const {suggestion} = await postJson("/career/imagine", {character_id, kind});
      if (!isCurrent()) return;
      if (kind === "travel") {
        if (version !== travelQueryVersion) return;
        if (!suggestion.name?.trim()) throw new Error("AI 未提供有效的目的地");
        el("travel-world-query").value = suggestion.name;
        resetWorldDestination();
        await resolveWorldDestination(isCurrent);
        return;
      }
      el(`custom-${kind}-name`).value = suggestion.name;
      const rate = el(`custom-${kind}-rate`);
      const proposedRate = Number(kind === "job" ? suggestion.hourly_rate : suggestion.weekly_rate);
      if (Number.isFinite(proposedRate)) {
        rate.value = Math.round(Math.max(Number(rate.min), Math.min(Number(rate.max), proposedRate)) * 100) / 100;
      }
    });
  }

  el("save-job").addEventListener("click", () =>
    runCareerAction("/career/job", {job_id: el("career-job-select").value}, "长工岗位已保存"));
  el("imagine-job").addEventListener("click", () => imagineCareer("job"));
  el("apply-job").addEventListener("click", () =>
    runJobAction("job", "/career/apply", "career-job-select",
      (result) => result.interview.passed ? "面试通过，已入职" : "面试未通过"));
  el("run-gig").addEventListener("click", () =>
    runJobAction("gig", "/career/gig", "career-gig-select",
      (result) => `兼职完成，到账 ${money(result.gig.wage)}`));
  el("settle-week").addEventListener("click", () =>
    runCareerAction("/career/settle_week", {},
      (result) => result.settled ? "本周收入已结算" : "当前没有可结算的周收入"));
  el("switch-dream").addEventListener("click", () =>
    runCareerAction("/career/dream", {action: "switch", track_id: el("dream-track-select").value}, "梦想赛道已切换"));
  el("imagine-dream").addEventListener("click", () => imagineCareer("dream"));
  el("save-custom-dream").addEventListener("click", () => {
    const name = el("custom-dream-name").value.trim();
    if (!name) {
      showToast("请填写梦想名称");
      return;
    }
    const rate = el("custom-dream-rate");
    runCareerAction("/career/dream", {
      action: "custom", name, weekly_rate: rate.value ? rate.valueAsNumber : 420,
    }, "自设梦想已保存", [rate.id]);
  });
  el("practice-dream").addEventListener("click", () =>
    runCareerAction("/career/dream", {action: "practice", hours: 2}, result=>result.career?.last_practice?.text || "练习已结算"));
  el("attempt-dream").addEventListener("click", () =>
    runCareerAction("/career/dream", {action: "attempt", stake: el("dream-stake").valueAsNumber},
      (result) => result.attempt.success ? "梦想突破成功" : "这次突破未成功", ["dream-stake"]));

  for (const [action, message] of [["borrow", "借款已到账"], ["repay", "还款已完成"]]) {
    el(`bank-${action}`).addEventListener("click", () =>
      runCareerAction(`/bank/${action}`, {amount: el("bank-amount").valueAsNumber}, message, ["bank-amount"]));
  }

  function resetWorldDestination() {
    travelQueryVersion++;
    resolvedDestination = null;
    renderTravelModes();
  }

  el("travel-dest").addEventListener("change", () => renderTravelModes());
  el("travel-world-query").addEventListener("input", resetWorldDestination);
  el("resolve-world-dest").addEventListener("click", () =>
    withCareerBusy((_cid, isCurrent) => resolveWorldDestination(isCurrent)));
  el("imagine-travel").addEventListener("click", () => imagineCareer("travel"));
  for (const input of [el("travel-mode"), ...companionInputs]) input.addEventListener("change", renderTravelPreview);
  el("start-travel").addEventListener("click", () =>
    runCareerAction("/travel/start", {
      ...(resolvedDestination ? {destination_data: resolvedDestination} : {destination_id: el("travel-dest").value}),
      mode: el("travel-mode").value,
      visit_days: Number(el("travel-days").value),
      companions: selectedCompanions(),
      allow_debt: el("travel-allow-debt").checked,
    }, "往返行程已预订"));

  el("save-allowance").addEventListener("click", () => saveManagement("economy", "/economy", {character_id: selectedId, daily_allowance: Number(el("daily-allowance").value)}));
  el("give-allowance").addEventListener("click", () => { const amount = Number(el("allowance-amount").value); if (amount > 0) saveManagement("economy", "/economy", {character_id: selectedId, amount}); else showToast("请输入大于 0 的金额"); });
  el("edit-buildings").addEventListener("click", () => setTab("map"));
  el("add-transport").addEventListener("click", () => { if (!transportData) return; transportData.push({id: `custom_${Date.now()}`, name: "小电驴", enabled: true, speed_kmh: 20, max_walk_km: 1.5, cost: 1, rain_available: false}); renderTransports(); });
  el("save-transports").addEventListener("click", () => saveManagement("transports", "/transports", {character_id: selectedId, transports: transportData}));
  el("route-mode").addEventListener("change", (event) => { routePreview = event.target.value; draw(); });
  el("show-route").addEventListener("change", draw);
  let initiallyCollapsed = false;
  try { initiallyCollapsed = localStorage.getItem("city-life-collapsed") === "true"; } catch (_error) { /* private browsing */ }
  setCollapsed(initiallyCollapsed);
  resize();
  // 窗口高度/侧栏变化时画布不会自动重算，之前会被压成一条彩带。
  window.addEventListener('resize', () => requestAnimationFrame(resize));
  if (typeof ResizeObserver === 'function' && canvas.parentElement) {
    new ResizeObserver(() => requestAnimationFrame(resize)).observe(canvas.parentElement);
  }
  refresh();
  refreshTimer = window.setInterval(refresh, 15000);
  window.setInterval(updateTripCountdown, 1000);
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const animate = () => { draw(); animation = requestAnimationFrame(animate); };
    animation = requestAnimationFrame(animate);
  }
  window.addEventListener("pagehide", () => { clearInterval(refreshTimer); cancelAnimationFrame(animation); cancelAnimationFrame(zoomFrame); }, {once: true});
})();
