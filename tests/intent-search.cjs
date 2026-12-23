"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {search, thresholds} = require("../processshift/intent.js");
const page = fs.readFileSync("out/demo/index.html", "utf8");
const {examples} = JSON.parse(page.match(/id="model">([\s\S]*?)<\/script>/)[1]);
assert.equal(examples.length, 24);

for (const method of Object.keys(thresholds)) {
  for (const row of examples) {
    const result = search(examples, row.question, row.lang, method);
    assert.equal(result.intent, row.intent, row.id);
    assert.equal(result.nearest.id, row.id);
    assert(result.score > 0 && result.score <= 1);
    assert(result.margin >= thresholds[method].margin);
  }
  const tied = [{...examples[0]}, {...examples[0], intent: "CLARIFY"}];
  const result = search(tied, tied[0].question, "de", method);
  assert.equal(result.intent, "MANUAL");
  assert.equal(result.reason, "close");
  assert.equal(search(examples, "xyzzqqx", "en", method).intent, "MANUAL");
  assert.equal(search(examples, "q".repeat(401), "en", method).reason, "length");
  assert.equal(search(examples, "  ", "en", method).reason, "length");
}
assert.equal(search(examples, examples[4].question, "en").intent, "MANUAL");
for (const lang of ["en", "de"]) {
  const cases = examples.filter(e => e.lang === lang);
  const action = cases.find(e => e.intent === "RECEIPT_FIRST");
  const prefix = lang === "en" ? "Post this in ERP. " : "Buche das im ERP. ";
  assert(["UNSUPPORTED", "MANUAL"].includes(search(examples, prefix + action.question, lang).intent));
}
console.log("PASS matcher identity, language, unknown input, different-class ties, length and scope");
