const { test: nodeTest, before, after } = require("node:test");
const test = (name, fn) => nodeTest(name, { timeout: 30000 }, fn);
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { readFile } = require("node:fs/promises");
const launch = require("./launch.cjs");
const { fixture, fail, dataset, summary, all, single, ids, audit } = require("./fixtures.cjs");

let browser;
before(async () => {
  browser = await launch();
});
after(async () => { await browser?.close(); });

async function screen(t, options) {
  const mock = await fixture(browser, options);
  t.after(async () => {
    await mock.page.context().close();
    assert.deepEqual(mock.problems, []);
  });
  return mock;
}

function until(page, selector, text) {
  return page.waitForFunction(([selector, text]) =>
    document.querySelector(selector)?.textContent.includes(text), [selector, text]);
}

function gate() {
  let enter, release;
  const started = new Promise(resolve => { enter = resolve; });
  const held = new Promise(resolve => { release = resolve; });
  const wait = () => { enter(); return held; };
  return { started, release, wait };
}

async function download(page) {
  const file = page.waitForEvent("download");
  await page.click("#export");
  return JSON.parse(await readFile(await (await file).path(), "utf8"));
}

test("keyboard control, confirmation reset, double submit and safe retry with a frozen key", async t => {
  const m = await screen(t);
  const { page } = m;
  const first = gate();
  const posts = [];
  m.intercept = async call => {
    if (call.method !== "POST") return;
    posts.push(call);
    if (posts.length === 1) {
      await first.wait();
      return "disconnect";
    }
    if (posts.length === 2) return { status: 200, json: { run_id: ids.all } };
  };
  assert.equal(await page.getAttribute("#token", "type"), "password");
  await m.connect();
  await page.waitForSelector("#setup");
  assert.equal(m.calls[0].path, "/v1/datasets");
  assert.equal(await page.inputValue("#token"), "");
  assert.equal(await page.inputValue("#dataset"), dataset.dataset_id);
  assert.equal(await page.textContent("#version"), dataset.policy_version);
  assert.deepEqual(await page.locator("#case-filter option").evaluateAll(nodes => nodes.map(n => n.value)), ["", ..."ABCDEFGHIJ"]);
  assert.ok(await page.isDisabled("#start"));
  await page.focus("#confirm");
  await page.keyboard.press("Space");
  assert.ok(await page.isEnabled("#start"));
  await page.selectOption("#case-filter", "E");
  assert.equal(await page.isChecked("#confirm"), false);
  assert.ok(await page.isDisabled("#start"));
  await page.selectOption("#case-filter", "");
  await page.check("#confirm");
  await page.keyboard.press("Tab");
  assert.ok(await page.locator("#start:focus").count());
  await page.keyboard.press("Enter");
  await first.started;
  await page.evaluate(() => document.getElementById("command").requestSubmit());
  assert.ok(await page.isDisabled("#start"));
  assert.ok(await page.isDisabled("#case-filter"));
  assert.equal(posts.length, 1);
  first.release();
  await until(page, "#delta", "72 hours");
  assert.equal(posts.length, 2);
  assert.deepEqual(posts[0], posts[1]);
  assert.match(posts[0].key, /^[!-~]{1,128}$/);
  assert.deepEqual(posts[0].payload, { ...dataset, filters: { case_id: null }, confirmed: true });
  await page.click("#new-run");
  assert.equal(await page.isChecked("#confirm"), false);
  await m.start("E");
  await until(page, "#fraction", "Insufficient data");
  assert.equal(posts.length, 3);
  assert.notEqual(posts[0].key, posts[2].key);
  assert.equal(posts[2].payload.filters.case_id, "E");
  await until(page, "#reason", "AMBIGUOUS_TIME");
  const times = await page.locator("#timeline time").allTextContents();
  assert.equal(times[1], times[2]);
  await page.click('[data-status="BLOCK"]');
  await until(page, "#page-message", "No items");
  assert.equal(await page.locator("#cases button").count(), 0);
  assert.ok(await page.isHidden("#detail"));
  assert.deepEqual(await download(page), { run_id: ids.single, summary: single, filters: { status: "BLOCK" }, items: [] });
});

test("reopen by ID, server-ordered UTC history, cursor pages, filters and full event details", async t => {
  const m = await screen(t);
  const { page } = m;
  await m.connect();
  await page.click("#open-run");
  await page.keyboard.press("Escape");
  assert.ok(await page.isHidden("#existing"));
  await m.open(ids.all);
  await until(page, "#delta", "72 hours");
  assert.equal(await page.textContent("#run-id"), ids.all);
  assert.equal(await page.textContent("#status"), "SUCCEEDED");
  assert.equal(await page.textContent("#fraction"), "50%");
  assert.equal(await page.textContent("#denominator"), "2 of 4");
  assert.equal(await page.textContent("#reason"), "INVOICE_BEFORE_RECEIPT");
  assert.equal(await page.locator("#cases button").count(), 5);
  await page.focus("#timeline li:nth-child(2) summary");
  await page.keyboard.press("Enter");
  await until(page, "#timeline details[open]", "INVOICE · GOODS · 2025-02-02T10:00:00.000Z");
  await page.click("#next");
  await until(page, "#delta", "2.5 hours");
  assert.equal(await page.textContent("#item"), "Item J");
  assert.equal(await page.getAttribute("#timeline li:nth-child(2) time", "datetime"), "2025-05-06T09:30:00.000Z");
  assert.match(await page.textContent("#timeline li:nth-child(2) time"), /09:30:00/);
  assert.ok(await page.isDisabled("#next"));
  assert.equal(m.calls.filter(c => c.path.endsWith("/cases")).at(-1).query.cursor, "5+all&more=");
  await page.click("#previous");
  await until(page, "#delta", "72 hours");
  await page.click("#next");
  await until(page, "#delta", "2.5 hours");
  await page.click('[data-status="BLOCK"]');
  await until(page, "#delta", "72 hours");
  assert.equal(await page.textContent("#page"), "Page 1");
  assert.deepEqual(m.calls.filter(c => c.path.endsWith("/cases")).at(-1).query, { status: "BLOCK", limit: "5" });
  assert.equal(await page.locator("#cases button").count(), 2);
  await page.press('[data-case="J"]', "Space");
  await until(page, "#delta", "2.5 hours");
  await page.press("#audit summary", "Enter");
  await page.waitForSelector("#entries li");
  assert.deepEqual(await page.locator("#entries code").allTextContents(), audit.map(e => e.event));
  assert.equal(m.calls.filter(call => call.method === "POST").length, 0);
});

test("pause stops polling only, resume observes retries and terminal states stop checks", async t => {
  const m = await screen(t);
  const { page } = m;
  const states = ["QUEUED", "RUNNING", "RETRY_WAIT", "SUCCEEDED"];
  let checks = 0;
  m.intercept = call => {
    if (call.path === "/v1/runs/" + ids.all) {
      const state = states[checks++];
      if (state !== "SUCCEEDED") return { json: { run_id: ids.all, state } };
    }
    if (call.path === "/v1/runs/" + ids.other) {
      return { json: { run_id: ids.other, state: "FAILED", code: "PROCESSING_ERROR" } };
    }
  };
  await m.connect();
  await m.open(ids.all);
  await until(page, "#status", "QUEUED");
  await page.click("#pause");
  await until(page, "#message", "simulation continues");
  await page.waitForTimeout(1100);
  assert.equal(checks, 1);
  await page.click("#pause");
  await until(page, "#status", "RUNNING");
  await until(page, "#status", "RETRY_WAIT");
  await until(page, "#status", "SUCCEEDED");
  assert.equal(checks, 4);
  assert.ok(await page.isHidden("#pause"));
  await m.open(ids.other);
  await until(page, "#status", "FAILED");
  assert.match(await page.textContent("#message"), /PROCESSING_ERROR/);
  assert.ok(await page.isHidden("#results"));
  assert.ok(await page.isHidden("#pause"));
  assert.ok(m.calls.every(c => c.method === "GET"));
});

test("401 clears the session, 403 preserves read access and all 404s look alike", async t => {
  const m = await screen(t);
  const { page } = m;
  m.intercept = () => fail(401);
  await m.connect();
  await until(page, "#login-error", "Token rejected");
  assert.ok(await page.isHidden("#workspace"));
  m.intercept = c => c.method === "POST" ? fail(403) : undefined;
  m.token = randomUUID();
  await m.connect();
  await m.start();
  await until(page, "#error", "permission");
  await m.open(ids.all);
  await until(page, "#delta", "72 hours");
  await page.click("#switch-user");
  assert.equal(await page.inputValue("#token"), "");
  assert.equal((await page.content()).includes(ids.all), false);
  assert.equal((await page.content()).includes("INVOICE_BEFORE_RECEIPT"), false);
  m.token = randomUUID();
  m.intercept = c => c.path.endsWith(ids.all) ? { status: 404, json: { code: "OTHER_COMPANY", request_id: ids.other } } : undefined;
  await m.connect();
  await m.open(ids.all);
  await until(page, "#error", "Run not found");
  const message = await page.textContent("#error");
  await m.open(ids.other);
  await until(page, "#error", "Run not found");
  assert.equal(message, await page.textContent("#error"));
  assert.ok(!(await page.content()).includes("OTHER_COMPANY"));
  assert.equal(m.calls.filter(c => c.method === "POST").length, 1);
});

test("409 and 422 require new confirmation, 503 and lost responses retain the same POST", async t => {
  const m = await screen(t);
  const { page } = m;
  const replies = [fail(409), fail(422), fail(503), "disconnect", "disconnect"];
  m.intercept = c => c.method === "POST" ? replies.shift() : undefined;
  await m.connect();
  await m.start();
  await until(page, "#error", "conflict");
  assert.ok(await page.isDisabled("#start"));
  await m.start();
  await until(page, "#error", "parameters");
  assert.ok(await page.isDisabled("#start"));
  await m.start();
  await until(page, "#error", "temporarily unavailable");
  await page.click("#retry-run");
  await until(page, "#error", "Connection lost");
  await page.click("#retry-run");
  await until(page, "#delta", "72 hours");
  const posts = m.calls.filter(call => call.method === "POST");
  assert.equal(posts.length, 6);
  assert.equal(new Set(posts.map(c => c.key)).size, 3);
  for (const post of posts.slice(3)) assert.deepEqual(post, posts[2]);
});

test("retry status, page, detail and audit independently without repeating a POST", async t => {
  const m = await screen(t);
  const { page } = m;
  const root = "/v1/runs/" + ids.all;
  const errs = new Map([[root, 503], [root + "/cases", 409], [root + "/cases/B", 422], [root + "/audit", 503]]);
  m.intercept = c => {
    const status = errs.get(c.path);
    errs.delete(c.path);
    if (status) return fail(status);
  };
  await m.connect();
  await m.start();
  await page.click("#retry-status");
  await page.click("#retry-page");
  await page.click("#retry-detail");
  await until(page, "#delta", "72 hours");
  await page.click("#audit summary");
  await page.click("#retry-audit");
  await page.waitForSelector("#entries li");
  assert.equal(errs.size, 0);
  assert.equal(m.calls.filter(c => c.method === "POST").length, 1);
});

async function finishLate(page, held, fragment) {
  const response = page.waitForResponse(r => r.url().includes(fragment));
  held.release();
  await (await response).finished();
  await page.evaluate(() => new Promise(requestAnimationFrame));
}

test("late status and authentication failures cannot replace a newer run", async t => {
  const m = await screen(t, { ignoreAbort: true });
  const { page } = m;
  const old = gate();
  m.intercept = async c => {
    if (c.path.endsWith(ids.all)) {
      await old.wait();
      return fail(401);
    }
  };
  await m.connect();
  await m.open(ids.all);
  await old.started;
  await m.open(ids.single);
  await until(page, "#reason", "AMBIGUOUS_TIME");
  await finishLate(page, old, ids.all);
  assert.equal(await page.textContent("#run-id"), ids.single);
  assert.equal(await page.textContent("#status"), "SUCCEEDED");
  assert.ok(await page.isHidden("#login"));
  assert.ok(await page.evaluate(() => window.abortCount > 0));
});

test("slow detail and filter responses are isolated from the current selection", async t => {
  const m = await screen(t, { ignoreAbort: true });
  const { page } = m;
  await m.connect();
  await m.open(ids.all);
  await until(page, "#delta", "72 hours");
  const detail = gate();
  const review = gate();
  m.intercept = async c => {
    if (c.path.endsWith("/cases/A")) await detail.wait();
    if (c.query.status === "REVIEW") await review.wait();
  };
  await page.click('[data-case="A"]');
  await detail.started;
  assert.equal(await page.locator("#timeline time").count(), 0);
  await page.click('[data-case="B"]');
  await until(page, "#delta", "72 hours");
  await finishLate(page, detail, "/cases/A");
  assert.equal(await page.textContent("#item"), "Item B");
  await page.click('[data-status="REVIEW"]');
  await review.started;
  await page.click('[data-status="BLOCK"]');
  await until(page, "#delta", "72 hours");
  await finishLate(page, review, "status=REVIEW");
  assert.equal(await page.locator("#cases button").count(), 2);
  assert.equal(await page.textContent("#item"), "Item B");
  assert.equal(await page.evaluate(() => window.abortCount), 2);
});

test("switch user revokes pending creation, clears previous evidence and leaves no stored token", async t => {
  const m = await screen(t, { ignoreAbort: true });
  const { page } = m;
  const post = gate();
  m.intercept = async c => {
    if (c.method === "POST") await post.wait();
  };
  await m.connect();
  await m.start();
  await post.started;
  await page.click("#switch-user");
  assert.equal(await page.evaluate(() => window.abortCount), 1);
  assert.equal(await page.inputValue("#token"), "");
  assert.equal((await page.content()).includes(m.token), false);
  assert.deepEqual(await page.evaluate(() => [localStorage.length, sessionStorage.length, document.cookie]), [0, 0, ""]);
  m.token = randomUUID();
  await m.connect();
  await m.open(ids.single);
  await until(page, "#reason", "AMBIGUOUS_TIME");
  await finishLate(page, post, "/v1/runs");
  assert.equal(await page.textContent("#run-id"), ids.single);
  assert.equal(m.calls.filter(c => c.path.endsWith(ids.all)).length, 0);
  m.intercept = () => fail(401);
  await page.click("#audit summary");
  await until(page, "#login-error", "Token rejected");
  const document = await page.content();
  assert.ok(!document.includes(ids.single) && !document.includes("AMBIGUOUS_TIME"));
  assert.equal(await page.locator("#cases li").count(), 0);
});

test("export restarts at the first page and projects only the selected contract fields", async t => {
  const m = await screen(t);
  const { page } = m;
  m.size = 2;
  m.intercept = (c, reply) => {
    if (c.path.endsWith("/cases")) {
      const { items, next_cursor } = reply().json;
      return { json: { items: items.map(item => ({ ...item, headers: { Authorization: "unexpected" } })), next_cursor } };
    }
  };
  await m.connect();
  await m.open(ids.all);
  await until(page, "#delta", "72 hours");
  await page.click("#next");
  await until(page, "#reason", "SCOPE_UNCERTAIN");
  const file = await download(page);
  assert.equal(JSON.stringify(file).includes(m.token), false);
  assert.deepEqual(file, { run_id: ids.all, summary, filters: { status: null }, items: all });
  assert.equal(await page.textContent("#page"), "Page 2");
  await page.click('[data-status="REVIEW"]');
  // Both selections begin with item C. Wait for the new page before reading its detail.
  await until(page, "#page", "Page 1");
  await until(page, "#reason", "SCOPE_UNCERTAIN");
  assert.match(await page.textContent("#export-scope"), /Review · all pages/);
  const start = m.calls.length;
  assert.deepEqual(await download(page), {
    run_id: ids.all, summary, filters: { status: "REVIEW" }, items: all.filter(x => x.state === "REVIEW")
  });
  const pages = m.calls.slice(start);
  assert.ok(pages.every(c => c.path.endsWith("/cases") && c.query.status === "REVIEW"));
  assert.deepEqual(pages.map(c => c.query.cursor), [undefined, "2+REVIEW&more=", "4+REVIEW&more="]);
});

test("interrupted, truncated, duplicated and credential-bearing pages never yield a partial file", async t => {
  const m = await screen(t);
  const { page } = m;
  const files = [];
  page.on("download", file => files.push(file.suggestedFilename()));
  await m.connect();
  await m.open(ids.all);
  await until(page, "#delta", "72 hours");
  for (const fault of [
    "disconnect", fail(503),
    { json: { items: [], next_cursor: null } },
    { json: { items: all.slice(0, 5), next_cursor: null } },
    { json: { items: all.slice(5), next_cursor: "5+all&more=" } },
    { json: { items: all.slice(5), next_cursor: m.token } }
  ]) {
    m.intercept = c => c.query.cursor ? fault : undefined;
    await page.click("#export");
    await until(page, "#export-message", "No file");
    assert.ok(await page.isEnabled("#export"));
  }
  assert.deepEqual(files, []);
});

test("changing user midway through a slow export prevents download", async t => {
  const m = await screen(t, { ignoreAbort: true });
  const { page } = m;
  let downloads = 0;
  page.on("download", () => downloads++);
  await m.connect();
  await m.open(ids.all);
  await until(page, "#delta", "72 hours");
  const second = gate();
  m.intercept = async c => {
    if (c.query.cursor) await second.wait();
  };
  await page.click("#export");
  await second.started;
  await page.click("#switch-user");
  await finishLate(page, second, "cursor=");
  assert.ok(await page.isVisible("#login"));
  assert.equal(downloads, 0);
});

test("a non-default API result drives totals and no server text becomes markup", async t => {
  const m = await screen(t);
  const { page } = m;
  const unsafe = '<img src="bad" onerror="alert(1)">';
  const data = {
    events: 11, duplicates: 0, cases: 3, counts: { PASS: 2, BLOCK: 1, REVIEW: 0, EXCLUDED: 0 },
    decidable: 3, blocked_fraction: 1 / 3
  };
  m.intercept = c => {
    if (c.path.endsWith(ids.all)) return { json: { run_id: ids.all, state: "SUCCEEDED", summary: data } };
    if (c.path.endsWith("/cases")) return { json: { items: [all[0], all[1], all[8]], next_cursor: null } };
    if (c.path.endsWith("/cases/B")) return { json: { ...all[1], timeline: [{ ...all[1].timeline[0], id: unsafe }] } };
  };
  await m.connect();
  await m.open(ids.all);
  await until(page, "#timeline", unsafe);
  assert.equal(await page.textContent("#fraction"), "33.3%");
  assert.equal(await page.textContent("#denominator"), "1 of 3");
  assert.equal(await page.textContent("#total"), "3 purchase items");
  assert.match(await page.textContent("#events"), /11 events/);
  assert.equal(await page.locator("img").count(), 0);
});

test("keyboard and narrow layouts keep results, focus and timeline controls reachable", async t => {
  const m = await screen(t);
  const { page } = m;
  await page.setViewportSize({ width: 390, height: 844 });
  await m.connect();
  await m.start();
  await until(page, "#delta", "72 hours");
  for (const width of [1440, 1024, 844, 768, 390, 375, 320]) {
    await page.setViewportSize({ width, height: width === 844 ? 390 : 844 });
    const dimensions = await page.evaluate(() => ({
      width: document.documentElement.scrollWidth,
      controls: [...document.querySelectorAll("button, summary")].filter(n => n.offsetWidth)
        .every(n => n.offsetHeight >= 44 && n.offsetWidth >= 44),
      reducedMotion: matchMedia("(prefers-reduced-motion: reduce)").matches
    }));
    assert.deepEqual(dimensions, { width, controls: true, reducedMotion: true });
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.press('[data-case="E"]', "Enter");
  await until(page, "#reason", "AMBIGUOUS_TIME");
  assert.ok(await page.locator("#item:focus").count());
  await page.keyboard.press("Tab");
  assert.ok(await page.locator("#timeline summary:focus").count());
  await page.keyboard.press("Space");
  assert.ok(await page.locator("#timeline details[open]").count());
});
