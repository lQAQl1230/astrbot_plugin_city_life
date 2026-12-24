"use strict";

// One controller per panel. Page cursors belong to a single engine and role.
window.createCityWallet = function ({el, fetchJson, normalize, selected, present, deliver}) {
  const size = 12;
  const ledger = el("wallet-ledger"), allowance = el("daily-allowance");
  const nav = document.createElement("div");
  nav.className = "ledger-nav";
  nav.setAttribute("role", "group");
  nav.setAttribute("aria-label", "收支流水翻页");
  ledger.after(nav);
  function button(text, action) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.onclick = action;
    nav.append(b);
    return b;
  }
  const first = button("最新", () => load());
  const newer = button("上一页", () => load(stack.slice(0, -1)));
  const page = document.createElement("span");
  page.setAttribute("aria-live", "polite");
  nav.append(page);
  const older = button("下一页", () => load([...stack, data.next_before]));
  let stack = [null], data = null, serial = 0, busy = false, edited = false;
  allowance.addEventListener("input", () => { edited = true; });

  function navigation() {
    const index = stack.length;
    nav.hidden = !data || (index === 1 && !data.next_before);
    first.disabled = newer.disabled = busy || index === 1;
    older.disabled = busy || !data?.next_before;
    page.textContent = "第 " + index + " 页";
  }
  function render() {
    if (!edited) allowance.value = data?.daily_allowance ?? "";
    ledger.replaceChildren();
    for (const item of (data?.transactions || []).slice(0, size)) {
      const row = document.createElement("li");
      const label = [...new Set([item.income_source, item.note].filter(Boolean))].join(" · ");
      const amount = Number(item.amount);
      row.textContent = [item.at, label || "收支", (amount > 0 ? "+" : "") + "¥" + amount.toFixed(2)].join(" · ");
      ledger.append(row);
    }
    const gifts = el("gift-list");
    gifts.replaceChildren();
    for (const gift of data?.gifts || []) {
      const row = document.createElement("div");
      row.className = "gift-row";
      const name = document.createElement("span"), b = document.createElement("button");
      name.textContent = gift.name;
      b.type = "button";
      b.textContent = gift.delivered ? "已送出" : "标记送出";
      b.disabled = gift.delivered;
      b.onclick = () => deliver(gift.gift_id);
      row.append(name, b);
      gifts.append(row);
    }
    if (data && !data.gifts?.length) gifts.textContent = "背包暂时没有礼物";
    navigation();
  }
  function reset() {
    serial++;
    edited = busy = false;
    stack = [null];
    data = null;
    el("allowance-amount").value = "";
    el("economy-status").textContent = "";
    present(null);
    render();
  }
  async function load(path = [null], response = null) {
    if (!path.length) return;
    const id = ++serial, cid = selected(), before = path.at(-1);
    const status = el("economy-status");
    busy = true;
    navigation();
    status.textContent = "正在读取…";
    try {
      const url = "/economy?character_id=" + encodeURIComponent(cid) + "&limit=" + size;
      const result = response || await fetchJson(url + (before ? "&before=" + before : ""));
      if (id !== serial || cid !== selected()) return;
      const next = normalize(result);
      if (!next) throw new Error("后端钱包格式不兼容");
      stack = path;
      data = next;
      present(data);
      render();
      status.textContent = result.demo_mode ? "离线预览" : path.length > 1 ? "正在查看历史流水" : "已连接后端";
    } catch (error) {
      if (id === serial) status.textContent = "流水未更新，请刷新重试 · " + error.message;
    } finally {
      if (id === serial) { busy = false; navigation(); }
    }
  }
  function sync(state, manual) {
    if (manual) return load();
    if (busy) return;
    const w = state.wallet;
    const changed = !data || data.latest_id !== state.ledger_latest_id ||
      w?.balance !== data.balance || w?.allowance_daily !== data.daily_allowance ||
      JSON.stringify((state.gifts || []).map(g => [g.gift_id,g.status,g.name])) !==
      JSON.stringify((data.gifts || []).map(g => [g.gift_id,g.status,g.name]));
    if (changed) return load(stack);
  }
  navigation();
  return {reset, load, sync, saved(value, result) {
    if (value !== undefined && Number(allowance.value) === value) edited = false;
    return load([null], result?.economy ? result : null);
  }};
};
