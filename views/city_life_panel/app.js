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
  const timers = [];
  const visibleMap = () => !document.hidden && !el("widget-content").hidden && !el("tab-map").hidden && canvas.clientWidth > 0;
  const layers = window.createCityLayers(canvas, visibleMap, ({p, placed, circles, blocked}) => {
    drawCharacter(p, placed.slice(), circles, blocked);
  });
  canvas.addEventListener("city-redraw", draw);
  for (const img of document.querySelectorAll("img[id^='sprite-']")) {
    if (!img.complete) img.addEventListener("load", draw, {once:true});
  }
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
  const homeHost = homeNode("div", "", "home-dollhouse-host");
  const homeActions = {};
  let homeViewMode = "2.5d";
  try {
    const saved = localStorage.getItem("city-life-home-view") || "2.5d";
    if (saved === "2d") homeViewMode = saved;
  } catch { /* 沙箱可能禁止访问本地存储 */ }

  function syncHomeScene(home = !homePanel.hidden) {
    window.CityLifeHomeScene?.setActive(home && !el("widget-content").hidden && homeViewMode === "2.5d");
  }

  const returnHome=el("return-home");
  let savedHomeView=null;
  returnHome.onclick=()=>setTab("home",savedHomeView);

  function jumpFromHome(kind, ctx = {}) {
    const {cid}=ctx;
    const snapshot=ctx.homeSnapshot ?? window.CityLifeHomeScene?.getViewSnapshot();
    const leaving=!homePanel.hidden;
    switch (kind) {
      case "tavern": {
        setTab("digital");
        showDevice(true);
        const trpg=ctx.trpg;
        const table=trpg?.active && ["campaign","oneshot","trpg"].includes(trpg.mode);
        const shortcut=shortcuts.querySelector(table ? '[data-window="trpg"]' : '[data-window="tavern"]');
        shortcut?.click();
        break;
      }
      case "voice":
        if (cid) switchCharacter(cid);
        setTab("digital");
        showDevice(false, false);
        openPane("voice");
        break;
      case "tv": setTab("digital"); showDevice(false, true); break;
      case "reader":
      case "music":
        setTab("digital");
        showDevice(false, false);
        openPane(kind==="reader" ? "novel" : "music");
        if (kind==="reader") el("local-library").open=true;
        break;
      case "map": if (cid) switchCharacter(cid); setTab("map"); break;
      case "comic":
        setTab("status");
        el("comic-card").scrollIntoView({block:"nearest"});
        break;
      case "real_game":
      case "gallery": {
        setTab("digital");
        showDevice(false, false);
        const shortcut = shortcuts.querySelector(kind==="real_game" ? '[data-window="realgame"]' : '[data-window="draw"]');
        if (shortcut) { showDevice(true); shortcut.click(); }
        break;
      }
      case "owner_pc": window.cityLifeOpenPresenceApp?.(); break;
      case "owner_schedule": setTab("owner"); break;
      case "entryway_gifts":
      case "economy": setTab("economy"); break;
      case "character": if (cid) switchCharacter(cid); break;
      case "status": if (cid) switchCharacter(cid); setTab("status"); break;
      case "starpost": setTab("starpost"); break;
    }
    if (leaving && homePanel.hidden) {
      savedHomeView=snapshot;
      returnHome.hidden=false;
    }
  }
  let homeVersion = 0, refreshOwner;
  setInterval(() => {
    if (!document.hidden && !homePanel.closest("[hidden]")) refreshOwner?.();
  }, 12000);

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
    const source = {manual:"手动设置", chat:"聊天自动观测", presence:"手机投屏实时同步"}[owner.source] || "默认";
    const time = owner.updated_at ? owner.updated_at.slice(0, 16).replace("T", " ") + " 更新" : "尚未更新";
    function castButton(text) {
      const button = homeNode("button", text, "owner-cast-jump");
      button.type = "button";
      button.onclick = () => window.cityLifeOpenPresenceApp();
      return button;
    }
    const actions = homeNode("div", "", "owner-actions");
    actions.append(castButton("📱 手机投屏"));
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
    form.oninput = () => { form.dataset.edited = "1"; };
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
      "心情 · " + (owner.mood || "未设置")].join("　/　")));
    const live = owner.presence_live;
    if (live?.active) {
      const strip = homeNode("div", "", "owner-cast-strip");
      const duration = window.CityLifePresence.formatTime(live.active_sec);
      strip.append(homeNode("i", "", "owner-cast-dot"),
        homeNode("span", "手机投屏中 · " + live.label + " · " + duration + (live.manual ? " · 手动报备" : "")
          + (live.peek?.name ? ` · 👀 ${live.peek.name}正在看` : "")),
        castButton("打开投屏"));
      card.append(strip);
    }
    card.append(homeNode("small", source + " · " + time), actions, form);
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
      window.CityLifeHomeScene?.destroy();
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
      window.CityLifeHomeScene?.destroy();
      homePanel.replaceChildren("小窝加载失败 · " + error.message, retry);
    }
  }

  function renderHome(hub, wishes, today, target, current) {
    const scene = window.CityLifeHomeScene;
    const payload = {hub, wishes, today, target, name:homeName};
    const viewBar = homeNode("div", "", "home-view-bar");
    for (const [mode, label] of [["2.5d", "3D 高楼小窝"], ["2d", "2D 卡片视图"]]) {
      const button = homeNode("button", label);
      button.setAttribute("aria-pressed", String(homeViewMode === mode));
      button.onclick = () => {
        if (!current() || mode === homeViewMode) return;
        homeViewMode = mode;
        try { localStorage.setItem("city-life-home-view", mode); } catch { /* 仅本次生效 */ }
        renderHome(hub, wishes, today, target, current);
      };
      viewBar.append(button);
    }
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
      const buttons = homePanel.querySelectorAll("button:enabled");
      buttons.forEach(button => button.disabled = true);
      try {
        const result = await window.cityLifeV2Fetch("/api/v2/" + path, {
          target, method: data ? "POST" : "DELETE", body: data && JSON.stringify(data)
        });
        if (!current()) return;
        if (onResult) await onResult(result);
        else await loadHome();
        return true;
      } catch (error) {
        if (current()) showToast(error.message);
      } finally {
        busy = false;
        buttons.forEach(button => button.disabled = false);
      }
    }

    let pollingOwner = false, theaterVersion = 0, sessionVersion = 0;
    refreshOwner = async () => {
      const card = homePanel.querySelector(".owner-card");
      if (!card || busy || pollingOwner || !current()) return;
      pollingOwner = true;
      try {
        const version = theaterVersion, sessionAtRequest = sessionVersion;
        let live;
        try {
          live = await window.cityLifeV2Fetch("/api/v2/home/live", {target});
        } catch {
          if (!current() || !card.isConnected) return;
        }
        if (!live?.owner) live = {owner:await window.cityLifeV2Fetch("/api/v2/owner/state", {target})};
        if (busy || !current() || !card.isConnected || homePanel.hidden) return;
        if (sessionAtRequest !== sessionVersion) return;
        if (version !== theaterVersion) delete live.mini_theater;
        window.CityLifeHomeAdapter.mergeLive(hub, live);
        if (homeViewMode === "2.5d") scene?.update(payload);
        const next = ownerCard(hub.owner, send);
        const form = card.querySelector("form");
        if (form.matches(":focus-within") || form.dataset.edited) {
          for (const child of [...card.children]) {
            if (child === form || child.matches(".owner-actions")) continue;
            child.remove();
          }
          card.prepend(...[...next.children].filter(n => !n.matches("form,.owner-actions")));
        } else card.replaceWith(next);
      } catch { /* Keep the last snapshot during connection interruptions. */ }
      finally { pollingOwner = false; }
    };

    function removeButton(path, title) {
      const button = homeNode("button", "移除", "home-remove");
      button.type = "button";
      button.onclick = async () => { if (await window.cityLifeConfirm("确认移除「" + title + "」？")) send(path); };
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
      form.replaceChildren(el("static-form").content.cloneNode(true));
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
    wishForm.replaceChildren(el("static-wishForm").content.cloneNode(true));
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
    arrival.replaceChildren(el("static-arrival").content.cloneNode(true));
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
    const furnitureRooms = {living_room:"客厅", kitchen:"厨房", dining:"餐厅", balcony:"阳台", bedroom:"卧室", "bedroom:owner":"主人套间"};
    const zoneLabel = zid => hub?.public_zones?.[zid]?.name || furnitureRooms[zid] ||
      (zid.startsWith("bedroom:") ? homeName(zid.slice(8)) + "的卧室" : "其他房间");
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
      const rooms = new Set([...Object.keys(hub?.public_zones || {}), ...furnCatalog.map(item => item.zone)]);
      rooms.forEach(z => { if (z && z !== "bedroom") zSel.add(new Option(zoneLabel(z), z)); });
      ids.forEach(cid => zSel.add(new Option(homeName(cid) + "的卧室", "bedroom:" + cid)));
      zSel.add(new Option("主人套间", "bedroom:owner"));
      const iSel = homeNode("select");
      furnCatalog.forEach(item => iSel.add(new Option(`${item.icon || ""} ${item.name || item.item_id}（${item.function_desc || "功能家具"}）`, item.item_id)));
      const fBtn = homeNode("button", "添置/摆放");
      fForm.append(zSel, iSel, fBtn);
      fForm.onsubmit = async (ev) => {
        ev.preventDefault();
        try {
          await v240Post("/v240/home/furniture", {action:"place", zone_id:zSel.value, item_id:iSel.value,
            owner_id:zSel.value.startsWith("bedroom:") ? zSel.value.slice(8) : ""});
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
    const ownerStatus = ownerCard(hub.owner || {is_home:true}, send);
    const extras = [homeNode("h2", "小屋家具与衣柜"), lifestyleGrid, plans, homeNode("h2", "小窝近况"), eventList(hub.timeline)];
    if (homeViewMode === "2d") {
      scene?.setActive(false);
      scene?.destroy();
      homePanel.replaceChildren(viewBar, ownerStatus, header, homeNode("h2", "公共区域"), shared,
        homeNode("h2", "私人卧室"), rooms, ...extras);
      return;
    }

    // 已挂载的抽屉共享此对象，每次刷新替换为当前引擎与请求版本的操作。
    const post = (path, data) => {
      if (current()) return v240Post(path, data).catch(error => showToast(error.message));
    };
    function applySession(live) {
      sessionVersion++;
      theaterVersion++;
      window.CityLifeHomeAdapter.mergeLive(hub,live);
      // update also plays the returned co_presence theater with the usual deduplication.
      scene.update(payload);
      if (live.active_session) scene.ownerWave();
    }
    Object.assign(homeActions, {
      onSetTheme:async theme => {
        const previous=hub.home_theme || "warm_wood";
        if (busy || !current() || theme===previous) return;
        // Invalidate live reads started before this optimistic write.
        sessionVersion++;
        hub.home_theme=theme;
        scene.update(payload);
        const saved=await send("home/theme",{theme},result=>{
          if (!result?.ok || result.home_theme!==theme) throw new Error("小窝主题保存失败");
        });
        if (!saved && current()) {
          hub.home_theme=previous;
          if (homeViewMode==="2.5d") scene.update(payload);
        }
      },
      onStartSession:(session_type,participants) => {
        const idempotency_key=window.crypto?.randomUUID?.() || Date.now()+"-"+Math.random().toString(36).slice(2);
        return send("home/session/start",{session_type,participants,idempotency_key},applySession);
      },
      onEndSession:session_id => send("home/session/end",{session_id},applySession),
      onRefresh:loadHome, onJump:jumpFromHome,
      onTriggerTheater:async () => {
        const sessionAtRequest=sessionVersion;
        if (!current()) return;
        try {
          const res = await window.cityLifeV2Fetch("/api/v2/home/theater/trigger", {
            target, method:"POST", body:JSON.stringify({})
          });
          if (!current() || sessionAtRequest !== sessionVersion || homeViewMode !== "2.5d" || !res.mini_theater) return;
          theaterVersion++;
          hub.mini_theater = res.mini_theater;
          scene.playTheater(res.mini_theater,true);
        } catch (error) {
          if (current()) showToast(error.message);
        }
      },
      onQuickChat:(character_id, message, speak, request_id, history) => window.cityLifeV2Fetch("/api/v2/home/quick-chat", {
        target, method: "POST", body: JSON.stringify({ character_id, message, speak, request_id, history })
      }),
      avatar:qqAvatarEl,
      onCallToLivingRoom:cid => homeActions.onInviteToZone(cid,"living_room","应主人招呼来到客厅沙发旁"),
      onInviteToZone:(cid,zone_id,activity) => send("home/zone", {
        character_id:cid, scope:"public", zone_id, activity, is_home:true
      }, () => {
        const destination={living_room:"来客厅",study:"去二层书房",kitchen:"去餐厨",
          balcony:"去观景露台",bathroom:"去三层洗漱间"};
        showToast("已招呼" + homeName(cid) + destination[zone_id]);
        return loadHome();
      }),
      onAddGuestbookNote:(text, target_cid) => send("home/guestbook", {text, target_cid, author:"主人"}, () => {
        showToast("便签已贴到玄关留言墙");
        return loadHome();
      }),
      onOpenVoice:cid => jumpFromHome("voice",{cid}),
      onTakePhoto:cid => takePhoto(cid || selectedId),
      onFallback2d:reason => {
        homeViewMode = "2d";
        showToast("3D 小窝暂不可用，已切换到卡片视图 · " + reason);
        renderHome(hub, wishes, today, target, current);
      },
      onChangeOotd:(character_id, outfit_id) => post("/v240/wardrobe/ootd", {character_id, outfit_id}),
      onPlaceFurniture:(zone_id, item_id, owner_id) => post("/v240/home/furniture", {action:"place", zone_id, item_id, owner_id}),
      onToggleFurniture:(zone_id, item_id, placed) => post("/v240/home/furniture", {action:"toggle", zone_id, item_id, placed}),
      onAddItem:(item,name) => item==="entryway"
        ? send("home/items",{name,zone_id:"living_room",scope:"public",category:"entryway_gift"},()=>{
          showToast("已把「"+name+"」摆进玄关");
          return loadHome();
        })
        : send("home/items",item),
      onDeleteItem:async item => {
        if (await window.cityLifeConfirm("确认移除「" + item.name + "」？")) send("home/items/" + encodeURIComponent(item.id));
      }
    });
    let details = homePanel.querySelector(".home-extra-details");
    if (!details || !homePanel.contains(homeHost)) {
      details = homeNode("details", "", "home-extra-details");
      homePanel.replaceChildren(viewBar, homeHost, details);
    } else homePanel.querySelector(".home-view-bar").replaceWith(viewBar);
    details.replaceChildren(homeNode("summary", "主人状态 · 心愿与今晚顺路 · 全部家具与衣柜 · 小窝近况"), ownerStatus, ...extras);
    try {
      if (!scene.isMounted(homeHost)) scene.mount(homeHost, homeActions);
      scene.update(payload);
      syncHomeScene();
    } catch (error) {
      homeActions.onFallback2d(error.message);
    }
  }

  let placesVersion = 0;
  const environment = document.createElement("div");
  environment.className = "environment-status";
  environment.setAttribute("role", "status");
  const toolsHost = document.querySelector(".window-tools");
  if (el("widget-content")) el("widget-content").prepend(environment);
  else if (toolsHost) toolsHost.after(environment);
  const placesSection = document.createElement("section");
  placesSection.className = "real-world settings-card";
  placesSection.setAttribute("aria-label", "真实世界地点");
  placesSection.replaceChildren(el("static-placesSection").content.cloneNode(true));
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
      if (!el("tab-settings").hidden) loadApiCenter();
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
          removePhoto.onclick = async () => {
            if (await window.cityLifeConfirm("删除这张参考图？")) runPlaceAction(removePhoto, target, () =>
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
      remove.addEventListener("click", async () => {
        if (await window.cityLifeConfirm(`删除“${place.name}”及其全部参考图？`)) runPlaceAction(remove, target, () => window.cityLifeV2Fetch(path, {method: "DELETE", target}));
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
      else { animateZoom.target = null; draw(); }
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

  const walletPanel = window.createCityWallet({
    el, fetchJson, normalize:normaliseEconomy, selected:()=>selectedId,
    present(data) {
      economyData = data;
      if (data && careerData?.wallet) careerData.wallet.balance = data.balance;
      renderWalletBalance();
    },
    deliver:gift_id=>saveManagement("economy","/gifts/deliver",{character_id:selectedId,gift_id})
  });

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
    const events = el("journey-events");
    events.replaceChildren();
    const entry = parts => {
      const li = document.createElement("li");
      li.textContent = parts.filter(Boolean).join(" · ");
      events.append(li);
    };
    for (const plan of careerData?.pair_plans ?? []) {
      entry(["虚拟 QQ", companionName(plan.sender)+" → "+companionName(plan.to),
        plan.topic, plan.label,
        plan.shared_window?.start && "共同空档 "+plan.shared_window.start.slice(0,16).replace("T"," "),
        plan.conflict, ["pending", "accepted"].includes(plan.status) && plan.expires &&
          "有效期至 "+new Date(plan.expires*1000).toLocaleString("zh-CN")]);
    }
    for (const row of careerData?.journeys ?? []) {
      entry([row.date,row.city,row.reason,
        row.target != null && "决策前已存 "+money(row.saved)+" / "+money(row.target),
        row.gap > 0 && "可用资金还差 "+money(row.gap),
        row.debt && "有未清贷款",
        row.fare != null && (row.mode==="flight"?"飞机":"火车")+"往返报价 "+money(row.fare),
        row.possible_start ? "当时可选 "+row.possible_start.slice(0,16).replace("T"," ") :
          row.possible_start === null && "当时七天内未找到合适空档"]);
    }
    el("journey-log").hidden = !events.childElementCount;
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
    const feedback = careerData?.growth;
    const growthEvents = el("growth-events");
    growthEvents.replaceChildren();
    const rows = Array.isArray(feedback?.entries) ? feedback.entries : [];
    const showGrowth = rows.length > 0 || Boolean(feedback?.pending_obstacle);
    el("growth-log").hidden = !showGrowth;
    const growthLine = (text) => {
      const item = document.createElement("li");
      item.textContent = text;
      growthEvents.append(item);
    };
    if (showGrowth) {
      if (feedback.current_blocker) growthLine("当前卡点　" + feedback.current_blocker);
      if (feedback.next_try) growthLine("下次尝试　" + feedback.next_try);
      const proof = feedback.latest_proof;
      if (proof?.original && proof?.revision) {
        growthLine("原稿　" + proof.original);
        growthLine("改稿　" + proof.revision);
      } else if (proof?.tier_after != null) {
        growthLine(`突破核验　${proof.tier_before} → ${proof.tier_after} 级`);
      } else {
        growthLine("尚无下一稿改稿或突破核验，不虚构进步");
      }
      const labels = {pending_verification:"待核验", verified_change:"改稿已核验", no_change:"未核实改动",
        breakthrough_ok:"突破成功", breakthrough_retry:"突破未通过"};
      for (const row of rows) {
        growthLine([row.day, row.track, labels[row.status] || "待核验", row.blocker, row.next_try].filter(Boolean).join(" · "));
      }
    }
    const eventLog = el("event-chain-log");
    const eventList = el("event-chain-events");
    const eventRows = Array.isArray(careerData?.events?.entries) ? careerData.events.entries : [];
    eventList.replaceChildren();
    eventLog.hidden = eventRows.length === 0;
    for (const row of eventRows) {
      if (!row || typeof row !== "object") continue;
      const item = document.createElement("li");
      item.textContent = [row.date, row.title, row.poi_name, row.label,
        row.blocker && `卡点：${row.blocker}`,
        row.next_try && `下次尝试：${row.next_try}`].filter(Boolean).join(" · ");
      eventList.append(item);
      if (row.status === "resolved" && row.resolution?.proof) {
        const proof = document.createElement("li");
        const evidence = row.resolution.proof;
        proof.textContent = row.resolution.kind === "column_revision"
          ? `真实闭环依据：专栏改稿 · ${evidence.original} → ${evidence.revision}`
          : `真实闭环依据：梦想突破 · ${evidence.tier_before} → ${evidence.tier_after} 级`;
        eventList.append(proof);
      }
    }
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
          income_source: entry.income_source || "",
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
    if (name === "economy") return walletPanel.load();
    if (!force && (name === "owner" ? ownerSchedule : transportData)) return;
    const version = ++managementVersion, cid = selectedId;
    managementStatus(name).textContent = "正在读取…";
    try {
      const data = await fetchJson(name === "owner" ? "/owner_schedule" : `/transports?character_id=${encodeURIComponent(cid)}`);
      if (version !== managementVersion || cid !== selectedId) return;
      if (name === "owner") {
        const parsed = normaliseSchedule(data.owner_schedule, data.today_date);
        if (!parsed) throw new Error("后端时间表格式不兼容");
        ownerSchedule = parsed;
        if(el("festival-form").hidden && data.festivals) showFestivals(data.festivals);
        renderSchedule();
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
    const cid = selectedId, connection = connectionVersion, version = managementVersion;
    const current = () => cid === selectedId && connection === connectionVersion && version === managementVersion;
    saveManagement.busy = true;
    managementStatus(name).textContent = "正在保存…";
    try {
      const result = await postJson(path, name === "economy" ? {...payload, compact:true} : payload);
      if (!current()) return;
      if (name === "economy") {
        await walletPanel.saved(payload.daily_allowance, result);
        if (payload.amount !== undefined && Number(el("allowance-amount").value) === payload.amount) el("allowance-amount").value = "";
      } else await loadManagement(name, true);
      if (current()) showToast("已保存");
    } catch (error) { if (current()) managementStatus(name).textContent = `保存失败：${error.message}`; }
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
    const management = path === "/trpg" || path.startsWith("/tavern?") || path === "/festivals" || path.startsWith("/economy") || path === "/owner_schedule" ||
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
      if (path === "/tavern" || path === "/trpg") timeoutMs = 60000;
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
    for (const selector of [".map-legend-wrap", ".map-legend", ".map-scale", ".map-controls"]) {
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
      img.addEventListener("load", draw, {once:true});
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
    draw();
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
    if (!ctx || !visibleMap()) return;
    const p = projection();
    routeLabelRect = null;
    const detailed = camera.zoom >= 1.2;
    layers.draw(mapData, p, gesture?.dragged || animateZoom.target != null,
      () => { drawParks(p); drawRoads(p, detailed); },
      () => drawPlaces(p, detailed));
  }

  function drawPlaces(p, detailed) {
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
    el("zoom-level").textContent = `${camera.zoom.toFixed(1)}x`;
    const km = Number(mapData?.city_map?.map_width_km) || 7;
    document.querySelector(".map-scale span").style.width = `${Math.max(10, p.s * 1000 / km)}px`;
    if (mapData?.demo_mode || stateData?.demo_mode) {
      ctx.fillStyle = "rgba(91,112,97,.55)";
      ctx.font = "9px sans-serif";
      ctx.textAlign = "right";
      ctx.fillText("OFFLINE PREVIEW", p.w - 12, 17);
    }
    return {p, placed, circles, blocked};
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
    const slp = stateData?.sleep_state;
    el("current-place").textContent = (tr && tr.in_transit)
      ? `路上 · ${trDest}（剩 ${trEta} 分钟）`
      : (slp && slp.is_sleeping)
        ? `💤 ${slp.label || "正在睡觉"}`
        : (stateData?.active_block?.poi_name || "自由活动中");
    el("compact-weather").textContent = `${el("temperature").textContent} · ${el("rain-status").textContent}`;
    el("compact-summary").textContent = (tr && tr.in_transit)
      ? safe(tr.incident?.causal_text || tr.status_text, "正在赶路中")
      : (slp && slp.is_sleeping)
        ? safe(slp.detail, "在卧室熟睡中")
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
    const isCloud = el("image-backend")?.value === "cloud";
    if (el("cloud-image-box")) el("cloud-image-box").hidden = !isCloud;
    if (el("comfy-family-wrap")) el("comfy-family-wrap").hidden = isCloud;
    [
      "image-backend", "image-window-start", "image-window-end", "auto-fill-images", "model-family",
      "enable-comp-diversity", "cloud-image-base", "cloud-image-key", "cloud-image-model", "cloud-image-size", "cloud-image-ref",
      "quota-daily-hajimi", "quota-daily-dafeiyu", "quota-daily-gpt", "quota-daily-mang",
      "quota-comic-hajimi", "quota-comic-dafeiyu", "quota-comic-gpt", "quota-comic-mang",
    ].forEach((id) => {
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
    if (el("image-backend")) el("image-backend").value = settingsData.image_backend === "cloud" ? "cloud" : "comfy";
    if (el("enable-comp-diversity")) el("enable-comp-diversity").checked = settingsData.enable_composition_diversity !== false;
    if (el("cloud-image-base")) el("cloud-image-base").value = settingsData.cloud_image_api_base || "";
    if (el("cloud-image-key")) el("cloud-image-key").value = "";
    if (el("cloud-key-status")) el("cloud-key-status").textContent = settingsData.has_cloud_image_key ? "已安全保存云端生图 API Key（不回显）" : "尚未配置云端生图 API Key";
    if (el("cloud-image-model")) el("cloud-image-model").value = settingsData.cloud_image_model || "gpt-image-1";
    if (el("cloud-image-size")) el("cloud-image-size").value = settingsData.cloud_image_size || "1024x1024";
    if (el("cloud-image-ref")) el("cloud-image-ref").checked = Boolean(settingsData.cloud_image_use_ref);
    const dq = settingsData.character_daily_image_quotas || {};
    const cq = settingsData.character_weekly_comic_quotas || {};
    ["hajimi", "dafeiyu", "gpt", "mang"].forEach((cid) => {
      if (el(`quota-daily-${cid}`)) el(`quota-daily-${cid}`).value = String(dq[cid] ?? 2);
      if (el(`quota-comic-${cid}`)) el(`quota-comic-${cid}`).value = String(cq[cid] ?? 2);
    });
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
      const week = budget.week, wish = budget.priority;
      if (week) {
        const summary = document.createElement("section");
        line(summary, "近 7 天 · 流入 " + number(week.inflow) + " 元", "支出 " + number(week.outflow) + " 元");
        line(summary, "其中赠予 " + number(week.gifts) + " 元", "借入 " + number(week.borrowed) + " 元");
        line(summary, "扣除赠予和借入后的净额", number(week.net_without_gifts_or_loans) + " 元");
        wallet.append(summary);
      }
      if (wish) {
        const card = document.createElement("section");
        line(card, "心愿 · " + wish.name, wish.reason);
        if (wish.next_label) line(card, wish.due ? "待回顾" : wish.review + " 再考虑", wish.next_label);
        wallet.append(card);
      }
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
      if (budget.purchase_hold) line(wallet,"暂缓购买",budget.purchase_hold);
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

  async function refresh(manual = false) {
    const version = ++refreshVersion;
    const cid = selectedId;
    el("refresh").disabled = true;
    try {
      const [mapResponse, stateResponse, settingsResponse] = await Promise.all([fetchJson("/map"), fetchJson(`/state?character_id=${encodeURIComponent(cid)}`), fetchJson("/settings")]);
      if (version !== refreshVersion) return;
      careerData = stateResponse.career_state ?? null;
      renderCareerPanel();
      if (!el("tab-economy").hidden) void walletPanel.sync(stateResponse, manual === true);
      mapData = mapResponse;
      stateData = stateResponse;
      if (!planning) {
        for (const draft of [stateData.plan, stateData.tomorrow_plan]) {
          if (!draft?.date) continue;
          const key = draft.date + "/" + cid;
          if (!draft.locked && draft.review_feedback?.startsWith("待审 · ")) {
            planRetries.set(key, {date: draft.date, cid, review: true, stamp:draft.generated_at,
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
    const previous = hoveredPoiId;
    hoveredPoiId = hit?.poi.poi_id || hit?.poi.shop_id || null;
    if (!hit) { tip.hidden = true; if (previous !== null) draw(); return; }
    const category = categories[hit.poi.category] || {label: hit.poi.category || "其它", icon: "·"};
    tip.textContent = hit.isShop ? `今日小店：${safe(hit.poi.name)}` : `${safe(hit.poi.name)} · ${category.icon} ${category.label}`;
    const rect = canvas.getBoundingClientRect();
    tip.style.left = `${Math.max(8, Math.min(rect.width - 220, x + 12))}px`;
    tip.style.top = `${Math.max(8, y - 24)}px`;
    tip.hidden = false;
    if (previous !== hoveredPoiId) draw();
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
    for (const {date, cid, review, issue, stamp} of planRetries.values()) {
      const button = document.createElement("button");
      button.type = "button";
      button.disabled = planning;
      button.textContent = date.slice(5) + " " + companionName(cid) + " · " +
        (review ? "待审" : issue.stage + "失败") + "（" + issue.reason + "） · " +
        (review ? "重新审阅" : "单独重试");
      button.onclick = () => generatePlan(date, cid, review);
      if(!review){box.append(button);continue;}
      const group=document.createElement("details"), summary=document.createElement("summary");
      const key="city.review."+activeBase+"."+cid+"."+date;
      summary.textContent=date.slice(5)+" "+companionName(cid)+" · 审阅未完成";
      group.open=true;
      try{group.open=sessionStorage.getItem(key)!==(stamp||date);}catch{}
      group.ontoggle=()=>{
        if(!group.isConnected)return;
        try{
          if(group.open)sessionStorage.removeItem(key);
          else sessionStorage.setItem(key,stamp||date);
        }catch{}
      };
      button.onclick=()=>{
        group.open=false;
        try{sessionStorage.setItem(key,stamp||date);}catch{}
        generatePlan(date,cid,true);
      };
      button.textContent="重新审阅（"+issue.reason+"）";
      group.append(summary,button);
      box.append(group);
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
            if (issue) planRetries.set(key, {date: result.date, cid: id, issue, stamp:result.stamps?.[id],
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

  function loadApiCenter() {
    window.cityLifeApiCenter?.load(showToast, async (target, patch) => {
      world.remember(target, patch);
      if (!patch || Object.keys(patch).some(k => k.startsWith("amap_") || k === "baidu_ak" || k === "clear_keys")) {
        void loadPlaces().catch(() => {});
      }
      const {settings} = await fetchJson("/settings");
      if (target === window.cityLifeV2Target()) applySettings(settings);
    });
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
      image_backend: el("image-backend")?.value === "cloud" ? "cloud" : "comfy",
      enable_composition_diversity: el("enable-comp-diversity")?.checked !== false,
      cloud_image_api_base: el("cloud-image-base")?.value.trim() || "",
      ...(el("cloud-image-key")?.value.trim() ? {cloud_image_api_key: el("cloud-image-key").value.trim()} : {}),
      cloud_image_model: el("cloud-image-model")?.value.trim() || "gpt-image-1",
      cloud_image_size: el("cloud-image-size")?.value || "1024x1024",
      cloud_image_use_ref: el("cloud-image-ref")?.checked !== false,
      character_daily_image_quotas: {
        hajimi: Number(el("quota-daily-hajimi")?.value ?? 2),
        dafeiyu: Number(el("quota-daily-dafeiyu")?.value ?? 2),
        gpt: Number(el("quota-daily-gpt")?.value ?? 2),
        mang: Number(el("quota-daily-mang")?.value ?? 2),
      },
      character_weekly_comic_quotas: {
        hajimi: Number(el("quota-comic-hajimi")?.value ?? 2),
        dafeiyu: Number(el("quota-comic-dafeiyu")?.value ?? 2),
        gpt: Number(el("quota-comic-gpt")?.value ?? 2),
        mang: Number(el("quota-comic-mang")?.value ?? 2),
      },
      companion_profiles: {
        hajimi: {name: el("name-hajimi")?.value.trim() || "哈基米", sprite: el("sprite-hajimi-choice")?.value || "coo_pet"},
        dafeiyu: {name: el("name-dafeiyu")?.value.trim() || "大肥鱼", sprite: el("sprite-dafeiyu-choice")?.value || "whale_pet"},
        gpt: {name: el("name-gpt")?.value.trim() || "GPT", sprite: el("sprite-gpt-choice")?.value || "dragon_pet"},
        mang: {name: el("name-mang")?.value.trim() || "芒", sprite: el("sprite-mang-choice")?.value || "mang_pet"},
      },
    };
    try { const result = await postJson("/settings", {patch}); applySettings(result.settings); loadApiCenter(); render(); showToast("伙伴与可视化设置已保存"); }
    catch (error) { showToast(error.message || "设置保存失败"); }
  }

  let phoneData = null, phoneTarget = null, phoneVersion = 0, phoneBusy = false;
  const phoneSwitches = document.querySelectorAll(".phone-power");
  let albumTicket=0, albumOwner="", albumBase="", albumPage=0;
  const gallery=el("city-album"), galleryList=el("album-list");
  function resetAlbum(cid,target){
    const base=JSON.stringify([target?.baseUrl,target?.serverId]);
    if(cid===albumOwner&&base===albumBase)return;
    albumOwner=cid;albumBase=base;albumTicket++;albumPage=0;
    gallery.open=false;
    galleryList.replaceChildren();
    el("album-date").value="";
    el("album-trip").setAttribute("aria-pressed","false");
    el("album-all").setAttribute("aria-pressed","true");
    el("album-count").textContent="本地留影";
    el("album-nav").hidden=true;
    if(el("photo-dialog")?.open) el("photo-dialog").close();
    el("photo-dialog-img")?.removeAttribute("src");
  }
  function albumNode(tag,text,cls){
    const x=document.createElement(tag);
    if(text)x.textContent=text;
    if(cls)x.className=cls;
    return x;
  }
  async function loadAlbum(page=0){
    const ticket=++albumTicket, cid=selectedId, target=window.cityLifeV2Target();
    if(!gallery.open||!target?.serverId||cid!==albumOwner)return;
    const travel=el("album-trip").getAttribute("aria-pressed")==="true";
    const day=el("album-date").value;
    const current=()=>ticket===albumTicket&&gallery.open&&selectedId===cid&&window.cityLifeV2Target()===target;
    galleryList.textContent="正在整理本地照片…";
    el("album-nav").hidden=true;
    el("album-count").textContent="";
    try {
      const data=await window.cityLifeV2Fetch("/api/v2/album",{method:"POST",target,body:JSON.stringify({character_id:cid,day,travel,page})});
      if(!current()||data.character_id!==cid)return;
      if(page&&!data.groups.length)return loadAlbum();
      albumPage=page;
      el("album-date").max=data.today;
      el("album-count").textContent=data.total+" 张";
      galleryList.replaceChildren();
      if(!data.total)galleryList.textContent=travel?"所选日期还没有旅行留影。":"还没有留影。城市生成场景配图后，会自动出现在这里。";
      for(const group of data.groups){
        const heading=albumNode("strong",group.day);
        const grid=albumNode("div","","album-grid");
        galleryList.append(heading,grid);
        for(const p of group.photos){
          if(!p.url.startsWith("/media?"))continue;
          const url=target.baseUrl+p.url;
          const btn=albumNode("button"),image=albumNode("img");
          btn.type="button";
          const title=(p.travel&&p.poi_name!=="旅途留影"?"旅行 · ":"")+p.poi_name;
          btn.title=[title,p.activity,p.mood].filter(Boolean).join(" · ");
          image.alt=title;image.loading="lazy";image.decoding="async";
          image.onerror=()=>{btn.disabled=true;btn.textContent="原图已失效";};
          image.src=url;
          btn.append(image,albumNode("span",title));
          btn.onclick=()=>{
            if(selectedId!==cid||window.cityLifeV2Target()?.baseUrl!==target.baseUrl||window.cityLifeV2Target()?.serverId!==target.serverId||ticket!==albumTicket)return;
            openPhotoDialog(p,url);
            el("photo-dialog-meta").textContent=[group.day,p.start_at.slice(11,16),p.activity,p.mood].filter(Boolean).join(" · ");
          };
          grid.append(btn);
        }
        const labels=[...group.moments.map(m=>"和"+m.peer+" · "+m.kind+(m.topic?" · "+m.topic:"")),
          ...group.notes.map(n=>"笔记 · "+n),...group.films.map(t=>"观影手记 · "+t)];
        if(labels.length){
          const records=albumNode("details","","album-records");
          records.append(albumNode("summary","同日记录 · "+labels.length));
          for(const text of labels) records.append(albumNode("p",text));
          galleryList.append(records);
        }
      }
      el("album-nav").hidden=data.total<=12;
      el("album-prev").disabled=!page;
      el("album-next").disabled=(page+1)*12>=data.total;
      el("album-page").textContent=(page+1)+" / "+Math.ceil(data.total/12);
    }catch(e){
      if(ticket===albumTicket)galleryList.textContent="暂时无法读取相册，请刷新后再试。";
    }
  }
  gallery.ontoggle=()=>{if(gallery.open)loadAlbum();else{albumTicket++;galleryList.replaceChildren();}};
  for(const k of ["all","trip"])el("album-"+k).onclick=()=>{
    for(const item of ["all","trip"])el("album-"+item).setAttribute("aria-pressed",String(item===k));
    loadAlbum();
  };
  el("album-date").onchange=()=>loadAlbum();
  el("album-refresh").onclick=()=>loadAlbum();
  el("album-recent").onclick=()=>{el("album-date").value="";loadAlbum();};
  el("album-prev").onclick=()=>loadAlbum(Math.max(0,albumPage-1));
  el("album-next").onclick=()=>loadAlbum(albumPage+1);


  let lastPost=null;
  const noticeDestinations={private:"pocket-inbox",circle:"pocket-group",invite:"invite-box",
    post:"post-friends",qq:"real-qq",notes:"pocket-book"};
  function appendSticker(bubble,msg){
    if(!msg.sticker?.url?.startsWith("/api/v2/stickers/image?") || !window.cityLifeV2Target())return;
    const figure=phoneEl("figure","qq-sticker-bubble");
    const img=phoneEl("img","qq-sticker-img");
    img.loading="lazy";
    img.crossOrigin="anonymous";
    img.alt=msg.sticker.caption||"表情包";
    img.src=window.cityLifeV2Url(msg.sticker.url);
    figure.append(img,phoneEl("figcaption","",msg.sticker.caption||""));
    bubble.append(figure);
  }
  function closeExternalViews(){
    closePost();
    el("real-qq").open=false;
    clearQQ();
  }
  function noticeSummary(data){
    const count=x=>Number.isSafeInteger(x)&&x>0?x:0;
    const card=data?.social?.card, cid=data?.character_id;
    const pending=!!(card?.incoming && card.status==="pending" && card.sender!==cid &&
      (card.members?card.members.includes(cid)&&!card.accepted?.includes(cid):card.to===cid));
    const personal=count(data?.pocket?.unread),circle=count(data?.pocket?.group?.unread);
    return {personal,circle,pending,unread:personal+circle};
  }
  function renderNotice(data){
    const box=el("notice-center"),cid=data?.character_id,target=window.cityLifeV2Target();
    if(!cid||cid!==selectedId||box.dataset.owner!==cid||lastPost&&lastPost.target!==target){
      lastPost=null;
      box.open=false;
      box.dataset.owner=cid||"";
    }
    box.hidden=!data?.pocket||cid!==selectedId||el("bay").dataset.device==="tv";
    const {personal,circle,pending,unread}=noticeSummary(data);
    el("notice-owner").textContent=cid?(companionName(cid)||cid):"";
    el("notice-now").textContent=data?.status||"等待设备就绪";
    el("notice-note").textContent=pending?"有伙伴等你回应，进入邀约查看详情。":unread?
      "私信 "+personal+" 条 · 小群 "+circle+" 条。打开消息不会自动标记已读。":
      "手机和电脑共用提醒。点选通信应用会切回手机。";
    const total=el("notice-total");
    total.textContent=[unread?unread+" 条未读":"",pending?"1 个邀约":"",lastPost?.count?"星邮 "+lastPost.count+" 个会话":""].filter(Boolean).join(" · ")||"暂无新提醒";
    const bell=el("bay").querySelector('[data-app="virtual"]');
    if(bell)bell.classList.toggle("unread",!!(unread||pending));
    total.classList.toggle("lit",!!(unread||pending||lastPost?.count));
    function set(k,label,lit=false,disabled=false){
      const b=el("notice-"+k);
      b.querySelector("span").textContent=label;
      b.classList.toggle("lit",lit);
      b.disabled=phoneBusy||!data||disabled;
    }
    set("private",personal?personal+" 条未读":"查看私信与作品",!!personal);
    set("circle",circle?circle+" 条未读":"查看群聊与活动",!!circle,!data?.pocket?.group);
    set("invite",pending?"待回应":data?.social?.card?"查看进度":"查看邀约",pending,!data?.enabled||!data.social);
    set("post",lastPost?lastPost.time+" · "+lastPost.count+" 个新信会话"+(lastPost.pending?" · 待核对":""):"打开后同步",!!lastPost?.count);
    set("qq","打开私聊预览");
    set("notes","查看个人记录");
  }
  for(const [key,id] of Object.entries(noticeDestinations)){
    el("notice-"+key).onclick=()=>{
      const cid=selectedId,target=window.cityLifeV2Target();
      if(phoneBusy||phoneData?.character_id!==cid||phoneTarget!==target||!target?.serverId)return;
      const dest=el(id),invite=key==="invite";
      el("notice-center").open=false;
      if(!invite&&bay.dataset.device!=="phone")showDevice(false);
      openPane(invite?"invite":({private:"virtual",circle:"virtual",post:"starpost",qq:"real",notes:"notes"})[key]);
      if(!invite){
        for(const other of Object.values(noticeDestinations)){
          if(other!==id&&other!=="invite-box")el(other).open=false;
        }
        dest.open=true;
        if(key==="circle"&&bay.dataset.device==="phone")openQQThread("group");
      }
      requestAnimationFrame(()=>{
        if(selectedId!==cid||window.cityLifeV2Target()!==target||!dest.getClientRects().length)return;
        const focus=invite?el("invite-mode"):dest.querySelector("summary");
        if(focus&&focus.getClientRects().length)focus.focus({preventScroll:true});
        dest.scrollIntoView({block:"nearest"});
      });
    };
  }
  let postTicket=0,postRequest=null;
  function resetPost(){
    ++postTicket;
    postRequest?.abort(); postRequest=null;
    for(const id of ["post-count","post-state","post-people","post-rows","post-name","post-who"])el(id).replaceChildren();
    el("post-thread").hidden=true;
    el("post-mark").onclick=null;
    el("post-refresh").disabled=false;
  }
  async function loadPost(op="list",peer="",receipt="",owner=""){
    const box=el("post-friends"),cid=selectedId,target=window.cityLifeV2Target();
    resetPost();
    if(!box.open||document.hidden||!cid||phoneData?.character_id!==cid||!target?.serverId||el("tab-digital").hidden||el("bay").dataset.device!=="phone")return;
    const ticket=postTicket,controller=new AbortController();
    postRequest=controller;
    const timer=setTimeout(()=>controller.abort(),28000);
    el("post-who").textContent=companionName(cid)||cid;
    el("post-state").textContent="正在核对星邮账号和好友…";
    el("post-refresh").disabled=true;
    try{
      const url=new URL(target.baseUrl+"/api/v2/post-friends",location.href);
      if(url.origin!==location.origin)throw Error();
      const res=await fetch(url,{method:"POST",cache:"no-store",credentials:"omit",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify({cid,op,peer,receipt,owner}),signal:controller.signal});
      if(!res.ok)throw Error();
      const data=await res.json();
      if(ticket!==postTicket||!box.open||cid!==selectedId||window.cityLifeV2Target()!==target)return;
      if(data.cid!==cid||data.peer!==peer||(owner&&data.owner!==owner))throw Error();
      lastPost={target,count:data.unread,pending:data.pending,time:new Date().toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit"})};
      renderNotice(phoneData);
      el("post-count").textContent=data.unread?data.unread+" 个会话有新信":data.friends.length+" 位";
      el("post-state").textContent=(data.first?"已建立提醒起点。":op==="mark"?"已在本机标记。":"已同步。")+
        (data.pending?data.pending+" 个会话待核对，请再次同步。":"")+(data.friends.length?"":"暂时没有外部好友。");
      const people=el("post-people");
      for(const f of data.friends){
        const item=document.createElement("button");
        item.type="button";
        item.className="qq-contact-row"+(f.unread?" has-unread":"");
        const badge=document.createElement("span");
        badge.className="qq-avatar qq-avatar-letter";
        badge.textContent=String(f.name||"?").trim().slice(0,1)||"?";
        const info=document.createElement("span");
        info.className="qq-contact-info";
        const nm=document.createElement("strong");
        nm.textContent=f.name;
        const sub=document.createElement("small");
        sub.textContent=f.id+(f.unread?" · 有新信":"");
        info.append(nm,sub);
        item.append(badge,info);
        if(f.unread){
          const dot=document.createElement("span");
          dot.className="qq-unread";
          dot.textContent="新";
          item.append(dot);
        }
        item.setAttribute("aria-pressed",String(peer===f.id));
        item.onclick=()=>loadPost("open",f.id,"",data.owner);
        people.append(item);
        if(f.id===peer)el("post-name").textContent=f.name+" · "+f.id;
      }
      if(!data.friends.length){
        const empty=document.createElement("p");
        empty.className="qq-empty-inline";
        empty.textContent="暂时没有外部好友。";
        people.append(empty);
      }
      if(peer){
        const rows=el("post-rows"), button=el("post-mark");
        el("post-thread").hidden=false;
        button.disabled=!data.receipt;
        button.onclick=()=>loadPost("mark",peer,data.receipt,data.owner);
        if(!data.messages.length){
          const empty=document.createElement("p");
          empty.className="qq-empty-inline";
          empty.textContent="暂无近期私信。";
          rows.append(empty);
        }
        for(const row of data.messages){
          const card=document.createElement("article"),label=document.createElement("small"),text=document.createElement("p");
          card.className="qq-msg "+(row.mine?"pocket-out qq-msg-own":"pocket-in");
          label.className="qq-msg-meta";
          text.className="qq-text";
          label.textContent=(row.mine?"我":"对方")+" · "+new Date(row.at).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
          text.textContent=row.text;
          card.append(label,text);rows.append(card);
        }
        rows.scrollTop=rows.scrollHeight;
      }
    }catch{
      if(ticket===postTicket)el("post-state").textContent="同步未完成。请确认本机星邮在线，再点同步好友。新信有变化时请重新查看。";
    }finally{
      clearTimeout(timer);
      if(ticket===postTicket){postRequest=null;el("post-refresh").disabled=false;}
    }
  }
  el("post-friends").ontoggle=()=>loadPost();
  el("post-refresh").onclick=()=>loadPost();
  function closePost(){el("post-friends").open=false;resetPost();}
  window.addEventListener("pagehide",closePost);
  document.addEventListener("visibilitychange",()=>{if(document.hidden)closePost();});
  let biliTicket=0,biliPolling=false;
  const biliActions=["guest","login","personal"];
  let identityJump=null, readingJump=null;
  function localIdentityLink(cid,target){
    const url=new URL(target.baseUrl||"/",location.href);
    if(url.protocol!=="http:"||!["127.0.0.1","localhost"].includes(url.hostname)||url.username||url.password)return false;
    const link=new URL("/panel/",url.origin);
    link.hash="bili="+encodeURIComponent(cid);
    el("bili-open").href=link.href;
    el("bili-address").textContent=link.href;
    el("bili-local").hidden=false;
    return true;
  }
  function playbackReason(){
    if(phoneData?.character_id!==selectedId)return "";
    return phoneData.video_active?"正在试播，结束后可切换身份。":phoneData.video_queue?"已排队等待空闲时段。试播结束后可切换身份，也可在下方取消待播。":"";
  }
  function resetBili(){
    ++biliTicket;
    el("bili-refresh").disabled=false;
    el("bili-local").hidden=true;
    el("bili-controls").hidden=false;
    el("bili-open").removeAttribute("href");
    el("bili-address").textContent="";
    biliPolling=false;
    el("bili-title").textContent="播放身份";
    el("bili-message").textContent="";
    biliActions.forEach(k=>el("bili-"+k).disabled=true);
  }
  async function biliMode(op){
    const cid=selectedId,target=window.cityLifeV2Target(), box=el("video-trial");
    if(!box.open||!target?.serverId||!cid)return resetBili();
    if(op!=="read"){
      const role=companionName(cid)||cid;
      if(op==="login"&&!await window.cityLifeConfirm("为 "+role+" 打开独立 Edge 浏览器。请自行登录 B 站，完成后关闭独立窗口。不会切换播放模式。"))return;
      if(op==="personal"&&!await window.cityLifeConfirm("允许 "+role+" 使用其独立浏览器播放？可能影响账号历史与推荐，未确认登录会停止播放。"))return;
    }
    const ticket=++biliTicket;
    el("bili-refresh").disabled=true;
    let status=0,embedded=false;
    el("bili-local").hidden=true;
    el("bili-controls").hidden=false;
    biliActions.forEach(k=>el("bili-"+k).disabled=true);
    try{
      const url=new URL(target.baseUrl+"/api/v2/bili-mode",location.href);
      embedded=url.origin!==location.origin||window.origin==="null";
      if(embedded)throw Error();
      const r=await fetch(url,{method:"POST",cache:"no-store",credentials:"omit",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify({cid,op}),signal:AbortSignal.timeout(4000)});
      status=r.status;
      if(!r.ok)throw Error();
      const data=await r.json();
      if(ticket!==biliTicket||cid!==selectedId||window.cityLifeV2Target()!==target||!box.open)return;
      if(data.cid!==cid)throw Error();
      biliPolling=data.busy||data.locked;
      el("bili-title").textContent=(companionName(cid)||cid)+" · "+(data.personal?"个人模式":"游客模式");
      el("bili-message").textContent=data.locked?(playbackReason()||"有未结束的邀约或观影任务，结束后可切换身份。"):data.message;
      for(const k of biliActions)el("bili-"+k).disabled=data.locked||data.busy||k===(data.personal?"personal":"guest");
      if(op==="guest"||op==="personal")syncPhone("read");
    }catch{
      if(ticket!==biliTicket||cid!==selectedId||window.cityLifeV2Target()!==target)return;
      biliPolling=false;
      const local=(embedded||status===403)&&localIdentityLink(cid,target);
      el("bili-controls").hidden=local;
      el("bili-title").textContent=(companionName(cid)||cid)+" · 播放身份";
      const reason=embedded?"当前页面无法直接管理登录，请在本机城市面板操作。":
        status===403?"当前页面未获登录管理权限，请从本机城市面板重新进入。":
        status===409?(op==="personal"?"请先启用数字生活，在独立 Edge 中登录并关闭窗口，再选择个人模式。":"暂时无法切换，请检查是否有其他登录窗口或播放任务。"):
        "播放身份读取失败，请确认城市服务在线后重试。";
      el("bili-message").textContent=reason+playbackReason();
      if(op!=="read"&&!embedded)setTimeout(()=>{if(ticket===biliTicket&&cid===selectedId&&box.open)biliMode("read");},5000);
    }finally{
      if(ticket===biliTicket)el("bili-refresh").disabled=false;
    }
  }
  el("bili-refresh").onclick=()=>biliMode("read");
  biliActions.forEach(k=>el("bili-"+k).onclick=()=>biliMode(k));
  el("video-trial").addEventListener("toggle",()=>biliMode("read"));
  function pollBili() {if(biliPolling&&!document.hidden&&bay.dataset.pane==="video"&&!el("tab-digital").hidden&&!el("bili-refresh").disabled)biliMode("read");}
  let qqTicket=0;
  function clearQQ(note=""){
    ++qqTicket;
    const list=el("qq-items");
    list.replaceChildren();
    el("qq-state").textContent=note;
    if(note){
      const empty=document.createElement("p");
      empty.className="qq-empty-inline";
      empty.textContent=note;
      list.append(empty);
    }
  }
  async function refreshQQ(){
    const box=el("real-qq"), cid=phoneData?.character_id||selectedId, target=window.cityLifeV2Target();
    const activeOnPhone=bay.dataset.device==="phone"&&bay.dataset.pane==="real";
    if((!box.open&&!activeOnPhone)||document.hidden||!cid||cid!==selectedId||!target?.serverId) return clearQQ();
    const ticket=++qqTicket;
    try{
      const url=new URL(target.baseUrl+"/api/v2/real-qq",location.href);
      const localHost=h=>h==="127.0.0.1"||h==="localhost"||h==="::1"||h==="[::1]";
      if(url.origin!==location.origin&&!(localHost(url.hostname)&&(location.origin==="null"||localHost(location.hostname)))) throw Error();
      const res=await fetch(url,{method:"POST",cache:"no-store",credentials:"omit",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify({cid}),signal:AbortSignal.timeout(3500)});
      if(!res.ok) throw Error();
      const data=await res.json();
      if(ticket!==qqTicket||cid!==selectedId||window.cityLifeV2Target()!==target||(!box.open&&!(bay.dataset.device==="phone"&&bay.dataset.pane==="real")))return;
      if(data.cid!==cid) throw Error();
      const stateText=!data.online?"未连接或未启用":!data.preview?"在线 · 仅状态（请在插件配置开启 preview）":"在线 · "+data.rows.length+" 条";
      el("qq-state").textContent=stateText;
      const list=el("qq-items");
      list.replaceChildren();
      const bar=document.createElement("div");
      bar.className="qq-real-bar";
      const badge=document.createElement("span");
      badge.className="qq-real-pill"+(data.online?" is-on":"");
      badge.textContent=stateText;
      const btn=document.createElement("button");
      btn.type="button";
      btn.className="qq-real-refresh";
      btn.textContent="刷新";
      btn.onclick=()=>void refreshQQ();
      bar.append(badge,btn);
      list.append(bar);
      for(const row of data.rows){
        const card=document.createElement("article"), av=document.createElement("span"), body=document.createElement("div"), head=document.createElement("div"), name=document.createElement("strong"), time=document.createElement("small"), text=document.createElement("p");
        card.className="qq-real-row";
        av.className="qq-avatar qq-avatar-letter";
        av.textContent=String(row.sender||"?").trim().slice(0,1)||"?";
        body.className="qq-real-body";
        head.className="qq-real-head";
        name.textContent=row.sender||"QQ 好友";
        time.textContent=new Date(row.at*1000).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
        head.append(name,time);
        text.className="qq-real-text";
        text.textContent=row.text;
        body.append(head,text);
        card.append(av,body);list.append(card);
      }
      if(!data.rows.length){
        const empty=document.createElement("p");
        empty.className="qq-empty-inline";
        empty.textContent=!data.online
          ?"真实 QQ 暂未连接或未启用（需 OneBot 在线且 real_qq_mode=preview）。"
          :!data.preview
            ?"真实 QQ 已在线（当前仅状态模式，不显示消息预览）。"
            :"已连接真实 QQ · 本次启动/重连后暂未收到新的私聊消息（不回溯历史记录，收到新私聊后会自动显示）。";
        list.append(empty);
      }
    }catch{
      if(ticket===qqTicket) clearQQ("请在本机城市面板（http://127.0.0.1:8765/）查看真实 QQ 预览");
    }
  }
  el("real-qq").ontoggle=refreshQQ;
  document.addEventListener("visibilitychange",refreshQQ);
  window.addEventListener("pagehide",clearQQ);
  /* ---------- 虚拟 QQ 壳：会话列表 <-> 聊天气泡（仿暗色 QQ） ---------- */
  const qqState={open:null,search:""};
  let qqLastData=null;
  function companionAvatarUrl(cid){
    const key=cid||selectedId;
    if(!key)return "";
    const sprite=companionSprite(key);
    const meta=PET_SPRITE_META[sprite]||PET_SPRITE_META.coo_pet;
    const custom=customImage(key);
    if(custom&&custom.naturalWidth&&custom.src)return custom.src;
    return el(meta.avatarId)?.getAttribute("src")||el(meta.imgId)?.getAttribute("src")||meta.avatarFile||"";
  }
  function fillAvatar(span,url,letter){
    if(!span)return span;
    span.replaceChildren();
    span.textContent=letter||"?";
    if(url){
      const img=document.createElement("img");
      img.src=url; img.alt=""; img.loading="lazy"; img.decoding="async";
      img.onerror=()=>img.remove();
      span.append(img);
    }
    return span;
  }
  function qqAvatarEl(cid,name,cls=""){
    const span=phoneEl("span","qq-avatar"+(cls?" "+cls:""));
    return fillAvatar(span,companionAvatarUrl(cid),String(name||cid||"?").trim().slice(0,1));
  }
  function qqPeerName(data,id){
    if(!id)return "伙伴";
    return data?.social?.peers?.find(p=>p.id===id)?.name||companionName(id)||String(id);
  }
  function qqTimeLabel(at){
    if(!at)return "";
    const d=new Date(at*1000);
    if(Number.isNaN(d.getTime()))return "";
    const now=new Date();
    if(d.toDateString()===now.toDateString())return d.toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit"});
    const y=new Date(now); y.setDate(now.getDate()-1);
    if(d.toDateString()===y.toDateString())return "昨天";
    return d.toLocaleDateString("zh-CN",{month:"numeric",day:"numeric"});
  }
  function qqConversations(data){
    const pocket=data?.pocket;
    if(!pocket)return [];
    const cid=data.character_id, convs=[];
    const group=pocket.group;
    if(group){
      const rows=group.messages||[];
      const last=rows.reduce((best,r)=>!best||(Number(r.at)||0)>(Number(best.at)||0)?r:best,null);
      const lastSender=last?qqPeerName(data,last.sender):"";
      convs.push({key:"group",kind:"group",name:"同城小群",preview:last?lastSender+": "+String(last.text||""):"还没有群聊消息，点 ⚙ 可开启同城群聊",
        time:last?qqTimeLabel(last.at):"",unread:Number(group.unread)||0,at:Number(last?.at)||0,count:rows.length,
        haystack:("同城小群 群聊 "+(last?lastSender+" "+String(last.text||""):"")).toLowerCase()});
    }
    const map=new Map();
    for(const m of pocket.messages||[]){
      const own=m.sender===cid, peer=own?m.to:m.sender;
      if(!peer)continue;
      let c=map.get(peer);
      if(!c){
        const name=qqPeerName(data,peer);
        c={key:"peer:"+peer,kind:"peer",peer,name,preview:"",time:"",unread:0,at:-1,count:0,haystack:name.toLowerCase()};
        map.set(peer,c);
      }
      c.count++;
      const ts=Number(m.at)||0;
      if(ts>c.at){
        c.at=ts;
        c.preview=(own?"我: ":"")+String(m.text||"");
        c.time=qqTimeLabel(m.at);
      }
      if(!own&&!m.read)c.unread++;
      c.haystack+=" "+String(m.text||"").toLowerCase()+(m.work?.title?" "+String(m.work.title).toLowerCase():"");
    }
    const peers=[...map.values()].sort((a,b)=>(b.at||0)-(a.at||0));
    convs.push(...peers);
    return convs;
  }
  function setQQDrawer(open){
    const drawer=el("qq-settings-drawer"), btn=el("qq-settings-toggle");
    if(!drawer)return;
    drawer.hidden=!open;
    if(btn)btn.setAttribute("aria-expanded",String(!!open));
  }
  function renderQQList(data){
    const list=el("qq-list"), empty=el("qq-empty");
    if(!list)return;
    list.replaceChildren();
    const convs=qqConversations(data);
    const q=String(qqState.search||"").trim().toLowerCase();
    const shown=q?convs.filter(c=>c.haystack.includes(q)):convs;
    if(empty){
      empty.hidden=!!shown.length;
      empty.replaceChildren();
      if(!shown.length){
        empty.append(phoneEl("strong","",q?"没有找到相关聊天":"还没有聊天"),
          phoneEl("span","",q?"换个关键词试试，或清空搜索。":"开启自主聊天后，同城伙伴的私信和群聊会出现在这里。点右上角 ⚙ 打开聊天设置。"));
      }
    }
    for(const c of shown){
      const row=phoneEl("button","qq-row"+(c.unread?" has-unread":""));
      row.type="button";
      row.dataset.qqOpen=c.key;
      row.setAttribute("role","listitem");
      const av=c.kind==="group"?phoneEl("span","qq-avatar qq-avatar-group","群"):qqAvatarEl(c.peer,c.name);
      const main=phoneEl("span","qq-row-main");
      const top=phoneEl("span","qq-row-top");
      top.append(phoneEl("strong","",c.name),phoneEl("time","",c.time||""));
      const bottom=phoneEl("span","qq-row-bottom");
      bottom.append(phoneEl("span","qq-preview",c.preview||"暂无消息"));
      if(c.unread)bottom.append(phoneEl("span","qq-unread",c.unread>99?"99+":String(c.unread)));
      main.append(top,bottom);
      row.append(av,main);
      row.onclick=()=>openQQThread(c.key);
      list.append(row);
    }
  }
  function renderQQShell(data){
    qqLastData=data||null;
    const shell=el("qq-shell");
    if(!shell)return;
    const cid=data?.character_id||selectedId;
    const meName=companionName(cid)||cid||"我";
    const meAv=el("qq-me-avatar");
    if(meAv){
      const topSrc=el("topbar-chibi-img")?.getAttribute("src");
      fillAvatar(meAv,(cid===selectedId&&topSrc)||companionAvatarUrl(cid),meName.slice(0,1));
    }
    if(el("qq-me-name"))el("qq-me-name").textContent=meName;
    const pocket=data?.pocket, group=pocket?.group;
    const peers=new Set((pocket?.messages||[]).map(m=>m.sender===cid?m.to:m.sender));
    if(qqState.open==="group"&&!group)qqState.open=null;
    if(qqState.open?.startsWith("peer:")&&!peers.has(qqState.open.slice(5)))qqState.open=null;
    const home=el("qq-home"), thread=el("qq-thread");
    const inThread=!!qqState.open;
    home.hidden=inThread; thread.hidden=!inThread;
    el("bay").dataset.qqThread=inThread?"1":"";
    if(!inThread){renderQQList(data);return;}
    const isGroup=qqState.open==="group";
    const mail=el("pocket-mail"), circle=el("circle-list");
    mail.hidden=isGroup; circle.hidden=!isGroup;
    const rows=group?.messages||[];
    const peer=isGroup?null:qqState.open.slice(5);
    if(!isGroup){
      for(const node of mail.children){
        if(node.dataset&&node.dataset.peer){
          node.hidden=node.dataset.peer!==peer;
        }
      }
    }
    const unread=isGroup?Number(group?.unread)||0:(pocket?.messages||[]).filter(m=>m.sender===peer&&m.to===cid&&!m.read).length;
    el("qq-thread-name").textContent=isGroup?"同城小群":qqPeerName(data,peer);
    el("qq-thread-sub").textContent=isGroup?"同城小群 · "+rows.length+" 条消息":"在线 · 同城伙伴";
    const readBtn=el("qq-thread-read");
    readBtn.hidden=!unread;
    readBtn.textContent=unread>1?"标为已读 ("+unread+")":"标为已读";
    el("qq-thread-foot-text").textContent=isGroup
      ?(group?.enabled?"同城群聊已开启 · 点击右上角 ⚙ 调整":"同城群聊未开启 · 点击右上角 ⚙ 调整")
      :(pocket?.enabled?"同城自主聊天模式 · 点击右上角 ⚙ 调整":"自主聊天未开启 · 点击右上角 ⚙ 调整");
    const moments=pocket?.shared||[];
    const momBtn=el("qq-thread-moments");
    momBtn.hidden=!moments.length;
    momBtn.textContent="共同经历 "+moments.length;
    const allBtn=el("qq-thread-allread");
    allBtn.hidden=!unread;
    allBtn.textContent=unread>1?"全部已读 ("+unread+")":"全部已读";
    requestAnimationFrame(()=>{
      const stream=el("qq-stream");
      if(stream)stream.scrollTop=stream.scrollHeight;
    });
  }
  function openQQThread(key){
    qqState.open=key||null;
    renderQQShell(qqLastData||phoneData);
  }
  function closeQQThread(){
    qqState.open=null;
    renderQQShell(qqLastData||phoneData);
  }
  async function markQQAllRead(){
    if(phoneBusy||!phoneData)return;
    const cid=phoneData.character_id;
    if(qqState.open==="group"){
      const rows=phoneData.pocket?.group?.messages||[];
      const latest=rows.reduce((best,r)=>!best||(Number(r.at)||0)>(Number(best.at)||0)?r:best,null);
      if(phoneData.pocket?.group?.unread&&latest)await syncPhone("group_read",latest.id);
      return;
    }
    const peer=qqState.open?.startsWith("peer:")?qqState.open.slice(5):null;
    if(!peer)return;
    for(let i=0;i<50;i++){
      if(phoneBusy||qqState.open!=="peer:"+peer)break;
      const msg=phoneData?.pocket?.messages?.find(m=>m.sender===peer&&m.to===cid&&!m.read);
      if(!msg)break;
      await syncPhone("mail_read",msg.id);
    }
  }
  function renderPocket(data) {
    resetAlbum(data?.character_id||"",window.cityLifeV2Target());
    const pocket=data?.pocket, input=el("pocket-input"), box=el("city-pocket");
    box.hidden=!pocket;
    if (!data || box.dataset.owner!==data.character_id || paneOwner?.target!==window.cityLifeV2Target()) {
      input.value="";
      phoneExtrasTicket++;
      paneOwner=data?{cid:data.character_id,target:window.cityLifeV2Target(),novel:0,music:0,memo:0,takeout:0,market:0,marketFilter:"all"}:null;
      for(const bar of document.querySelectorAll(".phone-autonomy"))bar.remove();
      el("memo-list").replaceChildren();
      el("memo-text").value=el("memo-status").textContent="";
      el("public-results").replaceChildren();
      el("public-query").value="";
      el("public-query").oninput=null;
      el("novel-shelf").replaceChildren();
      el("novel-reader").replaceChildren();
      el("novel-title").value=el("novel-text").value=el("novel-status").textContent="";
      clearMusicPane();
      el("pocket-takeout-content")?.replaceChildren();
      el("pocket-market-content")?.replaceChildren();
      for(const section of ["novel","music","memo","takeout","market"]){
        setPaneBusy(section,!!paneOwner&&phoneWrites.has(paneKey(paneOwner,section)));
      }
      stopDouyinPoll();
      el("douyin-box").replaceChildren();
      if(data&&bay.dataset.pane==="douyin")loadDouyin();
      closePost();resetBili();clearQQ();el("real-qq").open=false;
      el("pocket-group").open=el("pocket-shared").open=el("pocket-inbox").open=el("pocket-book").open=false;
      qqState.open=null; qqState.search="";
      if(el("qq-search-input"))el("qq-search-input").value="";
      if(el("pocket-mail-limit"))delete el("pocket-mail-limit").dataset.dirty;
      setQQDrawer(false);
      el("bay").dataset.qqThread="";
      box.dataset.owner=data?.character_id||"";
    }
    const mail=el("pocket-mail"), notes=el("pocket-notes");
    mail.replaceChildren(); notes.replaceChildren(); el("pocket-moments").replaceChildren();
    const list=el("circle-list"), group=pocket?.group, on=el("circle-on");
    list.replaceChildren();
    el("pocket-group").hidden=!group;
    if(group){
      const rows=group.messages||[];
      if(!phoneBusy) on.checked=group.enabled;
      on.disabled=phoneBusy||(!group.enabled&&(!pocket.auto_mail||pocket.model_changed||!data.writing?.scope));
      el("circle-count").textContent=group.unread?group.unread+" 条未读":rows.length+" 条";
      el("circle-read").disabled=phoneBusy||!group.unread;
      el("circle-state").textContent=(group.ready&&data.social?.mode!=="off"?"空闲、办公或步行乘车时均可接话，需 3 至 4 位伙伴在线。":group.enabled?"已暂停，请检查模型和邀约设置。":"需先开启虚拟 QQ 自主私信。")+" 每天最多 12 条（每人最多 4 句），未发言伙伴优先，按真实昵称、人设与当前天气上下文自然接话。";
      const name=k=>qqPeerName(data,k);
      const orderedRows=[...rows].sort((a,b)=>(Number(a.at)||0)-(Number(b.at)||0));
      for(const m of orderedRows){
        const own=m.sender===data.character_id;
        const card=document.createElement("article");
        card.className="qq-msg "+(own?"pocket-out qq-msg-own":"pocket-in")+(m.read||own?"":" is-unread");
        card.append(qqAvatarEl(m.sender,name(m.sender),"qq-msg-avatar"));
        const body=phoneEl("div","qq-msg-body");
        const meta=phoneEl("small","qq-msg-meta");
        const when=qqTimeLabel(m.at);
        const tags=[m.topic,m.activity?"活动":m.closing?"收尾":m.continued?"昨日续聊":m.follow?"接话":""].filter(Boolean).join(" · ");
        meta.textContent=(own?"我":name(m.sender))+(when?" · "+when:"")+(tags?" · "+tags:"");
        if(!m.read&&!own)meta.prepend(phoneEl("i","qq-dot"));
        const bubble=phoneEl("div","qq-bubble");
        bubble.append(phoneEl("p","qq-text",m.text));
        appendSticker(bubble,m);
        if(m.next)bubble.append(phoneEl("small","qq-next","接话 → "+name(m.next)));
        if(m.activity&&Array.isArray(m.participants)&&m.participants.length)bubble.append(phoneEl("small","qq-next","参与："+m.participants.map(name).join("、")));
        body.append(meta,bubble);
        card.append(body);
        list.append(card);
      }
      if(!list.childElementCount)list.append(phoneEl("div","qq-empty-inline","同城小群还没有消息。点右上角 ⚙ 可开启群聊。"));
    }
    if (!pocket) return;
    const badge=el("pocket-badge"), toggle=el("pocket-switch");
    badge.textContent=pocket.unread?pocket.unread+" 条未读":"同城私信";
    badge.classList.toggle("has-unread",pocket.unread>0);
    if(!phoneBusy) toggle.checked=pocket.enabled;
    toggle.disabled=phoneBusy||!data.enabled;
    const off=data.social?.mode==="off";
    el("pocket-hint").textContent=(!data.enabled?"请先开启虚拟手机。":off?"伙伴邀约已关闭，自主聊天暂停。":"空闲、办公或步行乘车时均可自然聊私信，条数可在下方自定义。")+
      "邀约回执单独保留，去「伙伴邀约」处理。不会发送到真实 QQ。";
    const echo=pocket.echo, link=el("echo-switch");
    el("echo-box").hidden=!echo;
    if(!phoneBusy)link.checked=!!echo?.enabled;
    link.disabled=phoneBusy||!echo;
    const logs=echo?.today||[];
    el("echo-status").textContent=(echo?.enabled?"已开启":"已关闭")+" · 今日 "+(echo?.used ?? logs.length)+"/2";
    const events=logs.map(row=>row.label+" · "+row.status);
    for(const row of echo?.skipped || [])events.push(row.label+" · "+row.status+"（未计入额度）");
    el("echo-events").textContent=events.join("　")||"今天暂无联动记录";
    const multi=el("pocket-multi");
    if(!phoneBusy) multi.checked=!!pocket.multi_chat;
    multi.disabled=phoneBusy||!pocket.enabled;
    const mailLimit=Number(pocket.mail_daily_limit)||6;
    el("pocket-turns").textContent="今日闲聊 "+(pocket.sent_count||0)+" / "+mailLimit+" 条 · 开启后支持连续多轮往来并记录共同经历（3 分钟节奏防刷屏）。";
    const limitInput=el("pocket-mail-limit"), limitSave=el("pocket-mail-limit-save"), limitHint=el("pocket-mail-limit-hint");
    if(limitInput){
      if(!phoneBusy && document.activeElement!==limitInput && !limitInput.dataset.dirty) limitInput.value=String(mailLimit);
      limitInput.disabled=phoneBusy||!pocket.enabled;
    }
    if(limitSave) limitSave.disabled=phoneBusy||!pocket.enabled;
    if(limitHint) limitHint.textContent="可设 1–30 条/天（当前 "+mailLimit+" 条，每个伙伴独立生效）";
    const moments=pocket.shared||[];
    el("pocket-shared-count").textContent=moments.length+" 条";
    if(!moments.length)el("pocket-moments").textContent="还没有共同经历。可以约伙伴一起看一段视频。";
    for(const item of moments){
      const card=document.createElement("article"), when=document.createElement("small"), title=document.createElement("p");
      const name=data.social?.peers?.find(p=>p.id===item.peer)?.name||companionName(item.peer)||item.peer;
      when.textContent=new Date(item.at*1000).toLocaleDateString("zh-CN")+(item.gained?" · 更熟悉了":"");
      title.textContent="和"+name+" · "+item.kind+(item.topic?" · "+item.topic:"");
      card.append(when,title);
      el("pocket-moments").append(card);
    }
    const ready=data.enabled&&data.online_access&&data.leisure_selected&&data.leisure_model_ready;
    for(const kind of ["mail","note"]){
      const id="pocket-ai-"+kind, box=el(id), on=pocket["auto_"+kind], isMail=kind==="mail";
      if(!phoneBusy) box.checked=on;
      box.disabled=phoneBusy||(!on&&(!ready||(isMail&&!pocket.enabled)));
      const done=isMail?(pocket.sent_today||pocket.sent_count>0):pocket.noted_today;
      el(id+"-info").textContent=on&&pocket.model_changed?"模型已变化，暂停使用。请关闭后重新开启。":
        !ready?"需开启手机联网，并为当前角色启用 AI 自主娱乐及模型。":
        isMail&&!pocket.enabled?"先打开同城自主聊天。":
        !isMail&&pocket.notes.length>=50?"记事本已满，自动记事暂停。":
        done?(isMail?"今天已自主发言，次数见下方。":"今天已自主记下一条。"):
        on?"随空闲娱乐决策一起处理，今天还没写。":
        isMail?"关闭时沿用本地短句。":"每天最多一条，手写笔记不上传。";
    }
    const share=data.work_share, works=el("pocket-works");
    if(!phoneBusy)works.checked=!!share?.enabled;
    works.disabled=phoneBusy||(!share?.enabled&&(!ready||!pocket.auto_mail||!data.writing?.scope||!pocket.enabled));
    el("pocket-works-info").textContent=share?.enabled&&!share.ready?"模型或权限已变化，请重新授权。":
      !pocket.auto_mail?"先开启 AI 私信。作品仅在本城虚拟 QQ 传递。":
      !share?.enabled?"双方开启后可分享新完成的专栏，或读完作品写一句点评。":
      share.used?"今天已分享或点评，明天再聊。":!data.writing?.ready?"可以读作品和点评。开启 AI 创作后还能分享自己的新作。":
      "每天最多分享或点评一次，沿用娱乐模型预算。不会转发到星邮或真实 QQ。";
    input.disabled=el("pocket-add").disabled=phoneBusy;
    el("pocket-count").textContent=pocket.notes.length+" 条";
    const row=(parent,item,label,btn,op,out=false)=>{
      const card=document.createElement("article"), head=document.createElement("small"), body=document.createElement("p");
      card.className=out?"pocket-out":"pocket-in";
      head.textContent=(item.automatic?"AI · ":"")+label+new Date(item.at*1000).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
      if(item.work){
        head.textContent+=(item.work.review?" · 点评":" · 作品")+(item.reviewed?" · 伙伴已读":"");
      }
      body.textContent=item.text;
      card.append(head,body);
      if(item.work) {
        const title=document.createElement("strong");
        title.textContent="《"+item.work.title+"》";
        body.before(title);
        if(!item.work.review){
          const passage=document.createElement("blockquote");
          passage.textContent=item.work.body;
          title.after(passage);
        }
      }
      if(btn){
        const button=document.createElement("button");
        button.type="button"; button.textContent=btn; button.disabled=phoneBusy;
        button.onclick=async ()=>{
          if(op==="note_delete"&&!await window.cityLifeConfirm("删除这条城市笔记？"))return;
          syncPhone(op,item.id);
        };
        card.append(button);
      }
      parent.append(card);
    };
    const orderedMail=[...(pocket.messages||[])].sort((a,b)=>(Number(a.at)||0)-(Number(b.at)||0));
    for(const m of orderedMail){
      const own=m.sender===data.character_id, peer=own?m.to:m.sender;
      const name=qqPeerName(data,peer);
      const prev=m.reply_to&&pocket.messages.find(x=>x.id===m.reply_to);
      const card=document.createElement("article");
      card.className="qq-msg "+(own?"pocket-out qq-msg-own":"pocket-in")+(own||m.read?"":" is-unread");
      card.dataset.mailId=m.id;
      card.dataset.peer=peer||"";
      card.dataset.unread=own||m.read?"0":"1";
      card.append(own?qqAvatarEl(data.character_id,companionName(data.character_id),"qq-msg-avatar"):qqAvatarEl(peer,name,"qq-msg-avatar"));
      const body=phoneEl("div","qq-msg-body");
      const meta=phoneEl("small","qq-msg-meta");
      meta.textContent=(own?"我":name)+(m.automatic?" · AI":"")+(m.at?" · "+qqTimeLabel(m.at):"");
      if(m.work)meta.textContent+=(m.work.review?" · 点评":" · 作品")+(m.reviewed?" · 伙伴已读":"");
      if(!own&&!m.read)meta.prepend(phoneEl("i","qq-dot"));
      const bubble=phoneEl("div","qq-bubble");
      if(prev){
        const quote=phoneEl("div","qq-quote");
        const who=prev.sender===data.character_id?"我":qqPeerName(data,prev.sender);
        quote.append(phoneEl("small","qq-quote-meta",who+(prev.at?" "+qqTimeLabel(prev.at):"")),phoneEl("span","qq-quote-text",prev.text));
        bubble.append(quote);
      }
      if(m.work){
        const work=phoneEl("div","qq-work-card");
        work.append(phoneEl("strong","",(m.work.review?"点评":"作品")+" · 《"+m.work.title+"》"));
        if(!m.work.review&&m.work.body)work.append(phoneEl("blockquote","",m.work.body));
        bubble.append(work);
      }
      bubble.append(phoneEl("p","qq-text",m.text));
      appendSticker(bubble,m);
      body.append(meta,bubble);
      if(!own&&!m.read){
        const button=phoneEl("button","qq-read-btn","标为已读");
        button.type="button"; button.disabled=phoneBusy;
        button.onclick=()=>syncPhone("mail_read",m.id);
        body.append(button);
      }
      card.append(body);
      mail.append(card);
    }
    for(const n of pocket.notes)row(notes,n,"","删除","note_delete");
    if(!mail.childElementCount) mail.append(phoneEl("div","qq-empty-inline","还没有私信。开启自主聊天后，伙伴的来信会出现在这里。"));
    if(!notes.childElementCount) notes.textContent="还没记，随手写一句。";
    if(bay.dataset.device==="phone"){
      applyPhonePocket(bay.dataset.pane);
      renderQQShell(data);
      if(bay.dataset.pane==="real") void refreshQQ();
    }
    refreshPhoneExtras(data?.character_id);
  }
  let phoneExtrasTicket=0;
  function phoneEl(tag,cls,text){
    const n=document.createElement(tag);
    if(cls) n.className=cls;
    if(text!=null) n.textContent=text;
    return n;
  }
  let paneOwner=null;
  const phoneWrites=new Set();
  function paneKey(owner,section){
    return JSON.stringify([owner.target.baseUrl,owner.target.serverId,owner.cid,section]);
  }
  function paneCurrent(owner){
    return owner && owner===paneOwner && owner.cid===selectedId &&
      owner.target?.serverId && owner.target===window.cityLifeV2Target();
  }
  function paneButton(text,click,cls=""){
    const button=phoneEl("button",cls,text);
    button.type="button";
    button.addEventListener("click",()=>{if(button.isConnected)click();});
    return button;
  }
  function paneField(parent,placeholder,multiline=false){
    const field=phoneEl(multiline?"textarea":"input","pane-field");
    field.placeholder=placeholder;
    field.setAttribute("aria-label",placeholder);
    parent.append(field);
    return field;
  }
  function setPaneBusy(section,busy){
    const box=el("pocket-"+section);
    box.setAttribute("aria-busy",String(busy));
    const bar=box.querySelector(".phone-autonomy");
    if(bar)bar.disabled=busy||phoneWrites.has(paneKey(paneOwner,"autonomy"));
    for(const control of box.querySelectorAll("button:not(.music-play-btn),input,textarea,select"))control.disabled=busy||control.dataset.locked==="1";
  }
  async function writePane(owner,section,payload,status,feedback){
    if(!paneCurrent(owner))return;
    const key=paneKey(owner,section);
    if(phoneWrites.has(key))return;
    phoneWrites.add(key);
    owner[section]++;
    setPaneBusy(section,true);
    status.textContent=payload.action==="request_song_render"?"正在渲染…":"正在保存…";
    try{
      const state=await window.cityLifeV2Fetch("/api/v2/phone/"+section,{
        target:owner.target,method:"POST",body:JSON.stringify({character_id:owner.cid,...payload})
      });
      if(!paneCurrent(owner))return;
      if(section==="music")renderMusicPane(state,feedback(state.result||{}),payload);
      else if(section==="takeout"){
        renderTakeoutPane(state,feedback(state.result||{}));
      }else if(section==="market"){
        if(payload.action==="parse_text"&&state.draft){
          const box=el("pocket-market-content");
          if(box){
            const d=state.draft;
            const nf=box.querySelector(".market-draft-name"); if(nf)nf.value=d.name||"";
            const kf=box.querySelector(".market-draft-kind"); if(kf)kf.value=d.kind||"item";
            const pf=box.querySelector(".market-draft-price"); if(pf)pf.value=d.price_known&&d.ref_price>0?String(d.ref_price):"";
            const mf=box.querySelector(".market-draft-mat"); if(mf)mf.value=d.color_material||"";
            const tf=box.querySelector(".market-draft-tags"); if(tf)tf.value=d.prompt_tags||"";
            status.textContent=d.price_known?feedback(d):"已解析草稿（未识别出价格，请手动填写参考价后再入手）";
          }
        }else{
          renderMarketPane(state,feedback(state.result||{}));
        }
      }else if(section==="memo"){
        renderMemoPane(state);
        el("memo-text").value="";
        status.textContent=feedback();
      }else{
        renderNovelPane(state);
        status.textContent=feedback();
      }
    }catch(err){
      if(paneCurrent(owner))status.textContent=err?.message||"保存失败，请重试";
    }finally{
      phoneWrites.delete(key);
      if(paneCurrent(owner)){
        owner[section]++;
        setPaneBusy(section,false);
      }else if(paneCurrent(paneOwner)&&paneKey(paneOwner,section)===key){
        setPaneBusy(section,false);
        refreshPhoneExtras(selectedId);
      }
    }
  }
  function renderNovelPane(data,bookId=paneOwner.bookId,index=paneOwner.index){
    const owner=paneOwner;
    const shelf=el("novel-shelf"), reader=el("novel-reader");
    if(!shelf||!reader)return;
    shelf.replaceChildren(); reader.replaceChildren();
    owner.novelSnapshot=JSON.stringify(data);
    const query=el("public-query"),results=el("public-results");
    query.oninput=()=>{
      results.replaceChildren();
      const norm=x=>x.normalize("NFKC").toLowerCase().replace(/[\s\p{P}]/gu,"");
      const needle=norm(query.value);
      for(const b of data?.catalog||[]){
        if(![b.title,b.author,b.tags,b.source].some(x=>norm(x).includes(needle)))continue;
        const row=document.createElement("article");
        row.append(phoneEl("strong","",b.title),phoneEl("small","",b.author+" · "+b.source),
          phoneEl("small","",[b.tags,b.status].filter(Boolean).join(" · ")));
        results.append(row);
      }
      if(!results.childElementCount)results.textContent="没有匹配的书目";
    };
    query.oninput();
    const books=Object.values(data?.books||{});
    if(!books.length){
      shelf.append(phoneEl("p","hint","书架为空，可导入有权使用的 TXT 正文。"));
      return;
    }
    const active=books.find(book=>book.id===bookId)||books[0];
    const cached=active.chapters.filter(i=>data.chapters?.[active.id+":"+i]);
    owner.bookId=active.id;
    owner.index=active.id===bookId&&cached.includes(index)?index:cached[0];
    const grid=phoneEl("div","novel-grid");
    for(const book of books){
      const prog=data?.progress?.[book.id];
      const pct=book.totalParts?100*book.next_index/book.totalParts:prog?Math.max(0,Math.min(100,Number(prog.percent)||0)):0;
      const card=paneButton("",()=>{
        if(book===active){
          owner.readerCollapsed=!owner.readerCollapsed;
          renderNovelPane(data,active.id,owner.index);
        }else{
          owner.readerCollapsed=false;
          renderNovelPane(data,book.id,null);
        }
      },"novel-card");
      card.setAttribute("aria-pressed",String(book===active&&!owner.readerCollapsed));
      card.append(phoneEl("strong","",book.title));
      if(book.author) card.append(phoneEl("small","",book.author));
      card.append(phoneEl("small","",book.totalParts?`${book.next_index}/${book.totalParts} 段 · ${pct.toFixed(0)}%`:`${(book.chapters||[]).length} 章 · ${pct.toFixed(0)}%`));
      const bar=phoneEl("div","thin-progress");
      const fill=phoneEl("span","thin-progress-fill");
      fill.style.width=pct+"%";
      bar.append(fill); card.append(bar);
      grid.append(card);
    }
    shelf.append(grid);
    const nav=phoneEl("div","reader-chapters");
    for(const i of cached){
      const chapter=data.chapters[active.id+":"+i];
      const button=paneButton(active.totalParts?("第"+(i+1)+"段"):chapter.title||("第"+(i+1)+"章"),()=>{
        owner.readerCollapsed=false;
        renderNovelPane(data,active.id,i);
      });
      button.setAttribute("aria-pressed",String(i===owner.index&&!owner.readerCollapsed));
      nav.append(button);
    }
    reader.append(nav);
    const ch=data.chapters?.[active.id+":"+owner.index];
    if(!ch)return;
    const pct=active.totalParts?100*active.next_index/active.totalParts:(data.progress?.[active.id]?.percent??0);
    const collapsed=!!owner.readerCollapsed;
    const topBar=phoneEl("div","reader-top");
    topBar.append(phoneEl("span","",`${active.title} · ${ch.title} · ${Number(pct).toFixed(0)}%`));
    const toggleBtn=paneButton(collapsed?"展开正文 ▾":"收起正文 ▴",()=>{
      owner.readerCollapsed=!owner.readerCollapsed;
      renderNovelPane(data,active.id,owner.index);
    },"reader-toggle");
    toggleBtn.setAttribute("aria-expanded",String(!collapsed));
    topBar.append(toggleBtn);
    reader.append(topBar);
    if(!collapsed)reader.append(phoneEl("p","reader-body",ch.text));
    const ref={book_id:active.id,chapter_index:owner.index};
    const status=el("novel-status");
    status.textContent="";
    if(ch.status!=="read"){
      reader.append(phoneEl("small","","状态：已缓存（未读章节不可写感想）"),
        paneButton("标记本章已读",()=>writePane(owner,"novel",{...ref,action:"mark_read"},status,()=>"已标记本章已读")));
      return;
    }
    reader.append(phoneEl("small","","状态：已读"));
    const note=paneField(reader,"写本章读后感",true);
    reader.append(paneButton("保存感想",()=>{
      const text=note.value.trim();
      if(!text){status.textContent="请填写读后感";return;}
      writePane(owner,"novel",{...ref,action:"add_note",text},status,()=>"已保存感想");
    }));
    const notes=(data.notes||[]).filter(n=>n.book_id===active.id&&n.chapter_index===owner.index);
    if(notes.length)reader.append(phoneEl("small","","已记读后感 "+notes.length+" 条"));
    for(const n of notes)reader.append(phoneEl("p","reader-note",n.text));
  }
  function renderMemoPane(data){
    const box=el("memo-list"); if(!box)return;
    box.replaceChildren();
    const grid=phoneEl("div","memo-cards");
    const add=(cls,tag,text,sub="")=>{
      const card=phoneEl("article","memo-card "+cls);
      const top=phoneEl("div","memo-card-top");
      top.append(phoneEl("span","memo-tag",tag));
      if(sub)top.append(phoneEl("small","",sub));
      card.append(top,phoneEl("p","memo-card-text",text));
      grid.append(card);
    };
    for(const n of (data?.notes||[]).slice(-6).reverse()){
      add("memo-note",n.tag||"日常",n.text,n.offline?"离线待同步":"");
    }
    for(const ex of (data?.excerpts||[]).slice(-6).reverse()){
      add("memo-excerpt","摘抄","「"+ex.quote+"」",ex.source_title+(ex.note?" · 感想："+ex.note:""));
    }
    for(const q of (data?.read_later||[]).slice(-4).reverse()){
      add("memo-later",q.consumed?"已读":"待看",q.title,"稍后阅读");
    }
    if(!grid.childElementCount) box.append(phoneEl("p","hint","还没有随手记或摘抄。"));
    else box.append(grid);
  }
  function renderCommutePane(data){
    const box=el("pocket-commute-content"); if(!box)return;
    box.replaceChildren();
    if(!data){ box.append(phoneEl("p","hint","暂未加载实况与通勤信息。")); return; }
    const w=data.weather||{};
    const grid=phoneEl("div","commute-grid");
    const card=(cls,label,value,sub="")=>{
      const c=phoneEl("div","commute-card "+cls);
      c.append(phoneEl("small","",label),phoneEl("strong","",value));
      if(sub)c.append(phoneEl("span","",sub));
      grid.append(c);
    };
    card("commute-weather","天气",(w.summary||w.status||"天气未同步")+(w.temp_c!=null?" · "+w.temp_c+"°C":""));
    if(data.current_block)card("commute-now","当前",data.current_block.activity||data.current_block.poi_name||"进行中",data.current_block.poi_name&&data.current_block.activity?data.current_block.poi_name:"");
    if(data.next_block)card("commute-next","下一安排",data.next_block.activity||data.next_block.poi_name||"待定","约 "+(data.next_in_minutes??0)+" 分钟后");
    card("commute-bus","末班车",data.last_bus_passed?"已过末班车":((data.last_bus_at||"").slice(11,16)||"23:00"),data.last_bus_passed?"今天不再发车":"约 "+(data.last_bus_in_minutes??0)+" 分钟后");
    box.append(grid);
    if(data.as_of)box.append(phoneEl("small","commute-asof","基准时间 "+String(data.as_of).slice(0,16).replace("T"," ")));
  }
  const musicRenderLabels={
    rendered:"真唱成曲已生成",provider_unconfigured:"未配置本机真唱引擎（ACE-Step）",
    vram_busy:"显存忙碌，已自动避让",cancelled:"已取消渲染",
    failed:"渲染未成功，未记入成长",timeout:"渲染未成功，未记入成长"
  };
  function clearMusicPane(){
    const box=el("pocket-music-content");
    if(!box)return;
    for(const audio of box.querySelectorAll("audio")){
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    box.replaceChildren();
  }
  function lyricLines(field){
    return field.value.split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
  }
  function musicSnapshot({tracks,songs,sessions}){
    return JSON.stringify([tracks,songs,sessions]);
  }
  function renderMusicPane(data,message="",saved={}){
    const box=el("pocket-music-content"); if(!box)return;
    const owner=paneOwner;
    owner.musicSnapshot=musicSnapshot(data);
    // Keep unsaved edits in other cards when a write repaints the music pane.
    const previous=new Map();
    for(const details of box.querySelectorAll("details")){
      previous.set(details.dataset.song,details);
    }
    function editor(parent,id,cls,label){
      const details=phoneEl("details",cls);
      details.dataset.song=id;
      details.append(phoneEl("summary","",label));
      parent.append(details);
      const old=previous.get(id);
      if(old)details.open=old.open;
      const reset=id? saved.action==="revise_lyrics"&&saved.song_id===id : saved.action==="create_song";
      const fields=old&&!reset?Array.from(old.querySelectorAll(".pane-field")):[];
      function fieldFor(name,multi=false,value=""){
        const field=paneField(details,name,multi);
        const prior=fields.shift();
        field.value=prior&&prior.value!==prior.defaultValue?prior.value:value;
        field.defaultValue=value;
        return field;
      }
      return {details,field:fieldFor};
    }
    clearMusicPane();
    const status=phoneEl("p","hint",message);
    status.setAttribute("role","status");
    box.append(status);
    const create=editor(box,"","music-create-box","新建歌词草稿");
    const title=create.field("歌名"), style=create.field("曲风（选填）"), lyrics=create.field("歌词（每行一句）",true);
    create.details.append(paneButton("创建歌词草稿",()=>{
      const lines=lyricLines(lyrics);
      if(!title.value.trim()||!lines.length){status.textContent="请填写歌名和歌词";return;}
      writePane(owner,"music",{action:"create_song",title:title.value.trim(),style:style.value.trim(),lines},
        status,()=>"已创建歌词草稿");
    }));
    const tracks=data?.tracks||[], songs=data?.songs||[], sessions=data?.sessions||[];
    if(!tracks.length&&!songs.length){
      box.append(phoneEl("p","hint","还没有曲目或歌词草稿。"));
      return;
    }
    for(const t of tracks.slice(-3).reverse()){
      const row=phoneEl("div","music-track-card");
      row.append(phoneEl("div","music-cover",t.source_kind==="bilibili"?"B":"♪"));
      const info=phoneEl("div","music-track-info");
      info.append(phoneEl("strong","",t.title));
      info.append(phoneEl("small","",`${t.artist||"本地曲库"} · ${t.source_kind}`));
      const bar=phoneEl("div","thin-progress");
      const fill=phoneEl("span","thin-progress-fill");
      const pct=t.duration_sec>0?Math.min(100,Math.round((t.position_sec||0)*100/t.duration_sec)):0;
      fill.style.width=pct+"%"; bar.append(fill); info.append(bar);
      const btn=phoneEl("button","music-play-btn",t.playing?"❚❚":"▶");
      btn.type="button"; btn.disabled=true;
      row.append(info,btn); box.append(row);
    }
    for(const s of songs.slice(-3).reverse()){
      const card=phoneEl("div","vocal-song-card");
      card.append(phoneEl("strong","",`练歌房 · ${s.title}${s.style?`（${s.style}）`:""}`));
      const ul=document.createElement("ul");
      for(const line of (s.lines||[]).slice(0,6)) ul.append(phoneEl("li","",line));
      card.append(ul);
      const chg=Number(s.changed_count??s.last_changed_count??0);
      card.append(phoneEl("small","",`本次改动 ${chg} 处`));
      const latest=[...sessions].reverse().find(item=>item.song_id===s.id&&item.status);
      const renderStatus=phoneEl("small","hint",musicRenderLabels[latest?.status]||"");
      card.append(renderStatus,paneButton("尝试真唱出歌",()=>writePane(owner,"music",{
        action:"request_song_render",song_id:s.id,provider_name:"acestep"
      },renderStatus,result=>musicRenderLabels[result.status]||"渲染未成功，未记入成长"),"music-render-btn"));
      const revise=editor(card,s.id,"music-revise-box","改词与练声");
      const lines=revise.field("修改歌词",true,(s.lines||[]).join("\n"));
      const blocker=revise.field("卡点（选填）"), next=revise.field("下次尝试（选填）");
      revise.details.append(paneButton("保存改词",()=>{
        const new_lines=lyricLines(lines);
        if(!new_lines.length){status.textContent="请填写歌词";return;}
        writePane(owner,"music",{action:"revise_lyrics",song_id:s.id,new_lines,
          blocker:blocker.value.trim(),next_try:next.value.trim()},status,result=>
          result.status==="no_change"||!result.changed_count?"未改动内容，不虚构进步":
            "已改词 "+result.changed_count+" 处，已记入成长");
      }),paneButton("记录念白试词（非真唱）",()=>writePane(owner,"music",{
        action:"record_vocal_practice",song_id:s.id,mode:"spoken_tts"
      },status,()=>"已记录念白试词（非真唱）")));
      box.append(card);
    }
    for(const sess of sessions.slice(-4).reverse()){
      const tag=sess.is_real_singing===true?`真唱成曲（${sess.model_name||"引擎"} / ${sess.voice_model||"默认音色"}）`:(sess.label||"练唱/念白试词 · 非真唱");
      box.append(phoneEl("p","hint",`${tag}${sess.message?" · "+sess.message:sess.note?" · "+sess.note:""}`));
      if(sess.is_real_singing===true&&sess.audio_file){
        const player=document.createElement("audio");
        player.className="music-audio-player";
        player.controls=true;
        player.preload="none";
        player.src=`${(window.cityLifeV2Target?.()?.baseUrl||"")}/api/v2/phone/music/audio?character_id=${encodeURIComponent(selectedId)}&file=${encodeURIComponent(sess.audio_file)}`;
        box.append(player);
      }
    }
  }
  let douyinTicket=0, douyinTimer;
  function stopDouyinPoll(){
    clearTimeout(douyinTimer);
    douyinTicket++;
  }
  async function loadDouyin(){
    stopDouyinPoll();
    const cid=selectedId, target=window.cityLifeV2Target(), ticket=douyinTicket;
    const box=el("douyin-box"), path="/api/v2/phone/douyin";
    const current=()=>ticket===douyinTicket&&cid===selectedId&&target===window.cityLifeV2Target();
    const status=phoneEl("small","","正在读取视频列表…");
    status.setAttribute("role","status");
    const list=phoneEl("div","douyin-list"), controls=phoneEl("div","douyin-controls");
    const identity=phoneEl("strong"), modes=phoneEl("div"), actions=phoneEl("div");
    const live=phoneEl("small"), autoLabel=phoneEl("label"), auto=phoneEl("input");
    const query=phoneEl("input"), seconds=phoneEl("input"), duration=phoneEl("label","","试播秒数");
    live.setAttribute("role","status");
    auto.type="checkbox";
    autoLabel.append(auto,"空闲时允许自主刷抖音");
    query.placeholder="关键词（可选）";
    query.setAttribute("aria-label",query.placeholder);
    query.maxLength=80;
    Object.assign(seconds,{type:"number",min:"10",max:"120",step:"1",required:true});
    duration.append(seconds);
    let busy=false, version=0, snapshot="", savedAuto=false;
    function button(parent,label,action,fields={}){
      const btn=phoneEl("button","",label);
      btn.type="button";
      btn.onclick=()=>send({action,...fields});
      parent.append(btn);
      return btn;
    }
    const guest=button(modes,"使用游客","set_mode",{mode:"guest"});
    const login=button(modes,"打开独立 Edge 登录","open_login");
    const personal=button(modes,"使用个人模式","set_mode",{mode:"personal"});
    const start=button(actions,"按兴趣刷一条","browse_once");
    const cancel=button(actions,"取消","cancel_browse");
    auto.onchange=()=>{
      const enabled=auto.checked;
      auto.checked=savedAuto;
      send({action:"set_auto",enabled});
    };
    const saveDuration=button(duration,"保存时长","set_auto");
    saveDuration.onclick=()=>send({action:"set_auto",enabled:savedAuto},"保存时长");
    controls.append(identity,modes,autoLabel,query,duration,actions,live);
    function schedule(){
      clearTimeout(douyinTimer);
      if(busy)douyinTimer=setTimeout(poll,1200);
    }
    async function poll(){
      if(!current())return;
      const seq=version;
      try{
        const data=await window.cityLifeV2Fetch(path+"?character_id="+encodeURIComponent(cid),{target});
        if(current()&&seq===version)render(data);
      }catch(err){
        if(current()&&seq===version){
          live.textContent="状态读取失败，正在重试…";
          schedule();
        }
      }
    }
    async function send(payload,label,input){
      if(!current()||box.hasAttribute("aria-busy"))return;
      if(["set_auto","browse_once","watch_video"].includes(payload.action)){
        if(payload.action!=="set_auto"||payload.enabled||label){
          if(!seconds.reportValidity())return;
          payload.watch_seconds=seconds.valueAsNumber;
        }
        if(payload.action==="browse_once")payload.query=query.value.trim();
      }
      version++;
      clearTimeout(douyinTimer);
      box.setAttribute("aria-busy","true");
      status.textContent="";
      try{
        const data=await window.cityLifeV2Fetch(path,{target,method:"POST",body:JSON.stringify({character_id:cid,...payload})});
        if(!current())return;
        if(input)input.value="";
        render(data);
        if(label)status.textContent=label+"成功";
        if(payload.action==="save_to_memo")refreshPhoneExtras(cid);
      }catch(err){
        if(current()){
          status.textContent=err.message||"操作失败，请稍后重试";
          schedule();
        }
      }finally{
        if(current())box.removeAttribute("aria-busy");
      }
    }
    function actionForm(parent,label,placeholder,fields,limit){
      const form=phoneEl("form"), input=phoneEl("input"), submit=phoneEl("button","",label);
      input.placeholder=placeholder;
      input.setAttribute("aria-label",placeholder);
      input.maxLength=limit;
      input.required=true;
      submit.type="submit";
      form.append(input,submit);
      parent.append(form);
      form.onsubmit=async event=>{
        event.preventDefault();
        const value=input.value.trim();
        if(value)send(fields(value),label,input);
      };
    }
    function render(data){
      const info=data.browse;
      busy=info.busy||info.login_busy;
      identity.textContent="播放身份 · "+(info.mode==="personal"?"个人模式":"游客");
      guest.disabled=busy||info.mode==="guest";
      personal.disabled=busy||!info.has_profile||info.mode==="personal";
      login.disabled=start.disabled=busy;
      cancel.disabled=!busy;
      auto.checked=savedAuto=info.auto_browse;
      if(!snapshot)seconds.value=info.watch_seconds;
      live.textContent=[info.status_text||"就绪",info.last_query&&"关键词 · "+info.last_query].filter(Boolean).join(" · ");
      schedule();
      const next=JSON.stringify([data.videos,data.notes]);
      if(snapshot===next){
        list.querySelectorAll(".douyin-watch").forEach(btn=>btn.disabled=busy);
        return;
      }
      snapshot=next;
      const drafts=new Map();
      for(const field of list.querySelectorAll("input")){
        drafts.set(field.closest("article").dataset.id+field.placeholder,field.value);
      }
      list.replaceChildren();
      if(!data.videos.length)list.append(phoneEl("p","","还没有视频，粘贴标准链接即可加入待看。"));
      for(const v of [...data.videos].reverse()){
        const card=phoneEl("article");
        card.append(phoneEl("strong","",v.title),phoneEl("small","",[v.author,v.watched_sec>0?"已看 "+v.watched_sec+" 秒":"待看"].filter(Boolean).join(" · ")),phoneEl("small","",v.url));
        card.dataset.id=v.id;
        const watch=button(card,"打开试播","watch_video",{video_id:v.id});
        watch.className="douyin-watch";
        watch.disabled=busy;
        for(const note of data.notes.filter(n=>n.video_id===v.id)){
          card.append(phoneEl("p","","感想 · "+note.text));
        }
        if(v.watched_sec>0){
          actionForm(card,"写感想","记录观看感想",text=>({action:"add_note",video_id:v.id,text}),1000);
          actionForm(card,"收进摘抄本","摘录灵感",quote=>({action:"save_to_memo",video_id:v.id,quote}),4000);
        }
        for(const field of card.querySelectorAll("input")){
          field.value=drafts.get(v.id+field.placeholder)||"";
        }
        list.append(card);
      }
    }
    box.setAttribute("aria-busy","true");
    box.replaceChildren(phoneEl("h2","","抖音"),phoneEl("p","","试播会访问抖音，个人模式使用独立 Edge 登录状态。遇登录或验证码拦截即停止。"),controls);
    actionForm(box,"添加视频","粘贴标准抖音视频链接",url_or_id=>({action:"add_video",url_or_id}),1024);
    box.append(status,list);
    const add=box.querySelector("form button");
    controls.hidden=true;
    add.disabled=true;
    try{
      const data=await window.cityLifeV2Fetch(path+"?character_id="+encodeURIComponent(cid),{target});
      if(current()){
        render(data);
        status.textContent="";
        box.removeAttribute("aria-busy");
        controls.hidden=false;
        add.disabled=false;
      }
    }catch(err){if(current())status.textContent="列表加载失败，请重新进入抖音。";}
  }
  function renderTakeoutPane(data,message=""){
    const box=el("pocket-takeout-content"); if(!box)return;
    const owner=paneOwner;
    if(!paneCurrent(owner))return;
    owner.takeoutSnapshot=JSON.stringify(data);
    box.replaceChildren();
    const head=phoneEl("div","tm-balance-bar");
    const avail=Number(data?.available_balance??0).toFixed(2);
    const total=Number(data?.wallet_balance??avail).toFixed(2);
    head.append(
      phoneEl("strong","",`本地可用 ¥${avail}（钱包 ¥${total}）`),
      phoneEl("small","","仅写入本地城市账本，已保护保底与储蓄心愿，不接真实下单支付")
    );
    const status=phoneEl("p","tm-status",message);
    status.setAttribute("role","status");
    box.append(head,status);
    const tempLabels={hot:"热食",warm:"温热",cold:"冰爽"};
    for(const shop of (data?.shops||[]).slice(0,8)){
      const card=phoneEl("article","takeout-shop-card");
      const meta=phoneEl("div","takeout-shop-head");
      const dist=shop.distance_km!=null?`${shop.distance_km} km`:"本地图鉴";
      const srcAt=shop.source_at?String(shop.source_at).slice(5,16).replace("T"," "):"";
      meta.append(
        phoneEl("strong","",shop.name),
        phoneEl("small","",`${dist}${srcAt?" · 刷新 "+srcAt:""}`)
      );
      card.append(meta);
      for(const dish of (shop.items||[])){
        const row=phoneEl("div","takeout-dish-row");
        const info=phoneEl("div","takeout-dish-info");
        info.append(phoneEl("strong","",dish.name));
        const badges=phoneEl("div","tm-badges");
        badges.append(
          phoneEl("span","tm-badge",tempLabels[dish.temp]||"现做"),
          phoneEl("span","tm-badge",`饱腹 +${dish.fullness}`),
          phoneEl("span","tm-badge",dish.taste||"家常")
        );
        const low=dish.price_range?.[0]??dish.ref_price, high=dish.price_range?.[1]??dish.ref_price;
        info.append(badges,phoneEl("small","",`参考 ¥${low}-${high}（估 ¥${dish.ref_price} + 配送 ¥${dish.delivery_fee}）`));
        const btn=paneButton("加入今日菜单",()=>writePane(owner,"takeout",{
          action:"order",shop_id:shop.shop_id,item_id:dish.item_id
        },status,res=>res?.order?`已加入今日菜单：${res.order.item_name}（本地账本 -¥${res.order.total_cost}）`:"已加入今日菜单"),"takeout-add-btn");
        row.append(info,btn);
        card.append(row);
      }
      box.append(card);
    }
    const orders=(data?.orders||[]).slice(-6).reverse();
    if(orders.length){
      const sec=phoneEl("div","tm-section");
      sec.append(phoneEl("strong","","近期点餐记录"));
      for(const o of orders){
        const line=phoneEl("div","tm-order-row");
        line.append(
          phoneEl("span","",`${o.shop_name} · ${o.item_name}`),
          phoneEl("small","",`¥${Number(o.total_cost||0).toFixed(2)} · ${o.taste||""} · ${String(o.created_at||"").slice(5,16).replace("T"," ")}`)
        );
        sec.append(line);
      }
      box.append(sec);
    }
  }
  function renderMarketFeedShelves(box,owner,data,status){
    const kindLabels={outfit:"穿搭",item:"小物",food:"餐饮"};
    const addFeed=(it)=>writePane(owner,"market",{
      action:"add_wish",name:it.name,kind:it.kind||"item",ref_price:Number(it.ref_price||0),
      feed_item_id:it.item_id,source_label:it.source_label||"市集发现"
    },status,()=>`已种草「${it.name}」（未扣款）`);
    // 1. 本期上新 (horizontal scroll, 7-day orange TTL badge)
    const dropSec=phoneEl("div","tm-section market-drops-sec");
    const dropHead=phoneEl("div","market-sec-head");
    dropHead.append(
      phoneEl("strong","",`本期上新（${(data?.fresh_drops||[]).length} · 7天有效）`),
      paneButton("刷新货架",()=>writePane(owner,"market",{action:"refresh_feed"},status,()=>"已按季节与最近经历刷新市集货架"))
    );
    dropSec.append(dropHead);
    const drops=data?.fresh_drops||[];
    if(drops.length){
      const rail=phoneEl("div","market-drop-rail");
      for(const it of drops){
        const card=phoneEl("article","market-drop-card");
        card.append(
          phoneEl("span","market-ttl-badge",`剩 ${Math.max(1,Number(it.ttl_days_left||7))} 天`),
          phoneEl("span","tm-badge",kindLabels[it.kind]||"小物"),
          phoneEl("strong","",it.name),
          phoneEl("small","",it.price_known?`参考 ¥${Number(it.ref_price).toFixed(0)}`:"未定价"),
          phoneEl("p","market-reason-hl",it.reason||it.source_label||"本期精选"),
          paneButton("收进种草单",()=>addFeed(it))
        );
        rail.append(card);
      }
      dropSec.append(rail);
    }else{
      dropSec.append(phoneEl("p","tm-empty","点右上角「刷新货架」，按当前季节与天气拉取本期 7 天上新。"));
    }
    box.append(dropSec);
    // 2. 逛街发现 (2-col grid, gray source+date + highlighted reason)
    const discSec=phoneEl("div","tm-section market-discoveries-sec");
    discSec.append(phoneEl("strong","",`逛街发现（${(data?.discoveries||[]).length}）`));
    const discs=data?.discoveries||[];
    if(discs.length){
      const dGrid=phoneEl("div","market-grid");
      for(const it of discs.slice().reverse()){
        const unpriced=!it.price_known||Number(it.ref_price||0)<=0;
        const card=phoneEl("article","market-card"+(unpriced?" market-card-unpriced":""));
        const dayStr=String(it.source_at||"").slice(5,10);
        card.append(
          phoneEl("span","market-source-meta",`${it.source_label||"逛街灵感"}${dayStr?" · "+dayStr:""}`),
          phoneEl("strong","",it.name),
          phoneEl("p","market-reason-hl",it.reason||"逛街时顺手记下的好物"),
          phoneEl("small","",unpriced?"未定价（种草后需填参考价才可入手）":`参考 ¥${Number(it.ref_price).toFixed(0)}${it.color_material?" · "+it.color_material:""}`),
          paneButton("收进种草单",()=>addFeed(it))
        );
        dGrid.append(card);
      }
      discSec.append(dGrid);
    }else{
      discSec.append(phoneEl("p","tm-empty","逛店、刷视频或记随手记后，点「刷新货架」就会在这里孵化心动好物（绝不自动扣钱）。"));
    }
    box.append(discSec);
    // 3. 室友推荐 (auto-hidden for single-pet users)
    if(data?.has_roommates){
      const rmSec=phoneEl("div","tm-section market-roommates-sec");
      const picks=data?.roommate_picks||[];
      rmSec.append(phoneEl("strong","",`室友推荐（${picks.length}）`));
      if(picks.length){
        for(const it of picks.slice().reverse()){
          const card=phoneEl("article","market-card");
          const row=phoneEl("div","market-rm-row");
          const sender=String(it.from_name||it.from_cid||"室");
          const body=phoneEl("div","market-rm-body");
          body.append(
            phoneEl("span","market-source-meta",`${sender} 安利了 · ${kindLabels[it.kind]||"小物"}`),
            phoneEl("strong","",it.name),
            phoneEl("p","market-reason-hl",it.banter||it.reason||"室友实测安利"),
            phoneEl("small","",it.price_known?`参考 ¥${Number(it.ref_price).toFixed(0)}`:"未定价")
          );
          row.append(phoneEl("span","market-rm-avatar",sender.slice(0,1)),body);
          card.append(row,paneButton("也收进种草单",()=>addFeed(it)));
          rmSec.append(card);
        }
      }else{
        rmSec.append(phoneEl("p","tm-empty","同城室友入手新好物后，会在这里留下一句安利，钱包与心愿完全独立。"));
      }
      box.append(rmSec);
    }
  }
  function renderMarketPacksSection(box,owner,data,status){
    const packs=data?.catalog_packs||[];
    const det=document.createElement("details");
    det.className="market-packs-box";
    if(owner.marketPacksOpen)det.open=true;
    det.addEventListener("toggle",()=>{owner.marketPacksOpen=det.open;});
    det.append(phoneEl("summary","",`开放图鉴包（已装 ${packs.length} 包 · 导入/更新 JSON）`));
    const inner=phoneEl("div","market-packs-inner");
    for(const pk of packs){
      const card=phoneEl("div","market-pack-card");
      const head=phoneEl("div","market-sec-head");
      head.append(
        phoneEl("strong","",`${pk.name} v${pk.version}（${pk.item_count} 件）`),
        paneButton("移除",()=>writePane(owner,"market",{action:"remove_pack",pack_id:pk.pack_id},status,()=>`已移除图鉴包「${pk.name}」`))
      );
      card.append(head,phoneEl("small","market-source-meta",`来源：${pk.source||"本地 JSON"} · 导入于 ${String(pk.imported_at||"").slice(0,16).replace("T"," ")}`));
      const pGrid=phoneEl("div","market-grid");
      owner.marketExpandedPacks=owner.marketExpandedPacks||{};
      const allPackItems=pk.items||[];
      const expanded=Boolean(owner.marketExpandedPacks[pk.pack_id]);
      const shownItems=expanded?allPackItems:allPackItems.slice(0,12);
      for(const it of shownItems){
        const unpriced=!it.price_known||Number(it.ref_price||0)<=0;
        const ic=phoneEl("article","market-card"+(unpriced?" market-card-unpriced":""));
        ic.append(
          phoneEl("strong","",it.name),
          phoneEl("small","",unpriced?"未定价（暂不可直接入手）":`参考 ¥${Number(it.ref_price).toFixed(0)}`),
          paneButton("收进种草单",()=>writePane(owner,"market",{
            action:"add_wish",name:it.name,kind:it.kind||"item",ref_price:Number(it.ref_price||0),
            feed_item_id:it.item_id,source_label:it.source_label||`图鉴包 · ${pk.name}`
          },status,()=>`已种草「${it.name}」（未扣款）`))
        );
        pGrid.append(ic);
      }
      card.append(pGrid);
      if(allPackItems.length>12){
        card.append(paneButton(expanded?`收起（共 ${allPackItems.length} 件）`:`展开全部（共 ${allPackItems.length} 件）`,()=>{
          owner.marketExpandedPacks[pk.pack_id]=!expanded;
          renderMarketPane(data,"");
        }));
      }
      inner.append(card);
    }
    const jsonArea=paneField(inner,'粘贴 JSON 图鉴包（含 pack_id, name, version, items）',true);
    jsonArea.classList.add("market-pack-input");
    const fileInput=document.createElement("input");
    fileInput.type="file";fileInput.accept=".json,application/json";fileInput.className="market-img-input";
    fileInput.setAttribute("aria-label","选择本地 JSON 图鉴包文件");
    fileInput.addEventListener("change",async()=>{
      const f=fileInput.files?.[0];
      if(!f)return;
      if(f.size>200000){status.textContent="图鉴包 JSON 不能超过 200 KB";return;}
      jsonArea.value=await f.text();
    });
    const pActs=phoneEl("div","tm-actions");
    pActs.append(
      paneButton("导入 / 更新图鉴包",()=>{
        const raw=jsonArea.value.trim();
        if(!raw){status.textContent="请先粘贴或选择 JSON 图鉴包";return;}
        owner.marketPacksOpen=true;
        writePane(owner,"market",{action:"import_pack",pack_json:raw},status,()=>"已导入/更新 JSON 图鉴包");
      },"market-primary-btn"),
      paneButton("填入示例包",()=>{
        jsonArea.value=JSON.stringify({
          pack_id:"cozy_demo",name:"暖冬小屋示例包",version:"1.0.0",source:"本地示例 JSON",
          items:[{name:"奶油格纹羊毛毯",kind:"item",ref_price:118,color_material:"奶油格纹羊毛",reason:"窝在沙发看书盖腿超暖和"}]
        },null,2);
      })
    );
    inner.append(fileInput,pActs);
    det.append(inner);
    box.append(det);
  }
  function renderMarketPane(data,message="",parsedDraft=null){
    const box=el("pocket-market-content"); if(!box)return;
    const owner=paneOwner;
    if(!paneCurrent(owner))return;
    owner.marketSnapshot=JSON.stringify(data);
    box.replaceChildren();
    const head=phoneEl("div","tm-balance-bar");
    const avail=Number(data?.available_balance??0).toFixed(2);
    const total=Number(data?.wallet_balance??avail).toFixed(2);
    head.append(
      phoneEl("strong","",`本地可用 ¥${avail}（钱包 ¥${total}）`),
      phoneEl("small","","种草不等于消费 · 价格均为参考价 · 攒够后收入衣柜或物品才扣本地账本")
    );
    const status=phoneEl("p","tm-status",message);
    status.setAttribute("role","status");
    box.append(head,status);
    renderMarketFeedShelves(box,owner,data,status);
    // Paste & parse + editable draft form
    const draftBox=phoneEl("div","market-draft-box");
    draftBox.append(phoneEl("strong","","粘贴种草 / 上传商品参考图"));
    const pasteArea=paneField(draftBox,"粘贴商品文案（如：浅蓝棉麻连衣裙 ¥188）",true);
    pasteArea.classList.add("market-paste-input");
    const nameField=paneField(draftBox,"商品名称（可修改）");
    nameField.classList.add("market-draft-name");
    const kindSelect=document.createElement("select");
    kindSelect.className="pane-field market-draft-kind";
    kindSelect.setAttribute("aria-label","商品品类");
    for(const [val,label] of [["outfit","穿搭服饰（入手同步衣柜）"],["item","生活小物"],["food","美食参考"]]){
      const opt=document.createElement("option");opt.value=val;opt.textContent=label;kindSelect.append(opt);
    }
    const priceField=paneField(draftBox,"参考价（元，>0 才可入手，非实付）");
    priceField.classList.add("market-draft-price");
    priceField.type="number";priceField.min="0";priceField.max="1000000";priceField.step="1";
    const matField=paneField(draftBox,"颜色 / 材质（选填）");
    matField.classList.add("market-draft-mat");
    const tagsField=paneField(draftBox,"ComfyUI 穿搭英文词条（服饰选填）");
    tagsField.classList.add("market-draft-tags");
    const imgInput=document.createElement("input");
    imgInput.type="file";imgInput.accept="image/png,image/jpeg,image/webp";imgInput.className="market-img-input";
    imgInput.setAttribute("aria-label","附带本地商品参考图（仅作图鉴留存，PNG/JPG/WebP，最多4MB）");
    if(parsedDraft){
      nameField.value=parsedDraft.name||"";
      kindSelect.value=parsedDraft.kind||"item";
      priceField.value=parsedDraft.price_known&&parsedDraft.ref_price>0?String(parsedDraft.ref_price):"";
      matField.value=parsedDraft.color_material||"";
      tagsField.value=parsedDraft.prompt_tags||"";
    }
    const formActions=phoneEl("div","tm-actions");
    formActions.append(
      paneButton("解析参考草稿",()=>{
        const raw=pasteArea.value.trim();
        if(!raw){status.textContent="请先粘贴一段商品文案";return;}
        writePane(owner,"market",{action:"parse_text",raw_text:raw},status,()=>"已解析为可编辑参考草稿，请确认后加入种草单");
      }),
      paneButton("加入种草单",async()=>{
        const name=nameField.value.trim();
        const price=Number(priceField.value||0);
        if(!name){status.textContent="请填写商品名称";return;}
        if(!Number.isFinite(price)||price<0){status.textContent="请填写有效参考价";return;}
        let image_base64="";
        const file=imgInput.files?.[0];
        if(file){
          if(file.size>4*1024*1024){status.textContent="商品参考图不能超过 4 MB";return;}
          const bytes=new Uint8Array(await file.arrayBuffer());
          let bin="";for(let i=0;i<bytes.length;i++)bin+=String.fromCharCode(bytes[i]);
          image_base64=btoa(bin);
        }
        writePane(owner,"market",{
          action:"add_wish",name,kind:kindSelect.value,ref_price:price,
          color_material:matField.value.trim(),prompt_tags:tagsField.value.trim(),
          source_label:"手动种草",image_base64
        },status,()=>"已收入种草单（未扣款）");
      },"market-primary-btn")
    );
    draftBox.append(kindSelect,priceField,matField,tagsField,imgInput,formActions);
    box.append(draftBox);
    // Wishlist grid
    const wishSec=phoneEl("div","tm-section");
    wishSec.append(phoneEl("strong","",`种草心愿单（${(data?.wishlist||[]).length}）`));
    const grid=phoneEl("div","market-grid");
    const kindLabels={outfit:"穿搭",item:"小物",food:"餐饮"};
    const statusLabels={wishlist:"种草中",saving:"攒钱心愿",acquired:"已入手"};
    for(const item of (data?.wishlist||[]).slice().reverse()){
      const card=phoneEl("article","market-card");
      card.dataset.status=item.status||"wishlist";
      if(item.image_filename){
        const img=document.createElement("img");
        img.className="market-card-img";
        img.alt=item.name;
        img.loading="lazy";
        img.src=`${owner.target.baseUrl}/api/v2/phone/market/image?character_id=${encodeURIComponent(owner.cid)}&file=${encodeURIComponent(item.image_filename)}`;
        card.append(img);
      }
      const badges=phoneEl("div","tm-badges");
      badges.append(
        phoneEl("span","tm-badge",kindLabels[item.kind]||"小物"),
        phoneEl("span","tm-badge market-status-badge",statusLabels[item.status]||"种草中")
      );
      const hasPrice=Number(item.ref_price||0)>0;
      card.append(badges,phoneEl("strong","",item.name),phoneEl("small","",`${hasPrice?"参考价 ¥"+Number(item.ref_price).toFixed(0):"待填参考价"}${item.color_material?" · "+item.color_material:""}`));
      const pct=Math.max(0,Math.min(100,Number(item.progress_pct??0)));
      const prog=phoneEl("div","market-progress");
      const fill=phoneEl("span","market-progress-fill");
      fill.style.width=pct+"%";
      prog.append(fill);
      card.append(prog,phoneEl("small","",!hasPrice?"需先填写参考价后才能攒钱入手":item.status==="saving"?`心愿已预留 ¥${Number(item.saved_amount||0).toFixed(0)}（${pct}%）`:`当前可用进度 ${pct}%`));
      const act=phoneEl("div","tm-actions");
      if(item.status!=="saving"){
        const saveBtn=paneButton("设为攒钱心愿",()=>writePane(owner,"market",{action:"set_saving",item_id:item.item_id},status,()=>`已将「${item.name}」设为攒钱心愿`));
        if(!hasPrice){saveBtn.disabled=true;saveBtn.dataset.locked="1";}
        act.append(saveBtn);
      }
      const acquireLabel=item.kind==="outfit"?"攒够啦·收入衣柜":"攒够啦·收入物品";
      const buyBtn=paneButton(acquireLabel,()=>writePane(owner,"market",{action:"acquire",item_id:item.item_id},status,()=>`心愿达成！已收入「${item.name}」`),"market-primary-btn");
      if(!hasPrice||pct<100){buyBtn.disabled=true;buyBtn.dataset.locked="1";}
      act.append(buyBtn,paneButton("移出",()=>writePane(owner,"market",{action:"remove_wish",item_id:item.item_id},status,()=>`已移出「${item.name}」`)));
      card.append(act);
      grid.append(card);
    }
    if(!grid.childElementCount){
      grid.append(phoneEl("p","tm-empty","种草单还空着，去下面四季图鉴逛逛，或者粘贴一件心仪小物吧。"));
    }
    wishSec.append(grid);
    box.append(wishSec);
    if((data?.acquired_items||[]).length){
      const acqSec=phoneEl("div","tm-section");
      acqSec.append(phoneEl("strong","",`心愿达成记录（${data.acquired_items.length}）`));
      for(const it of data.acquired_items.slice(-8).reverse()){
        const row=phoneEl("div","tm-order-row");
        const rActs=phoneEl("div","tm-actions");
        if(data?.has_roommates){
          rActs.append(paneButton("安利室友",()=>writePane(owner,"market",{action:"share_acquired",item_id:it.item_id},status,()=>`已把「${it.name}」安利给同城室友`)));
        }
        rActs.append(paneButton("移出记录",()=>writePane(owner,"market",{action:"remove_wish",item_id:it.item_id},status,()=>`已移出记录「${it.name}」`)));
        row.append(phoneEl("span","",`${it.name} · ¥${Number(it.ref_price||0).toFixed(0)}`),rActs);
        acqSec.append(row);
      }
      box.append(acqSec);
    }
    // Open seasonal catalog
    const catSec=phoneEl("div","tm-section");
    catSec.append(phoneEl("strong","","四季穿搭与小物开放图鉴"));
    const filters=phoneEl("div","tm-actions");
    const activeFilter=owner.marketFilter||"all";
    for(const [fk,fl] of [["all","全部"],["outfit","四季穿搭"],["item","生活小物"]]){
      const fb=paneButton(fl,()=>{owner.marketFilter=fk;renderMarketPane(data,"");});
      fb.setAttribute("aria-pressed",String(activeFilter===fk));
      filters.append(fb);
    }
    catSec.append(filters);
    const catGrid=phoneEl("div","market-grid");
    const catList=(data?.catalog||[]).filter(c=>activeFilter==="all"||c.kind===activeFilter);
    for(const c of catList){
      const card=phoneEl("article","market-card market-catalog-card");
      card.append(
        phoneEl("span","tm-badge",c.kind==="outfit"?`穿搭 · ${c.season}`:"日常小物"),
        phoneEl("strong","",c.name),
        phoneEl("small","",`参考 ¥${c.price_range?.[0]}-${c.price_range?.[1]} · ${c.color_material}`),
        paneButton("收进种草单",()=>writePane(owner,"market",{
          action:"add_wish",name:c.name,kind:c.kind,ref_price:c.ref_price,
          catalog_id:c.item_id,source_label:"开放图鉴"
        },status,()=>`已种草「${c.name}」（未扣款）`))
      );
      catGrid.append(card);
    }
    catSec.append(catGrid);
    box.append(catSec);
    if((data?.owned_items||[]).length){
      const ownedSec=phoneEl("div","tm-section");
      ownedSec.append(phoneEl("strong","",`已入手小物（${data.owned_items.length}）`));
      for(const it of data.owned_items.slice(-8).reverse()){
        ownedSec.append(phoneEl("small","",`· ${it.name}（参考 ¥${Number(it.ref_price||0).toFixed(0)}）`));
      }
      box.append(ownedSec);
    }
    renderMarketPacksSection(box,owner,data,status);
  }
  const autonomyOptions={
    novel:[["novel_auto","空闲时自主续读小说并记感想"],["novel_fetch_public","无未读章节时允许从公版书源找新章"]],
    music:[["music_auto","空闲时自主写词改词练声"],["auto_sing_render","空闲且显存空闲时允许自动调用本机真唱（每日最多1首）"]],
    memo:[["memo_auto","看小说/刷抖音/练歌后自动收进随手记"]],
    takeout:[["takeout_auto","空闲且预算充足时允许自主点外卖加餐（每日最多1次）"]],
    market:[["market_auto","空闲时自主逛街种草进心愿单（绝不自动花钱）"]]
  };
  function renderAutonomy(owner,state){
    owner.autonomy=state;
    for(const [kind,options] of Object.entries(autonomyOptions)){
      const panel=el("pocket-"+kind);
      if(!panel)continue;
      let bar=panel.querySelector(".phone-autonomy");
      if(!bar){
        bar=phoneEl("fieldset","phone-autonomy");
        const count=phoneEl("legend"), status=phoneEl("small");
        status.setAttribute("role","status");
        bar.append(count);
        for(const [name,text] of options){
          const label=phoneEl("label"), input=phoneEl("input");
          input.type="checkbox";
          input.name=name;
          input.addEventListener("change",()=>saveAutonomy(owner,{action:"update",[name]:input.checked},status));
          label.append(input,phoneEl("span","",text));
          bar.append(label);
        }
        const runLabels={novel:"现在自主读一次",music:"现在自主练一次",takeout:"现在自主选一顿",market:"现在自主逛一次"};
        if(runLabels[kind])bar.append(paneButton(runLabels[kind],
          ()=>saveAutonomy(owner,{action:"run_now",kind},status)));
        bar.append(status);
        panel.querySelector("summary").after(bar);
      }
      for(const [name] of options)bar.elements.namedItem(name).checked=state[name]===true;
      const singing=state.runtime?.rendering?(state.runtime.cancelling?" · 正在取消":" · 渲染中"):"";
      bar.querySelector("legend").textContent="今日"+({
        novel:`阅读 ${state.novel_today}/2 次`,
        music:`练习 ${state.music_today}/2 次 · 真唱 ${state.sing_today}/1 首${singing}`,
        memo:`自动收录 ${state.memo_today}/3 条`,
        takeout:`自主点餐 ${state.takeout_today||0}/1 次`,
        market:`自主种草 ${state.market_today||0}/1 次`
      })[kind];
      bar.disabled=phoneWrites.has(paneKey(owner,"autonomy"))||phoneWrites.has(paneKey(owner,kind));
    }
  }
  async function saveAutonomy(owner,payload,status){
    if(!paneCurrent(owner))return;
    const key=paneKey(owner,"autonomy");
    if(phoneWrites.has(key))return;
    phoneWrites.add(key);
    phoneExtrasTicket++;
    for(const bar of document.querySelectorAll(".phone-autonomy"))bar.disabled=true;
    status.textContent=payload.kind?"正在执行…":"正在保存…";
    try{
      const state=await window.cityLifeV2Fetch("/api/v2/phone/autonomy",{
        target:owner.target,method:"POST",body:JSON.stringify({character_id:owner.cid,...payload})
      });
      if(!paneCurrent(owner))return;
      owner.autonomy=state;
      const result=state.result;
      if(result?.local&&libraryBox.open&&!reader.childElementCount)books("list");
      const doneText={novel:result?.local?"已读一页本地藏书，摘录已保存":"已读一章并写下感想",music:"已完成一次练习",takeout:"已按预算点好一顿外卖",market:"已逛街种草一件心仪好物"};
      const cap={novel:2,music:2,takeout:1,market:1}[payload.kind]||1;
      status.textContent=!result?"设置已保存":result.acted?
        (doneText[payload.kind]||"已执行"):
        result.reason||(!state[payload.kind+"_auto"]?"请先开启自主行为":
          (state[payload.kind+"_today"]||0)>=cap?"今日次数已用完":"暂无可执行内容");
    }catch(err){
      if(paneCurrent(owner))status.textContent=err?.message||"操作失败，请重试";
    }finally{
      phoneWrites.delete(key);
      if(paneCurrent(owner))renderAutonomy(owner,owner.autonomy);
      if(paneCurrent(paneOwner)&&paneKey(paneOwner,"autonomy")===key)refreshPhoneExtras(selectedId);
    }
  }
  async function refreshPhoneExtras(cidArg){
    const cid=cidArg||selectedId, target=window.cityLifeV2Target&&window.cityLifeV2Target();
    if(!cid||!target?.serverId)return;
    const owner=paneOwner;
    if(!paneCurrent(owner))return;
    const {novel,music,memo,takeout,market}=owner;
    const ticket=++phoneExtrasTicket, q=`?character_id=${encodeURIComponent(cid)}`;
    const fetchOne=p=>window.cityLifeV2Fetch("/api/v2/phone/"+p+q,{target}).catch(()=>null);
    const [nv,mm,cm,mu,au,tk,mk]=await Promise.all(["novel","memo","commute","music","autonomy","takeout","market"].map(fetchOne));
    if(ticket!==phoneExtrasTicket||cid!==selectedId||!paneCurrent(owner))return;
    if(au&&!phoneWrites.has(paneKey(owner,"autonomy")))renderAutonomy(owner,au);
    // Background polls must not interrupt reading, typing or playback.
    const canUpdate=(section,version)=>version===owner[section]&&!phoneWrites.has(paneKey(owner,section));
    if(nv&&canUpdate("novel",novel)&&owner.novelSnapshot!==JSON.stringify(nv)&&
        !el("novel-reader").querySelector("textarea")?.value)renderNovelPane(nv);
    if(mm&&canUpdate("memo",memo))renderMemoPane(mm);
    if(cm) renderCommutePane(cm);
    if(mu&&canUpdate("music",music)&&owner.musicSnapshot!==musicSnapshot(mu))renderMusicPane(mu);
    if(tk&&canUpdate("takeout",takeout)&&owner.takeoutSnapshot!==JSON.stringify(tk))renderTakeoutPane(tk);
    if(mk&&canUpdate("market",market)&&owner.marketSnapshot!==JSON.stringify(mk)&&
        !el("pocket-market-content")?.querySelector(".market-draft-name")?.value&&
        !el("pocket-market-content")?.querySelector(".market-paste-input")?.value&&
        !el("pocket-market-content")?.querySelector(".market-pack-input")?.value)renderMarketPane(mk);
  }
  el("novel-import")?.addEventListener("click",()=>{
    const title=el("novel-title").value.trim()||"本地导入";
    writePane(paneOwner,"novel",{action:"import_txt",title,text:el("novel-text").value},
      el("novel-status"),()=>"已导入本地 TXT");
  });
  el("memo-add")?.addEventListener("click",()=>{
    writePane(paneOwner,"memo",{action:"add_note",text:el("memo-text").value},
      el("memo-status"),()=>"已保存随手记");
  });
  for(const kind of ["mail","note"]){
    el("pocket-ai-"+kind).onchange=async e=>{
      const enabled=e.target.checked;
      if(enabled&&!await window.cityLifeConfirm("复用本角色的云端娱乐模型，可能增加输出费用。会发送本角色人设、兴趣、当前天气与最近几条虚拟 QQ 聊天记录以保证自然接话，不发送私人记事本原文，也不接真实 QQ。")){
        e.target.checked=false;return;
      }
      syncPhone("auto_"+kind,enabled);
    };
  }
  el("circle-on").onchange=async e=>{
    const on=e.target.checked;
    if(on&&!await window.cityLifeConfirm("仅限同城虚拟群聊。当前话题和最近三句群消息会交给参与者的娱乐模型，不含私聊和笔记。不发到真实 QQ 或星邮。")){
      e.target.checked=false; return;
    }
    syncPhone(on?"group_on":"group_off",on?phoneData.writing.scope:null);
  };
  el("circle-read").onclick=()=>{const first=phoneData?.pocket?.group?.messages?.[0]; if(first)syncPhone("group_read",first.id);};
  el("echo-switch").onchange=e=>syncPhone("digital_echo",e.target.checked);
  el("pocket-multi").onchange=e=>syncPhone("multi_chat",e.target.checked);
  const saveMailLimit=()=>{
    const inp=el("pocket-mail-limit");
    if(!inp) return;
    const n=Number.parseInt(String(inp.value||"").trim(),10);
    if(!Number.isFinite(n)||n<1||n>30) return showToast("每日私聊上限请填 1 到 30 之间的整数");
    inp.value=String(n);
    delete inp.dataset.dirty;
    syncPhone("mail_daily_limit",n);
  };
  if(el("pocket-mail-limit")){
    el("pocket-mail-limit").oninput=e=>{e.target.dataset.dirty="1";};
    el("pocket-mail-limit").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();saveMailLimit();}};
  }
  if(el("pocket-mail-limit-save")) el("pocket-mail-limit-save").onclick=saveMailLimit;
  el("pocket-works").onchange=async e=>{
    const on=e.target.checked;
    if(on&&!await window.cityLifeConfirm("作品只在虚拟 QQ 送达双方已授权的同城伙伴。新完成的 AI 专栏标题、改稿、寄语和点评会交给双方的娱乐模型阅读。每天最多分享或点评一次。不开启外部投递。")){
      e.target.checked=false;return;
    }
    syncPhone(on?"work_share_on":"work_share_off",on?phoneData.writing.scope:null);
  };
  el("pocket-switch").onchange=e=>syncPhone("mail_mode",e.target.checked);
  el("pocket-add").onclick=()=>{
    const text=el("pocket-input").value.trim();
    if(!text)return showToast("先写点内容吧");
    if(phoneData?.pocket?.notes.some(n=>n.text===text))return showToast("已经记下过这句话了");
    syncPhone("note_add",text);
  };
  el("qq-settings-toggle").addEventListener("click",()=>setQQDrawer(el("qq-settings-drawer").hidden));
  el("qq-search-input").addEventListener("input",e=>{
    qqState.search=e.target.value||"";
    renderQQList(qqLastData||phoneData);
  });
  el("qq-thread-back").addEventListener("click",closeQQThread);
  el("qq-thread-read").addEventListener("click",markQQAllRead);
  el("qq-thread-allread").addEventListener("click",markQQAllRead);
  el("qq-thread-moments").addEventListener("click",()=>{
    closeQQThread();
    setQQDrawer(true);
    const shared=el("pocket-shared");
    if(shared)shared.open=true;
    requestAnimationFrame(()=>{if(el("pocket-shared")?.getClientRects().length)el("pocket-shared").scrollIntoView({block:"nearest"});});
  });

  const materialsBox=el("material-box"), materialsList=el("material-list");
  let materialTicket=0, materialSource="computer", materialPage=0, materialOwner="";
  let probeTicket=0;
  function showPostStatus(status){
    const labels={idle:"空闲",busy:"忙碌",missing:"无状态文件",unsupported:"系统不支持",unknown:"未知",unchecked:"未检测"};
    const line=!status?.mapped?"当前角色没有对应的星邮账号。":!status.configured?
      "未启用调度避让，请在共享城市主端配置星邮目录。":
      "星邮会话 · "+labels[status.turn]+"　旧版视频 · "+labels[status.video]+
      (status.turn==="busy"||status.video==="busy"?"　新活动暂缓":"")+
      (status.video==="unknown"?"　阅读暂缓":"");
    el("post-busy").textContent=line;
    el("phone-guard").textContent=line;
  }
  el("post-probe").onclick=async()=>{
    const ticket=++probeTicket,cid=selectedId,target=window.cityLifeV2Target();
    const output=el("post-bridge");
    const current=()=>ticket===probeTicket && target===window.cityLifeV2Target() && selectedId===cid && materialsBox.open;
    output.textContent="正在核对本机桥接…";
    try{
      const r=await window.cityLifeV2Fetch("/api/v2/starpost-status",{target,method:"POST",body:JSON.stringify({character_id:cid})});
      if(!current()||r.character_id!==cid)return;
      const map={online:"账号在线",offline:"账号离线",unmapped:"没有对应账号",paused:"已暂停",unavailable:"无法连接",unknown:"状态未知"};
      output.textContent="本次检测 · "+(map[r.bridge]||"状态未知");
      showPostStatus(r);
    }catch(e){if(current())output.textContent="未能读取桥接状态";}
  };
  el("material-auto").onchange=e=>syncPhone("material_auto",e.target.checked);
  function closeMaterials(){
    probeTicket++;
    el("post-bridge").textContent="";

    materialTicket++;
    materialsBox.open=false;
    materialPage=0;
    materialSource=bay.dataset.device==="pc"?"shelf":"computer";
    materialsList.replaceChildren();
    el("material-picks").replaceChildren();
    el("material-tip").textContent="";
    el("material-pages").hidden=true;
  }
  function setupMaterials(data){
    const pc=bay.dataset.device==="pc";
    const owner=data?.character_id || "";
    if(owner!==materialOwner || !owner){
      closeMaterials();
      materialOwner=owner;
    }
    materialsBox.hidden=!data?.material_refs || bay.dataset.device==="tv";
    el("material-heading").textContent=pc?"来自手机":"来自电脑";
    el("material-sources").hidden=!pc;
    el("auto-source").hidden=!pc || typeof data?.material_auto!=="boolean";
    if(!phoneBusy)el("material-auto").checked=!!data?.material_auto;
    el("material-auto").disabled=phoneBusy || !data?.enabled;
    el("post-check").hidden=!data?.starpost_status;
    el("post-probe").disabled=!data?.starpost_status?.mapped;
    if(!materialsBox.open)materialSource=pc?"shelf":"computer";
  }
  async function loadMaterials(page=0){
    const cid=selectedId, target=window.cityLifeV2Target(), source=materialSource;
    if(!materialsBox.open || !target?.serverId || cid!==materialOwner || target!==phoneTarget)return;
    const ticket=++materialTicket;
    const current=()=>ticket===materialTicket && target===window.cityLifeV2Target() &&
      cid===selectedId && cid===materialOwner && materialsBox.open && source===materialSource;
    const tip=el("material-tip"), picks=el("material-picks");
    materialPage=page;
    tip.textContent="正在读取本机记录…";
    materialsList.replaceChildren();
    picks.replaceChildren();
    el("material-pages").hidden=true;
    for(const btn of el("material-sources").querySelectorAll("button"))
      btn.setAttribute("aria-pressed",String(btn.dataset.src===source));
    const refs=phoneData?.material_refs || {};
    function action(parent,text,use,row){
      const btn=albumNode("button",text);
      btn.type="button";
      btn.disabled=phoneBusy || !!row && !phoneData?.enabled;
      btn.onclick=async ()=>{
        if(!current() || phoneBusy)return;
        if(row && refs[use] && !await window.cityLifeConfirm("替换这项用途之前选的素材？"))return;
        syncPhone(row?"material_pick":"material_drop",row?{use,id:row.id,day:row.day,kind:row.kind}:{use});
      };
      parent.append(btn);
    }
    if(source!=="computer"){
      if(refs.write)action(picks,"取消练笔素材","write");
      if(refs.trip)action(picks,"取消旅行参考","trip");
    }
    try{
      const result=await window.cityLifeV2Fetch("/api/v2/materials",{
        target,method:"POST",body:JSON.stringify({character_id:cid,source,page})
      });
      if(!current() || result.character_id!==cid || result.source!==source)return;
      const labels={web:"网页收藏",video:"视频收藏",photo:"相册",note:"笔记",draft:"专栏原稿",work:"专栏改稿",mix:"混音配方",trip:"旅行对比"};
      tip.textContent=({computer:"只读预览 · 原稿、改稿、混音与最近比较的两地",
        memo:"本机灵感 · 摘抄与感想独立展示", notes:"仅供查看，不用于练笔或旅行。",photos:"近 30 天 · 练笔只参考照片类别，不识别画面。",
        shelf:"下次自主起稿时参考主题。旅行只参考匹配的城市，不预订。"})[source];
      if(!result.total)tip.textContent+="　暂无记录";
      if(!phoneData.enabled && ["shelf","photos"].includes(source))tip.textContent+="　启用数字生活后可选素材。";
      for(const row of result.items){
        const card=albumNode("article","","material-entry");
        card.dataset.kind=row.kind;
        if(row.kind==="photo" && row.url.startsWith("/media?")){
          const img=albumNode("img");
          img.src=target.baseUrl+row.url;
          img.alt=row.title;
          img.loading="lazy";
          img.onerror=()=>{card.replaceChildren(albumNode("small","原图已失效，请刷新"));};
          card.append(img);
        }
        const stamp=source==="memo"?row.at.slice(0,10):row.day || (row.at?new Date(row.at*1000).toLocaleDateString("zh-CN"):"");
        card.append(albumNode("small",labels[row.kind]+" · "+stamp));
        if(!["note","trip"].includes(row.kind))card.append(albumNode("strong",row.title));
        if(source==="memo")card.append(albumNode("strong",row.title),albumNode("blockquote",row.quote));
        if(row.text)card.append(albumNode("p",row.text));
        if(row.id){
          const bar=albumNode("div","","material-buttons");
          if(refs.write?.id===row.id)bar.append(albumNode("b","已选练笔"));
          else action(bar,"留给下篇练笔","write",row);
          if(row.city){
            if(refs.trip?.id===row.id)bar.append(albumNode("b","已选旅行参考"));
            else action(bar,"参考"+row.city,"trip",row);
          }
          card.append(bar);
        }
        materialsList.append(card);
      }
      el("material-pages").hidden=result.total<=12;
      el("material-count").textContent=(page+1)+" / "+Math.ceil(result.total/12);
      el("material-prev").disabled=!page;
      el("material-next").disabled=(page+1)*12>=result.total;
      if(page && !result.items.length)return loadMaterials(page-1);
    }catch(err){
      if(current())tip.textContent="读取失败，请刷新本机记录。";
    }
  }
  materialsBox.ontoggle=()=>{if(materialsBox.open)loadMaterials();else closeMaterials();};
  for(const btn of el("material-sources").querySelectorAll("button"))
    btn.onclick=()=>{materialSource=btn.dataset.src;loadMaterials();};
  el("material-prev").onclick=()=>loadMaterials(materialPage-1);
  el("material-next").onclick=()=>loadMaterials(materialPage+1);
  el("material-refresh").onclick=()=>loadMaterials(materialPage);
  const wallpaperPath = "/api/v2/phone/wallpaper";
  const wallpaperInput = el("phone-wallpaper-input");
  const wallpaperStatus = el("phone-wallpaper-status");
  let wallpaperOwner, wallpaperUrl;

  function updateWallpaperStyle(url) {
    if (wallpaperUrl) URL.revokeObjectURL(wallpaperUrl);
    wallpaperUrl = url;
    const style = el("bay").style;
    if (url) style.setProperty("--phone-wallpaper", 'url("' + url + '")');
    else style.removeProperty("--phone-wallpaper");
  }

  function wallpaperIsCurrent(owner) {
    return owner === wallpaperOwner && owner.cid === selectedId &&
      owner.target === window.cityLifeV2Target();
  }

  function updateWallpaperControls() {
    const disabled = !wallpaperOwner?.target?.serverId || wallpaperOwner.busy;
    wallpaperInput.disabled = disabled;
    el("phone-wallpaper-set").disabled = disabled || !wallpaperInput.files.length;
    el("phone-wallpaper-reset").disabled = disabled || !wallpaperOwner?.hasWallpaper;
  }

  async function loadWallpaper(owner) {
    const path = wallpaperPath + "?character_id=" + encodeURIComponent(owner.cid);
    const meta = await window.cityLifeV2Fetch(path + "&meta=1", {target: owner.target});
    if (!wallpaperIsCurrent(owner)) return;
    owner.hasWallpaper = meta.has_wallpaper;
    if (!owner.hasWallpaper) {
      owner.hasWallpaper = false;
      updateWallpaperStyle();
      wallpaperStatus.textContent = "正在使用默认壁纸";
      return;
    }
    const imageUrl = window.cityLifeV2Url(path + "&v=" + Date.now(), owner.target);
    const response = await fetch(imageUrl, {
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(20000),
    });
    if (!response.ok) throw new Error("读取壁纸失败");
    const blob = await response.blob();
    if (!wallpaperIsCurrent(owner)) return;
    const url = URL.createObjectURL(blob);
    const image = document.createElement("img");
    image.src = url;
    try {
      await image.decode();
    } catch (error) {
      URL.revokeObjectURL(url);
      if (wallpaperIsCurrent(owner)) updateWallpaperStyle();
      throw new Error("图片无法显示，可恢复默认壁纸");
    }
    if (wallpaperIsCurrent(owner)) {
      updateWallpaperStyle(url);
      wallpaperStatus.textContent = "正在使用自定义壁纸";
    } else {
      URL.revokeObjectURL(url);
    }
  }

  async function syncWallpaper() {
    const cid = selectedId, target = window.cityLifeV2Target();
    if (wallpaperOwner?.cid === cid && wallpaperOwner.target === target) return;
    const owner = wallpaperOwner = {cid, target, busy: !!target?.serverId, hasWallpaper: false};
    updateWallpaperStyle();
    wallpaperInput.value = "";
    wallpaperStatus.textContent = owner.busy ? "正在读取壁纸…" : "连接本机城市服务后可更换壁纸";
    updateWallpaperControls();
    if (!owner.busy) return;
    try {
      await loadWallpaper(owner);
    } catch (error) {
      if (wallpaperIsCurrent(owner)) wallpaperStatus.textContent = error.message;
    } finally {
      owner.busy = false;
      if (wallpaperIsCurrent(owner)) updateWallpaperControls();
    }
  }

  async function changeWallpaper(action) {
    const owner = wallpaperOwner, file = wallpaperInput.files[0];
    if (!owner?.target?.serverId || !wallpaperIsCurrent(owner) || owner.busy) return;
    if (action === "set" && (!file?.size || file.size > 6 * 1024 * 1024)) {
      wallpaperStatus.textContent = "请选择不超过 6 MB 的图片";
      return;
    }
    owner.busy = true;
    updateWallpaperControls();
    wallpaperStatus.textContent = "正在保存…";
    try {
      const body = {character_id: owner.cid, action};
      if (action === "set") {
        body.base64 = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = () => reject(new Error("读取所选图片失败"));
          reader.readAsDataURL(file);
        });
      }
      if (!wallpaperIsCurrent(owner)) return;
      await window.cityLifeV2Fetch(wallpaperPath, {
        target: owner.target, method: "POST", body: JSON.stringify(body),
      });
      if (!wallpaperIsCurrent(owner)) return;
      wallpaperInput.value = "";
      await loadWallpaper(owner);
    } catch (error) {
      if (wallpaperIsCurrent(owner)) wallpaperStatus.textContent = error.message;
    } finally {
      owner.busy = false;
      if (wallpaperIsCurrent(owner)) updateWallpaperControls();
    }
  }

  wallpaperInput.addEventListener("change", updateWallpaperControls);
  el("phone-wallpaper-set").onclick = () => changeWallpaper("set");
  el("phone-wallpaper-reset").onclick = () => changeWallpaper("reset");

  function updatePhoneClock() {
    const date = new Date();
    el("phone-clock").textContent = [date.getHours(), date.getMinutes()]
      .map(value => String(value).padStart(2, "0")).join(":");
    const macClock = el("mac-clock");
    if (macClock) {
      const week = ["周日","周一","周二","周三","周四","周五","周六"][date.getDay()];
      macClock.textContent = (date.getMonth() + 1) + "月" + date.getDate() + "日 " + week + " " +
        String(date.getHours()).padStart(2, "0") + ":" + String(date.getMinutes()).padStart(2, "0");
      macClock.dateTime = date.toISOString();
    }
  }
  updatePhoneClock();
  setInterval(updatePhoneClock, 1000);

  /* ---- 虚拟电脑桌面壁纸：/api/v2/pc/wallpaper 为主；后端尚未热重载（404 等）时自动回退本机 IndexedDB ---- */
  const pcWallpaperPath = "/api/v2/pc/wallpaper";
  const pcWallpaperInput = el("pc-wallpaper-input");
  const pcWallpaperStatus = el("pc-wallpaper-status");
  let pcWallpaperOwner = null, pcWallpaperUrl = null;

  function updatePcWallpaperStyle(url) {
    if (pcWallpaperUrl) URL.revokeObjectURL(pcWallpaperUrl);
    pcWallpaperUrl = url;
    const style = el("bay").style;
    if (url) style.setProperty("--pc-wallpaper", 'url("' + url + '")');
    else style.removeProperty("--pc-wallpaper");
  }
  function pcWallpaperIsCurrent(owner) {
    return owner === pcWallpaperOwner && owner.cid === selectedId &&
      owner.target === window.cityLifeV2Target();
  }
  function updatePcWallpaperControls() {
    const owner = pcWallpaperOwner;
    const disabled = !owner?.target?.serverId || owner.busy;
    pcWallpaperInput.disabled = disabled;
    el("pc-wallpaper-set").disabled = disabled || !pcWallpaperInput.files.length;
    el("pc-wallpaper-reset").disabled = disabled || !owner?.hasWallpaper;
  }
  function pcWallpaperStorageKey(owner) {
    return String(owner?.target?.baseUrl || location.origin) + "\0" + String(owner?.cid || "");
  }
  function pcWallpaperIdbOpen() {
    return new Promise((resolve, reject) => {
      if (!("indexedDB" in window)) return reject(new Error("当前浏览器不支持本机壁纸缓存"));
      const request = indexedDB.open("city_life_pc_wallpapers", 1);
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains("wallpapers")) db.createObjectStore("wallpapers");
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error || new Error("本机壁纸缓存不可用"));
    });
  }
  async function pcWallpaperIdbGet(key) {
    const db = await pcWallpaperIdbOpen();
    try {
      return await new Promise((resolve, reject) => {
        const request = db.transaction("wallpapers", "readonly").objectStore("wallpapers").get(key);
        request.onsuccess = () => resolve(request.result || null);
        request.onerror = () => reject(request.error);
      });
    } finally { db.close(); }
  }
  async function pcWallpaperIdbPut(key, blob) {
    const db = await pcWallpaperIdbOpen();
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction("wallpapers", "readwrite");
        tx.objectStore("wallpapers").put(blob, key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
      });
    } finally { db.close(); }
  }
  async function pcWallpaperIdbDelete(key) {
    const db = await pcWallpaperIdbOpen();
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction("wallpapers", "readwrite");
        tx.objectStore("wallpapers").delete(key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
      });
    } finally { db.close(); }
  }
  function pcWallpaperRaw(owner, path, init = {}) {
    const method = (init.method || "GET").toUpperCase();
    const headers = new Headers(init.headers || {});
    if (method !== "GET" || init.body) {
      headers.set("Content-Type", "application/json");
      headers.set("X-CityLife-Server-Id", owner.target.serverId);
    }
    return fetch(window.cityLifeV2Url(path, owner.target), {
      ...init, method, headers, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(20000),
    });
  }
  async function pcWallpaperDecode(url) {
    const image = document.createElement("img");
    image.src = url;
    try { await image.decode(); return true; } catch { return false; }
  }
  function pcWallpaperToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
      reader.onerror = () => reject(new Error("读取所选图片失败"));
      reader.readAsDataURL(blob);
    });
  }
  async function pcWallpaperPost(owner, body) {
    const response = await pcWallpaperRaw(owner, pcWallpaperPath, {method: "POST", body: JSON.stringify(body)});
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.ok) throw new Error(result?.error || ("壁纸服务返回 " + response.status));
    return result.data;
  }
  async function pcWallpaperSyncBlob(owner, blob) {
    try {
      await pcWallpaperPost(owner, {character_id: owner.cid, action: "set", base64: await pcWallpaperToBase64(blob)});
      return true;
    } catch { return false; }
  }
  async function pcWallpaperApplyBlob(owner, blob, statusText) {
    const url = URL.createObjectURL(blob);
    if (!(await pcWallpaperDecode(url))) { URL.revokeObjectURL(url); return "corrupt"; }
    if (!pcWallpaperIsCurrent(owner)) { URL.revokeObjectURL(url); return "stale"; }
    updatePcWallpaperStyle(url);
    owner.hasWallpaper = true;
    pcWallpaperStatus.textContent = statusText;
    return "ok";
  }
  async function loadPcWallpaper(owner) {
    const query = "?character_id=" + encodeURIComponent(owner.cid);
    const idbKey = pcWallpaperStorageKey(owner);
    owner.lastSyncTry = Date.now();
    let serverState = "down", serverHasWallpaper = false, loadError = "";
    try {
      const metaResponse = await pcWallpaperRaw(owner, pcWallpaperPath + query + "&meta=1");
      const meta = metaResponse.ok ? await metaResponse.json().catch(() => null) : null;
      if (!pcWallpaperIsCurrent(owner)) return;
      if (meta && meta.ok && meta.data && typeof meta.data.has_wallpaper === "boolean") {
        if (meta.data.has_wallpaper) {
          serverHasWallpaper = true;
          owner.hasWallpaper = true;
          const imageResponse = await pcWallpaperRaw(owner, pcWallpaperPath + query + "&v=" + Date.now());
          if (!imageResponse.ok) throw new Error("读取桌面壁纸失败");
          const blob = await imageResponse.blob();
          if (!pcWallpaperIsCurrent(owner)) return;
          const applied = await pcWallpaperApplyBlob(owner, blob, "正在使用自定义桌面壁纸");
          if (applied === "stale") return;
          if (applied === "ok") {
            owner.pendingSync = false;
            // 后端已是权威来源，清掉本机回退缓存
            void pcWallpaperIdbDelete(idbKey).catch(() => {});
            return;
          }
          throw new Error("桌面壁纸无法显示，可恢复预设壁纸");
        }
        serverState = "none";
      }
    } catch (error) {
      if (!pcWallpaperIsCurrent(owner)) return;
      serverState = "down";
      loadError = error.message || "";
    }
    if (!pcWallpaperIsCurrent(owner)) return;
    let blob = null;
    try { blob = await pcWallpaperIdbGet(idbKey); } catch { blob = null; }
    if (!pcWallpaperIsCurrent(owner)) return;
    if (blob && blob.size) {
      const applied = await pcWallpaperApplyBlob(owner, blob, serverState === "none" ? "正在同步本机壁纸…" : "正在使用本机缓存的壁纸");
      if (applied === "stale") return;
      if (applied === "ok") {
        if (serverState === "none") {
          // 后端可用但尚无壁纸：把本机暂存的壁纸迁移到后端
          const synced = await pcWallpaperSyncBlob(owner, blob);
          if (!pcWallpaperIsCurrent(owner)) return;
          if (synced) {
            owner.pendingSync = false;
            pcWallpaperStatus.textContent = "正在使用自定义桌面壁纸";
            void pcWallpaperIdbDelete(idbKey).catch(() => {});
          } else {
            owner.pendingSync = true;
            pcWallpaperStatus.textContent = "正在使用本机缓存的壁纸（服务就绪后自动同步）";
          }
        } else {
          owner.pendingSync = true;
          pcWallpaperStatus.textContent = "正在使用本机缓存的壁纸（服务更新后自动同步）";
        }
        return;
      }
      if (applied === "corrupt") void pcWallpaperIdbDelete(idbKey).catch(() => {});
    }
    if (!pcWallpaperIsCurrent(owner)) return;
    updatePcWallpaperStyle();
    owner.hasWallpaper = serverHasWallpaper;
    owner.pendingSync = false;
    pcWallpaperStatus.textContent = loadError || (serverState === "down"
      ? "正在使用预设壁纸（壁纸服务暂未就绪，本机上传仍可用）" : "正在使用预设壁纸");
  }
  async function syncPcWallpaper() {
    const cid = selectedId, target = window.cityLifeV2Target();
    if (pcWallpaperOwner?.cid === cid && pcWallpaperOwner.target === target) {
      if (!pcWallpaperOwner.pendingSync || pcWallpaperOwner.busy || !target?.serverId) return;
      if (Date.now() - (pcWallpaperOwner.lastSyncTry || 0) < 60000) return;
      const owner = pcWallpaperOwner;
      owner.busy = true;
      updatePcWallpaperControls();
      try { await loadPcWallpaper(owner); } catch {}
      finally { owner.busy = false; if (pcWallpaperIsCurrent(owner)) updatePcWallpaperControls(); }
      return;
    }
    const owner = pcWallpaperOwner = {cid, target, busy: !!target?.serverId, hasWallpaper: false, pendingSync: false, lastSyncTry: 0};
    updatePcWallpaperStyle();
    pcWallpaperInput.value = "";
    pcWallpaperStatus.textContent = owner.busy ? "正在读取壁纸…" : "连接本机城市服务后可更换壁纸";
    updatePcWallpaperControls();
    if (!owner.busy) return;
    try {
      await loadPcWallpaper(owner);
    } catch (error) {
      if (pcWallpaperIsCurrent(owner)) pcWallpaperStatus.textContent = error.message || "读取壁纸失败";
    } finally {
      owner.busy = false;
      if (pcWallpaperIsCurrent(owner)) updatePcWallpaperControls();
    }
  }
  async function changePcWallpaper(action) {
    const owner = pcWallpaperOwner, file = pcWallpaperInput.files[0];
    if (!owner?.target?.serverId || !pcWallpaperIsCurrent(owner) || owner.busy) return;
    const idbKey = pcWallpaperStorageKey(owner);
    if (action === "set") {
      if (!file || !file.size || file.size > 6 * 1024 * 1024) {
        pcWallpaperStatus.textContent = "请选择不超过 6 MB 的 PNG、JPEG 或 WebP 图片";
        return;
      }
      if (file.type && !/^image\/(png|jpeg|webp)$/i.test(file.type)) {
        pcWallpaperStatus.textContent = "仅支持 PNG、JPEG 或 WebP 图片";
        return;
      }
    }
    owner.busy = true;
    updatePcWallpaperControls();
    pcWallpaperStatus.textContent = "正在保存…";
    try {
      if (action === "set") {
        const base64 = await pcWallpaperToBase64(file);
        if (!pcWallpaperIsCurrent(owner)) return;
        let saved = false;
        try {
          await pcWallpaperPost(owner, {character_id: owner.cid, action: "set", base64});
          saved = true;
        } catch { saved = false; }
        if (!pcWallpaperIsCurrent(owner)) return;
        pcWallpaperInput.value = "";
        if (saved) {
          owner.pendingSync = false;
          void pcWallpaperIdbDelete(idbKey).catch(() => {});
          await loadPcWallpaper(owner);
          return;
        }
        // 后端尚未热重载（例如 404）：写入本机 IndexedDB，立即生效
        let cached = true;
        try { await pcWallpaperIdbPut(idbKey, file); } catch { cached = false; }
        if (!pcWallpaperIsCurrent(owner)) return;
        if (!cached) throw new Error("壁纸服务暂未就绪，且本机缓存不可用");
        const applied = await pcWallpaperApplyBlob(owner, file, "已设为桌面壁纸（暂存本机，服务更新后自动同步）");
        if (applied === "stale") return;
        if (applied === "corrupt") {
          void pcWallpaperIdbDelete(idbKey).catch(() => {});
          throw new Error("图片无法显示，请换一张试试");
        }
        owner.pendingSync = true;
        owner.lastSyncTry = Date.now();
      } else {
        let serverReset = false, idbDeleted = false;
        try {
          await pcWallpaperPost(owner, {character_id: owner.cid, action: "reset"});
          serverReset = true;
        } catch { serverReset = false; }
        try { await pcWallpaperIdbDelete(idbKey); idbDeleted = true; } catch { idbDeleted = false; }
        if (!pcWallpaperIsCurrent(owner)) return;
        if (!serverReset && !idbDeleted) throw new Error("恢复预设壁纸失败，请稍后重试");
        updatePcWallpaperStyle();
        owner.hasWallpaper = false;
        owner.pendingSync = false;
        pcWallpaperInput.value = "";
        pcWallpaperStatus.textContent = serverReset ? "已恢复预设壁纸" : "已恢复预设壁纸（本机缓存已清除）";
      }
    } catch (error) {
      if (pcWallpaperIsCurrent(owner)) pcWallpaperStatus.textContent = error.message || "保存壁纸失败";
    } finally {
      owner.busy = false;
      if (pcWallpaperIsCurrent(owner)) updatePcWallpaperControls();
    }
  }
  pcWallpaperInput.addEventListener("change", updatePcWallpaperControls);
  el("pc-wallpaper-set").onclick = () => changePcWallpaper("set");
  el("pc-wallpaper-reset").onclick = () => changePcWallpaper("reset");
  void syncPcWallpaper();

  function renderPhone(data, error = "") {
    window.cityLifeTv?.syncCharacter(selectedId, window.cityLifeV2Target(), stateData?.companions || []);
    void syncWallpaper();
    void syncPcWallpaper();
    renderPocket(data);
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
    vid.disabled = phoneBusy || !data?.enabled || !!queued || (data.film?.used??data.attempts) >= (data.film?.daily||2) || !("video_queue" in data);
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
      : (data?.film?.used??data?.attempts) >= (data?.film?.daily||2) ? "今日额度已用完" : "未安排试播";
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
    const changedMaterials=phoneData?.version!==data?.version;
    phoneData = data;
    renderNotice(data);
    setupMaterials(data);
    if(materialsBox.open && changedMaterials && !phoneBusy)loadMaterials(materialPage);
    if (!data) {
      const keepPresence = bay.dataset.device === "phone" && bay.dataset.pane === "presence";
      resetDevices();
      if (keepPresence) pages.phone = "presence";
    }
    renderShelf(data);
    renderPc(data);
    renderInvites(data);
    el("phone-name").textContent = (el("character").selectedOptions[0]?.text || selectedId) + "的手机";
    const intentLabel = {read:"想读点东西",video:"想看视频",trip:"想比较旅行计划",write:"想写专栏",study:"想练习改稿",mix:"想调一段雨声",game:"想玩游戏",invite:"想约伙伴",group:"在同城小群聊天",group_game:"组织联机游戏",group_movie:"组织共同观影"}[data?.leisure_choice];
    el("phone-status").textContent = error || ((intentLabel ? "自主选择 · "+intentLabel+" ｜ " : "") + (data?.status || "正在读取设备"));
    el("phone-time").textContent = data?.video_active ? "最多 "+(data.active_seconds||data?.film?.seconds||90)+" 秒" : data?.active ? "本次还剩 " + Math.ceil(data.remaining / 60) + " 分钟" : "";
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
    el("phone-budget").textContent = (data?.film?.custom?"今日视频已尝试 ":"今日共用次数已用 ") + (data?.film?.used??data?.attempts??0) + " / "+(data?.film?.daily||2);
    renderVideoBudget(data);
    renderFilmBook(data);
    showPostStatus(data?.starpost_status);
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
    voice:"M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0ZM5 11a7 7 0 0 0 14 0M12 18v4m-4 0h8",
    tavern:"M3 4h18l-9 10L3 4Zm4 4h10m-5 6v6m-5 0h10",
    trpg:"M12 2 3 7v10l9 5 9-5V7L12 2Zm0 0L6 15h12L12 2Zm-9 5 3 8 6 7 6-7 3-8",
    creator:"M3 9h18v11H3zM3 9 2 5l18-3 1 4-18 3M7 4l3 4m3-5 3 4M10 12l5 2.5-5 2.5z",
    draw:"M12 3a9 9 0 1 0 0 18h1.5a2.5 2.5 0 0 0 0-5H12a2 2 0 0 1 0-4h4a5 5 0 0 0 0-9ZM7.5 10h.1M10.5 7.5h.1M14.5 7.5h.1",
    alerts:"M5 10a7 7 0 0 1 14 0v5l2 3H3l2-3ZM10 21h4",
    presence:"M3 8V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-4M3 11a9 9 0 0 1 9 9M3 15a5 5 0 0 1 5 5M3 19v1h1",
    stickers:"M12 2a10 10 0 1 0 10 10V2ZM8 9h.1M16 9h.1M7 14q5 7 10 0",
    virtual:"M3 4h18v13H9l-5 4v-4H3ZM8 10h.1M12 10h.1M16 10h.1",
    real:"M7 2h10v20H7ZM11 19h2M10 6h4",
    starpost:"M2 10 22 2l-7 20-4-8-9-4Zm9 4L22 2",
    album:"M3 3h18v18H3ZM3 17l6-6 5 5 3-3 4 4M15 8h.1",
    notes:"M5 3h14v18H5ZM9 8h6M9 12h6M9 16h3",
    echo:"M12 21 3 12C-2 4 8 0 12 7c4-7 14-3 9 5Z",
    overview:"M3 3h7v7H3ZM14 3h7v7h-7ZM3 14h7v7H3ZM14 14h7v7h-7Z",
    phone:"M6 2h12v20H6zM11 18h2",tv:"M2 4h20v14H2zM8 22h8",pc:"M4 4h16v13H4zM2 20h20",
    read:"M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5Q17 3 12 6v14",
    video:"M3 6h18v15H3zM8 2l4 4 4-4M8 12v2m8-2v2",shelf:"M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z",
    me:"M8 8a4 4 0 1 0 8 0 4 4 0 1 0-8 0M4 21a8 7 0 0 1 16 0",
    invite:"M2 5h20v15H2zM2 6l10 8L22 6",diary:"M6 3h14v18H6zM3 7h5m-5 5h5m-5 5h5M12 8h4",
    home:"M2 11l10-9 10 9M5 9v12h5v-7h4v7h5V9",room:"M3 4h18v16H3zM10 9v6l5-3z",
    library:"M7 6h10q4 0 5 12-1 4-6-2H8q-5 6-6 2Q3 6 7 6M6 11h4M8 9v4m7-1h.2m2-2h.2",
    novel:"M4 5a2 2 0 0 1 2-2h12v18H6a2 2 0 0 1-2-2ZM8 7h8M8 11h8M8 15h5",
    memo:"M6 3h12v18l-6-3-6 3ZM9 8h6M9 12h4",
    commute:"M5 6h14v10H5ZM5 12h14M8 16v3M16 16v3M8 9h.1M16 9h.1",
    music:"M5.4 17a3.6 3.6 0 1 1 7.2 0 3.6 3.6 0 1 1-7.2 0ZM12.2 17.2h1.8V3.8h-1.8ZM14 3.8c4.6.8 6.4 3.6 5.6 7.4-.3-2.8-2-4.6-5.6-5Z",
    takeout:"M4 11h16M6 11v2a6 6 0 0 0 12 0v-2M5 19h14M9 5c0 1.5 1 2 1 3M14 4c0 1.5 1 2 1 3",
    market:"M6 8h12l1 12H5L6 8ZM9 8V6a3 3 0 0 1 6 0v2M9 12a3 3 0 0 0 6 0",
    history:"M3 20h18M5 16v-5m7 5V4m7 12V8",prefs:"M3 7h7m4 0h7M3 17h12m4 0h2M10 5h4v4h-4zM15 15h4v4h-4z"
  };
  const names={voice:"语音",openread:"开放网页",presence:"投屏",alerts:"通知",virtual:"QQ",real:"真实 QQ",starpost:"星邮",album:"相册",notes:"记事本",echo:"心情",overview:"概览",home:"首页",read:"阅读",video:"视频",me:"设置",shelf:"收藏",invite:"邀约",diary:"手记",room:"放映室",tv:"电视",pc:"电脑",library:"桌面",history:"战绩",prefs:"偏好",novel:"口袋小说",memo:"随手记",commute:"实况通勤",music:"听歌练歌",takeout:"外卖",market:"市集"};
  const phoneApps={voice:"语音",presence:"投屏",stickers:"表情包",virtual:"消息",read:"阅读",video:"视频",music:"音乐",takeout:"外卖",market:"市集",notes:"笔记",album:"相册",overview:"今日",me:"设置"};
  // 手机桌面：底部 Dock = 首页 / QQ / 阅读 / 设置；桌面网格只放其余 7 个应用，图标零重复。
  const phoneHomeApps=["voice","stickers","presence","video","music","takeout","market","notes","album","overview"];
  const phoneDockApps=["home","virtual","read","me"];
  const phoneTabs={
    virtual:{virtual:"消息",real:"真实QQ",starpost:"星邮",invite:"邀约",alerts:"通知"},
    read:{novel:"口袋小说",read:"维基探索",openread:"开放网页",shelf:"收藏"},
    video:{video:"B 站",douyin:"抖音"},
    notes:{memo:"随手记",notes:"城市记事本",diary:"观影手记"},
    overview:{commute:"通勤",overview:"今日概览",echo:"心情"}
  };
  const pocketDests={starpost:"post-friends",real:"real-qq",virtual:"pocket-inbox",album:"city-album",notes:"pocket-book",echo:"echo-box",novel:"pocket-novel",memo:"pocket-memo",commute:"pocket-commute",music:"pocket-music",takeout:"pocket-takeout",market:"pocket-market"};
  // 手机上：只显示当前应用的 <details> 并自动展开；空分区整组隐藏，绝不出现空的分类外壳。
  function applyPhonePocket(key){
    if(bay.dataset.device!=="phone")return;
    const dest=pocketDests[key], pocketBox=el("city-pocket");
    for(const item of pocketBox.querySelectorAll(".pocket-group-items > details")){
      const show=!!dest&&item.id===dest&&!item.hidden&&!pocketBox.hidden;
      item.classList.toggle("app-away",!show);
      if(show)item.open=true;
      else if(item.open)item.open=false;
    }
    for(const group of pocketBox.querySelectorAll(".pocket-group")){
      const hasVisible=[...group.querySelectorAll(":scope > .pocket-group-items > details")].some(d=>!d.classList.contains("app-away")&&!d.hidden);
      group.classList.toggle("app-away",!hasVisible);
    }
    el("material-box").classList.toggle("app-away",key!=="overview");
  }
  function appFor(pane){
    return Object.keys(phoneTabs).find(app=>Object.hasOwn(phoneTabs[app],pane))||pane;
  }
  function renderPhoneTabs(pane,screen){
    const bar=el("phone-subtabs"), app=appFor(pane);
    bar.replaceChildren();
    bar.hidden=!screen||!phoneTabs[app];
    if(!screen)return;
    el("phone-title").textContent=phoneApps[app]||names[pane];
    for(const [key,label] of Object.entries(phoneTabs[app]||{})){
      const button=phoneEl("button","",label);
      button.type="button";
      button.dataset.pane=key;
      button.setAttribute("aria-pressed",String(key===pane));
      button.onclick=()=>launch(key);
      bar.append(button);
    }
  }
  function glyph(key){
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    const path=document.createElementNS(svg.namespaceURI,"path");
    for(const [name,value] of Object.entries({"aria-hidden":"true",viewBox:"0 0 24 24",fill:"none",stroke:"currentColor","stroke-width":1.7,"stroke-linejoin":"round","stroke-linecap":"round"}))
      svg.setAttribute(name,value);
    if(key==="music"){path.setAttribute("fill","currentColor");path.setAttribute("stroke","none");}
    path.setAttribute("d",icons[key]);
    svg.append(path);
    return svg;
  }
  function deviceSummary(data){
    const n=data?.film?.used??data?.attempts;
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
       pane==="read"&&!data?.online_access?"网页阅读未授权，可在「设置」中开启。":
       pane==="video"&&!data?.enabled?"请先在「设置」中启用数字生活。":"");
    bay.querySelectorAll("button[data-app]").forEach(b=>{
      const k=b.dataset.app;
      b.setAttribute("aria-pressed",String(k===(bay.dataset.device==="phone"?appFor(pane):pane)));
      b.disabled=k==="pc"&&!data?.pc;
      const state=!data?.enabled?"关":k==="read"&&!data.online_access?"待确认":
        k==="video"&&!data.video_active&&!data.video_queue?"待确认":
        k==="pc"&&!data.pc?.enabled?"关":k==="diary"&&el("diary-mode").value==="off"?"关":
        k==="invite"&&el("invite-mode").value==="off"?"关":"开";
      b.dataset.state=state;
      b.title=(b.closest("#desk-apps")||b.closest("#bay-dock"))&&bay.dataset.device==="phone"?b.textContent+" · "+state:b.textContent;
    });
  }
  // 同席 · 真实游戏。保留控件节点，轮询时只更新牌桌数据。
  const realGame=el("realgame-app");
  const rg=selector=>realGame.querySelector(selector);
  const rgButton=key=>rg('[data-rg="'+key+'"]');
  const kingdomId="kingdom_two_crowns";
  const kingdomSeats=["bottom_hjk","top_wasd","top_arrows"];
  const tactics={pay_coins:"🏗️ 投币建造",patrol_left:"← 巡西",patrol_right:"→ 巡东",retreat:"🏰 回城",drop_coin:"🪙 投一枚",
    sprint_left:"⚡ 西冲",sprint_right:"⚡ 东冲",mount_ability:"✨ 放技能",hold:"⏹ 停步"};
  for(const [command,title] of Object.entries(tactics)){
    const button=document.createElement("button");
    button.type="button";
    button.dataset.rg="kingdom_command";
    button.dataset.command=command;
    button.textContent=title;
    rg(".kg-commands").append(button);
  }
  const taskOrders={task_buy_hammer:"🔨 去买锤",task_buy_bow:"🏹 去买弓",task_recruit:"⛺ 招游民",
    task_collect_coins:"💰 巡逻收钱",task_upgrade_wall:"🧱 修城墙",task_upgrade_camp:"🔥 升营火",
    task_pay_merchant:"🛒 投商人"};
  for(const [command,title] of Object.entries(taskOrders)){
    const button=document.createElement("button");
    button.type="button";
    button.dataset.rg="kingdom_command";
    button.dataset.command=command;
    button.textContent=title;
    rg(".kg-tasks").append(button);
  }

  const rgShell=value=>({live:"实弹",blank:"空弹"})[value]||"未知";
  let rgTimer=null, rgReading=false, rgWriting=false, rgVersion=0, rgTarget=null, rgState=null;

  function rgActionLabel(entry,characters={}){
    const dealer=characters[entry.dealer_cid]||entry.dealer_name||"庄家";
    const player=entry.player_cid&&entry.match_mode!=="human_vs_pet"
      ?(characters[entry.player_cid]||entry.player_name||"挑战者"):"主人";
    const response=entry.speech?" · "+dealer+"回应":"";
    const items={"magnifying glass":"放大镜",beer:"啤酒",handsaw:"手锯",cigarettes:"香烟",
      "expired medicine":"过期药品","burner phone":"手机",inverter:"逆转器",handcuffs:"手铐",adrenaline:"肾上腺素"};
    if(entry.event==="owner_chat")return "主人";
    if(entry.event==="pet_reply")return dealer+" · 回复主人";
    if(entry.event==="result"||entry.result)return dealer+" · "+(entry.result==="win"?"庄家胜":"庄家负");
    if(entry.event==="player_item")return player+"使用"+(items[entry.item]||entry.item)+response;
    if(entry.event==="player_shot"||entry.event==="shot"){
      const fromPlayer=entry.event==="player_shot";
      const target=entry.target==="self"?"自己":(fromPlayer?dealer:player);
      const shot="向"+target+"开枪（"+rgShell(entry.shell)+"）";
      if(fromPlayer)return player+(entry.speech?"":" · ")+shot+response;
      return dealer+" · "+shot;
    }
    const actor=entry.seat==="player"?player:dealer;
    const [verb,item]=(entry.action||"").split(":");
    if(verb==="shoot"){
      const target=item==="self"?"自己":(item==="dealer"?dealer:player);
      return actor+" · 向"+target+"开枪";
    }
    return actor+" · "+(item?(verb==="steal"?"偷取":"使用")+(items[item]||item):"牌桌更新");
  }

  function renderRealGame(state){
    const {catalog,characters,live,stats,mod,takeover}=state;
    const game=catalog.buckshot_roulette;
    const kingdom=state.active_game===kingdomId;
    const locked=kingdom&&state.kingdom.running;
    realGame.classList.toggle("rg-kingdom",kingdom);
    for(const tab of rg(".rg-tabs").children)
      tab.setAttribute("aria-pressed",String(tab.dataset.game===state.active_game));
    for(const [key,normal,coop] of [
      ["human_vs_pet","我 vs 桌宠","主人 P1 + 桌宠 P2"],["pet_vs_pet","双宠互玩围观","双桌宠共建"],
      ["speech_normal","正常游戏模式（一半回复）","安静合作（关键时刻才说）"],
      ["speech_chatty","话痨模式（每步都回）","话痨模式"],
      ["voice","联动语音播报（跟随手机语音 App）","语音播报"]])
      rgButton(key).textContent=kingdom?coop:normal;
    rg(".rg-chat-title").textContent=kingdom?"王国对局聊天":"对局聊天";
    rgInput.placeholder=kingdom?"向下屏君主发指令，回车发送…":"对牌桌上的她说句话，回车发送…";
    rg(".rg-player-label").textContent=kingdom?"上屏 P1":"挑战者 P1";
    rgButton("human_vs_pet").disabled=rgButton("pet_vs_pet").disabled=locked;
    const label=(tag,text)=>Object.assign(document.createElement(tag),{textContent:text});
    rg(".rg-mode").textContent=takeover?"接管中":"原版 AI";
    realGame.classList.toggle("rg-active",takeover);
    realGame.querySelectorAll(".rg-game").forEach((card,i)=>{
      const info=i?catalog.kingdom_two_crowns:game;
      card.querySelector("b").textContent=info.name;
      card.querySelector("small").textContent=i?"Kingdom Two Crowns":"Buckshot Roulette";
      const path=card.querySelector(".rg-path");
      path.textContent=(info.installed?"已安装 · ":"未探测到 · ")+info.exe;
      path.title=path.textContent;
      path.classList.toggle("rg-found",info.installed);
    });
    rg(".rg-mod").textContent=(mod.installed?"已挂载":"未挂载")+" · 原版 EXE 零改动";
    const pets=Object.entries(characters);
    const duel=state.match_mode==="pet_vs_pet";
    rg(".rg-duel").textContent=(duel?state.player_name:"主人")+(kingdom?" + ":" vs ")+state.dealer_name;
    rg(".rg-challenger").hidden=!duel;
    rg(".rg-dealer").textContent=kingdom?"下屏 P2":duel?"庄家 P2":"庄家席位";
    rgButton("toggle_takeover").textContent=duel?"桌宠接管双方":"桌宠接管庄家";
    for(const mode of ["human_vs_pet","pet_vs_pet"])
      rgButton(mode).setAttribute("aria-pressed",String(mode===state.match_mode));
    for(const mode of ["normal","chatty"])
      rgButton("speech_"+mode).setAttribute("aria-pressed",String(mode===(state.speech_mode||"normal")));
    for(const [seats,field] of [[rg(".rg-players"),"player_cid"],[rg(".rg-seats"),"dealer_cid"]]){
      if(seats.dataset.pets!==JSON.stringify(pets)){
        seats.replaceChildren(...pets.map(([cid,name])=>{
          const button=label("button",name);
          button.type="button";
          button.dataset.rg=field;
          button.dataset.cid=cid;
          return button;
        }));
        seats.dataset.pets=JSON.stringify(pets);
      }
      seats.setAttribute("aria-label",field==="player_cid"?rg(".rg-player-label").textContent:rg(".rg-dealer").textContent);
      for(const button of seats.children){
        button.disabled=locked;
        button.setAttribute("aria-pressed",String(button.dataset.cid===state[field]));
      }
    }
    rgButton("toggle_takeover").setAttribute("aria-checked",String(takeover));
    rgButton("bubble").setAttribute("aria-checked",String(state.bubble_enabled));
    rgButton("voice").setAttribute("aria-checked",String(state.voice_enabled===true));
    if(kingdom){
      renderKingdom(state,label);
      rg(".rg-content").hidden=false;
      return;
    }
    const bot=state.dealer_cid==="dafeiyu"?"feiyu":state.dealer_cid;
    const online=state.coopanion_online?.[bot]===true;
    rg(".rg-online").textContent=state.dealer_name+" · Coopanion "+(online?"在线":"离线");
    rg(".rg-online").classList.toggle("rg-found",online);
    rgButton("overlay").textContent=(state.overlay_running?"关闭":"打开")+" Skydive 悬浮条";
    rgButton("mod").textContent=(mod.installed?"卸载":"安装")+"无损补丁";
    rgButton("mod").disabled=!game.installed&&!mod.installed;
    rgButton("launch_game").disabled=!game.installed||!!state.auto_session_active;
    rgButton("idle_autoplay").setAttribute("aria-checked",String(state.idle_autoplay===true));
    rgButton("launch_auto_match").disabled=!game.ready||!!state.auto_session_active||!!state.game_running;
    rg(".rg-auto-status").textContent=state.auto_session_active
      ?"自动单局互玩进行中 · 完局后自动关闭游戏（ESC 接管并取消关闭）"
      :state.idle_autoplay
        ?`空闲 ${state.idle_minutes} 分钟后自动拉起双宠互玩 1 局并关闭（冷却 ${state.idle_cooldown_minutes} 分钟）`
        :"手动启动时自动打开悬浮条 · 接管时自测计入回合数";
    const inMatch=live.in_match===true;
    rg(".rg-shell").textContent=inMatch?"已知弹种 · "+rgShell(live.known_shell):"等待开局";
    rg(".rg-board").replaceChildren(...[[duel?"挑战者 HP":"玩家 HP",live.health_player],["庄家 HP",live.health_dealer],
      ["剩余实弹",live.live_count],["剩余空弹",live.blank_count]].map(([name,value])=>{
        const cell=label("span",name);
        cell.append(label("b",inMatch?(value??"—"):"—"));
        return cell;
      }));
    const log=rg(".rg-log"), scroll=log.scrollTop;
    const rows=live.recent_log.slice().reverse().map(entry=>{
      const row=document.createElement("div");
      const owner=entry.event==="owner_chat";
      if(owner)row.className="rg-owner";
      row.append(label("b",rgActionLabel(entry,characters)));
      if(entry.thought)row.append(label("small",entry.thought));
      if(entry.speech)row.append(label("span",entry.speech));
      return row;
    });
    log.replaceChildren(...(rows.length?rows:[label("small","等待首个回合，也可以先模拟一局。")]));
    log.scrollTop=scroll;
    rgButton("clear_log").disabled=!rows.length;
    const history=rg(".rg-history"), offset=history.scrollTop;
    const matches=(state.match_history||[]).slice(-8).reverse().map(match=>{
      const row=document.createElement("div");
      const time=new Date(match.ts*1000).toLocaleString("zh-CN");
      const dealer=characters[match.dealer_cid]||"庄家";
      const won=match.result==="win";
      const title=match.match_mode==="pet_vs_pet"
        ?"双宠对决胜者 · "+(won?dealer:characters[match.player_cid])
        :(won?"桌宠赢 · ":"主人赢 · 对阵 ")+dealer;
      row.append(label("b",title),
        label("small",time+" · 接管 "+match.turns+" 回合"),label("span",match.summary));
      return row;
    });
    history.replaceChildren(...(matches.length?matches:[label("small","一起玩完一局后，回忆会留在这里。")]));
    history.scrollTop=offset;
    rg(".rg-owner-wins").textContent="主人胜 "+state.player_wins+" 局";
    rg(".rg-stats").replaceChildren(...pets.map(([cid,name])=>{
      const {takeover_turns,wins,losses}=stats[cid];
      const cell=label("span",name);
      cell.append(label("b",[wins,losses,takeover_turns].join(" / ")));
      return cell;
    }));
    rg(".rg-content").hidden=false;
  }

  function renderKingdom(state,label){
    const k=state.kingdom, {vision:v={},position:p={},save={},running,reason}=k;
    const sky=v.black?"黑帧":v.paused?"暂停":({day:"白天",dusk:"黄昏",night:"黑夜",blood_moon:"血月"})[v.sky]||"待采集";
    const control=running?"运行中":reason==="stopped"?"已急停":"待机";
    rg(".rg-mode").textContent=control;
    realGame.classList.toggle("rg-active",running);
    const seatId=k.pet_seat||"bottom_hjk";
    const isTop=k.screen?k.screen==="top":seatId.startsWith("top_");
    const screenName=isTop?"上屏":"下屏";
    const statuses=["窗口 · "+(k.window?.foreground?"前景":k.window_online?"在线":"未启动"),
      "地图 · "+(save.mtime!=null?"已读取":k.save?"未发现":"待探测"),
      screenName+" · "+(running&&reason!=="focus"?sky:"待采集"),"接管 · "+control];
    Array.from(rg(".kg-status").children).forEach((node,i)=>node.textContent=statuses[i]);
    rg(".kg-reason").textContent=k.error||({starting:"正在连接",focus:"等待游戏回到前景，已松键",manual:"手动操作中",
      disabled:"已禁用真实输入",black:"黑帧，已松键",paused:"游戏暂停，已松键"})[reason]||"";
    rgButton("kingdom_start").hidden=running;
    rgButton("kingdom_start").disabled=!!state.auto_session_active;
    rgButton("kingdom_stop").hidden=!running;
    rgButton("kingdom_launch").disabled=k.window_online;
    for(const button of rg(".kg-commands").children)button.disabled=!running;
    const located=running&&Number.isFinite(p.x)&&Number.isFinite(p.uncertainty);
    const position=located?"≈ "+p.x.toFixed(1)+"（±"+p.uncertainty.toFixed(1)+"）":"待定位";
    const confidence=!located?"未知":p.uncertainty>=10?"低":p.uncertainty>=5?"中":"高";
    const visible=running&&!reason&&typeof v.has_coins==="boolean";
    const saveCoins=isTop?save.p1?.coins:save.p2?.coins;
    const coins=visible?(v.has_coins?"有金币":"未见金币"):saveCoins!=null?"存档 "+saveCoins+" 枚":"未知";
    const toggle=rgButton("kingdom_config");
    toggle.textContent=k.autonomous?"自主看屏共玩":"仅听指挥";
    toggle.setAttribute("aria-pressed",String(k.autonomous));
    const seatBtn=rgButton("kingdom_seat");
    if(seatBtn){
      const layout=seatId.endsWith("_hjk")?"H/K/J":seatId.endsWith("_arrows")?"方向键":"WASD";
      const ownerKeys=seatId.endsWith("_hjk")?"WASD/方向键":"H/K/J";
      seatBtn.textContent="桌宠："+screenName+"·"+layout+"（你用"+ownerKeys+"）";
      seatBtn.disabled=running;
    }
    const [world,seat,intent]=rg(".kg-world").children;
    const {ledger={},budget_left:budget,avoid=[],recent_events:events=[]}=k;
    const badge=rg(".kg-badge");
    const status=!running?"idle":k.stalled?"stalled":reason||k.holding?"paused":k.goal_completed?"done":k.goal?"active":"idle";
    badge.dataset.state=status;
    badge.textContent=({idle:"待命",active:"执行中",done:"达成",stalled:"卡滞 · 请接管",paused:"已暂停"})[status];
    rg(".kg-goal").textContent=k.goal||"等待任务";
    rg(".kg-avoid").textContent=avoid.length?"禁买 · "+avoid.join("、"):"";
    rg(".kg-budget").textContent=budget&&k.goal
      ? `剩余 ${budget.steps} 步 · ${Math.ceil(budget.sec)} 秒 · 可花 ${budget.spend} 次`+(k.reserved_spend?` · 冻结 ${k.reserved_spend} 次`:"")
      : "预算待分配";
    const failures={TARGET_NOT_VISIBLE:"未见目标",NO_PROGRESS:"无进展",BLOCKED:"动作受阻",
      BUDGET_EXCEEDED:"预算耗尽",MODEL_UNAVAILABLE:"模型不可用",UNCERTAIN:"证据不足"};
    const explain=code=>failures[code]||code||"原因未知";
    rg(".kg-failure").textContent=k.last_fail_reason?"上次失败 · "+explain(k.last_fail_reason):"";
    rg(".kg-thought").textContent="大脑思考 · "+(k.thought||"等待开局");
    rg(".kg-observation").textContent="视野观察 · "+(k.observation||"等待观察");
    rg(".kg-routes").textContent=`大脑 ${k.last_brain_role||"—"} · 手 ${k.last_hand_role||"—"}`;
    rg(".kg-counts").textContent=`账本 · 弓 ${ledger.bows||0} / 锤 ${ledger.hammers||0} / 墙 ${ledger.walls||0} / 招 ${ledger.recruits||0} / 币 ${ledger.coins_runs||0} / 失败 ${ledger.failed||0}`;
    const actions={walk_left:"左移",walk_right:"右移",sprint_left:"左冲",sprint_right:"右冲",wait:"等待",hold:"停步",
      pay_coins:"投币",drop_coin:"丢币",mount_ability:"坐骑技能",decision:"决策"};
    const rowsRecent=events.slice(-3).reverse().map(({seq,action,result})=>{
      const outcome=result.status==="confirmed"?"已确认":"失败 · "+explain(result.reason);
      const row=label("li",`#${seq} · ${action.goal||action.focus||"指令"} · ${actions[action.name]||action.name} · ${outcome}`);
      row.dataset.status=result.status;
      return row;
    });
    rg(".kg-events").replaceChildren(...(rowsRecent.length?rowsRecent:[label("li","暂无行动")]));
    world.textContent=`岛屿 ${save.land??"—"} · 第 ${save.day??"—"} 天（存档） · ${running&&reason!=="focus"?sky:"待采集"}`;
    seat.textContent=`${screenName}位置 ${position} · 置信度 ${confidence}`;
    intent.textContent="钱袋 "+coins+" · 意图 "+(running?(tactics[k.intent]||"观察中"):"待机");
    const log=rg(".rg-log"), scroll=log.scrollTop;
    const rows=k.chat.slice().reverse().map(entry=>{
      const row=document.createElement("div"), owner=entry.role==="owner";
      if(owner)row.className="rg-owner";
      row.append(label("b",owner?"主人":state.characters[entry.character_id]||"桌宠"),label("span",entry.text));
      return row;
    });
    log.replaceChildren(...(rows.length?rows:[label("small","接管后可以说「巡西」「回城」或「停步」。")]));
    log.scrollTop=scroll;
    rgButton("clear_log").disabled=!rows.length;
  }

  async function loadRealGame(force=false){
    if(!rgTimer||rgReading||rgWriting)return;
    const version=rgVersion, target=window.cityLifeV2Target();
    rgReading=true;
    try{
      const state=await window.cityLifeV2Fetch("/api/v2/real-game/state",{target});
      if(version!==rgVersion)return;
      if(target.serverId!==state.server_id)throw new Error("服务实例已切换，请重新连接");
      if(force||rgTarget!==target||JSON.stringify(state)!==JSON.stringify(rgState))renderRealGame(state);
      if (!rgSpeech || rgTarget !== target || rgState?.active_game!==state.active_game) {
        rgSpeech?.dispose();
        rgInput.value = "";
        rgSpeech = window.cityLifeSpeechPanel(rgVoice, "real_game", {input:rgInput, refreshGame:()=>loadRealGame(true)});
      }
      rgState=state;
      rgTarget=target;
      rg(".rg-notice").textContent="";
    }catch(error){
      if(version!==rgVersion)return;
      rgTarget=null;
      rg(".rg-content").hidden=true;
      rg(".rg-mode").textContent="未连接";
      realGame.classList.remove("rg-active");
      rg(".rg-notice").textContent=error.message;
    }finally{
      if(version===rgVersion)rgReading=false;
    }
  }

  const rgInput=rg(".rg-chat-input");
  const rgVoice=document.createElement("div");
  rgVoice.className="rg-voice";
  rgInput.parentElement.before(rgVoice);
  let rgSpeech;
  rgInput.addEventListener("keydown",event=>{
    if(event.key!=="Enter"||event.isComposing||event.keyCode===229)return;
    event.preventDefault();
    if(!event.repeat)rgButton("owner_chat").click();
  });
  realGame.addEventListener("click",async event=>{
    const button=event.target.closest("button[data-rg]");
    if(!button||button.disabled||rgWriting||!rgTimer)return;
    const key=button.dataset.rg, target=window.cityLifeV2Target();
    if(key==="refresh"||!rgTarget||target!==rgTarget)return loadRealGame(true);
    const state=rgState, game_id=state.active_game;
    if(key==="select_game"&&button.dataset.game===game_id)return;
    const chat=key==="owner_chat", draft=rgInput.value;
    if(chat&&(!draft.trim()||Array.from(draft.trim()).length>200))return showToast("请输入 1–200 字聊天内容");
    const payload={
      select_game:{action:key,game_id:button.dataset.game},
      kingdom_config:{action:key,autonomous:!state.kingdom.autonomous},
      kingdom_seat:{action:"kingdom_config",kingdom_seat:kingdomSeats[(kingdomSeats.indexOf(state.kingdom.pet_seat||"bottom_hjk")+1)%kingdomSeats.length]},
      kingdom_command:{action:key,command:button.dataset.command},
      clear_log:{action:game_id===kingdomId?"kingdom_clear_chat":"clear_log"},
      speech_normal:{action:"configure",speech_mode:"normal"},
      speech_chatty:{action:"configure",speech_mode:"chatty"},
      human_vs_pet:{action:"configure",match_mode:key},
      pet_vs_pet:{action:"configure",match_mode:key},
      player_cid:{action:"configure",player_cid:button.dataset.cid},
      dealer_cid:{action:"configure",dealer_cid:button.dataset.cid},
      owner_chat:{action:key,game_id,text:draft.trim(),source:rgSpeech?.draftId ? "voice" : "text"},
      bubble:{action:"configure",bubble_enabled:!state.bubble_enabled},
      idle_autoplay:{action:"configure",idle_autoplay:!state.idle_autoplay},
      launch_auto_match:{action:key,game_id,open_overlay:true},
      voice:{action:"configure",voice_enabled:!state.voice_enabled},
      toggle_takeover:{action:"toggle_takeover",value:!state.takeover},
      launch_game:{action:"launch_game",game_id,open_overlay:true},
      mod:{action:state.mod.installed?"uninstall_mod":"install_mod",game_id},
      overlay:{action:state.overlay_running?"stop_overlay":"open_overlay"}
    }[key]||{action:key};
    if(state.match_mode==="pet_vs_pet"){
      if(key==="player_cid"&&payload.player_cid===state.dealer_cid)payload.dealer_cid=state.player_cid;
      if(key==="dealer_cid"&&payload.dealer_cid===state.player_cid)payload.player_cid=state.dealer_cid;
    }
    if(chat){
      button.disabled=true;
      button.textContent="回复中…";
      try{
        await window.cityLifeV2Fetch("/api/v2/real-game/action",{target,method:"POST",body:JSON.stringify(payload)});
        if(rgTarget===target&&rgState.active_game===game_id&&rgInput.value===draft){
          rgInput.value="";
          rgSpeech?.sent();
        }
      }catch(error){
        showToast(error.message);
      }finally{
        button.disabled=false;
        button.textContent="发送";
        loadRealGame(true);
      }
      return;
    }
    const version=++rgVersion;
    rgReading=false;
    rgWriting=true;
    realGame.setAttribute("aria-busy","true");
    rg(".rg-notice").textContent="正在处理…";
    try{
      const result=await window.cityLifeV2Fetch("/api/v2/real-game/action",{target,method:"POST",body:JSON.stringify(payload)});
      if(version===rgVersion&&key==="simulate_turn")showToast(result.mode==="vanilla"?"原版 AI 模式，桌宠未接管":"自测完成 · "+rgActionLabel(result));
    }catch(error){
      if(version===rgVersion)showToast(error.message);
    }finally{
      rgWriting=false;
      realGame.removeAttribute("aria-busy");
      loadRealGame(true);
    }
  });

  function syncRealGame(){
    const open=bay.dataset.device==="pc"&&bay.dataset.window==="realgame"&&!el("tab-digital").hidden&&!document.hidden;
    if(open===!!rgTimer)return;
    if(open){
      rgTimer=setInterval(loadRealGame,2500);
      loadRealGame(true);
    }else{
      clearInterval(rgTimer);
      rgSpeech?.dispose();
      rgSpeech=null;
      rgTimer=null;
      rgVersion++;
      rgReading=false;
      rgTarget=rgState=null;
      rg(".rg-content").hidden=true;
      rg(".rg-mode").textContent="连接中";
      rg(".rg-notice").textContent="";
    }
  }
  const rgObserver=new MutationObserver(syncRealGame);
  rgObserver.observe(bay,{attributes:true,attributeFilter:["data-window","data-device"]});
  rgObserver.observe(el("tab-digital"),{attributes:true,attributeFilter:["hidden"]});
  document.addEventListener("visibilitychange",syncRealGame);

  const desktopWindows={work:"shift-card",column:"column-card",trip:"trip-desk",games:"game-area",stocks:"pc-stocks-box",files:"material-box",tavern:"tavern-app",trpg:"trpg-app",draw:"draw-app",creator:"creator-app",realgame:"realgame-app"};
  const shortcuts=el("desktop-shortcuts");
  for(const b of shortcuts.children){
    const k=b.dataset.window;
    b.prepend(glyph(({work:"pc",column:"notes",trip:"starpost",games:"library",stocks:"overview",files:"album",tavern:"tavern",trpg:"trpg",draw:"draw",creator:"creator",realgame:"library"})[k]));
    b.onclick=()=>{
      const dest=el(desktopWindows[k]);
      if(dest.hidden)return showToast("此功能暂不可用，请检查设备权限");
      openPane("library");
      bay.dataset.window=k;
      if(dest.tagName==="DETAILS")dest.open=true;
      if(k==="games"){loadPcStore(true);loadPcLobby(true);}
      if(k==="stocks")loadPcStocks(true);
    if(k==="draw") window.cityLifeDraw?.open({character:()=>selectedId, toast:showToast});
      if(k==="creator") window.cityLifeCreator?.open({character:()=>selectedId});
      if(k==="tavern" || k==="trpg") (k==="trpg" ? window.cityLifeTrpg : window.cityLifeTavern).open({
        fetchJson, postJson, url:path=>endpoint(activeBase,path),
        connection:()=>JSON.stringify([connectionVersion,activeBase]), character:()=>selectedId
      });
      el("desktop-close").hidden=false;
      el("desktop-caption").textContent=b.textContent;
      syncMacChrome();
      el("desktop-close").focus({preventScroll:true});
    };
  }
  // macOS 桌面外壳：根据当前窗口/面板同步菜单栏应用名、窗口标题、左下角最小化托盘与持久化放大状态
  const macTitles={work:"办公",column:"城市微专栏",trip:"旅行计划",games:"游戏库",stocks:"星市证券",files:"素材收藏",tavern:"迷你酒馆",trpg:"跑团桌",draw:"灵感画室",creator:"创作工坊",realgame:"同席 · 真实游戏",prefs:"系统设置",history:"最近战绩",room:"家庭放映室",invite:"伙伴邀约",diary:"观影手记"};
  const macIconMap={work:"pc",column:"notes",trip:"starpost",games:"library",stocks:"overview",files:"album",tavern:"tavern",trpg:"trpg",draw:"draw",creator:"creator",realgame:"library",prefs:"prefs",history:"history",room:"room",invite:"invite",diary:"diary"};
  let macZoomPref=false;
  try{macZoomPref=localStorage.getItem("citylife_mac_zoom")==="wide";}catch{}
  let macMinimized=[];
  function renderMacMinTray(){
    const tray=el("mac-min-tray");
    if(!tray)return;
    const pc=bay.dataset.device==="pc";
    tray.replaceChildren();
    tray.hidden=!pc||!macMinimized.length;
    if(tray.hidden)return;
    for(const item of macMinimized){
      const wrap=document.createElement("div");
      wrap.className="mac-min-pill";
      wrap.dataset.minId=item.id;
      const openBtn=document.createElement("button");
      openBtn.type="button";
      openBtn.className="mac-min-restore";
      openBtn.title="恢复 "+item.title;
      openBtn.append(glyph(macIconMap[item.key]||"pc"));
      const label=document.createElement("span");
      label.textContent=item.title;
      openBtn.append(label);
      openBtn.onclick=()=>{
        macMinimized=macMinimized.filter(x=>x.id!==item.id);
        renderMacMinTray();
        if(item.kind==="window"){
          shortcuts.querySelector('[data-window="'+item.key+'"]')?.click();
        }else{
          openPane(item.key);
        }
      };
      const killBtn=document.createElement("button");
      killBtn.type="button";
      killBtn.className="mac-min-kill";
      killBtn.textContent="×";
      killBtn.title="关闭 "+item.title;
      killBtn.setAttribute("aria-label","关闭 "+item.title);
      killBtn.onclick=(e)=>{
        e.stopPropagation();
        macMinimized=macMinimized.filter(x=>x.id!==item.id);
        renderMacMinTray();
      };
      wrap.append(openBtn,killBtn);
      tray.append(wrap);
    }
  }
  function syncMacChrome(){
    const pc=bay.dataset.device==="pc";
    const win=pc?(bay.dataset.window||""):"";
    const pane=pc?(bay.dataset.pane||""):"";
    const title=win?(macTitles[win]||""):(pc?(macTitles[pane]||""):"");
    const open=pc&&!!title;
    if(open){
      const activeId=win?("window:"+win):("pane:"+pane);
      if(macMinimized.some(x=>x.id===activeId)){
        macMinimized=macMinimized.filter(x=>x.id!==activeId);
      }
    }
    if(pc)bay.dataset.macOpen=open?"1":"0";
    else delete bay.dataset.macOpen;
    if(open){
      if(macZoomPref)bay.dataset.macZoom="wide";
      else delete bay.dataset.macZoom;
    }else delete bay.dataset.macZoom;
    el("mac-app-name").textContent=title||"访达";
    if(pc){
      el("desktop-caption").textContent=title;
      el("desktop-close").hidden=!open;
      el("mac-zoom").setAttribute("aria-pressed",String(macZoomPref));
      el("mac-zoom").title=macZoomPref?"恢复标准窗口大小":"放大窗口（记住偏好）";
    }
    renderMacMinTray();
  }
  function closeMacWindow(){
    const prev=bay.dataset.window;
    const pane=bay.dataset.pane;
    const activeId=prev?("window:"+prev):("pane:"+pane);
    macMinimized=macMinimized.filter(x=>x.id!==activeId);
    openPane("library");
    if(prev)shortcuts.querySelector('[data-window="'+prev+'"]')?.focus({preventScroll:true});
  }
  function minimizeMacWindow(){
    if(bay.dataset.device!=="pc"||bay.dataset.macOpen!=="1")return;
    const win=bay.dataset.window||"";
    const pane=bay.dataset.pane||"";
    const kind=win?"window":"pane";
    const key=win||pane;
    const title=macTitles[key];
    if(!key||!title)return;
    const id=kind+":"+key;
    macMinimized=[...macMinimized.filter(x=>x.id!==id),{id,kind,key,title}].slice(-4);
    openPane("library");
    renderMacMinTray();
  }
  el("desktop-close").onclick=closeMacWindow;
  el("mac-min").onclick=minimizeMacWindow;
  el("mac-zoom").onclick=()=>{
    if(bay.dataset.device!=="pc"||bay.dataset.macOpen!=="1")return;
    macZoomPref=!macZoomPref;
    try{localStorage.setItem("citylife_mac_zoom",macZoomPref?"wide":"normal");}catch{}
    if(macZoomPref)bay.dataset.macZoom="wide";
    else delete bay.dataset.macZoom;
    el("mac-zoom").setAttribute("aria-pressed",String(macZoomPref));
    el("mac-zoom").title=macZoomPref?"恢复标准窗口大小":"放大窗口（记住偏好）";
  };
  el("mac-window-menu").onclick=()=>{
    if(bay.dataset.device!=="pc")return;
    if(bay.dataset.macOpen==="1")closeMacWindow();
    else shortcuts.querySelector("button:not(:disabled)")?.focus({preventScroll:true});
  };
  el("mac-wallpaper-quick").onclick=()=>{
    if(bay.dataset.device!=="pc")showDevice(true);
    openPane("prefs");
    requestAnimationFrame(()=>{
      const desk=el("pc-desk"), box=el("pc-wallpaper-box");
      if(desk)desk.scrollTop=0;
      box?.scrollIntoView({block:"start",behavior:"smooth"});
      el("desk-theme")?.focus({preventScroll:true});
    });
  };
  window.cityStickerPhone = {cid:()=>selectedId, home:()=>openPane("home"), sync:()=>syncPhone()};
  function openPane(key){
    if(key==="stickers") window.CityLifeStickers?.refresh();
    bay.dataset.window="";
    el("desktop-close").hidden=true;
    el("desktop-caption").textContent="";
    const phone=bay.dataset.device==="phone";
    const screen=phone && key!=="home";
    const dest=pocketDests[key];
    const view=phone && (dest||key==="overview")?"home":key;
    closeExternalViews();
    el("phone-nav").hidden=!screen;
    renderPhoneTabs(key,screen);
    if(screen&&key==="douyin")loadDouyin();
    else stopDouyinPoll();
    if(phone){
      const notices=el("notice-center");
      notices.open=key==="alerts";
      if(key!=="virtual")qqState.open=null;
      applyPhonePocket(key);
      if(key==="virtual")renderQQShell(phoneData);
      else bay.dataset.qqThread="";
      if(key==="real") void refreshQQ();
    }else el("material-box").classList.remove("app-away");
    if(key!=="overview")closeMaterials();
    pages[bay.dataset.device]=bay.dataset.pane=key;
    if(bay.dataset.device==="tv")window.cityLifeTv?.syncPane(key);
    bay.querySelectorAll("[data-view]").forEach(n=>n.classList.toggle("bay-away",!n.dataset.view.split(" ").includes(view)));
    if (phone && key === "voice") window.CityLifeVoiceApp?.refresh();
    else window.CityLifeVoiceApp?.stop();
    if (key === "presence") window.CityLifePresence?.refresh();
    if (key === "openread") window.CityLifeOpenReader?.refresh();
    if(key==="library")tripBox.open=false;
    if(key==="video"){
      if(el("video-trial").open)biliMode("read");
      else el("video-trial").open=true;
    }
    if(key==="shelf")el("life-shelf").open=true;
    el("bay-body").scrollTop=0;
    updateDesk();
    syncMacChrome();
  }
  el("phone-back").onclick=()=>openPane("home");
  function launch(key){
    if(key==="tv"||key==="pc")return showDevice(key==="pc",key==="tv");
    if(key==="virtual"&&bay.dataset.device==="phone"&&bay.dataset.pane==="virtual"&&qqState.open){closeQQThread();return;}
    const data=phoneData;
    if(data&&!phoneBusy&&bay.dataset.device==="phone"&&
      ((!data.enabled&&["read","video","invite","diary"].includes(key))||(key==="read"&&!data.online_access))){
      const web=data.enabled;
      pendingAccess={key,web,cid:selectedId,version:phoneVersion};
      el("permit-title").textContent=web?"允许真实网页阅读？":"启用数字生活？";
      el("permit-info").textContent=web?"空闲时会访问公开站点，站点可见网络出口。兴趣探索只向中文维基发送预设主题词。使用预设档位时与视频共用额度，网页每天最多两次。":"仅为当前伙伴开启数字生活。网页阅读和视频需要另行授权。";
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
  const stickerLauncher = document.querySelector('#desk-apps [data-open-view="stickers"]');
  function menu(id,keys){
    const nav=el(id);
    nav.replaceChildren();
    nav.hidden=!keys.length;
    for(const k of keys){
      const b=k==="stickers"?stickerLauncher:document.createElement("button");
      b.type="button";b.dataset.app=k;
      const symbol=document.createElement("i");
      symbol.append(glyph(k));
      const phone=bay.dataset.device==="phone";
      b.textContent=phone&&phoneApps[k]||names[k];
      b.prepend(symbol);
      b.onclick=()=>launch(phone&&phoneTabs[k]?Object.keys(phoneTabs[k])[0]:k);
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
      apply.onclick=async ()=>{
        if(apply.disabled || !await window.cityLifeConfirm("替换当前角色的累计战绩和偏好？仅保留最近一次导入前的备份。"))return;
        apply.disabled=true;
        send("pc_import",{before,data});
      };
    }catch{preview.textContent="内容无法识别，请重新粘贴。";}
  }
  undo.onclick=async ()=>{
    if(!undo.disabled && await window.cityLifeConfirm("恢复当前角色上次导入前的战绩和偏好？")){
      undo.disabled=true;
      send("pc_undo",{before});
    }
  };
  box.oninput=check;
  check();
}
  function resetDevices(){
    portfolioRequest++;
    library.open=false;
    el("portfolio-items").replaceChildren();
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
    closeMaterials();
    if(device!=="phone")closeExternalViews();
    const notice=el("notice-center");
    notice.open=false;
    if(device==="phone"){
      el("bay-body").prepend(notice);
      if(bay.dataset.device!=="phone")pages.phone="home";
    }else document.querySelector(".device-toolbar").append(notice);
    bay.dataset.device=device;
    if(device!=="phone")bay.dataset.qqThread="";
    setupMaterials(phoneData);
    for(const key of Object.keys(pages))el("show-"+key).setAttribute("aria-pressed",String(device===key));
    el("phone-scene").hidden=pc||tv;
    el("pc-desk").hidden=!pc;
    const smartTv=tv && !!window.cityLifeTv;
    el("device-home").hidden=pc||smartTv;
    el("bay-body").hidden=el("bay-dock").hidden=smartTv;
    el("tv-shell").hidden=!tv;
    el("bay-brand").textContent=tv?"客厅影院":"";
    menu("desk-apps",tv?["room","invite","diary"]:pc?[]:phoneHomeApps);
    menu("bay-dock",pc?["library","history","prefs","room","invite","diary"]:tv?[]:phoneDockApps);
    renderNotice(phoneData);
    renderInvites(phoneData);
    window.cityLifeTv?.onDeviceChange(tv, {cid:selectedId, target:window.cityLifeV2Target(),
      companions:stateData?.companions || [], openPane});
    if(!smartTv)openPane(pages[device]);
    el("bay-body").scrollTop=offsets[device]||0;
  }
  for(const key of Object.keys(pages)){
    const b=el("show-"+key);
    b.prepend(glyph(key));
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

  el("column-on").onchange=e=>syncPhone(e.target.checked?"column_on":"column_off");
  el("writing-mode").onchange=async e=>{
    const on=e.target.checked;
    if (on && !await window.cityLifeConfirm("仅为当前伙伴开启 AI 创作？每天最多额外请求一次自主娱乐模型。会发送性格与兴趣标签、灵感类别、混音参数、待改原稿或上次学到的方法。不上传照片、聊天和笔记。已发出的请求不能撤回。")) {
      e.target.checked=false;
      return;
    }
    syncPhone(on?"writing_on":"writing_off",on?phoneData.writing.scope:null);
  };
  el("column-clear").onclick=async ()=>{if(await window.cityLifeConfirm("清除当前伙伴的草稿、全部作品集、创作偏好和学到的方法，并关闭 AI 创作和作品交流（已分享的消息仍保留）？此操作无法撤销。"))syncPhone("column_reset");};
  el("desk-theme").onchange=e=>{
    if(["forest","dusk","sea"].includes(e.target.value))bay.dataset.pcTheme=e.target.value;
    syncPhone("desk_theme",e.target.value);
  };
  el("desk-mix").onchange=e=>syncPhone(e.target.checked?"mix_on":"mix_off");
  el("desk-clear").onclick=async ()=>{if(await window.cityLifeConfirm("停止当前混音并清除这位伙伴的草稿？"))syncPhone("mix_reset");};
  el("pc-power").onchange = e => syncPhone(e.target.checked ? "pc_on":"pc_off");
  el("pc-link").onchange = e => syncPhone(e.target.checked ? "pc_link":"pc_unlink");
  el("pc-fav").onchange = e => syncPhone("pc_auto",e.target.value);
  el("pc-cancel").onclick = () => syncPhone("pc_cancel");
  el("pc-stop").onclick = () => syncPhone("stop");
  el("pc-reset").onclick = async () => {
    if (await window.cityLifeConfirm("结束本局并清除当前伙伴的全部游戏进度、偏好、预约和战绩？手机收藏会保留。")) syncPhone("pc_reset");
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
    choice.onchange=async ()=>{
      const value=choice.value;
      choice.value=info.cinema;
      if(value!=="off" && card?.status==="screening")return;
      if(value!=="off" && !await window.cityLifeConfirm("允许这位伙伴在所选设备自主邀请和赴约？每场会播放一次公开视频并占用一次额度。若全员开启模型接话，还会发送短字幕及上句评论给各自模型。"))return;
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
    const launch=button("发起放映",async ()=>{
      const guests=[...room.querySelectorAll("input:checked")].map(x=>x.value);
      if(guests.length<2||guests.length>3)return;
      if(await window.cityLifeConfirm("邀请 "+guests.length+" 位伙伴在"+(tv?"客厅电视":"自己的卧室电脑")+"同屏试播 "+key+"？全员同意后各用一次额度。"))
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
    mode.onchange=async ()=>{
      const next=mode.value;
      mode.value=current;
      if(next==="off" && !await window.cityLifeConfirm("关闭并清除此角色的本地观影手记？已送达情绪中枢的记录和原邀约卡不受影响。"))return;
      if(next==="link" && !await window.cityLifeConfirm("允许此角色将明确的个人感受作为低档事件发给本机情绪中枢？管理员私聊问起时，聊天模型可参考同伴、分集、时长、主题和本人的情绪标签。不会从手记转发原台词或字幕。"))return;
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
        accepted:"等待双方在线、空闲且有额度，按双方较短上限静音试播",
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
    const send=async ()=>{
      if(game.value!=="screen") return syncPhone("invite_send",{to:peer.value,game:game.value});
      const key=data.video_record.key;
      if(await window.cityLifeConfirm("邀请对方共同静音试播 "+key+"？对方同意后，24 小时内双方空闲时联网一次，各用一次额度。不会调用观后感模型。"))
        syncPhone("invite_send",{to:peer.value,game:"video",screen:true,key});
    };
    button("发出邀请",send);
  }

  let tripRequest=0, tripKey="";
  const tripBox=el("trip-desk");
  tripBox.ontoggle=()=>{if(tripBox.open) loadTrips();else tripRequest++;};
  el("trip-refresh").onclick=()=>loadTrips();
  el("trip-on").onchange=e=>syncPhone(e.target.checked?"trip_desk_on":"trip_desk_off");
  el("trip-clear").onclick=async ()=>{if(await window.cityLifeConfirm("清除这位伙伴的目的地对比记录？不影响旅行金和正式行程。"))syncPhone("trip_desk_clear");};

  async function loadTrips(){
    const n=++tripRequest, cid=selectedId, target=window.cityLifeV2Target();
    const cards=el("trip-cards"), budget=el("trip-budget"), advice=el("trip-advice");
    const current=()=>n===tripRequest && cid===selectedId && target===window.cityLifeV2Target();
    const money=x=>"¥"+Number(x.toFixed(2)).toLocaleString("zh-CN");
    const time=s=>s.slice(5,10)+" "+s.slice(11,16);
    function add(parent,tag,text,cls=""){
      const node=document.createElement(tag);
      node.textContent=text;
      node.className=cls;
      parent.append(node);
      return node;
    }
    cards.replaceChildren();
    advice.textContent="";
    budget.textContent="正在核对储蓄与日程…";
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/trip-desk",{
        target,method:"POST",body:JSON.stringify({character_id:cid})
      });
      if(!current() || data.character_id!==cid) return;
      budget.textContent=(data.planned?data.planned+" 选的两地":"当前预估")+" · 旅行金 "+money(data.saved)+" · 自由余额 "+money(data.free)+" · 预留生活费 "+money(data.reserve);
      const possible=[];
      for(const item of data.rows){
        const card=add(cards,"div","","route-card");
        add(card,"strong",item.name+"　"+item.attraction);
        add(card,"small",item.target?"当前储蓄目标":"备选目的地");
        for(const r of item.routes){
          const mode=r.mode==="train"?"火车":"飞机";
          const line=add(card,"div","","route-choice");
          const minutes=Math.round(r.hours*60);
          const duration=(minutes>=60?Math.floor(minutes/60)+"小时":"")+(minutes%60?minutes%60+"分":"");
          add(line,"b",mode+"往返 "+money(r.fare)+" · 单程 "+duration);
          add(line,"span",r.slot?time(r.slot.start)+" → "+time(r.slot.end):"未来七天未找到合适空档");
          const bar=add(line,"progress","");
          bar.max=r.fare;
          bar.value=Math.min(data.saved,r.fare);
          bar.setAttribute("aria-label",item.name+mode+"票价储蓄进度");
          add(line,"span",r.savings_gap?"旅行金还差 "+money(r.savings_gap):"旅行金可覆盖票价");
          add(line,"span",r.payment_gap?"加上自由余额仍差 "+money(r.payment_gap):"可用预算已够",r.payment_gap?"route-gap":"route-ok");
          if(r.ready) possible.push(item.name+"（"+mode+"）");
        }
      }
      advice.textContent=data.debt?"有贷款未还清，暂不能自主购票。":
        possible.length?"可考虑 "+possible.join("、")+"。":
        "暂时没有同时满足时间和预算的路线。";
    }catch(err){
      if(current()){cards.replaceChildren();budget.textContent="暂时无法读取旅行计划，请重新估算。";}
    }
  }

  let portfolioRequest=0, portfolioPage=0, portfolioKey="";
  const library=el("portfolio-box");
  async function openPortfolio(page) {
    const request=++portfolioRequest, cid=phoneData?.character_id;
    const target=window.cityLifeV2Target(), list=el("portfolio-items");
    const tip=el("portfolio-index"), prev=el("portfolio-prev"), next=el("portfolio-next");
    prev.disabled=next.disabled=true;
    list.replaceChildren();
    tip.textContent="正在翻页…";
    const current=()=>request===portfolioRequest && phoneData?.character_id===cid &&
      cid===selectedId && target===window.cityLifeV2Target() && library.open;
    try {
      const result=await window.cityLifeV2Fetch("/api/v2/materials",{
        target,method:"POST",body:JSON.stringify({character_id:cid,source:"portfolio",page})
      });
      if(!current() || result.character_id!==cid || result.source!=="portfolio")return;
      portfolioPage=page;
      const pages=Math.max(1,Math.ceil(result.total/12));
      tip.textContent=(page+1)+" / "+pages+" 页";
      prev.disabled=page===0;
      next.disabled=page+1>=pages;
      for(const work of result.items) {
        const entry=document.createElement("details");
        const line=(tag,text)=>{
          const part=document.createElement(tag);
          part.textContent=text;
          entry.append(part);
        };
        line("summary",work.edited+"　"+work.title);
        line("small",(work.ai?"AI 原稿":"本地练笔")+" · "+work.source+
          (work.autonomous===false?" · 指定素材":""));
        line("p","原稿　"+work.original);
        line("p","改稿　"+work.revision);
        if(work.applied)line("p","沿用　"+work.applied+"　「"+work.evidence+"」");
        line("p",work.skill+" · "+work.feedback);
        if(work.rule)line("p","学到　"+work.rule);
        list.append(entry);
      }
    } catch {
      if(current())tip.textContent="读取失败，请收起后重试";
    }
  }
  library.ontoggle=()=>{if(library.open)openPortfolio(0);else portfolioRequest++;};
  el("portfolio-prev").onclick=()=>openPortfolio(portfolioPage-1);
  el("portfolio-next").onclick=()=>openPortfolio(portfolioPage+1);

  function renderColumn(data) {
    const log=data.column, box=el("column-card"), pages=el("column-pages");
    const check=el("column-on"), clear=el("column-clear");
    check.disabled=clear.disabled=phoneBusy || !data.enabled || !log;
    if (!phoneBusy) check.checked=!!log?.enabled;
    clear.hidden=!(log?.pending || log?.material || log?.practice);
    box.hidden=!log;
    if (!log) {pages.replaceChildren();return;}
    const pending=log.pending, ai=data.writing||{}, toggle=el("writing-mode");
    toggle.disabled=phoneBusy || (!ai.enabled && (!log.enabled || !data.online_access || !ai.scope));
    if (!phoneBusy) toggle.checked=!!ai.enabled;
    el("writing-state").textContent=ai.ready?(ai.used?"本日创作额度已用，明天再练习":"每天最多额外调用一次，作品仅保存在本地"):
      ai.enabled?"模型已变化，请关闭后重新授权":pending?.ai?"原稿保留中，重新授权后才能改稿":"需开启专栏、联网并配置自主娱乐模型";
    el("column-stat").textContent=(log.enabled?(ai.ready?"AI 创作":ai.enabled||pending?.ai?"AI 暂停":"本地练笔"):"已关闭")+" · 已改 "+log.practice+" 篇";
    const activity=ai.busy?(pending?"正在改稿并总结方法":"正在创作原稿"):ai.ready?(pending?"准备改稿":"整理灵感"):pending?"练习"+pending.skill+"描写":"起草中";
    const next=pending?.ai&&!ai.ready?"原稿保留，等待重新授权":ai.ready&&pending?"下次自主改稿":pending?"下次练习"+pending.skill+"描写":log.material?"下次继续起草":"等下一个灵感";
    const line=log.active?activity:log.pause?log.pause+" · "+next:next;
    el("column-progress").textContent=(!log.enabled?"在偏好中开启自主练笔":line)+
      (log.progress?" · 已记录 "+log.progress+" / 180 秒":"")+(log.material?" · "+log.material.source:"");
    const growth=log.growth||{}, total=growth.total||0;
    const label=rows=>(rows||[]).map(([name,n])=>name+" "+n+" 次").join("、");
    el("column-growth").textContent="近期自主选题　"+(label(growth.topics)||"等待自主作品")+
      "　｜　技法复用　"+(label(growth.techniques)||"等待下一篇实践");
    const nextKey=JSON.stringify([data.character_id,total,log.entries.at(-1)?.edited]);
    if(portfolioKey!==nextKey) {
      portfolioKey=nextKey;
      portfolioRequest++;
      library.open=false;
      el("portfolio-items").replaceChildren();
    }
    library.hidden=!total;
    el("portfolio-title").textContent="作品集 · "+total+" 篇（最多 120 篇）";
    const key=JSON.stringify([data.character_id,pending,log.entries]);
    if (pages.columnKey===key) return;
    pages.columnKey=key;
    pages.replaceChildren();
    function add(parent,tag,text) {
      const n=document.createElement(tag);
      n.textContent=text;
      parent.append(n);
      return n;
    }
    const rows=[...log.entries].reverse();
    if (pending) rows.unshift(pending);
    rows.forEach((work,i)=>{
      const part=add(pages,"details","");
      part.open=i===0;
      add(part,"summary","《"+work.title+"》　"+(work.edited?"修订于 "+work.edited:"原稿已存"));
      add(part,"small",work.day+" 起稿 · "+work.source+(work.ai?" · AI 原创":" · 本地练笔"));
      add(part,"p","原稿　"+work.original);
      if (work.applied) {
        add(part,"p","沿用的方法　"+work.applied);
        add(part,"p","这次用在　「"+work.evidence+"」");
      }
      if (work.edited) {
        add(part,"p","改稿　"+work.revision).className="column-edit";
        const tip=add(part,"details","");
        tip.open=!window.matchMedia("(max-width: 630px)").matches;
        add(tip,"summary","这次改到哪 · "+work.skill);
        if (work.ai_edit) add(tip,"p","「"+work.before+"」 → 「"+work.after+"」");
        add(tip,"span",work.feedback);
        if (work.rule) add(tip,"p","下次试试　"+work.rule).className="column-edit";
      }
    });
  }

  el("shift-mode").onchange=e=>{
    const role=phoneData?.workplace;
    if(role?.supported) syncPhone("work_mode",{job:role.job,mode:e.target.value});
  };
  function renderShift(work) {
    const card=el("shift-card"),select=el("shift-mode");
    card.hidden=!work;
    if(!work)return;
    const s=work.shift;
    card.dataset.working=work.occupied?"yes":"no";
    el("shift-mark").textContent=s?"今日班次 · 已排定":"今日班次";
    el("shift-title").textContent=s?(s.remote?"居家办公":"到岗办公")+"　"+s.start+" – "+s.end:"暂未排班";
    el("shift-state").textContent=s?s.job+" · "+s.phase+(work.occupied?" · 卧室电脑占用中":s.remote&&s.phase==="待上班"?" · 上班时占用电脑":""):"以生成的城市剧本为准";
    el("shift-job").textContent=work.title+" · 下次排班";
    select.disabled=phoneBusy || !work.supported;
    select.hidden=!work.supported;
    if(!phoneBusy)select.value=work.mode;
    el("shift-note").textContent=work.supported?"生成新班次时生效，已排班次保持不变。":"此岗位暂不支持居家办公。";
  }

  const pcStoreState={key:"",tab:"store",genre:"all",packsOpen:false,busy:false,data:null,readReq:0,writeToken:0};
  function pcStoreCurrentKey(){
    const target=window.cityLifeV2Target();
    return target&&selectedId?selectedId+"|"+target.serverId:"";
  }
  async function loadPcStore(force=false){
    const box=el("pc-steam-box"); if(!box||!selectedId)return;
    const target=window.cityLifeV2Target(); if(!target)return;
    const key=selectedId+"|"+target.serverId;
    if(!force&&pcStoreState.key===key&&pcStoreState.busy)return;
    const req=++pcStoreState.readReq;
    if(!force&&pcStoreState.key===key&&pcStoreState.data){renderPcStore(pcStoreState.data,"");return;}
    if(pcStoreState.key!==key){
      pcStoreState.key=key; pcStoreState.data=null; pcStoreState.busy=false; pcStoreState.writeToken++;
      box.replaceChildren(phoneEl("p","tm-empty","正在加载单机商城…"));
    }
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/store?character_id="+encodeURIComponent(selectedId),{target});
      if(req!==pcStoreState.readReq||pcStoreState.busy||pcStoreCurrentKey()!==key)return;
      pcStoreState.key=key; pcStoreState.data=data;
      renderPcStore(data,"");
    }catch(err){
      if(req===pcStoreState.readReq&&!pcStoreState.busy&&pcStoreCurrentKey()===key&&!pcStoreState.data){
        box.replaceChildren(phoneEl("p","tm-empty",err?.message||"单机游戏商城加载失败"));
      }
    }
  }
  async function writePcStore(payload,status,feedback){
    const target=window.cityLifeV2Target(); if(!target||!selectedId||pcStoreState.busy)return;
    const cid=selectedId, key=cid+"|"+target.serverId, wt=++pcStoreState.writeToken;
    pcStoreState.busy=true;
    const box=el("pc-steam-box");
    if(box)for(const c of box.querySelectorAll("button,input,textarea,select"))c.disabled=true;
    if(status)status.textContent="正在处理…";
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/store",{
        target,method:"POST",body:JSON.stringify({character_id:cid,...payload})
      });
      if(wt!==pcStoreState.writeToken||pcStoreCurrentKey()!==key)return;
      pcStoreState.key=key;
      pcStoreState.data=data;
      renderPcStore(data,feedback(data.result||{}));
    }catch(err){
      if(wt===pcStoreState.writeToken&&pcStoreCurrentKey()===key){
        const msg=err?.message||"操作失败，请重试";
        if(status)status.textContent=msg;
        if(msg.includes("价格已变动"))loadPcStore(true);
      }
    }finally{
      if(wt===pcStoreState.writeToken){
        pcStoreState.busy=false;
        if(pcStoreCurrentKey()===key){
          const cur=el("pc-steam-box");
          if(cur)for(const c of cur.querySelectorAll("button,input,textarea,select"))c.disabled=c.dataset.locked==="1";
        }
      }
    }
  }
  function renderPcStorePacks(box,data,status){
    const packs=data?.game_packs||[];
    const det=document.createElement("details");
    det.className="market-packs-box pc-packs-box";
    if(pcStoreState.packsOpen)det.open=true;
    det.addEventListener("toggle",()=>{pcStoreState.packsOpen=det.open;});
    det.append(phoneEl("summary","",`开放 JSON 游戏包（已装 ${packs.length} 包）`));
    const inner=phoneEl("div","market-packs-inner");
    for(const pk of packs){
      const card=phoneEl("div","market-pack-card");
      const head=phoneEl("div","market-sec-head");
      head.append(
        phoneEl("strong","",`${pk.name} v${pk.version}（${pk.game_count} 款）`),
        paneButton("移除",()=>writePcStore({action:"remove_pack",pack_id:pk.pack_id},status,()=>`已移除游戏包「${pk.name}」`))
      );
      card.append(head,phoneEl("small","market-source-meta",`来源：${pk.source||"本地 JSON"} · 导入于 ${String(pk.imported_at||"").slice(0,16).replace("T"," ")}`));
      inner.append(card);
    }
    const jsonArea=paneField(inner,'粘贴 JSON 游戏包（含 pack_id, name, version, games）',true);
    jsonArea.classList.add("pc-pack-input");
    const fileInput=document.createElement("input");
    fileInput.type="file";fileInput.accept=".json,application/json";fileInput.className="market-img-input";
    fileInput.setAttribute("aria-label","选择本地 JSON 游戏包文件");
    fileInput.addEventListener("change",async()=>{
      const f=fileInput.files?.[0];
      if(!f)return;
      if(f.size>200000){status.textContent="游戏包 JSON 不能超过 200 KB";return;}
      jsonArea.value=await f.text();
    });
    const acts=phoneEl("div","tm-actions");
    acts.append(
      paneButton("导入 / 更新游戏包",()=>{
        const raw=jsonArea.value.trim();
        if(!raw){status.textContent="请先粘贴或选择 JSON 游戏包";return;}
        pcStoreState.packsOpen=true;
        writePcStore({action:"import_pack",pack_json:raw},status,()=>"已导入/更新 JSON 游戏包");
      },"pc-store-buy-btn"),
      paneButton("填入示例游戏包",()=>{
        jsonArea.value=JSON.stringify({
          pack_id:"cozy_indie_demo",name:"星湾独立游戏包",version:"1.0.0",source:"本地示例 JSON",
          games:[{title:"海风灯塔手记",genre:"解谜",price:36,summary:"在退潮的海湾修复百年灯塔。"}]
        },null,2);
      })
    );
    inner.append(fileInput,acts);
    det.append(inner);
    box.append(det);
  }

  function renderPcStore(data,message=""){
    const box=el("pc-steam-box"); if(!box)return;
    box.replaceChildren();
    const avail=Number(data?.available_balance??0).toFixed(2);
    const total=Number(data?.wallet_balance??avail).toFixed(2);
    const head=phoneEl("div","pc-store-head");
    head.append(
      phoneEl("strong","",`星汽单机商城 & 个人库 · 可用闲钱 ¥${avail}`),
      phoneEl("small","",`钱包余额 ¥${total}（已保护保底金与储蓄心愿）· 买断制虚拟单机，不启动真实程序`)
    );
    const status=phoneEl("p","tm-status",message);
    status.setAttribute("role","status");
    box.append(head,status);
    if((data?.sale_alerts||[]).length){
      const names=data.sale_alerts.map(a=>`《${a.title}》-${a.discount_pct}% ¥${Number(a.final_price).toFixed(0)}`).join("、");
      box.append(phoneEl("div","pc-sale-alert",`愿望单特惠提醒：${names}`));
    }
    const tabs=phoneEl("div","pc-store-tabs");
    const tabList=[
      ["store",`单机商城（${(data?.catalog||[]).length}）`],
      ["library",`个人游戏库（${(data?.library||[]).length}）`],
      ["wishlist",`愿望单（${(data?.wishlist||[]).length}）`],
    ];
    for(const [tk,tl] of tabList){
      const tb=paneButton(tl,()=>{pcStoreState.tab=tk;renderPcStore(data,"");});
      tb.setAttribute("aria-pressed",String(pcStoreState.tab===tk));
      tabs.append(tb);
    }
    box.append(tabs);
    const availNum=Number(data?.available_balance??0);
    if(pcStoreState.tab==="library"){
      const libGrid=phoneEl("div","pc-store-grid");
      for(const g of (data?.library||[])){
        const card=phoneEl("article","pc-store-card");
        card.append(
          phoneEl("div","tm-badges",g.free_builtin?"免费经典":"已买断 · "+g.genre),
          phoneEl("strong","",g.title),
          phoneEl("small","",`已玩 ${g.playtime_min||0} 分钟 · 进度 ${g.progress_pct||0}% · 最高 ${g.best_score||0} 分`),
          phoneEl("small","market-source-meta",g.rating?`我的评价：${"★".repeat(g.rating)} ${g.review||""}`:"还没写过个人短评")
        );
        const playBtn=paneButton("开玩 30 分钟",()=>writePcStore({action:"play",game_id:g.game_id,minutes:30},status,r=>`刚玩完《${g.title}》：${r?.session?.highlight||"进度已保存"}`),"pc-store-buy-btn");
        const revDet=document.createElement("details");
        revDet.className="pc-review-box";
        revDet.append(phoneEl("summary","",g.rating?"修改短评":"写个人短评"));
        const revForm=phoneEl("div","pc-review-form");
        const sel=document.createElement("select"); sel.className="pane-field"; sel.setAttribute("aria-label","游戏评分");
        for(let s=5;s>=1;s--){const o=document.createElement("option");o.value=String(s);o.textContent=`${s} 星`;if(g.rating===s)o.selected=true;sel.append(o);}
        const inp=paneField(revForm,"一句个人短评（选填）"); inp.value=g.review||"";
        revForm.prepend(sel);
        revForm.append(paneButton("保存短评",()=>writePcStore({action:"review",game_id:g.game_id,rating:Number(sel.value),review:inp.value.trim()},status,()=>`已保存《${g.title}》的个人短评`)));
        revDet.append(revForm);
        card.append(playBtn,revDet);
        libGrid.append(card);
      }
      box.append(libGrid);
    }else if(pcStoreState.tab==="wishlist"){
      const wGrid=phoneEl("div","pc-store-grid");
      for(const g of (data?.wishlist||[])){
        const card=phoneEl("article","pc-store-card");
        const badges=phoneEl("div","tm-badges");
        badges.append(phoneEl("span","tm-badge",g.genre));
        if(g.on_sale)badges.append(phoneEl("span","pc-discount-badge",`-${g.discount_pct}%${g.is_historic_low?" 史低":""}`));
        const priceLine=phoneEl("div");
        if(!g.price_known){priceLine.append(phoneEl("small","","未定价（暂不可购买）"));}
        else if(g.on_sale){priceLine.append(phoneEl("span","pc-price-old",`¥${g.original_price}`),phoneEl("span","pc-price-now",`¥${g.final_price}`));}
        else{priceLine.append(phoneEl("span","pc-price-now",`¥${g.final_price}`));}
        const acts=phoneEl("div","tm-actions");
        const buyBtn=paneButton(`买断入库 ¥${g.final_price}`,()=>writePcStore({action:"buy",game_id:g.game_id,expected_price:Number(g.final_price||0)},status,()=>`已买断《${g.title}》并加入个人库！`),"pc-store-buy-btn");
        if(!g.price_known||availNum<Number(g.final_price||0)){buyBtn.disabled=true;buyBtn.dataset.locked="1";}
        acts.append(buyBtn,paneButton("移出愿望单",()=>writePcStore({action:"toggle_wishlist",game_id:g.game_id},status,()=>`已移出愿望单《${g.title}》`)));
        card.append(badges,phoneEl("strong","",g.title),phoneEl("small","",g.summary||""),priceLine,acts);
        wGrid.append(card);
      }
      if(!wGrid.childElementCount)wGrid.append(phoneEl("p","tm-empty","愿望单还空着，去「单机商城」挑几款心仪的游戏吧。"));
      box.append(wGrid);
    }else{
      const genres=["all","sale",...new Set((data?.catalog||[]).map(g=>g.genre))];
      const fBar=phoneEl("div","tm-actions");
      for(const gn of genres){
        const lb=gn==="all"?"全部":gn==="sale"?"本周特惠":gn;
        const fb=paneButton(lb,()=>{pcStoreState.genre=gn;renderPcStore(data,"");});
        fb.setAttribute("aria-pressed",String(pcStoreState.genre===gn));
        fBar.append(fb);
      }
      box.append(fBar);
      const sGrid=phoneEl("div","pc-store-grid");
      const list=(data?.catalog||[]).filter(g=>pcStoreState.genre==="all"?true:pcStoreState.genre==="sale"?g.on_sale:g.genre===pcStoreState.genre);
      for(const g of list){
        const unpriced=!g.price_known&&!g.free_builtin;
        const card=phoneEl("article","pc-store-card"+(unpriced?" pc-store-card-unpriced":""));
        const badges=phoneEl("div","tm-badges");
        badges.append(phoneEl("span","tm-badge",g.genre));
        if(g.on_sale)badges.append(phoneEl("span","pc-discount-badge",`-${g.discount_pct}%${g.is_historic_low?" 史低":""}`));
        if(g.owned)badges.append(phoneEl("span","tm-badge","已在库中"));
        const priceLine=phoneEl("div");
        if(g.free_builtin||g.final_price===0&&g.price_known){priceLine.append(phoneEl("span","pc-price-now","免费"));}
        else if(unpriced){priceLine.append(phoneEl("small","","未定价（暂不可购）"));}
        else if(g.on_sale){priceLine.append(phoneEl("span","pc-price-old",`¥${g.original_price}`),phoneEl("span","pc-price-now",`¥${g.final_price}`));}
        else{priceLine.append(phoneEl("span","pc-price-now",`¥${g.final_price}`));}
        const acts=phoneEl("div","tm-actions");
        if(g.owned){
          acts.append(paneButton("去个人库开玩",()=>{pcStoreState.tab="library";renderPcStore(data,"");}));
        }else{
          const buyBtn=paneButton(unpriced?"未定价":`买断 ¥${g.final_price}`,()=>writePcStore({action:"buy",game_id:g.game_id,expected_price:Number(g.final_price||0)},status,()=>`已买断《${g.title}》并加入个人库！`),"pc-store-buy-btn");
          if(unpriced||availNum<Number(g.final_price||0)){buyBtn.disabled=true;buyBtn.dataset.locked="1";}
          const wBtn=paneButton(g.wishlisted?"移出愿望单":"加愿望单",()=>writePcStore({action:"toggle_wishlist",game_id:g.game_id},status,r=>r?.wishlisted?`已加入愿望单《${g.title}》`:`已移出愿望单《${g.title}》`));
          acts.append(buyBtn,wBtn);
        }
        card.append(badges,phoneEl("strong","",g.title),phoneEl("small","",g.summary||""),priceLine,acts);
        sGrid.append(card);
      }
      box.append(sGrid);
    }
    renderPcStorePacks(box,data,status);
  }

  const pcLobbyState={key:"",tab:"online",busy:false,data:null,readReq:0,writeToken:0,squad:{}};
  async function loadPcLobby(force=false){
    const box=el("pc-lobby-box"); if(!box||!selectedId)return;
    const target=window.cityLifeV2Target(); if(!target)return;
    const key=selectedId+"|"+target.serverId;
    if(!force&&pcLobbyState.key===key&&pcLobbyState.busy)return;
    const req=++pcLobbyState.readReq;
    if(!force&&pcLobbyState.key===key&&pcLobbyState.data){renderPcLobby(pcLobbyState.data,"");return;}
    if(pcLobbyState.key!==key){
      pcLobbyState.key=key; pcLobbyState.data=null; pcLobbyState.busy=false; pcLobbyState.writeToken++; pcLobbyState.squad={};
      box.replaceChildren(phoneEl("p","tm-empty","正在加载联机大厅…"));
    }
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/lobby?character_id="+encodeURIComponent(selectedId),{target});
      if(req!==pcLobbyState.readReq||pcLobbyState.busy||pcStoreCurrentKey()!==key)return;
      pcLobbyState.key=key; pcLobbyState.data=data;
      renderPcLobby(data,"");
    }catch(err){
      if(req===pcLobbyState.readReq&&!pcLobbyState.busy&&pcStoreCurrentKey()===key&&!pcLobbyState.data){
        box.replaceChildren(phoneEl("p","tm-empty",err?.message||"联机大厅加载失败"));
      }
    }
  }
  async function writePcLobby(payload,status,feedback){
    const target=window.cityLifeV2Target(); if(!target||!selectedId||pcLobbyState.busy)return;
    const cid=selectedId, key=cid+"|"+target.serverId, wt=++pcLobbyState.writeToken;
    pcLobbyState.busy=true;
    const box=el("pc-lobby-box");
    if(box)for(const c of box.querySelectorAll("button,input,textarea,select"))c.disabled=true;
    if(status)status.textContent="正在处理…";
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/lobby",{
        target,method:"POST",body:JSON.stringify({character_id:cid,...payload})
      });
      if(wt!==pcLobbyState.writeToken||pcStoreCurrentKey()!==key)return;
      pcLobbyState.key=key; pcLobbyState.data=data;
      renderPcLobby(data,feedback(data.result||{}));
    }catch(err){
      if(wt===pcLobbyState.writeToken&&pcStoreCurrentKey()===key&&status){
        status.textContent=err?.message||"操作失败，请重试";
      }
    }finally{
      if(wt===pcLobbyState.writeToken){
        pcLobbyState.busy=false;
        if(pcStoreCurrentKey()===key){
          const cur=el("pc-lobby-box");
          if(cur)for(const c of cur.querySelectorAll("button,input,textarea,select"))c.disabled=c.dataset.locked==="1";
        }
      }
    }
  }
  function renderPcLobbySharing(box,data,status){
    const sec=phoneEl("div","tm-section pc-share-sec");
    sec.append(phoneEl("strong","","家庭共享借玩（只借限时游玩许可 · 存档与钱包完全独立）"));
    // Incoming borrowed games
    const inc=data?.incoming_shares||[];
    if(inc.length){
      sec.append(phoneEl("small","market-source-meta",`室友借给我的游戏（${inc.length}）`));
      const iGrid=phoneEl("div","pc-store-grid");
      for(const sh of inc){
        const sv=sh.my_save||{};
        const card=phoneEl("article","pc-store-card");
        const bInp=document.createElement("input");
        bInp.className="pane-field"; bInp.maxLength=120; bInp.placeholder="给原主留一句试玩吐槽（选填）";
        const acts=phoneEl("div","tm-actions");
        acts.append(
          paneButton("试玩 30 分钟",()=>writePcLobby({action:"play_borrowed",share_id:sh.share_id,minutes:30,banter:bInp.value.trim()},status,r=>`已试玩借来的《${sh.title}》（独立存档进度 ${r?.save?.progress_pct||0}%）`),"pc-lobby-btn"),
          paneButton("归还",()=>writePcLobby({action:"return_share",share_id:sh.share_id},status,()=>`已归还《${sh.title}》给 ${sh.owner_name}`))
        );
        card.append(
          phoneEl("span","market-ttl-badge",`剩 ${sh.days_left||7} 天`),
          phoneEl("strong","",sh.title),
          phoneEl("small","market-source-meta",`原主：${sh.owner_name} · 我的独立存档已玩 ${sv.playtime_min||0} 分钟（${sv.progress_pct||0}%）`),
          bInp, acts
        );
        iGrid.append(card);
      }
      sec.append(iGrid);
    }
    // Lend my paid games
    const lendable=data?.lendable_games||[];
    const mates=data?.roommates||[];
    if(lendable.length&&mates.length){
      const form=phoneEl("div","tm-actions");
      const gSel=document.createElement("select"); gSel.className="pane-field"; gSel.setAttribute("aria-label","选择要借出的已买断单机");
      for(const g of lendable){const o=document.createElement("option");o.value=g.game_id;o.textContent=g.title+(g.currently_lent?"（已借出）":"");gSel.append(o);}
      const mSel=document.createElement("select"); mSel.className="pane-field"; mSel.setAttribute("aria-label","选择借给哪位室友");
      for(const m of mates){const o=document.createElement("option");o.value=m.character_id;o.textContent=m.display_name;mSel.append(o);}
      sec.append(gSel,mSel);
      form.append(paneButton("借给室友玩 7 天",()=>writePcLobby({action:"lend_game",game_id:gSel.value,to_cid:mSel.value,days:7},status,r=>`已将《${r?.title||""}》借给 ${r?.borrower_name||"室友"} 7 天（仅游玩许可）`),"pc-lobby-btn"));
      sec.append(form);
    }else{
      sec.append(phoneEl("p","tm-empty","先在上方「星汽单机商城」买断一款付费单机，就可以借给同城室友试玩啦。"));
    }
    const out=data?.outgoing_shares||[];
    if(out.length){
      sec.append(phoneEl("small","market-source-meta",`我借出的游戏（${out.length}）`));
      for(const sh of out){
        const row=phoneEl("div","tm-order-row");
        row.append(
          phoneEl("span","",`《${sh.title}》→ ${sh.borrower_name}（剩 ${sh.days_left||7} 天）${sh.banter?" · 吐槽："+sh.banter:""}`),
          paneButton("收回许可",()=>writePcLobby({action:"return_share",share_id:sh.share_id},status,()=>`已收回《${sh.title}》的借玩许可`))
        );
        sec.append(row);
      }
    }
    box.append(sec);
  }
  function renderPcLobby(data,message=""){
    const box=el("pc-lobby-box"); if(!box)return;
    box.replaceChildren();
    if(pcLobbyState.tab==="share"&&!data?.has_roommates)pcLobbyState.tab="online";
    const head=phoneEl("div","pc-lobby-head");
    head.append(
      phoneEl("strong","","星云联机大厅（网游区）& 家庭共享"),
      phoneEl("small","","全部网游免费入库、零自动氪金 · 多宠可组队开黑，单宠自动由本地 NPC 补位")
    );
    const status=phoneEl("p","tm-status",message);
    status.setAttribute("role","status");
    box.append(head,status);
    const tabs=phoneEl("div","pc-store-tabs");
    const tabList=[
      ["online",`网游大厅（${(data?.online_catalog||[]).length}）`],
      ["history",`开黑战报（${(data?.match_history||[]).length}）`],
    ];
    if(data?.has_roommates){
      const shCnt=(data?.incoming_shares?.length||0)+(data?.outgoing_shares?.length||0);
      tabList.push(["share",`家庭共享（${shCnt}）`]);
    }
    for(const [tk,tl] of tabList){
      const tb=paneButton(tl,()=>{pcLobbyState.tab=tk;renderPcLobby(data,"");});
      tb.setAttribute("aria-pressed",String(pcLobbyState.tab===tk));
      tabs.append(tb);
    }
    box.append(tabs);
    if(pcLobbyState.tab==="share"&&data?.has_roommates){
      renderPcLobbySharing(box,data,status);
      return;
    }
    if(pcLobbyState.tab==="history"){
      const hist=data?.match_history||[];
      if(!hist.length){
        box.append(phoneEl("p","tm-empty","还没有开黑战报，去「网游大厅」组一局吧！"));
      }else{
        for(const m of hist.slice().reverse()){
          const card=phoneEl("article","pc-store-card");
          const badges=phoneEl("div","tm-badges");
          badges.append(phoneEl("span","tm-badge",m.mode||"联机"),phoneEl("span","tm-badge",m.won?"胜利":"惜败"));
          if(m.mvp)badges.append(phoneEl("span","pc-discount-badge","MVP"));
          card.append(badges,phoneEl("strong","",`${m.title} · ${m.role||""}（${m.score||0} 分）`),phoneEl("small","",m.summary||""),phoneEl("p","market-reason-hl",m.banter||""));
          box.append(card);
        }
      }
      return;
    }
    // Online catalog tab
    const invites=data?.squad_invites||[];
    if(data?.has_roommates&&invites.length){
      const invSec=phoneEl("div","tm-section");
      invSec.append(phoneEl("strong","",`开黑邀约（${invites.length}）`));
      for(const inv of invites){
        const row=phoneEl("div","tm-order-row");
        const stZh=inv.status==="accepted"?"已接受":inv.status==="declined"?"已婉拒":"待回应";
        row.append(phoneEl("span","",`${inv.from_name} → ${inv.to_name} · 《${inv.title}》（${stZh}）`));
        if(inv.to_cid===selectedId&&inv.status==="pending"){
          const ia=phoneEl("div","tm-actions");
          ia.append(
            paneButton("接受开黑",()=>writePcLobby({action:"respond_invite",invite_id:inv.invite_id,accept:true},status,()=>`已接受 ${inv.from_name} 的《${inv.title}》开黑邀约`),"pc-lobby-btn"),
            paneButton("婉拒",()=>writePcLobby({action:"respond_invite",invite_id:inv.invite_id,accept:false},status,()=>`已婉拒《${inv.title}》开黑邀约`))
          );
          row.append(ia);
        }
        invSec.append(row);
      }
      box.append(invSec);
    }
    if(data?.has_roommates&&(data?.roommates||[]).length){
      const sq=phoneEl("div","pc-squad-bar");
      sq.append(phoneEl("span","","邀约/组队室友："));
      for(const m of data.roommates){
        const lb=document.createElement("label");
        const cb=document.createElement("input"); cb.type="checkbox"; cb.checked=Boolean(pcLobbyState.squad[m.character_id]);
        cb.addEventListener("change",()=>{pcLobbyState.squad[m.character_id]=cb.checked;renderPcLobby(data,"");});
        lb.append(cb,document.createTextNode(m.display_name));
        sq.append(lb);
      }
      box.append(sq);
    }else{
      box.append(phoneEl("small","market-source-meta","当前单宠模式：开局将由明确标注的「本地 NPC」队友补位。"));
    }
    const grid=phoneEl("div","pc-store-grid");
    for(const g of (data?.online_catalog||[])){
      const card=phoneEl("article","pc-store-card");
      const badges=phoneEl("div","tm-badges");
      badges.append(phoneEl("span","tm-badge",g.genre),phoneEl("span","pc-discount-badge","免费"));
      if(g.installed)badges.append(phoneEl("span","tm-badge","已入库"));
      const acts=phoneEl("div","tm-actions");
      const getSquad=()=>Object.keys(pcLobbyState.squad).filter(k=>pcLobbyState.squad[k]);
      const sqList=getSquad();
      const acceptedSet=new Set(invites.filter(i=>i.game_id===g.game_id&&i.status==="accepted").map(i=>i.from_cid===selectedId?i.to_cid:i.from_cid));
      const allReady=sqList.length>0&&sqList.every(id=>acceptedSet.has(id));
      acts.append(
        paneButton(allReady?"开黑一局（已约好）":sqList.length?"发邀约给室友":"单人匹配一局",()=>{
          const cur=getSquad();
          if(cur.length&&!cur.every(id=>acceptedSet.has(id))){
            const pendingId=cur.find(id=>!acceptedSet.has(id));
            writePcLobby({action:"send_invite",game_id:g.game_id,to_cid:pendingId},status,r=>`已向 ${r?.to_name||"室友"} 发送《${g.title}》开黑邀约，待对方接受`);
          }else{
            writePcLobby({action:"play_match",game_id:g.game_id,squad_cids:cur},status,r=>r?.match?.summary||`完成一局《${g.title}》`);
          }
        },"pc-lobby-btn"),
        paneButton(g.installed?"卸载":"免费入库",()=>writePcLobby({action:"toggle_install",game_id:g.game_id},status,r=>r?.installed?`已免费入库《${g.title}》`:`已卸载《${g.title}》`))
      );
      card.append(badges,phoneEl("strong","",g.title),phoneEl("small","",g.summary||""),phoneEl("small","market-source-meta",`已打 ${g.matches||0} 局 · 胜 ${g.wins||0} 局${g.role_tag?" · 上局 "+g.role_tag:""}`),acts);
      grid.append(card);
    }
    box.append(grid);
  }

  const pcStocksState={key:"",tab:"quotes",busy:false,data:null,readReq:0,writeToken:0};
  async function loadPcStocks(force=false){
    const box=el("pc-stocks-box"); if(!box||!selectedId)return;
    const target=window.cityLifeV2Target(); if(!target)return;
    const key=selectedId+"|"+target.serverId;
    if(pcStocksState.key===key&&pcStocksState.busy)return;
    const req=++pcStocksState.readReq;
    if(!force&&pcStocksState.key===key&&pcStocksState.data){renderPcStocks(pcStocksState.data,"");return;}
    if(pcStocksState.key!==key){
      pcStocksState.key=key; pcStocksState.data=null; pcStocksState.busy=false; pcStocksState.writeToken++;
      box.replaceChildren(phoneEl("p","tm-empty","正在加载虚拟证券…"));
    }
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/stocks?character_id="+encodeURIComponent(selectedId),{target});
      if(req!==pcStocksState.readReq||pcStocksState.busy||pcStoreCurrentKey()!==key)return;
      pcStocksState.key=key; pcStocksState.data=data;
      renderPcStocks(data,"");
    }catch(err){
      if(req===pcStocksState.readReq&&!pcStocksState.busy&&pcStoreCurrentKey()===key&&!pcStocksState.data){
        box.replaceChildren(phoneEl("p","tm-empty",err?.message||"虚拟证券加载失败"));
      }
    }
  }
  async function writePcStocks(payload,status,feedback){
    const target=window.cityLifeV2Target(); if(!target||!selectedId||pcStocksState.busy)return;
    const cid=selectedId, key=cid+"|"+target.serverId, wt=++pcStocksState.writeToken;
    pcStocksState.readReq++;
    pcStocksState.busy=true;
    let shouldReload=false;
    const box=el("pc-stocks-box");
    if(box)for(const c of box.querySelectorAll("button,input,textarea,select"))c.disabled=true;
    if(status)status.textContent=payload.action==="refresh_quotes"?"正在拉取公开行情…":"正在提交委托…";
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/stocks",{
        target,method:"POST",body:JSON.stringify({character_id:cid,...payload})
      });
      if(wt!==pcStocksState.writeToken||pcStoreCurrentKey()!==key)return;
      pcStocksState.key=key; pcStocksState.data=data;
      renderPcStocks(data,feedback(data.result||{}));
    }catch(err){
      if(wt===pcStocksState.writeToken&&pcStoreCurrentKey()===key&&status){
        const msg=err?.message||"操作失败，请重试";
        status.textContent=msg;
        if(msg.includes("行情已变动"))shouldReload=true;
      }
    }finally{
      if(wt===pcStocksState.writeToken){
        pcStocksState.busy=false;
        if(pcStoreCurrentKey()===key){
          const cur=el("pc-stocks-box");
          if(cur)for(const c of cur.querySelectorAll("button,input,textarea,select"))c.disabled=c.dataset.locked==="1";
          if(shouldReload)loadPcStocks(true);
        }
      }
    }
  }
  function renderPcStocks(data,message=""){
    const box=el("pc-stocks-box"); if(!box)return;
    box.replaceChildren();
    const risk=data?.risk||{};
    const avail=Number(data?.available_balance??0).toFixed(2);
    const maxBuy=Number(risk.max_single_buy??0).toFixed(2);
    const head=phoneEl("div","pc-stocks-head");
    const hTop=phoneEl("div","market-sec-head");
    hTop.append(
      phoneEl("strong","","星市虚拟证券（模拟盘 · 非实盘）"),
      paneButton("刷新公开行情",()=>writePcStocks({action:"refresh_quotes"},status,r=>r?.updated?`已刷新 ${r.count} 项公开免登录行情`:(r?.reason||"今日行情未更新")),"pc-stock-buy-btn")
    );
    head.append(
      hTop,
      phoneEl("small","",`可用闲钱 ¥${avail} · 本次单笔上限 ¥${maxBuy}（单笔 ≤20%，总仓 ≤35%，无杠杆）`),
      phoneEl("small","",data?.quote_status||"今日行情未更新")
    );
    const status=phoneEl("p","tm-status",message);
    status.setAttribute("role","status");
    box.append(head,status);
    if(data?.mood_note)box.append(phoneEl("p","market-reason-hl",data.mood_note));
    if(risk.loss_locked){
      box.append(phoneEl("div","pc-loss-banner",`已触及今日亏损红线（-¥${Number(risk.daily_loss_limit||20).toFixed(0)}），自动停手禁买，仅允许减仓止损。`));
    }
    const tabs=phoneEl("div","pc-store-tabs");
    const tabList=[
      ["quotes",`公开行情（${(data?.quotes||[]).length}）`],
      ["positions",`我的持仓（${(data?.positions||[]).length}）`],
      ["orders",`委托记录（${(data?.orders||[]).length}）`],
    ];
    for(const [tk,tl] of tabList){
      const tb=paneButton(tl,()=>{pcStocksState.tab=tk;renderPcStocks(data,"");});
      tb.setAttribute("aria-pressed",String(pcStocksState.tab===tk));
      tabs.append(tb);
    }
    box.append(tabs);
    if(pcStocksState.tab==="positions"){
      const posList=data?.positions||[];
      if(!posList.length){
        box.append(phoneEl("p","tm-empty","当前空仓，开启联网并刷新公开行情后可用闲钱小额体验。"));
        return;
      }
      const pGrid=phoneEl("div","pc-store-grid");
      for(const p of posList){
        const card=phoneEl("article","pc-store-card");
        const pnl=Number(p.unrealized_pnl||0);
        const cls=pnl>=0?"pc-chg-up":"pc-chg-down";
        const badges=phoneEl("div","tm-badges");
        badges.append(
          phoneEl("span","tm-badge",p.symbol),
          phoneEl("span","tm-badge "+cls,p.price_fresh?`浮盈 ${pnl>=0?"+":""}¥${pnl.toFixed(2)} (${Number(p.unrealized_pnl_pct||0).toFixed(2)}%)`:"行情未更新")
        );
        const acts=phoneEl("div","tm-actions");
        for(const [pct,lbl] of [[50,"卖出 50%"],[100,"全部清仓"]]){
          const sb=paneButton(lbl,()=>writePcStocks({action:"sell",symbol:p.symbol,sell_pct:pct,expected_price:Number(p.current_price||0),client_order_id:"s_"+Date.now()+"_"+Math.random().toString(36).slice(2,8)},status,r=>`已卖出《${p.name}》回款 ¥${Number(r?.amount||0).toFixed(2)}（盈亏 ${Number(r?.realized_pnl||0)>=0?"+":""}${Number(r?.realized_pnl||0).toFixed(2)}）`),"pc-stock-sell-btn");
          if(!p.price_fresh){sb.disabled=true;sb.dataset.locked="1";}
          acts.append(sb);
        }
        card.append(badges,phoneEl("strong","",p.name),phoneEl("small","",`持仓 ${p.shares} 份 · 成本 ¥${p.cost_basis} · 市值 ¥${p.market_value}`),acts);
        pGrid.append(card);
      }
      box.append(pGrid);
      return;
    }
    if(pcStocksState.tab==="orders"){
      const orders=data?.orders||[];
      if(!orders.length){box.append(phoneEl("p","tm-empty","暂无模拟委托记录。"));return;}
      for(const o of orders.slice().reverse()){
        const row=phoneEl("div","tm-order-row");
        const side=o.side==="buy"?"买入":"卖出";
        const pnlTxt=o.side==="sell"?` · 盈亏 ${Number(o.realized_pnl||0)>=0?"+":""}¥${Number(o.realized_pnl||0).toFixed(2)}`:"";
        row.append(phoneEl("span","",`${side} ${o.name}（¥${o.price} × ${o.shares}）`),phoneEl("small","",`¥${o.amount}${pnlTxt} · ${o.trade_date||""}`));
        box.append(row);
      }
      return;
    }
    // Quotes tab
    const qGrid=phoneEl("div","pc-store-grid");
    const maxBuyNum=Number(risk.max_single_buy??0);
    for(const q of (data?.quotes||[])){
      const card=phoneEl("article","pc-store-card"+(!q.fresh?" pc-store-card-unpriced":""));
      const chg=Number(q.change_pct||0);
      const badges=phoneEl("div","tm-badges");
      badges.append(phoneEl("span","tm-badge",q.sector||"标的"));
      if(q.fresh){
        badges.append(phoneEl("span","tm-badge "+(chg>=0?"pc-chg-up":"pc-chg-down"),`${chg>=0?"+":""}${chg.toFixed(2)}%`));
      }else{
        badges.append(phoneEl("span","tm-badge","今日行情未更新"));
      }
      card.append(
        badges,
        phoneEl("strong","",`${q.name}（${q.symbol}）`),
        phoneEl("small","",q.fresh?`现价 ¥${Number(q.price).toFixed(2)} · 交易日 ${q.trade_date||""}`:"离线或未刷新，暂停成交")
      );
      if(q.tradable){
        const acts=phoneEl("div","tm-actions");
        const amtInp=document.createElement("input");
        amtInp.type="number"; amtInp.min="10"; amtInp.max="100000"; amtInp.step="10"; amtInp.className="pc-stock-amt";
        amtInp.setAttribute("aria-label",`${q.name}模拟买入金额`);
        amtInp.value=String(maxBuyNum>=20?Math.min(50,Math.floor(maxBuyNum)):20);
        const canBuy=Boolean(q.fresh&&!risk.loss_locked&&maxBuyNum>=10);
        const buyBtn=paneButton("模拟买入",()=>{
          const val=Number(amtInp.value||0);
          if(!Number.isFinite(val)||val<10){status.textContent="单笔模拟买入不少于 ¥10";return;}
          writePcStocks({action:"buy",symbol:q.symbol,amount:val,expected_price:Number(q.price||0),client_order_id:"b_"+Date.now()+"_"+Math.random().toString(36).slice(2,8)},status,r=>`已模拟买入《${q.name}》¥${Number(r?.amount||0).toFixed(2)}（${r?.shares} 份）`);
        },"pc-stock-buy-btn");
        if(!canBuy){buyBtn.disabled=true;buyBtn.dataset.locked="1";}
        acts.append(amtInp,buyBtn);
        card.append(acts);
      }else{
        card.append(phoneEl("small","market-source-meta","大盘走势参考，不参与成交"));
      }
      qGrid.append(card);
    }
    box.append(qGrid);
  }

  const pcAutoState={key:"",busy:false,data:null,readReq:0,writeToken:0};
  const pcAutoFlags=[
    ["trpg_auto","跑团桌自主开团 / 续跑长线"],
    ["store_play_auto","空闲时自主玩个人库单机并写短评（每日 1 次）"],
    ["store_browse_auto","空闲时自主逛单机商城加愿望单（绝不花钱，每日 1 次）"],
    ["store_buy_auto","允许趁打折或闲钱充裕时自主买断愿望单游戏（严守保底与心愿，每日 1 款）"],
    ["lobby_auto","空闲时自主开黑/借玩单机/单人匹配免费网游（每日 1 次）"],
    ["stocks_auto","联网时允许按风控红线自主小额模拟炒股（默认关，每日 1 笔）"],
  ];
  async function loadPcAutonomy(force=false){
    const box=el("pc-autonomy-box"); if(!box||!selectedId)return;
    const target=window.cityLifeV2Target(); if(!target)return;
    const key=selectedId+"|"+target.serverId;
    if(pcAutoState.key===key&&pcAutoState.busy)return;
    const req=++pcAutoState.readReq;
    if(!force&&pcAutoState.key===key&&pcAutoState.data){renderPcAutonomy(pcAutoState.data,"");return;}
    if(pcAutoState.key!==key){
      pcAutoState.key=key; pcAutoState.data=null; pcAutoState.busy=false; pcAutoState.writeToken++;
      box.replaceChildren(phoneEl("p","tm-empty","正在加载电脑自主设置…"));
    }
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/autonomy?character_id="+encodeURIComponent(selectedId),{target});
      if(req!==pcAutoState.readReq||pcAutoState.busy||pcStoreCurrentKey()!==key)return;
      pcAutoState.key=key; pcAutoState.data=data;
      renderPcAutonomy(data,"");
    }catch(err){
      if(req===pcAutoState.readReq&&!pcAutoState.busy&&pcStoreCurrentKey()===key&&!pcAutoState.data){
        box.replaceChildren(phoneEl("p","tm-empty",err?.message||"电脑自主设置加载失败"));
      }
    }
  }
  async function writePcAutonomy(payload,status,feedback){
    const target=window.cityLifeV2Target(); if(!target||!selectedId||pcAutoState.busy)return;
    const cid=selectedId, key=cid+"|"+target.serverId, wt=++pcAutoState.writeToken;
    pcAutoState.readReq++;
    pcAutoState.busy=true;
    const box=el("pc-autonomy-box");
    if(box)for(const c of box.querySelectorAll("button,input"))c.disabled=true;
    if(status)status.textContent=payload.action==="run_now"?"正在让伙伴自主使用电脑…":"正在保存开关…";
    let failedRollback=false;
    try{
      const data=await window.cityLifeV2Fetch("/api/v2/pc/autonomy",{
        target,method:"POST",body:JSON.stringify({character_id:cid,...payload})
      });
      if(wt!==pcAutoState.writeToken||pcStoreCurrentKey()!==key)return;
      pcAutoState.key=key; pcAutoState.data=data;
      renderPcAutonomy(data,feedback(data.result||{}));
      if(payload.action==="run_now"){loadPcStore(true);loadPcLobby(true);loadPcStocks(true);}
    }catch(err){
      if(wt===pcAutoState.writeToken&&pcStoreCurrentKey()===key){
        const msg=err?.message||"操作失败，请重试";
        if(pcAutoState.data)renderPcAutonomy(pcAutoState.data,msg);
        else if(status)status.textContent=msg;
        failedRollback=true;
      }
    }finally{
      if(wt===pcAutoState.writeToken){
        pcAutoState.busy=false;
        if(pcStoreCurrentKey()===key){
          const cur=el("pc-autonomy-box");
          if(cur)for(const c of cur.querySelectorAll("button,input"))c.disabled=c.dataset.locked==="1";
          if(failedRollback)loadPcAutonomy(true);
        }
      }
    }
  }
  function renderPcAutonomy(data,message=""){
    const box=el("pc-autonomy-box"); if(!box)return;
    box.replaceChildren();
    box.append(phoneEl("strong","","卧室电脑 2.0 自主行为开关（睡觉期间自动暂停）"));
    const status=phoneEl("p","tm-status",message||(data?.last_summary?`最近动态：${data.last_summary}`:""));
    status.setAttribute("role","status");
    for(const [flag,label] of pcAutoFlags){
      const lb=document.createElement("label");
      const cb=document.createElement("input"); cb.type="checkbox"; cb.checked=data?.[flag]===true; cb.name=flag;
      cb.addEventListener("change",()=>writePcAutonomy({action:"update",[flag]:cb.checked},status,()=>"已更新电脑自主开关"));
      lb.append(cb,document.createTextNode(label));
      box.append(lb);
    }
    const acts=phoneEl("div","tm-actions");
    acts.append(paneButton("现在自主使用一次电脑",()=>writePcAutonomy({action:"run_now",kind:"auto"},status,r=>r?.acted?(r.summary||"伙伴完成了一次电脑自主活动"):(r?.reason||"今日暂无可执行的电脑自主活动")),"pc-lobby-btn"));
    box.append(acts,status);
  }

  function renderPc(data) {
    const pc=data?.pc;
    el("show-pc").disabled=!pc;
    const grid=el("pc-library"), history=el("pc-history"), fav=el("pc-fav");
    grid.replaceChildren();
    history.replaceChildren();
    const tk=data?[selectedId,window.cityLifeV2Target()?.serverId,data.trip_saved,data.trip_enabled,data.material_refs?.trip?.id].join("|"):"";
    if(tk!==tripKey){
      tripKey=tk;
      tripRequest++;
      tripBox.open=false;
      el("trip-cards").replaceChildren();
      el("trip-budget").textContent=el("trip-advice").textContent="";
    }
    if (!pc) {if(bay.dataset.device==="pc")showDevice(false);return;}
    loadPcStore(false);
    loadPcLobby(false);
    loadPcStocks(false);
    loadPcAutonomy(false);
    tripBox.hidden=!("trip_enabled" in data);
    el("trip-label").textContent=data.trip_planning?"正在查路线":data.trip_saved?"上次对比 "+data.trip_saved:"对比两地预算与空档";
    el("trip-on").disabled=phoneBusy || !data.enabled || tripBox.hidden;
    if(!phoneBusy) el("trip-on").checked=!!data.trip_enabled;
    el("trip-clear").hidden=!data.trip_saved;
    el("trip-clear").disabled=phoneBusy || !data.enabled;
    renderShift(data.workplace);
    renderColumn(data);
    const desk=data.desktop;
    el("desk-sky").hidden=el("desk-tracks").hidden=!desk;
    el("desk-theme").disabled=el("desk-mix").disabled=phoneBusy || !desk || !data.enabled;
    el("desk-clear").hidden=!desk || !(desk.active || desk.draft || desk.progress);
    el("desk-clear").disabled=phoneBusy || !data.enabled;
    if (!phoneBusy) el("desk-mix").checked=!!desk?.enabled;
    if (!phoneBusy) el("desk-theme").value=desk?.theme || "auto";
    {
      // macOS 桌面预设壁纸：跟随后端解析后的 desk.wallpaper（auto 时按伙伴挑选）
      const preset=["forest","dusk","sea"];
      const pcTheme=preset.includes(desk?.wallpaper)?desk.wallpaper:(preset.includes(desk?.theme)?desk.theme:"forest");
      bay.dataset.pcTheme=pcTheme;
    }
    if (desk) {
      const g=desk.garden, p=g?.pending, done=g?.last_delivery, d=desk.draft;
      const sound=d ? "雨声 "+d.rain_volume+"% · 合成器 "+d.synth_volume+"%" : "";
      const latest=d && (!g || d.day>g.day);
      el("desk-sky").dataset.tone=desk.wallpaper;
      el("desk-date").textContent=latest ? d.day+"　/　混音草稿" : g ? g.day+"　/　花房手记" : "星海湾　/　我的角落";
      el("desk-head").textContent=latest ? "《"+d.name+"》" : done ? done.customer+"的花束已送出" : p ? p.customer+"在等一束花" : "窗边留了一点空闲";
      el("desk-line").textContent=latest ? "第 "+d.sessions+" 次调音已保存" : done ? "补齐了最后一枝"+done.flower+"。" : p ? "还差一枝"+p.flower+"，下次再来。" : "玩过的花房和调过的雨声会留在这里。";
      el("desk-garden").textContent=p ? (done?done.customer+"的花已送出 · ":"")+p.customer+"还缺一枝"+p.flower : "完成一局，遇见第一位客人";
      el("desk-sound").textContent=(desk.active?"调音中 · ":desk.progress?"已暂停 · ":"")+(desk.progress?desk.progress+" / 180 秒 · ":"")+(d?sound:desk.enabled?"等待灵感":"可在偏好中开启")+(d&&!desk.enabled?" · 已关闭":"");
    }
    const title=k=>pc.games.find(g=>g.key===k)?.title || "";
    const disabled=phoneBusy || !data.enabled || !pc.enabled;
    el("pc-title").textContent=(el("character").selectedOptions[0]?.text || selectedId)+"的电脑";
    renderPort(el("pc-port"),{...pc,enabled:pc.enabled && data.enabled},syncPhone,phoneBusy);
    el("pc-power").checked=pc.enabled;
    el("pc-power").disabled=phoneBusy || !data.enabled;
    el("pc-link").checked=pc.link;
    el("pc-link").disabled=fav.disabled=disabled;
    el("pc-status").textContent=data.workplace?.occupied ? "居家办公中 · 休闲活动等下班后再安排" : !data.enabled ? "请先在手机页启用数字生活" : data.trip_planning ? "正在比较旅行方案" : data.column?.active ? (data.column.pending?"正在练习改稿":"正在起草专栏") : desk?.active ? "正在调试雨声" : !pc.enabled ? "模拟游戏已关闭" :
      pc.active ? "正在模拟 · "+title(pc.active) : data.active ? "正在使用手机" : "游戏库 · 休闲模拟";
    el("pc-count").textContent="今日开玩 "+pc.starts+" / 2";
    el("pc-note").textContent=pc.queue ? "下次预约 · "+title(pc.queue) : "没有预约时，伙伴可以按兴趣自行选择。";
    el("pc-cancel").hidden=!pc.queue;
    el("pc-stop").hidden=!pc.active && !desk?.active && !data.column?.active && !data.trip_planning;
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
      if(Object.hasOwn(pcArt,g.key)){
        const svg=new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 135" aria-hidden="true">'+pcArt[g.key]+'</svg>',"image/svg+xml");
        art.append(document.importNode(svg.documentElement,true));
      }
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
  function renderVideoBudget(data){
    const f=data?.film, box=el("video-budget"), seconds=el("video-seconds"), daily=el("video-daily");
    const tag=JSON.stringify([data?.character_id,f?.profile,f?.custom,f?.seconds,f?.daily]);
    if(box.dataset.current!==tag){
      seconds.value=f?.seconds??90;
      daily.value=f?.daily??2;
      box.dataset.current=tag;
    }
    const busy=!!(data?.video_active||data?.video_queue);
    box.disabled=phoneBusy||!data?.enabled||!Number.isInteger(f?.seconds)||busy;
    seconds.disabled=daily.disabled=el("video-budget-save").disabled=box.disabled;
    el("video-budget-reset").disabled=box.disabled||!f?.custom;
    el("video-budget-state").textContent=!Number.isInteger(f?.seconds)?"请确认城市服务已更新":
      (f.custom?"自定义 · 今日视频 ":"预设 · 今日共用 ")+f.used+" / "+f.daily+" 次 · 单次 "+f.seconds+" 秒"+
      (busy?"。取消或结束试播后可修改。":"");
  }
  el("video-budget-save").onclick=async ()=>{
    const seconds=el("video-seconds"), daily=el("video-daily");
    if(seconds.reportValidity()&&daily.reportValidity()&&await window.cityLifeConfirm("保存此伙伴的观看上限？已用次数保留，不会开启联网或发起试播。")){
      syncPhone("video_limits",{seconds:seconds.valueAsNumber,daily:daily.valueAsNumber});
    }
  };
  el("video-budget-reset").onclick=async ()=>{
    if(phoneData?.film&&await window.cityLifeConfirm("恢复之前的档位和单次 90 秒上限？今日已用次数保留，网页与视频重新共用额度。")){
      syncPhone("video_profile",phoneData.film.profile);
    }
  };
  function renderFilmBook(data){
    const root=el('film-book');if(!root)return;
    const f=data?.film;
    if(filmOwner!==data?.character_id){filmTab='all';filmPage=0;filmOwner=data?.character_id}
    const rows=f?.entries||[],list=pageFilms(rows,filmTab,filmPage);
    filmPage=list.page;
    const tag=JSON.stringify([filmOwner,f?.enabled,f?.profile,f?.custom,f?.seconds,f?.daily,f?.used,f?.source,f?.learning,data?.enabled,data?.attempts,
      !!(data?.video_active||data?.video_queue),filmTab,list,rows.length,rows.filter(x=>x.favorite).length,rows.filter(x=>x.rating).length]);
    if(root._tag===tag)return;
    root._tag=tag;root.replaceChildren();if(!f)return;
    const add=(kind,label,node=root)=>{const child=document.createElement(kind);child.textContent=label;node.append(child);return child};
    const button=(label,fn,node=root)=>{const b=add('button',label,node);b.type='button';b.onclick=()=>{if(data.character_id===selectedId)fn()};return b};
    const locked=!!(data.video_active||data.video_queue);
    const bar=()=>{const b=add('div','');b.className='fb-row';return b};
    const remaining=Math.max(0,f.daily-(f.used??data.attempts??0));
    const quota=add('strong',(f.custom?'今日视频剩余 ':'今日共用剩余 ')+remaining+' / '+f.daily+' 次');
    quota.className='fb-quota';quota.dataset.low=String(remaining<=1);
    const modes=bar();
    for(const [id,name] of [['eco','节能 3 分钟'],['standard','标准 15 分钟'],['immersive','沉浸 60 分钟']]){
      button(name,async ()=>{if(await window.cityLifeConfirm('变更每天尝试上限？当日已用次数保留，原有联网和模型授权不变。'))syncPhone('video_profile',id)},modes).disabled=locked||!data.enabled||(!f.custom&&f.profile===id);
    }
    add('p','当前每条最多 '+(f.seconds||90)+' 秒，网页每天最多两次。切换预设后每条恢复 90 秒。手记只在本机保存，实播满 6 秒收录。');
    button(f.enabled?'暂停手记':'开启手记',()=>syncPhone(f.enabled?'journal_off':'journal_on')).disabled=!f.enabled&&!data.enabled;
    add('small','自动选片来源');const feeds=bar();
    for(const [id,label] of [['search','兴趣搜索'],['home','公开首页'],['popular','热门'],['related','相关推荐']]){
      button(label,async ()=>{if(id==='search'||await window.cityLifeConfirm('允许读取公开候选？相关推荐会把最近视频的 BV 号提交给 B 站。'))syncPhone('film_source',id)},feeds).disabled=locked||!data.enabled||f.source===id;
    }
    button(f.learning?'停止从手记学习':'从手记学习兴趣',async ()=>{if(f.learning||await window.cityLifeConfirm('允许根据近期手记形成兴趣？个人评分与批注不会参与。'))syncPhone('film_learning',!f.learning)}).disabled=locked||!data.enabled||!f.enabled;
    add('p','学习参考伙伴评分、收藏和重看次数。开启明日灵感后可影响空闲安排。个人评分与批注不参与。');
    add('p','管理员私聊 /citylife bili 帮助 可查看登录、关注、热评和分享选项。');
    button('清空手记' ,async ()=>{if(await window.cityLifeConfirm('清空所有本机观影手记与评分？'))syncPhone('journal_clear')});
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
      },card).disabled=locked||!data.enabled||remaining===0;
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
      button('删除',async ()=>{if(await window.cityLifeConfirm('删除这条手记？'))syncPhone('journal_delete',{key})},card);
    }
  }
  const shops=el("bookstores"),shopNames={wx:"微信读书",fq:"番茄小说",qd:"起点读书"};
  const windowInfo=el("reading-window-info");
  function readingLocal(){
    const target=window.cityLifeV2Target();
    if(!target?.serverId)return false;
    const url=new URL(target.baseUrl||"/",location.href);
    if(url.protocol!=="http:"||!["127.0.0.1","localhost","[::1]"].includes(url.hostname))return false;
    if(window.origin!=="null"&&url.origin===location.origin&&window.top===window)return true;
    const link=new URL("/panel/",url.origin);
    link.hash="reading="+encodeURIComponent(selectedId);
    const jump=bookNode("a","打开本机书城");
    jump.href=link.href;jump.target="_blank";jump.rel="noopener noreferrer";
    windowInfo.replaceChildren(jump,bookNode("p","若未跳转，请复制到本机浏览器："+link.href));
    return false;
  }
  async function openReading(site,url){
    const cid=selectedId,target=window.cityLifeV2Target(),name=companionName(cid)||cid;
    if(!readingLocal()){
      if(!windowInfo.childElementCount)windowInfo.textContent="请连接本机城市服务。";
      windowInfo.scrollIntoView({block:"nearest"});return;
    }
    if(!await window.cityLifeConfirm("为"+name+"打开"+shopNames[site]+"独立 Edge 窗口？登录资料保存在这台电脑，阅读可能影响该账号的历史和推荐。"))return;
    windowInfo.textContent="正在请求打开…";
    try{
      const res=await fetch(target.baseUrl+"/api/v2/bookstores",{method:"POST",credentials:"omit",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify({op:"window",cid,site,url}),signal:AbortSignal.timeout(6000)});
      if(!res.ok)throw Error();
      const data=await res.json();
      if(cid!==selectedId||target!==window.cityLifeV2Target())return;
      windowInfo.textContent=data.requested?name+" · 已请求打开"+shopNames[site]+"。登录状态以官网为准。":
        ({offline:"请先开启数字生活和联网。",edge:"无法启动 Edge，请检查本机安装。",busy:"请等两秒再打开。"}[data.error]||"未能打开");
    }catch{if(cid===selectedId)windowInfo.textContent="请在本机城市面板重试。"}
  }
  el("reading-login").onclick=()=>openReading(el("reading-platform").value);
  const reviews=el("reading-reviews"),sheets=el("review-sheets"),feedback=el("review-status");
  let reviewTicket=0;
  function clearReviews(){
    reviewTicket++;sheets.replaceChildren();feedback.textContent="";
    reviews.open=false;
  }
  async function reviewCall(action="list",args={}){
    if(!readingLocal()){
      clearReviews();windowInfo.scrollIntoView({block:"nearest"});return;
    }
    const cid=selectedId,ticket=++reviewTicket,target=window.cityLifeV2Target();
    const current=()=>ticket===reviewTicket&&cid===selectedId&&target===window.cityLifeV2Target()&&reviews.open&&shops.open;
    feedback.textContent="正在核对阅读授权…";sheets.replaceChildren();
    try{
      const res=await fetch("/api/v2/bookstores",{method:"POST",cache:"no-store",credentials:"omit",redirect:"error",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify({cid,op:"review",action,...args}),signal:AbortSignal.timeout(6000)});
      if(!res.ok)throw Error();
      const data=await res.json();
      if(!current())return;
      feedback.textContent=data.model?"已识别自主娱乐模型 · "+data.model.slice(0,6):"未配置可用的自主娱乐模型，仍可本机阅读。";
      for(const item of data.items){
        const row=document.createElement("article");
        row.append(bookNode("strong",item.title),bookNode("small",item.changed?"模型已变化，请重新授权":item.enabled?"AI 已开启":"仅本机"));
        const edit=async (enabled,echo)=>{
          if(!current())return;
          if(enabled&&!await window.cityLifeConfirm("为"+(companionName(cid)||cid)+"的「"+item.title+"」启用读后感？每次向当前娱乐模型发送最多 800 字正文和喜好分类。请确认有权分享。"+(echo?"值得记住时还会向本机情绪插件发送固定摘要。":"")))return;
          reviewCall("set",{key:item.key,model:data.model,enabled,echo});
        };
        const toggle=bookNode("button",item.enabled||item.changed?"关闭授权":"开启 AI 感想",()=>edit(!item.enabled&&!item.changed,false));
        toggle.disabled=!data.model&&!item.changed;
        row.append(toggle);
        if(item.enabled)row.append(bookNode("button",item.echo?"关闭情绪记忆":"开启情绪记忆",()=>edit(true,!item.echo)));
        for(const entry of item.rows){
          const note=bookNode("div","");
          note.append(bookNode("small",(entry.title||"")+" · 第 "+entry.page+" 段 · "+entry.at.slice(0,16).replace("T"," ")),
            bookNode("p",entry.error||entry.label+" · "+entry.comment));
          if(entry.receipt)note.append(bookNode("small","情绪记忆 · "+entry.receipt));
          else if(!entry.error)note.append(bookNode("small",entry.remember?"本次未投递":"伙伴选择不记入情绪记忆"));
          row.append(note);
        }
        sheets.append(row);
      }
    }catch{if(current())feedback.textContent="暂时无法读取，请刷新并核对模型与书籍授权。"}
  }
  reviews.ontoggle=()=>{if(reviews.open)reviewCall();else clearReviews()};
  el("review-refresh").onclick=()=>reviewCall();
  el("review-clear").onclick=async ()=>{if(await window.cityLifeConfirm("关闭当前伙伴全部 AI 阅读授权并清空本栏感想？不会删除原书或已送达的情绪记忆。"))reviewCall("clear")};
  const shelf=el("wx-shelf"),wxKey=el("wx-key"),wxResult=el("wx-result");
  let wxTicket=0;
  function clearShelf(){
    wxTicket++;wxKey.value="";wxResult.textContent="";
    el("wx-books").replaceChildren();el("wx-load").disabled=false;
  }
  function closeShelf(){
    shelf.open=false;clearShelf();el("wx-controls").hidden=true;el("wx-profile").textContent="";
  }
  window.addEventListener("pagehide",closeShelf);
  document.addEventListener("visibilitychange",()=>{if(document.hidden)clearShelf()});
  el("wx-clear").onclick=clearShelf;
  async function wxQuery(op){
    if(!readingLocal()){
      closeShelf();windowInfo.scrollIntoView({block:"nearest"});return;
    }
    const target=window.cityLifeV2Target(),cid=selectedId;
    const req={op,cid},status=op==="wxStatus";
    if(!status)req.key=wxKey.value.trim();
    clearShelf();
    const ticket=wxTicket,info=status?el("wx-profile"):wxResult;
    const current=()=>ticket===wxTicket&&cid===selectedId&&target===window.cityLifeV2Target()&&shops.open&&shelf.open;
    el("wx-load").disabled=true;info.textContent=status?"正在检查独立资料…":"正在向微信读书验证…";
    try{
      const res=await fetch("/api/v2/bookstores",{method:"POST",credentials:"omit",cache:"no-store",redirect:"error",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify(req),signal:AbortSignal.timeout(13000)});
      if(!res.ok)throw Error();
      const data=await res.json();
      if(!current())return;
      if(status){
        info.textContent=(data.profile===true?"已创建独立 Edge 资料":data.profile===false?"尚未创建独立资料":"无法检查独立资料")+" · 登录状态请在官网确认";
        return;
      }
      if(data.error){
        info.textContent=({offline:"请开启数字生活和联网。",invalid:"请填写有效密钥。",rejected:"接口未授权，请核对密钥或授权状态。",format:"未识别书架格式。"}[data.error]||"未能访问微信读书，请稍后重试。");return;
      }
      info.textContent="本次接口授权有效 · 显示 "+data.rows.length+" 条非私密书目（最多 50 条，不含专辑和文章收藏）。点书名在官网阅读。";
      for(const b of data.rows){
        const card=b.url?shopRow(b,false):bookNode("article",b.title+" · 暂无网页链接");
        if(b.author)card.append(bookNode("small",b.author));
        el("wx-books").append(card);
      }
    }catch{if(current())info.textContent="连接失败，请在本机书城重试。"}
    finally{if(current())el("wx-load").disabled=false}
  }
  shelf.ontoggle=()=>{
    if(!shelf.open){clearShelf();el("wx-controls").hidden=true;return}
    el("wx-controls").hidden=!readingLocal();
    wxQuery("wxStatus");
  };
  el("wx-load").onclick=()=>wxQuery("wxShelf");
  let shopTicket=0;
  function resetShops(){
    clearReviews();
    closeShelf();
    windowInfo.replaceChildren();
    shopTicket++;
    shops.open=false;
    el("watch-input").value="";el("watch-info").textContent="";el("watch-import").open=false;
    for(const key of ["shop-status","shop-results","shop-saved"])el(key).replaceChildren();
    for(const key of ["shop-title","shop-url"])el(key).value="";
  }
  function shopRow(b,saved){
    const card=document.createElement("article");
    const link=bookNode("button",b.title,()=>openReading(b.site,b.url));link.className="book-launch";
    const action=bookNode("button",saved?"移除":"加入想读",()=>shopRequest(saved?"remove":"save",{title:b.title,url:b.url}));
    const copy=bookNode("button","复制链接",async()=>{
      try{await navigator.clipboard.writeText(b.url);copy.textContent="已复制"}
      catch{const field=document.createElement("input");field.value=b.url;field.readOnly=true;card.append(field);field.select()}
    });
    card.append(link,bookNode("small",shopNames[b.site]),copy,action);
    if(saved&&["fq","qd"].includes(b.site)){
      const w=b.watch;
      const run=op=>{
        if(["check","track"].includes(op)&&!readingLocal()){
          windowInfo.scrollIntoView({block:"nearest"});return;
        }
        shopRequest(op,{url:b.url,last:w?.last});
      };
      if(w){
        const msg=bookNode("div",(w.unread?"最新章有变化 · ":"")+(w.last||"待建立基线")+
          (w.failed?" · 暂未取得最新章":w.checked?" · "+new Date(w.checked*1000).toLocaleString():""));
        msg.className=w.unread?"watch-line changed":"watch-line";
        card.append(msg,bookNode("button","检查更新",()=>run("check")));
        if(w.unread)card.append(bookNode("button","知道了",()=>run("ack")));
      }
      card.append(bookNode("button",w?"取消追更":"开启追更",()=>run(w?"untrack":"track")));
    }
    return card;
  }
  async function shopRequest(op,args={}){
    const cid=selectedId,target=window.cityLifeV2Target(),ticket=++shopTicket;
    const status=el("shop-status"),results=el("shop-results"),saved=el("shop-saved");
    const current=()=>ticket===shopTicket&&cid===selectedId&&target===window.cityLifeV2Target()&&shops.open;
    status.textContent=op==="discover"?"正在查找公开书目…":"正在更新…";
    if(op==="discover")results.replaceChildren();
    try{
      if(!target?.serverId)throw Error();
      const response=await fetch(target.baseUrl+"/api/v2/bookstores",{method:"POST",cache:"no-store",credentials:"omit",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},
        body:JSON.stringify({cid,op,...args})});
      if(!response.ok)throw Error();
      const data=await response.json();
      if(!current())return;
      if(data.error){
        status.textContent=data.error==="full"?"每位伙伴最多追更 5 本。":data.error==="offline"?"请先开启数字生活和联网。":"暂未取得公开书目，可手动添加书籍链接。";
        return;
      }
      if(data.rows){
        results.replaceChildren(...data.rows.map(b=>shopRow(b,false)));
        status.textContent=shopNames[args.site]+" · 按本机兴趣排序，同分按角色选取";
      }else{
        const picks=data.saved.filter(b=>b.watch?.unread),choice=data.saved.find(b=>b.url===data.pick);
        el("watch-info").textContent=(choice?"此刻想看《"+choice.title+"》 · ":"")+"追更 "+data.saved.filter(b=>b.watch).length+" / 5 · "+picks.length+" 条变化";
        saved.replaceChildren(...[...picks,...data.saved.filter(b=>!b.watch?.unread)].map(b=>shopRow(b,true)));
        if(op==="batch"){el("watch-input").value="";el("watch-import").open=false}
        status.textContent=data.notice==="cooldown"?"刚检查过，请至少间隔 1 分钟。":"想读 "+data.saved.length+" / 40 本";
        if(op==="save"&&args.manual){el("shop-title").value="";el("shop-url").value=""}
      }
    }catch{
      if(current())status.textContent="请检查本机连接、书名、官方书籍链接及收藏上限。";
    }
  }
  shops.ontoggle=()=>{if(shops.open)shopRequest("list");else resetShops()};
  for(const site of Object.keys(shopNames))el("shop-"+site).onclick=()=>shopRequest("discover",{site});
  el("watch-add").onclick=()=>{
    const lines=el("watch-input").value.trim().split(/\r?\n/).filter(s=>s.trim());
    const items=[];
    for(const line of lines){
      const m=line.trim().match(/^(.+?)\s+(https:\/\/\S+)$/);
      if(!m){el("shop-status").textContent="请逐行填写书名、空格和 HTTPS 书页链接。";return}
      items.push({title:m[1],url:m[2]});
    }
    if(!items.length||items.length>20){el("shop-status").textContent="一次可添加 1 到 20 本。";return}
    shopRequest("batch",{items});
  };
  el("shop-add").onclick=()=>shopRequest("save",{title:el("shop-title").value.trim(),url:el("shop-url").value.trim(),manual:true});
  let bookEpoch=0;
  const libraryBox=el("local-library"),listBox=el("book-list"),reader=el("book-reader");
  function closeLibrary(){
    bookEpoch++;
    libraryBox.open=false;
    reader.replaceChildren();listBox.replaceChildren();
    el("book-file").value="";
    el("book-info").textContent="";
  }
  function bookNode(tag,value,fn){
    const n=document.createElement(tag);n.textContent=value;
    if(fn){n.type="button";n.onclick=fn}
    return n;
  }
  async function books(op,key="",page,file,enabled){
    const cid=selectedId,target=window.cityLifeV2Target(),ticket=++bookEpoch;
    const current=()=>ticket===bookEpoch&&cid===selectedId&&target===window.cityLifeV2Target();
    const info=el("book-info");
    info.textContent="正在打开书架…";
    try{
      if(!target?.serverId)throw Error();
      const body={cid,op,key,page,enabled};
      if(file){
        if(file.size>4194304||!file.size||!/[.](txt|epub)$/i.test(file.name))throw Error();
        body.name=file.name;
        body.data=await new Promise((ok,no)=>{
          const r=new FileReader();r.onerror=no;r.onload=()=>ok(r.result.split(",")[1]);r.readAsDataURL(file)
        });
      }
      if(!current())return;
      const resp=await fetch(target.baseUrl+"/api/v2/local-books",{method:"POST",cache:"no-store",credentials:"omit",
        headers:{"Content-Type":"application/json","X-CityLife-Server-Id":target.serverId},body:JSON.stringify(body)});
      if(!resp.ok)throw Error();
      const data=await resp.json();
      if(!current())return;
      listBox.replaceChildren();reader.replaceChildren();
      info.textContent=data.books.length?"已收藏 "+data.books.length+" / 20 本":"书架还是空的，选一本书开始吧。";
      const echo=bookNode("button",data.echo?"阅读情绪联动 · 已开":"阅读情绪联动 · 已关",async ()=>{
        if(!current())return;
        if(!data.echo&&!await window.cityLifeConfirm("喜欢时向本机情绪插件发送固定摘要，不发送书名或正文。与数字生活共用每日额度，是否开启？"))return;
        books("echo","",undefined,undefined,!data.echo);
      });
      const prefs=Object.entries(data.weights||{}).filter(([,n])=>n).map(([t,n])=>t+(n>0?" +":" ")+n);
      listBox.append(echo,bookNode("p",prefs.length?"阅读倾向 · "+prefs.join("  "):"阅读倾向 · 等待更多阅读"));
      for(const b of data.books){
        const row=document.createElement("div");
        row.append(bookNode("button",b.name+" · "+(b.page+1)+"/"+b.count,()=>books("open",b.key)),
          bookNode("button","移除",async ()=>{if(await window.cityLifeConfirm("移除本角色的《"+b.name+"》及进度？"))books("remove",b.key)}));
        const box=document.createElement("section");
        box.className="follow-book";
        const toggle=bookNode("button",b.parked?"恢复追读":b.follow?"暂停追读":"允许追读",()=>{
          if(!current())return;
          toggle.disabled=true;
          books("follow",b.key,undefined,undefined,!b.follow);
        });
        const done=b.readCount>=b.count;
        const label=done?"已读完":b.parked?"已搁置":b.follow?(b.readCount?"追读中":"候选"):(b.readCount?"已暂停":"未授权");
        const status=bookNode("small","伙伴 · "+label+" · "+b.readCount+"/"+b.count+" 页");
        box.append(row,status);
        if(!done)box.append(toggle);
        if(b.comment)box.append(bookNode("p","短评 · "+b.comment));
        if(b.excerpt)box.append(bookNode("p","上次读到「"+b.excerpt+"」"));
        listBox.append(box);
      }
      const b=data.current;
      if(b){
        const nav=document.createElement("div");
        for(const [label,step] of [["上一页",-1],["下一页",1]]){
          const btn=bookNode("button",label,()=>books("open",b.key,b.page+step));
          btn.disabled=b.page+step<0||b.page+step>=b.count;nav.append(btn);
        }
        const share=bookNode("button","把这页交给伙伴",async ()=>{
          if(!current()||paneOwner?.cid!==cid||paneOwner.target!==target)return;
          if(!await window.cityLifeConfirm("将当前页复制到口袋小说？可能替换旧缓存，开启自主阅读时可能发送本页给配置的模型。"))return;
          share.disabled=true;
          writePane(paneOwner,"novel",{action:"import_txt",title:b.name.slice(0,90)+" · 第"+(b.page+1)+"页",text:b.text},info,()=>"已复制到口袋小说");
        });
        const header=document.createElement("div");
        header.className="reader-top";
        header.append(bookNode("strong",b.name+" · "+(b.page+1)+"/"+b.count),
          bookNode("button","收起正文 ▴",()=>reader.replaceChildren()));
        const body=bookNode("p",b.text);
        body.className="reader-body";
        reader.append(share,header,body,nav);
        reader.scrollIntoView({block:"nearest"});
      }
    }catch{if(current())info.textContent="请检查本机连接或文件格式。每只限 20 本，单本不超过 4 MB。"}
  }
  libraryBox.ontoggle=()=>{if(libraryBox.open)books("list");else closeLibrary()};
  el("book-file").onchange=e=>{const f=e.target.files[0];e.target.value="";if(f)books("import","",undefined,f)};
  async function syncPhone(action = "read", shelfArg = null) {
    void syncWallpaper();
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
      if (action === "mail_daily_limit") {
        if (el("pocket-mail-limit")) delete el("pocket-mail-limit").dataset.dirty;
        showToast("每日私聊条数上限已保存");
      }
      phoneTarget = target;
      if(action==="note_add") el("pocket-input").value="";
      if(action==="forget"){
        paneOwner=null;
        stopDouyinPoll();
        el("douyin-box").replaceChildren();
        if(bay.dataset.pane==="douyin")loadDouyin();
      }
      renderPhone(data);
      if(readingJump===selectedId&&data.character_id===selectedId){
        readingJump=null;showDevice(false);openPane("novel");
        shops.open=true;requestAnimationFrame(()=>shops.scrollIntoView({block:"center"}));
      }else if(identityJump===selectedId&&data.character_id===selectedId){
        identityJump=null;
        showDevice(false);openPane("video");
        requestAnimationFrame(()=>el("bili-mode").scrollIntoView({block:"center"}));
      }else if(action!=="read"&&el("video-trial").open&&bay.dataset.pane==="video")biliMode("read");
      if(gallery.open&&["note_add","note_delete","journal_clear","journal_delete","journal_off"].includes(action))loadAlbum(albumPage);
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
  el("phone-reflect").addEventListener("change", async e => {
    if(e.target.checked&&!await window.cityLifeConfirm("允许将本角色今后阅读的公开网页摘录和主题发送给主端所选云端模型？可能计费，可随时关闭。")){e.target.checked=false;return}
    syncPhone(e.target.checked?"reflect_on":"reflect_off",e.target.checked?phoneData.read_scope:null)
  });
  el("phone-online").addEventListener("change", e => syncPhone(e.target.checked ? "online" : "offline"));
  el("phone-topic").addEventListener("change", () => syncPhone("topic"));
  el("phone-forget").addEventListener("click", async () => {
    if (await window.cityLifeConfirm("清除当前角色的数字生活记录、收藏、兴趣分、主题暂停设置及游戏存档？本地藏书和手动页码保留，追读授权、摘录和伙伴进度会清除。想读清单会清除，手填兴趣会保留。")) syncPhone("forget");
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

  window.cityLifeOpenPresenceApp = () => {
    setTab("digital");
    showDevice(false, false);
    openPane("presence");
  };

  function setTab(name,homeSnapshot=null) {
    if(name!=="digital"){
      if(bay.dataset.device==="phone")openPane("home");
      if(bay.dataset.device==="tv")window.cityLifeTv?.closePlayer();
      closeExternalViews();
      el("notice-center").open=false;
    }
    if(name!=="digital" && materialsBox.open)closeMaterials();
    document.querySelectorAll(".tab").forEach((tab) => { const active = tab.dataset.tab === name; tab.classList.toggle("is-active", active); tab.setAttribute("aria-selected", String(active)); });
    document.querySelectorAll(".tab-panel").forEach((panel) => { panel.hidden = panel.id !== `tab-${name}`; panel.classList.toggle("is-active", !panel.hidden); });
    syncLifeNav(name);
    syncHomeScene(name === "home");
    if (name !== "digital") window.CityLifeVoiceApp?.stop();
    else if (bay.dataset.device === "phone" && bay.dataset.pane === "voice") window.CityLifeVoiceApp?.refresh();
    if (name === "digital" || name === "settings") syncPhone();
    if (name === "settings") loadApiCenter();
    if (name === "home") {
      returnHome.hidden=true;
      savedHomeView=null;
      const refresh=loadHome();
      const version=homeVersion;
      if (homeSnapshot) refresh.then(()=>{
        if (version===homeVersion && !homePanel.hidden)
          window.CityLifeHomeScene?.restoreViewSnapshot(homeSnapshot);
      });
    }
    if (name === "places" && window.cityLifeV2Target()?.serverId) {
      loadPlaces().catch(error => { el("places-message").textContent = error.message; });
    }
    if (name === "map") requestAnimationFrame(resize);
    else layers.release();
    if (["owner", "economy", "transports"].includes(name)) loadManagement(name);
  }

  function setCollapsed(collapsed) {
    el("widget-content").hidden = collapsed;
    syncHomeScene();
    document.querySelector(".app-shell").classList.toggle("is-collapsed", collapsed);
    el("toggle-window").textContent = collapsed ? "展开小窗" : "收起成一条";
    el("toggle-window").setAttribute("aria-expanded", String(!collapsed));
    try { localStorage.setItem("city-life-collapsed", String(collapsed)); } catch (_error) { /* private browsing */ }
    if (!collapsed) requestAnimationFrame(resize);
    else layers.release();
  }

  el("toggle-window").addEventListener("click", () => setCollapsed(!el("widget-content").hidden));
  document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => setTab(tab.dataset.tab)));

  // 一级生活分组 + 页内二级分段：保留原有 .tab/data-tab 切换，只负责把当前分组对应的二级标签显示出来。
  const lifeNavGroups = {
    city: {main: "map", tabs: ["map", "home", "places"]},
    today: {main: "status", tabs: ["status"]},
    digital: {main: "digital", tabs: ["digital"]},
    life: {main: "economy", tabs: ["economy", "starpost", "owner", "transports"]},
    settings: {main: "settings", tabs: ["settings"]},
  };
  const lifeNavLast = {city: "map", today: "status", digital: "digital", life: "economy", settings: "settings"};
  const lifeNavGroupOf = (name) => Object.keys(lifeNavGroups).find((group) => lifeNavGroups[group].tabs.includes(name)) || "city";
  function syncLifeNav(name) {
    const group = lifeNavGroupOf(name);
    lifeNavLast[group] = name;
    document.querySelectorAll(".life-nav-btn").forEach((btn) => {
      const on = btn.dataset.group === group;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
    let visible = 0;
    document.querySelectorAll(".tabs .tab").forEach((tab) => {
      const show = lifeNavGroupOf(tab.dataset.tab) === group;
      tab.hidden = !show;
      if (show) visible++;
    });
    const tabsBar = document.querySelector(".tabs");
    if (tabsBar) tabsBar.classList.toggle("is-single", visible <= 1);
  }
  document.querySelectorAll(".life-nav-btn").forEach((btn) => btn.addEventListener("click", () => {
    const group = btn.dataset.group;
    const current = document.querySelector(".tabs .tab.is-active")?.dataset.tab;
    if (lifeNavGroupOf(current) === group) return;
    setTab(lifeNavLast[group] || lifeNavGroups[group].main);
  }));
  syncLifeNav(document.querySelector(".tabs .tab.is-active")?.dataset.tab || "map");

  // 今日页：明日剧本 / 本周回顾 分段切换。
  document.querySelectorAll(".seg-control .seg-btn").forEach((btn) => btn.addEventListener("click", () => {
    const more = btn.dataset.more;
    document.querySelectorAll(".seg-control .seg-btn").forEach((other) => {
      const on = other === btn;
      other.classList.toggle("is-active", on);
      other.setAttribute("aria-selected", String(on));
    });
    if (el("tomorrow-card")) el("tomorrow-card").hidden = more !== "tomorrow";
    if (el("week-card")) el("week-card").hidden = more !== "week";
  }));

  // 地图图例默认收起为小胶囊，点击展开/收起。
  const legendToggle = el("map-legend-toggle");
  if (legendToggle) legendToggle.addEventListener("click", () => {
    const legend = el("map-legend");
    if (!legend) return;
    const open = legend.hidden;
    legend.hidden = !open;
    legendToggle.setAttribute("aria-expanded", String(open));
    legendToggle.classList.toggle("is-open", open);
    draw();
  });
  function switchCharacter(characterId) {
    if (selectedId === characterId) return;
    travelQueryVersion++;
    selectedId = characterId;
    resetShops();
    closeLibrary();
    window.CityLifeStickers?.refresh();
    if (bay.dataset.window === "draw") window.cityLifeDraw?.refresh();
    if (bay.dataset.window === "creator") window.cityLifeCreator?.refresh();
    phoneVersion++; phoneBusy = false; phoneTarget = null; renderPhone(null);
    el("character").value = selectedId;
    window.CityLifeOpenReader?.refresh();
    selectedPoiId = null;
    economyData = null;
    careerData = null;
    walletPanel.reset();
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
    window.cityLifeApiCenter?.reset();
    phoneVersion++; phoneBusy=false; phoneTarget=null; renderPhone(null);
    world.reset();
    window.CityLifeHomeScene?.destroy();
    homePanel.replaceChildren();
    returnHome.hidden=true;
    savedHomeView=null;
    el("place-create").reset();
    placesBase = null;
    placesVersion++;
    el("places-list").replaceChildren();
    connectionVersion++;
    if(["tavern","trpg"].includes(bay.dataset.window)) openPane("library");
    resolvedDestination = null;
    ownerSchedule = economyData = careerData = transportData = null;
    el("festival-form").hidden=true;
    el("festival-rows").replaceChildren();
    planRetries.clear();
    renderPlanRetries();
    el("unlocked-transports").replaceChildren();
    managementVersion++;
    walletPanel.reset();
    renderCareerPanel();
    await refresh();
    const active = document.querySelector(".tab.is-active")?.dataset.tab;
    if (["owner", "transports"].includes(active)) loadManagement(active);
  });
  el("refresh").addEventListener("click", () => refresh(true));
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
    if (dragged) { draw(); return; }
    const {x, y, hit} = hitAt(event), p = projection();
    const nx = (x - p.x) / p.s, ny = (y - p.y) / p.s;
    if (hit && !hit.isShop) { selectedPoiId = hit.poi.poi_id; openPoiDialog(hit.poi.norm_x, hit.poi.norm_y, hit.poi); }
    else if (el("add-poi-toggle").checked && nx >= 0 && nx <= 1000 && ny >= 0 && ny <= 1000) openPoiDialog(nx, ny);
    else { selectedPoiId = hit?.poi.shop_id || null; draw(); }
  });
  const cancelGesture = () => {
    const moving = gesture?.dragged;
    gesture = null;
    canvas.classList.remove("is-dragging");
    if (moving) draw();
  };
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
        el("week-content").replaceChildren(
          albumNode("strong",companionName(summary.character_id)+" · 本周足迹"),
          albumNode("p","新地方 "+summary.stats.new_spots+" 个 · 常去 "+(summary.stats.top_poi||"暂无")),
          ...(summary.highlights||[]).map(line=>albumNode("p",line)),
          albumNode("small",(summary.places||[]).slice(0,8).join(" · ")));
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
  el("image-backend")?.addEventListener("change", syncComfySubsettings);
  el("plan-with-images")?.addEventListener("change", (event) => {
    postJson("/settings", {patch: {prepare_images_with_plan: Boolean(event.target.checked)}}).catch(() => {});
  });
  el("save-profiles")?.addEventListener("click", saveSettings);
  el("save-settings").addEventListener("click", saveSettings);
  const eventRows=el("festival-rows");
  function addFestival(item={}) {
    if(eventRows.childElementCount>=64)return showToast("最多添加 64 个节日或生日");
    const row=document.createElement("div");
    row.className="festival-item";
    row.replaceChildren(el("static-row").content.cloneNode(true));
    for(const field of row.querySelectorAll("[name]"))if(item[field.name]) field.value=item[field.name];
    row.querySelector("button").onclick=()=>row.remove();
    eventRows.append(row);
  }
  function showFestivals(settings) {
    el("festival-form").hidden=false;
    el("festival-enabled").checked=settings.enabled;
    el("festival-builtins").checked=settings.builtins;
    el("festival-presets").textContent=settings.preset.join("　");
    el("festival-result").textContent="";
    eventRows.replaceChildren();
    settings.events.forEach(addFestival);
  }
  el("festival-add").onclick=()=>addFestival();
  el("festival-form").onsubmit=async event=>{
    event.preventDefault();
    const version=connectionVersion, status=el("festival-result"), fields=el("festival-fields");
    if(fields.disabled)return;
    const events=Array.from(eventRows.children,row=>Object.fromEntries(
      Array.from(row.querySelectorAll("[name]"),f=>[f.name,f.value.trim()])));
    fields.disabled=true;
    status.textContent="正在保存…";
    try{
      const result=await postJson("/festivals",{events,enabled:el("festival-enabled").checked,builtins:el("festival-builtins").checked});
      if(version!==connectionVersion)return;
      showFestivals(result.festivals);
      status.textContent="已保存，下一次生成或审阅时生效。";
    }catch(error){if(version===connectionVersion)status.textContent="保存失败，请核对月日和名称。"+error.message;}
    finally{fields.disabled=false;}
  };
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
  refresh().then(()=>{
    if(location.hash.startsWith("#reading=")){
      const id=new URLSearchParams(location.hash.slice(1)).get("reading");
      if(!id||!Array.from(el("character").options).some(o=>o.value===id))return showToast("请手动选择对应伙伴");
      readingJump=id;switchCharacter(id);setCollapsed(false);setTab("digital");return;
    }
    if(!location.hash.startsWith("#bili="))return;
    const cid=new URLSearchParams(location.hash.slice(1)).get("bili");
    if(!cid||!Array.from(el("character").options).some(o=>o.value===cid))return showToast("未找到对应伙伴，请手动选择");
    identityJump=cid;
    switchCharacter(cid);
    setCollapsed(false);
    setTab("digital");
  });
  function pausePanel() {
    timers.splice(0).forEach(id => clearInterval(id));
    layers.release();
    cancelAnimationFrame(zoomFrame);
    animateZoom.target = null;
  }
  function resumePanel(sync = true) {
    if (document.hidden || timers.length) return;
    if (sync) { resize(); void refresh(); }
    timers.push(setInterval(()=>{ if (!el("refresh").disabled) void refresh(); },15000),
      setInterval(updateTripCountdown,1000), setInterval(pollBili,2500),
      setInterval(()=>{ if (el("real-qq").open) refreshQQ(); },5000));
  }
  document.addEventListener("visibilitychange",()=>document.hidden ? pausePanel() : resumePanel());
  window.addEventListener("pagehide",pausePanel);
  window.addEventListener("pageshow",()=>resumePanel());
  resumePanel(false);
})();



// Listening: opt in for the foreground music pane only.
(() => {
  const root=document.getElementById('music-live');
  if(!root)return;
  const get=key=>root.querySelector('[data-live="'+key+'"]');
  let epoch=0, timer, target, watch;
  const fmt=s=>Math.floor(s/60)+':'+String(Math.floor(s%60)).padStart(2,'0');
  const active=()=>root.closest('details')?.open && root.getClientRects().length>0 &&
    !document.hidden && window.cityLifeV2Target?.()===target;
  function draw(data) {
    const {state,title,artist,source,position,duration}=data;
    const progress=Number.isFinite(position)&&Number.isFinite(duration)&&duration>0;
    const labels={signal:'有声音',silent:'暂未检测到声音',playing:'播放中',paused:'已暂停',stopped:'已停止',ambiguous:'多个会话',unavailable:'等待播放',off:'未连接',error:'连接中断'};
    get('status').textContent=labels[state]||'不可用';
    const problem={unidentified:'检测到输出，未识别曲目',quiet:'播放器暂无声音',unsupported:'仅支持 Windows',missing:'请安装音乐扩展依赖',error:'读取失败，请重新连接'};
    const note=problem[source];
    get('title').textContent=title||note||({off:'和我一起听',ambiguous:'请保留一个播放会话',error:'请检查本地面板连接'}[state]||'暂无播放会话');
    get('artist').textContent=artist||(state==='off'?'开启后读取本机播放信息':source==='unidentified'?'暂不计时或生成听感':source==='quiet'?'请在客户端开始播放':note?'检查 Windows 音乐扩展':state==='unavailable'?'请检查播放器是否提供系统会话':'');
    get('mode').textContent=source==='file'?'本地曲库':source==='meter'?'兼容模式 · 仅检测输出':source==='media'?(data.hasMeter?'媒体会话 + 输出采样':'系统媒体会话'):'本机只读 · 不录音';
    get('time').textContent=progress?fmt(position)+' / '+fmt(duration):title?'进度不可用':'';
    get('progress').hidden=!progress;
    get('fill').style.width=progress?Math.min(100,100*position/duration)+'%':'0%';
    root.dataset.dim=String(['paused','silent','stopped'].includes(state));
    root.dataset.empty=String(!title);
  }
  const audio=root.querySelector('audio'), owner=()=>document.getElementById('city-pocket')?.dataset.owner;
  let cid='', token='', song='', tracks=new Map(), prefs={}, url, context, node, meter, samples=0, sum=0, peaks=0, previous=0, pending=0;
  const send=async(payload,to=target||window.cityLifeV2Target())=>{
    const r=await window.cityLifeV2Fetch('/api/v2/phone/music/live',{method:'POST',target:to,body:JSON.stringify(payload)});
    if(r.error)throw new Error(r.error);
    return r;
  };
  const note=s=>get('note').textContent=s;
  function renderPrefs(){
    for(const k of ['join','echo','independent'])get(k).checked=!!prefs[k];
    get('taste').value=prefs.taste||'neutral';
    get('like').textContent=prefs.independent?'收藏这首':'喜欢这次同听';
    get('wish').disabled=!tracks.size;
    get('wish').textContent=prefs.wishes?.includes(get('list').value)?'移出想听':'加入想听';
  }
  async function change(field,value){
    const user=owner(), dest=window.cityLifeV2Target(), seq=++pending;
    if(!user||!dest?.serverId)return;
    try{
      const r=await send({mode:'prefs',cid:user,field,value},dest);
      if(seq!==pending||owner()!==user||dest!==window.cityLifeV2Target())return;
      prefs=r.prefs;
      renderPrefs();
    }catch{renderPrefs();note('偏好未同步，请检查本机连接');}
  }
  let proof=null, retries=0;
  const recent=new Map();
  const clock=()=>new Date().toTimeString().slice(0,8);
  function showReceipt(){
    const key=owner();
    get('receipt').textContent=proof&&cid===key
      ? '同听中 · '+proof.start+' 开始 · '+evidence()
      : recent.get(key)||'等待开启 · 音乐页可见时同听，日常办公和通勤也可听';
  }
  function evidence(){
    const totals=[];
    if(proof.seconds)totals.push('已核实播放 '+fmt(proof.seconds));
    if(proof.estimated)totals.push('估计有声 '+fmt(proof.estimated)+'（非播放进度）');
    if(totals.length)return totals.join(' · ');
    if(proof.signal)return '已检测到播放器输出 · 无精确进度';
    return '尚无有效播放证据';
  }
  function explain(msg){
    if(msg==='等待白天的自由时段')return '当前活动不适合同听';
    if(msg==='设备忙')return '伙伴正在使用设备';
    return msg||'已离开音乐页或连接切换';
  }
  function stop(msg=''){
    if(proof){
      recent.set(cid,proof.start+' – '+clock()+' · '+evidence()+(proof.reactions?'\n'+proof.reactions:'')+'\n结束原因 · '+explain(msg));
    }
    proof=null;retries=0;showReceipt();
    ++epoch;
    if(token)send({mode:'stop',token},target).catch(()=>{});
    token=song='';
    clearTimeout(timer); clearInterval(watch); target=null;
    audio.pause();audio.removeAttribute('src');audio.load();audio.hidden=true;
    if(url)URL.revokeObjectURL(url);
    url=null;
    if(meter)meter.disconnect();
    if(node){node.disconnect();node.connect(context.destination);}
    meter=null;
    get('detected').textContent=intro;get('check').disabled=false;get('toggle').textContent='开启同听';
    get('toggle').setAttribute('aria-pressed','false');
    get('members').textContent=get('features').textContent='';
    for(const k of ['group','auto','input','analyze','list'])get(k).disabled=false;
    get('like').hidden=true;get('meterInfo').textContent='';
    draw({state:'off'});note(msg?explain(msg):'');
  }
  function forgetFiles(){
    tracks.clear();get('input').value='';get('list').replaceChildren();renderPrefs();
  }
  const intro='只检测所选客户端一次，不发起同听或写入记忆。';
  get('check').onclick=async()=>{
    if(target)return;
    const id=epoch,source=get('source').value;
    const dest=window.cityLifeV2Target?.();
    const line=get('detected');
    get('check').disabled=true;
    line.textContent='正在检查播放来源…';
    try{
      const r=await send({mode:'check',source},dest);
      if(id!==epoch||dest!==window.cityLifeV2Target())return;
      const issues={error:'检测失败，请重试',missing:'本机缺少音乐依赖',unsupported:'仅支持 Windows 客户端'};
      const presence=[r.installed===true?'已安装':r.installed===false?'未查到安装记录':'',
        r.running===true?'正在运行':r.running===false?'未检测到进程':''].filter(Boolean);
      const detail=issues[r.source]||(r.status==='ambiguous'?'发现多个同源会话，请只保留一个':
        [r.identified?'已识别曲目':'未识别曲目',r.progress?'有进度':'无进度',r.output?'有声音输出':'未检测到声音'].join(' · '));
      line.textContent=[...presence,r.status==='unavailable'&&r.source==='media'&&!r.identified?'等待播放会话':detail].join(' · ');
    }catch{if(id===epoch)line.textContent='请先连接本机城市服务';}
    finally{if(id===epoch)get('check').disabled=false;}
  };
  get('source').onchange=()=>{
    get('diagnostics').hidden=get('source').value==='file';
    get('detected').textContent=intro;
    stop();forgetFiles();get('files').hidden=get('source').value!=='file';
  };
  get('input').onchange=async()=>{
    const id=++epoch, files=Array.from(get('input').files);
    tracks.clear();get('list').replaceChildren();
    if(files.length>60)return note('一次最多选择 60 首');
    try{
      for(const f of files){
        const data=await new Blob([f.slice(0,65536),f.slice(-65536),String(f.size)]).arrayBuffer();
        const key=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),x=>x.toString(16).padStart(2,'0')).join('');
        if(epoch!==id)return;
        if(!tracks.has(key))get('list').add(new Option(f.name,key));
        tracks.set(key,f);
      }
      note('');renderPrefs();
    }catch{forgetFiles();note('无法识别曲库，请从本机面板打开');}
  };
  get('list').onchange=renderPrefs;
  get('wish').onclick=()=>change('wish',get('list').value);
  get('forget').onclick=()=>{stop();change('forget');};
  for(const k of ['join','echo','independent','taste'])get(k).onchange=()=>change(k,k==='taste'?get(k).value:get(k).checked);
  get('like').onclick=async()=>{
    const id=epoch;
    try{
      const liked=song;
      const r=await send({mode:'like',token,song});
      if(id===epoch&&song===liked)note(r.independent?'已收藏 · 不改变伙伴的判断':r.reserved?'喜欢已保存 · 情绪联动 '+(r.delivery||'等待确认'):'喜欢已保存 · 联动关闭或已达今日限额');
    }catch(e){if(id===epoch)note(e.message);}
  };
  function measure(id){
    if(epoch!==id||!meter)return;
    if(!audio.paused&&!audio.seeking&&audio.readyState>=3){
      const buf=new Float32Array(meter.fftSize);
      meter.getFloatTimeDomainData(buf);
      const rms=Math.sqrt(buf.reduce((a,b)=>a+b*b,0)/buf.length);
      if(rms>previous*1.7&&rms>.04)peaks++;
      previous=rms;sum+=Math.min(1,rms*5);samples++;
      if(samples%10===0)get('features').textContent='相对强度 '+Math.round(100*sum/samples)+'% · 明显起伏 '+peaks+' 次';
    }
    setTimeout(()=>measure(id),100);
  }
  async function poll(id){
    if(epoch!==id)return;
    if(!active()||cid!==owner())return stop();
    const local=!!url;
    try{
      const r=await send({mode:'pulse',token,song,playing:local&&!audio.paused&&!audio.seeking&&audio.readyState>=3,
        position:audio.currentTime,level:meter&&samples?Math.min(1,previous):null,energy:meter&&samples>=30?sum/samples:null});
      if(id!==epoch)return;
      if(!active()||cid!==owner())return stop();
      if(retries)note('');
      retries=0;
      if(song!==r.song){
        proof.previous=proof.lastEstimate=0;
        note('');
      }
      song=r.song;
      const data=local?{title:tracks.get(song).name,source:'file',state:audio.paused?'paused':'playing',position:audio.currentTime,duration:audio.duration}:r.snapshot;
      if(['error','missing','unsupported'].includes(data.source)){stop('请检查系统媒体会话或音乐依赖');return;}
      draw(data);
      proof.reactions=r.members.filter(x=>x.opinion).map(x=>x.name+' · '+x.opinion).join('\n');
      const secs=r.members[0].seconds;
      proof.seconds+=Math.max(0,secs-proof.previous);
      proof.previous=secs;
      const est=r.members[0].estimated||0;
      proof.estimated+=Math.max(0,est-proof.lastEstimate);
      proof.lastEstimate=est;
      if(data.state==='signal')proof.signal=true;
      showReceipt();
      get('members').textContent=r.members.map(x=>x.name+' · '+(x.reason||((x.seconds||x.estimated)?['已加入',x.seconds?'本曲进度 '+fmt(x.seconds):'',x.estimated?'估计有声 '+fmt(x.estimated):''].filter(Boolean).join(' · '):'已加入 · 等待播放证据'))+(!x.reason&&x.opinion?' · '+x.opinion:'')).join('\n');
      get('like').hidden=!song||secs+est<5;
      get('meterInfo').textContent=(data.source==='meter'||data.hasMeter)?[r.dynamics,prefs.independent?'采样约 6 秒后陆续显示感受':est+secs<5?'累计估计有声 5 秒后可点喜欢':'点击喜欢可按联动设置记录本次反馈'].filter(Boolean).join(' · '):prefs.independent&&!meter?'缺少强弱采样，只显示同听状态':''; 
      timer=setTimeout(()=>poll(id),1250);
    }catch(e){
      if(id!==epoch)return;
      if(!local&&active()&&cid===owner()&&e instanceof TypeError&&retries<2){
        ++retries;note('连接波动，正在重试 '+retries+'/2');
        timer=setTimeout(()=>poll(id),650);return;
      }
      stop(e instanceof TypeError?'本机连接中断':e.message);
    }
  }
  get('toggle').onclick=async()=>{
    if(target)return stop('手动结束');
    cid=owner();target=window.cityLifeV2Target?.();
    if(!cid||!target?.serverId)return stop('请从本机城市面板打开');
    const id=++epoch, source=get('source').value, local=source==='file', dest=target;
    if(local&&!tracks.size)return stop('请先添加授权音频');
    note('');
    get('check').disabled=true;get('detected').textContent='同听期间直接显示实时状态';get('toggle').textContent='结束同听';get('toggle').setAttribute('aria-pressed','true');
    for(const k of ['group','auto','input','analyze','list'])get(k).disabled=true;
    watch=setInterval(()=>{if(!active()||owner()!==cid)stop();},350);
    try{
      if(local&&get('analyze').checked){
        context??=new AudioContext();
        await context.resume();
        if(epoch!==id)return;
      }
      const queue=local?[get('list').value,...Array.from(tracks.keys()).filter(x=>x!==get('list').value)]:[];
      const r=await send({mode:'start',cid,source,group:get('group').checked,auto:get('auto').checked,queue},dest);
      if(epoch!==id){send({mode:'stop',token:r.token},dest).catch(()=>{});return;}
      token=r.token;song=r.song;
      proof={start:clock(),seconds:0,previous:0,estimated:0,lastEstimate:0,signal:false};showReceipt();
      if(!active()||owner()!==cid)return stop();
      if(local){
        get('list').value=song;renderPrefs();
        url=URL.createObjectURL(tracks.get(song));audio.src=url;audio.hidden=false;
        if(get('analyze').checked){
          node??=context.createMediaElementSource(audio);node.disconnect();
          meter=context.createAnalyser();node.connect(meter);meter.connect(context.destination);
          samples=sum=peaks=previous=0;measure(id);
        }
        audio.play().catch(()=>{if(id===epoch)note('请点击播放或检查音频格式');});
      }
      poll(id);
    }catch(e){if(id===epoch)stop(e.message);}
  };
  audio.onended=()=>stop('本次同听结束');
  audio.onerror=()=>{if(url&&audio.getAttribute('src')===url)stop('无法播放这个文件，请换一种格式');};
  const close=()=>{stop();forgetFiles();};
  root.closest('details').addEventListener('toggle',e=>{if(e.currentTarget.open){showReceipt();change();}else close();});
  new MutationObserver(records=>{if(records.every(x=>x.oldValue===owner()))return;close();prefs={};renderPrefs();if(root.closest('details').open)change();}).observe(document.getElementById('city-pocket'),{attributes:true,attributeFilter:['data-owner'],attributeOldValue:true});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)close();});
  window.addEventListener('pagehide',close);
  document.addEventListener('change',e=>{if(e.target.tagName==='SELECT'&&!root.contains(e.target))close();},true);
  stop();renderPrefs();
})();
