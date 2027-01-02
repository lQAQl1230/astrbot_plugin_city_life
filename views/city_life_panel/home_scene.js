(() => {
  "use strict";
  const layout = window.CityLifeHomeLayout;
  const jumps = {
    living_room: {tv:"客厅电视", gallery:"灵感画室"},
    "bedroom:owner": {owner_pc:"同席/在场", owner_schedule:"时间表"},
    entryway: {entryway_gifts:"生活钱包"},
    bedroom: {character:"切为当前角色", status:"今日状态", starpost:"星邮树洞"}
  };
  function node(tag, text = "", cls = "") {
    const n = document.createElement(tag);
    n.className = cls;
    n.textContent = text;
    return n;
  }
  function button(label, action) {
    const b = node("button", label);
    b.type = "button";
    b.onclick = action;
    return b;
  }
  function picker(label) {
    const select = node("select");
    select.setAttribute("aria-label", label);
    return select;
  }
  function block(label) {
    const section = node("section", "", "home-drawer-block");
    section.append(node("strong", label));
    return section;
  }
  function form(field, label, submit) {
    const f = node("form", "", "home-line");
    f.append(field, node("button", label));
    f.onsubmit = e => { e.preventDefault(); submit(field.value.trim()); };
    return f;
  }

  function petCard(pet, scene, cb) {
    const activity=pet.is_home ? pet.activity : pet.awayDetail?.activity || pet.activity;
    const card = block(pet.name + " · " + (activity || (pet.is_home ? "在家" : "在外")));
    if (pet.ongoing_task) {
      const bar = node("progress");
      bar.max = 100;
      bar.value = Number(pet.ongoing_progress) || 0;
      bar.setAttribute("aria-label", pet.ongoing_task);
      card.append(node("p", pet.ongoing_task + " · " + bar.value + "%"), bar);
    }
    const wardrobe = scene.hub.wardrobes?.members?.[pet.cid];
    if (wardrobe?.outfits?.length) {
      const select = picker(pet.name + " 今日穿搭");
      select.add(new Option("选择穿搭", ""));
      for (const outfit of wardrobe.outfits) {
        const id = outfit.outfit_id || outfit.item_id;
        if (id) select.add(new Option(outfit.name || id, id, false, id === wardrobe.ootd?.outfit_id));
      }
      select.onchange = () => { if (select.value) cb.onChangeOotd(pet.cid, select.value); };
      const row = node("label", "今日穿搭", "home-line");
      row.append(select);
      card.append(row);
    }
    return card;
  }

  function furnishings(room, scene, cb) {
    const section = block("房间家具");
    const inventory = scene.hub.furniture || {};
    const local = room.source?.furniture;
    const owned = (Array.isArray(local) ? local : local?.items) ??
      inventory.items ?? Object.values(inventory.zones || {}).flat();
    const zoneFor = item => room.cid || ["study","bathroom"].includes(room.id) ? room.id : item.zone;
    const select = picker("适配家具");
    const entries = [...room.catalog, ...room.furniture.filter(f =>
      !room.catalog.some(c => c.item_id === f.item_id))];
    for (const item of entries) {
      const zone = zoneFor(item);
      const existing = owned.find(f => (f.zone_id ?? room.id) === zone && f.item_id === item.item_id);
      const label = (item.icon || "") + " " + item.name;
      if (existing) {
        const row = node("div", label, "home-line");
        row.append(button(existing.placed ? "收纳" : "摆出",
          () => cb.onToggleFurniture(zone, item.item_id, !existing.placed)));
        section.append(row);
      } else select.add(new Option(label, item.item_id));
    }
    if (select.length) section.append(form(select, "添置", id => {
      const item = entries.find(f => f.item_id === id);
      cb.onPlaceFurniture(zoneFor(item), id, room.cid);
    }));
    return section;
  }

  function belongings(room, cb) {
    const gifts = room.id === "entryway";
    const section = block((gifts ? "旅途伴手礼" : "全部物品") + " · " + room.items.length);
    for (const item of room.items) {
      const row = node("div", item.name, "home-line");
      if (gifts && item.category!=="entryway_gift") row.append(node("small", item.note || item.status || ""));
      else row.append(button("移除", () => cb.onDeleteItem(item)));
      section.append(row);
    }
    if (gifts) {
      if (!room.items.length) section.append(node("small", "还没有带回伴手礼"));
    } else {
      const input = node("input");
      input.required = true;
      input.maxLength = 60;
      input.placeholder = "小物名称";
      input.setAttribute("aria-label", input.placeholder);
      section.append(form(input, "添加", name => {
        if (!name) return;
        cb.onAddItem({name, zone_id:room.id, scope:room.cid ? "private" : "public",
          owner_character_id:room.cid});
      }));
    }
    return section;
  }

  const phases = {auto:"自动", day:"白天", dusk:"黄昏", night:"夜景"};
  const views = {overview:"全景", living:"客厅落地窗", study:"二层书房", bathroom:"三层洗漱", owner:"主人套间", skyline:"高楼俯瞰", follow:"跟随"};
  const hotspots = {...jumps.living_room, ...jumps["bedroom:owner"], ...jumps.entryway, guestbook:"玄关留言墙", balcony:"观景露台"};
  const clamp = (n,min,max) => Math.max(min,Math.min(n,max));
  const roomName = r => r.cid && r.cid !== "owner" ? r.label + "的卧室" : r.label;

  const invitations = [
    ["living_room","🛋️ 来客厅","应主人招呼来到客厅沙发旁"],
    ["study","📚 去书房","在二层书房一起看书整理笔记"],
    ["kitchen","☕ 去餐厨","在厨餐中岛泡杯热饮歇一会儿"],
    ["balcony","🌃 去露台","在观景露台吹风看城市夜景"],
    ["bathroom","🛁 去洗漱","在三层洗漱间舒舒服服泡个澡"]
  ];
  const canInvite=p=>p?.is_home && p.door_state!=="sleeping" && p.door_state!=="dnd" && !p.busy && !p.resting;
  function statusCard(pet, scene, cb) {
    const cid = pet.cid;
    const card = petCard(pet, scene, cb);
    const head = node("div","","home-profile");
    head.append(cb.avatar?.(cid,pet.name) || node("span",pet.name[0]), card.firstChild);
    const room=scene.rooms[pet.roomId];
    const {mode,badge}=window.CityLifeHomeCompanion.classifyActivity(pet,scene);
    const location=room.floor+"F · "+roomName(room);
    const away=pet.awayDetail;
    card.prepend(head,node("small",pet.is_home ? location+(mode==="stroll" ? "" : " · "+badge)
      : (away?.status_label || "在外")+" · "+(away?.place || pet.away_place || "位置待同步")));
    if (!pet.is_home) {
      if (Number.isFinite(away?.eta_min) && away.eta_min>=0) {
        const remaining="约 "+away.eta_min+" 分钟";
        card.append(node("small",away.eta_clock ? "⏱️ 预计 "+away.eta_clock+" 左右回来（"+remaining+"）"
          : "⏱️ "+remaining+"后回来"));
      }
    }
    const v = scene.companion_vitals[cid] || {};
    const mood = ({high:"愉快",low:"低落",normal:"平稳",neutral:"平稳",calm:"平稳"})[v.mood] || v.mood;
    for (const [label,value,caption] of [
      ["饱腹度",v.fullness], ["精力",v.energy], ["心情",v.valence,mood],
      ["健康状态",null,v.health_label || (v.health_sick === false ? "良好" : null)]
    ]) {
      const row = node("div",label,"home-vital-row");
      const numeric = Number.isFinite(value);
      const track = node("span","","home-vital-bar");
      if (numeric) {
        const fill = node("i");
        fill.style.width = clamp(value,0,100) + "%";
        track.append(fill);
      } else track.classList.add("empty");
      row.append(track,node("span",[caption, numeric ? value + "%" : ""].filter(Boolean).join(" · ") || "暂未同步"));
      card.append(row);
    }
    const actions = node("div","","home-jump-bar");
    if (pet.is_home) {
      const reason=canInvite(pet) ? "" : pet.busy ? "正在忙碌，稍后再邀请" : "正在休息，暂不打扰";
      if(reason) card.append(node("small",reason));
      const invites=node("div","","home-invites");
      for (const [zone,label,activity] of invitations) {
        const here=pet.roomId===zone;
        const b=button(label,()=>cb.onInviteToZone
          ? cb.onInviteToZone(cid,zone,activity)
          : cb.onCallToLivingRoom(cid));
        b.disabled=!!reason || here || !(cb.onInviteToZone || (zone==="living_room" && cb.onCallToLivingRoom));
        b.setAttribute("aria-pressed",here);
        b.title=reason || (here ? "已经在"+roomName(room) : activity);
        invites.append(b);
      }
      card.append(invites);
    } else actions.append(button("🗺️ 去地图找她",()=>cb.onJump("map",{cid})));
    actions.append(button("语音聊两句",()=>cb.onOpenVoice(cid)),button("拍今日照",()=>cb.onTakePhoto(cid)),
      button("今日状态",()=>cb.onJump("status",{cid})),button("星邮树洞",()=>cb.onJump("starpost",{cid})));
    card.append(actions);
    return card;
  }

  // Reuse projected labels. Reserve a separate rectangle for each visible tag or bubble.
  function overlay(layer) {
    const labels = new Map();
    return ({anchors=[],overflowMarkers=[]}) => {
      const used = new Set(), boxes = [];
      const width = layer.clientWidth, height = layer.clientHeight;
      function place(key,cls,text,x,y) {
        let label = labels.get(key);
        if (!label) {
          label = {el:node("span")};
          labels.set(key,label);
          layer.append(label.el);
        }
        used.add(key);
        const {el}=label;
        if (label.text!==text || label.cls!==cls) {
          el.className=label.cls=cls;
          el.textContent=label.text=text;
          label.w=el.offsetWidth;
          label.h=el.offsetHeight;
        }
        const {w,h}=label;
        let left = clamp(x-w/2,8,width-w-8);
        let top = clamp(y-h,54,height-h-56);
        for (let i=0; i<=boxes.length; i++) {
          const other = boxes.find(b=>left<b.right && left+w>b.left && top<b.bottom && top+h>b.top);
          if (!other) break;
          if (other.top-h-4 >= 54) top = other.top-h-4;
          else if (other.right+4+w <= width-8) { left = other.right+4; top = other.top; }
          else { top = other.bottom+4; }
        }
        el.style.visibility = top<50 || top+h>height-50 ? "hidden" : "visible";
        if (el.style.visibility === "visible") {
          boxes.push({left,right:left+w,top,bottom:top+h});
          el.style.transform = "translate("+Math.round(left)+"px,"+Math.round(top)+"px)";
        }
        return top;
      }
      for (const kind of ["speech","theater"]) for (const a of anchors)
        if (a.bubble && a.bubbleKind===kind)
          place("b"+a.cid,kind==="speech"?"home-speech-bubble":"home-theater-bubble",a.bubble,a.x,a.y-32);
      const tags = anchors.map(a=>place("p"+a.cid,a.isOwner?"home-owner-tag":"home-pet-tag",a.name,a.x,a.y-3));
      for (const m of overflowMarkers) place("m"+m.room,"home-overflow-pill","+"+m.count,m.x,m.y);
      anchors.forEach((a,i)=>{
        if (a.bubble && !["speech","theater"].includes(a.bubbleKind))
          place("b"+a.cid,"home-pet-bubble",a.bubble,a.x,tags[i]-4);
      });
      for (const [key,{el}] of labels) if (!used.has(key)) { el.remove(); labels.delete(key); }
    };
  }

  let instance;
  let reqSeq=0;
  const played=new Set(), historyKey="city-life-home-theater";
  try {
    const ids=JSON.parse(sessionStorage.getItem(historyKey) || "[]");
    if (Array.isArray(ids)) ids.slice(-128).forEach(id=>played.add(id));
  } catch { /* Sandboxed frames may only support in-memory history. */ }
  function mount(host, cb) {
    destroy();
    if (!window.THREE) return cb.onFallback2d("Three.js 未加载");
    const shell = node("div","","home-dollhouse-shell");
    const stage = node("div","","home-stage-card");
    const top = node("div","","home-stage-hud-top"), bottom = node("div","","home-stage-hud-bottom");
    const summary = node("strong"), wrap = node("div","","home-canvas-wrap");
    const canvas = node("canvas","","home-canvas"), layer = node("div","","home-overlay-layer");
    const paint = overlay(layer);
    const tip = node("span","","home-hover-tip"), drawer = node("aside","","home-inspector");
    tip.hidden = true;
    canvas.setAttribute("aria-label","高楼小窝 · 拖动旋转，滚轮缩放，单击物件互动");
    const registry=window.CityLifeHomeRegistry;
    const menu=node("section","","home-object-menu");
    menu.hidden=true;
    wrap.append(canvas,layer,tip,menu);
    stage.append(wrap,top,bottom);
    shell.append(stage,drawer);
    host.replaceChildren(shell);

    const ownerKey="city-life-home-show-owner";
    let showOwner=true;
    try { showOwner=localStorage.getItem(ownerKey)!=="false"; } catch {}
    let quality = "quality";
    try { if (localStorage.getItem("city-life-home-quality")==="eco") quality="eco"; } catch {}
    let renderer, scene, payload, selected="living_room", cid, hotspot="", phase="auto";
    let cam="overview", yaw=0, zoom=1, followPoint, drag, moved=false;
    let active=false, visible=!window.IntersectionObserver, stopped=false, raf=0, last, intersection, resize;
    const events = new AbortController();
    const chats=new Map(), seen=new Set();
    const pending=new Map();
    const speaking=new Set(), pendingTheater=new Map();
    let speak=true, audio, blobUrl, audioRequest;
    try { speak=localStorage.getItem("city-life-home-speak")!=="0"; } catch {}
    function stopVoice() {
      audioRequest?.abort();
      audioRequest=null;
      if (audio) {
        audio.onended=audio.onerror=null;
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
        audio=null;
      }
      if (blobUrl) URL.revokeObjectURL(blobUrl);
      blobUrl=null;
    }
    async function playVoice(path,target) {
      if (!/^\/api\/v2\/voice\/audio\/[\w-]+$/.test(path)) return;
      stopVoice();
      const request=audioRequest=new AbortController();
      try {
        const result=await fetch(window.cityLifeV2Url(path,target),{
          signal:request.signal,cache:"no-store",
          headers:target?.serverId?{"X-CityLife-Server-Id":target.serverId}:{}
        });
        if (!result.ok) throw new Error("快聊音频加载失败");
        const blob=await result.blob();
        if (request.signal.aborted) return;
        audio=node("audio");
        audio.onended=audio.onerror=stopVoice;
        audio.src=blobUrl=URL.createObjectURL(blob);
        await audio.play();
      } catch {
        if (audioRequest===request) stopVoice();
      }
    }
    const listen = (el,type,fn,options={})=>el.addEventListener(type,fn,{...options,signal:events.signal});
    function close() {
      if (stopped) return;
      stopped=true;
      cancelAnimationFrame(raf);
      events.abort();
      abortTheater();
      stopVoice();
      chats.clear();
      intersection?.disconnect();
      resize?.disconnect();
      shell.remove();
      try { renderer?.dispose(); } catch (error) { console.warn(error); }
    }
    function fallback(reason) {
      if (stopped) return;
      close();
      cb.onFallback2d(reason?.message || String(reason));
    }
    const lost = ()=>fallback("WebGL 上下文丢失");
    try {
      renderer = window.CityLifeHomeRenderer.create(canvas,{quality,onContextLost:lost});
      if (stopped) return renderer.dispose();
      renderer.onContextLost?.(lost);
      renderer.setOwnerVisible(showOwner);
    } catch (error) { return fallback(error); }

    const pet = ()=>scene?.pets.find(p=>p.cid===cid);
    const cameras = {}, times = {};
    const floors=node("div","","home-floor-pills");
    floors.setAttribute("role","group");
    floors.setAttribute("aria-label","显示到哪一层");
    function filter(level) {
      hideMenu();
      renderer.setFloorFilter(level);
      for (const b of floors.children) b.setAttribute("aria-pressed",b.dataset.level===String(level));
    }
    function camera(smooth=false) {
      tip.hidden=true;
      let view=cam;
      if (cam==="follow") view=followPoint ? layout.followTarget(followPoint) : "overview";
      if (cam==="floor") view=layout.floorView(renderer.getFloorFilter());
      renderer.setCamera(view,yaw,zoom,smooth);
    }
    function switchView(id) {
      if (id==="follow" && !pet()?.is_home) return;
      const level=scene?.rooms[id]?.floor || (id==="owner" ? 2 : 0);
      if (id==="overview" || id==="skyline" || id==="follow") filter("all");
      else if (level>=2) filter(level);
      cam=id;
      yaw=0; zoom=1; followPoint=null;
      for (const [key,b] of Object.entries(cameras)) b.setAttribute("aria-pressed",key===cam);
      camera(!!scene && id!=="follow");
    }
    for (const level of ["all",1,2,3]) {
      const b=button(level==="all" ? "全部" : level+"F",()=>{
        filter(level);
        switchView(level==="all" ? "overview" : "floor");
      });
      b.dataset.level=level;
      b.setAttribute("aria-pressed",level==="all");
      floors.append(b);
    }
    bottom.append(floors);
    top.append(summary);
    for (const [key,label] of Object.entries(phases)) {
      times[key]=button(label,()=>{ phase=key; update(payload); });
      top.append(times[key]);
    }
    const trigger=button("🎬 小剧场",async ()=>{
      if (trigger.disabled || !scene) return;
      trigger.disabled=true;
      try { await cb.onTriggerTheater(); }
      finally { trigger.disabled=false; }
    });
    const toggleOwner=button("主人小人",()=>{
      showOwner=!showOwner;
      toggleOwner.setAttribute("aria-pressed",showOwner);
      renderer.setOwnerVisible(showOwner);
      try { localStorage.setItem(ownerKey,String(showOwner)); } catch {}
    });
    toggleOwner.setAttribute("aria-pressed",showOwner);
    top.append(toggleOwner,trigger,button("刷新",()=>cb.onRefresh()));
    const tipKey="city-life-home-tip-v511";
    let onboardTip=null;
    function dismissOnboardTip() {
      if (!onboardTip) return;
      onboardTip.remove();
      onboardTip=null;
      try { localStorage.setItem(tipKey,"1"); } catch {}
    }
    try {
      if (localStorage.getItem(tipKey)!=="1") {
        onboardTip=node("div","","home-onboard-tip");
        onboardTip.append(
          node("span","✨ 小提示：点电视/书桌/餐桌等家具可发起共处，点人物可快聊，左下切 1F/2F/3F，右上换主题"),
          button("知道了",dismissOnboardTip)
        );
        wrap.append(onboardTip);
      }
    } catch {}
    for (const [key,label] of Object.entries(views)) {
      cameras[key]=button(label,()=> {
        if (key==="study" || key==="bathroom") choose(key,"","",true);
        else switchView(key);
      });
      bottom.append(cameras[key]);
    }
    function scale(delta) { zoom=clamp(zoom+delta,.7,1.9); camera(); }
    const mode=picker("画质与帧率");
    mode.add(new Option("品质 · 30 帧","quality"));
    mode.add(new Option("省电 · 20 帧","eco"));
    mode.value=quality;
    mode.onchange=()=>{
      quality=mode.value;
      renderer.setQuality(quality);
      try { localStorage.setItem("city-life-home-quality",quality); } catch {}
    };
    bottom.append(button("−",()=>scale(-.1)),button("+",()=>scale(.1)),button("复位",()=>switchView("overview")),mode);

    const book=block("玄关便签"), notes=node("div","","home-notes");
    book.classList.add("home-guestbook");
    const input=node("input"), recipient=picker("留言对象");
    input.placeholder="留一句话…";
    input.setAttribute("aria-label","玄关便签");
    input.required=true;
    input.maxLength=200;
    const noteForm=form(input,"贴到玄关",async text=>{
      if (!text) return;
      const sent=await cb.onAddGuestbookNote(text,recipient.value);
      if (sent && input.value.trim()===text) input.value="";
    });
    noteForm.prepend(recipient);
    book.append(noteForm,notes);
    const residents=node("div","","home-jump-bar home-residents");
    const info=node("div"), timeline=block("小窝今日动态");
    const bar=node("section","","home-theater-bar"), title=node("strong");
    const speaker=node("b"), caption=node("span"), progress=node("i");
    const dismiss=button("×",abortTheater);
    dismiss.setAttribute("aria-label","关闭小剧场");
    const dialogue=node("div");
    dialogue.setAttribute("aria-live","polite");
    dialogue.setAttribute("aria-atomic","true");
    dialogue.append(speaker,caption);
    bar.append(title,dismiss,dialogue,progress);
    bar.inert=true;
    const profile=node("div"), chatSlot=node("div");
    const banner=node("section","","home-session-banner");
    banner.hidden=true;
    const themes=node("section","","home-theme");
    const choices=node("div","","home-theme-choices");
    choices.setAttribute("role","group");
    choices.setAttribute("aria-label","小窝主题");
    themes.append(node("strong","🎨 小窝主题"),choices);
    for (const [key,label] of Object.entries({
      warm_wood:"暖木经典",cream_morning:"奶油晨光",starry_retro:"星空复古"
    })) {
      const option=button(label,()=>cb.onSetTheme(key));
      option.dataset.theme=key;
      choices.append(option);
    }
    drawer.append(banner,residents,themes,bar,profile,chatSlot,info,book,timeline);
    const sessions={study:"📖 一起自习",watch:"🎬 一起看剧",supper:"🍜 一起吃宵夜",game:"🎮 陪我打游戏"};
    function syncBanner() {
      const session=scene.active_session;
      banner.hidden=!session;
      if(!session) return banner.replaceChildren();
      const names=session.participants.map(id=>id==="owner"?"主人":scene.pets.find(p=>p.cid===id)?.name || id);
      const minutes=Math.max(0,Math.ceil((Date.parse(session.expires_at)-(Date.parse(scene.server_time)||Date.now()))/60000));
      const label=sessions[session.session_type] || "共处";
      banner.replaceChildren(node("strong",label.replace(" "," 正在")+" · "+names.join("、")),
        node("small","剩余 "+minutes+" 分钟"),button("结束共处",()=>cb.onEndSession(session.id)));
    }

    let show=null;
    function abortTheater() {
      if (!show) return;
      show=null;
      renderer.clearTheaterCue();
      bar.inert=true;
      bar.classList.remove("is-playing");
    }
    function cueLine() {
      const line=show.lines[show.index];
      show.duration=line.ms || 3200;
      speaker.textContent=line.name || scene.pets.find(p=>p.cid===line.cid)?.name || "小窝";
      caption.textContent=line.text;
      show.awaitingActor=renderer.setTheaterCue(line.cid,line.text,show.homecoming ? "happy" : line.pose || "",
        (show.duration-show.elapsed)/1000)===false;
    }
    function playTheater(theater,force=false) {
      if (stopped || !scene || !theater?.id || !Array.isArray(theater.lines) || !theater.lines.length) return;
      const expires=Date.parse(theater.expires_at);
      const key=(scene.target?.serverId || "")+":"+theater.id;
      if (played.has(key) || !Number.isFinite(expires) || Date.now()>expires) return;
      if (theater.session_id && theater.session_id!==scene.active_session?.id) return;
      if (!theater.lines.every(l=>typeof l?.cid==="string" && l.text && Number.isFinite(l.ms || 3200) && (l.ms || 3200)>0)) return;
      // Polls may repeat the same scene. Record playback only once it actually starts.
      if (!force && (pending.size || speaking.size || pendingTheater.size)) {
        pendingTheater.set(key,theater);
        return;
      }
      pendingTheater.delete(key);
      played.add(key);
      if (played.size>128) played.delete(played.values().next().value);
      try { sessionStorage.setItem(historyKey,JSON.stringify([...played])); } catch {}
      abortTheater();
      show={homecoming:theater.trigger==="owner_homecoming",sessionId:theater.session_id,lines:theater.lines,index:0,elapsed:0,expires};
      title.textContent=theater.title || "小剧场";
      progress.style.transform="scaleX(0)";
      bar.inert=false;
      bar.classList.add("is-playing");
      cueLine();
    }
    function tickTheater(dt) {
      if (!show && !pending.size && !speaking.size && pendingTheater.size) {
        const [key,next]=pendingTheater.entries().next().value;
        pendingTheater.delete(key);
        playTheater(next,true);
      }
      if (!show) return;
      if (Date.now()>show.expires) return abortTheater();
      show.elapsed+=dt*1000;
      while (show.elapsed>=show.duration) {
        show.elapsed-=show.duration;
        if (++show.index>=show.lines.length) return abortTheater();
        renderer.clearTheaterCue();
        cueLine();
      }
      progress.style.transform="scaleX("+((show.index+show.elapsed/show.duration)/show.lines.length)+")";
    }

    function getViewSnapshot() {
      return {floor:renderer.getFloorFilter(),viewKey:cam,selectedRoom:selected,selectedCid:cid};
    }
    function restoreViewSnapshot(snap) {
      if (!scene || !snap || stopped) return;
      cid=scene.pets.some(p=>p.cid===snap.selectedCid) ? snap.selectedCid : "";
      selected=scene.rooms[snap.selectedRoom] ? snap.selectedRoom : "living_room";
      hotspot="";
      const key=snap.viewKey;
      const valid=key==="floor" || Object.hasOwn(views,key) || Object.hasOwn(scene.rooms,key);
      const level=[1,2,3].includes(snap.floor) ? snap.floor : "all";
      filter(level);
      switchView(valid && (key!=="follow" || pet()?.is_home) && (key!=="floor" || level!=="all") ? key : "overview");
      if (renderer.getFloorFilter()!==level) filter(level);
      renderer.selectRoom(selected);
      inspect(true);
    }
    function choose(room,id="",kind="",focus=false) {
      if (!scene.rooms[room]) return;
      hideMenu();
      selected=room; cid=id; hotspot=kind;
      renderer.selectRoom(room);
      if (cam==="follow" && pet()?.is_home) {
        if (!followPoint) switchView("follow");
      } else if (focus || cam==="follow") switchView(room);
      inspect(true);
    }
    function quickChat(p) {
      const id=p.cid;
      if (!chats.has(id)) {
        const box=node("div"), field=node("input"), reply=node("div","","home-chat-reply");
        const turns=[], log=node("div","","home-chat-history");
        log.hidden=true;
        log.setAttribute("role","log");
        log.setAttribute("aria-label","最近的快聊");
        field.maxLength=240;
        field.required=true;
        reply.hidden=true;
        reply.setAttribute("role","status");
        const toggle=button("",()=>{
          speak=!speak;
          if (!speak) stopVoice();
          try { localStorage.setItem("city-life-home-speak",speak?"1":"0"); } catch {}
          for (const chat of chats.values()) chat.syncVoice();
        });
        function syncVoice() {
          toggle.textContent=speak?"🔊":"🔇";
          toggle.title=speak?"关闭语音播报":"开启语音播报";
          toggle.setAttribute("aria-label","语音播报");
          toggle.setAttribute("aria-pressed",speak);
        }
        syncVoice();
        const chat=form(field,"发送",async text=>{
          if (!text || send.disabled) return;
          const target=scene.target, requested=speak;
          const requestId="qc-"+(++reqSeq);
          pending.set(id,requestId);
          const latest=()=>!stopped && target===scene.target && pending.get(id)===requestId;
          abortTheater();
          send.disabled=toggle.disabled=field.readOnly=true;
          send.textContent="…";
          stopVoice();
          try {
            const history=turns.slice(-2).flatMap(({ownerText,replyText})=>
              [{role:"owner",text:ownerText},{role:"pet",text:replyText}]);
            const res=await cb.onQuickChat(id,text,requested,requestId,history);
            if (!latest() || res?.request_id!==requestId) return;
            if (!res?.reply) throw new Error("暂时没收到回复，请重试");
            field.value="";
            reply.hidden=true;
            turns.push({ownerText:text,replyText:res.reply});
            if (turns.length>3) {
              turns.shift();
              log.firstChild.remove();
            }
            const turn=node("div");
            turn.append(node("div",text,"home-chat-owner"),node("div",res.reply));
            log.append(turn);
            log.hidden=false;
            log.scrollTop=log.scrollHeight;
            if (renderer.showSpeechBubble(id,res.bubble_text || res.reply,7.5,3,()=>speaking.delete(id)))
              speaking.add(id);
            if (requested && speak && !res.voice_played && !res.voice_queued && res.audio_url)
              playVoice(res.audio_url,target);
          } catch(error) {
            if (!latest()) return;
            reply.hidden=false;
            reply.textContent=reply.title=error.message || "发送失败，请重试";
          } finally {
            if (latest()) pending.delete(id);
            send.disabled=toggle.disabled=field.readOnly=false;
            send.textContent="发送";
          }
        });
        const send=chat.lastChild;
        chat.className="home-quick-chat";
        chat.insertBefore(toggle,send);
        box.append(chat,log,reply);
        chats.set(id,{box,field,syncVoice});
      }
      const {box,field}=chats.get(id);
      field.placeholder="跟"+p.name+"聊两句…";
      field.setAttribute("aria-label",field.placeholder);
      return box;
    }
    listen(info,"input",e=>{ if (e.target.form) e.target.form.dataset.edited="1"; });
    function inspect(reset=false,poll=false) {
      const room=scene.rooms[selected], current=pet();
      const scroll=reset ? 0 : drawer.scrollTop;
      residents.replaceChildren();
      for (const p of scene.pets) {
        const b=button(p.name,()=>choose(p.is_home?p.roomId:"bedroom:"+p.cid,p.cid,"",true));
        b.className=p.is_home?"in-home":"away";
        b.title=p.is_home?"在家":"在外";
        b.setAttribute("aria-pressed",p.cid===cid);
        residents.append(b);
      }
      const ownerButton=button("主人套间",()=>choose("bedroom:owner","","",true));
      ownerButton.setAttribute("aria-pressed",selected==="bedroom:owner" && !cid);
      residents.append(ownerButton);
      cameras.follow.disabled=!current?.is_home;
      if (!poll || !profile.matches(":focus-within"))
        profile.replaceChildren(...(current ? [statusCard(current,scene,cb)] : []));
      const chat=current && cb.onQuickChat && quickChat(current);
      if (chatSlot.firstChild!==(chat || null)) {
        chatSlot.replaceChildren(...(chat ? [chat] : []));
        const log=chat?.querySelector(".home-chat-history");
        if (log) log.scrollTop=log.scrollHeight;
      }
      for (const option of choices.children)
        option.setAttribute("aria-pressed",option.dataset.theme===scene.home_theme);
      // A draft belongs to the original room even if the selected pet moves.
      if (poll && info.querySelector("form:focus-within,form[data-edited]")) return;
      info.replaceChildren();
      const title=node("h3",roomName(room),"home-line");
      title.append(node("small",room.cid==="owner" ? (scene.owner.is_home?"在家":"在外") :
        room.cid ? "门 · "+room.door : room.pets.length+" 位伙伴"));
      info.append(title);
      const nav=node("div","","home-jump-bar");
      for (const [kind,label] of Object.entries(jumps[selected] || (room.cid ? jumps.bedroom : {}))) {
        const b=button(label,()=>cb.onJump(kind,{room:room.id,cid:room.cid}));
        if (kind===hotspot) b.classList.add("is-highlighted");
        nav.append(b);
      }
      if (nav.childElementCount) info.append(nav);
      if (room.cid==="owner") {
        const {activity,mood,presence_live:live}=scene.owner;
        const owner=block([activity || "暂无活动",mood].filter(Boolean).join(" · "));
        owner.append(node("p",live && live.active!==false ?
          "同席 · "+(live.label || live.activity || live.category || live.app_id || "在线") : "同席未连接"));
        const shortcuts=node("div","","home-session-grid");
        for(const [type,label] of Object.entries(sessions)) {
          const start=button(label,()=>cb.onStartSession(type));
          start.disabled=scene.active_session?.session_type===type || !scene.pets.some(canInvite);
          if(!scene.pets.some(canInvite)) start.title="暂无空闲的在家伙伴";
          shortcuts.append(start);
        }
        const game=scene.scene_links.real_game;
        if(game?.active) {
          const badge=button("🎮 正在玩 · "+(game.title || "真实游戏")+" ↗",()=>cb.onJump("real_game"));
          badge.className="is-highlighted";
          owner.append(badge);
        }
        owner.append(shortcuts,themes);
        info.append(owner);
      } else if (themes.parentNode!==drawer) residents.after(themes);
      if (room.catalog.length || room.furniture.length) info.append(furnishings(room,scene,cb));
      info.append(belongings(room,cb));
      drawer.scrollTop=scroll;
    }
    function update(data) {
      if (stopped) return;
      try {
        const first=!scene;
        const poll=payload===data;
        payload=data;
        if (scene && scene.target!==data.target) {
          abortTheater();
          hideMenu();
          pending.clear();
          speaking.clear();
          pendingTheater.clear();
          seen.clear();
          chats.clear();
          stopVoice();
        }
        const oldSession=scene?.active_session?.id;
        scene=window.CityLifeHomeAdapter.normalize({...data,phase});
        if (cid===undefined || (cid && !pet()))
          cid=(scene.pets.find(p=>p.is_home) || scene.pets[0])?.cid || "";
        const current=pet();
        if (current) selected=current.is_home ? current.roomId : "bedroom:"+cid;
        if (!scene.rooms[selected]) selected="living_room";
        if(oldSession!==scene.active_session?.id) {
          hideMenu();
          if(show?.sessionId) abortTheater();
        }
        syncBanner();
        renderer.setModel(scene);
        playTheater(scene.mini_theater);
        renderer.selectRoom(selected);
        if (first || (cam==="follow" && !current?.is_home) || (cam!=="floor" && !views[cam] && !scene.rooms[cam])) switchView("overview");
        else if (scene.rooms[cam]) camera();
        const light=!scene.light.is_on?"已熄灯":scene.light.waiting_for?.length?"留灯等人":"暖灯亮着";
        summary.textContent=light+" · "+scene.pets.filter(p=>p.is_home).length+" 位在家 · "+scene.weatherText+" / "+phases[scene.phase];
        for (const [key,b] of Object.entries(times)) b.setAttribute("aria-pressed",key===phase);
        inspect(false,poll);
        if (!poll || document.activeElement!==recipient) {
          const target=recipient.value;
          recipient.replaceChildren(new Option("大家",""));
          for (const p of scene.pets) recipient.add(new Option(p.name,p.cid));
          if (scene.memberIds.includes(target)) recipient.value=target;
        }
        if (!poll || !notes.matches(":focus-within")) {
          notes.replaceChildren();
          const seenKey="city-life-home-read-"+(scene.target?.serverId || "local");
          try {
            const ids=JSON.parse(localStorage.getItem(seenKey) || "[]");
            if (Array.isArray(ids)) ids.forEach(id=>seen.add(id));
          } catch {}
          for (const note of scene.guestbook.slice(-8).reverse()) {
            const to=scene.pets.find(p=>p.cid===note.target_cid)?.name || note.target_cid || "大家";
            const line=node("article","","home-note-card");
            line.append(node("small","给 "+to),node("div",note.text));
            for (const r of note.replies) {
              const name=r.name || scene.pets.find(p=>p.cid===r.character_id)?.name || r.character_id;
              const row=node("div","","home-note-reply");
              if (r.id && !seen.has(r.id)) {
                const dot=node("i","","home-unread-dot");
                row.append(dot);
                row.tabIndex=0;
                row.setAttribute("role","button");
                row.title="新回信，点击标为已读";
                row.onclick=()=>{
                  dot.remove();
                  seen.add(r.id);
                  try { localStorage.setItem(seenKey,JSON.stringify([...seen].slice(-500))); } catch {}
                  row.removeAttribute("role");
                  row.removeAttribute("tabindex");
                  row.removeAttribute("title");
                  row.onclick=row.onkeydown=null;
                };
                row.onkeydown=e=>{
                  if (e.key==="Enter" || e.key===" ") { e.preventDefault(); row.click(); }
                };
              }
              row.append(node("b",name+"　"),r.text);
              line.append(row);
            }
            notes.append(line);
          }
        }
        timeline.replaceChildren(node("strong","小窝今日动态"));
        for (const event of (scene.hub.timeline || []).slice(0,5))
          timeline.append(node("p",(event.occurred_at || "").slice(11,16)+"　"+event.summary));
        if (!scene.hub.timeline?.length) timeline.append(node("small","还没有留下足迹"));
        sync();
      } catch (error) { fallback(error); }
    }

    function canDraw() {
      return !stopped && active && visible && scene && !document.hidden && canvas.isConnected &&
        canvas.clientWidth && canvas.clientHeight && !canvas.closest("[hidden]");
    }
    function sync() {
      if (!canDraw()) {
        cancelAnimationFrame(raf);
        raf=0; last=undefined;
        drag=null; tip.hidden=true; hideMenu();
      } else if (!raf) raf=requestAnimationFrame(frame);
    }
    function frame(now) {
      raf=0;
      if (!canDraw()) return;
      try {
        const interval=1000/(quality==="eco"?20:30);
        const elapsed=last===undefined ? interval : now-last;
        if (elapsed>=interval-.5) {
          last=now-Math.min(interval,elapsed-interval);
          const dt=Math.min(.25,Math.max(interval,elapsed)/1000);
          tickTheater(dt);
          const result=renderer.render(dt);
          // Actors are created during the first render after a hub update.
          if (show?.awaitingActor) cueLine();
          paint(result);
          if (cam==="follow") {
            const pos=result.anchors.find(a=>a.cid===cid)?.position;
            if (pos) {
              if (!followPoint) followPoint={...pos};
              for (const axis of ["x","y","z"]) followPoint[axis]+=(pos[axis]-followPoint[axis])*(1-Math.exp(-6*dt));
              camera();
            } else if (followPoint) {
              followPoint=null;
              camera();
            }
          }
        }
        sync();
      } catch (error) { fallback(error); }
    }

    const hit=e=>scene && renderer.pick(e.offsetX,e.offsetY);
    function hideMenu() {
      if(menu.hidden) return;
      menu.hidden=true;
      menu.replaceChildren();
    }
    const handlers={
      "session.start":a=>cb.onStartSession(a.session_type,a.participants),
      "session.end":a=>{if(a.session_id && a.session_id===scene.active_session?.id) return cb.onEndSession(a.session_id);},
      jump:(a,ctx)=>cb.onJump(a.target,{...ctx,homeSnapshot:getViewSnapshot()}),
      place_gift:a=>{
        if (!cb.onAddItem) { summary.textContent="当前无法摆放伴手礼"; return; }
        if (a.gift?.name) return cb.onAddItem("entryway",a.gift.name);
      },
      invite:(a,ctx)=>cb.onInviteToZone(ctx.cid,a.zone_id,a.activity),
      focus:a=>{filter(a.floor);choose(a.zone_id,"","",true);},
      guestbook:()=>{book.scrollIntoView({block:"nearest"});input.focus();}
    };
    for(const [id,handler] of Object.entries(handlers))
      events.signal.addEventListener("abort",registry.registerAction(id,handler),{once:true});
    listen(document,"keydown",e=>{if(e.key==="Escape") hideMenu();});
    function openMenu(def,e,preferred) {
      const guest=canInvite(preferred) ? preferred : scene.pets.find(canInvite);
      const ctx={room:def.zone,cid:guest?.cid,trpg:scene.scene_links.trpg};
      menu.replaceChildren(node("strong",def.title),node("small",def.subtitle));
      for(const action of def.actions.slice(0,5)) {
        const invite=action.id==="invite";
        const label=invite && guest ? action.label.replace("伙伴",guest.name) : action.label;
        const b=button(label,()=>{
          hideMenu();
          registry.execute(action,ctx);
        });
        b.disabled=(invite || action.id==="session.start") && !guest;
        if(b.disabled) b.title="暂无空闲的在家伙伴";
        menu.append(b);
      }
      tip.hidden=true;
      menu.hidden=false;
      const min=top.offsetTop+top.offsetHeight+6,max=bottom.offsetTop-6;
      menu.style.maxHeight=Math.max(0,max-min)+"px";
      menu.style.left=clamp(e.offsetX+10,8,wrap.clientWidth-menu.offsetWidth-8)+"px";
      menu.style.top=clamp(e.offsetY-22,min,max-menu.offsetHeight)+"px";
    }
    listen(canvas,"wheel",e=>{e.preventDefault();scale(-Math.sign(e.deltaY)*.1);},{passive:false});
    listen(canvas,"pointerdown",e=>{
      if (drag || e.button!==0) return;
      hideMenu();
      canvas.setPointerCapture(e.pointerId);
      drag={id:e.pointerId,x:e.clientX,y:e.clientY,yaw};
      moved=false;
      tip.hidden=true;
    });
    listen(canvas,"pointermove",e=>{
      if (drag) {
        if (e.pointerId!==drag.id) return;
        const dx=e.clientX-drag.x;
        if (Math.hypot(dx,e.clientY-drag.y)>4) moved=true;
        if (moved) { yaw=clamp(drag.yaw+dx*.15,-25,25); camera(); }
        return;
      }
      if(!menu.hidden) return;
      const h=hit(e);
      tip.hidden=!h;
      if (!h) return;
      tip.textContent=registry.getObject(h.type)?.title || (h.type==="owner" && "主人") || hotspots[h.type] || h.item?.name || scene.pets.find(p=>p.cid===h.cid)?.name || scene.rooms[h.room]?.label;
      tip.style.left=clamp(e.offsetX+12,0,canvas.clientWidth-tip.offsetWidth)+"px";
      tip.style.top=Math.max(0,e.offsetY-36)+"px";
    });
    listen(canvas,"pointerleave",()=>{tip.hidden=true;});
    for (const type of ["pointerup","pointercancel","lostpointercapture"])
      listen(canvas,type,e=>{if (drag?.id===e.pointerId) drag=null;});
    listen(canvas,"click",e=>{
      hideMenu();
      const h=!moved && hit(e);
      if(!h) return;
      dismissOnboardTip();
      const def=registry.getMenu(h.type,scene);
      const preferred=pet();
      if(h.type==="pet") {
        const clicked=scene.pets.find(p=>p.cid===h.cid);
        const bathing=clicked && (clicked.pose_hint==="bath" || (clicked.roomId==="bathroom" && /泡澡|洗澡|沐浴/.test(clicked.activity || "")));
        const sleeping=clicked && (clicked.door_state==="sleeping" || clicked.pose_hint==="sleep");
        const dnd=clicked && clicked.door_state==="dnd";
        if (sleeping || dnd || bathing) {
          tip.textContent=sleeping ? "💤 "+clicked.name+" 正在熟睡中，先不打扰她～"
            : bathing ? "🫧 "+clicked.name+" 正在泡澡放松，稍等一下～"
            : "🌙 "+clicked.name+" 正在安静休息，晚点再聊～";
          tip.hidden=false;
          tip.style.left=clamp(e.offsetX+12,8,canvas.clientWidth-tip.offsetWidth-8)+"px";
          tip.style.top=Math.max(54,e.offsetY-38)+"px";
        } else {
          renderer.triggerHop(h.cid);
        }
      }
      if(h.type==="owner") renderer.triggerOwnerWave();
      choose(def?.zone || h.room,h.cid,h.type);
      if(def) { renderer.pulseObject?.(h.type); openMenu(def,e,preferred); }
    });
    listen(document,"visibilitychange",sync);
    if (window.IntersectionObserver) {
      intersection=new IntersectionObserver(entries=>{visible=entries[entries.length-1].isIntersecting;sync();});
      intersection.observe(canvas);
    }
    function resizeStage() {
      if (stopped) return;
      try {
        if (canvas.clientWidth && canvas.clientHeight) renderer.resize(canvas.clientWidth,canvas.clientHeight);
        sync();
      } catch (error) { fallback(error); }
    }
    if (window.ResizeObserver) {
      resize=new ResizeObserver(resizeStage);
      resize.observe(canvas);
    } else listen(window,"resize",resizeStage);
    instance={host,shell,update,getViewSnapshot,restoreViewSnapshot,playTheater,ownerWave:()=>renderer.triggerOwnerWave(),setActive(value){active=value;sync();},destroy:close};
  }
  function destroy() { instance?.destroy(); instance=null; }
  window.CityLifeHomeScene={
    mount,destroy,
    getViewSnapshot:()=>instance?.getViewSnapshot(),
    restoreViewSnapshot:snap=>instance?.restoreViewSnapshot(snap),
    ownerWave:()=>instance?.ownerWave(),
    playTheater:(theater,force)=>instance?.playTheater(theater,force),
    update:payload=>instance?.update(payload),
    setActive:value=>instance?.setActive(value),
    isMounted:host=>!!instance && instance.host===host && instance.shell.parentNode===host
  };
})();
