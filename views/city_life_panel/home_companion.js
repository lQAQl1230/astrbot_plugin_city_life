(() => {
  "use strict";

  function pose(mode,anchorKey,badge,yOffset=0,bobAmp=.012,bobSpeed=2,lean=0) {
    return {mode,anchorKey,badge,yOffset,bobAmp,bobSpeed,lean};
  }

  function classifyActivity(pet,sceneModel={}) {
    const zone=pet.roomId || pet.zone_id || "";
    const bedroom=zone.startsWith("bedroom:");
    const media=sceneModel.media || {};
    const sleep=()=>pose("sleep","bed","Zzz",.78,0,.85);
    const hint=pet.pose_hint;
    if (hint && hint!=="idle") {
      const kitchen=zone==="kitchen" || zone==="dining";
      switch (hint) {
        case "sleep": return sleep();
        case "bath": return pose("bath",zone==="bathroom"?"tub":null,"🫧 泡澡中",zone==="bathroom"?.86:0,.012,1.5);
        case "wash": return pose("wash",zone==="bathroom"?"vanity":null,"🪥 洗漱中",0,.026,5,-.045);
        case "cook": return pose("cook",kitchen?"stove":null,"🍲 料理中",0,.035,4.4,-.04);
        case "study": {
          const desk=bedroom || zone==="study";
          return pose("study",desk?"desk":zone==="living_room"?"sofa":null,"📖 专注阅读",
            desk?.55:zone==="living_room"?.64:0,.01,1.7,-.07);
        }
        case "sit":
          if (kitchen) {
            const island=pet.zone_id!=="dining" && sceneModel.active_session?.session_type==="supper";
            return pose("sit",island?"island":"dining","🍽️ 餐厨小坐",island?.76:.46);
          }
          if (bedroom) return pose("sit","rug","🧸 坐着休息",.18);
          if (zone==="living_room") return pose("sit","sofa","🛋️ 沙发小憩",.64);
          if (zone==="study") return pose("sit","nook","📚 书房小坐",.55);
          if (zone==="balcony") return pose("sit","lounger","🌃 露台小憩",.61);
          return pose("sit",null,"坐着休息");
        case "happy": return zone==="bedroom:owner" ? pose("happy","rug","🎮 围观加油",.18)
          : pose("happy",null,"✨ 开心中",0,.025,3);
        default: return pose("stroll",null,"悠闲地歇一会儿…");
      }
    }
    if (pet.door_state==="sleeping" || (pet.resting && !pet.door_state)) return sleep();

    // An ongoing task can outlive its schedule block. Prefer a matching live activity.
    for (const raw of [pet.activity,pet.ongoing_task]) {
      if (!raw) continue;
      const text=String(raw).replace(/\s/g,"").toLowerCase();
      if (bedroom) {
        if (/睡觉|午休|午睡|入睡|睡眠|补觉/.test(text)) return sleep();
        if (zone==="bedroom:owner" && /围观|打游戏|电脑|陪玩/.test(text))
          return pose("sit","rug","🎮 围观加油",.18,.016,2.2,0);
        if (/代码|补丁|手作|竹编|画画|日记|书桌/.test(text))
          return pose("work","desk","✨ 忙小事中",.55,.013,2.6,-.06);
        if (/雨|雪|窗|夜景|观星|绿植|浇花|风|发呆/.test(text))
          return pose("admire_view","window","🌃 看城市夜景",0,.012,1.2,.06);
      }
      if ((zone==="study" || bedroom) && /书房|书库|书架|书吧|阅读|看书|读书|查资料|写稿|自习|整理笔记|画册|备考|学习|翻书/.test(text)) {
        const key=bedroom ? "desk" : /书架|找书|翻书/.test(text) ? "bookshelf" :
          /书吧|单椅|画册/.test(text) ? "nook" : "desk";
        return pose("study",key,"📖 专注阅读",key==="bookshelf" ? 0 : .55,.01,1.7,-.07);
      }
      if (zone==="bathroom") {
        if (/泡个?澡|洗澡|沐浴/.test(text)) return pose("bath","tub","🫧 泡澡中",.86,.012,1.5);
        if (/洗漱|刷牙|洗脸|护肤|吹头发|敷面膜/.test(text))
          return pose("wash","vanity","🪥 洗漱中",0,.026,5,-.045);
        if (/洗衣/.test(text)) return pose("laundry","washer","🧺 整理衣物",0,.024,3,-.08);
      }
      if (zone==="kitchen" || zone==="dining") {
        if (/做饭|煮面|热汤|烘焙|温牛奶|下厨|炒菜|翻炒/.test(text))
          return pose("cook","stove","🍲 料理中",0,.035,4.4,-.04);
        if (/热饮|吃|早餐|晚餐|宵夜|茶|咖啡|点心|牛奶|用餐/.test(text)) {
          const island=/中岛|热饮|茶|咖啡|点心|牛奶/.test(text);
          return pose("eat",island?"island":"dining","☕ 享用餐点",island?.76:.46,.016,2.4,.04);
        }
      }
      if (zone==="living_room") {
        if (/电视|电影|追剧|看剧|视频|b站|游戏|投屏/.test(text))
          return pose("watch_tv","sofa","🎬 追剧看片",.64,.015,1.6,.09);
        if (/听歌|唱片|听音乐/.test(text))
          return pose("listen_music","sofa","🎵 听歌放松",.64,.025,3.5,-.08);
        if (/沙发/.test(text)) return pose("sit","sofa","🛋️ 沙发小憩",.64,.015,1.3,.06);
      }
      if (zone==="balcony") {
        if (/晾衣|晒衣|洗衣/.test(text)) return pose("laundry","drying","🧺 整理衣物",0,.024,3,.06);
        if (/绿植|浇花/.test(text)) return pose("admire_view","plants","🪴 照料绿植",0,.022,2.2,-.12);
        if (/吊篮|躺椅|发呆|晒/.test(text)) return pose("admire_view","lounger","🌃 看城市夜景",.61,.012,1.1,.22);
        if (/雨|雪|窗|夜景|观星|风/.test(text)) return pose("admire_view","railing","🌃 看城市夜景",0,.012,1.2,.06);
      }
      if (zone==="entryway" && /玄关|回家|便签/.test(text))
        return pose("guestbook","guestbook","📝 写便签",0,.016,2,-.06);
    }
    if (zone==="living_room" && (media.tv_active || media.music_active))
      return media.tv_active ? pose("watch_tv","sofa","🎬 追剧看片",.64,.015,1.6,.09)
        : pose("listen_music","sofa","🎵 听歌放松",.64,.025,3.5,-.08);
    if (zone==="study" && media.reading_active) return pose("study","desk","📖 专注阅读",.55,.01,1.7,-.07);
    return pose("stroll",null,String(pet.activity || pet.ongoing_task || "悠闲地歇一会儿…").slice(0,24));
  }

  function painted(T,w,h,paint) {
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    paint(canvas.getContext("2d"));
    const texture = new T.CanvasTexture(canvas);
    texture.encoding = T.sRGBEncoding;
    return texture;
  }

  function silhouette(T,name) {
    return painted(T,256,384,c=>{
      const gradient = c.createLinearGradient(0,0,220,384);
      gradient.addColorStop(0,"#ffe4bc");
      gradient.addColorStop(.45,"#cd98a6");
      gradient.addColorStop(1,"#514d83");
      c.shadowColor = "#ffdbaf";
      c.shadowBlur = 16;
      c.fillStyle = gradient;
      c.beginPath();
      c.arc(128,105,78,0,2*Math.PI);
      c.fill();
      c.beginPath();
      c.moveTo(24,344);
      c.bezierCurveTo(24,96,232,96,232,344);
      c.quadraticCurveTo(232,378,198,378);
      c.lineTo(58,378);
      c.quadraticCurveTo(24,378,24,344);
      c.fill();
      c.fillStyle = "#fff9ed";
      c.textAlign = "center";
      c.textBaseline = "middle";
      c.font = "bold 80px sans-serif";
      c.fillText(Array.from(name)[0] || "✦",128,109);
    });
  }

  const poseKeys={walking:"walk",happy:"happy",sleep:"sleep",bath:"bath",wash:"wash",
    cook:"cook",study:"study",work:"study",sit:"sit",eat:"sit",watch_tv:"sit",listen_music:"sit"};

  const physicalFloor=y=>Math.min(3,Math.max(1,Math.floor((y+.35)/4)+1));
  const calibration={
    idle:{size:1.82,footOffset:0,depthOffset:0},
    bath:{size:1.46,footOffset:0,depthOffset:0},
    wash:{size:1.78,footOffset:.015,depthOffset:.025},
    cook:{size:1.8,footOffset:.01,depthOffset:.035},
    study:{size:1.47,footOffset:-.025,depthOffset:.04},
    sit:{size:1.48,footOffset:-.02,depthOffset:0}
  };

  async function readManifest() {
    try {
      const response=await fetch("poses/manifest.json");
      if (response.ok) return (await response.json()).companions || {};
    } catch {
      // Some sandbox hosts only allow the original portrait images.
    }
    return {};
  }

  // One controller per Three scene. dt is in seconds, supplied by the panel frame loop.
  function create(scene,T=window.THREE) {
    const actors = new Map();
    const loader = new T.TextureLoader();
    const camRight = new T.Vector3();
    const movement = new T.Vector3();
    let manifest={}, manifestReady=false;
    readManifest().then(data=>{
      if (disposed) return;
      manifest=data;
      manifestReady=true;
    });
    const plane = new T.PlaneGeometry(1,1);
    const shade = painted(T,128,128,c=>{
      const g = c.createRadialGradient(64,64,0,64,64,64);
      g.addColorStop(0,"rgba(31,19,39,.68)");
      g.addColorStop(1,"rgba(31,19,39,0)");
      c.fillStyle = g;
      c.fillRect(0,0,128,128);
    });
    const shadowMaterial = new T.MeshBasicMaterial({map:shade,transparent:true,depthWrite:false});
    const target = new T.Vector3();
    let disposed = false;
    const pause = ()=>12+13*Math.random();

    function loadTexture(a,key,url,frames=1) {
      // Reserve the key through loading and failure, so a missing file never retries per frame.
      if (a.requested.has(key)) return;
      a.requested.add(key);
      loader.load(url,texture=>{
        if (actors.get(a.cid)!==a) {
          texture.dispose();
          return;
        }
        texture.encoding=T.sRGBEncoding;
        if (frames>1) {
          texture.wrapS=T.RepeatWrapping;
          texture.wrapT=T.ClampToEdgeWrapping;
          texture.generateMipmaps=false;
          texture.minFilter=T.LinearFilter;
        }
        const previous=a.textures.get(key);
        a.textures.set(key,texture);
        if (previous) {
          if (a.card.material.map===previous) a.card.material.map=texture;
          previous.dispose();
        }
      },undefined,()=>{
        if (key==="sleep") a.sleepFailed=true;
      }); // Keep idle or the painted fallback.
    }

    function applyPose(a,key) {
      const spec=manifest[a.cid]?.[key];
      const frames=Number.isInteger(spec?.frames) && spec.frames>1 ? spec.frames : 1;
      if (spec?.file===key+".png")
        loadTexture(a,key,"poses/"+encodeURIComponent(a.cid)+"/"+spec.file,frames);
      const texture=a.textures.get(key) || a.textures.get("idle");
      a.card.material.map=texture;
      const count=texture===a.textures.get("idle") ? 1 : frames;
      if (count>1) {
        const frame=Math.floor(a.walkTime*(spec.fps || 4.2))%count;
        const left=a.facing<0;
        texture.repeat.x=(left ? -1 : 1)/count;
        texture.offset.x=(frame+(left ? 1 : 0))/count;
      }
      return texture.image.width/(texture.image.height*count);
    }

    function spawn(pet,room) {
      const {cid,name,resting} = pet;
      const group = new T.Group();
      const shadow = new T.Mesh(plane,shadowMaterial);
      shadow.rotation.x = -Math.PI/2;
      shadow.position.y = .045;
      shadow.scale.set(1.22,.64,1);
      const material = new T.MeshBasicMaterial({
        map:silhouette(T,name),alphaTest:.35,transparent:true,side:T.DoubleSide,
        depthWrite:false,toneMapped:false
      });
      const card = new T.Mesh(plane,material);
      card.userData.cid = cid;
      group.add(shadow,card);
      scene.add(group);
      const actor = {cid,name,group,card,shadow,roomId:room.id,anchor:null,queue:[],
        wait:pause(),clock:0,hop:0,bubble:0,walkTime:0,facing:1,resting,scale:room.scale,
        textures:new Map([["idle",material.map]]),requested:new Set()};
      actors.set(cid,actor);
      loadTexture(actor,"idle","pet_"+encodeURIComponent(cid)+".png");
      return actor;
    }

    function addQuilt(actor) {
      // Card-local coordinates let the cover follow breathing and mattress tilt.
      const outline=new T.Shape();
      outline.moveTo(-.47,-.5);
      outline.lineTo(.47,-.5);
      outline.quadraticCurveTo(.58,-.5,.58,-.39);
      outline.lineTo(.58,-.04);
      outline.quadraticCurveTo(.58,.06,.47,.06);
      outline.lineTo(-.47,.06);
      outline.quadraticCurveTo(-.58,.06,-.58,-.04);
      outline.lineTo(-.58,-.39);
      outline.quadraticCurveTo(-.58,-.5,-.47,-.5);
      const quilt=new T.Mesh(new T.ShapeGeometry(outline,3),
        new T.MeshBasicMaterial({color:0xf1bc91,transparent:true,depthWrite:false,toneMapped:false}));
      quilt.position.z=.018;
      quilt.renderOrder=actor.card.renderOrder+1;
      actor.card.add(quilt);
      actor.quilt=quilt;
    }

    function remove(actor) {
      clearSpeech(actor);
      actors.delete(actor.cid);
      scene.remove(actor.group);
      for (const texture of actor.textures.values()) texture.dispose();
      actor.textures.clear();
      if (actor.quilt) {
        actor.quilt.geometry.dispose();
        actor.quilt.material.dispose();
      }
      actor.card.material.map=null;
      actor.card.material.dispose();
    }

    function waveHappy(a) {
      if (a.resting) return;
      a.pendingHappy=!!a.queue.length;
      if (!a.pendingHappy) {
        a.hop=.48;
        a.bubble=2.2;
      }
    }

    function clearSpeech(a) {
      a.onSpeechEnd?.();
      a.onSpeechEnd=null;
      a.speechText="";
      a.priority=0;
      a.poseHint="";
    }

    function showSpeechBubble(cid,text,duration=7.5,priority=3,onEnd=null) {
      const a=actors.get(cid);
      if (!a || !text || !Number.isFinite(duration) || duration<=0 ||
          priority<(a.priority || (a.bubble ? 1 : 0))) return false;
      clearSpeech(a);
      a.onSpeechEnd=onEnd;
      a.speechText=String(text);
      a.speechTime=duration;
      a.priority=priority;
      a.poseHint="";
      if (priority===2) {
        a.hop=a.bubble=0;
        a.pendingHappy=false;
      } else if (priority>=3) waveHappy(a);
      return true;
    }

    function setTheaterCue(cid,text,poseHint="",duration=3.2) {
      if (!showSpeechBubble(cid,text,duration,2)) return false;
      actors.get(cid).poseHint=poseHint;
      return true;
    }

    function clearTheaterCue() {
      for (const a of actors.values()) if (a.priority===2) clearSpeech(a);
    }

    function triggerHop(cid) {
      const a=actors.get(cid);
      if (!a || a.resting || a.priority>1) return false;
      waveHappy(a);
      return true;
    }

    const samePoint=(p,q)=>q && p.x===q.x && p.y===q.y && p.z===q.z;

    function reserve(a,room,key) {
      const main=room.anchors[key];
      if (!main) return null;
      const seats=room.extraSeats?.[key] || [];
      const current=a.queue.at(-1) || a.anchor;
      if (samePoint(main,current)) return main;
      const held=seats.find(p=>samePoint(p,current));
      if (held) return held;
      return !actorsAt(main,a) ? main : seats.find(p=>!actorsAt(p,a));
    }

    // Keep the same free point across polls, even when layout objects are recreated.
    function freePoint(a,room) {
      const current=a.queue.at(-1) || a.anchor;
      return room.waypoints.find(p=>samePoint(p,current)) ||
        room.waypoints.find(p=>!actorsAt(p,a));
    }

    // Only flexible activities make short excursions. Keep fixed poses at their fixture.
    function selectDestination(a,room,activity,dt,fixed) {
      const key=activity.anchorKey;
      const alternate=fixed ? null : room.id==="study" && key==="desk" ? "bookshelf" :
        activity.mode==="cook" ? "island" : null;
      if (a.primary!==key || a.roomId!==room.id) {
        a.primary=key;
        a.excursion=false;
        a.dwell=35+pause();
      }
      if (alternate && !a.queue.length && (a.dwell-=dt)<=0) {
        a.excursion=!a.excursion && !!reserve(a,room,alternate);
        a.dwell=a.excursion ? 6 : 35+pause();
      }
      if (alternate && a.excursion) {
        activity.anchorKey=alternate;
        activity.yOffset=0;
      }
      const requested=activity.anchorKey;
      if (!requested && a.anchor && a.roomId===room.id) return null;
      const seat=reserve(a,room,requested);
      if (seat) return seat;
      const helper=requested==="tub" ? pose("wash","vanity","🪥 洗漱中",0,.026,5,-.045) :
        requested==="stove" ? pose("sit","island","🍲 帮忙备餐",.76,.016,2.4) : null;
      if (helper) {
        const fallback=reserve(a,room,helper.anchorKey);
        if (fallback) {
          Object.assign(activity,helper);
          return fallback;
        }
      }
      if (requested) Object.assign(activity,pose("stroll",null,"在旁边等一会儿"));
      return freePoint(a,room) || room.waypoints[0];
    }

    function advance(a,room,layout,dt,destination) {
      // Finish the current leg before changing destinations, including mid-stair polls.
      if (!a.queue.length) {
        const points = room.waypoints;
        if (a.roomId!==room.id) {
          a.changingRoom=true;
          a.queue = layout.path(a.roomId,room.id,destination || points[0],a.anchor);
          a.scale = Math.min(layout.byId[a.roomId].scale,room.scale);
          a.roomId = room.id;
        } else if (destination) {
          if (a.group.position.distanceTo(destination)>.001)
            a.queue=layout.path(room.id,room.id,destination,a.anchor);
          else a.anchor=destination;
        } else if (a.anchor.kind in room.anchors || (a.wait-=dt)<=0) {
          const available = points.filter(p=>!actorsAt(p) && p.kind!=="bed");
          if (available.length) {
            const next=available[Math.floor(Math.random()*available.length)];
            a.queue=layout.path(room.id,room.id,next,a.anchor);
          } else a.wait = pause();
        }
      }
      if (!a.queue.length) return;
      const next = a.queue[0], pos = a.group.position;
      const distance = pos.distanceTo(next);
      if (distance<=dt*1.65) {
        pos.copy(next);
        a.anchor = a.queue.shift();
        if (!a.queue.length) {
          a.scale = layout.byId[a.roomId].scale;
          if (a.changingRoom && a.roomId===room.id && !a.resting && a.priority!==2) {
            a.hop=.48;
            a.bubble=Math.max(a.bubble,1.8);
          }
          a.changingRoom=false;
          a.wait = pause();
        }
      } else {
        pos.lerp(next,dt*1.65/distance);
      }
    }

    function actorsAt(point,except) {
      for (const a of actors.values()) {
        if (a===except) continue;
        const end = a.queue[a.queue.length-1] || a.anchor;
        if (samePoint(point,end)) return true;
      }
      return false;
    }

    function update(model,dt,camera,maxFloor=3) {
      if (disposed) return;
      dt = Math.min(.25,Math.max(0,Number(dt)||0));
      const {layout,pets} = model;
      const present=new Set(pets.filter(p=>p.is_home).map(p=>p.cid));
      for (const a of actors.values()) if (!present.has(a.cid)) remove(a);
      const limit=parseInt(maxFloor,10) || 3;
      camRight.set(1,0,0).applyQuaternion(camera.quaternion);
      for (const pet of pets) {
        if (!pet.is_home) continue;
        const room = layout.byId[pet.roomId];
        let a = actors.get(pet.cid);
        const bedroom = layout.byId["bedroom:"+pet.cid].bounds;
        if (a && (a.bedX!==bedroom.x || a.bedWidth!==bedroom.w || !layout.byId[a.roomId])) {
          remove(a);
          a = null;
        }
        const activity=classifyActivity(pet,model);
        if (!a) a=spawn(pet,room);
        const studying=model.active_session?.session_type==="study" &&
          model.active_session.participants.includes(pet.cid);
        const fixed=studying || pet.pose_hint==="study" || pet.pose_hint==="cook";
        const destination=selectDestination(a,room,activity,dt,fixed);
        if (!a.anchor) {
          a.anchor=destination;
          a.group.position.copy(destination);
        }
        a.bedX = bedroom.x;
        a.bedWidth = bedroom.w;
        a.name = pet.name;
        a.resting = activity.mode==="sleep" || activity.mode==="bath";
        a.clock += dt;
        if (a.speechText && (a.speechTime-=dt)<=0) clearSpeech(a);
        a.hop = a.resting ? 0 : Math.max(0,a.hop-dt);
        a.bubble = a.resting ? 0 : Math.max(0,a.bubble-dt);
        movement.copy(a.group.position);
        advance(a,room,layout,dt,destination);
        const screenVx=dt ? movement.subVectors(a.group.position,movement).dot(camRight)/dt : 0;
        if (Math.abs(screenVx)>.12) a.facing=Math.sign(screenVx);
        const walking = a.queue.length>0 || a.roomId!==room.id ||
          (destination && a.group.position.distanceTo(destination)>.001);
        if (a.resting) a.pendingHappy=false;
        if (!walking && a.pendingHappy) waveHappy(a);
        a.walkTime=walking ? a.walkTime+dt : 0;
        // Use physical height on stairs, and keep actors visible while traversing stairs touching a visible floor.
        const curFloor = physicalFloor(a.group.position.y);
        const destFloor = room?.floor || curFloor;
        a.group.visible = curFloor <= limit || (walking && (destFloor <= limit || a.queue.some(p => physicalFloor(p.y) <= limit)));
        if (!a.group.visible) continue;
        const cue=!walking && !a.resting && a.priority===2 && a.poseHint;
        const mode=walking ? "walking" : a.bubble || cue==="happy" ? "happy" : activity.mode;
        a.state=mode==="sleep" ? "sleeping" : mode;
        a.badge=walking ? "" : activity.badge;
        const key=poseKeys[mode] || (activity.anchorKey==="lounger" ? "sit" : "idle");
        const ratio=applyPose(a,key);
        const wave=Math.sin(a.clock*activity.bobSpeed);
        const sleeping=mode==="sleep";
        const hasSleepPose=a.textures.has("sleep");
        const defaults=calibration[key] || calibration.idle;
        const spec=manifest[a.cid]?.[key];
        const overrides=spec?.calibration || spec;
        const size=sleeping ? (hasSleepPose ? 1.56 : 1.25) :
          Number.isFinite(overrides?.size) && overrides.size>0 ? overrides.size : defaults.size;
        const foot=Number.isFinite(overrides?.footOffset) ? overrides.footOffset : defaults.footOffset;
        const depth=Number.isFinite(overrides?.depthOffset) ? overrides.depthOffset : defaults.depthOffset;
        const height=Math.min(size,1.85/ratio);
        const breath=sleeping ? .018*wave : key==="idle" ? .018*Math.sin(a.clock*2) : 0;
        a.group.scale.setScalar(a.scale);
        if (a.shadow) a.shadow.visible=!sleeping && mode!=="bath";
        a.card.scale.set(height*ratio,height*(1+breath),1);
        // Avoid flashing a quilt over built-in portraits while their PNG loads.
        const cover=sleeping && !hasSleepPose && manifestReady &&
          (spec?.file!=="sleep.png" || a.sleepFailed===true);
        if (cover && !a.quilt) addQuilt(a);
        if (a.quilt) a.quilt.visible=cover;
        if (sleeping) {
          // Lie flush over the mattress & pillow aligned with the bed frame (zero headboard drift).
          a.card.rotation.set(-Math.PI/2 + .32, 0, 0);
          a.card.position.set(0, .98 + .012*wave, .16);
        } else {
          a.card.quaternion.copy(camera.quaternion);
          const sway=mode==="listen_music" ? .065 : activity.bobAmp*.9;
          a.card.rotateZ(mode==="happy" ? .045*Math.sin(a.clock*6) :
            walking ? .026*Math.sin(a.clock*9) : (key==="sit" ? 0 : activity.lean)+sway*wave);
          const bob=walking ? .045*Math.abs(Math.sin(a.clock*9)) : activity.yOffset+activity.bobAmp*wave;
          const nod=cue && cue!=="happy" ? -.035*Math.sin(a.clock*5)**2 : 0;
          const lift=bob+foot+nod+(walking ? 0 : .26*Math.sin(Math.PI*a.hop/.48));
          // Translate along the billboard's own up vector to pin its base to the floor.
          a.card.position.set(0,a.card.scale.y/2,0).applyQuaternion(a.card.quaternion);
          a.card.position.y+=lift/a.scale;
          a.card.position.z+=depth/a.scale;
        }
      }
    }

    function getScreenAnchors(camera,width,height,exactFloor=null) {
      const anchors = [];
      camera.updateMatrixWorld();
      for (const a of actors.values()) {
        if (!a.group.visible) continue;
        if (exactFloor!==null && physicalFloor(a.group.position.y)!==exactFloor) continue;
        if (a.state==="sleeping") {
          target.copy(a.group.position);
          target.y += 1.48 * a.scale;
          target.project(camera);
        } else {
          target.set(0,.54,0);
          a.card.localToWorld(target).project(camera);
        }
        if (Math.max(Math.abs(target.x),Math.abs(target.y),Math.abs(target.z))>1) continue;
        const bubble = a.speechText || (a.bubble ? "我在呀！" : a.badge);
        const bubbleKind=a.priority===2 ? "theater" : a.priority===3 ? "speech" : "status";
        anchors.push({cid:a.cid,name:a.name,state:a.state,bubble,bubbleKind,isSpeech:bubbleKind==="speech",
          x:(1+target.x)*width/2,y:(1-target.y)*height/2,position:a.group.position.clone()});
      }
      return anchors;
    }

    function dispose() {
      if (disposed) return;
      disposed = true;
      for (const a of actors.values()) remove(a);
      shadowMaterial.dispose();
      shade.dispose();
      plane.dispose();
    }
    return {update,triggerHop,showSpeechBubble,setTheaterCue,clearTheaterCue,getScreenAnchors,dispose};
  }
  window.CityLifeHomeCompanion = {create,classifyActivity};
})();
