"use strict";
(() => {
  const root = document.getElementById("api-center");
  const api = "/api/v2/api-center/";
  const presets = {zero_config: "零配置（推荐）", single_key: "单 Key", expert: "专家全分流"};
  const modes = {slim: "精简 5+10 省 Token", all: "全量 15 工具"};
  const channels = {ffmpeg_only: "FFmpeg 本地合成", openai_compat: "OpenAI 兼容", jimeng: "即梦",
    veo: "Veo", custom_http: "自定义 HTTP", comfy_i2v: "ComfyUI 图生视频"};
  const providers = {api_base: "接口地址", model: "模型", submit_url: "提交地址", poll_url_template: "轮询地址模板",
    auth_header: "认证头", allow_local_webhook: "允许本机 Webhook", workflow_name: "工作流文件名",
    positive_node_id: "正向节点", image_node_id: "图像节点", seed_node_id: "种子节点", min_free_mb: "可用显存下限（MB）"};
  const mapTargets = {amap_web_key: "map:amap_web", amap_js_key: "map:amap_js", baidu_ak: "map:baidu"};
  let owner, pending, dirty, epoch = 0, recent = {}, snapshot;

  function add(parent, tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = "ac-" + cls;
    if (text !== undefined) node.textContent = text;
    parent.append(node);
    return node;
  }
  function button(parent, title, click, cls) {
    const node = add(parent, "button", title, cls);
    node.type = "button";
    node.onclick = click;
    return node;
  }
  function reset() {
    epoch++;
    owner = null;
    recent = {};
    pending = dirty = false;
    root.textContent = "API 中心 · 等待本机服务";
    root.removeAttribute("inert");
  }
  async function load(toast, sync) {
    const target = window.cityLifeV2Target();
    if (target !== owner) reset();
    if (!target?.serverId || dirty || pending) return;
    owner = target;
    const version = ++epoch;
    pending = true;
    const current = () => version === epoch && target === window.cityLifeV2Target();
    try {
      const data = await window.cityLifeV2Fetch(api + "state", {target});
      if (current() && !dirty) render(data, target, toast, sync);
    } catch {
      if (current()) {
        root.textContent = "API 中心暂时无法连接　";
        button(root, "重试", () => load(toast, sync));
      }
    } finally {
      if (current()) pending = false;
    }
  }

  function render(data, target, toast, sync) {
    const open = new Set([...root.querySelectorAll("details[open]")].map(d => d.dataset.name));
    root.replaceChildren();
    dirty = false;
    const cfg = data.config;
    const signature = JSON.stringify([cfg, data.has_key]);
    if (snapshot !== signature) recent = {};
    snapshot = signature;
    if (data.checks) recent = data.checks;
    const request = body => window.cityLifeV2Fetch(api + "action", {target, method: "POST", body: JSON.stringify(body)});
    const rows = new Map(), badges = new Map();
    const groupIds = data.group_targets;
    const subgroups = {music: ["acestep_url", "ollama_url"]};
    for (const id of Object.keys(cfg.video_backends.providers)) subgroups[id] = ["video:" + id];
    subgroups.custom_http.push("video:custom_http_poll");
    const fields = [];
    const header = add(root, "div", undefined, "head");
    add(header, "h2", "API 中心");
    const change = add(header, "span", "", "hint");
    button(header, "🔗 一键检测全部链接", () => diagnose("all"), "probe-all");
    add(root, "p", "分组和全部检测使用已保存配置。行内检测可试填地址，密钥仅使用原地址的已存值。", "hint");
    const mark = () => { dirty = true; change.textContent = "有未保存的更改"; };
    const strips = add(root, "div", undefined, "row");
    const selections = {preset: data.preset, tool_mount_mode: data.tool_mount_mode};
    function pills(key, names, label) {
      const strip = add(strips, "div", undefined, "pills");
      strip.setAttribute("role", "group");
      strip.setAttribute("aria-label", label);
      for (const [value, name] of Object.entries(names)) {
        const b = button(strip, name, () => {
          selections[key] = value;
          for (const item of strip.children) item.setAttribute("aria-pressed", String(item === b));
          mark();
          update();
          if (key === "preset" && value !== "zero_config") text.open = true;
        });
        b.setAttribute("aria-pressed", String(value === selections[key]));
      }
    }
    pills("preset", presets, "模型预设");
    pills("tool_mount_mode", modes, "工具挂载");
    if (data.inherited_count) add(root, "p", "已从原有 AstrBot 配置平滑继承 " + data.inherited_count + " 项，无需重复填写", "inherit");

    function paint(node, status, message) {
      node.dataset.status = status;
      node.textContent = message;
    }
    function refreshChecks(busy = []) {
      for (const [id, row] of rows) {
        const result = recent[id];
        if (busy.includes(id)) paint(row.status, "pending", "检测中…");
        else if (result) paint(row.status, result.status, result.message);
        else if (id === "video:custom_http_poll" && !row.input.value.trim()) paint(row.status, "unconfigured", "未配置地址");
        else paint(row.status, "idle", "待检测");
      }
      for (const [group, badge] of badges) {
        const ids = subgroups[group] || groupIds[group];
        const results = ids.map(id => recent[id]).filter(Boolean);
        badge.hidden = !!subgroups[group] && !results.length && !ids.some(id => busy.includes(id));
        const issues = results.filter(r => ["error", "warn"].includes(r.status));
        const online = results.filter(r => r.ok);
        badge.title = ids.filter(id => recent[id]).map(id => rows.get(id).title + " · " + recent[id].message).join("\n");
        if (ids.some(id => busy.includes(id))) paint(badge, "pending", "检测中…");
        else if (issues.length) paint(badge, issues.some(r => r.status === "error") ? "error" : "warn", issues.length + " 项异常");
        else if (online.length) paint(badge, "ok", "连通 " + Math.max(...online.map(r => r.latency_ms)) + "ms");
        else paint(badge, "idle", results.length ? "未配置" : "待检测");
      }
    }
    function linkCheck(box, id, title, input) {
      box.classList.add("ac-link");
      const check = button(box, "检测", () => diagnose(null, id), "probe");
      check.setAttribute("aria-label", "检测" + title);
      const status = add(box, "span", "", "diagnosis");
      status.setAttribute("role", "status");
      rows.set(id, {status, input, title, saved: input?.value.trim()});
      if (id !== "video:comfy_i2v") input?.addEventListener("input", () => {
        delete recent[id];
        if (id === "comfy_url") delete recent["video:comfy_i2v"];
        refreshChecks();
      });
    }
    async function diagnose(group, id) {
      if (pending || owner !== target || target !== window.cityLifeV2Target()) return;
      const ids = id ? [id] : group === "all" ? [...new Set(Object.values(groupIds).flat())] : groupIds[group];
      const body = id ? {action: "test_target", target: id} : {action: "test_group", group};
      const input = rows.get(id)?.input;
      const draft = input?.value.trim();
      if (draft && draft !== rows.get(id).saved && !draft.includes("***")) body.url = draft;
      const version = epoch;
      const controls = root.querySelectorAll(".ac-probe, .ac-probe-all, .ac-footer button");
      pending = true;
      for (const control of controls) control.disabled = true;
      refreshChecks(ids);
      try {
        const result = await request(body);
        if (version !== epoch || owner !== target || target !== window.cityLifeV2Target()) return;
        if (input && input.value.trim() !== draft) return;
        if (!id) {
          Object.assign(groupIds, result.group_targets);
          if (group === "all") recent = {};
          for (const [name, info] of Object.entries(result.groups)) {
            if (group !== "all" && group !== name) continue;
            const summary = badges.get(name).parentElement;
            setLamp(summary.querySelector(".ac-light"), info.status);
            summary.querySelector(".ac-summary").textContent = channels[info.summary] || info.summary;
          }
        }
        for (const [key, detail] of Object.entries(result.checks)) {
          const row = rows.get(key);
          const different = row.input && row.input.value.trim() !== row.saved;
          const note = different ? (body.url ? "试填地址 · " : "已保存地址 · ") : "";
          recent[key] = {...detail, message: note + detail.message};
        }
        if (!id && dirty) toast("已检测保存的地址，试填地址请点行内检测");
      } catch {
        if (version === epoch) {
          for (const key of ids) recent[key] = {status: "error", message: "无法完成检测，请检查本机服务"};
        }
      } finally {
        if (version === epoch) {
          pending = false;
          for (const control of controls) control.disabled = false;
          refreshChecks();
        }
      }
    }

    function setLamp(light, status) {
      light.dataset.lamp = status;
      light.title = {green: "配置就绪", yellow: "待配置或降级", gray: "未启用"}[status];
      light.setAttribute("aria-label", light.title);
    }
    function fold(parent, name, title) {
      const block = add(parent, "details", undefined, "fold");
      block.open = open.has(name);
      block.dataset.name = name;
      const summary = add(block, "summary");
      const group = data.groups[name];
      if (group) {
        const light = add(summary, "span", undefined, "light");
        setLamp(light, group.status);
        light.setAttribute("role", "img");
      }
      add(summary, "strong", title);
      if (group) {
        add(summary, "span", channels[group.summary] || group.summary, "summary");
        const check = button(summary, "🔗 检测", event => {
          event.preventDefault();
          event.stopPropagation();
          diagnose(name);
        }, "probe");
        check.setAttribute("aria-label", "检测" + title + "组");
      }
      if (group || subgroups[name]) {
        const badge = add(summary, "span", "", "badge");
        badge.setAttribute("role", "status");
        badges.set(name, badge);
      }
      return block;
    }
    const tools = fold(root, "tools", "当前常驻 " + data.tools.resident.length + " / 动态 " + data.tools.dynamic.length);
    for (const [name, list] of [["常驻", data.tools.resident], ["动态", data.tools.dynamic]]) {
      if (list.length) add(tools, "p", name + "　" + list.map(x => x.replace(/^city_life_/, "")).join(" · "), "hint");
    }
    const drawers = add(root, "div", undefined, "drawers");
    const grid = parent => add(parent, "div", undefined, "grid");
    const hint = (parent, message) => add(parent, "p", message, "hint");
    function field(parent, path, title, options) {
      const keys = path.split(".");
      const key = keys.at(-1);
      const obj = keys.slice(0, -1).reduce((item, k) => item[k], cfg);
      const original = obj[key];
      const password = key === "api_key" || Object.hasOwn(data.has_key, key);
      const stored = key === "api_key" ? obj.has_key : data.has_key[key];
      const bool = typeof original === "boolean";
      const list = Array.isArray(original);
      const number = typeof original === "number";
      const box = add(parent, "div", undefined, "field");
      const label = add(box, "label", title, bool ? "check" : "label");
      const node = add(label, options ? "select" : list || key === "song_voice_models_json" ? "textarea" : "input");
      node.name = path;
      node.autocomplete = "off";
      if (options) {
        for (const [value, name] of Object.entries(options)) node.add(new Option(name, value));
      } else if (node.tagName === "INPUT") {
        node.type = password ? "password" : bool ? "checkbox" : number ? "number" : key.startsWith("render_window_") ? "time" : "text";
      }
      if (bool) node.checked = original;
      else if (password) {
        node.autocomplete = "new-password";
        node.placeholder = stored ? "已保存 · 留空保留" : "输入密钥或 env:变量名";
      } else node.value = list ? original.join("\n") : original ?? "";
      node.addEventListener("input", mark);
      if (["single_base", "cloud_text_base", "cloud_vision_base", "cloud_image_api_base",
           "comfy_url", "acestep_url", "ollama_url"].includes(key)) {
        linkCheck(box, key, title, node);
      } else if (mapTargets[key]) {
        linkCheck(box, mapTargets[key], title);
      } else if (["api_base", "submit_url", "poll_url_template"].includes(key)) {
        const id = keys[2];
        linkCheck(box, "video:" + id + (key === "poll_url_template" ? "_poll" : ""), channels[id] + title, node);
      }
      let clear;
      if (password && stored) {
        const clearLabel = add(box, "label", "清除已存密钥", "check");
        clear = add(clearLabel, "input");
        clear.type = "checkbox";
        clear.onchange = () => { mark(); node.disabled = clear.checked; };
      }
      fields.push(patch => {
        const value = bool ? node.checked : number ? node.valueAsNumber : list ?
          node.value.split(/\r?\n/).map(x => x.trim()).filter(Boolean) : node.value.trim();
        const remove = clear?.checked;
        if (!remove && (password ? !value : JSON.stringify(value) === JSON.stringify(original))) return;
        const dst = keys.slice(0, -1).reduce((o, k) => (o[k] ??= {}), patch);
        if (!remove) dst[key] = value;
        else if (key === "api_key") dst.clear_api_key = true;
        else (patch.clear_keys ??= []).push(key);
      });
    }

    const text = fold(drawers, "text", "文本");
    const vision = fold(drawers, "vision", "视觉");
    const single = add(text, "div");
    hint(single, "填写一套 OpenAI 兼容接口。视觉模型留空时沿用文本模型，生图模型留空时保留原通道。");
    const one = grid(single);
    field(one, "single_base", "HTTPS 地址（含 /v1）");
    field(one, "single_key", "通用 API Key");
    field(one, "single_text_model", "文本模型");
    field(one, "single_vision_model", "视觉模型（可选）");
    field(one, "single_image_model", "生图模型（可选）");
    const defaults = [hint(text, "各项文本任务使用 AstrBot 当前主力模型。"), hint(vision, "")];
    const experts = [];
    function expert(parent, family, tasks) {
      const box = add(parent, "div");
      experts.push(box);
      hint(box, "选择独立接口后，该任务使用本组的地址、模型和密钥。");
      const routes = grid(box);
      for (const [role, title] of Object.entries(tasks)) {
        field(routes, role + "_route", title, {auto: "AstrBot", custom: "独立接口", off: "关闭"});
        field(routes, role + "_provider_id", title + " · 供应商 ID");
      }
      const cloud = grid(box);
      field(cloud, family + "_base", "独立 HTTPS 地址");
      field(cloud, family + "_model", "模型 ID");
      field(cloud, family + "_key", "API Key");
    }
    expert(text, "cloud_text", {city_script: "城市剧本", web_read: "网页读后感", video_review: "视频观后感", watch_chat: "同看接话", leisure: "自主娱乐"});
    expert(vision, "cloud_vision", {video_vision: "视频画面", map_vision: "地图识图"});
    function update() {
      const mode = selections.preset;
      single.hidden = mode !== "single_key";
      defaults[0].hidden = mode !== "zero_config";
      defaults[1].hidden = mode === "expert";
      defaults[1].textContent = mode === "single_key" ? "沿用文本组的单 Key，可在文本组指定视觉模型。" : "视频画面和地图识图使用 AstrBot 当前主力模型。";
      for (const box of experts) box.hidden = mode !== "expert";
    }
    update();
    const consent = grid(text);
    field(consent, "watch_model_enabled", "允许同屏模型接话");
    field(consent, "video_review_character_id", "视频观后感角色 ID");
    field(consent, "leisure_ai_ids", "自主娱乐角色 ID（逗号分隔）");
    hint(text, "开启接话会向模型发送少量已播放字幕和短评。填写娱乐角色后可发送性格与兴趣摘要，可能产生费用。");

    const image = fold(drawers, "image", "生图");
    const img = grid(image);
    field(img, "enable_comfy_render", "启用生图");
    field(img, "image_backend", "默认通道", {comfy: "ComfyUI", cloud: "云端生图"});
    field(img, "comfy_url", "ComfyUI 本机地址与端口");
    field(img, "model_family", "模型系列", {anima: "Anima", sdxl: "SDXL"});
    field(img, "cloud_image_api_base", "云端 HTTPS 地址");
    field(img, "cloud_image_api_key", "云端生图 API Key");
    field(img, "cloud_image_model", "生图模型");
    field(img, "cloud_image_size", "图片尺寸", {"1024x1024": "方形", "1024x1536": "竖版", "1536x1024": "横版"});
    field(img, "cloud_image_use_ref", "使用参考图");
    field(img, "allow_cloud_ref_photo", "允许上传参考图到云端");
    const studio = grid(fold(image, "studio", "画室与自动渲染"));
    field(studio, "render_window_start", "窗口开始");
    field(studio, "render_window_end", "窗口结束");
    field(studio, "allow_auto_render_on_missing", "缺图自动补齐");
    field(studio, "draw_studio.auto_enabled", "启用自主绘画");
    field(studio, "draw_studio.auto_allow_cloud", "允许自主调用云端");
    field(studio, "draw_studio.auto_backend", "自主绘画通道", {auto: "自动", comfy: "ComfyUI", cloud: "云端"});
    field(studio, "draw_studio.auto_daily_limit", "每日自主上限");
    field(studio, "draw_studio.cloud_daily_limit", "每日云端上限");
    field(studio, "draw_studio.auto_cooldown_min", "间隔分钟数");
    const paths = grid(fold(image, "comfy", "ComfyUI 本地启动"));
    field(paths, "comfy_python_exe", "Python 路径");
    field(paths, "comfy_main_py", "main.py 路径");
    field(paths, "comfy_extra_args", "附加参数（每行一项）");
    const music = grid(fold(image, "music", "本地音乐翻唱服务"));
    field(music, "acestep_url", "ACE-Step 本机地址与端口");
    field(music, "acestep_model", "ACE-Step 模型");
    field(music, "applio_python", "Applio Python 路径");
    field(music, "applio_dir", "Applio 目录");
    field(music, "song_voice_models_json", "音色映射 JSON");
    field(music, "ollama_url", "Ollama 本机地址与端口");
    field(music, "ollama_evict_models", "卸载模型（每行一项）");

    const video = fold(drawers, "video", "视频");
    const v = grid(video);
    field(v, "video_backends.enabled", "启用 AI 视频");
    field(v, "video_backends.default_provider", "默认引擎", channels);
    field(v, "video_backends.allow_autonomous_video", "允许自主生成视频");
    field(v, "video_backends.send_keyframe_image", "发送关键帧");
    field(v, "video_backends.daily_limit", "每日上限");
    field(v, "video_backends.max_shot_duration_sec", "最长镜头秒数");
    for (const [id, provider] of Object.entries(cfg.video_backends.providers)) {
      const group = grid(fold(video, id, channels[id]));
      const prefix = "video_backends.providers." + id + ".";
      if (id === "comfy_i2v") {
        const shared = add(group, "div", undefined, "field");
        add(shared, "span", "共用生图组的 ComfyUI 地址", "hint");
        linkCheck(shared, "video:comfy_i2v", channels[id], rows.get("comfy_url").input);
      }
      for (const [key, title] of Object.entries(providers)) if (key in provider) field(group, prefix + key, title);
      if ("has_key" in provider) field(group, prefix + "api_key", "API Key");
    }
    const map = fold(drawers, "map", "地图");
    const m = grid(map);
    field(m, "amap_web_key", "高德 Web Key");
    field(m, "amap_js_key", "高德 JS Key");
    field(m, "amap_js_security_code", "高德 JS 安全密钥");
    field(m, "baidu_ak", "百度 AK");
    field(m, "home_radius_m", "常居圈半径（米）");
    field(m, "blur_public_coords", "模糊公开坐标");
    field(m, "send_dual_real_place_photo", "同时发送实景照片");
    field(m, "onboarding_done", "已完成起步引导");
    hint(map, "高德 JS 与百度全景预览只使用本页手动填写的浏览器凭据，刷新后需重新输入。服务端导图与街景抓取可持续使用已存密钥。");
    const footer = add(root, "div", undefined, "footer");
    button(footer, "保存配置", () => submit("save"), "save");
    button(footer, "应用并检测", () => submit("test"), "test");
    button(footer, "重置覆盖", () => submit("reset"), "reset");
    hint(root, "更换接口来源时需重新填写密钥。检测只检查连接和服务状态，不发起生成请求。");
    refreshChecks();

    async function submit(mode) {
      if (pending || owner !== target || target !== window.cityLifeV2Target()) return;
      if (mode === "reset" && !await window.cityLifeConfirm("清除 API 中心覆盖，恢复原有设置？画室和视频引擎的共享设置会保留。")) return;
      const patch = {};
      for (const [key, value] of Object.entries(selections)) if (value !== data[key]) patch[key] = value;
      for (const read of fields) read(patch);
      pending = true;
      root.inert = true;
      change.textContent = mode === "test" ? "正在应用并检测…" : "正在保存…";
      let saved;
      try {
        saved = await request(mode === "reset" ? {action: "reset_overrides"} : {action: "save", patch});
        if (owner !== target) return;
        recent = {};
        render(saved, target, toast, sync);
        await sync(target, mode === "reset" ? null : patch);
        if (mode === "test") {
          const checked = await request({action: "test_group", group: "all"});
          if (owner !== target) return;
          render(checked, target, toast, sync);
          const count = Object.values(checked.checks).filter(r => ["warn", "error"].includes(r.status)).length;
          toast(count ? "已应用，" + count + " 项连接异常" : "已应用并完成检测");
        } else toast(mode === "reset" ? "已恢复原有配置" : "配置已保存");
      } catch (error) {
        if (owner === target) {
          change.textContent = "保存失败，请检查输入";
          toast(saved ? "已保存，刷新或检测未完成" : error.message);
        }
      } finally {
        if (owner === target) {
          root.inert = false;
          pending = false;
        }
      }
    }
  }
  window.cityLifeApiCenter = {load, reset};
})();
