(() => {
  "use strict";
  const PI = Math.PI, rad = PI / 180;
  const clamp = (v,a,b) => Math.max(a,Math.min(b,v));
  const walnut = "#804936", oak = "#c68b5c", ivory = "#fff0da", ink = "#283040",
    brass = "#e7ae65", teal = "#508783", rose = "#df8170", blue = "#668aad";

  const THEMES = {
    warm_wood:{walnut,oak,frame:ink,wall:"#efe6db",lamp:0xffb46c,bulb:0xffda91},
    cream_morning:{walnut:"#b38963",oak:"#e4bf8d",frame:"#c8a573",wall:"#fff8ec",
      rug:"#98b6a3",grain:[34,47,69],seam:"#a47c58",lamp:0xffcb91,bulb:0xffe4b5},
    starry_retro:{walnut:"#57362f",oak:"#946044",frame:"#624535",wall:"#9aaec3",
      rug:"#446073",grain:[20,34,24],seam:"#301d1a",lamp:0xff9f55,bulb:0xffbb69}
  };

  function create(canvas, options = {}) {
    const T = window.THREE;
    if (!T || T.REVISION !== "147") throw new Error("小窝需要本地 Three.js r147");
    const renderer = new T.WebGLRenderer({canvas,antialias:true,alpha:false});
    renderer.outputEncoding = T.sRGBEncoding;
    renderer.toneMapping = T.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.08;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = T.PCFSoftShadowMap;
    renderer.shadowMap.autoUpdate = false;
    const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,.1,220);
    const actorRoot = new T.Group(), sun = new T.DirectionalLight(0xffe0b4,1);
    const skyLight = new T.HemisphereLight(0xfff4ef,0xb58072,1);
    const lights = [0,1].map(()=>new T.PointLight(0xffb46c,1,10,1.6));
    sun.position.set(-13.5,28.5,18);
    sun.castShadow = true;
    Object.assign(sun.shadow.camera,{left:-26,right:26,top:28,bottom:-26,near:.5,far:72});
    sun.shadow.camera.updateProjectionMatrix();
    sun.shadow.bias = -.00035;
    sun.shadow.normalBias = .025;
    scene.add(actorRoot,sun,skyLight);
    const companion = window.CityLifeHomeCompanion.create(actorRoot);
    const ownerActor = window.CityLifeHomeOwner?.create(actorRoot);
    const ray = new T.Raycaster(), cursor = new T.Vector2(), vector = new T.Vector3();
    let width=1,height=1,fps=20,dpr=1,elapsed=0,time=0,dirty=true,disposed=false,lost=false;
    let model,house,city,weather,chair,highlight,selected="",lostCallback=options.onContextLost;
    let last = {anchors:[],overflowMarkers:[],stats:{drawCalls:0,triangles:0}};
    const geometries = new Map(), shared = new Map();
    const geometry = (key,make)=>{
      if (!geometries.has(key)) geometries.set(key,make());
      return geometries.get(key);
    };
    const cube = geometry("box",()=>new T.BoxGeometry());
    const plane = geometry("plane",()=>new T.PlaneGeometry());
    const sphere = geometry("oval",()=>new T.SphereGeometry(.5,16,10));
    const cylinder = geometry("disc",()=>new T.CylinderGeometry(.5,.5,1,24));
    const rounded = geometry("soft",()=>{
      const g = new T.BoxGeometry(1,1,1,5,5,5);
      const {position:p,normal:n} = g.attributes;
      const center = new T.Vector3(), v = new T.Vector3();
      for (let i=0;i<p.count;i++) {
        v.fromBufferAttribute(p,i);
        center.copy(v).clampScalar(-.32,.32);
        v.sub(center).normalize();
        n.setXYZ(i,v.x,v.y,v.z);
        v.multiplyScalar(.18).add(center);
        p.setXYZ(i,v.x,v.y,v.z);
      }
      return g;
    });
    function texture(w,h,paint,data=false) {
      const c = document.createElement("canvas");
      c.width=w; c.height=h;
      paint(c.getContext("2d"),w,h);
      const t = new T.CanvasTexture(c);
      if (!data) t.encoding = T.sRGBEncoding;
      t.anisotropy = Math.min(4,renderer.capabilities.getMaxAnisotropy());
      return t;
    }
    function random(seed=91) {
      return ()=>((seed=Math.imul(seed,1664525)+1013904223>>>0)/4294967296);
    }
    function surface(kind,theme,local,own) {
      // Only theme-specific source textures retire with the house.
      const themed=theme.grain && ["wall","wood","deck","walnut"].includes(kind);
      const cache=themed ? local : shared;
      if (cache.has(kind)) return cache.get(kind);
      const t = texture(512,512,c=>{
        const rand=random(), bath=kind==="aqua", tile=bath || kind==="tile", fabric=kind==="fabric", rough=kind==="rough";
        c.fillStyle=bath?"#a3c4c9":tile?"#bfae9a":kind==="wall"?theme.wall:fabric?"#efebdf":rough?"#fff":theme.seam || "#49291e";
        c.fillRect(0,0,512,512);
        if (tile) {
          for(let i=0;i<16;i++) {
            c.fillStyle=(i+(i>>2))%2?(bath?"#b7e1ec":"#e8d5bd"):"#fff7e6";
            c.fillRect(i%4*128+1,(i>>2)*128+1,126,126);
          }
        } else if (fabric) {
          c.fillStyle="#56423338";
          for(let i=0;i<512;i+=4) {
            c.fillRect(i,0,1,512); c.fillRect(0,i,512,1);
          }
        } else if (kind!=="wall") {
          const deck=kind==="deck", step=deck?64:32;
          const [hue,sat,base]=theme.grain || [deck?23:25,deck?28:40,36];
          for(let y=0;y<512;y+=step) for(let x=deck?0:-(y/step%3)*85;x<512;x+=deck?512:256) {
            const k=rand(), value=Math.round(133+k*44);
            c.fillStyle=rough?`rgb(${value},${value},${value})`:
              `hsl(${hue},${sat}%,${base+k*17}%)`;
            c.fillRect(x,y,deck?512:255,step-(deck?4:1));
            for(let j=0;j<23;j++) {
              const a=y+rand()*step,b=x+rand()*170;
              c.strokeStyle=rough?"#88888820":j%3?"#51281430":"#fff3b729";
              c.beginPath(); c.moveTo(b,a);
              c.bezierCurveTo(b+25,a+3,b+70,a-4,b+rand()*100+80,a); c.stroke();
            }
          }
        }
        const pixels=c.getImageData(0,0,512,512);
        for(let i=0;i<pixels.data.length;i+=4) {
          const noise=(rand()-.5)*(tile && rand()<.025?108:fabric?40:16);
          for(let k=0;k<3;k++) pixels.data[i+k]=clamp(pixels.data[i+k]+noise,rough?133:0,rough?178:255);
        }
        c.putImageData(pixels,0,0);
      },kind==="rough");
      t.wrapS=t.wrapT=T.RepeatWrapping;
      cache.set(kind,themed ? own(t) : t);
      return t;
    }

    // Resources belong to a layer. Async artwork never mutates a retired layer.
    function layer(theme=THEMES.warm_wood) {
      const local=new Map();
      const root=new T.Group(), resources=new Set(), batches=new Map(), materials=new Map();
      const floorGroups=[0,1,2,3].map(floor=>{
        const group=new T.Group();
        group.userData.floor=floor;
        root.add(group);
        return group;
      });
      scene.add(root);
      const own=o=>{resources.add(o);return o;};
      const std=props=>own(new T.MeshStandardMaterial(props));
      const basic=props=>own(new T.MeshBasicMaterial({toneMapped:false,...props}));
      const matte=std({roughness:.78}), metal=std({roughness:.32,metalness:.58});
      const glass=std({color:0xa8dcff,transparent:true,opacity:.22,metalness:.25,
        roughness:.12,depthWrite:false,side:T.DoubleSide});
      const temp=new T.Object3D();
      let hit=null,active=true;
      function put(g,x,y,z,w,h,d,color,mat=matte,rx=0,ry=0,rz=0) {
        const parent=floorGroups[hit?.floor ?? 0];
        const key=parent.id+"/"+g.id+"/"+mat.id+"/"+(hit?.trace || "")+
          (hit?.type==="dining_table" ? "/dining_table" : "");
        if(!batches.has(key)) batches.set(key,{g,mat,parent,parts:[]});
        temp.position.set(x,y,z); temp.rotation.set(rx,ry,rz); temp.scale.set(w,h,d);
        temp.updateMatrix();
        batches.get(key).parts.push({matrix:temp.matrix.clone(),color:new T.Color(color),hit});
      }
      function finish(traceUpdates) {
        for(const {g,mat,parent,parts} of batches.values()) {
          // Only trace batches need independent opacity. Never fade shared house materials.
          const trace=parts[0].hit?.trace;
          const material=trace ? own(mat.clone()) : mat;
          const mesh=own(new T.InstancedMesh(g,material,parts.length));
          mesh.userData.hits=parts.map(p=>p.hit);
          if(parts[0].hit?.type==="dining_table") mesh.userData.pick={type:"dining_table",room:"kitchen"};
          parts.forEach((p,i)=>{mesh.setMatrixAt(i,p.matrix);mesh.setColorAt(i,p.color);});
          if(trace) {
            material.transparent=true;
            traceUpdates.push({trace,mesh});
          }
          mesh.receiveShadow=mat.isMeshStandardMaterial===true;
          mesh.castShadow=mesh.receiveShadow && !material.transparent && g!==plane;
          parent.add(mesh);
        }
        batches.clear();
      }
      function pattern(kind,w,d) {
        const key=[kind,w.toFixed(3),d.toFixed(3)].join("/");
        if(materials.has(key)) return materials.get(key);
        const repeat=k=>{
          const t=own(surface(k,theme,local,own).clone());
          const size=kind==="aqua"?2:kind==="tile"?3:kind==="fabric"?1.6:4;
          t.repeat.set(w/size,d/size); t.needsUpdate=true;
          return t;
        };
        const m=std({map:repeat(kind),color:kind==="walnut"?0xbc9990:0xffffff,roughness:kind==="wood"?1:.86,
          roughnessMap:kind==="wood"?repeat("rough"):null});
        materials.set(key,m);
        return m;
      }
      function dispose() {
        active=false; scene.remove(root);
        // r147 sprites share Three's internal quad. Only their materials and maps need disposal.
        resources.forEach(r=>r.isSprite ? r.removeFromParent() : r.dispose());
        resources.clear(); floorGroups.forEach(group=>group.clear()); root.clear();
      }
      return {root,floorGroups,own,std,basic,matte,metal,glass,put,finish,pattern,dispose,
        get active(){return active;},get hit(){return hit;},set hit(v){hit=v;}};
    }

    function gradient(c,w,h,colors) {
      const g=c.createLinearGradient(0,0,0,h);
      colors.forEach((v,i)=>g.addColorStop(i/(colors.length-1),v));
      c.fillStyle=g; c.fillRect(0,0,w,h);
    }
    function sign(l,text,color,bg="#1a2238",neon=false) {
      return l.basic({map:l.own(texture(512,128,c=>{
        c.fillStyle=bg; c.fillRect(0,0,512,128);
        c.strokeStyle=color; c.lineWidth=3; c.strokeRect(7,7,498,114);
        c.fillStyle=color; c.font="bold 68px sans-serif"; c.textAlign="center";
        if(neon){c.shadowColor=color;c.shadowBlur=18;}
        c.fillText(text,256,88,462);
      }))});
    }
    function skyline(phase) {
      const l=layer(),day=phase==="day",dusk=phase==="dusk",rand=random(104);
      const colors=day?["#4a739c","#7fa4c4","#b6cde0","#6a839c"]:
        dusk?["#393763","#976192","#ffae77","#4b4565"]:["#060e25","#132543","#2d456b","#0c1731"];
      scene.background=l.own(texture(16,512,(...args)=>gradient(...args,colors)));
      scene.fog=new T.FogExp2(day?colors[3]:colors[2],day?.0045:.010);
      const towers=[0,1,2].map(i=>l.basic({map:l.own(texture(512,2048,(c,w,h)=>{
        gradient(c,w,h,day?["#7b96ad","#3a526c"]:["#263650","#0b1327"]);
        const size=[32,64,16][i];
        for(let y=0;y<h;y+=32) {
          const floor=rand();
          for(let x=0;x<w;x+=size) {
            const lit=rand()+floor*.55>1.02;
            c.fillStyle=day?(rand()>.5?"#d6f7ff55":"#24365938"):lit?
              ["#ffd294","#f6e8c3","#89ccff","#ffad70"][Math.floor(rand()*4)]:"#43618855";
            c.fillRect(x+3,y+4,size-6,21);
            c.fillStyle="#09102566";c.fillRect(x+3,y+19,size-6,6);
          }
        }
      }))})); 
      for(let i=0;i<36;i++) {
        const row=Math.floor(i/12),j=i%12;
        const x=row===1?22+rand()*10:(j-5.5)*5.6;
        const z=row===1?-43+j*4.1:row===2?16+rand()*9:-16-rand()*16;
        const tall=row===0 && j%3!==0 || row===1 && z<-16;
        const top=tall?18+rand()*16:row===2?-10-rand()*16:row===1 && z>-10?-6-rand()*8:rand()*19-6;
        const w=3+rand()*2,h=top+50;
        l.put(cube,x,top-h/2,z,w,h,w*.88,0xffffff,towers[i%3]);
        l.put(cube,x,top+.08,z,w+.08,.16,w*.88+.08,ink);
        l.put(cube,x,top+.45,z,w*.57,.8,w*.58,ink);
        if(!day && [2,5,7,9].includes(i)) {
          const k=[2,5,7,9].indexOf(i);
          l.put(plane,x,top-1,z+w*.44+.04,w*.96,w*.24,1,0xffffff,
            sign(l,["星海湾","HOTEL","CAFE","夜未央"][k],["#73faff","#ff84ae","#ffc46e","#b4aaff"][k],"#202541",true));
        }
      }
      l.finish();
      return l;
    }

    function installTraces(l,m) {
      const updates=[], sources=[], clock={value:0};
      const desk=m.rooms.study.bounds, bath=m.rooms.bathroom.bounds;
      const dx=desk.x+desk.w/2, dy=desk.y+.84, dz=desk.z+desk.d*.425;
      function trace(room,kind,x,y,z,size) {
        const floor=m.rooms[room].floor, key=kind+"/"+room;
        l.hit={type:"room",floor,room,roomId:room,trace:key};
        if(size) sources.push({key,floor,x,y,z,size});
      }
      function cup(x,y,z) {
        l.put(cylinder,x,y+.015,z,.35,.03,.35,ivory);
        l.put(cylinder,x,y+.15,z,.245,.26,.245,0xfff8e7);
        l.put(cylinder,x,y+.282,z,.207,.006,.207,0x894e32);
        for(let i=0;i<9;i++) {
          const a=PI*(i/8-.5);
          l.put(sphere,x+.108+.083*Math.cos(a),y+.16+.078*Math.sin(a),z,.049,.049,.049,ivory);
        }
      }
      for(const z of [5.14,6.22]) {
        trace("kitchen","supper_bowls",-9.55,1.42,z,.36);
        l.put(cylinder,-9.55,1.15,z,.35,.06,.35,teal);
        l.put(sphere,-9.55,1.29,z,.63,.28,.63,ivory);
        l.put(cylinder,-9.55,1.39,z,.65,.065,.65,ivory);
        l.put(cylinder,-9.55,1.428,z,.56,.014,.56,0xcb723a);
        for(const d of [-.09,0,.09]) l.put(sphere,-9.55+d,1.44,z+d*.5,.066,.023,.045,teal);
        for(const d of [.376,.44]) l.put(cube,-9.55,1.14,z+d,.72,.035,.035,walnut);
      }
      trace("kitchen","hot_soup",-9.55,1.36,5.25,.41);
      l.put(cylinder,-9.55,1.15,5.25,.39,.06,.39,teal);
      l.put(sphere,-9.55,1.25,5.25,.64,.24,.64,ivory);
      l.put(cylinder,-9.55,1.338,5.25,.6,.068,.6,ivory);
      l.put(cylinder,-9.55,1.375,5.25,.53,.01,.53,0xe89138);
      for(const x of [-9.66,-9.5,-9.44]) l.put(sphere,x,1.385,5.25+Math.sin(x*30)*.09,.085,.02,.05,0x769751);
      trace("bathroom","bath_steam",bath.x+4.55,bath.y+1.07,bath.z+4.55,1.32);
      for(const [room,x,y,z] of [["study",dx-.57,dy,dz-.21],["living_room",.06,.713,4.84],["kitchen",-9.55,1.12,6.19],
        ["bedroom:owner",13.65,m.rooms["bedroom:owner"].bounds.y+.86,-9.91]]) {
        trace(room,"warm_mug",x,y+.28,z,.21);
        cup(x,y,z);
      }
      for(const side of [-1,1]) {
        const x=dx+side*.86;
        trace("study","open_book",dx+side*.34,dy+.28,dz-.27,.21);
        cup(dx+side*.34,dy,dz-.27);
        l.put(cube,x,dy+.027,dz+.09,.064,.05,.61,brass);
        for(const page of [-1,1]) {
          const px=x+page*.2;
          l.put(cube,px,dy+.025,dz+.09,.4,.048,.61,side<0?teal:rose);
          l.put(cube,px,dy+.085,dz+.09,.38,.07,.56,ivory,l.matte,0,0,-page*.1);
          for(let i=0;i<5;i++) l.put(cube,px,dy+.122,dz-.07+i*.073,.24,.004,.013,oak,l.matte,0,0,-page*.1);
        }
      }
      l.finish(updates);

      // One billboard batch per steaming floor. Only the clock changes per frame.
      const mist=l.own(new T.ShaderMaterial({
        uniforms:{clock},transparent:true,depthWrite:false,
        vertexShader:`
          uniform float clock;
          varying vec2 coord;
          varying float fade;
          void main(){
            float size=instanceMatrix[0].x;
            float seed=instanceMatrix[1].y;
            float t=fract(clock*(0.21+0.04*seed)+seed);
            vec4 p=modelViewMatrix*vec4(instanceMatrix[3].xyz,1.);
            p.y+=t*(0.35+size*0.58);
            p.x+=size*(0.34*sin(seed*17.)+0.12*sin(t*5.+seed*9.));
            p.xy+=position.xy*size*(0.64+t)*vec2(1.,1.25);
            gl_Position=projectionMatrix*p;
            coord=uv-.5;
            fade=instanceMatrix[2].z*sin(t*3.14159)*min(.27,.11+size*.3);
          }`,
        fragmentShader:`
          varying vec2 coord;
          varying float fade;
          void main(){
            gl_FragColor=vec4(1.,.967,.92,fade*(1.-smoothstep(.0,.5,length(coord))));
          }`
      }));
      const clouds=new Map(), matrix=new T.Matrix4();
      const ends=new Map();
      let nextFade=Infinity;
      function refresh(now) {
        nextFade=Infinity;
        for(const [key,end] of ends) {
          if(end<=now) ends.delete(key);
          else nextFade=Math.min(nextFade,end-5000);
        }
        const alpha=key=>clamp(((ends.get(key) || 0)-now)/5000,0,1);
        for(const {trace,mesh} of updates) {
          mesh.material.opacity=alpha(trace);
          mesh.visible=mesh.material.opacity>0;
        }
        for(const mesh of clouds.values()) mesh.count=0;
        for(const s of sources) {
          if(!ends.has(s.key)) continue;

          let mesh=clouds.get(s.floor);
          if(!mesh) {
            mesh=l.own(new T.InstancedMesh(plane,mist,sources.length*4));
            mesh.count=0;
            mesh.raycast=()=>{};
            l.floorGroups[s.floor].add(mesh);
            clouds.set(s.floor,mesh);
          }
          // The billboard shader uses the spare Z scale for per-source opacity.
          for(let i=0;i<4;i++) {
            matrix.makeScale(s.size,(i+.5)/4,alpha(s.key)).setPosition(s.x,s.y,s.z);
            mesh.setMatrixAt(mesh.count++,matrix);
          }
          mesh.instanceMatrix.needsUpdate=true;
        }
        for(const mesh of clouds.values()) mesh.visible=mesh.count>0;
      }
      let previous;
      l.syncTraces=(traces=[],session,now=Date.now())=>{
        const kind=session?.session_type || session?.type;
        const key=JSON.stringify([kind,session?.zone_id,traces.map(t=>[t.kind,t.zone_id,t.expires_at])]);
        if(previous===key) return;
        previous=key;
        ends.clear();
        for(const t of traces) {
          if(typeof t?.expires_at!=="string") continue;
          const end=Date.parse(t.expires_at);
          if(!Number.isFinite(end) || end<=now) continue;
          const key=t.kind+"/"+t.zone_id;
          ends.set(key,Math.max(end,ends.get(key) || 0));
        }
        if(kind==="supper") ends.set("supper_bowls/kitchen",Infinity);
        if(kind==="study") ends.set("open_book/study",Infinity);
        if(ends.has("supper_bowls/kitchen")) {
          ends.delete("hot_soup/kitchen");
          ends.delete("warm_mug/kitchen");
        }
        if(ends.has("open_book/study")) ends.delete("warm_mug/study");
        refresh(now);
      };
      l.animateTraces=time=>{
        clock.value=time;
        if(nextFade!==Infinity) {
          const now=Date.now();
          if(now>=nextFade) refresh(now);
        }
      };
    }

    function buildHouse(m,theme) {
      const {oak,walnut,frame}=theme;
      const l=layer(theme),white=0xffffff;
      const box=(...a)=>l.put(cube,...a),soft=(...a)=>l.put(rounded,...a),
        disc=(...a)=>l.put(cylinder,...a),oval=(...a)=>l.put(sphere,...a);
      const panel=(x,y,z,w,h,mat,ry=0)=>l.put(plane,x,y,z,w,h,1,white,mat,0,ry);
      const flat=(x,y,z,w,d,col,mat)=>l.put(plane,x,y,z,w,d,1,col,mat,-PI/2);
      const trim=(x,y,z,w,h,d,col=ink)=>box(x,y,z,w,h,d,col,l.metal);
      const warm=l.basic({color:theme.bulb}),lit=l.basic({color:0xfff4ca});
      const halo=l.own(texture(128,128,c=>{
        const g=c.createRadialGradient(64,64,0,64,64,64);
        g.addColorStop(0,"#ffffffff");g.addColorStop(.42,"#ffffff70");g.addColorStop(1,"#ffffff00");
        c.fillStyle=g;c.fillRect(0,0,128,128);
      }));
      const glow=l.basic({map:halo,transparent:true,depthWrite:false,blending:T.AdditiveBlending,opacity:.46});
      const shade=l.basic({map:halo,transparent:true,depthWrite:false,opacity:.48});
      const pool=(x,y,z,w,d,col="#ffa757")=>flat(x,y+.015,z,w,d,col,glow);
      const accent=l.basic({visible:m.phase!=="day"});
      l.accent=accent;
      const strip=(x,y,z,w,d)=>box(x,y,z,w,.018,d,"#d49255",accent);
      const contact=(x,y,z,w,d)=>flat(x,y+.009,z,w,d,"#321d27",shade);
      function target(type) {
        l.hit={...l.hit,type};
      }
      function area(room,floor=m.rooms[room].floor) {
        l.hit={type:"room",room,roomId:room,floor};
      }
      function floor(b,kind) {
        const {x,y,z,w,d}=b;
        box(x+w/2,y-.15,z+d/2,w,.29,d,walnut);
        flat(x+w/2,y,z+d/2,w,d,white,l.pattern(kind,w,d));
        trim(x+w/2,y-.09,z+d-.005,w,.025,.018,brass);
      }
      function rug(x,y,z,w,d,col) {
        const weave=l.pattern("fabric",4,3);
        flat(x,y+.012,z,w,d,ivory,weave);
        flat(x,y+.016,z,w*.95,d*.94,theme.rug || col,weave);
        for(const side of [-1,1]) box(x,y+.02,z+side*d*.41,w*.92,.006,.025,ivory);
      }
      function windowWall(x,y,z,w,h,side=false,rail=false) {
        const pieces=Math.ceil(w/(rail?2.3:1.65));
        function beam(u,v,len,ht,depth,col,mat) {
          box(x+(side?0:u),y+v,z+(side?u:0),side?depth:len,ht,side?len:depth,col,mat);
        }
        for(let i=0;i<=pieces;i++) beam(w*(i/pieces-.5),h/2,rail?.036:.075,h,.075,frame,l.metal);
        for(const a of rail?[0,1]:[0,.76,1]) beam(0,h*a,w,.064,.09,frame,l.metal);
        l.put(plane,x,y+h/2,z,w,h,1,rail?"#adfdec":white,l.glass,0,side?-PI/2:0);
      }
      function table(x,y,z,w,d,h,col=oak) {
        soft(x,y+h-.06,z,w,.12,d,col);
        for(const a of [-1,1]) for(const b of [-1,1])
          trim(x+w*.41*a,y+h/2-.05,z+d*.36*b,.065,h-.1,.065);
        contact(x,y,z,w*1.3,d*1.6);
      }
      function plant(x,y,z,s) {
        disc(x,y+.25*s,z,.57*s,.5*s,.57*s,ivory);
        disc(x,y+.51*s,z,.52*s,.03*s,.52*s,walnut);
        for(let i=0;i<9;i++) {
          const a=i*2.4;
          oval(x+.24*s*Math.cos(a),y+s*(.84+i%3*.14),z+.24*s*Math.sin(a),
            .32*s,(.92+i%3*.22)*s,.13*s,["#407963","#749856","#306359"][i%3],l.matte,0,-a,-.68);
        }
      }
      function gifts(x,y,z,s,col) {
        soft(x,y+s*.38,z,s,s*.76,s*.86,col);
        box(x,y+s*.4,z,s*.16,s*.8,s*.88,ivory);
        box(x,y+s*.405,z,s*1.02,s*.81,s*.13,brass);
        for(const a of [-1,1]) oval(x+a*s*.13,y+s*.87,z,s*.32,s*.18,s*.17,brass);
      }
      function pendant(x,y,z,on,height=ceiling) {
        trim(x,(height+y)/2,z,.025,height-y,.025);
        disc(x,y+.19,z,.14,.32,.14,brass,l.metal);
        oval(x,y,z,.75,.43,.75,on?white:brass,on?warm:l.metal);
        disc(x,y-.12,z,.62,.04,.62,white,on?lit:l.matte);
      }
      function art(x,y,z,i,src) {
        box(x,y,z,1.14,1.38,.09,walnut);
        box(x,y,z+.05,1.04,1.28,.02,ivory);
        const mat=l.basic({map:l.own(texture(256,320,(c,w,h)=>{
          gradient(c,w,h,[["#6183a3","#ffe8c3"],["#b16e69","#ffd792"],["#58847d","#fce6ba"]][i]);
          c.fillStyle="#fff2c2"; c.beginPath(); c.arc(75+i*45,100,39,0,PI*2); c.fill();
          for(let j=0;j<4;j++) {
            c.fillStyle=["#846883","#555477","#364562","#193147"][j];
            c.beginPath();c.moveTo(0,h);
            for(let u=0;u<=w;u++) c.lineTo(u,173+j*37+23*Math.cos(u*.023+i+j*2));
            c.lineTo(w,h);c.fill();
          }
        }))});
        panel(x,y,z+.066,.91,1.14,mat);
        if(src) new T.TextureLoader().load(src,t=>{
          if(!l.active){t.dispose();return;}
          t.encoding=T.sRGBEncoding;
          mat.map=l.own(t); dirty=true;
        },undefined,()=>{});
      }

      const hall=m.layout.corridor.bounds, stairs=m.layout.stairs.bounds;
      const hall3=m.layout.corridor3.bounds, upper=hall.y, ceiling=hall3.y+hall3.h;
      const suite=m.rooms["bedroom:owner"].bounds, deck=m.rooms.balcony.bounds;
      const on=!!m.light.is_on, tv=!!m.media.tv_active;
      const active=["gaming","coding","watching"].includes(m.mode);
      const sleeping=m.mode==="sleeping";
      l.floorGroups[1].add(lights[0]);
      l.floorGroups[sleeping?2:1].add(lights[1]);
      lights[0].position.set(-1,3.32,4.3);
      const lampGain=m.phase==="day"?.22:m.phase==="dusk"?.72:1;
      lights[0].intensity=on?(m.light.waiting_for?.length?2.4:1.85)*lampGain:0;
      lights[1].position.set(...(sleeping?[8.6,5.3,-9]:[-12.52,2.38,5.12]));
      lights[1].intensity=(sleeping?1.32:on?1.85:0)*lampGain;
      for(const r of Object.values(m.rooms)) {
        area(r.id);
        if(r.id==="balcony") target("balcony");
        floor(r.bounds,r.id==="bathroom"?"aqua":r.id==="study"?"walnut":r.id==="kitchen"?"tile":r.id==="balcony"?"deck":"wood");
      }
      area("living_room");
      const rearX=m.rooms.entryway.bounds.x+m.rooms.entryway.bounds.w;
      const east=deck.x+deck.w, rearWidth=east-rearX;
      floor({x:rearX,y:0,z:stairs.z,w:rearWidth,d:-stairs.z},"wood");
      area("study");
      floor(hall,"wood");
      area("bathroom");
      floor(hall3,"wood");
      const front=hall3.z+hall3.d, cx=hall3.x+hall3.w/2;
      windowWall(cx,hall3.y,front,hall3.w,.94,false,true);
      strip(cx,hall3.y-.22,front+.012,hall3.w,.035);
      for(const x of [hall3.x,hall3.x+hall3.w])
        windowWall(x,hall3.y,hall3.z+hall3.d/2,hall3.d,.94,true,true);
      windowWall(stairs.x+stairs.w/2,upper,stairs.z,stairs.w,ceiling-upper);
      windowWall(suite.x,hall3.y,stairs.z+stairs.d/2,stairs.d,.95,true,true);
      windowWall(stairs.x+stairs.w/4,hall3.y,hall3.z,stairs.w/2,.95,false,true);
      area("living_room");
      windowWall(east,0,stairs.z/2,-stairs.z,upper,true);
      windowWall(0,0,stairs.z,hall.w,upper);
      area("study");
      const nook=m.layout.bookNook.bounds, cloth=l.pattern("fabric",2,1);
      for(const [a,b] of [[hall.x,nook.x],[nook.x+nook.w,east]]) {
        windowWall((a+b)/2,upper,0,b-a,.91,false,true);
        strip((a+b)/2,upper-.24,.01,b-a,.025);
      }
      function readingDeck({x,y,z,w,d}) {
        const c=x+w/2, mid=z+d/2;
        box(c,y-.14,mid,w,.28,d,walnut);
        for(const side of [x,x+w]) windowWall(side,y,mid,d,.91,true,true);
        windowWall(c,y,z+d,w,.91,false,true);
        strip(c,y-.24,z+d+.01,w,.025);
        disc(c-.28,y+.014,mid,2.1,.026,2.1,"#b5714d",cloth);
        const seat=m.layout.bookNook.anchor;
        disc(seat.x,y+.21,mid,.68,.4,.68,walnut);
        soft(seat.x,y+.48,mid,1.08,.3,.94,"#e7ae78",cloth);
        soft(seat.x,y+.8,mid-.4,1.12,.93,.26,"#d08b60",cloth,-.18);
        for(const a of [-1,1]) soft(seat.x+a*.5,y+.63,mid,.17,.42,.9,oak);
        const tx=c+.65;
        disc(tx,y+.31,mid,.12,.62,.12,brass,l.metal);
        disc(tx,y+.62,mid,.91,.09,.91,oak);
        miniature({kind:"book",color:rose},{x:tx-.17,y:y+.67,z:mid},.86);
        miniature({kind:"cup",color:ivory},{x:tx+.19,y:y+.67,z:mid},.8);
        const lamp=x+.47;
        disc(lamp,y+.06,mid,.5,.12,.5,ink);
        disc(lamp,y+.93,mid,.045,1.8,.045,brass,l.metal);
        disc(lamp,y+1.75,mid,.58,.51,.58,ivory,on?warm:cloth);
        if(on) pool(seat.x,y+.03,mid,3,2);
      }
      area("study");
      readingDeck(nook);
      for(const bay of [...m.layout.readingBays,...m.layout.emptyUpperBays]) {
        const {x,y,z,w,d}=bay.bounds, c=x+w/2, mid=z+d/2;
        area(y===upper?"study":"bathroom");
        floor(bay.bounds,"deck");
        windowWall(c,y,z,w,1,false,true);
        for(const side of [x,x+w]) windowWall(side,y,mid,d,1,true,true);
        rug(c,y,mid,4.6,3.5,teal);
        for(const a of [-1,1]) {
          const sx=c+a*1.38;
          soft(sx,y+.29,mid,1.24,.52,1.76,walnut);
          soft(sx,y+.58,mid,1.19,.2,1.73,ivory,cloth);
          soft(sx,y+.96,mid-.73,1.22,1,.28,"#eda86d",cloth,-.3);
          plant(c+a*2.46,y,z+.87,a<0?1.3:.85);
        }
        disc(c,y+.36,mid,.18,.72,.18,brass,l.metal);
        disc(c,y+.72,mid,1.25,.09,1.25,oak);
        plant(c,y+.77,mid,.4);
        miniature({kind:"book",color:rose},{x:c+.34,y:y+.77,z:mid+.12},.8);
        const bayLampX=x+w-.92, bayLampZ=z+1.15;
        disc(bayLampX,y+.78,bayLampZ,.08,1.56,.08,brass,l.metal);
        disc(bayLampX,y+1.68,bayLampZ,.5,.42,.5,ivory,warm);
        pool(bayLampX,y+.03,bayLampZ,3.4,2.4);
      }
      area("entryway");
      function westFlight(a,b,count,across) {
        const width=m.layout.westStairs.width;
        const run=across?a.x-b.x:b.z-a.z, rise=b.y-a.y, slope=Math.atan2(rise,run);
        const span=Math.hypot(run,rise);
        for(let i=0;i<count;i++) {
          const u=(i+.5)/count,x=a.x+(b.x-a.x)*u,z=a.z+(b.z-a.z)*u;
          const y=a.y+rise*(i+1)/count;
          box(x,y-.05,z,across?run/count:width,.1,across?width:run/count,walnut);
          if(i%3===0 || i===count-1) for(const side of [-.39,.39]) {
            if(across && side>0 && i===count-1) continue;
            trim(x+(across?0:side),y+.44,z+(across?side:0),.029,.89,.029);
          }
        }
        for(const side of [-1,1]) for(const h of [-.12,.4,.66,.98]) {
          const beam=h<0,t=beam?.09:h>.9?.04:.014;
          if(across && side>0 && !beam) continue;
          const offset=side*(beam?.28:.39);
          box((a.x+b.x)/2+(across?0:offset),(a.y+b.y)/2+h,(a.z+b.z)/2+(across?offset:0),
            across?span:t,beam?.16:t,across?t:span,ink,l.metal,across?0:-slope,0,across?-slope:0);
        }
      }
      const {westAscent,westStairs}=m.layout;
      const [foot,turn,landing,startWest,upperWest]=westAscent.slice(2);
      westFlight(foot,turn,westStairs.lowerSteps,false);
      area("entryway",2);
      box(landing.x,landing.y-.09,landing.z,.84,.18,.84,walnut);
      westFlight(startWest,upperWest,westStairs.upperSteps,true);
      const westEnd=hall.z-upperWest.z;
      box(upperWest.x,upper-.1,upperWest.z+westEnd/2,.86,.2,westEnd,walnut);
      box(-16.76,upper-.1,upperWest.z-.21,.44,.2,.42,walnut);
      for(const x of [-16.95,-16.16]) {
        for(const z of [-4,-2.55]) trim(x,upper+.45,z,.035,.9,.035);
        for(const h of [.38,.64,.9]) trim(x,upper+h,-3.27,.03,.03,1.5);
      }
      trim(-15.26,upper+.45,hall.z,.035,.9,.035);
      for(const h of [.38,.64,.9]) trim(-15.26,upper+h,hall.z,1.72,.035,.035);
      area("entryway");
      box(-15.59,.5,-4.41,2.44,1,.72,walnut);
      for(let i=0;i<4;i++) {
        const x=-16.49+i*.6;
        box(x,.51,-4.04,.58,.91,.04,oak);
        trim(x,.84,-4,.24,.024,.03,brass);
      }
      box(-15.59,1.66,-4.74,2.44,1.32,.06,walnut);
      box(-15.59,2.32,-4.41,2.44,.09,.72,walnut);
      plant(-15.87,1,-4.4,.68);
      plant(-15.12,1,-4.39,.42);
      strip(-15.59,2.26,-4.12,2.34,.04);
      pool(-15.6,1,-4.39,2.4,.8);
      area("living_room");
      function eastFlight(a,b,count,width) {
        const run=b.z-a.z, rise=(b.y-a.y)/count, step=run/count;
        for(let i=0;i<count;i++) {
          const y=a.y+(i+1)*rise,z=a.z+(i+.5)*step;
          box(a.x,y-.058,z,width,.116,Math.abs(step),oak);
          for(const side of [-1,1]) {
            trim(a.x+side*width*.34,y-.2,z,.07,.28,Math.abs(step));
            if(i%3===0 || i===count-1)
              trim(a.x+side*(width/2-.04),y+.44,z,.034,.88,.034);
          }
        }
        for(const side of [-1,1]) box(a.x+side*(width/2-.04),(a.y+b.y+rise)/2+.88,
          (a.z+b.z)/2,.05,.05,Math.hypot(b.y-a.y,run),ink,l.metal,-Math.atan((b.y-a.y)/run));
      }
      const {ascent,ascent3,stairs3}=m.layout;
      const {steps,width}=m.layout.stairs;
      eastFlight(ascent[2],ascent[3],steps/2,width);
      area("living_room",2);
      eastFlight(ascent[3],ascent[4],steps/2,width);
      area("bathroom");
      const {width:flightWidth,stepsPerFlight,landingDepth,bounds:shaft}=stairs3;
      eastFlight(ascent3[1],ascent3[2],stepsPerFlight,flightWidth);
      box(shaft.x+shaft.w/2,ascent3[3].y-.09,shaft.z+landingDepth/2,shaft.w,.18,landingDepth,walnut);
      eastFlight(ascent3[5],ascent3[6],stepsPerFlight,flightWidth);
      area("living_room");
      // A two-metre opening at the front connects the terrace.
      windowWall(deck.x,0,(deck.d-2)/2,deck.d-2,ceiling,true);
      pool(deck.x-.75,0,(deck.d-2)/2,1.5,deck.d-2,"#80bbff");
      for(const x of [-5.58,7.48]) trim(x,upper/2,0,.16,upper,.16);
      trim(.95,upper-.18,0,13.22,.36,.2);
      box(-2.48,.09,.04,5.98,.18,.12,walnut);
      strip(-2.48,.13,.11,5.98,.025);
      strip(.95,upper-.26,.11,13.22,.018);
      plant(7.98,0,.82,1.52);
      plant(7.05,0,.76,.68);
      rug(-.35,0,4.65,6.6,4.7,"#dbd2c3");
      flat(.05,.028,4.9,4.9,3.32,"#b36b50",l.pattern("fabric",4,3));
      contact(-2.7,.02,4.3,3.3,5);
      soft(-2.9,.32,4.4,1.6,.53,4.1,ivory,cloth);
      soft(-3.56,.79,4.4,.4,1.03,4.12,ivory,cloth);
      soft(-1.6,.36,6.13,3.46,.6,1.17,ivory,cloth);
      soft(-1.68,.89,6.57,3.6,.94,.39,ivory,cloth);
      for(let i=0;i<3;i++) {
        soft(-2.8,.65,2.99+i*1.22,1.29,.27,1.18,ivory,cloth);
        soft(-3.18,1,3+i*1.23,.36,.72,.78,[teal,rose,brass][i],cloth,0,.14,-.22);
      }
      disc(-.32,.31,4.65,1,.59,1,walnut);
      disc(-.32,.63,4.65,1.75,.1,1.75,oak);
      disc(-.32,.695,4.65,1.52,.035,1.52,ivory);
      plant(-.54,.72,4.54,.33);
      pendant(-.32,4.72,4.65,on);
      if(on){pool(-.32,.03,4.65,3.4,3);pool(-.32,.72,4.65,1.6,1.6);}
      target("tv");
      soft(-2.28,.34,.48,4.14,.61,.71,walnut);
      for(let i=0;i<3;i++) box(-3.6+i*1.32,.37,.844,1.28,.42,.04,oak);
      trim(-2.28,.83,.45,.23,.65,.2);
      box(-2.28,1.68,.5,3.33,1.88,.1,ink);
      const screen=l.basic({map:l.own(texture(512,256,(c,w,h)=>{
        gradient(c,w,h,tv?["#37368b","#f7938e","#52defa"]:["#142130","#303444","#121526"]);
        if(tv) {
          c.fillStyle=ivory; c.beginPath(); c.moveTo(236,90);c.lineTo(300,128);c.lineTo(236,166);c.fill();
        }
      }))});
      panel(-2.28,1.68,.558,3.22,1.77,screen);
      const tvMap=screen.map,titleMap=l.own(texture(512,256,()=>{}));
      const ripple=l.basic({transparent:true,depthWrite:false,blending:T.AdditiveBlending,
        map:l.own(texture(256,128,c=>{
          c.strokeStyle="#ffdfbb";
          c.lineWidth=3;
          c.shadowBlur=10;
          c.shadowColor="#ffbf89";
          for(let i=0;i<4;i++){
            c.beginPath();
            c.ellipse(128,145,74+i*26,41+i*10,0,0,2*PI);
            c.stroke();
          }
        }))});
      panel(-2.28,1.68,.565,3.22,1.77,ripple);
      if(tv) pool(-2.28,0,1.3,4,2,"#70d4ff");
      for(const x of [-4.64,.09]) {
        soft(x,.71,.52,.44,1.42,.48,ink);
        for(const y of [.42,.98]) {
          disc(x,y,.769,.34,.04,.34,brass,l.metal,PI/2);
          disc(x,y,.8,.28,.05,.28,"#171621",l.matte,PI/2);
        }
      }
      target("gallery");
      box(4.81,1.59,-.12,4.1,3.18,.14,white,l.pattern("wall",4,3));
      for(let i=0;i<3;i++) art(3.53+i*1.28,1.88,0,i,m.rooms.living_room.art[i]?.src);

      area("kitchen");
      box(-16.95,2,5.5,.12,4,11,white,l.pattern("wall",8,3));
      soft(-16.25,1.28,1.06,1.21,2.56,1.32,"#a8c7c8");
      trim(-15.62,1.01,1.06,.035,.04,1.26);
      trim(-15.6,1.66,1.54,.06,.86,.05,brass);
      box(-16.32,.49,4.22,1.19,.98,4.86,teal);
      box(-16.32,1,4.22,1.26,.12,4.94,ivory);
      for(let i=0;i<5;i++) {
        box(-15.71,.49,2.27+i*.97,.04,.84,.93,"#77a49a");
        trim(-15.66,.78,2.27+i*.97,.06,.038,.36,brass);
      }
      for(const z of [3.3,4.17]) {
        soft(-16.27,1.066,z,.86,.03,.81,ink,l.metal);
        soft(-16.27,1.083,z,.74,.025,.69,"#87a1ae",l.metal);
      }
      trim(-16.73,1.34,3.73,.075,.58,.075);
      trim(-16.49,1.6,3.73,.52,.07,.07);
      target("kitchen_island");
      const island=-9.55;
      box(island,.51,5.85,1.02,1.02,2.76,walnut);
      soft(island,1.06,5.85,1.28,.12,3,ivory);
      strip(island+.52,.09,5.85,.022,2.72);
      strip(island,.09,7.24,1,.022);
      for(const z of [4.86,5.85,6.84]) {
        disc(island+1.14,.79,z,.58,.11,.58,oak);
        for(const a of [-1,1]) for(const b of [-1,1])
          trim(island+1.14+a*.16,.37,z+b*.16,.046,.74,.046);
        trim(island+.98,.29,z,.04,.045,.41);
      }
      plant(island,1.12,6.94,.29);
      for(const z of [5.13,6.5]) {
        pendant(island,2.69,z,on);
        if(on) pool(island,1.12,z,1.25,1.56);
      }
      area("kitchen");
      target("dining_table");
      table(-12.52,0,5.12,3.1,1.55,1,walnut);
      table(-12.52,0,6.48,2.97,.58,.52);
      for(const x of [-13.56,-11.55]) {
        pendant(x,2.86,5.12,on);
        disc(x,1.04,5.39,.58,.07,.58,ivory);
        oval(x,1.16,5.39,.38,.19,.33,brass);
        disc(x,1.16,4.83,.24,.31,.24,teal);
        disc(x,1.319,4.83,.19,.01,.19,walnut);
        if(on) pool(x,1,5.12,2,1.55);
      }

      area("entryway");
      rug(-11.5,0,-4,4,2,teal);
      box(-12.6,1.57,-2.12,6.3,3.14,.14,walnut);
      target("entryway_gifts");
      const shelf=m.rooms.entryway.tabletop[2];
      table(shelf.x,0,shelf.z,3.18,.66,shelf.y);
      soft(shelf.x,1.93,shelf.z,3.18,.12,.66,oak);
      m.rooms.entryway.visible.forEach((v,i)=>{
        const p=m.rooms.entryway.tabletop[i];
        gifts(p.x,p.y,p.z,.49,v.color);
      });
      target("guestbook");
      const notes=m.guestbook.slice(-9);
      box(-10.8,1.78,-2,2.18,1.94,.12,oak);
      box(-10.8,1.78,-1.92,2,1.74,.06,ivory,notes.length?warm:l.matte);
      notes.forEach((_,i)=>box(-11.41+i%3*.6,2.33-Math.floor(i/3)*.55,-1.872,.49,.47,.02,
        [rose,teal,"#ffe896"][i%3],l.matte,0,0,.1*Math.sin(i+1)));
      if(notes.length) pool(-10.86,0,-1.53,3,2);

      area("balcony");target("balcony");
      for(const z of [deck.z,deck.z+deck.d]) {
        windowWall(deck.x+deck.w/2,0,z,deck.w,1,false,true);
        trim(east,1.58,z,.046,3.16,.046);
      }
      windowWall(east,0,deck.d/2,deck.d,1,true,true);
      plant(16.2,0,.94,1.47);plant(10,0,8.45,.96);
      table(14.9,0,7.42,1.42,2.61,.43);
      soft(14.9,.57,7.42,1.36,.23,2.5,ivory,cloth);
      soft(14.9,1,6.51,1.36,.23,1.26,teal,cloth,.88);
      for(let i=0;i<=28;i++) {
        const y=3.15-.65*Math.sin(i*PI/28), z=deck.d*i/28;
        trim(east,y,z,.023,.025,.42);
        if(i%2===0) oval(east,y-.09,z,.145,.22,.145,white,warm);
      }

      function bed(x,y,z,w,s,col,double=false) {
        contact(x,y,z,w*1.32,3.5);
        soft(x,y+.23*s,z,w,.41*s,2.55,walnut);
        soft(x,y+.5*s,z,w*.98,.25*s,2.48,ivory,cloth);
        soft(x,y+.69*s,z-1.24,w,1.28*s,.16,col,cloth);
        soft(x,y+.66*s,z+.34,w,.21*s,1.83,col,cloth);
        soft(x,y+.77*s,z-.39,w,.1*s,.29,ivory,cloth);
        for(const a of double?[-1,1]:[0])
          soft(x+a*w*.226,y+.73*s,z-.84,w*(double?.42:.81),.25*s,.52,ivory,cloth,.13);
        box(x,y+.77*s,z+.88,w,.022*s,.22,brass,cloth);
      }
      function books(x,y,z,n,s) {
        for(let i=0;i<n;i++) {
          const h=(.31+.06*(i%3))*s;
          box(x+i*.12*s,y+h/2,z,.108*s,h,.26*s,[teal,rose,ivory,blue][i%4]);
          box(x+i*.12*s,y+h*.72,z+.132*s,.096*s,.023*s,.01,brass);
        }
      }
      function sprite(map,color,size) {
        const material=l.own(new T.SpriteMaterial({map,color,transparent:true,depthWrite:false,toneMapped:false}));
        const obj=l.own(new T.Sprite(material));
        obj.visible=false;
        obj.scale.setScalar(size);
        obj.raycast=()=>{};
        l.floorGroups[1].add(obj);
        return obj;
      }
      const noteMap=l.own(texture(64,64,c=>{
        c.font="bold 54px sans-serif";
        c.fillStyle="#fff";
        c.textAlign="center";
        c.fillText("♪",32,51);
      }));
      const musicNotes=[0,1,2].map(()=>sprite(noteMap,0xffd58c,.54));
      const starpostDot=sprite(halo,0xffac32,.48);
      starpostDot.position.set(-9.84,2.59,-1.78);
      const pulse=sprite(halo,0xffcf76,1);
      pulse.material.depthTest=false;
      pulse.renderOrder=12;
      let pulseAge=1;
      l.pulseObject=id=>{
        if(l.lastPick?.id!==id) return;
        l.floorGroups[l.lastPick.floor].add(pulse);
        pulse.position.copy(l.lastPick.point);
        pulseAge=0;
        dirty=true;
      };
      const deskLamp=l.own(warm.clone()),deskPool=l.own(glow.clone());
      let studying=false,watching=false,screenTitle,music=false,musicTime=0,lampPower=0;
      l.syncSession=model=>{
        const kind=model.active_session?.session_type || model.active_session?.type;
        studying=kind==="study" || !!model.media.reading_active;
        watching=kind==="watch" || !!model.media.tv_active;
        music=!!model.media.music_active;
        for(const note of musicNotes) note.visible=music;
        starpostDot.visible=(model.scene_links?.starpost_unread || 0)>0;
        const gain=model.phase==="day" ? .22 : model.phase==="dusk" ? .72 : 1;
        lampPower=model.light.is_on ? (model.light.waiting_for?.length ? 2.4 : 1.85)*gain : 0;
        const title=watching ? model.media.tv_title || "今晚一起看" : "";
        if(title===screenTitle) return;
        screenTitle=title;
        screen.map=tvMap;
        ripple.visible=watching;
        if(!watching) return;
        const c=titleMap.image.getContext("2d");
        gradient(c,512,256,["#38294c","#af635b","#edb375"]);
        c.font="bold 37px sans-serif";
        c.textAlign="center";
        c.fillStyle=ivory;
        c.fillText(title,256,138,450);
        titleMap.needsUpdate=true;
        screen.map=titleMap;
      };
      l.animateSession=(time,dt)=>{
        const blend=1-Math.exp(-4*dt);
        const targetPower=lampPower*(watching ? .75 : studying ? .94 : 1);
        lights[0].intensity+=(targetPower-lights[0].intensity)*blend;
        deskLamp.color.lerp(studying?focusColor:warm.color,blend);
        deskPool.opacity+=((studying ? .84 : glow.opacity)-deskPool.opacity)*blend;
        if(music) {
          musicTime+=dt;
          for(let i=0;i<3;i++) {
            const t=(musicTime/4+i/3)%1, note=musicNotes[i];
            note.position.set(.1+.23*Math.sin(t*5+i),1.42+t*1.85,.84);
            note.material.opacity=.85*Math.sin(PI*t);
          }
        }
        if(starpostDot.visible) starpostDot.material.opacity=.8+.19*Math.sin(time*2.2);
        if(pulse.visible || pulseAge<.22) {
          pulseAge+=dt;
          pulse.visible=pulseAge<.22;
          pulse.scale.setScalar(.64+.8*Math.sin(PI*Math.min(1,pulseAge/.24)));
          pulse.material.opacity=.75*Math.max(0,1-pulseAge/.22);
        }
        if(watching) ripple.opacity=.24+.14*Math.sin(time*1.8);
      };
      const focusColor=new T.Color(0xffbf66);
      function library({x,y,z,w,d,h}) {
        const c=x+w/2, tz=z+d*.425;
        rug(c,y,tz+.64,4.58,4.05,"#296266");
        const covers=["#b63f39","#375387",teal,brass,ivory,"#6b3641"];
        // One instanced batch for shelf boards and individual cloth-bound spines.
        function shelves(sx,sz,length,side) {
          const block=(u,v,a,b,depth,color)=>box(sx+(side?0:u),y+v,sz+(side?u:0),
            side?depth:a,b,side?a:depth,color);
          const bays=Math.round(length/1.28), span=length/bays, pitch=(h-.39)/7;
          for(let i=0;i<=bays;i++) block(i*span-length/2,1.84,.08,3.68,.46,walnut);
          for(let row=0;row<=7;row++) {
            const base=.13+row*pitch;
            block(0,base,length,.07,.48,walnut);
            if(row===7) break;
            for(let j=0;j<bays;j++) for(let k=0;k<8;k++) {
              const seed=row*13+j*7+k*5, height=.29+(seed%6)*.029;
              block((j+.5)*span-length/2+(k-3.5)*(span-.12)/8,base+.035+height/2,
                (span-.15)/8,height,.33,covers[seed%6]);
            }
          }
        }
        target("study_desk");
        box(c,y+1.84,z,w,3.68,.08,"#422932");
        shelves(c,z+.27,w-.08,false);
        for(const a of [-1,1]) shelves(c+a*(w/2-.27),z+2.48,3.9,true);
        table(c,y,tz,3.55,1.12,.84,walnut);
        for(const a of [-1,1]) {
          const sx=c+a*.92, lx=c+a*1.39;
          for(const side of [-1,1]) {
            for(const u of [-.25,.25]) for(const v of [-.22,.22])
              box(sx+u,y+.27,tz+side*.93+v,.065,.54,.065,oak);
            soft(sx,y+.54,tz+side*.93,.68,.12,.63,oak);
            soft(sx,y+.85,tz+side*1.19,.69,.64,.1,walnut);
          }
          disc(lx,y+.87,tz,.36,.06,.36,brass,l.metal);
          disc(lx,y+1.11,tz,.043,.47,.043,brass,l.metal);
          oval(lx,y+1.36,tz,.65,.32,.41,"#478879");
          disc(lx,y+1.3,tz,.56,.05,.36,white,deskLamp);
          flat(lx,y+.865,tz,1.18,1.04,"#ffa757",deskPool);
        }
        disc(c,y+.97,tz,.1,.26,.1,brass,l.metal);
        oval(c,y+1.31,tz,.55,.55,.55,blue);
        oval(c-.09,y+1.38,tz+.21,.23,.28,.09,"#9cb678");
        oval(c+.13,y+1.22,tz+.21,.16,.16,.1,teal);
        panel(c,y+3.23,z+.53,1.82,.45,sign(l,"共享书房",ivory,"#52342b"));
      }
      area("study");
      library(m.rooms.study.bounds);

      function washroom(r) {
        const {x,y,z,w,h}=r.bounds, pearl="#fffaf2", frost=l.std({
          color:0xb8e5ee,roughness:.95,transparent:true,opacity:.42,depthWrite:false,side:T.DoubleSide});
        windowWall(x+w/2,y,z,w,h);
        for(const side of [x+.07,x+w-.07]) {
          panel(side,y+1.36,z+3.05,6,2.72,frost,PI/2);
          trim(side,y+2.72,z+3.05,.05,.06,6,brass);
        }
        const vx=x+1.85, vz=z+.55;
        soft(vx,y+.52,vz,3.15,.86,.84,oak);
        soft(vx,y+.97,vz,3.26,.13,.93,pearl);
        for(const a of [-1,1]) {
          const u=vx+a*.76;
          trim(u,y+.75,vz+.432,.46,.045,.045,brass);
          oval(u,y+1.04,vz+.06,1.17,.22,.7,pearl);
          oval(u,y+1.095,vz+.06,.94,.13,.51,"#b9d6dc");
          trim(u,y+1.22,vz-.31,.056,.4,.056,"#dae6ed");
          trim(u,y+1.42,vz-.21,.06,.06,.22,"#dae6ed");
          panel(u,y+2.23,z+.1,2.1,2.1,glow);
          disc(u,y+2.23,z+.16,1.39,.09,1.39,white,lit,PI/2);
          disc(u,y+2.23,z+.22,1.24,.05,1.24,"#aad2e1",l.metal,PI/2);
        }
        rug(vx,y,z+1.89,2.86,1.04,"#87bfc9");
        target("bathroom_tub");
        const tx=x+4.55,tz=z+4.55;
        contact(tx,y,tz,3.6,2.3);
        soft(tx,y+.44,tz,2.95,.86,1.72,pearl);
        soft(tx,y+.88,tz,3.08,.19,1.86,pearl);
        soft(tx,y+.975,tz,2.77,.036,1.54,"#7abdcf");
        soft(tx,y+1,tz,2.74,.06,1.51,"#88ecff",l.std({
          transparent:true,depthWrite:false,opacity:.65,roughness:.12}));
        const rand=random(32);
        for(let i=0;i<54;i++) {
          const a=rand()*2*PI, radius=.5+rand()*.48, size=.09+rand()*.2;
          oval(tx+1.22*radius*Math.cos(a),y+1.04+rand()*.1,tz+.61*radius*Math.sin(a),
            size,size,size,pearl);
        }
        const chrome="#d4e4ee";
        trim(tx+1.45,y+.7,tz,.09,1.4,.09,chrome);
        trim(tx+1.24,y+1.4,tz,.5,.09,.1,chrome);
        trim(tx+1.02,y+1.33,tz,.09,.18,.1,chrome);
        area("bathroom");
        rug(tx,y,tz+1.48,2.38,.89,"#508ea3");
        const wx=x+w-.76,wz=z+2.08;
        soft(wx,y+.66,wz,1.18,1.32,1.06,pearl);
        for(const [diam,offset,col] of [[.87,.54,ink],[.72,.6,blue],[.56,.65,"#25405b"]])
          disc(wx,y+.57,wz+offset,diam,.08,diam,col,l.metal,PI/2);
        trim(wx+.24,y+1.14,wz+.54,.43,.13,.04);
        disc(wx-.31,y+1.14,wz+.54,.17,.08,.17,brass,l.metal,PI/2);
        trim(x+.25,y+1.72,z+3.9,.06,.06,1.78,brass);
        for(const a of [-1,1]) {
          trim(x+.15,y+1.72,z+3.9+a*.86,.24,.06,.06,brass);
          soft(x+.26,y+1.23,z+3.9+a*.39,.1,1.06,.69,a<0?rose:ivory,cloth);
        }
        plant(x+1.02,y,z+6.77,.95);
        plant(wx,y+1.32,wz,.41);
      }
      area("bathroom");
      washroom(m.rooms.bathroom);

      const states={open:"#84efbe",ajar:"#ffd27c",sleeping:"#91abff",dnd:"#ff706b"};
      const bedrooms=Object.values(m.rooms).filter(r => r.cid && r.cid !== "owner");
      const indicators=new Map();
      l.syncDoors=model=>{
        for(const [id,material] of indicators) {
          const room=model.rooms[id];
          const status=room.source?.door_state || model.pets.find(p=>p.cid===room.cid)?.door_state;
          material.color.set(states[status] || states.open);
        }
      };
      for(const [i,r] of bedrooms.entries()) {
        area(r.id);
        const {x,y,z,w}=r.bounds,s=r.scale,c=x+w/2;
        // Set back the screen only. Keep the full floor and the shared doorway axis.
        const setback=r.stagger ?? 0;
        const d=r.bounds.d-setback,end=z+d;
        const wall=l.pattern("wall",3,3);
        box(c,y+.61,z,w,1.22,.12,white,wall);
        windowWall(c,y+1.22,z,w,r.bounds.h-1.22);
        trim(c,y+1.22,z+.06,w,.076,.22,brass);
        // Shared cutaway partitions taper towards the aisle.
        box(x,y+2,z+1.32,.09,4,2.64,white,wall);
        box(x,y+.47,z+(d+2.64)/2,.09,.94,d-2.64,r.color);
        trim(x,y+.95,z+(d+2.64)/2,.11,.04,d-2.64,brass);
        rug(c,y,z+4.96,Math.min(5,w*.59),3.65,r.color);
        bed(x+w*.25,y,z+2.125,1.35*s,s,r.color);
        const lampColor=["#ffb158","#ffcfaf","#ffdc87","#fff0ca"][i%4];
        const lx=x+w*.25+.99*s;
        disc(lx,y+.27*s,z+1.75,.47*s,.54*s,.47*s,walnut);
        disc(lx,y+.74*s,z+1.75,.05*s,.42*s,.05*s,brass,l.metal);
        disc(lx,y+.97*s,z+1.75,.43*s,.36*s,.43*s,lampColor,on?lit:cloth);
        if(on) pool(lx,y,z+1.75,1.8*s,1.7*s,lampColor);
        // Wall relief in the existing opaque batches.
        const ax=x+.085, az=z+1.55;
        box(ax,y+2.28,az,.08,1.33,1.04,walnut);
        box(ax+.05,y+2.28,az,.03,1.22,.93,ivory);
        disc(ax+.08,y+2.51,az+.16*(i%2?1:-1),.41,.025,.41,lampColor,l.matte,0,0,PI/2);
        for(let j=0;j<3;j++) box(ax+.09,y+1.98+.085*Math.sin(i+j),az+(j-1)*.27,
          .024,.35+.12*Math.cos(i+j),.24,[rose,oak,walnut][(i+j)%3]);
        const desk=x+w*.75;
        table(desk,y,z+1.23,1.45*s,.75,.86,walnut);
        books(desk-.52*s,y+.86,z+1.16,4,s);
        plant(desk+.41*s,y+.86,z+1.18,.31*s);
        disc(desk,y+.26,z+2,.12*s,.52,.12*s,ink);
        soft(desk,y+.54,z+2,.66*s,.14,.58,r.color,cloth);
        const gap=.64*s;
        const wing=w/2-gap-.07*s;
        for(const side of [-1,1]) {
          const mid=c+side*(gap+.07*s+wing/2);
          for(const h of [.08,1.14]) box(mid,y+h,end,wing,.08,.105,walnut);
          const count=Math.ceil(wing/.19);
          for(let j=0;j<count;j++)
            box(mid+wing*((j+.5)/count-.5),y+.61,end,.052*s,1.04,.078,oak);
          const beamHeight=2.84+setback*.56;
          box(mid,y+beamHeight,end,wing,.14,.28,walnut);
          trim(mid+side*(wing/2-.04*s),y+beamHeight/2,end,.06*s,beamHeight,.08);
        }
        for(const a of [-1,1]) trim(c+a*gap,y+1.16,end,.068*s,2.32,.09);
        trim(c,y+2.32,end,2*gap+.07*s,.09,.1);
        const indicator=l.basic({});
        indicators.set(r.id,indicator);
        oval(c+gap,y+2.33,end+.06,.16*s,.16,.13,white,indicator);
        panel(c,y+2.53,end,1.27*s,.32,sign(l,r.label,ivory));
        if(w>8) plant(x+.62,y,z+.79,1);
      }
      for(const hallLevel of [hall,hall3]) {
        const right=bedrooms.find(r=>r.bounds.y===hallLevel.y && Math.abs(r.bounds.x+r.bounds.w-stairs.x)<.001);
        if(right) area(right.id);
        if(right) windowWall(stairs.x,hallLevel.y,(stairs.z+hallLevel.z)/2,hallLevel.z-stairs.z,.95,true,true);
      }

      area("bedroom:owner");
      windowWall(suite.x+suite.w/2,upper,suite.z,suite.w,suite.h);
      windowWall(east,upper,suite.z+suite.d/2,suite.d,suite.h,true);
      trim(suite.x+suite.w/2,hall3.y,suite.z,suite.w,.1,.12);
      trim(east,hall3.y,suite.z+suite.d/2,.12,.1,suite.d);
      box(suite.x+.05,upper+2,-8.75,.1,4,4.5,white,l.pattern("wall",4,3));
      rug(12.25,upper,-6.75,7.54,5.37,"#65798f");
      bed(9.92,upper,-9.03,2.38,1,"#426077",true);
      table(8.31,upper,-9.63,.77,.72,.61);
      disc(8.31,upper+.91,-9.63,.07,.6,.07,brass,l.metal);
      disc(8.31,upper+1.21,-9.63,.52,.41,.52,white,sleeping?warm:cloth);
      if(sleeping) pool(8.57,upper+.025,-9,2.5,3);
      for(let i=0;i<5;i++) {
        const y=upper+.08+i*.58;
        box(8.88,y,-2.89,2.42,.09,.5,walnut);
        if(i<4) books(7.84,y+.05,-2.87,6+i*2,1);
      }
      for(const x of [7.71,10.05]) box(x,upper+1.24,-2.89,.09,2.46,.51,walnut);
      plant(9.63,upper+2.45,-2.9,.48);
      panel(8.86,upper+1.91,-2.6,1.86,.46,sign(l,"有事喊我",brass));
      target("owner_pc");
      table(14.83,upper,-10.12,3.53,1.06,.86,"#492e2a");
      table(16.13,upper,-8.73,.93,1.72,.86,"#492e2a");
      const monitor=l.basic({map:l.own(texture(256,128,(c,w,h)=>{
        gradient(c,w,h,active?["#132763","#265aad","#79eeff"]:["#111827","#293443"]);
        if(!active) return;
        c.fillStyle="#b9faff";
        if(m.mode==="coding") {
          for(let i=0;i<11;i++) c.fillRect(12+14*(i%3),11+i*10,55+(i*37)%132,3);
        } else if(m.mode==="watching") {
          c.beginPath();c.moveTo(112,40);c.lineTo(151,64);c.lineTo(112,88);c.fill();
        } else {
          c.fillRect(110,63,36,2);c.fillRect(127,46,2,36);
          c.beginPath();c.arc(128,64,27,0,2*PI);c.strokeStyle=ivory;c.stroke();
        }
      }))});
      const curved=geometry("monitor",()=>new T.CylinderGeometry(2.35,2.35,.74,28,1,true,PI-.33,.66));
      monitor.side=T.DoubleSide;
      for(const a of [-1,1]) {
        const x=14.82+a*.79;
        trim(x,upper+1.16,-10.35,.08,.6,.1);
        trim(x,upper+.89,-10.32,.57,.06,.31);
        // Backing and screen share the same arc, with a small depth offset.
        l.put(curved,x,upper+1.51,-8.02,1,1.09,1.018,ink,l.matte);
        l.put(curved,x,upper+1.51,-8.02,1,1,1,white,monitor);
      }
      soft(14.73,upper+.9,-9.81,1.28,.064,.32,ink);
      for(let i=0;i<4;i++) box(14.73,upper+.934,-9.92+i*.073,1.16,.01,.034,active?"#76d8ff":blue);
      oval(15.67,upper+.94,-9.84,.16,.1,.23,ivory);
      if(active) pool(14.85,upper+.087+.86,-9.99,3.65,1.33,"#4ccaff");
      disc(14.73,upper+.12,-8.93,.85,.09,.85,ink,l.metal);
      disc(14.73,upper+.36,-8.93,.12,.53,.12,brass,l.metal);
      const seat=new T.Group();
      seat.position.set(14.73,upper,-8.93);
      l.floorGroups[2].add(seat);
      for(const [x,y,z,w,h,d] of [[0,.61,0,.86,.19,.82],[0,1.17,.38,.87,1.23,.19],
        [0,1.68,.26,.57,.26,.18],[-.43,.87,0,.1,.25,.59],[.43,.87,0,.1,.25,.59]]) {
        const part=new T.Mesh(rounded,l.metal);
        part.position.set(x,y,z);part.scale.set(w,h,d);part.userData.hit=l.hit;
        seat.add(part);
      }
      chair=active?seat:null;
      area("bedroom:owner");
      plant(16.53,upper,-3.08,.68);

      // Local coordinates keep catalog pieces proportional in narrow bedrooms.
      function furnish(id,{x,y,z,scale:s}) {
        const piece=fn=>(a,b,c,w,h,d,col,mat,...rot)=>
          fn(x+a*s,y+b*s,z+c*s,w*s,h*s,d*s,col,mat,...rot);
        const B=piece(box),S=piece(soft),D=piece(disc),O=piece(oval);
        const stand=(w,d,h)=>table(x,y,z,w*s,d*s,h*s,walnut);
        switch(id) {
          case "projector":
            stand(.9,.7,.64);
            S(0,.78,0,.79,.29,.56,ivory);
            D(.19,.78,-.29,.2,.07,.2,ink,l.metal,PI/2);
            D(.19,.78,-.33,.14,.02,.14,"#8fdfff",tv?lit:l.matte,PI/2);
            break;
          case "record_player":
            stand(1.34,.83,.84);
            B(0,.93,0,1.2,.18,.76,oak);
            D(-.12,1.04,0,.69,.045,.69,ink);
            D(-.12,1.07,0,.23,.02,.23,rose);
            B(.28,1.12,0,.046,.05,.58,brass,l.metal,0,-.34);
            break;
          case "floor_lamp": case "star_light": {
            const star=id==="star_light",h=star?1.16:1.95;
            D(0,.05,0,.43,.1,.43,ink);
            D(0,h/2,0,.05,h,.05,brass,l.metal);
            if(star) for(let i=0;i<3;i++) O(0,h,0,.12,.51,.12,white,warm,0,0,i*PI/3);
            else D(0,h,0,.67,.53,.67,ivory,on?warm:cloth);
            if(on || star) pool(x,y+.02,z,1.6*s,1.6*s);
            break;
          }
          case "beanbag": case "pillow_corner": {
            const k=id==="beanbag"?1.48:.86;
            O(0,.27,0,k,.55,k,teal,cloth);
            S(0,.54,-k*.27,k*.78,.63,.37,rose,cloth,-.34);
            S(.06,.56,.06,k*.45,.28,.31,ivory,cloth);
            break;
          }
          case "boardgame_table":
            stand(1.26,1,.65);
            B(0,.68,0,.89,.06,.89,ivory);
            for(let i=0;i<16;i++) D((i%4-1.5)*.2,.75,(Math.floor(i/4)-1.5)*.2,.14,.08,.14,[teal,rose,ink,brass][i%4]);
            break;
          case "casserole":
            stand(.97,.9,.89);
            D(0,1.1,0,.75,.42,.75,rose);
            O(0,1.31,0,.77,.19,.77,ivory);
            D(0,1.44,0,.15,.12,.15,walnut);
            B(0,1.19,0,.96,.08,.14,rose);
            break;
          case "oven":
            stand(1.26,.84,.84);
            S(0,1.28,0,1.19,.89,.82,teal);
            B(0,1.22,.42,1,.5,.02,ink);
            B(0,1.45,.49,.92,.055,.09,brass);
            for(const a of [-1,1]) D(a*.4,1.61,.44,.12,.07,.12,ivory,l.metal,PI/2);
            break;
          case "coffee_corner":
            stand(1.2,.87,.93);
            S(0,1.34,-.18,.89,.82,.42,ink);
            S(0,1.68,0,.91,.21,.69,brass,l.metal);
            D(0,1.48,.17,.13,.19,.13,ink);
            D(0,1.09,.21,.29,.32,.29,ivory);
            break;
          case "snack_basket":
            D(0,.16,0,.68,.32,.68,oak);
            for(let i=0;i<6;i++) O(.21*Math.sin(i),.34,.21*Math.cos(i),.23,.26,.23,[rose,brass,teal][i%3]);
            break;
          case "drying_rack":
            for(const a of [-1,1]) B(a*.69,.86,0,.06,1.72,.08,ink);
            B(0,1.71,0,1.55,.06,.08,brass);
            for(let i=0;i<3;i++) S((i-1)*.43,1.31,0,.39,.83,.12,[rose,teal,ivory][i],cloth);
            break;
          case "succulent_shelf":
            for(const a of [-1,1]) B(a*.54,.52,0,.06,1.04,.46,walnut);
            for(let i=0;i<2;i++) {
              B(0,.19+i*.71,0,1.23,.08,.5,oak);
              for(const a of [-1,0,1]) plant(x+a*.36*s,y+(.23+i*.71)*s,z,.32*s);
            }
            break;
          case "hanging_chair":
            D(0,.06,0,1.17,.11,1.17,ink);
            B(0,1.26,-.54,.07,2.52,.07,ink);
            B(0,2.5,-.22,.07,.07,.72,ink);
            D(0,2.26,0,.04,.48,.04,brass);
            O(0,1.26,-.29,1.24,1.63,.53,oak);
            O(0,.71,0,1.26,.42,1.14,ivory,cloth);
            break;
          case "study_desk":
            stand(1.61,.76,.78);
            books(x+.57*s,y+.78*s,z-.19*s,2,s);
            break;
          case "humidifier":
            S(0,.32,0,.46,.64,.46,ivory);
            D(0,.65,0,.24,.04,.24,teal);
            O(0,.87,0,.16,.44,.15,white,l.glass);
            break;
          case "mirror_rack":
            B(0,1,0,.34,2,1,walnut);
            B(-.18,1.1,0,.03,1.65,.82,"#bed9ec",l.metal);
            B(0,.16,0,.41,.32,1.08,oak);
            break;
          case "display_case":
            for(let i=0;i<=3;i++) B(0,.1+i*.44,0,.92,.07,.51,walnut);
            for(const a of [-1,1]) B(a*.43,.75,0,.05,1.36,.49,brass);
            for(let i=0;i<3;i++) gifts(x,y+(.14+i*.44)*s,z,.31*s,[rose,blue,teal][i]);
            B(0,.76,.26,.88,1.32,.02,white,l.glass);
            break;
        }
      }
      function miniature(v,{x,y,z},s) {
        const col=v.color;
        switch(v.kind) {
          case "bath":
            if(/吹风机/.test(v.name)) {
              soft(x,y+.13*s,z,.08*s,.26*s,.09*s,col);
              disc(x,y+.26*s,z,.16*s,.3*s,.16*s,ivory,l.matte,0,0,PI/2);
              disc(x+.16*s,y+.26*s,z,.12*s,.04*s,.12*s,ink,l.matte,0,0,PI/2);
            } else {
              soft(x-.065*s,y+.15*s,z,.16*s,.3*s,.17*s,col);
              disc(x-.065*s,y+.32*s,z,.09*s,.08*s,.09*s,brass);
              trim(x-.04*s,y+.37*s,z,.14*s,.03*s,.04*s);
              disc(x+.108*s,y+.08*s,z,.155*s,.16*s,.155*s,ivory);
              oval(x+.108*s,y+.195*s,z,.042*s,.085*s,.042*s,white,warm);
            }
            break;
          case "plant": plant(x,y,z,.24*s);break;
          case "book": case "art":
            for(let i=0;i<3;i++) box(x,y+(.04+i*.08)*s,z,.3*s,.076*s,.24*s,[teal,ivory,col][i],l.matte,0,i*.16);
            break;
          case "music": case "cake": case "cup": {
            const h=v.kind==="cup"?.32:v.kind==="cake"?.19:.06;
            disc(x,y+h*s/2,z,.27*s,h*s,.27*s,v.kind==="music"?ink:col);
            disc(x,y+(h+.01)*s,z,.19*s,.02*s,.19*s,v.kind==="cup"?walnut:ivory);
            break;
          }
          case "toy": case "game":
            oval(x,y+.14*s,z,.32*s,.27*s,.25*s,col);
            for(const a of [-1,1]) oval(x+a*.1*s,y+.26*s,z,.1*s,.12*s,.09*s,ink);
            break;
          default:gifts(x,y,z,.31*s,col);
        }
      }
      l.markers=[];
      for(const r of Object.values(m.rooms)) {
        area(r.id);
        const ids=new Set(r.furniture.map(f=>f.item_id));
        for(const id of ids) {
          const p=window.CityLifeHomeLayout.furnitureSlot(r,id);
          if(!p) continue;
          l.hit={...l.hit,type:"furniture",itemId:id,item_id:id};
          furnish(id,p);
        }
        area(r.id);
        const entry=r.id==="entryway",s=r.scale;
        const [,,center,,right]=r.tabletop;
        if(!entry && r.visible.length) {
          const side=!!r.cid;
          table(center.x,r.bounds.y,center.z,(side?.56:2.24)*s,(side?2.24:.56)*s,.78*s);
          r.visible.forEach((v,i)=>{
            l.hit={...l.hit,type:"item",index:i,item:v};
            miniature(v,r.tabletop[i],s);
          });
        }
        if(r.overflowCount) l.markers.push({room:r.id,roomId:r.id,count:r.overflowCount,
          position:new T.Vector3(right.x,right.y+.63*s,right.z)});
      }
      installTraces(l,m);
      return l;
    }

    const layout=window.CityLifeHomeLayout;
    let view=layout.cameras.overview,yawOffset=0,zoom=1,signature="",climate="";
    const outline=new T.BufferGeometry();
    const edge=new T.LineBasicMaterial({color:0xffdc88,toneMapped:false,depthTest:false,transparent:true});
    highlight=new T.LineLoop(outline,edge);
    highlight.renderOrder=10;
    highlight.visible=false;
    let floorFilter="all",maxFloor=3;
    function selectRoom(id) {
      selected=id;
      const b=model?.rooms[id]?.bounds;
      highlight.removeFromParent();
      highlight.visible=!!b;
      if(b) house.floorGroups[model.rooms[id].floor].add(highlight);
      if(b) {
        const {x,y,z,w,d}=b;
        outline.setFromPoints([[x,z],[x+w,z],[x+w,z+d],[x,z+d]].map(([a,c])=>new T.Vector3(a,y+.045,c)));
        outline.computeBoundingSphere();
      }
      dirty=true;
    }
    function setFloorFilter(level="all") {
      floorFilter=level==="all" ? "all" : Number(level) || 3;
      maxFloor=floorFilter==="all" ? 3 : floorFilter;
      if(!house) return;
      house.floorGroups.forEach((group,floor)=>{group.visible=floor<=maxFloor;});
      renderer.shadowMap.needsUpdate=true;
      dirty=true;
    }
    let transition;
    function projectView() {
      transition=null;
      const aspect=width/height;
      const {x,y,z}=view.target,p=view.pitch*rad,a=(view.yaw+yawOffset)*rad;
      // Fit the projected box on both axes, even at the limits of the yaw control.
      let span=view.span*Math.max(1,aspect*.68);
      if(view.extent) {
        const [w,h,d]=view.extent, sin=Math.abs(Math.sin(a)),cos=Math.abs(Math.cos(a));
        const projectedHeight=h*Math.cos(p)+(d*cos+w*sin)*Math.sin(p);
        span=Math.max(view.span,(w*cos+d*sin)*1.055,projectedHeight*aspect*1.055);
      }
      const halfX=span/(2*zoom),halfY=halfX/aspect;
      Object.assign(camera,{left:-halfX,right:halfX,top:halfY,bottom:-halfY});
      const dist=Math.max(32,view.span*1.7);
      camera.position.set(x+dist*Math.cos(p)*Math.sin(a),y+dist*Math.sin(p),z+dist*Math.cos(p)*Math.cos(a));
      camera.lookAt(x,y,z);
      camera.updateProjectionMatrix();
      camera.updateMatrixWorld();
      dirty=true;
    }
    function cameraState() {
      return {position:camera.position.clone(),rotation:camera.quaternion.clone(),span:camera.right};
    }
    function animateCamera(dt) {
      const {from,to}=transition;
      transition.elapsed+=dt;
      const t=T.MathUtils.smoothstep(transition.elapsed,0,.32);
      camera.position.lerpVectors(from.position,to.position,t);
      camera.quaternion.slerpQuaternions(from.rotation,to.rotation,t);
      camera.right=T.MathUtils.lerp(from.span,to.span,t);
      camera.top=camera.right*height/width;
      camera.left=-camera.right;
      camera.bottom=-camera.top;
      camera.updateProjectionMatrix();
      camera.updateMatrixWorld();
      if(t===1) transition=null;
    }
    function setCamera(value="overview",offset=0,magnification=1,smooth=false) {
      const from=smooth && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches && cameraState();
      view=typeof value==="string"?layout.cameras[value] ||
        (model?.rooms[value]?layout.focusRoom(model.rooms[value]):layout.cameras.overview):value;
      yawOffset=clamp(offset,-25,25);
      zoom=clamp(magnification,.65,2.5);
      projectView();
      if(from) {
        transition={from,to:cameraState(),elapsed:0};
        animateCamera(0);
      }
    }
    function resize(w=canvas.clientWidth,h=canvas.clientHeight) {
      if(disposed) return;
      width=Math.max(1,Math.round(w));height=Math.max(1,Math.round(h));
      dpr=Math.min(window.devicePixelRatio||1,fps===20?1:1.5);
      renderer.setPixelRatio(dpr);
      renderer.setSize(width,height,false);
      projectView();
    }
    function setQuality(mode) {
      fps=mode==="quality"?30:20;
      renderer.shadowMap.enabled=fps===30;
      sun.shadow.mapSize.set(1024,1024);
      renderer.shadowMap.needsUpdate=true;
      resize(width,height);
    }
    function atmosphere(phase,kind) {
      if(climate===phase+"/"+kind) return;
      if(!city || climate.split("/")[0]!==phase) {
        city?.dispose();
        city=skyline(phase);
      }
      climate=phase+"/"+kind;
      const day=phase==="day",dusk=phase==="dusk",clear=kind==="clear";
      renderer.toneMappingExposure=day?.84:dusk?.96:1.06;
      skyLight.color.set(day?0xe6eef6:dusk?0xffdeec:0xb4cbff);
      skyLight.intensity=day?.72:dusk?.98:.94;
      sun.color.set(day?0xffecd2:dusk?0xffb478:0x94baff);
      sun.intensity=(day?.92:dusk?1.08:.62)*(clear?1:.74);
      scene.fog.density=day?(clear?.0036:.0052):(clear?.006:kind==="cloudy"?.009:.011);
      weather?.dispose();
      weather=null;
      if(kind==="snow" || kind==="rain") {
        weather=layer();
        const snow=kind==="snow",rand=random(74);
        const mat=weather.basic({transparent:true,opacity:snow?.8:.43,depthWrite:false});
        for(let i=0;i<280;i++) {
          const side=i%2;
          const x=side?17.5+rand()*4:rand()*34-17,z=side?rand()*22-11:-11.5-rand()*5;
          weather.put(cube,x,rand()*28-7,z,snow?.052:.018,snow?.052:.37,.02,0xd8edff,mat,0,0,snow?0:-.13);
        }
        weather.finish();
      }
      dirty=true;
    }
    function setModel(m) {
      if(disposed) return;
      model=m;
      atmosphere(m.phase,m.weather);
      // Vitals polls must not invalidate the static meshes or in-flight art.
      const key=JSON.stringify([m.home_theme,m.mode,!!m.light.is_on,!!m.light.waiting_for?.length,!!m.media.tv_active,
        Math.min(9,m.guestbook.length),m.rooms.living_room.art.slice(0,3).map(a=>a.src),
        Object.values(m.rooms).map(r=>[r.id,r.label,r.overflowCount,
          r.furniture.map(f=>f.item_id),r.visible.map(v=>[v.name,v.kind,v.color])])]);
      if(key!==signature) {
        const theme=Object.hasOwn(THEMES,m.home_theme) ? THEMES[m.home_theme] : THEMES.warm_wood;
        const next=buildHouse(m,theme);
        for (const lamp of lights) lamp.color.set(theme.lamp);
        house?.dispose();
        house=next;
        setFloorFilter(floorFilter);
        signature=key;
        selectRoom(selected);
        renderer.shadowMap.needsUpdate=true;
      }
      house.syncDoors(m);
      house.syncTraces(m.scene_traces,m.active_session);
      house.syncSession(m);
      const lampGain=m.phase==="day"?.22:m.phase==="dusk"?.72:1;
      const on=!!m.light.is_on, sleeping=m.mode==="sleeping";
      lights[1].intensity=(sleeping?1.32:on?1.85:0)*lampGain;
      house.accent.visible=m.phase!=="day";
      dirty=true;
    }
    function pick(x,y) {
      if(!house || disposed || lost) return null;
      cursor.set(x/width*2-1,1-y/height*2);
      ray.setFromCamera(cursor,camera);
      const roots=house.floorGroups.filter(group=>group.visible);
      for(const actor of actorRoot.children)
        if(actor.visible) roots.push(actor);
      for(const h of ray.intersectObjects(roots,true)) {
        const {object:o,instanceId:i}=h;
        if(o===highlight || !o.visible) continue;
        if(o.userData.cid) {
          if(o.userData.cid==="owner") {
            const room=model.owner_actor?.zone_id || "bedroom:owner";
            return {type:"owner",room,roomId:room};
          }
          const cid=o.userData.cid,room=model.pets.find(p=>p.cid===cid)?.roomId;
          return {type:"pet",cid,room,roomId:room};
        }
        if(o.material.transparent) continue;
        const hit=o.userData.hits?.[i] || o.userData.pick || o.userData.hit;
        if(hit) house.lastPick={id:hit.type,floor:hit.floor ?? 1,point:h.point};
        if(hit) return hit.type==="item"?{...hit,item:model.rooms[hit.room].visible[hit.index]}:hit;
      }
      return null;
    }
    function render(dt=0) {
      if(disposed || lost || !model || document.hidden) return last;
      elapsed+=clamp(Number(dt)||0,0,.25);
      const interval=1/fps;
      if(!dirty && elapsed+1e-8<interval) return last;
      const step=elapsed;
      elapsed=0;dirty=false;
      time+=step;
      house.animateTraces(time);
      house.animateSession(time,step);
      if(transition) animateCamera(step);
      if(chair) chair.rotation.y=.16*Math.sin(time*1.1);
      if(weather) weather.root.position.y=-(time*(model.weather==="snow"?.62:5)%10);
      companion.update(model,step,camera,maxFloor);
      ownerActor?.update(model,step,camera,maxFloor);
      renderer.render(scene,camera);
      const exactFloor=floorFilter==="all" ? null : floorFilter;
      const anchors=companion.getScreenAnchors(camera,width,height,exactFloor),overflowMarkers=[];
      const owner=ownerActor?.getScreenAnchor(camera,width,height,exactFloor);
      if(owner) anchors.push({...owner,isOwner:true});
      for(const marker of house.markers) {
        if(exactFloor!==null && model.rooms[marker.room].floor!==exactFloor) continue;
        vector.copy(marker.position).project(camera);
        if(Math.max(Math.abs(vector.x),Math.abs(vector.y),Math.abs(vector.z))<=1)
          overflowMarkers.push({...marker,x:(1+vector.x)*width/2,y:(1-vector.y)*height/2});
      }
      const {calls,triangles}=renderer.info.render;
      last={anchors,overflowMarkers,stats:{drawCalls:calls,triangles,fps,dpr}};
      return last;
    }
    function contextLost(event) {
      event.preventDefault();
      lost=true;
      lostCallback?.(event);
    }
    function contextRestored() {
      lost=false;
      renderer.shadowMap.needsUpdate=true;
      dirty=true;
    }
    function dispose() {
      if(disposed) return;
      disposed=true;
      canvas.removeEventListener("webglcontextlost",contextLost);
      canvas.removeEventListener("webglcontextrestored",contextRestored);
      ownerActor?.dispose();
      companion.dispose();
      house?.dispose(); city?.dispose(); weather?.dispose();
      scene.background=null;
      scene.clear();
      sun.shadow.dispose();
      outline.dispose();edge.dispose();
      for(const cache of [geometries,shared]) {
        cache.forEach(resource=>resource.dispose());
        cache.clear();
      }
      renderer.dispose();
      house=city=weather=chair=model=lostCallback=null;
    }
    canvas.addEventListener("webglcontextlost",contextLost);
    canvas.addEventListener("webglcontextrestored",contextRestored);
    setQuality(options.quality);
    resize();
    return {setFloorFilter,getFloorFilter:()=>floorFilter,setModel,update:setModel,setQuality,setCamera,selectRoom,setSelected:selectRoom,
      focusRoom:id=>setCamera(id),triggerHop:companion.triggerHop,showSpeechBubble:companion.showSpeechBubble,
      setTheaterCue:companion.setTheaterCue,clearTheaterCue:companion.clearTheaterCue,
      setOwnerVisible(value){ownerActor?.setEnabled(value);dirty=true;},
      triggerOwnerWave(){ownerActor?.triggerWave();dirty=true;},
      pick,pulseObject:id=>house?.pulseObject(id),render,resize,dispose,
      onContextLost:callback=>{lostCallback=callback;}};
  }
  window.CityLifeHomeRenderer = { create };
})();
