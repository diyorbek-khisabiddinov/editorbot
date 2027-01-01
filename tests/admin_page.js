// Reads docs/app/admin.js without a browser: every text in every language, with the same blanks to
// fill in, and a name for every group of failures. Used by test_app_admin.py.
"use strict";
const fs = require("fs"), vm = require("vm");
const el = () => ({ addEventListener() {}, appendChild() {}, dataset: {}, style: {} });
const window = {}, document = { addEventListener() {}, createElement: el, head: el() };
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), { window, document, localStorage: { getItem: () => null }, console });
const { texts, why } = window.EditorAdmin({ $: el, LANGS: ["uz", "ru", "kk", "en"], ui: () => "uz" });
const problems = [], blanks = x => (String(x).match(/\{\w+\}/g) || []).sort().join();
for (const l of ["uz", "ru", "kk", "en"]) for (const k of new Set([...Object.keys(texts.uz), ...Object.keys(texts[l])]))
  if (!texts[l][k] || blanks(texts[l][k]) !== blanks(texts.uz[k])) problems.push(`${l}.${k}`);
for (const [k, v] of Object.entries(why)) if (v.length !== 4 || !v.every(Boolean)) problems.push(`why.${k}`);
process.stdout.write(JSON.stringify({ problems, why: Object.keys(why) }));
