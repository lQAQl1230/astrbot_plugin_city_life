"use strict";
window.createRealWorldMap = function (refresh, runAction) {
  const byId = id => document.getElementById(id);
  const stage = byId("rw-stage");
  const status = byId("rw-status");
  const setup = byId("rw-setup");
  const guide = byId("rw-guide");
  const street = byId("rw-street");
  const form = guide.querySelector("form");
  const create = byId("place-create");
  const layers = [...byId("rw-map").querySelectorAll("[data-layer]")];
  const located = p => Number.isFinite(p.lat) && Number.isFinite(p.lon);
  const position = p => [p.lon, p.lat];
  const post = (path, data, target) => window.cityLifeV2Fetch("/api/v2/" + path,
    {target, method: "POST", body: JSON.stringify(data)});
  let config, target, points = [], map, mode = "local";
  let generation = 0, selection = 0, preview = 0;
  const scripts = new Map();
  // SDK credentials entered here stay in this document, bound to the selected engine.
  const sessionKeys = new WeakMap();
  function remember(locked, patch) {
    if (!patch) return sessionKeys.delete(locked);
    const values = sessionKeys.get(locked) || {};
    for (const key of ["amap_js_key", "amap_js_security_code", "baidu_ak"]) {
      if (key in patch || patch.clear_keys?.includes(key)) {
        if (!patch[key] || patch[key].startsWith("env:") || patch.clear_keys?.includes(key)) delete values[key];
        else values[key] = patch[key];
      }
    }
    sessionKeys.set(locked, values);
  }

  // SDK globals cannot safely switch credentials within the same document.
  function sdk(name, key, url) {
    const cached = scripts.get(name);
    if (cached) {
      if (cached.key !== key) throw new Error("密钥已变更，请重新加载面板后使用在线地图。");
      return cached.ready;
    }
    const ready = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      const callback = "cityLifeReady" + name;
      const fail = () => {
        clearTimeout(timer);
        scripts.delete(name);
        script.remove();
        window[callback] = () => {};
        reject(new Error("地图加载失败，请检查网络、密钥和域名授权。"));
      };
      const timer = setTimeout(fail, 14000);
      window[callback] = () => {
        if (!window[name]) return fail();
        clearTimeout(timer);
        delete window[callback];
        resolve(window[name]);
      };
      script.onerror = fail;
      script.src = url + "&callback=" + callback;
      document.head.append(script);
    });
    scripts.set(name, {ready, key});
    return ready;
  }

  function button(text, click) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.onclick = click;
    return b;
  }

  function localMap(homeOnly = false) {
    const {center, home_radius_m: radius} = config;
    const width = stage.clientWidth || 600, height = stage.clientHeight || 320;
    const dx = 111320 * Math.cos(center.lat * Math.PI / 180);
    const offsets = points.map(({place}) => [(place.lon-center.lon)*dx, (center.lat-place.lat)*111320]);
    let scale = Math.min(width-48, height-64) / (2*radius);
    if (!homeOnly) for (const [x,y] of offsets) {
      scale = Math.min(scale, (width/2-22)/(Math.abs(x)||1), (height/2-26)/(Math.abs(y)||1));
    }
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("width", "100%");
    svg.setAttribute("height", "100%");
    const circle = document.createElementNS(svg.namespaceURI, "circle");
    circle.setAttribute("cx", "50%");
    circle.setAttribute("cy", "50%");
    circle.setAttribute("r", radius*scale);
    svg.append(circle);
    stage.replaceChildren(svg);
    const home = document.createElement("span");
    home.className = "rw-center";
    home.textContent = config.onboarding_done ? "家" : "中心";
    stage.append(home);
    points.forEach(({place, focus}, i) => {
      const [x,y] = offsets[i];
      const pin = button(String(i+1), focus);
      pin.className = "rw-pin " + (place.kind === "resident" ? "resident" : "temp");
      pin.title = place.name;
      pin.setAttribute("aria-label", place.name);
      pin.style.left = "calc(50% + " + x*scale + "px)";
      pin.style.top = "calc(50% + " + y*scale + "px)";
      stage.append(pin);
    });
    if (!config.amap_js_key) {
      const invite = button("填入高德 JS Key 即可开启 2D / 3D 立体 / 卫星地图", openGuide);
      invite.className = "rw-invite";
      stage.append(invite);
    }
  }

  const quick = document.createElement("div");
  quick.className = "rw-tools";
  quick.hidden = true;
  for (const [kind, label] of [["temp","保存为临时点"], ["resident","保存为常居点"]]) {
    quick.append(button(label, () => {
      if (create.querySelector("button").disabled) return;
      create.elements.kind.value = kind;
      create.requestSubmit();
    }));
  }
  create.after(quick);
  create.oninput = create.onreset = () => {
    selection++;
    quick.hidden = true;
  };
  async function pick(event) {
    const id = ++selection;
    quick.hidden = true;
    const coords = {lat: event.lnglat.getLat(), lon: event.lnglat.getLng()};
    status.textContent = "正在解析地标…";
    try {
      const data = await post("map/reverse-geocode", coords, target);
      if (id !== selection) return;
      const fields = create.elements;
      fields.lat.value = coords.lat;
      fields.lon.value = coords.lon;
      fields.namedItem("name").value = data.name.slice(0,120);
      quick.hidden = false;
      status.textContent = data.source === "fallback" ? "未解析到地标，可手动改名后保存。" : data.address;
      fields.namedItem("name").focus();
    } catch (e) {
      if (id === selection) status.textContent = e.message;
    }
  }

  function clearMap() {
    generation++;
    selection++;
    try {
      map?.destroy();
    } catch (_) {}
    map = null;
    stage.replaceChildren();
  }

  async function draw(next, homeOnly = false) {
    clearMap();
    const id = generation;
    mode = config?.amap_js_key ? next : "local";
    layers.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.layer === mode)));
    status.textContent = "";
    if (!config) return;
    if (mode === "local") return localMap(homeOnly);
    status.textContent = "正在加载高德地图…";
    try {
      const {amap_js_key: key, amap_js_security_code: code, center, home_radius_m: radius} = config;
      window._AMapSecurityConfig = {securityJsCode: code};
      const AMap = await sdk("AMap", JSON.stringify([key,code]),
        "https://webapi.amap.com/maps?v=2.0&key=" + encodeURIComponent(key));
      if (id !== generation) return;
      const host = document.createElement("div");
      host.className = "rw-host";
      stage.append(host);
      const options = {center: position(center), zoom: 15, viewMode: "2D", resizeEnable: true};
      if (mode === "3d") Object.assign(options, {viewMode: "3D", zoom: 17, pitch: 60, rotation: -20,
        buildingAnimation: true, showBuildingBlock: true, features: ["bg","road","building","point"]});
      if (mode === "sat") options.layers = [new AMap.TileLayer.Satellite(), new AMap.TileLayer.RoadNet()];
      map = new AMap.Map(host, options);
      if (mode === "3d" && AMap.Buildings) {
        try {
          map.add(new AMap.Buildings({zooms: [15, 20], zIndex: 10, heightFactor: 1.5}));
        } catch (_) {}
      }
      const circle = new AMap.Circle({center: position(center), radius, strokeColor: "#2875df",
        strokeStyle: "dashed", strokeWeight: 2, fillColor: "#4499ff", fillOpacity: 0.11});
      map.add(circle);
      points.forEach(({place,focus}, i) => {
        const pin = button(String(i+1), focus);
        pin.title = place.name;
        pin.className = "rw-marker " + place.kind;
        const marker = new AMap.Marker({position: position(place), content: pin, anchor: "center", bubble: false});
        marker.on("click", focus);
        map.add(marker);
      });
      if (mode !== "3d") {
        try { map.setFitView([circle], true, [28,28,28,28]); } catch (_) {}
      }
      map.on("click", pick);
      status.textContent = mode === "3d"
        ? "3D 立体模式（右键拖动可旋转视角；郊区/校园若无 3D 楼块可切至「卫星+路网」）。"
        : "点击空白处填入地点，点击标记查看地点卡。";
    } catch (e) {
      if (id !== generation) return;
      draw("local");
      status.textContent = scripts.has("AMap") && e.message.includes("密钥已变更") ?
        e.message : "在线地图不可用，已切回示意。请检查网络、密钥或浏览器图形支持。";
    }
  }
  layers.forEach(b => b.onclick = () => {
    if (config && !config.amap_js_key && b.dataset.layer !== "local") openGuide();
    else draw(b.dataset.layer);
  });
  byId("rw-home").onclick = () => draw(mode, true);
  if (window.ResizeObserver) {
    new ResizeObserver(() => {
      if (config && mode === "local" && stage.clientWidth) localMap();
    }).observe(stage);
  }

  const steps = [...form.querySelectorAll("section")];
  const [back, next] = form.querySelectorAll(".dialog-actions button");
  const notice = form.querySelector("[role=status]");
  let step;
  function showStep(n) {
    step = n;
    steps.forEach((section,i) => section.hidden = i !== n);
    byId("rw-step").textContent = (n+1) + " / 3 · " + ["设置我的家","地图服务","隐私偏好"][n];
    back.hidden = !n;
    next.textContent = n === 2 ? "保存并完成" : "下一步";
    notice.textContent = "";
  }
  function openGuide() {
    if (!config) return;
    const home = config.onboarding_done && points.find(({place:p}) =>
      p.kind === "resident" && p.lat === config.center.lat && p.lon === config.center.lon);
    const values = {...config, ...config.center, home_name: home?.place.name || "合租小窝"};
    for (const input of form.querySelectorAll("input")) {
      if (input.type === "checkbox") input.checked = values[input.name] ?? input.defaultChecked;
      else if (input.type === "password") {
        input.value = "";
        input.placeholder = "留空保留已存密钥";
      } else input.value = values[input.name] ?? "";
    }
    showStep(0);
    guide.showModal();
  }
  setup.onclick = openGuide;
  guide.querySelector(".icon-button").onclick = () => guide.close();
  guide.onclose = () => form.reset();
  back.onclick = () => showStep(step-1);
  form.onsubmit = async event => {
    event.preventDefault();
    if (step < 2) return showStep(step+1);
    const payload = {};
    for (const input of form.querySelectorAll("input")) {
      if (input.type === "password" && !input.value.trim()) continue;
      payload[input.name] = input.type === "checkbox" ? input.checked :
        input.type === "number" ? input.valueAsNumber : input.value.trim();
    }
    const locked = target;
    back.disabled = next.disabled = true;
    try {
      await post("onboarding/complete", payload, locked);
      remember(locked, payload);
      if (locked !== target) return;
      guide.close();
      await refresh();
    } catch (e) {
      if (locked === target) (guide.open ? notice : status).textContent = e.message;
    } finally {
      back.disabled = next.disabled = false;
    }
  };

  const pano = byId("rw-panorama");
  const feedback = street.querySelector("p");
  street.querySelector("button").onclick = () => street.close();
  street.onclose = () => { preview++; pano.replaceChildren(); };
  async function panorama(place) {
    const id = ++preview;
    street.querySelector("strong").textContent = place.name + " · 360° 街景";
    feedback.textContent = "正在定位街景…";
    street.showModal();
    try {
      const key = config.baidu_ak;
      const BMap = await sdk("BMap", key, "https://api.map.baidu.com/api?v=3.0&ak=" + encodeURIComponent(key));
      if (id !== preview) return;
      const host = document.createElement("div");
      host.className = "rw-host";
      pano.replaceChildren(host);
      const viewer = new BMap.Panorama(host);
      const fail = () => {
        if (id === preview) feedback.textContent = "未找到街景，请检查当地覆盖与百度 AK 的浏览器权限。";
      };
      const timeout = setTimeout(fail, 10000);
      viewer.addEventListener("position_changed", () => {
        clearTimeout(timeout);
        if (id === preview) feedback.textContent = "";
      });
      const source = /wgs/i.test(place.crs) ? 1 : 3;
      new BMap.Convertor().translate([new BMap.Point(place.lon,place.lat)], source, 5, result => {
        if (id !== preview) return;
        if (result.status !== 0 || !result.points?.length) return fail();
        viewer.setPosition(result.points[0]);
      });
    } catch (e) {
      if (id === preview) feedback.textContent = e.message;
    }
  }

  function addStreetActions(place, coordinates, path, locked) {
    if (!located(place)) return;
    const row = document.createElement("div");
    row.className = "rw-tools";
    const hint = document.createElement("span");
    hint.setAttribute("role","status");
    function available() {
      if (locked !== target) return false;
      if (config?.baidu_ak) return true;
      hint.textContent = "请先在「3 步向导 / 地图配置」第二步填写百度 AK。";
      return false;
    }
    const capture = button("抓取街景图", () => {
      if (locked !== target || (!config?.has_baidu_ak && !available())) return;
      hint.textContent = "正在抓取…";
      runAction(capture, locked, async () => {
        try {
          await window.cityLifeV2Fetch(path + "/capture-streetview", {method:"POST", target:locked, body:"{}"});
          hint.textContent = "已抓取";
        } catch (e) {
          hint.textContent = e.message;
          throw e;
        }
      });
    });
    const syncBtn = button("同步到主地图", () => {
      if (locked !== target) return;
      hint.textContent = "正在同步到主地图…";
      runAction(syncBtn, locked, async () => {
        try {
          const base = (locked.base || "").replace(/\/$/, "");
          const res = await fetch(`${base}/v240/place/sync-to-map`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({place_id: place.id}),
          });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          hint.textContent = "已同步到主地图";
        } catch (e) {
          hint.textContent = e.message;
          throw e;
        }
      });
    });
    row.append(capture, button("360° 街景", () => available() && panorama(place)), syncBtn, hint);
    coordinates.after(row);
  }

  function reset() {
    clearMap();
    quick.hidden = true;
    mode = "local";
    target = config = null;
    points = [];
    guide.close();
    street.close();
    setup.disabled = true;
    status.textContent = byId("rw-legend").textContent = "";
    stage.hidden = true;
  }
  reset();
  function update(settings, places, cards, locked) {
    target = locked;
    config = settings && {...settings, ...sessionKeys.get(locked)};
    setup.disabled = !config;
    stage.hidden = !config;
    points = [];
    places.forEach((place,i) => {
      if (!located(place)) return;
      const card = cards[i];
      card.querySelector("h3").prepend((points.length+1) + " · ");
      points.push({place, focus() {
        card.tabIndex = -1;
        card.focus({preventScroll:true});
        card.scrollIntoView({block:"nearest"});
      }});
    });
    byId("rw-legend").textContent = config ?
      "蓝圈 " + config.home_radius_m + " 米 · 绿色常居 · 橙色临时" : "";
    draw(mode);
    if (!config) status.textContent = "地图配置读取失败，请刷新地点重试。";
  }
  return {reset, update, addStreetActions, remember};
};
