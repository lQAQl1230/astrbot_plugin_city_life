(() => {
  "use strict";
  const root = document.getElementById("voice-app");
  const roles = {dafeiyu:"大肥鱼", hajimi:"哈基米", gpt:"龙娘GPT", mang:"芒"};
  const scenes = {real_chat:"真实聊天", real_qq:"真实 QQ", virtual_qq:"虚拟 QQ", real_game:"真实游戏", phone_talk:"手机对讲", daily_greeting:"每日问候"};
  const emotions = {neutral:"自然", happy:"开心", shy:"害羞", surprised:"惊讶", angry:"生气", sad:"难过", sleepy:"困倦"};
  const engines = {local_8097:"本机 8097", gptsovits_v2:"GPT-SoVITS v2", openai_tts:"OpenAI 兼容", edge_tts:"Edge-TTS"};
  const node = (tag, cls="", text="") => {
    const n = document.createElement(tag);
    n.className = cls;
    n.textContent = text;
    return n;
  };
  function group(cls, ...children) {
    const box = node("div", cls);
    box.append(...children);
    return box;
  }
  function button(label, fn, cls="") {
    const b = node("button", cls, label);
    b.type = "button";
    b.onclick = fn;
    return b;
  }
  function choices(items, selected, fn) {
    const box = group("v-options");
    for (const [id, label] of Object.entries(items)) {
      const b = button(label, () => fn(id));
      b.setAttribute("aria-pressed", String(id === selected));
      box.append(b);
    }
    return box;
  }
  function toggle(label, checked, fn) {
    const input = node("input");
    input.type = "checkbox";
    input.checked = checked;
    input.onchange = () => fn(input.checked);
    const field = node("label", "v-row", label);
    field.append(input);
    return field;
  }
  function field(parent, label, value, type="text") {
    const box = node("label", "v-field", label);
    const input = node("input");
    input.type = type;
    input.autocomplete = type === "password" ? "new-password" : "off";
    input.value = value;
    box.append(input);
    parent.append(box);
    return input;
  }
  const sttNames = {local_paraformer:"本机离线 FunASR", openai_stt:"OpenAI 兼容 Whisper", browser_speech:"浏览器听写"};
  const hotkeys = {F9:"F9", F8:"F8", RALT:"右 Alt", XBUTTON1:"鼠标侧键 1", XBUTTON2:"鼠标侧键 2"};
  const modes = {confirm:"转字确认", direct:"松手直发"};
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;

  function dropdown(label, items, selected, change) {
    const select = node("select");
    select.setAttribute("aria-label", label);
    for (const [id, text] of Object.entries(items)) select.add(new Option(text, id));
    select.value = selected;
    select.onchange = () => change(select.value);
    return select;
  }

  function speechPanel(host, target, {input, play, stopAudio, refreshGame} = {}) {
    const locked = window.cityLifeV2Target();
    const game = target === "real_game", settings = target === "settings";
    const controls = group("stt-controls"), log = group("stt-log");
    const status = node("small"), error = node("small", "v-amber"), hint = node("small");
    const level = node("meter"), mic = button("🎙 录音", null, "stt-mic");
    const cancel = button("取消", () => finish(true));
    const bar = group("stt-bar", controls, status, level, cancel, hint, error);
    const send = button("发送", sendText, "v-primary");
    let alive = true, state, session, pending = false, reading = false, version = 0;
    let signature, historyKey, draftId, dismissedId, cid, nextPoll, pressed;
    const current = () => alive && locked === window.cityLifeV2Target();
    const post = (action, params = {}) => window.voiceSttAction({action, ...params}, locked);
    const local = ["127.0.0.1","localhost","[::1]"].includes(new URL(locked?.baseUrl || "/", location.href).hostname);
    const native = s => local && s.native_available;
    const browser = s => s.backend === "browser_speech";
    status.setAttribute("role", "status");
    error.setAttribute("role", "alert");
    level.setAttribute("aria-label", "录音电平");
    level.hidden = cancel.hidden = true;
    mic.disabled = true;
    if (game) {
      host.replaceChildren(bar);
      input.after(mic);
    } else if (settings) {
      host.append(group("v-card", node("strong", "", "语音输入（STT）"), controls, hint, status, error));
    } else {
      input = node("input");
      input.maxLength = 500;
      input.placeholder = "输入文字或修改听写结果";
      input.setAttribute("aria-label", "对讲草稿");
      input.onkeydown = e => {
        if (e.key === "Enter" && !e.isComposing && !e.repeat) sendText();
      };
      log.setAttribute("role", "log");
      host.append(group("v-card", controls, log, hint, group("stt-bar", mic, cancel, status, level),
        error, group("stt-compose", input, send)));
    }

    function showError(e) {
      if (current()) error.textContent = e.message || "语音操作失败，请改用文字";
    }
    async function act(action, params, done) {
      if (!current() || pending || session) return;
      pending = true;
      version++;
      error.textContent = "";
      paint(action === "send_talk" ? "replying" : undefined);
      try {
        const result = await post(action, params);
        if (current()) {
          if (action === "undo_last_talk" || action === "clear_talk") stopAudio?.();
          done?.();
          update(result);
        }
      } catch (e) {
        signature = null;
        if (state && current()) update(state);
        showError(e);
      } finally {
        pending = false;
        paint();
      }
    }
    const config = patch => act("set_config", {config:patch});
    function sendText() {
      const text = input.value.trim();
      if (!text || !state || send.disabled) return;
      act("send_talk", {character_id:cid, text, id:draftId || "", source:draftId ? "voice" : "text"}, () => {
        if (input.value.trim() === text) input.value = "";
        draftId = null;
      });
    }
    function build(s) {
      controls.replaceChildren();
      if (!game && !settings) {
        controls.append(choices(roles, cid, talk_character_id => config({talk_character_id})),
          choices(modes, s.send_mode_phone, send_mode_phone => config({send_mode_phone})),
          toggle("语音回复", s.auto_reply_voice, auto_reply_voice => config({auto_reply_voice})),
          group("v-row", button("打断播报", () => {
            stopAudio();
            post("interrupt").catch(showError);
          }), button("撤回上一条", () => act("undo_last_talk", {character_id:cid})),
          button("清空", async () => {
            const character_id = cid;
            if (await window.cityLifeConfirm("清空与" + roles[character_id] + "的对讲记录？"))
              act("clear_talk", {character_id});
          })));
        return;
      }
      if (settings) {
        controls.append(choices(sttNames, s.backend, backend => config({backend})),
          node("small", "", "离线模型" + (s.local_available ? "可用" : "未找到") +
            " · 听写" + (Recognition ? "受支持" : "不受支持") +
            " · 在线密钥" + (s.openai_stt.api_key_set ? "已配置" : "未配置")),
          button("释放内存", () => act("unload_worker")));
        if (s.backend === "local_paraformer") {
          const opts = s.local_paraformer;
          const python = field(controls, "Python 路径 · 留空自动查找", opts.python_path);
          const model = field(controls, "模型目录 · 留空自动查找", opts.model_dir);
          const idle = field(controls, "空闲卸载秒数（1–86400）", opts.idle_timeout_sec, "number");
          controls.append(button("保存识别配置", () => config({local_paraformer:{
            python_path:python.value, model_dir:model.value, idle_timeout_sec:Number(idle.value)
          }}), "v-primary"));
        }
        if (s.backend === "openai_stt") {
          const opts = s.openai_stt;
          const url = field(controls, "服务地址 · 更换来源会清除旧密钥", opts.base_url);
          const model = field(controls, "模型", opts.model);
          const lang = field(controls, "语言", opts.language);
          const key = field(controls, opts.api_key_set ? "密钥已设置 · 留空保留" : "API 密钥", "", "password");
          controls.append(button("保存识别配置", () => {
            config({openai_stt:{base_url:url.value, model:model.value, language:lang.value, api_key:key.value}});
            key.value = "";
          }, "v-primary"));
          if (opts.api_key_set) controls.append(button("清除密钥", () => config({openai_stt:{clear_api_key:true}})));
        }
      }
      const ptt = toggle("全局按住说话", s.ptt_enabled, ptt_enabled => config({ptt_enabled}));
      ptt.querySelector("input").disabled = !s.ptt_enabled && (!native(s) || browser(s));
      controls.append(ptt, dropdown("全局热键", hotkeys, s.ptt_key, ptt_key => config({ptt_key})));
      if (game) controls.append(dropdown("对局发送模式", modes, s.send_mode_game, send_mode_game => config({send_mode_game})));
      else controls.append(dropdown("热键目标", {auto:"自动", real_game:"真实游戏", phone_talk:"手机对讲"},
        s.ptt_target, ptt_target => config({ptt_target})),
        toggle("录音提示音", s.beep_enabled, beep_enabled => config({beep_enabled})));
    }
    function update(s) {
      state = s;
      const r = s.runtime;
      if (!settings && !game && cid && cid !== s.talk_character_id) {
        input.value = "";
        draftId = null;
        stopAudio();
      }
      cid = s.talk_character_id;
      const key = JSON.stringify([cid,s.backend,s.send_mode_phone,s.auto_reply_voice,s.send_mode_game,
        s.ptt_enabled,s.ptt_key,s.ptt_target,s.beep_enabled,s.openai_stt,s.local_paraformer,native(s),s.local_available]);
      if (key !== signature) {
        build(s);
        signature = key;
      }
      hint.textContent = (browser(s) ? "浏览器听写可能使用在线服务" :
        (native(s) ? "本机麦克风" : "浏览器录音") + " · " + sttNames[s.backend] +
        (s.backend === "openai_stt" ? "（音频将发送至配置的服务）" : "")) +
        ((game || settings) && (!native(s) || browser(s)) ? " · 全局热键需本机 Windows 录音" : "");
      if (!game && !settings) {
        const rows = s.talk_history.filter(row => row.character_id === cid);
        const hash = JSON.stringify([cid,rows]);
        if (hash !== historyKey) {
          historyKey = hash;
          log.replaceChildren();
          if (!rows.length) log.append(node("small", "", "点按或按住说话，和" + roles[cid] + "聊聊"));
          for (const row of rows) {
            const bubble = group("stt-message", node("small", "", row.speaker_name +
              (row.source === "voice" || row.clip_id ? " 🎙" : "")), node("div", "", row.text));
            bubble.classList.toggle("stt-owner", row.role === "owner");
            if (row.clip_id) {
              const replay = button("▶ 回放", () => play(replay, {id:row.clip_id}));
              bubble.append(replay);
            }
            log.append(bubble);
          }
          log.scrollTop = log.scrollHeight;
        }
      }
      const d = r.draft;
      if (d?.target === target && (game || cid === d.character_id) && d.id !== draftId && d.id !== dismissedId) {
        draftId = d.id;
        input.value = d.text;
      }
      if (session?.token && r.phase === "error" && !session.ending) cleanup(session);
      paint();
    }
    function paint(phase) {
      if (!current() || !state) return;
      const r = state.runtime;
      const recording = session && !session.ending;
      phase ||= recording ? "recording" : session?.ending && r.phase !== "replying" ? "transcribing" : r.phase;
      const seconds = session?.started ? (performance.now() - session.started)/1000 : r.elapsed_sec;
      status.dataset.phase = phase;
      status.textContent = ({idle:"待机", recording:"录音中 " + seconds.toFixed(1) + "s",
        transcribing:"识别中", replying:"回复中", error:r.last_error || "识别失败"})[phase] +
        (settings ? (state.worker_running ? " · 模型运行中" : " · 模型未加载") : "");
      level.hidden = phase !== "recording";
      level.value = session?.volume ?? r.level;
      cancel.hidden = !recording;
      mic.textContent = recording ? "■ 停止" : "🎙 录音";
      const busy = !["idle","error"].includes(phase);
      mic.disabled = pending || (!recording && busy);
      send.disabled = pending || busy;
      controls.inert = pending || busy;
    }
    async function poll() {
      if (!current() || reading || document.hidden) return;
      reading = true;
      const epoch = version;
      try {
        const s = await window.voiceSttState(locked);
        if (current() && epoch === version) {
          if (s.server_id !== locked.serverId) throw new Error("服务实例已切换，请重新连接");
          update(s);
        }
      } catch (e) { showError(e); }
      finally { reading = false; }
    }

    function cleanup(rec) {
      clearTimeout(rec.limit);
      rec.stream?.getTracks().forEach(track => track.stop());
      rec.context?.close().catch(() => {});
      if (session === rec) {
        session = null;
        version++;
        paint();
      }
    }
    function fail(rec, e) {
      if (session !== rec) return;
      rec.cancelled = true;
      cleanup(rec);
      showError(e);
    }
    async function submit(rec, action, params) {
      if (session !== rec || rec.cancelled || !current()) return;
      rec.ending = true;
      clearTimeout(rec.limit);
      paint();
      try {
        const result = await post(action, {target, backend:rec.backend, ...params});
        if (!current()) return;
        update(result);
        if (game && result.runtime.draft?.target !== target) refreshGame();
      } catch (e) { showError(e); }
      finally { cleanup(rec); poll(); }
    }
    async function finish(cancelled = false) {
      const rec = session;
      if (!rec || rec.ending) return;
      if (!rec.ready) {
        rec.release = true;
        if (!cancelled) return;
      }
      rec.ending = true;
      rec.cancelled = cancelled;
      clearTimeout(rec.limit);
      if (cancelled) {
        cleanup(rec);
        rec.speech?.abort();
        if (rec.token) {
          try { update(await post("record_cancel", {token:rec.token})); }
          catch (e) { showError(e); }
        }
      } else if (rec.token) {
        await submit(rec, "record_stop", {token:rec.token});
      } else {
        paint();
        try {
          if (rec.speech) rec.speech.stop();
          else rec.media.stop();
          rec.limit = setTimeout(() => fail(rec, new Error("录音处理超时")), 10000);
        } catch (e) { fail(rec, e); }
      }
    }
    function listen(rec) {
      if (!Recognition) throw new Error("浏览器不支持听写，请更换后端或打字");
      const speech = rec.speech = new Recognition();
      speech.lang = "zh-CN";
      speech.continuous = true;
      speech.onresult = e => {
        rec.text = Array.from(e.results).filter(x => x.isFinal).map(x => x[0].transcript).join("");
      };
      speech.onerror = () => fail(rec, new Error("听写失败，请检查网络和麦克风权限"));
      speech.onend = () => {
        if (!rec.text) fail(rec, new Error("没有听清，请再试一次"));
        else submit(rec, "browser_result", {text:rec.text});
      };
      speech.start();
    }
    async function capture(rec) {
      const type = ["audio/webm;codecs=opus","audio/ogg;codecs=opus","audio/webm"]
        .find(t => window.MediaRecorder?.isTypeSupported(t));
      if (!type || !navigator.mediaDevices?.getUserMedia) throw new Error("需要支持 WebM 或 Ogg 的安全浏览器环境");
      if (!state.ffmpeg) throw new Error("浏览器录音需要服务端安装 ffmpeg");
      rec.stream = await navigator.mediaDevices.getUserMedia({audio:true});
      if (session !== rec || !current()) return cleanup(rec);
      const chunks = [], media = rec.media = new MediaRecorder(rec.stream, {mimeType:type});
      media.ondataavailable = e => chunks.push(e.data);
      media.onerror = () => fail(rec, new Error("浏览器录音失败"));
      media.onstop = () => {
        rec.stream.getTracks().forEach(track => track.stop());
        if (session !== rec || rec.cancelled) return;
        const reader = new FileReader();
        reader.onload = () => submit(rec, "transcribe_upload", {audio_base64:reader.result.split(",")[1]});
        reader.onerror = () => fail(rec, new Error("无法读取录音"));
        reader.readAsDataURL(new Blob(chunks, {type}));
      };
      if (window.AudioContext) {
        rec.context = new AudioContext();
        rec.analyser = rec.context.createAnalyser();
        rec.context.createMediaStreamSource(rec.stream).connect(rec.analyser);
        rec.samples = new Float32Array(rec.analyser.fftSize);
      }
      media.start();
    }
    async function start() {
      if (!current() || !state || session || mic.disabled) return;
      stopAudio?.();
      error.textContent = "";
      const rec = session = {backend:state.backend};
      version++;
      paint();
      rec.limit = setTimeout(() => {
        finish(true);
        showError(new Error("录音超时，已丢弃"));
      }, 30000);
      try {
        if (!browser(state) && native(state)) {
          const result = await post("record_start", {target, backend:rec.backend});
          rec.token = result.token;
          if (!current() || session !== rec) {
            await post("record_cancel", {token:rec.token});
            return;
          }
          update(result);
        } else {
          await post("interrupt");
          if (!current() || session !== rec) return;
          if (rec.backend === "browser_speech") listen(rec);
          else await capture(rec);
        }
        if (session !== rec) return;
        rec.ready = true;
        rec.started = performance.now();
        if (rec.release) finish();
      } catch (e) { fail(rec, e); }
    }
    mic.onpointerdown = e => {
      if (!e.isPrimary || e.button !== 0) return;
      mic.setPointerCapture(e.pointerId);
      pressed = {id:e.pointerId, at:performance.now(), stop:!!session};
      if (!session) start();
    };
    mic.onpointerup = e => {
      if (pressed?.id !== e.pointerId) return;
      if (pressed.stop || performance.now() - pressed.at >= 300) finish();
      pressed = null;
    };
    mic.onpointercancel = () => { pressed = null; finish(true); };
    mic.oncontextmenu = e => e.preventDefault();
    mic.onclick = e => { if (!e.detail) session ? finish() : start(); };
    const hide = () => { if (document.hidden) finish(true); };
    document.addEventListener("visibilitychange", hide);
    const timer = setInterval(() => {
      if (!current()) return disposePanel();
      if (session?.analyser && !session.ending) {
        session.analyser.getFloatTimeDomainData(session.samples);
        session.volume = Math.min(1, 6 * Math.sqrt(session.samples.reduce((a,x) => a+x*x,0)/session.samples.length));
      }
      if (session) paint();
      if (performance.now() >= nextPoll) {
        nextPoll = performance.now() + (session || state?.runtime.phase === "recording" ? 250 : settings ? 4000 : 1000);
        poll();
      }
    }, 125);
    nextPoll = performance.now() + 1000;
    poll();
    function disposePanel() {
      alive = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", hide);
      finish(true);
      mic.remove();
      if (game) host.replaceChildren();
    }
    return {dispose:disposePanel, get draftId() { return draftId; }, sent() {
      if (!draftId) return;
      dismissedId = draftId;
      post("dismiss_draft", {id:draftId}).catch(showError);
      draftId = null;
    }};
  }
  window.cityLifeSpeechPanel = speechPanel;
  let dispose = () => {};
  function refresh() {
    dispose();
    const target = window.cityLifeV2Target();
    const audio = new Audio();
    let alive = true, state, runtime, tab = "talk", filter = "all", playing, busy = false, polling = false, blobUrl = "", playSeq = 0;
    let panel;
    const drafts = {};
    const current = () => alive && target === window.cityLifeV2Target();
    const note = node("div", "v-note");
    note.setAttribute("role", "status");
    const body = group("v-body"), header = group("v-header"), warning = group("v-warning"), meter = group("v-card");
    root.replaceChildren(header, note, body, warning);
    const request = data => window.cityLifeV2Fetch("/api/v2/voice/" + (data ? "action" : "state"),
      data ? {target, method:"POST", body:JSON.stringify(data)} : {target});
    function stopAudio() {
      playSeq++;
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      if (blobUrl) {
        URL.revokeObjectURL(blobUrl);
        blobUrl = "";
      }
      if (playing) {
        playing.classList.remove("v-playing");
        playing.textContent = playing.dataset.label;
        playing = null;
      }
    }
    audio.onended = stopAudio;
    audio.onerror = () => {
      if (playing && current()) {
        stopAudio();
        note.textContent = "音频播放失败，请刷新记录";
      }
    };
    async function play(b, clip) {
      const same = playing === b;
      stopAudio();
      if (same || !current()) return;
      const seq = ++playSeq;
      playing = b;
      b.dataset.label = b.textContent;
      b.classList.add("v-playing");
      b.textContent = "加载音频中…";
      try {
        const res = await fetch(window.cityLifeV2Url("/api/v2/voice/audio/" + encodeURIComponent(clip.id), target), {
          cache: "no-store",
          headers: target.serverId ? {"X-CityLife-Server-Id": target.serverId} : {},
        });
        if (!res.ok) throw new Error("音频拉取失败（" + res.status + "）");
        const blob = await res.blob();
        if (seq !== playSeq || !current() || playing !== b) return;
        blobUrl = URL.createObjectURL(blob);
        b.textContent = "▂▆▃▇▂  停止";
        audio.src = blobUrl;
        await audio.play();
      } catch (err) {
        if (seq === playSeq && playing === b && current()) {
          stopAudio();
          note.textContent = err?.message || "音频播放失败，请再点一次播放";
        }
      }
    }
    async function act(action, params={}, previewButton) {
      if (busy || !current()) return;
      busy = true;
      root.inert = true;
      stopAudio();
      note.textContent = action === "preview" ? "正在合成…" : "处理中…";
      try {
        const result = await request({action, ...params});
        if (!current()) return;
        note.textContent = "";
        if (action === "preview") {
          state.history = [result, ...state.history].slice(0, 50);
          note.textContent = engines[result.backend_used] + (result.fell_back ? " · 已降级" : "");
          if (result.backend_used === "local_8097" && runtime) runtime.local_online = true;
          play(previewButton, result);
        } else if (action === "test_backend") {
          note.textContent = engines[result.backend_used] + " 合成正常";
          poll(true);
        } else {
          state = result;
          render();
          if (tab === "status") poll(true);
        }
      } catch (err) {
        if (current()) {
          note.textContent = err.message;
          render();
        }
      } finally {
        busy = false;
        if (alive) root.inert = false;
      }
    }
    const config = patch => act("save_config", {config:patch});
    function health() {
      warning.replaceChildren();
      if (!runtime || !state) return;
      const r = runtime, low = r.gpu_available && r.free_mib < 3500;
      const standby = state.bridge_active && state.master === "standby" && !r.local_online && !r.draw_mode;
      const locked = state.master === "locked" && !r.local_online;
      const pillText = r.local_online ? "● 8097 运行中"
        : r.draw_mode ? "● 8097 画图让位中"
        : locked ? "● 8097 静音已停服"
        : standby ? "● 8097 按需待机（省显存）"
        : "● 8097 未启动";
      const pill = node("span", "v-pill", pillText);
      pill.classList.toggle("v-dim", !r.local_online || r.draw_mode);
      meter.replaceChildren(group("v-row", pill, node("small", "", r.gpu_available ? "GPU " + r.gpu_util + "%" : "显存未知")));
      if (r.draw_mode) meter.append(node("div", "v-dim", "● 显卡被画图占了，先排队"));
      else if (standby) meter.append(node("div", "v-dim", "按需待机中：点「全开」或「试听一句」时会自动启动并预热 8097"));
      if (r.gpu_available) {
        const bar = group("v-bar", node("i"), node("b"));
        bar.firstChild.style.width = 100 * r.free_mib / r.total_mib + "%";
        bar.lastChild.style.left = Math.min(99, 350000 / r.total_mib) + "%";
        meter.append(bar, node("small", "", "可用 " + r.free_mib + " / " + r.total_mib + " MiB · 守卫 3500 MiB"));
      }
      if (state.backend === "local_8097" && (low || r.draw_mode || (!r.local_online && !standby && !locked))) {
        warning.append(node("span", "", r.draw_mode ? "画图让位中" : low ? "显存不足" : "8097 未启动"),
          button("切到 Edge-TTS", () => act("switch_edge_fallback")));
      }
    }
    async function poll(force = false) {
      if (!current() || polling || document.hidden || (!force && tab !== "status")) return;
      polling = true;
      try {
        const data = await request({action:"probe"});
        if (current()) { runtime = data; health(); }
      } catch {
        if (current()) { runtime = null; meter.textContent = "状态检测失败"; warning.replaceChildren(); }
      } finally { polling = false; }
    }
    function status() {
      const backend = state.backend;
      const card = group("v-card", node("strong", "", "合成后端"),
        choices(engines, backend, id => config({backend:id})));
      if (backend === "gptsovits_v2" || backend === "openai_tts") {
        const opts = state[backend];
        const url = field(card, "服务地址", opts.base_url);
        let model, key;
        if (backend === "openai_tts") {
          model = field(card, "模型", opts.model);
          key = field(card, opts.api_key_set ? "密钥已配置 · 留空保留" : "密钥未配置", "", "password");
          if (opts.api_key_set) card.append(button("清除密钥", () => config({openai_tts:{clear_api_key:true}})));
        }
        card.append(button("保存配置", () => {
          const values = {base_url:url.value};
          if (key) {
            values.model = model.value;
            values.api_key = key.value;
            key.value = "";
          }
          config({[backend]:values});
        }, "v-primary"));
      }
      card.append(button("检测已保存的后端 · 合成「你好」", () => act("test_backend")));
      const settings = group("v-card",
        toggle("允许桌宠自主发语音", state.allow_pet_autonomy, enabled => config({allow_pet_autonomy:enabled})),
        toggle("自动降级至 Edge-TTS", state.auto_fallback_edge, enabled => config({auto_fallback_edge:enabled})),
        node("small", "", "Edge-TTS 在线合成会将台词发送至外部服务。"));
      if (state.legacy_voice_switch_detected || state.takeover_legacy_voice_switch) {
        settings.append(node("small", "v-amber", state.legacy_voice_switch_detected ? "检测到 voice_switch，默认由旧插件处理聊天。" : "已开启旧插件接管"),
          toggle("接管 voice_switch", state.takeover_legacy_voice_switch, enabled => config({takeover_legacy_voice_switch:enabled})));
      }
      body.append(choices({locked:"全局静音锁",standby:"按需待机",all_on:"全开"}, state.master,
        master => act("set_master", {master})), meter, card);
      panel = speechPanel(body, "settings");
      body.append(settings);
      health();
    }
    function characters() {
      for (const [cid, name] of Object.entries(roles)) {
        const bot = state.bots[cid];
        const update = patch => act("set_bot", {cid, ...patch});
        const card = group("v-card", toggle(name + " · 开麦", bot.enabled, enabled => update({enabled})));
        const select = node("select");
        select.setAttribute("aria-label", name + "的情绪");
        for (const [id, label] of Object.entries(emotions)) select.add(new Option(label, id));
        select.value = bot.emotion;
        select.onchange = () => update({emotion:select.value});
        const preview = button("试听一句", () => {
          if (playing === preview) return stopAudio();
          act("preview", {cid,text:line.value,emotion:select.value}, preview);
        }, "v-primary");
        const line = field(card, "试听台词", drafts[cid] ?? ("你好，我是" + name + "。"));
        line.maxLength = 500;
        line.oninput = () => { drafts[cid] = line.value; };
        card.append(group("v-row", select, preview), group("v-row",
          node("small", "", bot.scenes_customized ? "场景 · 手动" : "场景 · 默认"),
          button("一键复原", () => act("reset_scenes", {cid}))));
        for (const [scene, label] of Object.entries(scenes)) {
          card.append(toggle(label, bot.scenes[scene], enabled => act("set_scene", {cid,scene,enabled})));
        }
        const advanced = node("details");
        advanced.append(node("summary", "", "声线与语速"));
        const fields = {speed:"语速 0.7–1.4",edge_voice:"Edge 声线"};
        if (state.backend === "gptsovits_v2") Object.assign(fields, {ref_audio_path:"服务端参考音频路径",prompt_text:"参考文本",prompt_lang:"参考语言",text_lang:"台词语言"});
        if (state.backend === "openai_tts") fields.voice = "OpenAI 声线";
        const inputs = Object.entries(fields).map(([k,label]) => [k,field(advanced,label,bot[k])]);
        advanced.append(button("保存声线", () => update(Object.fromEntries(inputs.map(([k,n]) => [k,k === "speed" ? Number(n.value) : n.value])))));
        card.append(advanced);
        body.append(card);
      }
    }
    function records() {
      const clips = state.history.filter(c => filter === "all" || c.cid === filter);
      body.append(choices({all:"全部", ...roles}, filter, id => { filter = id; render(); }),
        group("v-row", node("small", "", clips.length + " 条 · 最近保留 50 条"), button("清空全部", async () => {
          if (await window.cityLifeConfirm("删除所有角色的语音和记录？")) act("clear_history");
        })));
      if (!clips.length) body.append(node("div", "v-card", "暂无语音记录"));
      for (const clip of clips) {
        const badge = (clip.source === "preview" ? "试听" : scenes[clip.source]) + " · " + engines[clip.backend_used];
        const b = button("▂▆▃▇▂  " + clip.duration_sec + " 秒", () => play(b, clip), "v-bubble");
        body.append(group("v-card", group("v-row", node("strong", "", roles[clip.cid]),
          node("small", clip.fell_back ? "v-amber" : "", badge + (clip.fell_back ? " · 已降级" : ""))),
          group("v-row", b, button("删除", () => act("delete_clip", {id:clip.id}))), node("small", "", clip.text)));
      }
    }
    function render() {
      stopAudio();
      panel?.dispose();
      header.replaceChildren(choices({talk:"对讲", status:"状态", roles:"角色", history:"记录"}, tab, id => {
        tab = id;
        note.textContent = "";
        render();
        poll();
      }));
      body.replaceChildren();
      if (tab === "talk") panel = speechPanel(body, "phone_talk", {play, stopAudio});
      else ({status, roles:characters, history:records})[tab]();
    }
    const timer = setInterval(poll, 12000);
    dispose = () => {
      alive = false;
      panel?.dispose();
      clearInterval(timer);
      stopAudio();
      root.inert = false;
      root.replaceChildren();
    };
    note.textContent = "正在读取语音设置…";
    request().then(data => {
      if (!current()) return;
      state = data;
      note.textContent = "";
      render();
      poll();
    }).catch(() => {
      if (current()) note.replaceChildren("语音服务未连接 ", button("重试", refresh));
    });
  }
  window.CityLifeVoiceApp = {refresh, stop:() => dispose()};
  window.addEventListener("pagehide", () => dispose());
})();
