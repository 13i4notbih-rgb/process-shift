// Execute the actual inline script with a small DOM double and verify CLI imports.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { execFileSync } = require("node:child_process");

const read = file => fs.readFileSync(file, "utf8");
const fixture = JSON.parse(read("examples/repair-run.json"));
const plan = fixture.result.plan;

function loadPage(file) {
  const page = read(file);
  const scripts = [...page.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)];
  assert.equal(scripts.length, 2);
  const downloads = new Map(), elements = new Map();
  let current;
  function element(hidden = false) {
    return {
      hidden, children: [],
      append(...args) { this.children.push(...args); },
      click() {
        if (!this.download) return this.onclick();
        assert(!downloads.has(this.download));
        downloads.set(this.download, current);
      }
    };
  }
  for (const [tag, id] of page.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)) {
    assert(!elements.has(id));
    elements.set(id, element(/\shidden\b/.test(tag)));
  }
  const get = id => { assert(elements.has(id), id); return elements.get(id); };
  get("model").textContent = scripts[0][1];
  vm.runInNewContext(scripts[1][1], {
    document: { getElementById: get, createElement: () => element(), createTextNode: v => v },
    URL: { createObjectURL(blob) { current = blob.body; return "blob:test"; }, revokeObjectURL() {} },
    Blob: class { constructor(parts) { this.body = parts.join(""); } },
    setTimeout: fn => fn()
  }, {timeout: 2000});
  return {get, downloads};
}

for (const approve of [true, false]) {
  const { get, downloads } = loadPage("out/review/review.html");
  assert.equal(get("controls").hidden, false);
  assert.equal(get("trail").children.length, 6);
  assert.equal(get("actions").children.length, 1);
  assert(get("run").href.endsWith("/" + fixture.run));
  assert(get("labInfo").textContent.includes(fixture.result.draft));
  get("copy").click();
  get("download").click();
  assert.equal(downloads.size, 0);
  get(approve ? "accept" : "deny").click();
  get(approve ? "deny" : "accept").click(); // A second click cannot change the decision.
  assert.equal(get("actions").children.length, 2);
  assert.equal(get("controls").hidden, true);
  assert.equal(get("download").hidden, false);
  assert.equal(get("copy").hidden, !approve);
  get("download").click();
  get("copy").click();
  assert.equal(downloads.size, approve ? 2 : 1);
  const body = downloads.get("ProcessShift-decision.json");
  const decision = approve ? "approve" : "reject";
  assert.deepEqual(JSON.parse(body), {id: plan.id, decision, actor: "offline-browser"});

  const dir = fs.mkdtempSync(path.join("out", "ps-review-"));
  try {
    const ticket = path.join(dir, "decision.json");
    fs.writeFileSync(ticket, body);
    execFileSync("python3", ["-B", "-m", "processshift.review", "--out", dir, "--decision", ticket]);
    const [item] = JSON.parse(read(path.join(dir, "queue.json")));
    assert.equal(item.state, approve ? "APPROVED" : "REJECTED");
    const restored = loadPage(path.join(dir, item.page));
    assert.equal(restored.get("controls").hidden, true);
    assert.equal(restored.get("copy").hidden, !approve);
    const target = path.join(dir, "corrected-" + plan.id + ".json");
    assert.equal(fs.existsSync(target), approve);
    if (approve) {
      const expected = JSON.parse(JSON.stringify(plan.snapshot));
      Object.assign(expected.invoice, plan.changes);
      assert.deepEqual(JSON.parse(downloads.get("ProcessShift-corrected.json")), [expected]);
      assert.deepEqual(JSON.parse(read(target)), [expected]);
    }
    console.log("PASS", decision, "→ JSON export → CLI import → saved review");
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
}
