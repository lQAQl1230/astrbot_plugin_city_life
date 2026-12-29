"use strict";
(() => {
  const root = document.getElementById("creator-app");
  const bay = document.getElementById("bay");
  const api = "/api/v2/creator/";
  const kinds = {shortvideo:"分镜短片", graphic_set:"图文日记", music_mv:"原创MV"};
  const ratios = {"9:16":"9:16 竖屏", "16:9":"16:9 横屏"};
  const statuses = {draft:"草稿", reviewed:"自审通过", producing:"出片中", ready:"待审片", partial_ready:"合成未完成", published:"已发布", failed:"需重试"};
  const views = {work:"工作台", inbox:"待审片箱", engines:"视频引擎", settings:"自主设置"};
  const engines = {openai_compat:"中转站 /v1/videos", jimeng:"即梦 Seedance", veo:"Google Veo",
    custom_http:"自定义 HTTP / Muse / n8n", comfy_i2v:"本机 ComfyUI I2V"};
  const providerInfo = id => state.video_providers.find(p=>p.id === id);
  const ready = p => ["ready","partial_ready","published"].includes(p.status);
  const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;")
    .replaceAll(">","&gt;").replaceAll('"',"&quot;");
  const get = selector => root.querySelector(selector);
  const options = (items, selected) => Object.entries(items).map(([key,label]) =>
    `<option value="${esc(key)}" ${key === selected ? "selected" : ""}>${esc(label)}</option>`).join("");
  const select = (label,name,items,value) =>
    `<label>${label}<select name="${name}">${options(items,value)}</select></label>`;
  const field = (label,name,value,max,rows=0) => `<label>${label}${rows
    ? `<textarea name="${name}" rows="${rows}" maxlength="${max}">${esc(value)}</textarea>`
    : `<input name="${name}" maxlength="${max}" value="${esc(value)}">`}</label>`;
  const button = (op,label,attrs="") => `<button type="button" data-op="${op}" ${attrs}>${label}</button>`;
  let character, cid, target, state, current, timer, version = 0;
  let view = "work", dirty = false, busy = false;
  const active = () => bay.dataset.window === "creator" && character() === cid && window.cityLifeV2Target() === target;
  const media = file => esc(window.cityLifeV2Url(api + "asset?" +
    new URLSearchParams({character_id:cid, project_id:current.project_id, file}), target));

  function badges() {
    const limit = state.config.auto_daily_limit;
    return `<span class="cr-pill">${state.ffmpeg_available ? "● FFmpeg 可合成 MP4" : "○ 降级导出素材包"}</span>
      <span class="cr-pill">今日自主 ${state.usage.count}/${limit || "不限"}</span>
      <span class="cr-pill">AI视频 ${state.video_usage.count}/${state.video_config.daily_limit || "不限"}</span>`;
  }

  function draftForm() {
    return `<form class="cr-card" id="cr-new">
      <strong>打份草稿</strong>
      ${select("形态","kind",kinds)}
      ${select("灵感来源","source_mode",{auto:"自动综合",city_life:"城市生活插曲",web_discovery:"网络所见所闻"})}
      ${select("画幅","ratio",ratios,state.config.default_ratio)}
      ${field("主题（可选）","topic","",48)}
      <button type="submit" class="cr-primary">✨ 让伙伴打份草稿</button></form>`;
  }

  function projects() {
    return state.projects.filter(p => view !== "inbox" || ready(p));
  }

  function cards() {
    return projects().map(p => button("project", `<b>${esc(p.title || "未命名")}</b>
      <span>${kinds[p.kind]} · ${esc(p.ratio)}</span><span class="cr-pill" data-status="${esc(p.status)}">${statuses[p.status]}</span>`,
      `class="cr-project" data-id="${esc(p.project_id)}" aria-pressed="${current?.project_id === p.project_id}"`)).join("") || "暂无项目";
  }

  function videoBar(s) {
    if (current.kind === "graphic_set" || !(s.image_file || s.visual_prompt || s.video_prompt)) return "";
    const cfg = state.video_config;
    const blocked = !cfg.enabled ? "请在视频引擎中启用" : !current.review.approved ? "请先自审" :
      cfg.daily_limit && state.video_usage.count >= cfg.daily_limit ? "今日额度已用完" : "";
    return `<div class="cr-video-bar">
      ${select("AI 视频","provider",{"":"按默认视频引擎",...engines},"")}
      ${button("generate_shot_video","🎞️ 生成动态视频",blocked ? "disabled" : "")}
      ${blocked ? `<small>${blocked}</small>` : ""}
    </div>`;
  }

  function shotCard(s) {
    return `<article class="cr-shot cr-card" data-index="${s.index}">
      <div class="cr-row"><strong>镜头 ${String(s.index).padStart(2,"0")}</strong>
        <label>时长（秒）<input type="number" name="duration_sec" min="3" max="8" required value="${s.duration_sec}"></label></div>
      ${s.image_file ? `<img loading="lazy" crossorigin="anonymous" alt="分镜 ${s.index}" src="${media(s.image_file)}">` : '<div class="cr-frame">等待画室出图</div>'}
      ${field("字幕","caption",s.caption,80,2)}
      ${field("画面提示词","visual_prompt",s.visual_prompt,800,3)}
      ${field("Flow / Muse / 即梦 运镜词","video_prompt",s.video_prompt,800,3)}
      <div class="cr-row">${button("motion","复制运镜词")}${button("redraw_shot","重画此镜",!current.review.approved || dirty ? "disabled" : "")}</div>
      ${videoBar(s)}
      ${s.clip_file ? `<span class="cr-pill" data-status="ready">已有视频片段 · ${esc(s.video_provider || "手动回填")}</span>` : ""}
      ${s.manual_clip_stale ? "<small>已修改分镜，保留了手动片段。可重新上传替换。</small>" : ""}
      <label>回填外部视频片段 (.mp4/.webm)
        <input type="file" accept=".mp4,.webm" aria-label="回填第 ${s.index} 镜视频"></label>
      <small>${esc(s.clip_file || "单镜上限 40 MB")}</small></article>`;
  }

  function review(p) {
    const copy = p.publish_copy;
    return `<section class="cr-card">
      <strong>审片导出 · 仅保存在本机</strong>
      <div class="cr-preview">
        ${p.outputs.has_video ? `<video crossorigin="anonymous" controls preload="metadata" src="${media("final.mp4")}"></video>` :
          p.status === "partial_ready" ? '<strong style="color:#e98a28">视频合成未完成，已保留素材包，可检查后重新合成</strong>' :
          p.kind === "graphic_set" ? "<span>本次仅生成素材包</span>" : "<span>未找到 FFmpeg，已保留素材包</span>"}
        ${p.outputs.cover_file ? `<img alt="封面" crossorigin="anonymous" src="${media(p.outputs.cover_file)}">` : ""}
      </div>
      <strong>B站 / 抖音发布文案</strong>
      ${field("B站标题","bilibili_title",copy.bilibili_title,80)}
      ${field("抖音标题","douyin_title",copy.douyin_title,30)}
      ${field("简介","description",copy.description,500,3)}
      ${field("#标签（空格分隔，最多 12 个）","tags",copy.tags.join(" "),384)}
      <small>可直接复制修改后的文案。下载包保留出片时的版本，保存草稿后需重新自审和出片。</small>
      <div class="cr-row">${button("copy","📋 一键复制发布文案")}
        ${button("export_ticket","⬇ 下载发布素材包 (.zip)")}
        ${p.status === "partial_ready" ? "" : button("mark_status",p.status === "ready" ? "标记已发布" : "撤回待审")}
      </div><small>标记只更新本地记录，发布请自行操作。</small></section>`;
  }

  function editor(p) {
    const producing = p.status === "producing";
    // A previous forced production may have a finished bundle but no self-review flag.
    const reencodeBlock = p.status !== "partial_ready" && !p.review.approved ? "请先自审" : !state.ffmpeg_available ? "缺少 FFmpeg" :
      p.shots.every(s=>s.image_file || s.clip_file) ? "" : "每镜需有图或片段";
    const step = ready(p) ? 4 : producing || p.status === "failed" ? 3 : p.review.approved ? 2 : 1;
    const songs = {"":"不使用配乐"};
    for (const song of state.songs) songs[song.bgm_path] = song.title;
    if (p.bgm_path && !songs[p.bgm_path]) songs[p.bgm_path] = p.bgm_path;
    return `<div class="cr-steps">${["打草稿","伙伴自审","出片合成","审片导出"].map((name,i) =>
      `<span class="${i < step ? "cr-done" : ""}">${i+1}. ${name}</span>`).join("")}</div>
      ${producing ? `<div class="cr-note">出片中 · 已有 ${p.shots.filter(s=>s.image_file).length}/${p.shots.length} 张分镜图<progress aria-label="出片中"></progress></div>` : ""}
      ${p.error ? `<div class="cr-error">${esc(p.error)}</div>` : ""}
      <fieldset id="cr-editor" ${producing ? "disabled" : ""}>
        ${ready(p) ? review(p) : ""}
        <div class="cr-card">
          ${field("标题","title",p.title,60)}
          ${field("开场钩子","hook",p.hook,100,2)}
          ${select("练歌房 BGM","bgm_path",songs,p.bgm_path)}
          <div class="cr-note">伙伴自审 · ${esc(p.review.note || "请先自审，再重画或出片。")}</div>
        </div>
        <strong>分镜时间线 · ${p.shots.reduce((n,s)=>n+s.duration_sec,0)} 秒</strong>
        <div class="cr-shots">${p.shots.map(shotCard).join("")}</div>
        <div class="cr-actions cr-row">
          ${button("update_draft","保存草稿","disabled")}
          ${button("self_review","🧐 伙伴自审确认")}
          ${button("produce","🎬 开始出片",'class="cr-primary"' + (p.review.approved ? "" : ' disabled title="请先自审"'))}
          ${p.kind === "graphic_set" ? "" : button("reencode","🔄 重新合成成片",
            reencodeBlock ? `disabled title="${reencodeBlock}"` : 'title="只使用已有素材和配乐，不重画"')}
          ${button("delete_project","删除项目",'class="cr-danger"')}
        </div>
      </fieldset>`;
  }

  const check = (cfg,key,label) => `<label class="cr-check"><input name="${key}" type="checkbox" ${cfg[key] ? "checked" : ""}>${label}</label>`;
  const number = (cfg,key,label,min,max) => `<label>${label}<input type="number" required name="${key}" min="${min}" max="${max}" value="${esc(cfg[key])}"></label>`;

  function engineCard([id,label]) {
    const p = state.video_config.providers[id];
    const info = providerInfo(id);
    const text = (key,title) => field(title,key,p[key],4096);
    const custom = id === "custom_http";
    const local = id === "comfy_i2v";
    const status = info.ready ? "已就绪" : "未配置完成";
    return `<details data-provider="${id}">
      <summary>${label} <span class="cr-pill" data-status="${info.ready ? "ready" : "draft"}">${status}${p.has_api_key ? " · 已配置密钥" : ""}</span></summary>
      <div class="cr-fields">${local ? `
        <label>上传可信 ComfyUI API 工作流（最多 1 MB）<input type="file" accept=".json" id="cr-workflow"></label>
        ${select("已上传工作流","workflow_name",{"":"请选择",...Object.fromEntries(info.workflows.map(n=>[n,n]))},p.workflow_name)}
        ${text("positive_node_id","正向提示词节点 ID")}
        ${text("image_node_id","首帧图节点 ID")}
        ${text("seed_node_id","种子节点 ID")}
        ${number(p,"min_free_mb","最低空闲显存（MB）",0,1048576)}
      ` : `
        ${custom ? `${text("submit_url","提交 URL")}
          ${text("poll_url_template","轮询 URL 模板（任务占位符 {id}）")}
          ${text("auth_header","认证请求头")}
          ${check(p,"allow_local_webhook","允许连接本机 127.0.0.1 的 n8n")}` : text("api_base","API 基础地址")}
        ${text("model","模型 ID")}
        <label>API Key（留空沿用，协议、主机或端口变更时自动清除）<input type="password" name="api_key" autocomplete="new-password" maxlength="4096"></label>
        ${check(p,"clear_api_key","清除已保存密钥")}
      `}</div></details>`;
  }

  function videoSettings() {
    const c = state.video_config;
    return `<form class="cr-card" id="cr-engines" autocomplete="off">
      <strong>视频引擎 · 所有伙伴共用</strong>
      ${check(c,"enabled","启用 AI 视频生成接口")}
      <div class="cr-fields">
        ${select("默认视频引擎","default_provider",{ffmpeg_only:"仅本地 FFmpeg 动图合成",...engines},c.default_provider)}
        ${number(c,"daily_limit","每日视频生成上限（0 = 不限）",0,100)}
        ${number(c,"max_shot_duration_sec","单镜最大时长（秒，3–15）",3,15)}
      </div>
      ${check(c,"send_keyframe_image","允许将分镜图作为首帧传给云端视频 API")}
      ${check(c,"allow_autonomous_video","允许伙伴自主出片调用 AI 视频接口（注意费用与显存）")}
      <small>云端会收到提示词。密钥只填入密码框，请勿写入地址。状态反映已保存的设置。</small>
      ${Object.entries(engines).map(engineCard).join("")}
      <button type="submit" class="cr-primary">保存视频引擎设置</button></form>`;
  }

  function settings() {
    const cfg = state.config;
    const check = (key,label) => `<label class="cr-check"><input name="${key}" type="checkbox" ${cfg[key] ? "checked" : ""}>${label}</label>`;
    const number = (key,label,min,max) => `<label>${label}<input type="number" required name="${key}" min="${min}" max="${max}" value="${cfg[key]}"></label>`;
    return `<form id="cr-settings" class="cr-card">
      <strong>自主设置 · 所有伙伴共用</strong>
      ${check("auto_enabled","允许伙伴自主打草稿与自审")}
      ${check("auto_produce","自审通过后自动出片进待审箱")}
      ${number("auto_daily_limit","每只伙伴每日自主上限（0 = 不限）",0,20)}
      ${number("auto_cooldown_min","最短自主创作间隔（分钟，15–720）",15,720)}
      ${check("use_llm_ideation","使用文字模型润色剧本与自审")}
      ${check("auto_allow_cloud_image","允许自主出图使用云端生图")}
      ${select("默认画幅","default_ratio",ratios,cfg.default_ratio)}
      ${select("默认生图后端","default_image_backend",{comfy:"本地 ComfyUI",cloud:"云端",auto:"自动"},cfg.default_image_backend)}
      <small>云端服务可能上传提示词并产生费用。自主出片止于本地待审箱。</small>
      <button type="submit" class="cr-primary">保存工坊设置</button></form>`;
  }

  function notice(message, error=false) {
    const box = get("[role=status]");
    box.textContent = message;
    box.classList.toggle("cr-error",error);
  }

  function render(id=current?.project_id) {
    const list = projects();
    current = list.find(p=>p.project_id === id) || list[0];
    dirty = false;
    root.innerHTML = `<div class="cr-row cr-head"><strong>创作工坊</strong><div class="cr-row cr-badges">${badges()}</div>
      <div class="cr-row">${Object.entries(views).map(([key,label])=>button(key,label,`aria-pressed="${view===key}"`)).join("")}
      ${button("refresh","刷新")}</div></div><div role="status" aria-live="polite"></div>
      ${view === "engines" ? videoSettings() : view === "settings" ? settings() : `<div class="cr-layout">
        <div class="cr-side">${view === "work" ? draftForm() : ""}
          <strong>${view === "work" ? "项目" : "待审片箱"} · ${list.length}</strong><div class="cr-list">${cards()}</div></div>
        <div class="cr-main">${current ? editor(current) : `<div class="cr-empty">${view === "work" ? "选个主题，让伙伴写下第一个镜头。" : "出片完成后，作品会出现在这里。"}</div>`}</div>
      </div>`}`;
    schedule();
  }

  const read = () => window.cityLifeV2Fetch(api+"state?"+new URLSearchParams({character_id:cid}), {target});
  function schedule() {
    clearTimeout(timer);
    if (state.projects.some(p=>p.status === "producing")) timer = setTimeout(poll,2500);
  }

  // Update only running work. Leave forms, playback and unrelated edits intact.
  async function poll() {
    if (!active() || busy) return;
    const token = version;
    try {
      const next = await read();
      if (token !== version || !active()) return;
      state = next;
      get(".cr-badges").innerHTML = badges();
      if (view === "work" || view === "inbox") {
        const list = projects();
        if (!current || current.status === "producing") {
          current = list.find(p=>p.project_id === current?.project_id) || list[0];
          if (current) get(".cr-main").innerHTML = editor(current);
        }
        get(".cr-list").innerHTML = cards();
        get(".cr-side > strong").textContent = (view === "work" ? "项目" : "待审片箱") + " · " + list.length;
      }
    } catch (err) {
      if (token === version && active()) notice(err.message,true);
    } finally {
      if (token === version && active()) schedule();
    }
  }

  async function refresh() {
    const token = ++version;
    clearTimeout(timer);
    const changed = cid !== character() || target !== window.cityLifeV2Target();
    cid = character();
    target = window.cityLifeV2Target();
    if (changed) { current = state = null; view = "work"; }
    busy = dirty = root.inert = false;
    root.innerHTML = '<div role="status">正在读取工坊…</div>';
    try {
      const next = await read();
      if (token !== version || !active()) return;
      state = next;
      render();
    } catch (err) {
      if (token !== version) return;
      root.innerHTML = '<div role="status"></div>' + button("refresh","刷新");
      notice(err.message,true);
    }
  }

  function patch() {
    const editor = get("#cr-editor");
    const values = (node,names) => Object.fromEntries(names.map(name =>
      [name,node.querySelector(`[name="${name}"]`).value]));
    const changes = values(editor,["title","hook","bgm_path"]);
    changes.shots = [...editor.querySelectorAll(".cr-shot")].map(node => ({
      index:Number(node.dataset.index), duration_sec:node.querySelector("input[type=number]").valueAsNumber,
      ...values(node,["caption","visual_prompt","video_prompt"])
    }));
    if (ready(current)) {
      changes.publish_copy = values(editor,["bilibili_title","douyin_title","description","tags"]);
      changes.publish_copy.tags = changes.publish_copy.tags.split(/[\s,，#]+/).filter(Boolean).map(t=>"#"+t);
    }
    return changes;
  }

  function clipData(file) {
    return new Promise((resolve,reject)=>{
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(",")[1]);
      reader.onerror = () => reject(new Error("无法读取视频片段"));
      reader.readAsDataURL(file);
    });
  }

  async function mutate(action, data={}, file, question="") {
    if (busy || !active()) return;
    const project = current, before = version;
    const warnings = [];
    if (question) warnings.push(question);
    if (action === "delete_project") warnings.push("永久删除项目及其本地素材？");
    const editing = ["self_review","update_draft","redraw_shot","attach_clip","produce","generate_shot_video","reencode"].includes(action);
    if (editing && ready(current)) warnings.push("此操作会重置当前审片结果。请先下载需要保留的素材，确定继续？");
    if (["produce","redraw_shot"].includes(action)) {
      data.image_backend = state.config.default_image_backend;
      if (data.image_backend !== "comfy") warnings.push("当前生图后端可能向云端发送提示词并产生费用，继续？");
    }
    if (warnings.length) {
      const title = {delete_project:"删除项目", reencode:"重新合成成片", produce:"开始出片",
        generate_shot_video:"生成动态视频", redraw_shot:"重画此镜"}[action];
      if (!await window.cityLifeConfirm(warnings.join("\n\n"), {title})) return;
      if (busy || !active() || version !== before || current !== project) return;
    }
    if (editing && dirty && action === "update_draft") data.patch = patch();
    if (editing && dirty && get("#cr-editor :invalid")) return get("#cr-editor :invalid").reportValidity();
    const token = ++version;
    clearTimeout(timer);
    busy = root.inert = true;
    notice(file ? "正在回填视频片段…" : "正在处理…");
    const valid = () => token === version && active();
    const post = (op,fields) => window.cityLifeV2Fetch(api+"action", {target,method:"POST",
      body:JSON.stringify({character_id:cid,project_id:current?.project_id,action:op,...fields})});
    try {
      if (file) {
        data.data_base64 = await clipData(file);
        if (!valid()) return;
      }
      if (dirty && ["self_review","attach_clip"].includes(action)) {
        const saved = await post("update_draft",{patch:patch()});
        if (!valid()) return;
        state.projects = state.projects.map(p=>p.project_id === saved.project_id ? saved : p);
        current = saved;
        view = "work";
        dirty = false;
        render();
      }
      const result = await post(action,data);
      if (!valid()) return;
      if (action === "export_ticket") {
        const link = document.createElement("a");
        link.download = current.project_id + ".zip";
        link.href = window.cityLifeV2Url(api+"export.zip?"+new URLSearchParams({
          character_id:cid, project_id:current.project_id, ticket:result.ticket
        }), target);
        link.click();
        return notice("已请求下载素材包");
      }
      if (action === "upload_i2v_workflow") {
        const list = get('[name="workflow_name"]');
        if (![...list.options].some(o=>o.value === result.filename)) list.add(new Option(result.filename,result.filename));
        list.value = result.filename;
        dirty = true;
        return notice("工作流已上传，请核对节点并保存视频引擎设置。");
      }
      if (action === "update_video_config") {
        state.video_config = result;
        dirty = false;
        return refresh();
      }
      if (action === "update_config") state.config = result;
      else if (action === "delete_project") state.projects = state.projects.filter(p=>p.project_id !== current.project_id);
      else if (action === "create_draft") {
        state.projects.unshift(result);
        if (state.projects.length > 30) { current = result; return refresh(); }
      } else {
        state.projects = state.projects.map(p=>p.project_id === result.project_id ? result : p);
        if (!ready(result)) view = "work";
      }
      render(result?.project_id);
      notice(action === "update_config" ? "工坊设置已保存" : "项目已更新");
    } catch (err) {
      if (valid()) notice(action === "update_video_config" ? "未能确认保存，请核对配置和密钥后刷新。" : err.message,true);
    } finally {
      if (token === version) {
        busy = root.inert = false;
        schedule();
      }
    }
  }

  const discard = async () => !dirty || await window.cityLifeConfirm("有未保存的修改，确定放弃？");
  root.addEventListener("submit",async event=>{
    event.preventDefault();
    const form = event.target;
    if (form.id === "cr-new") {
      if (state.projects.length >= 30 && !await window.cityLifeConfirm("项目已满，新建将删除最早的非出片中项目及素材。继续？")) return;
      if (await discard()) mutate("create_draft",Object.fromEntries(new FormData(form)));
    } else {
      const video = form.id === "cr-engines";
      const config = video ? {providers:{}} : {};
      for (const input of form.elements) {
        if (!input.name) continue;
        const id = input.closest("[data-provider]")?.dataset.provider;
        const section = id ? (config.providers[id] ??= {}) : config;
        section[input.name] = input.type === "checkbox" ? input.checked :
          input.type === "number" ? input.valueAsNumber : input.value;
        if (input.type === "password") input.value = "";
      }
      mutate(video ? "update_video_config" : "update_config",{config});
    }
  });

  root.addEventListener("input",({target:input})=>{
    if (input.type === "file" || input.name === "provider" || input.closest("#cr-new")) return;
    if (input.name === "clear_api_key") {
      const key = input.closest("details").querySelector("input[type=password]");
      key.value = "";
      key.disabled = input.checked;
    }
    dirty = true;
    if (!input.closest("#cr-editor")) return;
    get('[data-op="update_draft"]').disabled = false;
    root.querySelectorAll('[data-op="produce"],[data-op="redraw_shot"],[data-op="mark_status"],[data-op="generate_shot_video"],[data-op="reencode"]').forEach(b=>b.disabled=true);
    notice("修改尚未保存。自审或回填时会先保存草稿，出片前请重新自审。");
  });

  root.addEventListener("change",async ({target:input})=>{
    if (input.type !== "file") return;
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    if (input.id === "cr-workflow") {
      if (!/\.json$/i.test(file.name) || file.size > 1024*1024) return notice("请选择 1 MB 以内的 JSON 工作流。",true);
      const list = get('[name="workflow_name"]');
      if ([...list.options].some(o=>o.value.toLowerCase() === file.name.toLowerCase()) &&
          !await window.cityLifeConfirm("立即覆盖同名工作流？即使不保存设置也会生效。")) return;
      try {
        const workflow_json = await file.text();
        if (root.contains(input)) mutate("upload_i2v_workflow",{filename:file.name,workflow_json});
      } catch { notice("无法读取工作流文件。",true); }
      return;
    }
    const ext = file.name.match(/\.(mp4|webm)$/i);
    if (!ext || file.size < 12 || file.size > 40*1024*1024) return notice("请选择 40 MB 以内的 MP4 或 WebM 视频。",true);
    mutate("attach_clip",{shot_index:Number(input.closest(".cr-shot").dataset.index),filename:"clip"+ext[0]},file);
  });

  root.addEventListener("click",async event=>{
    const b = event.target.closest("[data-op]");
    if (!b || busy) return;
    const op = b.dataset.op;
    if (op === "refresh" || !active()) {
      if (await discard()) refresh();
      return;
    }
    if (op in views || op === "project") {
      if (!await discard()) return;
      if (op !== "project") view = op;
      render(b.dataset.id);
      return;
    }
    const shot = b.closest(".cr-shot");
    if (op === "generate_shot_video") {
      const cfg = state.video_config;
      const provider = shot.querySelector('[name="provider"]').value || cfg.default_provider;
      if (provider === "ffmpeg_only") return notice("默认仅合成，请在此镜选择 AI 视频引擎。",true);
      const info = providerInfo(provider);
      if (!info?.ready) return notice("请先在视频引擎页完成该渠道配置。",true);
      const shot_index = Number(shot.dataset.index);
      const frame = current.shots.find(s=>s.index === shot_index).image_file;
      if (!frame && !info.t2v) return notice("本机 I2V 需要先生成分镜图。",true);
      const material = frame && cfg.send_keyframe_image ? "提示词和首帧图" : "提示词";
      const question = info.cloud
        ? `将向 ${engines[provider]} 发送${material}，可能产生费用。确认提交第 ${shot_index} 镜？`
        : `使用本机 ComfyUI 生成第 ${shot_index} 镜的视频？`;
      return mutate(op,{shot_index,provider},null,question);
    }
    if (op === "motion" || op === "copy") {
      let text;
      if (shot) text = shot.querySelector('[name="video_prompt"]').value;
      else {
        const c = patch().publish_copy;
        text = [`B站标题：${c.bilibili_title}`,`抖音标题：${c.douyin_title}`,c.description,c.tags.join(" ")].join("\n");
      }
      try { await navigator.clipboard.writeText(text); notice("已复制到剪贴板"); }
      catch { notice("剪贴板不可用，请在输入框中手动复制。",true); }
      return;
    }
    if (op === "mark_status") return mutate(op,{status:current.status === "ready" ? "published" : "ready"});
    mutate(op,shot ? {shot_index:Number(shot.dataset.index)} : {});
  });

  new MutationObserver(()=>{
    if (bay.dataset.window !== "creator") {
      clearTimeout(timer);
      get("video")?.pause();
      root.querySelectorAll("input[type=password]").forEach(input=>input.value="");
    }
  }).observe(bay,{attributes:true,attributeFilter:["data-window"]});

  window.cityLifeCreator = {open(options) { character = options.character; return refresh(); }, refresh};
})();
