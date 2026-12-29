"use strict";
(() => {
  const el = id => document.getElementById(id);
  const bay = el("bay"), shell = el("tv-shell"), stage = shell.querySelector(".tv-stage");
  const nav = shell.querySelector(".tv-sidebar"), slot = el("tv-native-slot");
  const form = el("tv-import-form"), local = el("tv-local-file"), player = el("tv-player");
  const platforms = {ns: "NS", ps: "PS5", xbox: "Xbox Series X"};
  const themes = {aurora: "极光蓝", warm: "暖绒影院", midnight: "午夜星幕"};
  const panes = {cinema: "room", invite: "invite", diary: "diary"};
  const labels = {home: "首页", cinema: "好友放映室", movies: "电影片库", consoles: "主机游戏",
    invite: "伙伴邀约", diary: "观影手记", settings: "电视设置"};
  const previewMessage = "新电视后端已就绪，重启/重载 AstrBot 后开启完整钱包购机与云端片库存档";

  // Read-only preview for panels served by the previous AstrBot process.
  const consoles = [
    ["ns","Switch（NS）",2199,"HDMI 1","掌机 / 电视双模 · 任天堂第一方合家欢与开放世界独占"],
    ["ps","PlayStation 5（PS）",3599,"HDMI 2","次世代光追 · 电影级单机叙事与动作独占大作"],
    ["xbox","Xbox Series X（Xbox）",3899,"HDMI 3","旗舰性能塔机 · 车枪球与硬核科幻独占阵营"]
  ].map(([platform, name, price, hdmi, tagline]) => ({platform, name, price, hdmi, tagline}));
  const games = [
    ["ns_hyrule_wild","海拉鲁旷野行","开放世界",429,"驾着滑翔翼探寻草原深处的古代遗迹。"],
    ["ns_star_island","星之森屿物语","生活模拟",359,"和小岛邻居一起种花、赶海、经营露天市集。"],
    ["ns_ink_arena","喷墨都市大乱斗","射击派对",369,"组队横穿霓虹街区，用彩墨抢下地盘。"],
    ["ns_rainbow_kart","彩虹卡丁巡回赛","竞速派对",379,"漂移穿过云端弯道，在终点前用道具逆转。"],
    ["ns_cloud_blade","异度云海编年史","JRPG",419,"踏上浮空列岛，组合队友的剑技破解古老预言。"],
    ["ns_party_night","星光客厅大派对","聚会多人",349,"在星光棋盘上挑战一轮轮默契小游戏。"],
    ["ns_pocket_atlas","星灵图鉴：苍穹篇","收集冒险",399,"跟随气流追踪罕见星灵，补全天空图鉴。"],
    ["ns_fire_oath","苍星纹章：骑士誓约","战棋策略",389,"指挥骑士团守住山口，抉择盟友的命运。"],
    ["ps_frost_god","北欧战神：霜烬","动作史诗",498,"穿越极夜冰原，在巨兽的追击下护送最后的火种。"],
    ["ps_sakura_ghost","对马夜樱记","开放武士",468,"独行剑客在夜樱中潜行，夺回被占领的村落。"],
    ["ps_iron_wilds","机械荒野：地平线","科幻动作",488,"追踪机械兽群，在废墟里寻找失落的生态密码。"],
    ["ps_blood_moon","血月猎人：旧城","魂系动作",398,"在钟声响起前掌握反击节奏，逃出血月迷城。"],
    ["ps_last_firefly","最后的萤火","叙事生存",468,"与同行者分配稀缺物资，穿过沉寂多年的城区。"],
    ["ps_spider_harbor","蛛影侠：新港","都市动作",568,"在摩天楼间飞荡，追查新港断电的幕后黑手。"],
    ["ps_astro_voyage","星际小机器人","平台冒险",398,"利用重力机关跳跃星球，找回失散的机械伙伴。"],
    ["ps_ash_tower","恶魔之塔：灰烬重铸","动作RPG",498,"收集残火重铸兵器，逐层挑战高塔守卫。"],
    ["xb_star_ring","星环守望：无限","科幻射击",418,"空降环形要塞，与小队合力夺回通讯塔。"],
    ["xb_horizon_sea","极限竞速：星海地平线","开放竞速",368,"调校爱车，从沿海公路一路冲上雪山之巅。"],
    ["xb_deep_starfield","深空航路：群星","太空RPG",498,"改装飞船探索陌生星系，选择自己的阵营。"],
    ["xb_red_gears","赤潮战甲：第五小队","掩体射击",358,"交替掩护推进，突破敌军的钢铁防线。"],
    ["xb_blue_sails","蓝帆海盗团","联机航海",298,"分工掌舵扬帆，循着藏宝图驶向风暴中心。"],
    ["xb_sky_flight","寰宇云端飞行模拟","飞行模拟",448,"规划洲际航线，在变化的天气中平稳着陆。"],
    ["xb_north_echo","北境回声：女武神","心理动作",348,"在北境幻象中分辨回声，直面心底的恐惧。"],
    ["xb_ancient_seal","古印谜踪：探险家","动作解谜",468,"深入地下神殿，拼合石刻解锁尘封的机关。"]
  ].map(([game_id, title, genre, price, summary]) => ({
    game_id, title, genre, price, summary, platform: game_id.startsWith("xb_") ? "xbox" : game_id.split("_")[0]
  }));
  const movies = [
    ["orbit","第七次日出","科幻",116,"blue","轨道邮差收到一封来自明天的求救信。"],
    ["rain","借一朵雨云","治愈动画",84,"mint","小刺猬推着雨云，为山顶的花园送水。"],
    ["platform","零号站台","悬疑",102,"violet","末班车停靠在地图上不存在的站台。"],
    ["letter","沿海慢信","文艺",98,"rose","回乡的摄影师沿老街逐一寻访信中的人。"],
    ["soup","汤锅大逃亡","喜剧",91,"amber","两位新手厨师追着装错车的汤锅跑遍全城。"],
    ["tide","潮间带的一年","纪录片",68,"teal","镜头跟随一只寄居蟹走过四季的潮汐。"]
  ].map(([movie_id, title, genre, duration_min, poster_tone, synopsis]) => ({
    movie_id, title, genre, duration_min, poster_tone, synopsis, builtin: true
  }));
  const preview = {consoles, games, movies, wishlist: [], watch_history: [], play_history: [], settings: {}};
  let active = false, owner, companions = [], openPane, page = "home", platform = "ns";
  let state = preview, videoUrl, wallpaperUrl, timer;
  const current = ctx => active && ctx === owner && ctx.target === window.cityLifeV2Target();
  const money = n => n == null ? "—" : "¥" + n.toLocaleString("en-US", {maximumFractionDigits: 2});
  const roommates = () => companions.filter(c => c.character_id && c.character_id !== owner.cid);
  const name = () => state.display_name || companions.find(c => c.character_id === owner.cid)?.display_name || owner.cid;
  const status = text => {
    el("tv-status").textContent = text;
    el("tv-status").hidden = !text;
  };

  function node(tag, cls = "", text) {
    const n = document.createElement(tag);
    n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function button(label, action, cls = "tv-btn", disabled = false) {
    const b = node("button", cls, label);
    b.type = "button";
    b.disabled = disabled;
    b.onclick = action;
    return b;
  }
  function art(key, hardware = false) {
    const assets = window.cityLifeTvAssets;
    const box = node("span", hardware ? "tv-console-art" : "tv-icon");
    box.setAttribute("aria-hidden", "true");
    // Only bundled artwork is markup. Catalog, profile and API strings go through textContent.
    const svg = hardware ? assets?.consoles?.[key] : assets?.icons?.[key];
    if (typeof svg === "string") box.innerHTML = svg;
    else if (hardware) box.textContent = platforms[key];
    return box;
  }
  function clock() {
    const now = new Date(), pad = n => String(n).padStart(2, "0");
    shell.querySelector(".tv-date").textContent = [now.getFullYear() % 100, now.getMonth() + 1, now.getDate()]
      .map(pad).join("/") + " 周" + "日一二三四五六"[now.getDay()];
    shell.querySelector(".tv-clock").textContent = pad(now.getHours()) + ":" + pad(now.getMinutes());
  }

  // Keep the original nodes and their listeners. The diary lives inside invite-box.
  const natives = ["movie-room", "invite-box"].map(id => {
    const panel = el(id), anchor = document.createComment(id);
    panel.before(anchor);
    return {panel, anchor};
  });
  function nativeHint() {
    el("tv-native-hint").hidden = !["invite", "diary"].includes(page) || !el("invite-box").hidden;
  }
  new MutationObserver(nativeHint).observe(el("invite-box"), {attributes: true, attributeFilter: ["hidden"]});

  function show(key) {
    if (page !== key) {
      closePlayer();
      status("");
      stage.scrollTop = 0;
    }
    page = key;
    shell.dataset.page = key;
    for (const panel of shell.querySelectorAll("[data-tv-page]")) {
      panel.hidden = panel.dataset.tvPage !== (panes[key] ? "native" : key);
    }
    for (const b of nav.children) {
      const selected = b.dataset.page === key;
      b.classList.toggle("is-active", selected);
      b.setAttribute("aria-pressed", String(selected));
    }
    nativeHint();
  }
  function go(key) {
    show(key);
    openPane(panes[key] || "tv");
    if (["home", "consoles", "movies"].includes(key)) void refresh(owner);
  }
  function syncPane(key) {
    const native = Object.keys(panes).find(k => panes[k] === key);
    if (active && native && page !== native) show(native);
  }

  async function request(ctx, path, data) {
    if (!current(ctx) || !ctx.target?.serverId) throw new Error("请先连接本机城市服务");
    const init = {cache: "no-store", redirect: "error", signal: AbortSignal.timeout(20000)};
    if (data) {
      init.method = "POST";
      init.headers = {"Content-Type": "application/json", "X-CityLife-Server-Id": ctx.target.serverId};
      init.body = JSON.stringify({...data, character_id: ctx.cid});
    }
    const response = await fetch(window.cityLifeV2Url("/api/v2/tv/" + path, ctx.target), init);
    if (response.ok && response.headers.get("Content-Type")?.startsWith("image/")) return response.blob();
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.ok) {
      const error = new Error(response.status === 400 && typeof result?.error === "string"
        ? result.error : "电视服务暂不可用，请刷新后重试");
      error.status = response.status;
      throw error;
    }
    return result.data;
  }

  function banner(text) {
    const box = el("tv-banner");
    box.hidden = !text;
    box.replaceChildren();
    if (text) box.append(node("span", "", text), button("重新连接", () => {
      void refresh(owner);
      void loadWallpaper(owner);
    }));
  }
  async function refresh(ctx) {
    if (!current(ctx) || ctx.loading || ctx.busy) return;
    ctx.loading = true;
    const revision = ctx.revision;
    try {
      const result = await request(ctx, "state?character_id=" + encodeURIComponent(ctx.cid));
      if (!current(ctx) || revision !== ctx.revision || result.character_id !== ctx.cid) return;
      const reconnect = state === preview;
      banner("");
      if (JSON.stringify(state) === JSON.stringify(result)) return;
      state = result;
      render();
      if (reconnect && ctx.pendingTheme) void saveTheme(ctx, ctx.pendingTheme);
      if (reconnect && ctx.pendingWall) void loadWallpaper(ctx);
    } catch (error) {
      if (!current(ctx) || revision !== ctx.revision) return;
      state = preview;
      banner(error.status === 404 ? previewMessage : "暂未连接电视服务，可先播放本地视频。");
      render();
    } finally {
      ctx.loading = false;
    }
  }
  async function act(action, fields = {}) {
    const ctx = owner;
    if (!current(ctx) || ctx.busy) return;
    if (state === preview) {
      status(previewMessage);
      return;
    }
    ctx.busy = true;
    ctx.revision++;
    shell.setAttribute("aria-busy", "true");
    try {
      const result = await request(ctx, "action", {...fields, action});
      if (!current(ctx) || result.state.character_id !== ctx.cid) return;
      state = result.state;
      render();
      status(result.message);
      return result;
    } catch (error) {
      if (!current(ctx)) return;
      status(error.status === 400 ? error.message : "操作结果未确认，请刷新电视后查看。");
      renderSettings();
      if (error.status !== 400) banner("电视连接已变化，请重新连接。");
    } finally {
      ctx.busy = false;
      if (current(ctx)) shell.removeAttribute("aria-busy");
    }
  }

  function wallet() {
    const available = state.available_balance;
    return "钱包 " + money(state.wallet_balance) + (available != null ? " · 可用 " + money(available) : "");
  }
  function selectConsole(key) {
    platform = key;
    renderConsoles();
    go("consoles");
  }
  function tile(icon, title, click) {
    const b = button("", click, "tv-tile tv-tile-" + icon);
    const assetKey = {movies: "media", consoles: "store", invite: "friends"}[icon] || icon;
    b.append(art(assetKey), node("strong", "", title));
    return b;
  }
  function home() {
    const grid = node("div", "tv-home-grid");
    const metro = node("div", "tv-metro");
    metro.append(tile("import", "导入电影", () => {
      go("movies");
      el("tv-import").open = true;
      el("tv-movie-title").focus();
    }), tile("pet", "桌宠自看", () => act("pet_watch_now")),
    tile("movies", "电影片库", () => go("movies")), tile("settings", "电视设置", () => go("settings")));
    const hero = node("section", "tv-hero");
    const latest = [state.watch_history[0], state.play_history[0]].filter(Boolean)
      .sort((a, b) => b.at.localeCompare(a.at))[0];
    hero.append(node("small", "tv-eyebrow", "客厅 · " + wallet()), node("h2", "tv-hero-title", name() + "的电视"),
      node("p", "tv-hero-note", latest?.summary || "挑一部电影，和伙伴一起窝进沙发。"),
      button("进入好友放映室", () => go("cinema"), "tv-btn tv-primary"));
    const hdmi = node("div", "tv-hdmi");
    const strip = node("div", "tv-console-row");
    for (const c of state.consoles) {
      const key = c.platform, click = () => selectConsole(key);
      hdmi.append(button(c.hdmi + " · " + ({ns: "NS", ps: "PS", xbox: "Xbox"})[key], click, "tv-hdmi-item"));
      const b = button("", click, "tv-console-tile tv-" + key);
      b.dataset.platform = key;
      b.append(art(key, true), node("strong", "", platforms[key]), node("small", "", c.owned ? "已连接" : money(c.price)));
      strip.append(b);
    }
    hdmi.append(button("影院 · 合看", () => go("cinema"), "tv-hdmi-item"));
    const utilities = node("div", "tv-utilities");
    utilities.append(tile("invite", "邀请好友", () => go("invite")),
      tile("consoles", "主机商店", () => go("consoles")),
      tile("wallpaper", "更换背景", () => { go("settings"); el("tv-wallpaper-input").focus(); }));
    grid.append(metro, hero, hdmi, utilities, strip);
    el("tv-page-home").replaceChildren(grid);
  }

  function history(box, heading, rows) {
    box.replaceChildren(node("h3", "", heading));
    if (!rows.length) box.append(node("p", "tv-muted", "暂无记录"));
    for (const row of rows) {
      const entry = node("article", "tv-history-item");
      entry.append(node("time", "", row.at.slice(0, 16).replace("T", " ")), node("strong", "", row.summary));
      if (row.impression) entry.append(node("p", "", row.impression));
      box.append(entry);
    }
  }
  function closePlayer() {
    const video = player.querySelector("video");
    if (video) {
      video.pause();
      video.removeAttribute("src");
      video.load();
    }
    if (videoUrl) URL.revokeObjectURL(videoUrl);
    videoUrl = null;
    player.hidden = true;
    player.replaceChildren();
  }
  function safeUrl(value) {
    if (!/^https?:\/\/[^\s\\]+$/i.test(value)) return "";
    try {
      const url = new URL(value);
      return url.hostname && !url.username && !url.password ? url.href : "";
    } catch { return ""; }
  }
  function theater(movie, file) {
    closePlayer();
    player.hidden = false;
    player.append(node("h3", "", movie.title), button("关闭放映", closePlayer));
    if (file) {
      const video = node("video", "tv-video-el");
      video.controls = video.playsInline = true;
      videoUrl = URL.createObjectURL(file);
      video.src = videoUrl;
      video.onerror = () => {
        if (player.contains(video)) status("无法播放该视频，请选择浏览器支持的格式。");
      };
      player.append(video);
      void video.play().catch(() => {});
    } else if (movie.source_kind === "local_file") {
      const pick = node("input");
      pick.type = "file";
      pick.accept = "video/*";
      pick.setAttribute("aria-label", "重新选择本地影片");
      pick.onchange = () => {
        const file = pick.files[0];
        if (file) {
          owner.files.set(movie.movie_id, file);
          theater(movie, file);
        }
      };
      player.append(node("p", "", "本地文件只保存在原设备上，可重新选择视频播放。"), pick);
    } else if (safeUrl(movie.source_url)) {
      const link = node("a", "tv-btn tv-primary", "在新窗口播放");
      link.href = safeUrl(movie.source_url);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      player.append(node("p", "", "在线影片将在外部网站播放。"), link);
    } else {
      player.append(node("p", "tv-screening", "模拟放映 · " + movie.genre + " · " + movie.duration_min + " 分钟"),
        node("p", "", movie.synopsis || "灯光渐暗，故事开始了。"));
    }
    player.scrollIntoView({block: "nearest"});
  }

  local.onchange = () => {
    const file = local.files[0];
    if (!file) return;
    const title = file.name.replace(/\.[^.]+$/, "").slice(0, 100);
    form.elements.title.value = title;
    form.elements.source_url.value = "";
    theater({title}, file);
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    const file = local.files[0];
    values.duration_min = Number(values.duration_min);
    values.source_url = values.source_url.trim();
    if (values.source_url && (!safeUrl(values.source_url) || file)) {
      status("请只选本地文件，或单独填写有效的 http:// 或 https:// 链接。");
      return;
    }
    values.source_kind = file ? "local_file" : values.source_url ? "url" : "custom";
    const result = await act("import_movie", values);
    if (!result) return;
    if (file) owner.files.set(result.movies[0].movie_id, file);
    form.reset();
  };
  el("tv-pack-save").onclick = async () => {
    const box = el("tv-pack");
    let pack;
    try { pack = JSON.parse(box.value); }
    catch { status("片单格式有误，请粘贴 JSON 数组或含 movies 的对象。"); return; }
    if (await act("import_movie_pack", {pack})) box.value = "";
  };
  function watch(movie, mode) {
    const ids = [...el("tv-movie-friends").querySelectorAll("input:checked")].map(i => i.value);
    if (mode === "friends" && !ids.length) {
      status("请先在片库上方勾选合看的室友。");
      el("tv-movie-friends").querySelector("input")?.focus();
      return;
    }
    if (mode !== "pet_solo") theater(movie, owner.files.get(movie.movie_id));
    if (state !== preview) void act("watch_movie", {movie_id: movie.movie_id, mode,
      companion_ids: mode === "friends" ? ids : []});
  }
  function renderFriends() {
    const box = el("tv-movie-friends");
    const checked = new Set([...box.querySelectorAll("input:checked")].map(i => i.value));
    const people = roommates();
    box.replaceChildren(node("strong", "", people.length ? "合看室友" : "暂无可邀约室友"));
    for (const person of people) {
      const label = node("label"), input = node("input");
      input.type = "checkbox";
      input.value = person.character_id;
      input.checked = checked.has(input.value);
      label.append(input, node("span", "", person.display_name || input.value));
      box.append(label);
    }
  }
  function renderMovies() {
    renderFriends();
    const shelf = el("tv-shelf");
    shelf.replaceChildren();
    for (const movie of state.movies) {
      const card = node("article", "tv-card tv-movie-card");
      const poster = node("div", "tv-poster", movie.title);
      poster.dataset.tone = movie.poster_tone;
      const source = movie.builtin ? "精选" : movie.source_kind === "local_file" ? "本地" : movie.source_url ? "在线" : "自选";
      const actions = node("div", "tv-actions");
      actions.append(button("立即观看", () => watch(movie, "owner"), "tv-btn tv-primary"),
        button("邀好友合看", () => watch(movie, "friends"), "tv-btn", state === preview || !roommates().length),
        button("让桌宠自己看", () => watch(movie, "pet_solo"), "tv-btn", state === preview));
      if (!movie.builtin) actions.append(button("删除", async () => {
        if (!await window.cityLifeConfirm("从所有伙伴的共享片库删除《" + movie.title + "》？")) return;
        if (await act("delete_movie", {movie_id: movie.movie_id})) owner.files.delete(movie.movie_id);
      }, "tv-btn tv-danger"));
      card.append(poster, node("small", "", [source, movie.genre, movie.duration_min + " 分钟"].join(" · ")),
        node("p", "", movie.synopsis), actions);
      shelf.append(card);
    }
    history(el("tv-watch-history"), "最近观影", state.watch_history);
  }

  function purchase(item, hardware, locked) {
    const hint = state === preview ? "重载后可购买" : locked ? "请先购入对应主机"
      : state.available_balance < item.price ? "可用余额不足" : "";
    const box = node("div", "tv-actions");
    box.append(node("strong", "tv-price", money(item.price)),
      button(hardware ? "立即购买主机" : "购买游戏", async () => {
        if (await window.cityLifeConfirm("从" + name() + "的钱包支付 " + money(item.price) + " 购买" + (item.name || item.title) + "？")) {
          void act(hardware ? "buy_console" : "buy_game", hardware ? {platform} : {game_id: item.game_id});
        }
      }, "tv-btn tv-primary", !!hint),
      button(item.wishlisted ? "★ 已在愿望单" : "☆ 加入愿望单", () => {
        void act("toggle_wishlist", hardware ? {kind: "console", platform} : {kind: "game", game_id: item.game_id});
      }, "tv-btn tv-wish-btn" + (item.wishlisted ? " is-wished" : ""), state === preview));
    if (hint) box.append(node("small", "tv-muted", hint));
    return box;
  }
  function gameControls(game) {
    const group = node("div", "tv-actions");
    const select = node("select");
    select.setAttribute("aria-label", "选择同玩室友");
    for (const person of roommates()) {
      select.add(new Option(person.display_name || person.character_id, person.character_id));
    }
    const play = mode => act("play_game", {game_id: game.game_id, mode,
      partner_id: mode === "coop" ? select.value : ""});
    group.append(button("单人开玩", () => play("solo"), "tv-btn tv-primary"));
    if (select.length) group.append(select);
    else group.append(node("small", "tv-muted", "暂无可邀约室友"));
    group.append(button("邀好友客厅同玩", () => play("coop"), "tv-btn", !select.length));
    return group;
  }
  function renderConsoles() {
    const root = el("tv-page-consoles");
    const tabs = node("div", "tv-console-tabs");
    for (const [key, title] of Object.entries(platforms)) {
      const b = button(title, () => { platform = key; renderConsoles(); }, "tv-console-tab");
      b.dataset.platform = key;
      b.setAttribute("aria-pressed", String(platform === key));
      tabs.append(b);
    }
    const c = state.consoles.find(item => item.platform === platform);
    const hardware = node("section", "tv-card tv-hardware");
    hardware.dataset.platform = platform;
    const info = node("div", "tv-hardware-info");
    info.append(node("small", "tv-badge", "主机原价 · 无折扣"), node("h2", "", c.name),
      node("p", "", c.hdmi + " · " + c.tagline),
      c.owned ? node("strong", "tv-badge", "已购入 · HDMI 已连接 · " + money(c.price)) : purchase(c, true, false));
    hardware.append(art(platform, true), info);
    const grid = node("div", "tv-game-grid");
    for (const g of state.games.filter(item => item.platform === platform)) {
      const card = node("article", "tv-card tv-game-card");
      card.append(node("small", "tv-genre", g.genre + (g.owned ? " · 已购入 " + money(g.price) : "")),
        node("h3", "", g.title), node("p", "", g.summary), g.owned ? gameControls(g) : purchase(g, false, !c.owned));
      grid.append(card);
    }
    const wishList = state.wishlist || [];
    const wishBox = node("section", "tv-card tv-wishlist-bar");
    const wishHead = node("div", "tv-wishlist-head");
    wishHead.append(node("strong", "", "主机与独占愿望单（" + wishList.length + "）"),
      node("small", "tv-muted", "同步到城市心愿进度 · 开启自主主机后桌宠攒够预算会自己决定买下"));
    wishBox.append(wishHead);
    if (wishList.length) {
      const chips = node("div", "tv-wishlist-chips");
      for (const w of wishList) {
        const chip = node("span", "tv-wish-chip");
        chip.append(node("span", "", (w.kind === "console" ? "主机 · " : (platforms[w.platform] || w.platform) + " · ") + w.title + " " + money(w.price)),
          button("移出", () => void act("toggle_wishlist", w.kind === "console" ? {kind: "console", platform: w.platform} : {kind: "game", game_id: w.id}), "tv-btn tv-wish-rm", state === preview));
        chips.append(chip);
      }
      wishBox.append(chips);
    }
    const logs = node("section", "tv-history");
    history(logs, "客厅同玩与最近游玩", state.play_history);
    root.replaceChildren(node("strong", "tv-balance", wallet()), wishBox, tabs, hardware,
      node("h3", "", platforms[platform] + " 独占游戏"), grid, logs);
  }

  const input = el("tv-wallpaper-input"), wpStatus = el("tv-wallpaper-status");
  function wallpaperCache(ctx, operation, blob) {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open("city_life_tv_wallpapers", 1);
      req.onupgradeneeded = () => req.result.createObjectStore("wallpapers");
      req.onerror = req.onblocked = () => reject(new Error("本机存储不可用"));
      req.onsuccess = () => {
        const db = req.result;
        try {
          const tx = db.transaction("wallpapers", operation === "get" ? "readonly" : "readwrite");
          const store = tx.objectStore("wallpapers");
          const op = operation === "put" ? store.put(blob, ctx.key) : store[operation](ctx.key);
          tx.oncomplete = () => resolve(op.result);
          tx.onabort = () => reject(tx.error);
        } catch (error) { reject(error); }
        finally { db.close(); }
      };
    });
  }
  function wallpaperControls() {
    const disabled = !owner?.target?.serverId || owner.wallBusy;
    input.disabled = disabled;
    el("tv-wallpaper-set").disabled = disabled || !input.files.length;
    el("tv-wallpaper-reset").disabled = disabled || !owner.hasWallpaper;
  }
  function applyWallpaper(url) {
    if (wallpaperUrl) URL.revokeObjectURL(wallpaperUrl);
    wallpaperUrl = url;
    if (url) bay.style.setProperty("--tv-wallpaper", 'url("' + url + '")');
    else bay.style.removeProperty("--tv-wallpaper");
  }
  async function decodeWallpaper(ctx, blob) {
    if (!(blob instanceof Blob) || !blob.size || blob.size > 6 * 1024 * 1024 ||
        !["image/png", "image/jpeg", "image/webp"].includes(blob.type)) return "corrupt";
    const image = new Image(), url = URL.createObjectURL(blob);
    try {
      image.src = url;
      await image.decode();
    } catch { return "corrupt"; }
    finally { URL.revokeObjectURL(url); }
    return current(ctx) ? "ok" : "stale";
  }
  function wallBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(",")[1]);
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }
  async function saveWall(ctx, file) {
    const body = file ? {action: "set", base64: await wallBase64(file)} : {action: "reset"};
    await request(ctx, "wallpaper", body);
  }
  async function loadWallpaper(ctx) {
    if (!current(ctx) || ctx.wallBusy || !ctx.target?.serverId) return;
    ctx.wallBusy = true;
    wallpaperControls();
    const path = "wallpaper?character_id=" + encodeURIComponent(ctx.cid);
    try {
      let meta;
      try { meta = await request(ctx, path + "&meta=1"); } catch { /* Try the last local copy. */ }
      if (!current(ctx)) return;
      if (meta?.has_wallpaper) {
        ctx.hasWallpaper = true;
        const blob = await request(ctx, path + "&v=" + Date.now());
        const result = await decodeWallpaper(ctx, blob);
        if (result === "stale") return;
        if (result !== "ok") throw new Error();
        applyWallpaper(URL.createObjectURL(blob));
        ctx.pendingWall = false;
        wpStatus.textContent = "正在使用自定义电视背景";
        void wallpaperCache(ctx, "delete").catch(() => {});
        return;
      }
      const saved = await wallpaperCache(ctx, "get").catch(() => null);
      if (!current(ctx)) return;
      if (saved) {
        const result = await decodeWallpaper(ctx, saved);
        if (result === "stale") return;
        if (result === "corrupt") {
          void wallpaperCache(ctx, "delete").catch(() => {});
          wpStatus.textContent = "本机背景已损坏，请重新选择图片。";
          return;
        }
        applyWallpaper(URL.createObjectURL(saved));
        ctx.pendingWall = true;
        ctx.hasWallpaper = true;
        wpStatus.textContent = "正在使用本机背景，服务就绪后自动同步";
        if (meta?.has_wallpaper === false) {
          try { await saveWall(ctx, saved); } catch { return; }
          if (!current(ctx)) return;
          ctx.pendingWall = false;
          void wallpaperCache(ctx, "delete").catch(() => {});
          wpStatus.textContent = "电视背景已同步";
        }
      } else if (meta || !wallpaperUrl) {
        applyWallpaper();
        ctx.hasWallpaper = false;
        wpStatus.textContent = "正在使用预设背景";
      }
    } catch {
      if (current(ctx)) wpStatus.textContent = "无法读取电视背景，请重新选择图片。";
    } finally {
      ctx.wallBusy = false;
      if (current(ctx)) wallpaperControls();
    }
  }
  async function changeWallpaper(reset) {
    const ctx = owner, file = reset ? null : input.files[0];
    if (!current(ctx) || ctx.wallBusy || (!reset && !file)) return;
    ctx.wallBusy = true;
    wallpaperControls();
    wpStatus.textContent = "正在保存…";
    try {
      if (file && await decodeWallpaper(ctx, file) !== "ok") {
        if (current(ctx)) wpStatus.textContent = "请选择不超过 6 MB 的有效 PNG、JPEG 或 WebP 图片";
        return;
      }
      let synced = true;
      try { await saveWall(ctx, file); }
      catch (error) {
        if (error.status && error.status !== 404 && error.status !== 405) throw error;
        synced = false;
      }
      if (!current(ctx)) return;
      if (!synced && file) await wallpaperCache(ctx, "put", file);
      else await wallpaperCache(ctx, "delete").catch(error => { if (!synced) throw error; });
      if (!current(ctx)) return;
      input.value = "";
      ctx.hasWallpaper = !!file;
      ctx.pendingWall = !synced && !!file;
      applyWallpaper(file && URL.createObjectURL(file));
      wpStatus.textContent = !file ? "已恢复预设背景" : synced ? "电视背景已保存" : "背景暂存本机，服务就绪后自动同步";
    } catch {
      if (current(ctx)) wpStatus.textContent = "背景保存失败，请检查连接或本机存储权限。";
    } finally {
      ctx.wallBusy = false;
      if (current(ctx)) wallpaperControls();
    }
  }
  input.onchange = wallpaperControls;
  el("tv-wallpaper-set").onclick = () => changeWallpaper(false);
  el("tv-wallpaper-reset").onclick = () => changeWallpaper(true);

  function renderSettings() {
    let theme = owner.pendingTheme || state.settings.tv_theme;
    if (!theme && owner.target?.serverId) {
      try { theme = localStorage.getItem("tv-theme:" + owner.key); } catch {}
    }
    if (!Object.hasOwn(themes, theme)) theme = "aurora";
    bay.dataset.tvTheme = theme;
    for (const b of el("tv-themes").children) b.setAttribute("aria-pressed", String(b.dataset.theme === theme));
    for (const kind of ["movie", "console"]) {
      const toggle = el("tv-auto-" + kind);
      toggle.checked = !!state.settings["tv_auto_" + kind];
      toggle.disabled = state === preview;
    }
  }
  async function saveTheme(ctx, key) {
    if (!ctx.target?.serverId) return status("请先连接本机城市服务");
    if (state !== preview && !await act("save_settings", {tv_theme: key})) return;
    if (!current(ctx)) return;
    ctx.pendingTheme = state === preview ? key : "";
    try {
      localStorage.setItem("tv-theme:" + ctx.key, key);
      if (ctx.pendingTheme) localStorage.setItem("tv-theme-pending:" + ctx.key, key);
      else localStorage.removeItem("tv-theme-pending:" + ctx.key);
    } catch {}
    renderSettings();
  }
  for (const [key, label] of Object.entries(themes)) {
    const b = button(label, () => saveTheme(owner, key), "tv-btn tv-theme");
    b.dataset.theme = key;
    el("tv-themes").append(b);
  }
  for (const kind of ["movie", "console"]) {
    const toggle = el("tv-auto-" + kind);
    toggle.onchange = () => {
      const checked = toggle.checked;
      renderSettings();
      void act("save_settings", {["tv_auto_" + kind]: checked});
    };
  }

  function render() {
    el("tv-owner").textContent = name();
    home();
    renderMovies();
    renderConsoles();
    renderSettings();
  }
  function clearSession() {
    closePlayer();
    applyWallpaper();
    input.value = "";
    form.reset();
    el("tv-pack").value = "";
    el("tv-import").open = false;
    el("tv-movie-friends").replaceChildren();
    delete bay.dataset.tvTheme;
    shell.removeAttribute("aria-busy");
    status("");
    banner("");
    owner = null;
    state = preview;
  }
  function syncCharacter(cid, target, people) {
    if (!active) return;
    const changed = companions !== people && JSON.stringify(companions) !== JSON.stringify(people);
    companions = people;
    if (owner && owner.cid === cid && owner.target === target) {
      if (changed) render();
      if (!el("tab-digital").hidden && Date.now() - owner.lastSync > 12000) {
        owner.lastSync = Date.now();
        void refresh(owner);
      }
      return;
    }
    clearSession();
    owner = {cid, target, key: (target?.baseUrl || "") + "\0" + cid, revision: 0,
      lastSync: Date.now(), files: new Map()};
    if (target?.serverId) {
      try {
        const pending = localStorage.getItem("tv-theme-pending:" + owner.key);
        if (Object.hasOwn(themes, pending)) owner.pendingTheme = pending;
      } catch {}
    }
    platform = "ns";
    shell.querySelector(".tv-brand").replaceChildren(art("brand"), node("span", "", "星海湾 · 客厅电视"));
    nav.replaceChildren();
    for (const [key, title] of Object.entries(labels)) {
      const b = button("", () => go(key), "tv-nav-item");
      b.dataset.page = key;
      b.append(art(key), node("span", "", title));
      nav.append(b);
    }
    wpStatus.textContent = target?.serverId ? "正在读取背景…" : "请先连接本机城市服务";
    wallpaperControls();
    render();
    go("home");
    void loadWallpaper(owner);
  }
  function onDeviceChange(tv, options) {
    if (!tv) {
      if (!active) return;
      active = false;
      clearInterval(timer);
      for (const {panel, anchor} of natives) anchor.after(panel);
      clearSession();
      return;
    }
    openPane = options.openPane;
    if (!active) {
      active = true;
      for (const {panel} of natives) slot.append(panel);
      clock();
      timer = setInterval(clock, 1000);
    }
    syncCharacter(options.cid, options.target, options.companions);
  }
  window.addEventListener("pagehide", closePlayer);
  window.cityLifeTv = {onDeviceChange, syncCharacter, syncPane, closePlayer};
})();
