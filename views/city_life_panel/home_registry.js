(() => {
  "use strict";
  const handlers = new Map();
  const action = (id, label, payload={}) => ({id, label, ...payload});
  const jump = (target, label) => action("jump", label, {target});
  const invite = (zone_id, label, activity) => action("invite", label, {zone_id, activity});
  const together = (session_type, label, endLabel) => scene => {
    const session = scene.active_session;
    return session?.session_type === session_type
      ? action("session.end", endLabel, {session_type, session_id:session.id})
      : action("session.start", label, {session_type});
  };
  const links = scene => scene.scene_links || scene.hub?.scene_links || {};
  const media = scene => scene.media || links(scene).media || {};
  const entryActions = [
    action("guestbook", "📝 贴一张玄关便签"),
    jump("entryway_gifts", "💰 生活钱包与伴手礼"),
    jump("starpost", "✉️ 星邮树洞")
  ];
  function object(id, title, zone, icon, describe, choices) {
    return {id, title, zone, icon, describe,
      actions:(scene={}) => choices.map(choice => typeof choice === "function" ? choice(scene) : {...choice}).filter(Boolean)};
  }
  const objects = [
    object("tv", "客厅电视", "living_room", "📺", scene => {
      const {tv_title, tv_active, music_active, music_title} = media(scene);
      const song=music_active && "🎵 正在播放 · " + (music_title || "客厅音乐");
      if (song && !tv_active) return song;
      const pets = scene.rooms?.living_room?.pets ??
        (scene.pets || []).filter(p => p.is_home && (p.roomId || p.zone_id) === "living_room");
      const names = pets.map(p => p.name || p.cid).join("、");
      return [tv_title || (tv_active ? "正在播放" : "今晚看什么？"), song, names && "沙发旁有" + names]
        .filter(Boolean).join(" · ");
    }, [
      together("watch", "🎬 一起看剧", "结束一起看剧"),
      jump("tv", "📺 打开客厅影院"), jump("music", "🎵 客厅听歌")
    ]),
    object("study_desk", "二层书房", "study", "📖", s => media(s).reading_title || "留一盏灯，安静读几页", [
      together("study", "📖 一起自习", "结束自习"),
      jump("reader", "📚 打开电子阅读器"), invite("study", "叫伙伴来书房", "在二层书房一起看书整理笔记")
    ]),
    object("owner_pc", "主人双屏电脑", "bedroom:owner", "🖥️", scene => {
      const game = links(scene).real_game;
      const live = scene.owner_actor?.presence_live || scene.owner?.presence_live;
      return game?.active ? "正在玩 · " + (game.title || "游戏中")
        : live?.active ? live.label || live.activity || live.category || "主人在电脑前" : "要一起玩一局吗？";
    }, [
      together("game", "🎮 陪我打游戏", "结束陪玩"),
      jump("real_game", "🕹️ 打开真实游戏"), jump("owner_schedule", "📅 我的时间表")
    ]),
    object("kitchen_island", "餐厨中岛", "kitchen", "🍜", () => "给你留了一个位子", [
      together("supper", "🍜 一起吃宵夜", "结束宵夜"),
      invite("kitchen", "☕ 招呼伙伴喝热饮", "在餐厨中岛泡杯热饮歇一会儿")
    ]),
    object("dining_table", "餐桌 / 酒馆桌", "kitchen", "🎲", s => {
      const trpg=links(s).trpg;
      return trpg?.active ? "正在开团 · " + (trpg.title || "酒馆跑团") : "摆上热茶和骰子，随时开一桌";
    }, [
      jump("tavern", "🎲 打开酒馆 / 跑团桌"),
      together("supper", "🍜 一起吃宵夜", "结束宵夜"),
      invite("kitchen", "☕ 叫伙伴来餐桌", "在餐桌边聊天喝热茶")
    ]),
    object("bathroom_tub", "三层泡泡浴缸", "bathroom", "🛁", () => "泡个热水澡，放松一下", [
      invite("bathroom", "🛁 招呼伙伴来泡澡", "在三层洗漱间舒舒服服泡个澡"),
      action("focus", "🔍 切到 3F 细看", {zone_id:"bathroom", floor:3})
    ]),
    object("gallery", "客厅画室相框", "living_room", "🎨", () => "看看大家今天画了什么", [
      jump("gallery", "🎨 打开灵感画室"), jump("comic", "🖼️ 今日四格漫画")
    ]),
    object("entryway_gifts", "玄关伴手礼柜", "entryway", "🎁",
      s => {
        const gifts=links(s).gifts || [];
        return "柜里有 " + gifts.length + " 件伴手礼" + (gifts[0]?.name ? " · 最近：" + gifts[0].name : "");
      }, [s => {
        const gift=links(s).gifts?.[0];
        const room=s.rooms?.entryway;
        if (!gift?.name || (room?.placedItems || room?.items || []).some(item=>item.name===gift.name)) return null;
        return action("place_gift", "🎁 把「" + gift.name + "」摆进玄关", {gift});
      }, ...entryActions]),
    object("guestbook", "玄关便签墙", "entryway", "📝",
      s => {
        const eta=Math.min(...Object.values(links(s).away_details || {}).map(d=>d?.eta_min).filter(n=>n>0));
        return "星邮未读 " + (links(s).starpost_unread || 0) + " 封" +
          (Number.isFinite(eta) ? " · 有人约 " + eta + " 分钟后回家" : "");
      }, entryActions),
    object("balcony", "高空观景露台", "balcony", "🌃", () => "吹吹晚风，看看城市的灯", [
      invite("balcony", "🌃 招呼伙伴看夜景", "在观景露台吹风看城市夜景"),
      action("focus", "🔍 切到露台视角", {zone_id:"balcony", floor:1})
    ])
  ];
  const index = new Map(objects.map(o => [o.id, o]));
  const getObject = id => index.get(id) || null;
  function getMenu(id, scene={}) {
    const obj = getObject(id);
    return obj && {id, title:obj.title, subtitle:obj.describe(scene), zone:obj.zone, actions:obj.actions(scene)};
  }
  function registerAction(actionId, handler) {
    if (typeof handler !== "function") throw new TypeError("Expected an action handler");
    handlers.set(actionId, handler);
    return () => handlers.get(actionId) === handler && handlers.delete(actionId);
  }
  function execute(action, ctx) {
    const handler = handlers.get(action?.id);
    return handler ? handler(action, ctx) : false;
  }
  window.CityLifeHomeRegistry = {getObject, listObjects:() => objects.slice(), getMenu, registerAction, execute};
})();
