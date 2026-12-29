"use strict";
(() => {
  const el = key => document.getElementById("tavern-" + key);
  const names = new Map(Object.entries({owner:"主人", dafeiyu:"大肥鱼", hajimi:"哈基米", gpt:"龙娘", mang:"芒"}));
  const nameOf = id => names.get(id) || id;
  const byline = c => (c.author_name || nameOf(c.author_id) || "桌宠") + " 原创";
  const roster = s => s.participants.map(nameOf).join("、");
  const pets = ids => ids.filter(id => id !== "owner");
  const node = (tag, text = "", cls = "") => {
    const item = document.createElement(tag);
    if (cls) item.className = "tavern-" + cls;
    item.textContent = text;
    return item;
  };
  function button(text, click, cls) {
    const b = node("button", text, cls);
    b.type = "button";
    b.onclick = click;
    return b;
  }
  const option = (value, text) => Object.assign(node("option", text), {value});
  const status = text => { el("status").textContent = text; };
  let api, connection, data, selected, current, busy = false, playing = false;
  const players = new Map(), masks = new Map();
  const participants = () => [...players.keys()].filter(id => players.get(id).checked);
  const card = id => data.cards.find(c => c.card_id === id);

  function checkConnection() {
    if (api.connection() !== connection) throw new Error("连接已切换，请重新打开迷你酒馆");
  }

  async function refresh(action, payload, notice = "") {
    if (busy) return;
    busy = true;
    el("body").inert = true;
    el("refresh").disabled = true;
    status(action ? "正在处理…" : "正在读取酒馆…");
    let saved = false;
    try {
      checkConnection();
      if (action) {
        const fields = typeof payload === "function" ? await payload() : payload;
        checkConnection();
        const result = await api.postJson("/tavern", {action, character_id:api.character(), ...fields});
        checkConnection();
        if (!result.ok) throw new Error(result.error || "操作未完成");
        saved = true;
        if (result.card) {
          selected = result.card.card_id;
          notice = [notice, ...(result.card.warnings || [])].join(" · ");
          el("shelf").scrollTop = 0;
        }
        if (action === "create_card") {
          el("create").reset();
          el("new").open = false;
        }
        if (result.session) {
          current = result.session.session_id;
          el("filter").value = "";
          if (action === "respond_invite") playing = true;
          if (result.session.receipt) notice = "已散场，小票已放入回放区";
        }
      }
      // 空角色筛选包含主人独局、其他桌宠和所有待答邀请。
      const snapshot = await api.fetchJson("/tavern?character_id=");
      checkConnection();
      if (!snapshot.ok) throw new Error(snapshot.error || "无法读取酒馆");
      data = snapshot;
      if (!card(selected)) selected = data.cards[0]?.card_id;
      const fields = el("settings").elements;
      fields.tavern_auto.checked = data.settings.tavern_auto;
      fields.emotion_link.checked = data.settings.emotion_link !== false;
      fields.daily_limit.value = data.settings.daily_limit;
      fields.max_rounds.value = data.settings.max_rounds;
      el("used").textContent = "今日已用 · " + pets([...names.keys()])
        .map(id => nameOf(id) + " " + (data.daily_counts[id] || 0)).join(" / ");
      el("body").hidden = false;
      renderInvites();
      renderShelf();
      setMode(playing);
      status(notice);
    } catch (error) {
      if (saved || api.connection() !== connection) el("body").hidden = true;
      status((saved ? "操作已完成，请刷新查看。 " : "") +
        (error.name === "AbortError" ? "请求超时，请先刷新确认进度" : error.message));
    } finally {
      el("body").inert = false;
      el("refresh").disabled = busy = false;
    }
  }

  function renderInvites() {
    const box = el("invites");
    box.replaceChildren();
    const labels = {pending:"待答复", accepted:"已应约", declined:"已婉拒", expired:"已失效"};
    const history = node("details");
    history.append(node("summary", "已处理邀请"));
    for (const invite of data.invites) {
      const {responses, from_id, invite_id} = invite;
      if (from_id !== "owner" && !responses.owner) continue;
      const row = node("div", "", "row");
      const states = Object.entries(responses).map(([id, state]) => nameOf(id) + " " + labels[state]);
      row.append(node("strong", nameOf(from_id) + "邀约 · " + (card(invite.card_id)?.name || "已移除角色卡")),
        node("span", invite.play_mode === "mask" ? "马甲局" : "本色局", "tag"),
        node("span", states.join(" / ")));
      if (invite.message) row.append(node("span", invite.message));
      if (responses.owner === "pending") {
        const reply = accept => refresh("respond_invite", {invite_id, responder_id:"owner", accept},
          accept ? "已入座" : "已婉拒");
        row.append(button("接受开局", () => reply(true)), button("婉拒", () => reply(false)));
      }
      if (Object.values(responses).includes("pending")) box.append(row);
      else history.append(row);
    }
    if (history.childElementCount > 1) box.append(history);
  }

  function renderShelf() {
    const box = el("shelf");
    const offset = box.scrollTop;
    box.replaceChildren();
    for (const [source, title] of Object.entries({builtin:"内置", pet:"桌宠原创", custom:"自建", imported:"导入"})) {
      const group = data.cards.filter(c => c.source === source);
      box.append(node("h4", title + "  /  " + group.length));
      for (const c of group) {
        const row = node("div", "", "card");
        const pick = button("", () => {
          selected = c.card_id;
          for (const b of box.querySelectorAll(".tavern-pick")) b.setAttribute("aria-pressed", String(b === pick));
          setMode(true);
        }, "pick");
        pick.setAttribute("aria-pressed", String(c.card_id === selected));
        const cover = node("span", Array.from(c.name)[0], "cover");
        if (/^[0-9a-f]{32}\.png$/.test(c.avatar_file)) {
          const img = node("img");
          img.alt = "";
          img.loading = "lazy";
          img.onerror = () => img.remove();
          img.src = api.url("/tavern/avatar/" + c.avatar_file);
          cover.append(img);
        }
        const info = node("span");
        info.append(node("strong", c.name));
        if (source === "pet") info.append(node("span", byline(c), "author"));
        info.append(node("span", c.tagline || c.first_mes, "hook"));
        for (const tag of c.tags) info.append(node("span", tag, "tag"));
        if (c.warnings?.length || c.truncated) {
          const badge = node("span", c.truncated ? "已截断" : "已过滤", "warning");
          badge.title = (c.warnings || []).join(" / ");
          info.append(badge);
        }
        pick.append(cover, info);
        row.append(pick);
        if (source !== "builtin") row.append(button("删除", async () => {
          if (await window.cityLifeConfirm("从共用书架删除「" + c.name + "」？")) refresh("delete_card", {card_id:c.card_id}, "已删除角色卡");
        }, "delete"));
        box.append(row);
      }
    }
    box.scrollTop = offset;
  }

  function setMode(value) {
    playing = value;
    el("watch").setAttribute("aria-pressed", String(!playing));
    el("play").setAttribute("aria-pressed", String(playing));
    el("setup").hidden = !playing;
    if (data) {
      renderSetup();
      renderSessions();
    }
  }

  function renderSetup() {
    const ids = participants();
    const c = card(selected);
    const heading = el("selection");
    heading.textContent = "开局 · " + (c?.name || "请先选卡");
    if (c?.source === "pet") {
      const summary = [c.persona, c.scenario].filter(Boolean).map(text => {
        const chars = Array.from(text);
        return chars.length > 60 ? chars.slice(0, 60).join("") + "…" : text;
      }).join(" · ");
      heading.append(node("span", byline(c), "author"),
        node("small", "设定 · " + (summary || c.tagline || c.first_mes), "synopsis"));
    }
    el("start").disabled = !ids.length || !c;
    el("invite").disabled = !pets(ids).length || !c;
    const box = el("masks");
    box.replaceChildren();
    if (el("mode").value === "mask") {
      for (const id of ids) box.append(masks.get(id).row);
      box.append(node("small", "直接开局可自定马甲。邀请局由酒馆分配旅人身份。"));
    }
    if (pets(ids).length) box.append(node("small", "发邀时主人自动入座，邀请所选桌宠。"));
  }

  function start(invite) {
    const ids = participants();
    const common = {card_id:selected, play_mode:el("mode").value};
    if (invite) return refresh("create_invite", {...common, from_id:"owner", to_ids:pets(ids)}, "邀请已发出，刷新可查看应约状态");
    const custom = {};
    if (common.play_mode === "mask") {
      for (const id of ids) {
        const {alias, role} = masks.get(id);
        custom[id] = {alias:alias.value.trim(), role:role.value.trim()};
      }
    }
    return refresh("create_session", {...common, participants:ids, masks:custom}, "已开局");
  }

  function dialogue(s, live) {
    const log = node("div", "", "log");
    for (const m of s.messages) {
      const npc = m.role === "npc", owner = m.role === "owner";
      const who = npc ? "酒馆 NPC" : owner ? "主人" : "桌宠 · " + nameOf(m.speaker_id);
      const alias = s.masks?.[m.speaker_id]?.alias;
      const line = node("div", "", "bubble");
      if (owner) line.classList.add("tavern-mine");
      line.append(node("strong", who + (npc ? " · " + m.speaker_name : alias ? " 饰 " + alias : "")),
        node("div", m.text));
      log.append(line);
    }
    if (live) {
      log.classList.add("tavern-live");
      requestAnimationFrame(() => { log.scrollTop = log.scrollHeight; });
    }
    return log;
  }

  function renderSessions() {
    const filter = el("filter").value;
    const list = data.sessions.filter(s => !filter || s.participants.includes(filter));
    const active = list.filter(s => s.status === "active");
    const stage = el("stage"), history = el("history");
    stage.replaceChildren();
    history.replaceChildren();
    if (active.length) {
      const s = active.find(item => item.session_id === current) || active[0];
      current = s.session_id;
      const select = node("select");
      select.setAttribute("aria-label", "切换进行中的剧场");
      active.forEach((item, i) => select.append(option(item.session_id,
        (i+1) + " 号桌 · " + item.card_name + " / " + roster(item))));
      select.value = current;
      select.onchange = () => { current = select.value; renderSessions(); };
      const progress = node("progress");
      progress.max = s.max_rounds;
      progress.value = s.round_count;
      progress.setAttribute("aria-label", "已用轮数");
      stage.append(select, node("div", roster(s) + " · 剩余 " + (s.max_rounds - s.round_count) + " 轮"),
        progress, dialogue(s, true));
      if (playing) controls(stage, s);
    } else {
      const c = card(selected);
      stage.append(node("div", filter ? "这位客人暂未入座" : "今晚还没人开张", "empty"));
      if (c) stage.append(node("div", c.name + " · " + (c.first_mes || c.tagline), "preview"));
    }
    for (const s of list) {
      const r = s.receipt;
      if (!r) continue;
      const ticket = node("article", "", "ticket");
      ticket.append(node("strong", r.card_name), node("div", roster(r) + " · " + r.rounds + " 轮 · " +
        r.finished_at.slice(0,16).replace("T"," ")));
      const quips = Object.entries(r.quips);
      if (!quips.length) ticket.append(node("p", r.summary));
      for (const [id, text] of quips) ticket.append(node("p", nameOf(id) + "  /  " + text));
      const replay = node("details");
      replay.append(node("summary", "剧场回放"));
      replay.ontoggle = () => {
        if (replay.open && replay.childElementCount === 1) replay.append(dialogue(s, false));
      };
      ticket.append(button("删除", async () => {
        if (await window.cityLifeConfirm("删除这张小票和完整回放？")) refresh("delete_session", {session_id:s.session_id}, "小票已删除");
      }, "delete"), replay);
      history.append(ticket);
    }
    if (!history.childElementCount) history.append(node("div", "散场后，在这里翻看整局对白和桌宠短评。", "preview"));
  }

  function controls(stage, s) {
    const {participants:ids, session_id} = s;
    if (ids.includes("owner")) {
      const form = node("form", "", "row");
      const input = node("input");
      input.placeholder = "主人发言…";
      input.setAttribute("aria-label", "主人发言");
      input.maxLength = 500;
      input.required = true;
      form.append(input, node("button", "发送", "primary"));
      form.onsubmit = event => {
        event.preventDefault();
        if (input.value.trim()) refresh("append_turn", {session_id, speaker_id:"owner", speaker_name:"主人", text:input.value.trim()});
      };
      stage.append(form);
    }
    const row = node("div", "", "row");
    const team = pets(ids);
    if (team.length) {
      const select = node("select");
      select.setAttribute("aria-label", "下一位发言的桌宠");
      team.forEach(id => select.append(option(id, nameOf(id))));
      const last = s.messages.slice().reverse().find(m => m.role === "pet");
      select.value = team[(team.indexOf(last?.speaker_id) + 1) % team.length];
      row.append(select, button("让桌宠接一轮", () => refresh("run_pet_turn", {session_id, cid:select.value})));
    }
    row.append(button("散场出小票", () => refresh("finish_session", {session_id})));
    stage.append(row);
  }

  function importFile(file) {
    const png = /\.png$/i.test(file.name);
    if (!png && !/\.json$/i.test(file.name)) return status("请选择 JSON 或 PNG 文件");
    if (file.size > (png ? 5 * 1024 : 256) * 1024) return status("文件过大，JSON 上限 256 KiB，PNG 上限 5 MiB");
    if (!png) return refresh("import_json", async () => ({raw_json:await file.text()}), "角色卡已导入");
    refresh("import_png", () => new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve({png_b64:reader.result.split(",")[1], filename:file.name});
      reader.onerror = reader.onabort = () => reject(new Error("封面读取失败"));
      reader.readAsDataURL(file);
    }), "角色卡已导入");
  }

  function bind() {
    el("filter").append(option("", "全员"));
    for (const [id, name] of names) {
      el("filter").append(option(id, name));
      const label = node("label"), input = node("input");
      input.type = "checkbox";
      input.onchange = renderSetup;
      players.set(id, input);
      label.append(input, name);
      el("players").append(label);
      const row = node("div", "", "row");
      const alias = Object.assign(node("input"), {placeholder:"马甲名", maxLength:40});
      const role = Object.assign(node("input"), {placeholder:"身份", maxLength:80});
      alias.setAttribute("aria-label", name + "马甲名");
      role.setAttribute("aria-label", name + "身份");
      row.append(name, alias, role);
      masks.set(id, {row, alias, role});
    }
    el("watch").onclick = () => setMode(false);
    el("play").onclick = () => setMode(true);
    el("refresh").onclick = () => refresh();
    el("settings").onsubmit = e => {
      e.preventDefault();
      const f = e.target.elements;
      refresh("update_settings", {settings:{tavern_auto:f.tavern_auto.checked, emotion_link:f.emotion_link.checked,
        daily_limit:f.daily_limit.valueAsNumber, max_rounds:f.max_rounds.valueAsNumber}}, "已保存，轮数对新局生效");
    };
    el("create").onsubmit = e => {
      e.preventDefault();
      const card = Object.fromEntries(new FormData(e.target));
      card.taboos = card.taboos.split("\n").map(t => t.trim()).filter(Boolean);
      refresh("create_card", {card}, "角色卡已上架");
    };
    el("import").onclick = () => el("file").click();
    el("file").onchange = e => {
      const file = e.target.files[0];
      e.target.value = "";
      if (file) importFile(file);
    };
    el("mode").onchange = renderSetup;
    el("filter").onchange = renderSessions;
    el("start").onclick = () => start(false);
    el("invite").onclick = () => start(true);
  }

  window.cityLifeTavern = {open(client) {
    if (!api) bind();
    if (busy) return;
    api = client;
    if (connection !== api.connection()) {
      connection = api.connection();
      data = selected = current = null;
      playing = false;
      el("body").hidden = true;
      el("create").reset();
      el("mode").value = "self";
      el("filter").value = "";
      for (const [id, input] of players) {
        input.checked = id === "owner" || id === api.character();
        masks.get(id).alias.value = masks.get(id).role.value = "";
      }
    }
    refresh();
  }};
})();
