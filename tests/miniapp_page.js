// Runs the Mini App page's script without a browser: checks its settings logic on the cases from
// stdin and that every text exists in every language. Used by test_miniapp.py.
"use strict";
const fs = require("fs"), vm = require("vm");
const page = fs.readFileSync(process.argv[2], "utf8").replace(/\r\n/g, "\n"); // git on Windows checks out CRLF
const script = [...page.matchAll(/<script>\n([\s\S]*?)<\/script>/g)].map(m => m[1]).find(x => x.includes("use strict"));
const data = page.match(/<script id="style-data" type="application\/json">([\s\S]*?)<\/script>/)[1];
const el = id => new Proxy({ textContent: id === "style-data" ? data : "", dataset: {}, style: {}, children: [],
  classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, setAttribute() {}, addEventListener() {},
  querySelector: () => null, focus() {} }, { set(o, k, v) { o[k] = v; return true; } });
const els = {};
const document = { getElementById: i => els[i] || (els[i] = el(i)), querySelectorAll: () => [], addEventListener() {},
  body: el("body"), documentElement: el("html"), hidden: false, activeElement: null };
const window = { addEventListener() {} };
vm.runInNewContext(script, { window, document, location: { hash: "" }, navigator: { language: "uz" }, localStorage: {},
  matchMedia: () => ({ matches: true }), scrollTo() {}, setTimeout() {}, clearTimeout() {}, setInterval() {}, console, AbortController, fetch: () => Promise.reject(new Error("offline")),
  TextDecoder, atob, btoa, Uint8Array });
const app = window.EditorApp;
const results = JSON.parse(fs.readFileSync(0, "utf8")).map(([o, p, f]) => {
  const r = app.applyChanges(o, p, f);
  return [r, app.matching(r)];
});
const problems = [], langs = ["uz", "ru", "kk", "en"], keys = Object.keys(app.texts.uz);
for (const l of langs) for (const k of new Set([...keys, ...Object.keys(app.texts[l])]))
  if (!app.texts[l][k] || !app.texts.uz[k]) problems.push(`${l}.${k}`);
const { N, HINT, TOGGLE, P } = app.strings, S = JSON.parse(data);
for (const [n, group] of Object.entries({ ...N, "HINT.cut": HINT.cut, "HINT.audio": HINT.audio_mode }))
  for (const [k, v] of Object.entries(group)) if (v.length !== 4 && !(n === "font" && v.length === 1)) problems.push(`${n}.${k}`);
for (const [k, v] of Object.entries(TOGGLE)) if (v.length !== 4) problems.push(`toggle.${k}`);
for (const k of [...S.pro, ...S.classic]) if (!P[k] || P[k].length !== 5) problems.push(`style.${k}`);
for (const [f, o] of [["highlight", S.colors], ["font", S.fonts], ["size", S.sizes], ["cut", S.cuts]])
  for (const k of Object.keys(o)) if (!N[f][k]) problems.push(`${f}.${k}`);
process.stdout.write(JSON.stringify({ results, problems,
  choices: Object.fromEntries([...Object.entries(N), ["captions", S.looks]].map(([k, v]) => [k, Object.keys(v)])) }));
