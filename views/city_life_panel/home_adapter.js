(() => {
  "use strict";
  const types = [
    [/牙刷|毛巾|浴盐|沐浴|香皂|吹风机|洗发/,"bath","🧼"],
    [/书|绘本|杂志|小说|笔记/,"book","📚"], [/饮|茶|杯|咖啡|奶|果汁/,"cup","☕"],
    [/饼|糕|糖|甜|面包|点心|零食|巧克力/,"cake","🍰"], [/花|草|树|盆栽|多肉|绿植/,"plant","🪴"],
    [/手柄|游戏|主机/,"game","🎮"], [/玩偶|手办|盲盒|公仔|娃娃/,"toy","🧸"],
    [/画|相册|手作|颜料|毛线/,"art","🎨"], [/琴|唱片|乐器|吉他|音乐/,"music","🎵"]
  ];
  function miniature(item) {
    const name = String(item.name || "");
    const [,kind,icon] = types.find(([pattern]) => pattern.test(name)) || [null,"gift","🎁"];
    let hash = 0;
    for (const c of name) hash = (hash * 31 + c.codePointAt(0)) >>> 0;
    return {...item, kind, icon, color:["#eaa780","#e5bb72","#bea2b0","#c38e72","#e69997"][hash%5]};
  }

  function ownerState(owner) {
    if (owner.is_home === false || owner.is_home === 0) return "away";
    const live = owner.presence_live || {};
    const act = owner.activity || "";
    if (/睡|入眠|sleep/i.test(act)) return "sleeping";
    const text = [act, ...(live.active === false || (owner.source === "manual" && act)
      ? [] : [live.category,live.label,live.activity,live.app_id])].join(" ");
    if (/游戏|正在玩|game|gaming|steam/i.test(text)) return "gaming";
    if (/代码|写码|编程|开发|code|coding|ide\b|pycharm/i.test(text)) return "coding";
    if (/视频|电影|追剧|看剧|看电视|看教程|media|watch/i.test(text)) return "watching";
    return "home";
  }

  function artwork(url, target) {
    if (!url) return "";
    try {
      if (url.startsWith("/api/v2/") && window.cityLifeV2Url) return window.cityLifeV2Url(url,target);
      const base = new URL(target?.baseUrl || "/", location.href);
      const image = new URL(url, base);
      return image.origin === base.origin && /^https?:$/.test(image.protocol) ? image.href : "";
    } catch { return ""; }
  }

  const liveFields=["home_theme","schema_version","revision","server_time","owner_actor","active_session",
    "scene_links","scene_links_rev","owner","light","members","public_zones","bedrooms","owner_bedroom",
    "companion_vitals","scene_traces","guestbook","mini_theater","timeline"];
  function mergeLive(hub,live) {
    if (!live || typeof live !== "object") return hub;
    const prevTs = Date.parse(hub?.server_time || "");
    const nextTs = Date.parse(live?.server_time || "");
    if (Number.isFinite(prevTs) && Number.isFinite(nextTs) && nextTs < prevTs) return hub;
    for (const key of liveFields) {
      if (!Object.hasOwn(live,key) || live[key]===undefined) continue;
      // The lightweight snapshot omits room inventories. Drop absent rooms, keep their
      // full-hub items on rooms that are still present.
      const value=live[key];
      if (value && key==="scene_links") {
        // A changed map (including an empty away_places) replaces its previous contents.
        hub.scene_links={...hub.scene_links,...value};
      } else if (value && (key==="public_zones" || key==="bedrooms")) {
        hub[key]=Object.fromEntries(Object.entries(value).map(([id,room])=>
          [id,{...hub[key]?.[id],...room}]));
      } else if (value && key==="owner_bedroom") hub[key]={...hub[key],...value};
      // Replace members and owner_actor intact, including state_source, state_updated_at
      // and presence_source. Never carry a previous pose or trip into a new snapshot.
      else hub[key]=value;
    }
    hub.home_theme ||= "warm_wood";
    return hub;
  }

  function normalize({hub={},today={},wishes=[],target,name=id=>id,phase:preview}) {
    const links = hub.scene_links || {};
    const art = (links.draw_works || []).map(w=>({...w,src:artwork(w.url,target)})).filter(w=>w.src);
    const weatherText = String(today.weather || "晴");
    const weather = /雪|snow/i.test(weatherText) ? "snow" : /雨|rain/i.test(weatherText) ? "rain"
      : /云|阴|雾|cloud/i.test(weatherText) ? "cloudy" : "clear";
    const hour = new Date().getHours();
    const phase = ["day","dusk","night"].includes(preview) ? preview : hour < 6 || hour >= 19 ? "night" : hour >= 17 ? "dusk" : "day";
    const owner = hub.owner || {};
    const rooms = {};
    const members = {...hub.members};
    for (const zone of ["study","bathroom"]) {
      for (const p of hub.public_zones?.[zone]?.members || []) {
        if (p.character_id && !Object.hasOwn(members,p.character_id)) {
          members[p.character_id] = {is_home:true,...p,zone_id:zone};
        }
      }
    }
    const memberIds = Object.keys(members).filter(id=>id!=="owner");
    const {build,slots,zoneSlots} = window.CityLifeHomeLayout;
    const layout = build(memberIds);
    // Keep the owner's seat out of the companion allocator on this fresh layout.
    const actor=hub.owner_actor;
    const room=layout.byId[actor?.zone_id];
    const seat={living_room:"sofa",kitchen:"island",study:"desk"}[actor?.zone_id];
    if (actor?.visible && actor.in_session && room?.extraSeats?.[seat]?.length) {
      room.ownerSeat=room.anchors[seat];
      room.anchors[seat]=room.extraSeats[seat].shift();
    }
    const companion_vitals = hub.companion_vitals || {};
    const guestbook = Array.isArray(hub.guestbook) ? hub.guestbook.slice(-50).filter(Boolean).map(note=>({
      ...note, replies:Array.isArray(note.replies)?note.replies.filter(Boolean):[],
      read_by:Array.isArray(note.read_by)?note.read_by:[]
    })) : [];
    const pets = memberIds.map(cid=>{
      const p = members[cid];
      const resting = p.pose_hint==="sleep" || ["sleeping","dnd"].includes(p.door_state);
      const zone = resting ? "bedroom:"+cid : p.zone_id==="dining" ? "kitchen" : p.zone_id;
      const awayDetail=p.is_home ? null : p.away_detail ?? links.away_details?.[cid] ?? null;
      return {...p,awayDetail,away_place:p.is_home ? "" : awayDetail?.place || links.away_places?.[cid] || p.away_place,
        cid,name:name(cid) || cid,resting,vitals:companion_vitals[cid] || {},
        roomId:Object.hasOwn(layout.byId,zone) ? zone : "living_room"};
    });
    const inventory = hub.furniture?.items || Object.values(hub.furniture?.zones || {}).flat();
    for (const spec of layout.rooms) {
      const {id} = spec;
      const privateRoom = id.startsWith("bedroom:");
      const cid = privateRoom ? id.slice(8) : "";
      const source = cid === "owner" ? hub.owner_bedroom : privateRoom ? hub.bedrooms?.[id] : hub.public_zones?.[id];
      // The API stores display items in the living room. Keep travel inventory separate.
      const placedItems = id==="entryway" ? [...(source?.items || []),
        ...(hub.public_zones?.living_room?.items || []).filter(item=>item.category==="entryway_gift")] : undefined;
      const items = placedItems ? placedItems.concat((links.gifts || []).filter(g=>!placedItems.some(p=>p.name===g.name)))
        : (source?.items || []).filter(item=>item.category!=="entryway_gift");
      const belongs = zone => zone === id || (id === "kitchen" && zone === "dining");
      const localFurniture = Array.isArray(source?.furniture) ? source.furniture : source?.furniture?.items;
      const furniture = (localFurniture ?? inventory.filter(f=>belongs(f.zone_id)))
        .filter(f=>f.placed && Object.hasOwn(slots,f.item_id))
        .map(f=>({...f,slot:zoneSlots[id]?.[f.item_id] || slots[f.item_id],slot3D:layout.furnitureSlot(spec,f.item_id)}));
      const catalog = source?.catalog ?? source?.furniture?.catalog ?? (hub.furniture?.catalog || [])
        .filter(f=>privateRoom ? f.zone==="bedroom" : belongs(f.zone));
      if (privateRoom && cid!=="owner") spec.label = name(cid) || cid;
      rooms[id] = {...spec,cid,source,items,placedItems,furniture,
        pets:pets.filter(p=>p.is_home && p.roomId===id),
        catalog,
        art:art.filter(w=>!cid || w.character_id===cid), visible:items.slice(0,5).map(miniature),
        overflowCount:Math.max(0,items.length-5),
        door:({open:"开着",ajar:"虚掩",dnd:"勿扰",sleeping:"睡了"})[source?.door_state] || "开着"};
    }
    return {hub,home_theme:hub.home_theme || "warm_wood",wishes,target,rooms,layout,memberIds,pets,companion_vitals,guestbook,
      schema_version:hub.schema_version,revision:hub.revision,server_time:hub.server_time,
      owner_actor:actor ?? null,active_session:hub.active_session ?? null,
      scene_links:links,scene_links_rev:hub.scene_links_rev,
      mini_theater: hub.mini_theater || null,
      scene_traces: Array.isArray(hub.scene_traces) ? hub.scene_traces : [],
      weather,weatherText,phase,owner,mode:ownerState(owner),
      media:links.media || {}, light:hub.light || {}};
  }
  window.CityLifeHomeAdapter = {normalize,mergeLive,get slots(){return window.CityLifeHomeLayout.slots;}};
})();
