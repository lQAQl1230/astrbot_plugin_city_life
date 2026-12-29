"use strict";
(() => {
  const root = document.getElementById("draw-app");
  if (!root) return;
  const ST_CATS = [
    ["happy", "开心"], ["sad", "难过"], ["angry", "生气"], ["shy", "害羞"],
    ["act_cute", "卖萌"], ["tease", "调侃"], ["speechless", "无语"], ["shock", "震惊"],
    ["comfort", "安慰"], ["love", "喜欢"], ["sleepy", "犯困"], ["tired", "疲惫"],
    ["excited", "兴奋"], ["encourage", "加油"], ["greeting", "打招呼"], ["meme", "梗图"], ["daily", "日常"]
  ];
  const RATIO_LABELS = {
    "1:1": "1:1 头像/表情",
    "9:16": "9:16 手机壁纸",
    "16:9": "16:9 电脑壁纸",
    "21:9": "21:9 电视壁纸"
  };
  const BACKEND_LABELS = { auto: "自动（优先 ComfyUI）", comfy: "仅本机 ComfyUI", cloud: "云端生图（GPT）" };
  const SOURCE_LABELS = { live: "实时读取自 ComfyUI", disk: "读取自 ComfyUI 模型目录", builtin: "内置预设" };
  const REASON_TEXT = {
    disabled: "未开启伙伴自主画画",
    backend_unavailable: "当前所选生图后端未启用或未配置（可检查「设置」或开启云端权限）",
    cloud_disabled: "未允许伙伴自主使用云端生图",
    cloud_limit: "已达到今日云端生图上限",
    daily_limit: "该伙伴已达到今日自主画画上限",
    cooldown: "距上次自主画画间隔尚短",
    queue_full: "画室队列已满，请稍候",
    render_failed: "本次绘制未完成，请检查生图后端连接",
    request_error: "云端生图请求失败，请检查配置"
  };
  let ctx = null, data = null, selectedWorkId = "", filter = "all", rightTab = "create", collapsed = false;
  let busy = false, pollTimer = null, gen = 0, notifiedJobId = "";
  let draft = {
    title: "", prompt: "", mood: "平静", style: "default", character_preset: "default",
    style_strength: 0.45, character_strength: 0.85,
    style_strength_model: 0.45, style_strength_clip: 0.45,
    character_strength_model: 0.85, character_strength_clip: 0.75,
    adv_touched_style: false, adv_touched_char: false, adv_open: false,
    steps: "", cfg: "", seed: "-1", negative_extra: "",
    ratio: "1:1", backend: "auto", include_character: true
  };

  const el = (tag, parent, text = "", cls = "") => {
    const n = document.createElement(tag);
    if (text !== "") n.textContent = text;
    if (cls) n.className = cls;
    if (parent) parent.append(n);
    return n;
  };
  const btn = (parent, text, fn, cls = "") => {
    const b = el("button", parent, text, cls);
    b.type = "button";
    if (fn) b.onclick = () => run(fn);
    return b;
  };
  const api = (path, body) => window.cityLifeV2Fetch("/api/v2/draw/" + path,
    body ? { method: "POST", body: JSON.stringify(body) } : {});
  const cid = () => ctx?.character?.() || "hajimi";

  root.replaceChildren();
  const topbar = el("header", root, "", "draw-top");
  const notice = el("p", root, "", "draw-notice");
  notice.setAttribute("role", "status");
  const jobBar = el("div", root, "", "draw-job-bar");
  jobBar.hidden = true;
  const grid = el("div", root, "", "draw-grid");
  const leftCol = el("aside", grid, "", "draw-left");
  const centerCol = el("main", grid, "", "draw-center");
  const rightCol = el("aside", grid, "", "draw-right");

  function setNotice(msg, isError = false) {
    notice.textContent = msg || "";
    notice.classList.toggle("is-error", !!isError);
  }
  async function run(fn) {
    if (busy) return;
    busy = true;
    setNotice("");
    try { await fn(); }
    catch (e) { setNotice(e.message || "操作未完成", true); }
    finally { busy = false; }
  }
  function mediaUrl(rel) {
    if (!rel) return "";
    if (rel.startsWith("/api/v2/") && window.cityLifeV2Url) return window.cityLifeV2Url(rel, window.cityLifeV2Target());
    const base = window.cityLifeV2Target()?.baseUrl || "";
    return rel.startsWith("/") ? base + rel : rel;
  }
  function schedulePoll(active) {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    if (!active) return;
    pollTimer = setTimeout(() => {
      if (document.getElementById("bay")?.dataset.window === "draw" && !document.hidden) {
        void refresh(true);
      }
    }, 2500);
  }

  function renderTop() {
    topbar.replaceChildren();
    const titleWrap = el("div", topbar, "", "draw-brand");
    el("strong", titleWrap, "灵感画室");
    el("small", titleWrap, "ComfyUI & 云端生图 · 成品自动存入相册");

    const pills = el("div", topbar, "", "draw-pills");
    const b = data?.backends || {};
    const p1 = el("span", pills, b.comfy_enabled ? "● ComfyUI 就绪" : b.comfy_configured ? "○ ComfyUI 未开启" : "○ ComfyUI 未配置",
      "draw-pill" + (b.comfy_enabled ? " is-on" : ""));
    const p2 = el("span", pills, b.cloud_enabled ? "● 云端生图 就绪" : b.cloud_configured ? "○ 云端未开启" : "○ 云端未配置",
      "draw-pill" + (b.cloud_enabled ? " is-on" : ""));
    p1.title = "可在顶栏「设置 → 可视化与双后端生图开关」启用";
    p2.title = "可在顶栏「设置 → 云端生图」配置与启用";
    if (data?.presets?.lora_counts) {
      const c = data.presets.lora_counts;
      const fam = (data.presets.model_family || "anima").toUpperCase();
      el("span", pills, `ComfyUI ${fam} · ${c.style} 画风 / ${c.character} 人物`, "draw-pill draw-pill-muted");
    }
    if (data?.usage && data?.config) {
      const limAuto = data.config.auto_daily_limit ? "/" + data.config.auto_daily_limit : "/不限";
      const limCloud = data.config.cloud_daily_limit ? "/" + data.config.cloud_daily_limit : "/不限";
      el("span", pills, `今日自主 ${data.usage.auto}${limAuto} · 云端 ${data.usage.cloud}${limCloud}`, "draw-pill draw-pill-muted");
    }

    const actions = el("div", topbar, "", "draw-top-actions");
    const tCreate = btn(actions, "自由绘画", () => { rightTab = "create"; collapsed = false; renderAll(); },
      rightTab === "create" && !collapsed ? "is-active" : "");
    const tAuto = btn(actions, "自主与每日配图", () => { rightTab = "auto"; collapsed = false; renderAll(); },
      rightTab === "auto" && !collapsed ? "is-active" : "");
    tCreate.setAttribute("aria-pressed", String(rightTab === "create" && !collapsed));
    tAuto.setAttribute("aria-pressed", String(rightTab === "auto" && !collapsed));
    btn(actions, collapsed ? "展开面板" : "纯净画布", () => { collapsed = !collapsed; renderAll(); });
    btn(actions, "刷新", () => refresh(false));
  }

  function renderJob() {
    const job = data?.job || { status: "idle" };
    if (job.status === "running" || job.status === "queued") {
      jobBar.hidden = false;
      jobBar.className = "draw-job-bar is-running";
      jobBar.replaceChildren();
      el("span", jobBar, job.status === "running" ? "🎨 正在绘制作品并归档到相册…" : "⏳ 已加入画室队列，等待前一张完成…");
      el("i", jobBar, "", "draw-progress");
      schedulePoll(true);
      return;
    }
    jobBar.hidden = true;
    schedulePoll(false);
    if (!job.job_id || job.job_id === notifiedJobId) return;
    const failed = job.status === "failed";
    if (!failed && job.status !== "done") return;
    if (!failed && job.work_id) selectedWorkId = job.work_id;
    const message = failed
      ? "绘制未完成：" + (REASON_TEXT[job.error] || job.error || "请检查后端配置")
      : "作品已绘成并保存到虚拟手机相册！";
    setNotice(message, failed);
    ctx?.toast?.(message);
    notifiedJobId = job.job_id;
  }

  function filteredWorks() {
    const works = data?.works || [];
    if (filter === "pet") return works.filter(w => w.by_pet);
    if (filter === "owner") return works.filter(w => !w.by_pet);
    return works;
  }

  function renderLeft() {
    leftCol.replaceChildren();
    el("h4", leftCol, "画室作品集");
    const tabs = el("div", leftCol, "", "draw-filter-bar");
    for (const [k, label] of [["all", "全部"], ["pet", "伙伴自画"], ["owner", "主人创作"]]) {
      const b = btn(tabs, label, () => { filter = k; renderLeft(); renderCenter(); }, filter === k ? "is-active" : "");
      b.setAttribute("aria-pressed", String(filter === k));
    }
    const list = el("div", leftCol, "", "draw-work-list");
    const works = filteredWorks();
    if (!works.length) {
      el("p", list, "还没有画室作品，去右侧画一张或让伙伴自由创作吧。", "draw-empty");
      return;
    }
    if (!works.some(w => w.id === selectedWorkId)) selectedWorkId = works[0].id;
    for (const w of works) {
      const item = el("button", list, "", "draw-work-item" + (w.id === selectedWorkId ? " is-active" : ""));
      item.type = "button";
      item.onclick = () => { selectedWorkId = w.id; renderLeft(); renderCenter(); };
      const img = el("img", item);
      img.crossOrigin = "anonymous";
      img.alt = w.title || "画室作品";
      img.src = mediaUrl(w.url);
      const meta = el("div", item, "", "draw-work-meta");
      el("strong", meta, w.title || "未命名");
      el("small", meta, (w.by_pet ? "伙伴自画" : "主人创作") + " · " + (w.style_label || w.style || "") + " · " + w.ratio);
    }
  }

  function renderCenter() {
    centerCol.replaceChildren();
    const works = filteredWorks();
    const w = works.find(x => x.id === selectedWorkId) || works[0];
    const stage = el("div", centerCol, "", "draw-stage");
    if (!w) {
      el("div", stage, "", "draw-placeholder").textContent = "🎨 画布已就绪 · 作品绘制完成后会自动存入虚拟手机「相册」";
      return;
    }
    const img = el("img", stage, "", "draw-preview-img");
    img.crossOrigin = "anonymous";
    img.alt = w.title || "画室作品";
    img.src = mediaUrl(w.url);

    const info = el("div", centerCol, "", "draw-stage-info");
    el("strong", info, w.title || "画室作品");
    el("small", info, [
      w.by_pet ? "伙伴自主绘制" : "主人约稿绘制",
      w.backend === "cloud" ? "云端生图" : "本机 ComfyUI",
      w.style_label || data?.presets?.styles?.[w.style] || w.style,
      w.character_label || "",
      w.ratio,
      (w.created_at || "").slice(5, 16).replace("T", " ")
    ].filter(Boolean).join(" · "));
    if (w.prompt) el("p", info, w.prompt, "draw-prompt-echo");

    const bar = el("div", centerCol, "", "draw-stage-actions");
    btn(bar, "设为手机壁纸", async () => {
      await api("action", { action: "set_wallpaper", character_id: cid(), id: w.id, target_device: "phone" });
      setNotice("已设为当前伙伴的虚拟手机壁纸");
    });
    btn(bar, "设为电脑壁纸", async () => {
      await api("action", { action: "set_wallpaper", character_id: cid(), id: w.id, target_device: "pc" });
      setNotice("已设为当前伙伴的卧室电脑壁纸");
    });
    btn(bar, "设为电视壁纸", async () => {
      await api("action", { action: "set_wallpaper", character_id: cid(), id: w.id, target_device: "tv" });
      setNotice("已设为当前伙伴的客厅电视背景");
    });

    const stkWrap = el("div", bar, "", "draw-sticker-inline");
    const catSel = el("select", stkWrap);
    catSel.setAttribute("aria-label", "表情包分类");
    for (const [k, label] of ST_CATS) catSel.add(new Option(label, k));
    btn(stkWrap, "收入表情包", async () => {
      await api("action", { action: "add_sticker", character_id: cid(), id: w.id, category: catSel.value, caption: w.title || "画室作品" });
      setNotice("已收入表情包库（" + catSel.selectedOptions[0].text + "）");
    });

    btn(bar, "删除作品", async () => {
      if (!await window.cityLifeConfirm("删除这幅作品？相册中的对应图片也会一并移除。")) return;
      await api("action", { action: "delete_work", character_id: cid(), id: w.id });
      selectedWorkId = "";
      setNotice("已删除作品");
      await refresh(false);
    }, "draw-danger");
  }

  function populateGroupedSelect(sel, items, groups, currentVal) {
    sel.replaceChildren();
    const valid = new Set(items.map(i => i.id));
    const chosen = valid.has(currentVal) ? currentVal : (items[0]?.id || "default");
    for (const [kindSet, label] of groups) {
      const subset = items.filter(i => kindSet.includes(i.kind));
      if (!subset.length) continue;
      const og = document.createElement("optgroup");
      og.label = `${label}（${subset.length}）`;
      for (const item of subset) {
        const opt = new Option(item.label, item.id, false, item.id === chosen);
        if (item.lora) opt.title = item.lora;
        og.append(opt);
      }
      sel.append(og);
    }
    sel.value = chosen;
    return chosen;
  }

  function rangeField(parent, label, value, min, max, step, onChange) {
    const wrap = el("label", parent, "", "draw-field draw-range-field");
    const head = el("div", wrap, "", "draw-range-head");
    el("span", head, label);
    const out = el("output", head, Number(value).toFixed(2));
    const input = el("input", wrap);
    Object.assign(input, { type: "range", min, max, step, value });
    input.oninput = () => {
      out.textContent = Number(input.value).toFixed(2);
      onChange(Number(input.value));
    };
    return input;
  }

  function renderRight() {
    rightCol.hidden = collapsed;
    grid.classList.toggle("is-clean", collapsed);
    if (collapsed) return;
    rightCol.replaceChildren();
    if (rightTab === "auto") {
      renderAutoSettings();
      return;
    }
    const headRow = el("div", rightCol, "", "draw-right-head");
    el("h4", headRow, "自由绘画 / 让伙伴创作");
    btn(headRow, "↻ 扫描 ComfyUI", async () => {
      const next = await api("action", { action: "refresh_loras", character_id: cid() });
      data = next;
      const c = data?.presets?.lora_counts || { style: 0, character: 0 };
      setNotice(`已重新读取 ComfyUI（${SOURCE_LABELS[data?.presets?.lora_source] || "本地"}）：${c.style} 个画风、${c.character} 个人物`);
      renderAll();
    }, "draw-scan-btn");

    btn(rightCol, "✨ 一键带入今日行程与天气灵感", () => {
      const ins = data?.inspiration;
      if (!ins) return;
      draft.title = ins.title || draft.title;
      draft.prompt = ins.prompt || draft.prompt;
      draft.mood = ins.mood || "平静";
      draft.style = ins.style || "default";
      draft.character_preset = ins.character_preset || "default";
      draft.ratio = ins.ratio || "1:1";
      renderRight();
      setNotice("已填入当前角色今日灵感与推荐画风，可直接绘制或微调");
    }, "draw-inspire-btn");

    const titleIn = el("input", field(rightCol, "作品标题"));
    titleIn.maxLength = 80;
    titleIn.placeholder = "例如：星海湾雨后的咖啡馆";
    titleIn.value = draft.title;
    titleIn.oninput = () => { draft.title = titleIn.value; };

    const promptIn = el("textarea", field(rightCol, "画面灵感 / 提示词"));
    promptIn.rows = 3;
    promptIn.maxLength = 2000;
    promptIn.placeholder = "描述想画的画面、场景、光线或动作…";
    promptIn.value = draft.prompt;
    promptIn.oninput = () => { draft.prompt = promptIn.value; };

    // 动态读取 ComfyUI 画风预设
    const styleItems = data?.presets?.style_presets || [
      { id: "default", label: "角色默认画风（ComfyUI）", kind: "default" },
      { id: "anime", label: "日系插画", kind: "prompt" }
    ];
    const styleSel = el("select", field(rightCol, "画风预设（已对接 ComfyUI 画风 LoRA）"));
    draft.style = populateGroupedSelect(styleSel, styleItems, [
      [["default", "none"], "默认与直出"],
      [["comfy_lora"], "ComfyUI 已安装画风"],
      [["prompt"], "通用提示词画风"]
    ], draft.style);
    styleSel.onchange = () => { draft.style = styleSel.value; renderRight(); };

    if (draft.style.startsWith("lora:")) {
      rangeField(rightCol, "画风 LoRA 强度", draft.style_strength, 0, 1.5, 0.05, v => {
        draft.style_strength = v;
        if (!draft.adv_touched_style) { draft.style_strength_model = v; draft.style_strength_clip = v; }
      });
    }

    // 动态读取 ComfyUI 人物预设
    const charItems = data?.presets?.character_presets || [
      { id: "default", label: "当前角色预设（外观 + LoRA）", kind: "default" },
      { id: "none", label: "不加人物（纯风景 / 静物）", kind: "none" }
    ];
    const charSel = el("select", field(rightCol, "人物预设（内置伙伴 + ComfyUI 人物 LoRA）"));
    draft.character_preset = populateGroupedSelect(charSel, charItems, [
      [["default", "none"], "默认与纯风景"],
      [["builtin"], "内置伙伴预设"],
      [["comfy_lora"], "ComfyUI 已安装人物"]
    ], draft.character_preset);
    charSel.onchange = () => {
      draft.character_preset = charSel.value;
      if (draft.character_preset === "none") draft.include_character = false;
      else draft.include_character = true;
      renderRight();
    };

    if (draft.character_preset.startsWith("lora:")) {
      rangeField(rightCol, "人物 LoRA 强度", draft.character_strength, 0, 1.5, 0.05, v => {
        draft.character_strength = v;
        if (!draft.adv_touched_char) { draft.character_strength_model = v; draft.character_strength_clip = v; }
      });
    }

    // 高级选项：细调 LoRA 模型/CLIP 强度、采样步数、CFG、种子与负面词
    const adv = el("details", rightCol, "", "draw-adv");
    adv.open = !!draft.adv_open;
    adv.ontoggle = () => { draft.adv_open = adv.open; };
    el("summary", adv, "⚙ 高级选项（LoRA 强度 / 步数 / CFG / 种子）");
    const advBody = el("div", adv, "", "draw-adv-body");
    rangeField(advBody, "画风模型强度（Model）", draft.style_strength_model, 0, 1.5, 0.05, v => {
      draft.style_strength_model = v; draft.adv_touched_style = true;
    });
    rangeField(advBody, "画风文本强度（CLIP）", draft.style_strength_clip, 0, 1.5, 0.05, v => {
      draft.style_strength_clip = v; draft.adv_touched_style = true;
    });
    rangeField(advBody, "人物模型强度（Model）", draft.character_strength_model, 0, 1.5, 0.05, v => {
      draft.character_strength_model = v; draft.adv_touched_char = true;
    });
    rangeField(advBody, "人物文本强度（CLIP）", draft.character_strength_clip, 0, 1.5, 0.05, v => {
      draft.character_strength_clip = v; draft.adv_touched_char = true;
    });
    const numRow = el("div", advBody, "", "draw-adv-grid");
    const stepsIn = el("input", field(numRow, "采样步数（留空默认）"));
    Object.assign(stepsIn, { type: "number", min: 1, max: 60, placeholder: "默认", value: draft.steps });
    stepsIn.oninput = () => { draft.steps = stepsIn.value; };
    const cfgIn = el("input", field(numRow, "CFG（留空默认）"));
    Object.assign(cfgIn, { type: "number", min: 1, max: 15, step: 0.5, placeholder: "默认", value: draft.cfg });
    cfgIn.oninput = () => { draft.cfg = cfgIn.value; };
    const seedIn = el("input", field(advBody, "随机种子（-1 = 每次随机）"));
    Object.assign(seedIn, { type: "number", min: -1, max: 2147483647, value: draft.seed });
    seedIn.oninput = () => { draft.seed = seedIn.value; };
    const negIn = el("input", field(advBody, "追加负面提示词（可选）"));
    Object.assign(negIn, { maxLength: 500, placeholder: "例如：text, logo, monochrome", value: draft.negative_extra });
    negIn.oninput = () => { draft.negative_extra = negIn.value; };
    btn(advBody, "恢复默认高级参数", () => {
      Object.assign(draft, {
        style_strength: 0.45, character_strength: 0.85,
        style_strength_model: 0.45, style_strength_clip: 0.45,
        character_strength_model: 0.85, character_strength_clip: 0.75,
        adv_touched_style: false, adv_touched_char: false,
        steps: "", cfg: "", seed: "-1", negative_extra: ""
      });
      renderRight();
    });

    const ratioSel = el("select", field(rightCol, "画幅比例"));
    for (const k of Object.keys(data?.presets?.ratios || RATIO_LABELS)) {
      ratioSel.add(new Option(RATIO_LABELS[k] || k, k, false, draft.ratio === k));
    }
    ratioSel.onchange = () => { draft.ratio = ratioSel.value; };

    const backendSel = el("select", field(rightCol, "生图引擎"));
    for (const [k, label] of Object.entries(BACKEND_LABELS)) {
      backendSel.add(new Option(label, k, false, draft.backend === k));
    }
    backendSel.onchange = () => { draft.backend = backendSel.value; };

    const submitBar = el("div", rightCol, "", "draw-submit-bar");
    btn(submitBar, "开始绘制", async () => {
      if (!draft.prompt.trim()) { setNotice("请先输入画面灵感，或点上方「一键带入今日灵感」", true); return; }
      const payload = {
        action: "generate",
        character_id: cid(),
        title: draft.title.trim() || "画室作品",
        prompt: draft.prompt.trim(),
        mood: draft.mood || "平静",
        style: draft.style,
        character_preset: draft.character_preset,
        style_strength: draft.style_strength,
        character_strength: draft.character_strength,
        ratio: draft.ratio,
        backend: draft.backend,
        include_character: draft.character_preset !== "none"
      };
      if (draft.adv_touched_style || draft.style.startsWith("lora:")) {
        payload.style_strength_model = draft.style_strength_model;
        payload.style_strength_clip = draft.style_strength_clip;
      }
      if (draft.adv_touched_char || draft.character_preset.startsWith("lora:")) {
        payload.character_strength_model = draft.character_strength_model;
        payload.character_strength_clip = draft.character_strength_clip;
      }
      if (String(draft.steps).trim() !== "") payload.steps = Math.trunc(Number(draft.steps));
      if (String(draft.cfg).trim() !== "") payload.cfg = Number(draft.cfg);
      if (String(draft.seed).trim() !== "" && Number(draft.seed) >= 0) payload.seed = Math.trunc(Number(draft.seed));
      if (draft.negative_extra.trim()) payload.negative_extra = draft.negative_extra.trim();
      const res = await api("action", payload);
      if (res.status === "skipped") {
        setNotice(REASON_TEXT[res.reason] || res.reason || "当前无法开始绘制", true);
      } else {
        setNotice("已加入画室绘制队列，完成后自动存入相册");
      }
      await refresh(true);
    }, "draw-primary");

    btn(submitBar, "🎲 让伙伴自己决定画一张", async () => {
      const res = await api("action", {
        action: "pet_decide",
        character_id: cid(),
        backend: draft.backend
      });
      if (res.status === "skipped") {
        setNotice(REASON_TEXT[res.reason] || res.reason || "当前无法自主绘制", true);
      } else {
        setNotice("伙伴挑好了自己的灵感和画风，正在画布上绘制并准备存进相册！");
      }
      await refresh(true);
    });
  }

  function renderAutoSettings() {
    const c = data?.config || {};
    const styleLoras = (data?.presets?.style_presets || []).filter(x => x.kind === "comfy_lora");

    el("h4", rightCol, "伙伴自主画画设置（次数全由你定）");
    el("p", rightCol, "开启后，空闲且清醒的伙伴会自己挑选 ComfyUI 里的画风并决定画什么，成品自动存进她的虚拟手机相册。", "draw-help");

    const autoEn = checkRow(rightCol, "允许伙伴自己决定画画", !!c.auto_enabled);
    const allowCloud = checkRow(rightCol, "允许自主画画使用云端生图（GPT）", !!c.auto_allow_cloud);

    const backendSel = el("select", field(rightCol, "自主画画优先引擎"));
    for (const [k, label] of Object.entries(BACKEND_LABELS)) {
      backendSel.add(new Option(label, k, false, c.auto_backend === k));
    }

    const dailyIn = numberField(rightCol, "每只伙伴每日自主上限（0 = 不限）", c.auto_daily_limit ?? 2, 0, 50);
    const cloudIn = numberField(rightCol, "云端生图全局每日上限（0 = 不限）", c.cloud_daily_limit ?? 4, 0, 100);
    const coolIn = numberField(rightCol, "同角色最短自主绘画间隔（分钟）", c.auto_cooldown_min ?? 120, 10, 720);

    // 每日剧本 ComfyUI 配图画风联动
    const dailyBox = el("div", rightCol, "", "draw-daily-box");
    el("h4", dailyBox, "每日剧本 ComfyUI 配图画风联动");
    el("p", dailyBox, "让每天的行程配图也能自动切换或固定使用你 ComfyUI 里安装的画风 LoRA 与强度。", "draw-help");

    const modeSel = el("select", field(dailyBox, "每日剧本画风模式"));
    for (const [k, label] of [
      ["default", "沿用角色固定画风（默认）"],
      ["rotate", "多样轮换（每段行程自动切换画风 LoRA）"],
      ["fixed", "固定使用指定画风 LoRA"]
    ]) {
      modeSel.add(new Option(label, k, false, (c.daily_style_mode || "default") === k));
    }

    const fixedWrap = el("div", dailyBox);
    const fixedSel = el("select", field(fixedWrap, "每日固定画风 LoRA"));
    fixedSel.add(new Option("（请选择已安装的画风 LoRA）", ""));
    for (const item of styleLoras) {
      fixedSel.add(new Option(item.label, item.lora, false, c.daily_style_lora === item.lora));
    }

    const poolWrap = el("div", dailyBox, "", "draw-pool-wrap");
    el("span", poolWrap, `轮换画风池（勾选限定范围；全不选 = 从全部 ${styleLoras.length} 个兼容画风轮换）`, "draw-pool-hint");
    const poolGrid = el("div", poolWrap, "", "draw-pool-grid");
    const chosenPool = new Set(c.daily_style_pool || []);
    const poolBoxes = [];
    for (const item of styleLoras) {
      const chip = el("label", poolGrid, "", "draw-pool-chip");
      const box = el("input", chip);
      box.type = "checkbox";
      box.value = item.lora;
      box.checked = chosenPool.has(item.lora);
      chip.append(item.label);
      poolBoxes.push(box);
    }

    const syncDailyVis = () => {
      fixedWrap.hidden = modeSel.value !== "fixed";
      poolWrap.hidden = modeSel.value !== "rotate";
    };
    modeSel.onchange = syncDailyVis;
    syncDailyVis();

    let dStyleM = c.daily_style_strength_model ?? 0.45;
    let dStyleC = c.daily_style_strength_clip ?? 0.45;
    rangeField(dailyBox, "每日配图画风模型强度（Model）", dStyleM, 0, 1.5, 0.05, v => { dStyleM = v; });
    rangeField(dailyBox, "每日配图画风文本强度（CLIP）", dStyleC, 0, 1.5, 0.05, v => { dStyleC = v; });

    const charRow = el("div", dailyBox, "", "draw-adv-grid");
    const dCharMIn = el("input", field(charRow, "人物模型强度（留空默认）"));
    Object.assign(dCharMIn, { type: "number", min: 0, max: 1.5, step: 0.05, placeholder: "角色默认",
      value: c.daily_char_strength_model ?? "" });
    const dCharCIn = el("input", field(charRow, "人物文本强度（留空默认）"));
    Object.assign(dCharCIn, { type: "number", min: 0, max: 1.5, step: 0.05, placeholder: "角色默认",
      value: c.daily_char_strength_clip ?? "" });

    btn(rightCol, "保存画室与每日配图设置", async () => {
      const pool = poolBoxes.filter(b => b.checked).map(b => b.value).slice(0, 30);
      await api("action", {
        action: "update_config",
        config: {
          auto_enabled: autoEn.checked,
          auto_allow_cloud: allowCloud.checked,
          auto_backend: backendSel.value,
          auto_daily_limit: Math.max(0, Math.min(50, Math.trunc(Number(dailyIn.value) || 0))),
          cloud_daily_limit: Math.max(0, Math.min(100, Math.trunc(Number(cloudIn.value) || 0))),
          auto_cooldown_min: Math.max(10, Math.min(720, Math.trunc(Number(coolIn.value) || 120))),
          daily_style_mode: modeSel.value,
          daily_style_lora: modeSel.value === "fixed" ? fixedSel.value : "",
          daily_style_pool: pool,
          daily_style_strength_model: dStyleM,
          daily_style_strength_clip: dStyleC,
          daily_char_strength_model: String(dCharMIn.value).trim() === "" ? null : Number(dCharMIn.value),
          daily_char_strength_clip: String(dCharCIn.value).trim() === "" ? null : Number(dCharCIn.value)
        }
      });
      setNotice("画室自主设置与每日剧本配图画风联动已保存！");
      await refresh(false);
    }, "draw-primary");
  }

  function field(parent, label) {
    const wrap = el("label", parent, "", "draw-field");
    el("span", wrap, label);
    return wrap;
  }
  function checkRow(parent, label, checked) {
    const row = el("label", parent, "", "draw-check");
    const box = el("input", row);
    box.type = "checkbox";
    box.checked = checked;
    row.append(label);
    return box;
  }
  function numberField(parent, label, value, min, max) {
    const input = el("input", field(parent, label));
    input.type = "number";
    input.min = min;
    input.max = max;
    input.value = value;
    return input;
  }

  function renderAll() {
    renderTop();
    renderJob();
    renderLeft();
    renderCenter();
    renderRight();
  }

  async function refresh(silent = false) {
    const ticket = ++gen;
    try {
      const next = await api("state?character_id=" + encodeURIComponent(cid()));
      if (ticket !== gen) return;
      data = next;
      renderAll();
    } catch (e) {
      if (ticket === gen && !silent) setNotice("画室加载失败：" + (e.message || ""), true);
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && document.getElementById("bay")?.dataset.window === "draw") void refresh(true);
  });

  window.cityLifeDraw = {
    open(nextCtx) {
      ctx = nextCtx || ctx;
      selectedWorkId = "";
      void refresh(false);
    },
    refresh: () => refresh(false)
  };
})();
