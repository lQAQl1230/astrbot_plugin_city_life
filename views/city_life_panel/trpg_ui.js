"use strict";
(()=>{
  const el = key => document.getElementById("trpg-" + key);
  const node = (tag, text = "", cls = "") => {
    const n = document.createElement(tag);
    if (cls) n.className = "trpg-" + cls;
    n.textContent = text;
    return n;
  };
  function group(cls, ...items) {
    const box = node("div", "", cls);
    box.append(...items);
    return box;
  }
  const row = (...items) => group("row", ...items);
  function button(title, onclick, cls) {
    return Object.assign(node("button", title, cls), {type:"button", onclick});
  }
  function field(title, input) {
    const label = node("label", title);
    label.append(input);
    return label;
  }
  function fold(title, ...items) {
    const d = node("details");
    d.append(node("summary", title), ...items);
    return d;
  }
  function select(title, entries) {
    const input = node("select");
    input.setAttribute("aria-label", title);
    for (const [key, name] of entries) input.add(new Option(name, key));
    return input;
  }
  const tick = checked => Object.assign(node("input"), {type:"checkbox", checked});
  const number = (value, min, max) => Object.assign(node("input"), {type:"number", value, min, max, required:true});
  const area = (placeholder, maxLength) => Object.assign(node("textarea"), {placeholder, maxLength});
  const skills = {
    coc:{observe:"观察", library:"图书馆", persuade:"说服", athletics:"体能", will:"意志"},
    dnd:{str:"力量", dex:"敏捷", wis:"感知", cha:"魅力"}
  };
  const sources = {builtin:"内置", pet:"桌宠原创", custom:"自建", imported:"导入"};
  const mode = key => key === "campaign" ? "长线战役" : "短团速通";
  const tag = text => node("span", text, "tag");
  const status = text => { el("status").textContent = text; };
  let api, connection, data, selected, current, playing = false, busy = false;
  let pendingClient;
  const names = id => data.presets[id]?.name || id;
  const host = s => s.kp_mode === "ai" ? "AI 托管 KP" : `${names(s.kp_id)}${s.kp_mode === "pet" ? "轮值" : ""} KP`;
  const moduleOf = id => data.modules.find(m => m.module_id === id);
  const active = () => data.sessions.filter(s => s.status === "active");

  async function sync(action, payload = {}) {
    if (busy) return;
    busy = true;
    el("body").inert = el("refresh").disabled = true;
    status(action ? "正在处理…" : "正在读取卷宗…");
    const check = () => {
      if (pendingClient || connection !== api.connection()) throw new Error("连接已切换，请重新打开跑团桌");
    };
    let result;
    try {
      check();
      if (action) {
        const fields = typeof payload === "function" ? await payload() : payload;
        check();
        result = await api.postJson("/trpg", {action, ...fields});
        check();
        if (!result.ok) throw new Error(result.error || "操作未完成");
        if (action === "export_module_json") {
          const link = node("a");
          link.href = URL.createObjectURL(new Blob([result.raw_json], {type:"application/json"}));
          link.download = "trpg-" + fields.module_id + ".json";
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 1000);
          status("已导出模组");
          return;
        }
        if (result.module) selected = result.module.module_id;
        if (result.session) {
          current = result.session.session_id;
          playing = true;
        }
        if (action === "create_module") {
          el("create").reset();
          el("new").open = false;
          skillHint();
        }
      }
      const next = await api.fetchJson("/trpg");
      check();
      if (!next.ok) throw new Error(next.error || "读取失败");
      data = next;
      render(result);
      status(action ? "已保存 · 进度已同步" : `进行中 ${active().length} 团 · 归档 ${data.sessions.length - active().length} 团`);
    } catch (err) {
      if (result?.ok || connection !== api.connection()) el("body").hidden = true;
      status((result?.ok ? "操作已保存，请刷新：" : "") + err.message);
    } finally {
      busy = false;
      el("body").inert = el("refresh").disabled = false;
      if (pendingClient) {
        const latest = pendingClient;
        pendingClient = null;
        open(latest);
      }
    }
  }

  function skillHint() {
    el("skills").textContent = Object.values(skills[el("create").elements.ruleset.value]).join(" / ");
  }
  function createModule(event) {
    event.preventDefault();
    const m = Object.fromEntries(new FormData(event.target));
    const lines = str => str.trim().split(/\r?\n/).filter(t => t.trim()).map(t => t.split(/[|｜]/).map(x => x.trim()));
    const keys = Object.entries(skills[m.ruleset]);
    m.tags = m.tags.split(/[,，]/).map(t => t.trim()).filter(Boolean);
    m.acts = lines(m.acts).map(([title, scene, skill]) => ({
      title, scene, suggested_skill:skill ? keys.find(([k,v]) => v === skill || k === skill)?.[0] : keys[0][0]
    }));
    m.clues = lines(m.clues).map(([title, detail]) => ({title:title.replace(/^\*/, "").trim(), detail, misleading:title.startsWith("*")}));
    if (m.acts.some(a => !a.scene || !a.title || !a.suggested_skill) || m.clues.some(c => !c.detail || !c.title))
      return status("请检查分幕、线索的标题与内容，用 ｜ 分隔并填写有效技能");
    sync("create_module", {module:m});
  }
  function renderInvites() {
    const box = el("invites");
    const states = {pending:"待答复", accepted:"已接受", declined:"已婉拒", expired:"已失效"};
    const history = fold("其他邀约与答复");
    box.replaceChildren();
    for (const i of data.invites) {
      const m = moduleOf(i.module_id) || data.sessions.find(s => s.session_id === i.session_id)?.module;
      const item = group("invite", row(node("b", `${names(i.from_id)} 邀约 · ${m?.name || "模组已移除"}`),
        tag(m?.ruleset.toUpperCase() || "—"), tag(mode(i.campaign_mode)), tag(host(i))),
        node("small", Object.entries(i.responses).map(([p,r]) => names(p) + " " + states[r]).join(" · ")));
      if (i.message) item.append(node("p", i.message));
      if (i.responses.owner === "pending") {
        const reply = accept => sync("respond_invite", {invite_id:i.invite_id, responder_id:"owner", accept});
        item.append(row(button("接受入桌", () => reply(true), "primary"), button("婉拒", () => reply(false))));
        box.append(item);
      } else history.append(item);
    }
    if (history.childElementCount > 1) box.append(history);
  }
  function renderShelf() {
    const shelf = el("shelf");
    shelf.replaceChildren();
    for (const [source, title] of Object.entries(sources)) {
      const modules = data.modules.filter(m => m.source === source);
      shelf.append(node("h4", `${title} / ${modules.length}`));
      for (const m of modules) {
        const module_id = m.module_id;
        const pick = button(m.name, () => {
          selected = module_id;
          playing = true;
          renderShelf();
          renderSetup();
          el("setup").scrollIntoView({block:"nearest"});
        }, "pick");
        pick.setAttribute("aria-pressed", selected === module_id);
        pick.append(row(tag(m.ruleset.toUpperCase()), tag(mode(m.recommended_mode))));
        if (m.author_name) pick.append(node("small", m.author_name + " 原创"));
        shelf.append(pick);
        if (source !== "builtin") shelf.append(row(
          button("导出 JSON", () => sync("export_module_json", {module_id})),
          button("删除", async () => await window.cityLifeConfirm(`删除《${m.name}》？`) && sync("delete_module", {module_id}))));
      }
    }
  }
  function renderSetup() {
    el("watch").setAttribute("aria-pressed", !playing);
    el("play").setAttribute("aria-pressed", playing);
    const box = el("setup"), m = moduleOf(selected);
    box.hidden = !playing || !m;
    if (box.hidden) return;
    const ids = Object.keys(data.presets);
    const rules = m.ruleset, coc = rules === "coc";
    const format = select("局制", ["oneshot","campaign"].map(k => [k,mode(k)]));
    format.value = m.recommended_mode;
    const rounds = number(data.settings.default_oneshot_rounds, 4, 16);
    const limit = field("轮数", rounds);
    const hint = node("small", "不限轮数 · 自动存盘，随时续跑，分章推进");
    format.onchange = () => {
      limit.hidden = format.value === "campaign";
      hint.hidden = !limit.hidden;
    };
    format.onchange();
    const kp = select("KP / GM", [["ai","AI 托管 KP"], ...ids.map(id => [id, names(id) + (id === "owner" ? "当 KP" : "轮值 KP")])]);
    const players = row(), cards = fold("微调角色卡属性");
    const choices = new Map();
    for (const id of ids) {
      const toggle = tick(id === "owner" || id === api.character());
      players.append(field(names(id), toggle));
      const card = data.presets[id][rules], inputs = {};
      const panel = group("card", node("b", names(id)));
      const attrs = coc ? {...skills.coc,luck:"幸运"} : skills.dnd;
      for (const [key, label] of Object.entries(attrs)) {
        inputs[key] = number(card.skills?.[key] ?? card[key], 1, coc ? 100 : 20);
        panel.append(field(label, inputs[key]));
      }
      cards.append(panel);
      choices.set(id, {toggle, panel, inputs});
      toggle.onchange = () => { panel.hidden = !toggle.checked || toggle.disabled; };
    }
    kp.onchange = () => {
      for (const [id,{toggle}] of choices) {
        toggle.disabled = kp.value === id;
        toggle.onchange();
      }
    };
    kp.onchange();
    function start(invite) {
      const participants = ids.filter(id => choices.get(id).toggle.checked && id !== kp.value);
      if (!participants.length) return status("请至少选择一名非主持玩家");
      const config = {module_id:selected, campaign_mode:format.value, kp_id:kp.value,
        kp_mode:["owner","ai"].includes(kp.value) ? kp.value : "pet"};
      if (invite) {
        const to_ids = participants.filter(id => id !== "owner");
        if (kp.value !== "owner" && !participants.includes("owner")) return status("发起邀请时，请让主人担任玩家或 KP");
        if (!to_ids.length) return status("请勾选至少一名桌宠玩家");
        return sync("create_invite", {...config, from_id:"owner", to_ids});
      }
      if (!limit.hidden) {
        if (!rounds.reportValidity()) return;
        config.max_rounds = +rounds.value;
      }
      const sheets = {};
      for (const id of participants) {
        const values = {};
        for (const [key, input] of Object.entries(choices.get(id).inputs)) {
          if (!input.validity.valid) {
            cards.open = true;
            input.reportValidity();
            return;
          }
          values[key] = +input.value;
        }
        if (coc) {
          const {luck, ...skills} = values;
          sheets[id] = {luck, skills};
        } else sheets[id] = values;
      }
      sync("create_session", {...config, participants, sheets});
    }
    box.replaceChildren(row(node("h3", m.name), tag(rules.toUpperCase()), ...m.tags.map(tag)),
      node("p", [m.tagline, m.hook].filter(Boolean).join(" · ") || m.opening),
      row(field("局制", format), limit, hint, field("KP / GM", kp)), players, cards,
      row(button("直接开团", () => start(false), "primary"), button("发送组团邀请", () => start(true))),
      node("small", "邀请使用默认角色卡和默认轮数，首位桌宠接受后开团。"));
  }
  function checkLine(c, animate = false) {
    const symbol = {crit_success:"★", hard_success:"◆", success:"●", fail:"▲", crit_fail:"✕"};
    const die = node("b", c.roll, "die");
    if (animate) die.classList.add("trpg-flip");
    const badge = node("b", `${symbol[c.grade]} ${c.label}`, c.grade.endsWith("fail") ? "loss" : "win");
    const target = c.ruleset === "coc" ? `目标 ≤ ${c.target}` : `合计 ${c.total} / DC ${c.dc}`;
    return group("check", row(die, node("code", `${c.expr} · ${target}`), badge),
      node("code", `${skills[c.ruleset][c.skill]} · audit_id ${c.audit_id}`));
  }
  function replay(s, animate = false) {
    const log = group("log");
    log.tabIndex = 0;
    const last = s.audit_log.at(-1)?.audit_id;
    for (const m of s.messages) {
      if (m.kind === "check") {
        log.append(checkLine(m.check, animate && m.check.audit_id === last));
        continue;
      }
      const action = m.kind === "action";
      const who = action ? s.sheets[m.speaker_id].name : ({scene:"场景", chapter:"新章节", clue:"发现线索"})[m.kind] || host(s);
      log.append(group(action ? "action" : "narration",
        node("small", `${who} · ${m.chapter} 章 / ${m.act} 幕 / ${m.turn} 轮`), node("p", m.text)));
    }
    return log;
  }
  function character(card, rules) {
    const box = group("card", node("b", card.name));
    for (const key of ["hp","san"]) {
      if (!(key in card)) continue;
      const max = card["max_" + key];
      const bar = group("bar", node("div"));
      bar.firstChild.style.width = `${100 * card[key] / max}%`;
      box.append(node("code", `${key.toUpperCase()} ${card[key]}/${max}`), bar);
    }
    const stats = Object.entries(skills[rules]).map(([k,v]) => v + " " + (card.skills || card)[k]);
    if (card.luck != null) stats.push("幸运 " + card.luck);
    box.append(node("small", stats.join(" · ")));
    return box;
  }
  function chapterLog(s) {
    const chapters = fold(`章节归档 · ${s.chapters.length}`);
    for (const c of s.chapters) chapters.append(node("h4", `第 ${c.chapter} 章 · ${c.title}${c.rest ? " / 已休整" : ""}`), node("p", c.summary));
    return chapters;
  }
  function controls(s, scene, locked) {
    const session_id = s.session_id;
    const tray = group("tray");
    const skill = select("检定技能", [["",`本幕推荐 · ${skills[s.ruleset][scene.suggested_skill]}`], ...Object.entries(skills[s.ruleset])]);
    const pets = s.participants.filter(p => p !== "owner").map(p => [p,s.sheets[p].name]);
    if (s.kp_mode === "owner") {
      const text = area("输入剧情裁决", 800);
      const player = select("指定检定玩家", [["","不指定检定"], ...pets]);
      skill.disabled = true;
      player.onchange = () => { skill.disabled = !player.value; };
      const clue = select("解锁线索", locked.map(c => [c.clue_id,c.title]));
      const unlock = tick(false), advance = tick(false);
      const submit = button("提交裁决", () => sync("kp_narrate", {session_id, kp_id:"owner", text:text.value,
        player_id:player.value, skill:player.value ? skill.value : "", clue_id:unlock.checked ? clue.value : "", advance_act:advance.checked}), "primary");
      tray.append(node("h4","KP 控制台"), text, row(player,skill));
      if (locked.length) tray.append(row(field("解锁线索",unlock), clue));
      if (s.act < s.module.acts.length) tray.append(field("推进下一幕",advance));
      tray.append(submit);
    } else if (s.participants.includes("owner")) {
      const text = area("描述你的行动…",500);
      tray.append(text, row(skill,button("掷骰行动", () => text.value.trim() ?
        sync("player_action", {session_id, player_id:"owner", text:text.value, skill:skill.value}) : text.focus(), "primary")));
    }
    if (pets.length) {
      const pet = select("行动桌宠", pets);
      tray.append(row(pet, button("让桌宠接一轮", () => sync("run_pet_turn", {session_id,cid:pet.value}))));
    }
    return tray;
  }
  function renderStage(result) {
    const box = el("stage"), sessions = active();
    const s = sessions.find(t => t.session_id === current) || sessions[0];
    box.replaceChildren();
    if (!s) {
      box.append(node("h3","暂无进行中的团"),node("p","从模组架选择故事，或接受桌宠的邀请。"));
      return;
    }
    current = s.session_id;
    const selectSession = select("切换进行中的团", sessions.map(t => [t.session_id, `${t.module.name} · ${t.session_id.slice(0,6)}`]));
    selectSession.value = current;
    selectSession.onchange = () => { current = selectSession.value; renderStage(); };
    const campaign = s.campaign_mode === "campaign";
    const scene = s.module.acts[s.act - 1];
    box.append(row(selectSession,tag(s.ruleset.toUpperCase()),tag(host(s)),tag(mode(s.campaign_mode))),
      row(node("h3", `${campaign ? `第 ${s.chapter} 章 · ` : ""}第 ${s.act} 幕 · ${scene.title}`),
        tag(`${s.round_count} / ${s.max_rounds || "∞"} 轮`)));
    if (s.chapters.length) box.append(chapterLog(s));
    const session_id = current;
    if (playing) {
      if (campaign) {
        const update = changes => sync("set_campaign_controls", {session_id, ...changes});
        if (s.kp_mode === "owner") {
          box.append(tag("主人主持 · 仅手动推进"));
        } else {
          box.append(row(
            button(s.autonomous ? "关闭自主续跑" : "允许自主续跑", () => update({autonomous:!s.autonomous})),
            button(s.paused ? "解除后台暂停" : "暂停后台推进", () => update({paused:!s.paused}))));
        }
        const title = Object.assign(node("input"), {placeholder:"本章标题（可选）",maxLength:80});
        const summary = area("本章摘要（可选）",1000), rest = tick(true);
        box.append(fold("休整并进入下一章", title, summary, field(s.ruleset === "coc" ? "休整恢复 HP / SAN" : "休整恢复 HP",rest),
          button("归档并推进", () => sync("advance_chapter", {session_id,title:title.value,summary:summary.value,rest:rest.checked}))));
      }
      box.append(button("正式结团出战报", async () => await window.cityLifeConfirm(`正式结束《${s.module.name}》并归档？结团后无法续跑。`) && sync("finish_session", {session_id})));
    }
    const cards = group("cards", ...s.participants.map(p => character(s.sheets[p],s.ruleset)));
    const board = group("board", node("h4",`线索板 · ${s.clues.length}/${s.module.clues.length}`));
    const locked = [];
    for (const c of s.module.clues) {
      if (s.clues.some(item => item.clue_id === c.clue_id)) {
        board.append(group("paper",node("b", c.title), node("p",c.detail), c.misleading ? node("b","◇ 误导线索") : ""));
      } else {
        locked.push(c);
        board.append(node("div",`🔒 未解锁 ${locked.length}`,"locked"));
      }
    }
    const log = replay(s, result?.session?.session_id === current && result.session.audit_log.length > 0);
    box.append(group("table", cards,log,board));
    if (playing) box.append(controls(s,scene,locked));
    log.scrollTop = log.scrollHeight;
  }
  function renderHistory(finished) {
    const history = el("history");
    history.replaceChildren();
    for (const s of data.sessions.filter(t => t.report)) {
      const r = s.report, session_id = s.session_id;
      const paper = group("report", node("code", `ARCHIVE / ${session_id}`),node("h3",r.title),
        node("b",`${s.ruleset.toUpperCase()} · ${mode(s.campaign_mode)} · ${r.chapters} 章 / ${r.rounds} 轮`),
        node("p", `MVP ${s.sheets[r.mvp_id].name} · 线索 ${r.clue_count} · 审计 ${r.audit_count}`));
      if (s.chapters.length) paper.append(chapterLog(s));
      for (const c of r.highlights) paper.append(node("p",`${names(c.player_id)} · ${c.excerpt}`), checkLine(c));
      for (const [id, text] of Object.entries(r.quips)) paper.append(node("p",`${names(id)}「${text}」`));
      const details = fold("完整跑团实录");
      details.ontoggle = () => {
        if (details.open && details.childElementCount === 1) details.append(replay(s));
      };
      paper.append(details,button("删除战报", async () => await window.cityLifeConfirm("同时删除完整跑团实录？") && sync("delete_session",{session_id})));
      history.append(paper);
      if (session_id === finished) paper.scrollIntoView({block:"start"});
    }
    if (!history.childElementCount) history.append(node("small","尚无归档战报"));
  }

  function render(result) {
    const settings = el("settings").elements;
    for (const [key, value] of Object.entries(data.settings)) {
      if (key === "trpg_auto" || key === "emotion_link") settings[key].checked = value;
      else settings[key].value = value;
    }
    el("used").textContent = "今日已用 · " + Object.keys(data.presets).filter(id => id !== "owner")
      .map(id => `${names(id)} ${data.daily_counts[id] || 0}`).join(" / ");
    el("body").hidden = false;
    if (!moduleOf(selected)) selected = data.modules[0]?.module_id;
    renderInvites();
    renderShelf();
    renderSetup();
    renderStage(result);
    renderHistory(result?.session?.report ? result.session.session_id : "");
    if (result?.session?.status === "active") el("stage").scrollIntoView({block:"nearest"});
  }
  function bind() {
    for (const key of ["watch","play"]) el(key).onclick = () => {
      if (busy || !data || el("body").hidden) return;
      playing = key === "play";
      renderSetup();
      renderStage();
    };
    el("refresh").onclick = () => sync();
    el("settings").onsubmit = event => {
      event.preventDefault();
      const f = event.target.elements;
      sync("update_settings",{settings:{trpg_auto:f.trpg_auto.checked, emotion_link:f.emotion_link.checked, daily_limit:+f.daily_limit.value,
        default_oneshot_rounds:+f.default_oneshot_rounds.value}});
    };
    el("create").onsubmit = createModule;
    el("create").elements.ruleset.onchange = skillHint;
    el("import").onclick = () => el("file").click();
    el("file").onchange = event => {
      const file = event.target.files[0];
      event.target.value = "";
      if (!file) return;
      if (file.size > 131072) return status("模组文件不能超过 128 KiB");
      sync("import_module_json", async () => ({raw_json:await file.text()}));
    };
  }
  function open(client) {
    if (!api) bind();
    if (busy) {
      pendingClient = client;
      return;
    }
    api = client;
    if (connection !== api.connection()) {
      connection = api.connection();
      selected = current = data = null;
      playing = false;
      el("body").hidden = true;
      el("create").reset();
      el("new").open = false;
      skillHint();
    }
    sync();
  }
  window.cityLifeTrpg = {open};
})();
