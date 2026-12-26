// Run with node tests/test_trpg_ui.cjs. No browser or third-party packages required.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const script = fs.readFileSync(path.join(__dirname, "../views/city_life_panel/trpg_ui.js"), "utf8");

async function testSwitch(window, document, fail) {
  const calls = [];
  let finish;
  const snapshot = {ok:true, settings:{}, daily_counts:{}, presets:{}, sessions:[], modules:[], invites:[]};
  const client = id => ({
    connection: () => id,
    fetchJson: () => {
      calls.push(id);
      if (id === "A") return new Promise((resolve, reject) => {
        finish = () => fail ? reject(new Error("offline")) : resolve(snapshot);
      });
      return Promise.resolve(snapshot);
    }
  });
  for (const id of ["A", "B", "C"]) window.cityLifeTrpg.open(client(id));
  finish();
  await new Promise(resolve => setTimeout(resolve, 0));
  const el = key => document.getElementById("trpg-" + key);
  if (calls.join() !== "A,C" || el("body").hidden || el("refresh").disabled ||
      !el("status").textContent.includes("进行中")) throw Error(calls + " " + el("status").textContent);
  el("file").onchange({target:{files:[{size:131073}]}});
  if (!el("status").textContent.includes("128 KiB")) throw Error("size");
}
function fakeDocument() {
  const elements = new Map();
  const node = () => ({elements:{ruleset:{value:"coc"}}, append(){}, setAttribute(){}, reset(){}, replaceChildren(){}});
  return {createElement:node, getElementById(id) {
    if (!elements.has(id)) elements.set(id, node());
    return elements.get(id);
  }};
}

async function run() {
  for (const fail of [false, true]) {
    const window = {}, document = fakeDocument();
    vm.runInNewContext(script, {window, document});
    await testSwitch(window, document, fail);
  }
}
run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
