(() => {
  "use strict";
  const poses = new Set(["idle","computer","sit","study","sleep","happy"]);
  const seats = new Map([
    ["living_room", ["sofa", .64]], ["study", ["desk", .55]],
    ["kitchen", ["island", .79]], ["bedroom:owner", ["desk", .68]]
  ]);
  function painted(T, draw) {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 128;
    draw(canvas.getContext("2d"));
    const texture = new T.CanvasTexture(canvas);
    texture.encoding = T.sRGBEncoding;
    return texture;
  }

  function create(scene, T=window.THREE) {
    const loader = new T.TextureLoader();
    const textures = new Map();
    const fallback = painted(T, c => {
      c.fillStyle = "#dfb795";
      c.beginPath();
      c.arc(64, 40, 33, 0, Math.PI*2);
      c.fill();
      c.beginPath();
      c.ellipse(64, 92, 29, 35, 0, 0, Math.PI*2);
      c.fill();
    });
    const shade = painted(T, c => {
      const g = c.createRadialGradient(64,64,0,64,64,64);
      g.addColorStop(0,"rgba(31,19,39,.62)");
      g.addColorStop(1,"rgba(31,19,39,0)");
      c.fillStyle = g;
      c.fillRect(0,0,128,128);
    });
    const plane = new T.PlaneGeometry(1,1);
    const shadow = new T.Mesh(plane, new T.MeshBasicMaterial({map:shade,transparent:true,depthWrite:false}));
    shadow.rotation.x = -Math.PI/2;
    shadow.position.y = .045;
    shadow.scale.set(1.22,.64,1);
    const card = new T.Mesh(plane, new T.MeshBasicMaterial({
      map:fallback, alphaTest:.35, transparent:true, side:T.DoubleSide, depthWrite:false, toneMapped:false
    }));
    card.userData.cid = "owner";
    const group = new T.Group();
    group.visible = false;
    group.add(shadow,card);
    scene.add(group);
    const target = new T.Vector3();
    let enabled=true, disposed=false, wave=0, clock=0, session=null, floor=2, state="", bubble="";

    function request(key) {
      if (textures.has(key)) return;
      textures.set(key,null);
      loader.load("poses/owner/"+key+".png", texture => {
        if (disposed) return texture.dispose();
        texture.encoding = T.sRGBEncoding;
        textures.set(key,texture);
      }, undefined, () => {
        // Keep the miss cached so a missing custom pose never causes per-frame retries.
      });
    }
    function setEnabled(value) {
      enabled = !!value;
      if (!enabled) group.visible = false;
    }
    function triggerWave() {
      if (!disposed && enabled) wave = 2;
    }
    function update(model, dt, camera, maxFloor=3) {
      if (disposed) return;
      const actor = model.owner_actor;
      const zone = actor?.zone_id || "bedroom:owner";
      const room = model.layout?.byId?.[zone] || model.rooms?.[zone];
      const next = actor?.in_session ? model.active_session?.id || actor.activity || zone : null;
      if (next && session !== next) triggerWave();
      session = next;
      const elapsed = Math.max(0, Number(dt) || 0);
      clock += elapsed;
      wave = Math.max(0, wave-elapsed);
      floor = room?.floor;
      group.visible = !!(enabled && actor?.visible && room && floor <= (parseInt(maxFloor,10) || 3));
      if (!group.visible) return;

      state = poses.has(actor.pose) ? actor.pose : "idle";
      const sleeping = state === "sleep";
      const [key,lift] = sleeping ? ["bed",0] : session || state==="computer"
        ? seats.get(zone) || ["rug",0] : ["rug",0];
      const point = room.ownerSeat || room.anchors[key];
      group.position.copy(point);
      group.scale.setScalar(room.scale || 1);
      shadow.visible = !sleeping;
      const waving = !sleeping && wave>0;
      request("idle");
      request(state);
      if (waving) request("happy");
      const map = (waving && textures.get("happy")) || textures.get(state) || textures.get("idle") || fallback;
      card.material.map = map;
      const ratio = map.image.width / map.image.height;
      const height = Math.min(sleeping ? 1.56 : 1.78, 1.85/ratio);
      const breath = state==="idle" ? .016*Math.sin(clock*2) : 0;
      card.scale.set(height*ratio,height*(1+breath),1);
      if (sleeping) {
        card.rotation.set(-Math.PI/2 + .32, 0, 0);
        card.position.set(0,.98,.16);
      } else {
        card.quaternion.copy(camera.quaternion);
        if (waving) card.rotateZ(.06*Math.sin(wave*10));
        card.position.set(0,card.scale.y/2,0).applyQuaternion(card.quaternion);
        card.position.y += lift;
      }
      bubble = sleeping ? "Zzz" : session ? (actor.activity || "一起休息")+"中"
        : state==="computer" ? "在电脑前" : "在家";
    }
    function getScreenAnchor(camera,width,height,exactFloor=null) {
      if (disposed || !group.visible || (exactFloor!==null && floor!==exactFloor)) return null;
      camera.updateMatrixWorld();
      if (state==="sleep") {
        target.copy(group.position);
        target.y += 1.48;
      } else card.localToWorld(target.set(0,.54,0));
      target.project(camera);
      if (Math.max(Math.abs(target.x),Math.abs(target.y),Math.abs(target.z))>1) return null;
      return {cid:"owner", name:"主人", state, bubble, bubbleKind:"status",
        x:(1+target.x)*width/2, y:(1-target.y)*height/2, position:group.position.clone()};
    }
    function dispose() {
      if (disposed) return;
      disposed = true;
      scene.remove(group);
      for (const texture of textures.values()) texture?.dispose();
      textures.clear();
      fallback.dispose();
      shade.dispose();
      card.material.dispose();
      shadow.material.dispose();
      plane.dispose();
    }
    return {setEnabled,triggerWave,update,getScreenAnchor,dispose};
  }
  window.CityLifeHomeOwner = {create};
})();
