"use strict";

// Cache the road network separately from routes, places and labels. A pulse
// reuses the flattened map. A pointer move only invalidates the place layer.
window.createCityLayers = function (canvas, visible, pulse) {
  const screen = canvas.getContext("2d");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let base = null, scene = null, lastMap = null, lastView = "", frame = null;
  let timer = 0, raf = 0;
  function layer(current) {
    const target = current || document.createElement("canvas");
    if (target.width !== canvas.width) target.width = canvas.width;
    if (target.height !== canvas.height) target.height = canvas.height;
    return target;
  }
  function capture(target) {
    const buffer = target.getContext("2d");
    buffer.globalCompositeOperation = "copy";
    buffer.drawImage(canvas, 0, 0);
  }
  function blit(target) {
    screen.save();
    screen.resetTransform();
    screen.globalCompositeOperation = "copy";
    screen.drawImage(target, 0, 0);
    screen.restore();
  }
  function suspend() {
    clearTimeout(timer); cancelAnimationFrame(raf);
    timer = raf = 0;
  }
  function release() {
    suspend();
    for (const buffer of [base, scene]) if (buffer) buffer.width = buffer.height = 0;
    base = scene = frame = lastMap = null;
    lastView = "";
  }
  function schedule() {
    if (!scene || !frame || motion.matches || !visible() || timer || raf) return;
    timer = setTimeout(() => {
      timer = 0;
      raf = requestAnimationFrame(() => {
        raf = 0;
        if (!visible() || motion.matches || !frame) return;
        blit(scene);
        pulse(frame);
        schedule();
      });
    }, 80);
  }
  function draw(map, p, moving, roads, places) {
    const pixels = canvas.width * canvas.height;
    // Large displays use one backing store. While panning, render directly.
    const cache = !moving && pixels <= 9000000 && !motion.matches;
    const key = [p.x, p.y, p.s, p.w, p.h, canvas.width, canvas.height, screen.getTransform().a].join("/");
    if (!cache) { suspend(); frame = null; }
    if (cache && base && lastMap === map && lastView === key) {
      blit(base);
    } else {
      screen.clearRect(0, 0, p.w, p.h);
      roads();
      if (cache && pixels <= 4000000) {
        base = layer(base);
        capture(base);
        lastView = key;
        lastMap = map;
      } else if (base && pixels > 4000000) {
        base.width = 0;
        base = null;
      }
    }
    const layout = places();
    if (cache) {
      scene = layer(scene);
      capture(scene);
      frame = layout;
      schedule();
    } else if (!moving) release();
    pulse(layout);
  }
  motion.addEventListener("change", () => { release(); if (visible()) canvas.dispatchEvent(new Event("city-redraw")); });
  return {draw, release};
};
