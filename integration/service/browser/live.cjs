// Real same-origin traffic only. Lose the first acknowledgement after the API commits.
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { readFile } = require("node:fs/promises");
const { join } = require("node:path");
const { stdin } = require("node:process");
const { text } = require("node:stream/consumers");
const launch = require("../../../ui/web/tests/launch.cjs");
const axe = launch.pinned("axe-core");

const origin = "http://127.0.0.1:" + Number(process.argv[2]);
const output = process.argv[3];
const fixture = require("../../../acceptance/backend/acceptance.json");
const history01 = require("../../../acceptance/history/expected.json")["mini-01"];
let step = "starting Chromium";

async function check(browser, tokens) {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 980 }, reducedMotion: "reduce",
    timezoneId: "Europe/Vienna", serviceWorkers: "block", acceptDownloads: true,
  });
  page.setDefaultTimeout(20000);
  const post = [];
  const observed = [];
  const findings = [];
  const checks = [];
  const report = {
    chromium: browser.version(), node: process.version, axe: axe.version,
    playwright: launch.pinned("playwright-core/package.json").version,
  };
  const secret = value => Object.values(tokens).some(t => String(value).includes(t));
  page.on("pageerror", () => findings.push("script error"));
  page.on("console", message => {
    if (secret(message.text())) findings.push("token in console");
    if (message.text().includes("Content Security Policy")) findings.push("CSP violation");
  });
  page.on("response", reply => observed.push([reply.request().method(), new URL(reply.url()).pathname, reply.status()]));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || secret(url.href)) {
      findings.push("unexpected URL");
      return route.abort();
    }
    const headers = request.headers();
    if (!/^\/v[12]\//.test(url.pathname) && headers.authorization) findings.push("non-API credential");
    if (request.method() === "POST") {
      post.push({ key: headers["idempotency-key"], body: request.postData() });
      if (post.length === 1) {
        try {
          const reply = await route.fetch({ maxRedirects: 0, maxRetries: 0 });
          assert.equal(reply.status(), 202);
          report.run_id = (await reply.json()).run_id;
          await reply.dispose();
        } catch {
          findings.push("first POST was not accepted");
        }
        return route.abort("connectionreset");
      }
    }
    return route.continue();
  });

  async function get(path) {
    const reply = await page.request.get(origin + path, {
      headers: { Authorization: "Bearer " + tokens.PS_A_TOKEN }, maxRedirects: 0,
    });
    assert.equal(reply.status(), 200);
    return reply.json();
  }

  async function safePage() {
    assert.equal(await page.inputValue("#token"), "");
    assert(!secret(await page.content()));
    assert.deepEqual(await page.context().cookies(), []);
    assert.deepEqual(await page.evaluate(async () => [
      localStorage.length, sessionStorage.length, (await indexedDB.databases()).length,
      (await caches.keys()).length,
    ]), [0, 0, 0, 0]);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }

  async function accessibility(screen) {
    await safePage();
    const violations = await page.evaluate(async () => {
      const result = await axe.run(document, { runOnly: {
        type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
      } });
      return result.violations.map(v => [v.id, v.nodes.map(n => n.target)]);
    });
    if (violations.length) console.error("Accessibility selectors", screen, JSON.stringify(violations));
    assert.deepEqual(violations, []);
    checks.push(screen);
  }

  async function connect(account) {
    await page.fill("#token", tokens["PS_" + account + "_TOKEN"]);
    await page.click("#connect");
    await page.waitForSelector("#setup");
    assert.equal(await page.inputValue("#dataset"), fixture.request.dataset_id);
    assert.equal(await page.textContent("#version"), fixture.request.policy_version);
    await safePage();
  }

  async function start(item = "") {
    await page.selectOption("#case-filter", item);
    assert(await page.isDisabled("#start"));
    await page.check("#confirm");
    await page.click("#start");
  }

  async function reopen(id, status = 200) {
    const before = post.length;
    await page.click("#open-run");
    await page.fill("#existing-id", id);
    const response = page.waitForResponse(origin + "/v1/runs/" + id);
    await page.click("#open");
    assert.equal((await response).status(), status);
    if (status === 200) await until("#status", "SUCCEEDED");
    else await until("#error", "Run not found.");
    assert.equal(post.length, before);
    assert.equal(await page.textContent("#run-id"), id);
  }

  async function until(selector, expected) {
    await page.waitForFunction(([s, value]) => document.querySelector(s)?.textContent === value, [selector, expected]);
  }

  async function inspect(item, rows) {
    const actual = rows.find(row => row.case_id === item);
    const blocked = fixture.blocked.find(row => row.case_id === item);
    await page.click('#cases [data-case="' + item + '"]');
    await until("#delta", blocked.delta_hours + " hours");
    assert.equal(await page.textContent("#reason"), blocked.reason);
    assert.equal(await page.textContent("#item"), "Item " + item);
    const timeline = await page.locator("#timeline time").evaluateAll(nodes => nodes.map(n => n.dateTime));
    assert.deepEqual(timeline, actual.timeline.map(e => new Date(e.utc).toISOString()));
    const events = await page.locator("#timeline code").allTextContents();
    assert.deepEqual(events, actual.timeline.map(e => e.id));
    const invoice = events.indexOf(blocked.invoice);
    const receipt = events.indexOf(blocked.receipt);
    assert.equal((Date.parse(timeline[receipt]) - Date.parse(timeline[invoice])) / 3600000, blocked.delta_hours);
    await page.locator("#timeline summary").nth(invoice).click();
    assert((await page.locator("#timeline details[open] p").textContent()).includes(timeline[invoice]));
    return { item, invoice: timeline[invoice], receipt: timeline[receipt], hours: blocked.delta_hours };
  }

  async function download(id, summary, rows, status) {
    assert((await page.textContent("#export-scope")).includes("all pages"));
    const pending = page.waitForEvent("download");
    await page.click("#export");
    const file = await pending;
    const raw = await readFile(await file.path(), "utf8");
    await file.delete();
    assert(!secret(raw) && !/authorization|idempotency-key|bearer/i.test(raw));
    assert.deepEqual(JSON.parse(raw), {
      run_id: id, summary, filters: { status }, items: rows,
    });
    return rows.length;
  }

  async function history() {
    await page.click("#audit summary");
    await page.waitForSelector("#entries li:nth-child(6)");
    const entries = await page.locator("#entries li code").allTextContents();
    assert.deepEqual(entries, [
      "RUN_CREATED", "JOB_CLAIMED", "ATTEMPT_FAILED", "RETRY_SCHEDULED",
      "JOB_CLAIMED", "RUN_SUCCEEDED",
    ]);
    return entries;
  }

  async function changeUser(user) {
    await page.click("#switch-user");
    await page.waitForSelector("#login");
    assert.equal(await page.textContent("#run-id"), "");
    assert.equal(await page.locator("#cases button, #entries li, #timeline li").count(), 0);
    await safePage();
    await connect(user);
  }

  step = "login and setup";
  await page.goto(origin + "/operator/");
  assert.equal(await page.getAttribute("#token", "type"), "password");
  await page.evaluate(axe.source);
  await accessibility("login");
  await connect("A");
  await accessibility("setup");
  step = "lost post acknowledgement and suspended first attempt";
  await start();
  await until("#status", "RUNNING");
  const path = "/v1/runs/" + report.run_id;
  assert.equal(await page.textContent("#run-id"), report.run_id);
  assert.equal(post.length, 2);
  assert.ok(post[0].key);
  assert.deepEqual(post[0], post[1]);
  assert.deepEqual(JSON.parse(post[0].body), fixture.request);
  assert(observed.some(([method, , status]) => method === "POST" && status === 200));
  await page.click("#pause");
  await until("#pause", "Resume polling");
  await page.click("#pause");
  await until("#status", "SUCCEEDED");
  await until("#fraction", "50%");
  await until("#denominator", "2 of 4");

  step = "recovered B, full audit and desktop capture";
  const rows = (await get(path + "/cases")).items;
  assert.deepEqual(rows.map(it => it.case_id), [..."ABCDEFGHIJ"]);
  report.b = await inspect("B", rows);
  report.audit = await history();
  assert.deepEqual(report.audit, (await get(path + "/audit")).items.map(e => e.event));
  await accessibility("desktop");
  await page.screenshot({ path: join(output, "desktop.png"), fullPage: true, animations: "disabled" });

  step = "cursor page two and all-page export";
  await page.click("#next");
  await until("#page", "Page 2");
  assert.deepEqual(await page.locator("#cases button").evaluateAll(nodes => nodes.map(n => n.dataset.case)), [..."FGHIJ"]);
  report.j = await inspect("J", rows);
  report.export_all = await download(report.run_id, fixture.summary, rows, null);

  step = "filtered J and phone capture";
  await page.click("#audit summary");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.click('[data-status="BLOCK"]');
  await until("#page", "Page 1");
  assert(await page.isDisabled("#previous"));
  assert(await page.isDisabled("#next"));
  assert.deepEqual(await page.locator("#cases button").evaluateAll(nodes => nodes.map(n => n.dataset.case)), ["B", "J"]);
  assert.deepEqual(await inspect("J", rows), report.j);
  await accessibility("mobile");
  await page.screenshot({ path: join(output, "mobile.png"), fullPage: true, animations: "disabled" });
  report.export_block = await download(report.run_id, fixture.summary, rows.filter(it => it.state === "BLOCK"), "BLOCK");

  step = "independent E run and empty filter";
  await page.click("#new-run");
  await start("E");
  await until("#fraction", "Insufficient data");
  await until("#reason", "AMBIGUOUS_TIME");
  assert.notEqual(post[2].key, post[0].key);
  report.empty_denominator_run_id = await page.textContent("#run-id");
  assert.notEqual(report.empty_denominator_run_id, report.run_id);
  const empty = await get("/v1/runs/" + report.empty_denominator_run_id);
  assert.equal(empty.summary.blocked_fraction, null);
  await page.click('[data-status="BLOCK"]');
  await until("#page-message", "No items match this filter.");
  assert.equal(await page.locator("#cases button").count(), 0);
  report.export_empty = await download(empty.run_id, empty.summary, [], "BLOCK");
  await accessibility("empty");

  step = "reopen by ID after network loss";
  await reopen(report.run_id);
  assert.deepEqual(await history(), report.audit);
  assert.equal(post.length, 3);

  step = "historical replay on imported data";
  await page.setViewportSize({ width: 1440, height: 980 });
  await page.click('[data-view="history"]');
  report.replay = {};
  for (const { hours, would_escalate } of history01.thresholds) {
    await page.click(`[data-hours="${hours}"]`);
    await until("#h-queue", String(would_escalate));
    await until("#h-page", "Page 1");
    report.replay[hours] = await page.locator("#h-items button").evaluateAll(nodes => nodes.map(n => n.dataset.case));
    assert.equal(report.replay[hours].length, would_escalate);
  }
  await page.waitForSelector("#h-timeline li");
  await accessibility("replay");
  await page.click('[data-view="simulation"]');

  step = "viewer read and refused creation";
  await changeUser("VIEW");
  await reopen(report.run_id);
  await until("#delta", "72 hours");
  assert.deepEqual(await history(), report.audit);
  await page.click("#new-run");
  const denied = page.waitForResponse(origin + "/v1/runs");
  await start();
  report.viewer_create = (await denied).status();
  assert.equal(report.viewer_create, 403);
  await page.waitForSelector("#error:not(:empty)");
  assert.match(await page.textContent("#error"), /permission/);

  step = "tenant switch and missing run";
  await changeUser("B");
  await page.click('[data-view="history"]');
  await page.waitForFunction(() => document.querySelector("#h-loading")?.textContent.startsWith("No history imported"));
  await page.click('[data-view="simulation"]');
  await reopen(report.run_id, 404);
  assert(await page.isHidden("#results"));
  assert(await page.isHidden("#audit"));
  await reopen(randomUUID(), 404);
  assert.equal(post.length, 4);
  report.foreign_and_missing = observed.filter(([method, , status]) => method === "GET" && status === 404).map(r => r[2]);
  assert.deepEqual(report.foreign_and_missing, [404, 404]);
  await page.reload();
  await page.waitForSelector("#login");
  await safePage();
  assert.deepEqual(findings, []);
  report.acknowledgement = "202 dropped, identical retry 200";
  report.accessibility_scans = checks;
  report.violations = 0;
  return report;
}

(async () => {
  const browser = await launch();
  try {
    const tokens = JSON.parse(await text(stdin));
    const evidence = await check(browser, tokens);
    process.stdout.write(JSON.stringify(evidence));
  } finally {
    await browser.close();
  }
})().catch(error => {
  // Never emit request headers, response bodies, Playwright call logs or token values.
  const source = error.stack?.match(/live\.cjs:\d+:\d+/)?.[0] || "browser";
  console.error("Failed at", step, source, error.name);
  process.exitCode = 1;
});
