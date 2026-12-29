(() => {
  "use strict";
  const root = document.getElementById("openread-app");
  const base = "/api/v2/open-read/";
  const character = () => document.getElementById("character").value;
  const tabs = ["阅读", "RSS", "Edge联动", "设置"];
  let session, font = 15;

  function node(parent, tag, text = "", cls = "") {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    parent.append(el);
    return el;
  }
  const row = parent => node(parent, "div", "", "or-row");
  function button(parent, label, fn, cls = "") {
    const el = node(parent, "button", label, cls);
    el.type = "button";
    el.onclick = fn;
    return el;
  }
  function input(parent, hint, submit) {
    const el = node(parent, "input");
    el.placeholder = hint;
    el.setAttribute("aria-label", hint);
    el.onkeydown = e => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        submit();
      }
    };
    return el;
  }
  const head = row(root);
  const stats = button(head, "刷新", refresh, "or-pill");
  stats.title = "刷新送读与统计";
  node(head, "strong", "🔒 只读正文 · 不碰 Cookie");
  const address = row(root);
  const url = input(address, "粘贴公开 HTTPS 网址…", () => read(url.value));
  url.type = "url";
  url.maxLength = 4096;
  button(address, "读取", () => read(url.value), "or-main");
  button(address, "Edge 打开", () => run("open_in_edge", {url:url.value.trim()}));
  const nav = row(root);
  const links = tabs.map((title, i) => button(nav, title, () => {
    notice.textContent = "";
    show(i);
  }));
  const notice = node(root, "div");
  notice.setAttribute("role", "status");
  const body = node(root, "div", "", "or-content");
  const active = s => s === session && s.cid === character() && s.target === window.cityLifeV2Target();
  const query = s => "?character_id=" + encodeURIComponent(s.cid);
  const state = s => window.cityLifeV2Fetch(base + "state" + query(s), {target:s.target});

  async function refresh() {
    const cid = character(), target = window.cityLifeV2Target();
    const same = session?.cid === cid && session.target === target;
    if (same && session.busy) return;
    root.removeAttribute("aria-busy");
    if (!same) url.value = "";
    const s = session = {cid, target, tab:same ? session.tab : 0, items:[], busy:true};
    body.replaceChildren();
    stats.textContent = "刷新";
    notice.textContent = "";
    if (root.classList.contains("bay-away")) {
      s.busy = false;
      return;
    }
    notice.textContent = "正在同步…";
    try {
      s.data = await state(s);
      if (active(s)) {
        notice.textContent = "";
        show(s.tab);
      }
    } catch (e) {
      if (active(s)) notice.textContent = e.message + " · 点刷新重试";
    } finally { s.busy = false; }
  }

  function read(value, source = "web") {
    run("read_url", {url:value.trim(), source});
  }
  async function run(action, fields = {}) {
    const s = session;
    if (!s?.data || s.busy || !active(s)) return;
    s.busy = true;
    root.setAttribute("aria-busy", "true");
    notice.textContent = "处理中…";
    try {
      const result = await window.cityLifeV2Fetch(base + "action", {
        target:s.target, method:"POST", body:JSON.stringify({action, character_id:s.cid, ...fields})
      });
      if (!active(s)) return;
      const messages = {
        save_to_memo:result.saved ? "已写入随手记" : "随手记已有这条摘录", rotate_token:"旧密钥已失效，请重新下载并加载扩展。",
        open_in_edge:"已请求在独立 Edge 窗口打开", update_config:"设置已保存",
        delete_article:"文章已删除", clear_articles:"已清空该角色的文章"
      };
      notice.textContent = messages[action] || "";
      if (["save_to_memo","rotate_token","open_in_edge"].includes(action)) return;
      if (action === "fetch_feed") {
        s.items = result;
        s.feed = fields.url;
        if (!result.length) notice.textContent = "没有可读条目";
      } else {
        if (action === "pet_browse_once" && !result.article) {
          notice.textContent = result.reason === "empty" ? "暂无未读文章或新订阅条目" :
            "暂时无法阅读，请检查开关、间隔、额度和订阅源。";
          return;
        }
        const data = await state(s);
        if (!active(s)) return;
        s.data = data;
        if (action === "update_config") { s.items = []; s.feed = ""; }
        const item = action === "pet_browse_once" ? result.article : result;
        if (item.id) { s.id = item.id; s.tab = 0; }
      }
      show(s.tab);
    } catch (e) {
      if (active(s)) notice.textContent = e.message;
    } finally {
      s.busy = false;
      if (session === s) root.removeAttribute("aria-busy");
    }
  }
  function show(tab) {
    const s = session;
    if (!s?.data || !active(s)) return;
    s.tab = tab;
    const {usage, config} = s.data;
    stats.textContent = "今日 " + usage.count + " · 自主 " + usage.auto + " ↻";
    links.forEach((el,i) => el.setAttribute("aria-pressed", String(i === tab)));
    body.replaceChildren();
    if (!config.enabled) node(body,"small","开放阅读已关闭，可在设置中开启。");
    [reading, feeds, edge, settings][tab](s);
  }

  function reading(s) {
    const rows = s.data.articles;
    if (!rows.length) {
      node(body, "p", "粘贴公开网址、选择 RSS 条目，或从 Edge 送读。收到文章后点今日统计刷新。");
      return;
    }
    const item = rows.find(a => a.id === s.id) || rows[0];
    s.id = item.id;
    const card = node(body, "div", "", "or-card");
    node(card, "h3", item.title);
    const tools = row(card);
    node(tools, "small", new URL(item.url).hostname, "or-fill");
    const text = node(card, "div", item.text, "or-text");
    text.tabIndex = 0;
    const resize = delta => {
      font = Math.max(12, Math.min(24, font + delta));
      text.style.fontSize = font + "px";
    };
    resize(0);
    button(tools, "A-", () => resize(-1));
    button(tools, "A+", () => resize(1));
    const fold = button(tools, "收起正文 ▴", () => {
      text.hidden = !text.hidden;
      fold.textContent = text.hidden ? "展开正文 ▾" : "收起正文 ▴";
      fold.setAttribute("aria-expanded", String(!text.hidden));
    });
    fold.setAttribute("aria-expanded","true");
    const args = {article_id:item.id};
    const ask = () => run("ask_pet", {...args, question:q.value.trim()});
    const q = input(card, "想问什么？留空听听她的感想", ask);
    q.maxLength = 500;
    const actions = row(card);
    button(actions, "📝 记一笔", () => run("save_to_memo", args), "or-fill");
    button(actions, "💬 问她这页", ask, "or-main or-fill");
    if (item.pet_reply) node(card, "div", item.pet_reply, "or-reply");
    node(body, "small", "文章 · " + rows.length);
    for (const a of rows) {
      const line = row(body);
      node(line, "small", {edge:"Edge",rss:"RSS",web:"网页"}[a.source], "or-tag");
      const pick = button(line, a.title, () => {
        s.id = a.id;
        show(0);
        body.firstElementChild.scrollIntoView({block:"start"});
      }, "or-title or-fill");
      pick.title = a.title;
      pick.setAttribute("aria-pressed", String(a.id === s.id));
      node(line, "small", a.read ? "已读" : "未读");
      button(line, "删除", async () => {
        if (await window.cityLifeConfirm("删除《" + a.title + "》？")) run("delete_article", {article_id:a.id});
      }, "or-danger");
    }
  }

  function feeds(s) {
    button(body, "🎲 让伙伴自己挑一篇读", () => run("pet_browse_once"), "or-main");
    const line = row(body);
    const fetch = () => run("fetch_feed", {url:feed.value.trim()});
    const feed = input(line, "临时粘贴 RSS 地址", fetch);
    feed.value = s.feed || "";
    button(line, "拉取", fetch);
    for (const link of s.data.config.rss_feeds) {
      button(body, "↻ " + link, () => run("fetch_feed", {url:link}), "or-title").title = link;
    }
    if (!s.data.config.rss_feeds.length) node(body,"small","可在设置中添加常用订阅源。");
    for (const item of s.items) {
      const entry = row(body);
      const info = node(entry, "div", item.title, "or-fill");
      node(info, "small", new URL(item.url).hostname + " · " + item.published);
      button(entry, "一起读", () => read(item.url, "rss"));
    }
  }

  function edge(s) {
    const link = node(body, "a", "⬇ 下载本机 Edge 送读扩展 (.zip)", "or-main");
    link.href = window.cityLifeV2Url(base + "edge-extension.zip" + query(s), s.target);
    link.download = "citylife-edge.zip";
    link.referrerPolicy = "no-referrer";
    const steps = node(body, "ol");
    node(steps,"li","下载并解压到本机。压缩包含配对密钥，请勿转发。");
    node(steps,"li","打开 edge://extensions，开启开发人员模式，点「加载解压缩的扩展」，选择解压目录。");
    node(steps,"li","在公开 HTTPS 页面点扩展，核对选文或正文和接收角色，确认送读。回到阅读点今日统计刷新。");
    node(body,"small","仅用 activeTab 和 scripting 提取当前页，连接本机回环服务。禁用无痕模式，不申请 Cookie 或历史权限。请勿发送登录后内容。");
    button(body, "🔄 重置配对密钥", async () => {
      if (await window.cityLifeConfirm("所有角色的旧扩展都会失效，需重新下载。继续？")) run("rotate_token");
    });
  }

  function settings(s) {
    const cfg = s.data.config;
    node(body,"small","设置对所有角色生效，阅读次数按角色统计。");
    const form = node(body, "form");
    function field(key, title, min, max) {
      const label = node(form, "label", title);
      const value = cfg[key];
      const el = node(label, Array.isArray(value) ? "textarea" : "input");
      el.name = key;
      if (Array.isArray(value)) {
        el.rows = 3;
        el.value = value.join("\n");
      } else if (typeof value === "boolean") {
        el.type = "checkbox";
        el.checked = value;
      } else {
        el.type = "number";
        Object.assign(el, {min, max, required:true, value});
      }
    }
    field("enabled","启用开放网页阅读");
    field("daily_limit","每日手动/送读上限（0 = 不限）",0,200);
    field("allow_any_public_https","允许任意公开 HTTPS 网址");
    field("auto_enabled","允许伙伴自主挑文章读");
    field("auto_daily_limit","每日自主上限（0 = 不限）",0,50);
    field("auto_cooldown_min","最短间隔（分钟）",10,720);
    field("ai_comment","「问她这页」使用文字模型短评");
    node(form,"small","开启后，提问或自主阅读可将标题、正文和问题发送至文字模型。关闭时仅本地摘句。");
    field("whitelist_domains","允许域名白名单（每行一个域名）");
    field("rss_feeds","RSS 订阅源（每行一个 HTTPS 地址）");
    node(form, "button", "保存设置", "or-main").type = "submit";
    form.onsubmit = e => {
      e.preventDefault();
      const config = {};
      for (const el of form.elements) {
        if (!el.name) continue;
        config[el.name] = el.type === "checkbox" ? el.checked : el.type === "number" ?
          el.valueAsNumber : el.value.split(/\n/).map(v => v.trim()).filter(Boolean);
      }
      run("update_config", {config});
    };
    button(body, "清空全部文章", async () => {
      if (await window.cityLifeConfirm("确认清空当前角色的全部开放阅读文章？无法恢复。")) run("clear_articles");
    }, "or-danger");
  }
  window.CityLifeOpenReader = {refresh};
})();
