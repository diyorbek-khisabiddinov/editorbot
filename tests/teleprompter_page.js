// Runs docs/teleprompter/index.html's script in Node with a tiny fake DOM (tests/test_teleprompter.py).
// node tests/teleprompter_page.js PAGE [HASH] [1 = read the embedded tp-data block]
const fs = require("fs"), vm = require("vm");
const [page, hash, embedded] = process.argv.slice(2);
let html = fs.readFileSync(page, "utf8");
const scripts = [...html.matchAll(/<script(?: id="tp-data" type="application\/json")?>([\s\S]*?)<\/script>/g)];
const dataBlock = (html.match(/<script id="tp-data" type="application\/json">([\s\S]*?)<\/script>/) || [])[1] || "";
const code = scripts.map(m => m[1]).filter(s => s.includes("use strict"))[0];
function El(tag) {
  const e = { tag, children: [], style: { setProperty() {} }, className: "", _text: "", listeners: {},
    classList: { _s: new Set(), add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); },
      toggle(c, on) { on ? this._s.add(c) : this._s.delete(c); }, contains(c) { return this._s.has(c); } },
    appendChild(c) { this.children.push(c); return c; }, remove() {}, focus() {}, click() {},
    addEventListener(t, f) { this.listeners[t] = f; }, play() { return Promise.resolve(); }, pause() {},
    removeAttribute() {}, setAttribute() {}, insertBefore() {}, blur() {}, scrollTop: 0, scrollHeight: 1000 };
  Object.defineProperty(e, "textContent", { get() { return this._text || this.children.map(c => c.textContent).join("\n"); },
    set(v) { this._text = String(v); this.children = []; } });
  return e;
}
const els = {};
const document = { documentElement: El("html"), body: El("body"),
  getElementById(id) { if (id === "tp-data") { const e = El("script"); e._text = embedded === "1" ? dataBlock : ""; return e; }
    return els[id] || (els[id] = El(id)); },
  createElement: El, addEventListener() {} };
const window = { innerWidth: 390, addEventListener() {} };
const ctx = { window, document, location: { hash: hash || "", search: "", origin: "https://x.example", pathname: "/tp/" },
  navigator: { language: "en-US" }, localStorage: { getItem() { return null; }, setItem() {} },
  getComputedStyle: () => ({ paddingTop: "100", paddingBottom: "200" }), requestAnimationFrame() {}, cancelAnimationFrame() {},
  setTimeout, clearTimeout, setInterval, clearInterval, atob, btoa, TextDecoder, TextEncoder, Uint8Array, escape, JSON, Promise, Math, String, Array, Error, console, decodeURIComponent };
vm.createContext(ctx);
vm.runInContext(code, ctx);
setTimeout(() => {
  const text = els["text"];
  const out = { speed: (els["speedVal"] || El())._text, toast: (els["toast"] || El())._text, paras: text.children.map(c => [c.className, c.textContent]), lang: document.documentElement.lang,
    top: (els["top"] || El()).children.map(c => c.textContent), msg: (els["msgText"] || El())._text,
    editOpen: (els["editPanel"] || El()).classList.contains("show") };
  console.log(JSON.stringify(out));
}, 200);
