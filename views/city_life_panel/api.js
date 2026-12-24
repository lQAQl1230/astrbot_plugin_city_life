"use strict";
(() => {
  let target = null;
  window.cityLifeV2Reset = () => { target = null; };
  window.cityLifeV2Target = () => target;
  window.cityLifeV2Lock = async (baseUrl) => {
    const pending = Object.freeze({baseUrl: baseUrl.replace(/\/+$/, "").replace(/\/api$/, ""), serverId: ""});
    target = null;
    const isLoopback = (h) => ["127.0.0.1", "localhost", "::1", "[::1]"].includes(String(h || "").toLowerCase());
    const targetUrl = new URL(pending.baseUrl || "/", window.location.href);
    const sameOrigin = targetUrl.origin === window.location.origin;
    const isSandboxedLocalFrame = window.location.origin === "null" || !window.location.hostname;
    const bothLoopback = isLoopback(targetUrl.hostname) && (isLoopback(window.location.hostname) || isSandboxedLocalFrame);
    if (!sameOrigin && !bothLoopback) {
      throw new Error("私有地点仅允许本机环回访问，请在本地控制台打开");
    }
    target = pending;
    const data = await window.cityLifeV2Fetch("/api/v2/health/diagnose", {target: pending});
    if (target !== pending) throw new Error("引擎连接已切换，请刷新地点");
    if (!data.server_id) throw new Error("自检缺少服务器身份");
    target = Object.freeze({...pending, serverId: data.server_id});
    return data;
  };
  window.cityLifeV2Url = (path, locked = target) => {
    if (!locked || !path.startsWith("/api/v2/")) throw new Error("请先连接地点服务");
    return `${locked.baseUrl}${path}`;
  };
  window.cityLifeV2Fetch = async (path, options = {}) => {
    const {target: locked = target, ...request} = options;
    const method = (request.method || "GET").toUpperCase();
    const writing = !["GET", "HEAD", "OPTIONS"].includes(method);
    if (!locked || (writing && (!locked.serverId || locked !== target))) {
      throw new Error("引擎身份未确认或连接已切换，请刷新地点");
    }
    const headers = new Headers(request.headers);
    if (request.body) headers.set("Content-Type", "application/json");
    if (writing) headers.set("X-CityLife-Server-Id", locked.serverId);
    const controller = new AbortController();
    const isPhoto = path === "/api/v2/today/photo";
    const isSong = path === "/api/v2/phone/music" && method === "POST" &&
      typeof request.body === "string" && JSON.parse(request.body).action === "request_song_render";
    const timer = setTimeout(() => controller.abort(), isSong ? 255000 : isPhoto ? 180000 : 20000);
    try {
      const response = await fetch(window.cityLifeV2Url(path, locked), {
        ...request, method, headers, cache: "no-store", redirect: "error", signal: controller.signal,
      });
      const result = await response.json();
      if (locked !== target) throw new Error("连接已切换，请刷新地点");
      if (!response.ok || !result.ok) throw new Error(result.error || `地点服务返回 ${response.status}`);
      return result.data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error(isPhoto || isSong ? "等待超时，后台可能仍在生成，请稍后重试" : "地点请求超时，请刷新确认操作结果");
      throw error;
    } finally {
      clearTimeout(timer);
    }
  };
})();
