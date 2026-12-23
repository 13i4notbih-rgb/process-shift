// Run the generated script with Node built-ins. Import the actual downloads with review.
"use strict";
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const read = file => fs.readFileSync(file, "utf8");
const page = read("out/demo/index.html");
const plan = JSON.parse(read("examples/repair-run.json")).result.plan;

function loadPage(customize = () => {}) {
  const elements = new Map(), downloads = new Map();
  const modes = [], filters = [], items = [];
  let focused, current;
  for (const [tag, name] of page.matchAll(/<(button|div|section|span|details|script|p|select|textarea|a|strong)\b[^>]*>/g)) {
    const attrs = Object.fromEntries([...tag.matchAll(/([\w-]+)="([^"]*)"/g)].map(m => m.slice(1)));
    const el = {
      value: name === "select" ? "en" : "",
      hidden: /\shidden\b/.test(tag),
      dataset: {mode: attrs["data-mode"], filter: attrs["data-filter"], state: attrs["data-state"]},
      getAttribute: key => attrs[key],
      setAttribute(key, value) { attrs[key] = value; },
      set innerHTML(_) { throw Error("Unexpected HTML insertion"); },
      focus() { focused = this; }
    };
    if (attrs.id) {
      assert(!elements.has(attrs.id));
      elements.set(attrs.id, el);
    }
    if (name === "button" && el.dataset.mode) modes.push(el);
    if (el.dataset.filter) filters.push(el);
    if (el.dataset.state) items.push(el);
    if (["modes", "filters"].includes(attrs.class)) elements.set("." + attrs.class, el);
  }
  const get = id => { assert(elements.has(id), id); return elements.get(id); };
  const scripts = [...page.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)];
  assert.equal(scripts.length, 2);
  const model = JSON.parse(scripts[0][1]);
  customize(model);
  get("model").textContent = JSON.stringify(model);
  const selectors = {"button[data-mode]": modes, "button[data-filter]": filters, "details[data-state]": items};
  vm.runInNewContext(scripts[1][1], {
    document: {
      getElementById: get, querySelector: get, querySelectorAll: selector => selectors[selector],
      createElement(tag) {
        assert.equal(tag, "a");
        return {click() { downloads.set(this.download, current); }};
      }
    },
    Blob: class { constructor(parts) { this.body = parts.join(""); } },
    URL: {createObjectURL(blob) { current = blob.body; return "blob:test"; }, revokeObjectURL() {}},
    setTimeout: fn => fn()
  }, {timeout: 2000});
  return {get, modes, filters, items, downloads, model, focus: () => focused};
}

const selected = group => group.filter(el => el.getAttribute("aria-pressed") === "true");
const {get, modes, filters, items} = loadPage();
const visible = () => items.filter(el => !el.hidden).map(el => el.dataset.state);
assert.equal(get(".filters").hidden, false);
assert.equal(get(".modes").hidden, false);
assert.deepEqual(visible(), ["BLOCK", "BLOCK"]);
assert.deepEqual(modes.map(el => el.dataset.mode), ["observed", "strict"]);
const counts = {ALL: 10, BLOCK: 2, PASS: 2, REVIEW: 5, EXCLUDED: 1};
assert.deepEqual(filters.map(el => el.dataset.filter).sort(), Object.keys(counts).sort());
for (const filter of filters) {
  filter.onclick();
  for (const mode of modes) {
    mode.onclick();
    assert.deepEqual(selected(modes), [mode]);
    assert.deepEqual(selected(filters), [filter]);
    assert.equal(get("policy").dataset.mode, mode.dataset.mode);
    const group = filter.dataset.filter;
    assert.equal(visible().length, counts[group]);
    if (group !== "ALL") assert(visible().every(state => state === group));
  }
}
console.log("PASS both policy views and all five filters");

function ask(ui, question, lang) {
  const {get} = ui;
  get("language").value = lang;
  get("language").onchange();
  get("query").value = question;
  get("query").oninput();
  get("suggest").onclick();
}

for (const lang of ["en", "de"]) {
  const ui = loadPage();
  const {get, modes, filters, items} = ui;
  const mode = lang === "en" ? "strict" : "observed";
  const prior = modes.find(button => button.dataset.mode !== mode);
  prior.onclick();
  filters.find(button => button.dataset.filter === "REVIEW").onclick();
  get("language").value = lang;
  get("language").onchange();
  get("example").onclick();
  const sample = ui.model.examples.find(row => row.id === (lang === "en" ? "013" : "005"));
  assert.equal(get("query").value, sample.question);
  get("query").onkeydown({key: "Enter", preventDefault() {}});
  assert.equal(get("policy").dataset.mode, prior.dataset.mode);
  assert.equal(selected(filters)[0].dataset.filter, "REVIEW");
  assert(!get("confirm").hidden && get("evidence").hidden);
  assert(get("match").textContent.includes(sample.question));
  get("confirm").onclick();
  assert.equal(get("policy").dataset.mode, mode);
  assert.equal(selected(filters)[0].dataset.filter, "BLOCK");
  assert(items.find(item => !item.hidden).open);
  assert.match(get("answer").textContent, /2 of 4/);
  assert.match(get("answer").textContent, mode === "strict" ? /would be blocked/ : /invoice first/);
  assert.match(get("reason").textContent, /Item B.*b2.*72 hours.*b3/);
  assert(!get("evidence").hidden && get("confirm").hidden);
  assert.equal(get("evidence").getAttribute("href"), "#cases");
  assert.equal(ui.focus(), get("evidence"));
  assert.equal(ui.downloads.size, 0);
  assert(!get("actions").hidden && get("ticket").hidden && get("copy").hidden);
}
console.log("PASS DE/EN suggestions, explicit confirmation and evidence");

{
  const ui = loadPage();
  const {get, filters, modes, model} = ui;
  const question = id => model.examples.find(row => row.id === id).question;
  for (const reset of [
    () => { get("query").value = ""; get("query").oninput(); },
    () => { get("language").value = "en"; get("language").onchange(); },
    () => get("cancel").onclick(),
    () => get("query").onkeydown({key: "Escape"}),
    () => modes[1].onclick(),
    () => filters[0].onclick()
  ]) {
    ask(ui, question("005"), "de");
    assert(!get("confirm").hidden);
    reset();
    assert(get("response").hidden && get("confirm").hidden);
    get("confirm").onclick();
    assert.equal(get("policy").dataset.mode, "strict");
  }
  ask(ui, question("005"), "de");
  get("query").value += "changed"; // A stale event cannot confirm an edited question.
  get("confirm").onclick();
  assert.equal(get("policy").dataset.mode, "strict");
  for (const [q, lang, message] of [
    ["", "en", /1–400/], ["  ", "de", /1–400/], ["x".repeat(401), "en", /1–400/],
    ["🧊".repeat(400), "de", /manually/], ["zqxvzx", "en", /manually/],
    [question("007"), "de", /recorded history/], [question("022"), "en", /payment/],
    [question("011"), "de", /write to an ERP/], [question("023"), "en", /Outside/]
  ]) {
    ask(ui, q, lang);
    assert.match(get("answer").textContent + get("reason").textContent, message);
    assert(get("confirm").hidden && get("evidence").hidden);
    get("confirm").onclick();
    assert.equal(get("policy").dataset.mode, "strict");
  }
  assert.equal(ui.downloads.size, 0);
  assert(!get("actions").hidden);
}
console.log("PASS edits, language changes, cancel, manual selection, limits and non-actionable questions");

{
  const unsafe = '<img src=x onerror="alert(1)">';
  const ui = loadPage(model => {
    model.examples.find(row => row.id === "013").question += unsafe;
    model.evidence.example = unsafe;
  });
  const {get} = ui;
  get("example").onclick();
  get("suggest").onclick();
  assert(get("match").textContent.includes(unsafe));
  get("confirm").onclick();
  assert.equal(get("reason").textContent, unsafe);
  const empty = loadPage(model => { model.evidence = {decidable: 0, blocked: 0, filter: "ALL"}; });
  empty.get("example").onclick();
  empty.get("suggest").onclick();
  empty.get("confirm").onclick();
  assert.match(empty.get("answer").textContent, /No assessable/);
  assert.equal(selected(empty.filters)[0].dataset.filter, "ALL");
}
console.log("PASS text-only rendering and no assessable items");

for (const decision of ["approve", "reject"]) {
  const ui = loadPage();
  const {get, downloads, focus} = ui;
  const approved = decision === "approve";
  assert.equal(get("actions").hidden, false);
  assert(get("ticket").hidden && get("copy").hidden);
  get("ticket").onclick();
  get("copy").onclick();
  assert.equal(downloads.size, 0);
  get(decision).onclick();
  get(approved ? "reject" : "approve").onclick(); // A second choice cannot rewrite the first.
  assert(get("actions").hidden && !get("ticket").hidden);
  assert.equal(focus(), get("ticket"));
  assert.equal(get("copy").hidden, !approved);
  const status = get("status").textContent;
  ask(ui, ui.model.examples.find(r => r.id === "005").question, "de");
  get("confirm").onclick();
  ui.modes[1].onclick();
  assert.equal(get("status").textContent, status);
  assert(get("actions").hidden && !get("ticket").hidden);
  assert.equal(get("copy").hidden, !approved);
  assert.equal(downloads.size, 0);
  get("ticket").onclick();
  get("copy").onclick(); // Even a direct call after rejection must not export a copy.
  assert.equal(downloads.size, approved ? 2 : 1);
  const ticket = downloads.get("ProcessShift-decision.json");
  assert.deepEqual(JSON.parse(ticket), {id: plan.id, decision, actor: "offline-browser"});

  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "processshift-demo-"));
  try {
    const file = path.join(dir, "decision.json");
    fs.writeFileSync(file, ticket);
    execFileSync("python3", ["-B", "-m", "processshift.review", "--decision", file, "--out", dir]);
    const queue = JSON.parse(read(path.join(dir, "queue.json")));
    assert.equal(queue.length, 1);
    assert.equal(queue[0].id, plan.id);
    assert.equal(queue[0].state, approved ? "APPROVED" : "REJECTED");
    const target = "corrected-" + plan.id + ".json";
    assert.deepEqual(fs.readdirSync(dir).filter(name => name.startsWith("corrected-")), approved ? [target] : []);
    if (approved) {
      const expected = JSON.parse(JSON.stringify(plan.snapshot));
      const receipt = expected.receipts[0];
      assert.equal(expected.invoice.purchase_receipt, null);
      assert.equal(expected.invoice.pr_detail, null);
      expected.invoice.purchase_receipt = receipt.name;
      expected.invoice.pr_detail = receipt.line;
      assert.deepEqual(JSON.parse(downloads.get("ProcessShift-corrected.json")), [expected]);
      assert.deepEqual(JSON.parse(read(path.join(dir, target))), [expected]);
    }
    console.log("PASS", decision, "→ demo export → isolated review import");
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
}
