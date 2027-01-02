(() => {
  "use strict";
  const slots = {
    projector:[.6,.31], record_player:[.86,.16], floor_lamp:[.065,.33],
    beanbag:[.82,.63], boardgame_table:[.15,.83],
    casserole:[.25,.11], oven:[.49,.11], coffee_corner:[.87,.31], snack_basket:[.81,.72],
    drying_rack:[.26,.13], succulent_shelf:[.63,.12], hanging_chair:[.25,.53],
    study_desk:[.8,.88], humidifier:[.255,.825], mirror_rack:[.923,.357],
    pillow_corner:[.13,.66], display_case:[.14,.91], star_light:[.09,.487]
  };
  const zoneSlots = {
    study:{boardgame_table:[.24,.57], floor_lamp:[.1,.26], study_desk:[.78,.2], display_case:[.89,.69]},
    bathroom:{humidifier:[.12,.72], mirror_rack:[.87,.42], drying_rack:[.23,.14]},
    "bedroom:owner":{mirror_rack:[.6,.44], display_case:[.35,.92]}
  };
  const point = (x,y,z,kind="walk") => ({x,y,z,kind});
  function local({bounds:b,stagger=0},u,v,kind,height=0) {
    return point(b.x+b.w*u,b.y+height,b.z+(b.d-stagger)*v,kind);
  }
  function furnitureSlot(room,itemId) {
    if (!Object.hasOwn(slots,itemId)) return null;
    const [u,v] = zoneSlots[room.id]?.[itemId] || slots[itemId];
    return {...local(room,u,v,itemId),scale:room.scale};
  }
  // Floor-level interaction points. Seat heights belong to the pose, not the walking path.
  function activityAnchors(r) {
    const {x,y,z,w,d}=r.bounds;
    const at=(x,z)=>point(x,y,z);
    let points;
    switch (r.id) {
      case "kitchen":
        points={stove:at(-15.05,3.73), island:at(-8.41,5.85), dining:at(-12.52,6.48), fridge:at(-15,1.06)};
        break;
      case "living_room":
        points={sofa:at(-2.8,4.21), tv:at(-2.28,1.55), coffee_table:at(.92,4.65),
          gallery:at(4.81,1.1), lamp:at(furnitureSlot(r,"floor_lamp").x+.65,3.63)};
        break;
      case "balcony":
        points={railing:at(16.35,4.3), lounger:at(14.9,7.65), plants:at(15.45,1.6),
          drying:at(x+w*.26,z+d*.13+.8)};
        break;
      case "entryway":
        points={guestbook:at(-10.8,-1.05), cabinet:at(-13.9,-.85)};
        break;
      case "study":
        points={desk:at(x+w/2-.92,z+d*.425+.93), bookshelf:at(x+1.06,z+2.48)};
        break;
      case "bathroom":
        points={tub:at(x+4.55,z+4.55), vanity:at(x+1.85-.76,z+1.89), washer:at(x+w-.76,z+3.2)};
        break;
      case "bedroom:owner":
        points={bed:at(9.92,-9.03), desk:at(14.73,-8.93), window:at(16.3,-5.4), rug:at(12.25,-6.75)};
        break;
      default:
        points={bed:at(x+w*.25,z+2.125), desk:at(x+w*.75,z+2),
          window:at(x+w*.5,z+.68), rug:at(x+w*.5,z+4.96)};
    }
    for (const [key,p] of Object.entries(points)) p.kind=key;
    return points;
  }
  function room(id,label,x,y,z,w,d,h,color,plan,stagger=0) {
    const scale = Math.min(1,w/5.5);
    const r = {id,label,floor:1+y/4,bounds:{x,y,z,w,d,h},scale,color,stagger,
      x:plan[0],y:plan[1],w:plan[2],h:plan[3]};
    r.anchors=activityAnchors(r);
    // Additional seats use the same pose and stay reserved while an actor walks.
    if (id==="living_room") r.extraSeats={sofa:[
      point(-2.8,y,2.99,"sofa"),point(-1.8,y,6.13,"sofa"),point(-.6,y,6.13,"sofa")
    ]};
    if (id==="kitchen") r.extraSeats={
      island:[point(-8.41,y,4.86,"island"),point(-8.41,y,6.84,"island")],
      dining:[point(-13.54,y,6.48,"dining"),point(-11.5,y,6.48,"dining")]
    };
    if (id==="study") r.extraSeats={desk:[[1,1],[-1,-1],[1,-1]].map(([a,b])=>
      point(x+w/2+a*.92,y,z+d*.425+b*.93,"desk"))};
    if (id==="bedroom:owner") r.extraSeats={rug:[point(13.64,y,-6.75,"rug")]};
    if (id==="bathroom") r.extraSeats={vanity:[point(x+2.61,y,z+1.89,"vanity")]};
    const bedroom = id.startsWith("bedroom:");
    const walks = {
      living_room:[[.62,.48],[.932,.36,"window"],[.32,.34],[.59,.74],[.52,.14],[.88,.89]],
      kitchen:[[.71,.35],[.43,.84],[.25,.57],[.69,.26],[.36,.25],[.68,.89]],
      balcony:[[.55,.45],[.89,.39,"window"],[.26,.31],[.45,.74],[.7,.29],[.82,.89]],
      entryway:[[.5,.49],[.76,.61],[.32,.54],[.65,.33],[.4,.32],[.86,.86]],
      study:[[.5,.68],[.46,.18,"window"],[.19,.36],[.84,.6],[.16,.81],[.66,.83]],
      bathroom:[[.5,.7],[.48,.21,"window"],[.23,.47],[.48,.34],[.37,.61],[.78,.79]]
    };
    const suite = id==="bedroom:owner";
    r.waypoints = bedroom ? [
      local(r,.5,.56,"idle"), local(r,suite?.92:.5,suite?.65:.13,"idle"),
      local(r,.24,.59,"idle"), local(r,.59,.71,"idle")
    ] : walks[id].map(([u,v,kind="idle"])=>local(r,u,v,kind));
    // A dedicated console, independent of the purchased study desk.
    const [u,v] = bedroom ? [.915,.615] : {
      living_room:[.61,.91], kitchen:[.31,.72], balcony:[.4,.925], entryway:[.31,.846],
      study:[.27,.92], bathroom:[.73,.1]
    }[id];
    const center=local(r,u,v,"table",id==="entryway"?1.04:.78*scale);
    r.tabletop = [-2,-1,0,1,2].map(i=>{
      const offset=i*(id==="entryway"?.6:.44*scale);
      return point(center.x+(bedroom?0:offset),center.y,center.z+(bedroom?offset:0),"table");
    });
    r.doorway = point(id==="living_room"?1.4:x+w/2,y,y ? -1.25 : 2.25,"door");
    return r;
  }

  function view(target,pitch,yaw,span,extent) {
    const tilt = pitch*Math.PI/180, az = yaw*Math.PI/180;
    const distance = span*1.7, radius = Math.cos(tilt)*distance;
    return {target,pitch,yaw,span,extent,position:point(target.x+radius*Math.sin(az),
      target.y+distance*Math.sin(tilt),target.z+radius*Math.cos(az))};
  }
  const cameras = {
    overview:view(point(0,6,0),32,20,44,[34,12,22]),
    living:view(point(-4,2,5.5),24,-12,30,[26,4,11]),
    study:view(point(-4.6,6,-6.75),12,4,22,[19.6,4,8.5]),
    bathroom:view(point(-4.6,10,-6.75),30,6,22,[19.6,4,8.5]),
    bedrooms:view(point(-4.6,8,-6.75),16,5,24.5,[19.6,8,8.5]),
    owner:view(point(12.25,8,-6.75),28,-16,13,[9.5,8,8.5]),
    skyline:view(point(0,6,0),42,-32,50,[34,12,22]),
    balcony:view(point(13,1.6,5.5),26,16,12.5,[8,3.2,11])
  };
  const floorViews = [
    cameras.overview,
    view(point(0,2,0),39,9,39,[34,4,22]),
    view(point(0,6,-4.4),37,6,37,[34,4,13.2]),
    view(point(-3.45,10,-5.5),36,6,25,[21.9,4,11])
  ];
  function floorView(level) {
    return floorViews[parseInt(level,10)] || cameras.overview;
  }
  function focusRoom({bounds:{x,y,z,w,d,h}}) {
    return view(point(x+w/2,y+h/2,z+d/2),y===4 && h===4 ? 12 : 32,8,Math.max(w,d)*1.08,[w,h,d]);
  }
  const followTarget = p=>view(point(p.x,p.y+.9,p.z),24,16,7);

  function build(memberIds=[]) {
    const ids = [...new Set(memberIds)].filter(id=>id && id!=="owner");
    const colors = ["#58718a","#d99b52","#8d9f79","#e68853"];
    const n = ids.length;
    // Keep the first four residents in their own bays. Split only the upper
    // wings for additional residents, preserving the two shared rooms.
    const rooms = ids.map((id,i)=>{
      const upper=i>=2, right=i%2;
      const count=upper ? Math.ceil((n-2-right)/2) : 1;
      const index=upper ? Math.floor((i-2)/2) : 0;
      const w=6.5/count;
      return room("bedroom:"+id,id,(right?-1.3:-14.4)+index*w,upper?8:4,-11,
        w,8.5,4,colors[i%colors.length],
        [right*12+index*6/count,upper?0:4,6/count,4]);
    });
    const emptyUpperBays=[], readingBays=[];
    for (let side=0;side<2;side++) {
      const x=side ? -1.3 : -14.4;
      if (n<=side) readingBays.push({id:"reading:"+side,floor:2,bounds:{x,y:4,z:-11,w:6.5,d:8.5,h:4}});
      if (n<=side+2) emptyUpperBays.push({id:"terrace:"+side,floor:3,bounds:{x,y:8,z:-11,w:6.5,d:8.5,h:4}});
    }
    rooms.push(
      room("study","二层书房",-7.9,4,-11,6.6,8.5,4,"#ac815b",[6,4,6,4]),
      room("bathroom","三层洗漱间",-7.9,8,-11,6.6,8.5,4,"#82abb1",[6,0,6,4]),
      room("kitchen","餐厨",-17,0,0,10,11,4,"#91aaa0",[0,8,5,6]),
      room("living_room","客厅",-7,0,0,16,11,12,"#c3835d",[5,8,8,6]),
      room("bedroom:owner","主人套间",7.5,4,-11,9.5,8.5,8,"#7899a3",[18,4,5,4]),
      room("balcony","观景露台",9,0,0,8,11,12,"#739b79",[13,8,5,6]),
      room("entryway","玄关",-17,0,-11,10,11,4,"#bf8856",[18,8,5,5])
    );
    // Keep at least two free destinations even when everyone gathers in one zone.
    for (const r of rooms) {
      for (let i=0;i<n-4;i++) {
        r.waypoints.push(local(r,.15+.7*((i*.618)%1),.23+.55*((i*.414)%1),"idle"));
      }
    }
    const byId = Object.fromEntries(rooms.map(r=>[r.id,r]));
    byId.entryway.doorway=point(-8,0,2.25,"door");
    byId.balcony.doorway=point(9,0,10,"door");
    byId["bedroom:owner"].windows = ["east","north"];
    const corridor = {id:"corridor",floor:2,bounds:{x:-17,y:4,z:-2.5,w:34,d:2.5,h:4}};
    // bounds covers the shaft. Use width for treads so the descending and
    // ascending runs have separate headroom at the second-floor landing.
    const stairs = {id:"stairs",bounds:{x:5.2,y:0,z:-11,w:2.3,d:8.5,h:4},width:1.05,steps:22};
    const b=stairs.bounds, west=b.x+b.w/4, east=b.x+b.w*3/4, start=b.z+1.25;
    const ascent = [point(1.4,0,2.25),point(1.4,0,start),point(east,0,start,"bottom"),
      point(east,b.h/2,(start+b.z+b.d)/2,"middle"),point(east,b.h,b.z+b.d,"top"),
      point(east,b.h,b.z+b.d+corridor.bounds.d/2,"corridor")];
    const corridor3 = {id:"corridor3",floor:3,bounds:{x:-14.4,y:8,z:-2.5,w:21.9,d:2.5,h:4}};
    // The second flight turns on a rear landing, above the first-floor run.
    const stairs3 = {id:"stairs3",bounds:{x:5.2,y:4,z:-11,w:2.3,d:8.5,h:4},
      width:1.05,stepsPerFlight:12,landingDepth:1.25};
    const ascent3 = [
      point(west,4,-1.25,"corridor"),point(west,4,-2.5,"bottom"),
      point(west,6,start,"middle"),point(west,6,-10.35,"landing"),
      point(east,6,-10.35,"landing"),point(east,6,start,"middle"),
      point(east,8,-2.5,"top"),point(east,8,-1.25,"corridor")
    ];
    const bookNook = {id:"bookNook",floor:2,bounds:{x:-6.8,y:4,z:0,w:4.4,d:2.2,h:4},
      anchor:point(-5.1,4,1.1,"sofa")};
    byId.study.anchors.nook={...bookNook.anchor,kind:"nook"};
    const westStairs = {id:"westStairs",bounds:{x:-17,y:0,z:-11,w:2.6,d:8.5,h:4},
      lowerSteps:16,upperSteps:6,width:.84};
    const landingY=4*westStairs.lowerSteps/(westStairs.lowerSteps+westStairs.upperSteps);
    const westAscent = [point(-8,0,2.25),point(-8,0,-10),point(-14.85,0,-10,"bottom"),
      point(-14.85,landingY,-4.84),point(-14.85,landingY,-4.42,"middle"),
      point(-15.27,landingY,-4.42),point(-16.55,4,-4.42,"top"),
      point(-16.55,4,-1.25,"corridor")];
    function path(from,to,destination,origin) {
      const a = byId[from], b = byId[to];
      const end = destination || b.waypoints[0];
      const leavingNook=from==="study" && origin?.kind==="nook";
      const enteringNook=to==="study" && end.kind==="nook";
      if (from===to) {
        if (leavingNook!==enteringNook) return [a.doorway,end];
        return [end];
      }
      const [low,high] = a.bounds.y < b.bounds.y ? [a,b] : [b,a];
      const bridge = [];
      if (low.bounds.y===0 && high.bounds.y>=4) {
        const west=high.bounds.y===4 && high.doorway.x < -4.5;
        bridge.push(...(west ? westAscent : ascent));
      }
      if (low.bounds.y<8 && high.bounds.y===8) bridge.push(...ascent3);
      if (a===high) bridge.reverse();
      const approach = r=>r.id==="balcony"
        ? [r.doorway,point(8,0,10),point(8,0,8.5),point(4,0,8.5),point(4,0,2.25)]
        : r.bounds.y ? [point(r.doorway.x,r.bounds.y,r.bounds.z+r.bounds.d-r.stagger,"threshold"),r.doorway]
        : [r.doorway];
      const exit=leavingNook ? [a.doorway] : approach(a);
      const entry=enteringNook ? [b.doorway] : approach(b).reverse();
      return [...exit,...bridge,...entry,end];
    }
    return {rooms,byId,corridor,corridor3,stairs,ascent,stairs3,ascent3,westStairs,westAscent,
      bookNook,emptyUpperBays,readingBays,cameras,floorView,path,furnitureSlot,focusRoom,followTarget,
      waypoints:Object.fromEntries(rooms.map(r=>[r.id,r.waypoints]))};
  }

  // Canvas projection remains available until the renderer switches to Three.
  const iso = (x,y,z=0)=>[(x-y)*36,(x+y)*18-z*40];
  const floor = ({x,y,w,h},z=0)=>[iso(x,y,z),iso(x+w,y,z),iso(x+w,y+h,z),iso(x,y+h,z)];
  const corners = build(["a","b","c","d"]).rooms.flatMap(r=>[...floor(r),...floor(r,2.7)]);
  const xs = corners.map(p=>p[0]), ys = corners.map(p=>p[1]);
  const left = Math.min(...xs)-40, top = Math.min(...ys)-38;
  const width = Math.max(...xs)+45-left, height = Math.max(...ys)+55-top;
  function viewport(w,h,zoom=1,dx=0,dy=0) {
    const scale = Math.min(w/width,h/height)*zoom;
    const x = w/2-(left+width/2)*scale+dx, y = h/2-(top+height/2)*scale+dy;
    return {scale,x,y,world:(a,b)=>[(a-x)/scale,(b-y)/scale]};
  }
  function contains(poly,[x,y]) {
    let inside = false;
    for (let i=0,j=poly.length-1;i<poly.length;j=i++) {
      const [a,b]=poly[i], [c,d]=poly[j];
      if ((b>y)!==(d>y) && x<(c-a)*(y-b)/(d-b)+a) inside=!inside;
    }
    return inside;
  }
  function hitTest(hits,point) {
    for (let i=hits.length-1;i>=0;i--) if (contains(hits[i].poly,point)) return hits[i];
    return null;
  }
  window.CityLifeHomeLayout={build,slots,zoneSlots,furnitureSlot,cameras,floorView,focusRoom,followTarget,iso,floor,viewport,contains,hitTest,width,height};
})();
