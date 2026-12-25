"use strict";
(() => {
  const el = (id) => document.getElementById(id);
  const mk = (tag, cls = "", txt = "") => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (txt) n.textContent = txt;
    return n;
  };
  let busy = false;
  let lastComics = [];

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
    if (!b) return path;
    return b + (path.startsWith("/") ? path : "/" + path);
  }

  function currentChar() {
    return (el("character") && el("character").value) || "hajimi";
  }

  function setStatus(msg) {
    const node = el("comic-status");
    if (node) node.textContent = msg || "";
  }

  async function req(path, opts = {}) {
    const resp = await fetch(apiPath(path), {
      cache: "no-store",
      headers: {"Content-Type": "application/json", ...(opts.headers || {})},
      ...opts,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.ok === false && !data.comic) {
      throw new Error(data.error || data.reason || `请求失败 (${resp.status})`);
    }
    return data;
  }

  function renderCandidates(list) {
    const sel = el("comic-event-select");
    if (!sel) return;
    const prev = sel.value;
    sel.textContent = "";
    if (!Array.isArray(list) || !list.length) {
      const opt = mk("option", "", "暂无已发生的真实事件（请先生成今日行程）");
      opt.value = "";
      sel.append(opt);
      return;
    }
    for (const ev of list) {
      const opt = mk("option", "", `${ev.date || ""} · ${ev.title || ev.summary || ev.event_id}`);
      opt.value = ev.event_id || "";
      sel.append(opt);
    }
    if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
  }

  function buildImageUrl(cid, comicId, file) {
    return apiPath(
      `/comics/image?character_id=${encodeURIComponent(cid)}&comic_id=${encodeURIComponent(comicId)}&file=${encodeURIComponent(file)}&t=${Date.now()}`
    );
  }

  async function postAction(payload, pendingText) {
    if (busy) return;
    busy = true;
    setStatus(pendingText || "处理中…");
    try {
      const data = await req("/comics", {method: "POST", body: JSON.stringify({character_id: currentChar(), ...payload})});
      setStatus(data.reason || (data.ok ? "操作完成" : "操作未完成"));
      await loadComics(false);
    } catch (err) {
      setStatus(err.message || "漫画操作失败");
    } finally {
      busy = false;
    }
  }

  function renderComicCard(comic) {
    const cid = comic.character_id || currentChar();
    const card = mk("article", "comic-item");
    card.style.cssText = "border:1px solid #d9d3c5;border-radius:12px;padding:12px;background:#fcfaf5;display:grid;gap:10px";

    const head = mk("div");
    head.style.cssText = "display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;align-items:center";
    const titleWrap = mk("div");
    titleWrap.append(
      mk("strong", "", `《${comic.title || "四格回忆"}》 `),
      mk("span", "subtle", `${comic.date || ""} · ${comic.layout === "1x4" ? "1×4条漫" : "2×2四格"} · ${comic.mode === "cloud_direct" ? "云端直出" : "逐格合成"} · 状态:${comic.status || "draft"}`)
    );
    const privacy = mk("span", "subtle", comic.shared ? `已分享(${(comic.share_targets || []).join(",")})` : "私密收藏");
    head.append(titleWrap, privacy);
    card.append(head);

    if (comic.composed_file || comic.direct_file) {
      const imgFile = comic.composed_file || comic.direct_file;
      const img = mk("img");
      img.src = buildImageUrl(cid, comic.comic_id, imgFile);
      img.alt = comic.title || "四格漫画";
      img.style.cssText = "max-width:100%;max-height:420px;object-fit:contain;border-radius:8px;border:1px solid #e2dccd;background:#faf6ee";
      card.append(img);
    }

    const panelGrid = mk("div");
    panelGrid.style.cssText = "display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px";
    const capInputs = [];
    for (const p of (comic.panels || [])) {
      const box = mk("div");
      box.style.cssText = "border:1px solid #e5dfd2;border-radius:8px;padding:8px;background:#fff;display:grid;gap:6px";
      const rowTop = mk("div");
      rowTop.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:6px";
      rowTop.append(mk("strong", "", `${p.beat || (p.panel_index + 1)} · 第${p.panel_index + 1}格`), mk("span", "subtle", p.status || "pending"));
      const inp = mk("input");
      inp.type = "text";
      inp.maxLength = 36;
      inp.value = p.caption || "";
      inp.placeholder = "这格气泡台词（最多36字）";
      capInputs.push({panel_index: p.panel_index, input: inp});
      box.append(rowTop, inp);
      if (comic.mode !== "cloud_direct") {
        const redrawBtn = mk("button", "", `重画第 ${p.panel_index + 1} 格`);
        redrawBtn.type = "button";
        redrawBtn.onclick = () => postAction({action: "redraw_panel", comic_id: comic.comic_id, panel_index: p.panel_index}, `正在重画第 ${p.panel_index + 1} 格…`);
        box.append(redrawBtn);
      }
      if (p.error) box.append(mk("small", "subtle", `失败: ${p.error}`));
      panelGrid.append(box);
    }
    card.append(panelGrid);

    const actions = mk("div");
    actions.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;align-items:center";

    const saveBtn = mk("button", "", "保存分镜/排版");
    saveBtn.type = "button";
    const layoutToggle = mk("select");
    for (const [v, t] of [["2x2", "2×2四格"], ["1x4", "1×4竖条"]]) {
      const o = mk("option", "", t);
      o.value = v;
      layoutToggle.append(o);
    }
    layoutToggle.value = comic.layout === "1x4" ? "1x4" : "2x2";
    const bubbleToggle = mk("select");
    for (const [v, t] of [["outside", "框外零遮挡气泡"], ["smart_v", "画内竖排避让"], ["smart_h", "画内横排避让"]]) {
      const o = mk("option", "", t);
      o.value = v;
      bubbleToggle.append(o);
    }
    bubbleToggle.value = ["outside", "smart_v", "smart_h"].includes(comic.bubble_mode) ? comic.bubble_mode : "outside";
    if (comic.mode === "cloud_direct") { layoutToggle.disabled = true; bubbleToggle.disabled = true; }
    saveBtn.onclick = () => postAction({
      action: "update",
      comic_id: comic.comic_id,
      patch: {layout: layoutToggle.value, bubble_mode: bubbleToggle.value, panels: capInputs.map((c) => ({panel_index: c.panel_index, caption: c.input.value}))},
    }, "正在保存分镜并更新排版…");

    const renderBtn = mk("button", "primary", comic.status === "partial" ? "断点续画剩余格" : (comic.status === "rendered" ? "重新合成成品图" : "开始绘制四格"));
    renderBtn.type = "button";
    renderBtn.onclick = () => postAction(
      comic.status === "rendered" ? {action: "compose", comic_id: comic.comic_id} : {action: "render", comic_id: comic.comic_id, resume: true},
      comic.status === "rendered" ? "正在重新合成高清排版…" : "正在绘制四格漫画（可能需要一点时间）…",
    );

    actions.append(layoutToggle, bubbleToggle, saveBtn, renderBtn);

    if (comic.composed_file || comic.direct_file) {
      const dl = mk("a", "", "下载高清 PNG");
      dl.href = buildImageUrl(cid, comic.comic_id, comic.composed_file || comic.direct_file);
      dl.download = `${comic.comic_id}_${comic.layout || "2x2"}.png`;
      dl.style.cssText = "padding:4px 10px;border:1px solid #4e7a5b;border-radius:6px;color:#2f5c3d;text-decoration:none;font-size:12px";
      const shareFeed = mk("button", "", "分享到同城动态");
      shareFeed.type = "button";
      shareFeed.onclick = () => postAction({action: "share", comic_id: comic.comic_id, target: "city_feed"}, "正在分享到同城动态…");
      const shareQQ = mk("button", "", "分享到虚拟QQ");
      shareQQ.type = "button";
      shareQQ.onclick = () => postAction({action: "share", comic_id: comic.comic_id, target: "virtual_qq"}, "正在分享到虚拟QQ…");
      const toTree = mk("button", "", "贴进星邮树洞");
      toTree.type = "button";
      toTree.onclick = () => { if (typeof window.cityLifeStarpostSendComic === "function") window.cityLifeStarpostSendComic(comic); };
      actions.append(dl, toTree, shareFeed, shareQQ);
    }

    const delBtn = mk("button", "", "删除");
    delBtn.type = "button";
    delBtn.onclick = () => postAction({action: "delete", comic_id: comic.comic_id}, "正在删除漫画…");
    actions.append(delBtn);

    card.append(actions);
    return card;
  }

  function renderComicList(comics) {
    const box = el("comic-list");
    if (!box) return;
    box.textContent = "";
    lastComics = Array.isArray(comics) ? comics : [];
    if (!lastComics.length) {
      box.append(mk("p", "empty-state", "还没有四格回忆漫画，挑选上面的真实事件来画第一篇吧~"));
      return;
    }
    for (const c of lastComics) box.append(renderComicCard(c));
  }

  async function loadComics(showMsg = false) {
    if (!el("comic-card")) return;
    try {
      const data = await req(`/comics?character_id=${encodeURIComponent(currentChar())}`);
      const badge = el("comic-quota-badge");
      if (badge) badge.textContent = `每周漫画上限：${data.weekly_limit ?? 2} 篇`;
      renderCandidates(data.candidates || []);
      renderComicList(data.comics || []);
      if (showMsg) setStatus("漫画册已刷新");
    } catch (err) {
      if (showMsg) setStatus(err.message || "漫画册加载失败");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const refreshBtn = el("comic-refresh");
    const createBtn = el("comic-create");
    const charSel = el("character");
    const mainRefresh = el("refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", () => loadComics(true));
    if (createBtn) createBtn.addEventListener("click", () => postAction({
      action: "draft",
      event_id: (el("comic-event-select") && el("comic-event-select").value) || "",
      layout: (el("comic-layout") && el("comic-layout").value) || "2x2",
      comic_style: (el("comic-style") && el("comic-style").value) || "cel",
      bubble_mode: (el("comic-bubble") && el("comic-bubble").value) || "outside",
      mode: (el("comic-mode") && el("comic-mode").value) || "four_panel",
      backend: (el("comic-backend") && el("comic-backend").value) || "",
    }, "正在生成四格分镜草稿…"));
    if (charSel) charSel.addEventListener("change", () => setTimeout(() => loadComics(false), 120));
    if (mainRefresh) mainRefresh.addEventListener("click", () => setTimeout(() => loadComics(false), 300));
    setTimeout(() => loadComics(false), 600);
  });
})();
