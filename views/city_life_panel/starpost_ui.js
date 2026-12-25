"use strict";
(() => {
  const el = (id) => document.getElementById(id);
  const mk = (tag, cls = "", txt = "") => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (txt) n.textContent = txt;
    return n;
  };
  const DRAFT_KEY = "citylife.starpost.draft.v1";
  let busy = false;
  let activeTag = "全部";
  let boardData = null;

  function injectStyles() {
    if (document.getElementById("sp-board-styles")) return;
    const st = document.createElement("style");
    st.id = "sp-board-styles";
    st.textContent = `
      @keyframes spLampBreath { 0%,100%{box-shadow:0 0 6px 1px rgba(233,162,59,.45);opacity:.85} 50%{box-shadow:0 0 16px 4px rgba(233,162,59,.9);opacity:1} }
      .sp-shell { max-width:640px; margin:0 auto; padding:18px 24px 36px; background:#F6EFE3; color:#3A322C; border-radius:16px; line-height:1.75; }
      .sp-card { position:relative; background:#FFFDF8; border:1px solid #E4D8C5; border-radius:14px; padding:16px 18px; box-shadow:0 4px 14px rgba(58,50,44,.06); transition:transform .18s ease; }
      .sp-card:hover { transform:translateY(-2px); }
      .sp-card.is-lamp { background:#352F2B; color:#F2E9DC; border-color:#4E443C; }
      .sp-card.is-lamp .sp-muted { color:#BFB4A6; }
      .sp-lamp-dot { display:inline-block; width:10px; height:10px; border-radius:50%; background:#E9A23B; animation:spLampBreath 2.4s ease-in-out infinite; margin-right:6px; vertical-align:middle; }
      .sp-muted { color:#7E7266; font-size:12px; }
      .sp-pill { border:1px solid #D9CCB8; background:#FFFDF8; color:#3A322C; border-radius:999px; padding:3px 11px; font-size:12px; cursor:pointer; }
      .sp-pill.is-on { background:#E9A23B; border-color:#E9A23B; color:#2B2118; font-weight:600; }
      .sp-seal-btn { background:#E9A23B; color:#2B2118; border:none; border-radius:999px; padding:7px 18px; font-weight:600; cursor:pointer; }
      .sp-timeline { border-left:2px solid #E4D8C5; margin:10px 0 6px 6px; padding-left:12px; display:grid; gap:8px; }
      .sp-card.is-lamp .sp-timeline { border-left-color:#5A4F46; }
    `;
    document.head.append(st);
  }

  function baseUrl() {
    const inp = el("engine-url");
    const active = (inp && (inp.dataset.active || inp.value) || "").trim().replace(/\/+$/, "");
    if (active) return active;
    if (window.location.protocol === "http:" || window.location.protocol === "https:") {
      return window.location.pathname.startsWith("/panel") ? "" : "/api";
    }
    return "http://127.0.0.1:8765";
  }

  function apiPath(path) {
    const b = baseUrl();
    return b ? b + (path.startsWith("/") ? path : "/" + path) : path;
  }

  async function apiReq(path, opts = {}) {
    const resp = await fetch(apiPath(path), {
      cache: "no-store",
      headers: {"Content-Type": "application/json", ...(opts.headers || {})},
      ...opts,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.ok === false) throw new Error(data.error || `请求失败 (${resp.status})`);
    return data;
  }

  function setTip(msg) {
    const t = el("sp-status-tip");
    if (t) t.textContent = msg || "";
  }

  async function postBoardAction(payload, pendingText, okText) {
    if (busy) return;
    busy = true;
    setTip(pendingText || "正在投递…");
    try {
      const data = await apiReq("/starpost/board", {method: "POST", body: JSON.stringify(payload)});
      boardData = data;
      renderBoard();
      setTip(okText || "已完成");
    } catch (err) {
      setTip(err.message || "操作失败");
    } finally {
      busy = false;
    }
  }

  function buildShell() {
    const host = el("tab-starpost");
    if (!host || host.dataset.ready === "1") return;
    host.dataset.ready = "1";
    injectStyles();

    const shell = mk("div", "sp-shell");
    const top = mk("div");
    top.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px";
    const h = mk("div");
    h.append(mk("h2", "", "星邮树洞 · 专属倾听信箱"), mk("p", "sp-muted", "只由你发帖，100% 仅存在本机；伙伴们空闲时会自己悄悄来看，每人最多只留短短一句话，想接着深聊随时去 QQ 找她们~"));
    const refBtn = mk("button", "sp-pill", "刷新信箱");
    refBtn.type = "button";
    refBtn.onclick = () => loadBoard(true);
    top.append(h, refBtn);
    shell.append(top);

    // Composer card
    const comp = mk("section", "sp-card");
    comp.style.marginBottom = "16px";
    const tagRow = mk("div");
    tagRow.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px";
    let pickedTag = "碎碎念";
    const tagBtns = [];
    for (const t of ["碎碎念", "有点累", "开心事", "小心愿", "悄悄话"]) {
      const b = mk("button", "sp-pill" + (t === pickedTag ? " is-on" : ""), t);
      b.type = "button";
      b.onclick = () => {
        pickedTag = t;
        for (const x of tagBtns) x.classList.toggle("is-on", x === b);
      };
      tagBtns.push(b);
      tagRow.append(b);
    }

    const ta = mk("textarea");
    ta.id = "sp-draft-input";
    ta.rows = 3;
    ta.maxLength = 1500;
    ta.placeholder = "想说什么都可以写在这里……写完先封口留一盏灯，想听谁说话再叫她。";
    ta.style.cssText = "width:100%;box-sizing:border-box;border:1px solid #DFD3BF;border-radius:10px;padding:10px 12px;background:#FAF5EC;color:#3A322C;font:inherit;resize:vertical";
    try { ta.value = localStorage.getItem(DRAFT_KEY) || ""; } catch {}
    ta.addEventListener("input", () => { try { localStorage.setItem(DRAFT_KEY, ta.value); } catch {} });

    const optRow = mk("div");
    optRow.style.cssText = "display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;margin-top:10px";
    const leftOpts = mk("div");
    leftOpts.style.cssText = "display:flex;flex-wrap:wrap;gap:10px;align-items:center;font-size:12px";

    const idleLabel = mk("label");
    const idleChk = mk("input");
    idleChk.type = "checkbox";
    idleChk.checked = true;
    idleLabel.append(idleChk, " 允许伙伴空闲时来看看");

    const lampLabel = mk("label");
    const lampChk = mk("input");
    lampChk.type = "checkbox";
    lampLabel.append(lampChk, " 晚安留灯");

    const capLabel = mk("label");
    const capDate = mk("input");
    capDate.type = "date";
    capDate.title = "选填：设为未来某天才能拆封的时光信件";
    capDate.style.cssText = "border:1px solid #D9CCB8;border-radius:6px;padding:2px 6px;background:#FFFDF8;font-size:12px";
    capLabel.append("未来拆封日 ", capDate);
    leftOpts.append(idleLabel, lampLabel, capLabel);

    const sendBtn = mk("button", "sp-seal-btn", "封口投递");
    sendBtn.type = "button";
    sendBtn.onclick = () => {
      const content = ta.value.trim();
      if (!content) { setTip("先写下一句话再封口吧~"); return; }
      postBoardAction(
        {action: "post", content, mood_tag: pickedTag, lamp_mode: lampChk.checked, allow_idle_check: idleChk.checked, unlock_date: capDate.value || ""},
        "正在封口投递…",
        capDate.value ? `已用火漆封存，将于 ${capDate.value} 拆封` : (idleChk.checked ? "已投递，伙伴空闲时会自己来看看并留一句话~" : "已收进星邮信箱，只为你留一盏灯"),
      ).then(() => {
        ta.value = "";
        capDate.value = "";
        lampChk.checked = false;
        idleChk.checked = true;
        try { localStorage.removeItem(DRAFT_KEY); } catch {}
      });
    };
    optRow.append(leftOpts, sendBtn);
    comp.append(tagRow, ta, optRow);
    shell.append(comp);

    const filterRow = mk("div");
    filterRow.id = "sp-filter-row";
    filterRow.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px";
    shell.append(filterRow);

    const tip = mk("p", "sp-muted");
    tip.id = "sp-status-tip";
    tip.setAttribute("role", "status");
    shell.append(tip);

    const feed = mk("div");
    feed.id = "sp-feed-list";
    feed.style.cssText = "display:grid;gap:14px";
    shell.append(feed);
    host.append(shell);
  }

  function renderCard(post, listeners, today) {
    const isLamp = Boolean(post.lamp_mode);
    const card = mk("article", "sp-card" + (isLamp ? " is-lamp" : ""));
    const head = mk("div");
    head.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px";
    const metaLeft = mk("div");
    const dot = mk("span", "sp-lamp-dot");
    metaLeft.append(dot, mk("strong", "", post.mood_tag || "碎碎念"), mk("span", "sp-muted", ` · ${(post.created_at || "").replace("T", " ").slice(0, 16)}`));
    const badgeRight = mk("span", "sp-muted", post.pinned ? "📌 已置顶" : (post.status_note || "已收到，不打扰"));
    head.append(metaLeft, badgeRight);
    card.append(head);

    if (post.is_sealed) {
      const box = mk("div");
      box.style.cssText = "padding:14px;border:1px dashed #D6B78A;border-radius:10px;text-align:center";
      box.append(mk("p", "", `✉️ 这封写给未来自己的信已用火漆封存，将于 ${post.unlock_date} 解封`));
      card.append(box);
    } else if (post.unlock_date && !post.unsealed && today >= post.unlock_date) {
      const box = mk("div");
      box.style.cssText = "padding:14px;border:1px solid #E9A23B;border-radius:10px;text-align:center;display:grid;gap:8px";
      box.append(mk("strong", "", `✨ 写给 ${post.unlock_date} 的未来信件到期啦！`));
      const btn = mk("button", "sp-seal-btn", "拆开火漆读信");
      btn.type = "button";
      btn.onclick = () => postBoardAction({action: "unseal", post_id: post.post_id}, "正在拆封…", "信件已拆封");
      box.append(btn);
      card.append(box);
    } else {
      const body = mk("p");
      body.style.cssText = "margin:6px 0 8px;white-space:pre-wrap;overflow-wrap:anywhere";
      body.textContent = post.content || "";
      card.append(body);

      if (post.comic_ref && post.comic_ref.file) {
        const img = mk("img");
        img.src = apiPath(`/comics/image?character_id=${encodeURIComponent(post.comic_ref.character_id)}&comic_id=${encodeURIComponent(post.comic_ref.comic_id)}&file=${encodeURIComponent(post.comic_ref.file)}`);
        img.alt = post.comic_ref.title || "四格回忆漫画";
        img.style.cssText = "max-width:100%;max-height:360px;object-fit:contain;border-radius:10px;border:1px solid #E4D8C5;margin:6px 0";
        card.append(img);
      }

      const replies = Array.isArray(post.replies) ? post.replies : [];
      if (replies.length) {
        const tl = mk("div", "sp-timeline");
        for (const r of replies) {
          const row = mk("div");
          const who = mk("strong", "", `${r.speaker_name || r.speaker}${r.sticker ? " · " + r.sticker : ""}`);
          const tm = mk("span", "sp-muted", `  ${(r.at || "").slice(11, 16)}`);
          const txt = mk("p", "", r.text || "");
          txt.style.cssText = "margin:2px 0 0;font-size:14px;white-space:pre-wrap";
          row.append(who, tm, txt);
          tl.append(row);
        }
        card.append(tl);
      }

      // Invite specific companion(s) to listen (max 2 per post)
      const petReplies = replies.filter((r) => r.speaker !== "owner");
      const repliedSet = new Set(petReplies.map((r) => r.speaker));
      const invRow = mk("div");
      invRow.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:10px";
      if (petReplies.length < 2) {
        invRow.append(mk("span", "sp-muted", "想听谁聊聊："));
        for (const l of listeners) {
          if (repliedSet.has(l.character_id)) continue;
          const b = mk("button", "sp-pill", `请${l.name}听听`);
          b.type = "button";
          b.onclick = () => postBoardAction(
            {action: "invite_reply", post_id: post.post_id, character_id: l.character_id},
            `${l.name} 正在认真读你的信…`,
            `${l.name} 已经回信啦`,
          );
          invRow.append(b);
        }
      } else {
        invRow.append(mk("span", "sp-muted", "已有 2 位伙伴听过并回信，留点安静空间~"));
      }
      card.append(invRow);

      // Compact utility actions (no multi-turn chat box; deeper chat happens in QQ!)
      const foot = mk("div");
      foot.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:10px";
      const pinBtn = mk("button", "sp-pill", post.pinned ? "取消置顶" : "置顶");
      pinBtn.type = "button";
      pinBtn.onclick = () => postBoardAction({action: "pin", post_id: post.post_id}, "更新中…", "已更新置顶");
      const memBtn = mk("button", "sp-pill", post.saved_to_memory ? "已记进心里" : "请当前伙伴记进心里");
      memBtn.type = "button";
      memBtn.disabled = Boolean(post.saved_to_memory);
      memBtn.onclick = () => {
        const cid = (el("character") && el("character").value) || "hajimi";
        postBoardAction({action: "save_memory", post_id: post.post_id, character_id: cid}, "正在记住这段话…", "已悄悄记进本地长期记忆");
      };
      const delBtn = mk("button", "sp-pill", "删除");
      delBtn.type = "button";
      delBtn.onclick = () => postBoardAction({action: "delete", post_id: post.post_id}, "正在删除…", "已删除");
      foot.append(pinBtn, memBtn, delBtn, mk("span", "sp-muted", "想接着聊？直接去 QQ 找她~"));
      card.append(foot);
    }
    return card;
  }

  function renderBoard() {
    buildShell();
    if (!boardData) return;
    const fRow = el("sp-filter-row");
    const feed = el("sp-feed-list");
    if (!fRow || !feed) return;
    fRow.textContent = "";
    for (const tag of ["全部", ...(boardData.mood_tags || [])]) {
      const b = mk("button", "sp-pill" + (activeTag === tag ? " is-on" : ""), tag);
      b.type = "button";
      b.onclick = () => { activeTag = tag; loadBoard(false); };
      fRow.append(b);
    }
    if (boardData.due_capsules > 0) {
      fRow.append(mk("span", "sp-pill is-on", `✉️ 有 ${boardData.due_capsules} 封未来信到期可拆`));
    }

    feed.textContent = "";
    const posts = Array.isArray(boardData.posts) ? boardData.posts : [];
    if (!posts.length) {
      feed.append(mk("p", "sp-muted", "信箱现在空空的，随时把今天的碎碎念、疲惫或开心事放进来，这里永远只属于你。"));
      return;
    }
    for (const p of posts) feed.append(renderCard(p, boardData.listeners || [], boardData.today || ""));
  }

  async function loadBoard(showTip = false) {
    buildShell();
    try {
      const q = activeTag && activeTag !== "全部" ? `?mood_tag=${encodeURIComponent(activeTag)}` : "";
      boardData = await apiReq(`/starpost/board${q}`);
      renderBoard();
      if (showTip) setTip("星邮信箱已刷新");
    } catch (err) {
      if (showTip) setTip(err.message || "加载星邮树洞失败");
    }
  }

  window.cityLifeStarpostSendComic = async (comic) => {
    try {
      await postBoardAction({
        action: "post",
        content: `把刚画好的四格回忆《${comic.title || "小剧场"}》贴进树洞，留个纪念~`,
        mood_tag: "漫画留念",
        comic_ref: {
          character_id: comic.character_id || "hajimi",
          comic_id: comic.comic_id,
          title: comic.title || "四格回忆",
          file: comic.composed_file || comic.direct_file || "",
        },
      }, "正在贴进星邮树洞…", "已贴进「星邮树洞」，快去点伙伴聊聊吧！");
      const tabBtn = el("starpost-tab");
      if (tabBtn) tabBtn.click();
    } catch {}
  };

  document.addEventListener("DOMContentLoaded", () => {
    buildShell();
    const tabBtn = el("starpost-tab");
    if (tabBtn) tabBtn.addEventListener("click", () => loadBoard(false));
    setTimeout(() => loadBoard(false), 800);
  });
})();
