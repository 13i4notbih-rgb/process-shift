// The committed data must reproduce every number that the page and the README state.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { execFileSync } = require("node:child_process");
const { join, extname } = require("node:path");
const { createServer } = require("node:http");
const { pathToFileURL } = require("node:url");

const root = join(__dirname, "..");
const data = JSON.parse(readFileSync(join(__dirname, "data/bpi-2019.json"), "utf8"));
const expected = JSON.parse(readFileSync(join(root, "acceptance/history/expected.json"), "utf8"))["bpi-2019"];
let load;
before(async () => {
  load = (await import(pathToFileURL(join(__dirname, "source.js")))).createSource(data);
});

test("totals match the independent reference and the published findings", async () => {
  const summary = await load("history/bpi-2019/summary");
  for (const key of ["source_sha256", "events", "cases", "decidable", "counts"]) {
    assert.deepEqual(summary[key], expected[key], key);
  }
  assert.equal(data.early.length, expected.counts.BLOCK);
  assert.deepEqual(summary.thresholds.map(w => w.would_escalate), [13883, 7656, 3901, 902]);
  assert.deepEqual(summary.exception_reach.map(r => r.reached), [14, 13, 13, 13]);
  assert.equal(summary.cleared_before_receipt, 14);
  const share = w => (w.within_window / 13883 * 100).toFixed(1);
  assert.deepEqual(summary.thresholds.map(share), ["0.0", "44.9", "71.9", "93.5"]);
});

test("every item cleared before its receipt had its payment block removed first", async () => {
  const { items } = await load("history/bpi-2019/cleared-first?limit=100");
  assert.equal(items.length, 14);
  for (const { case_id } of items) {
    const { timeline } = await load("history/bpi-2019/cases/" + case_id);
    const when = name => Date.parse(timeline.find(e => e.activity === name).utc);
    assert.ok(when("Remove Payment Block") <= when("Clear Invoice"));
    assert.ok(when("Clear Invoice") < when("Record Goods Receipt"));
  }
});

test("the built page works in a browser, on a phone and without other network access", {
  skip: !process.env.NODE_PATH && "Run through integration/service/stand.py browser", timeout: 60000
}, async t => {
  const launch = require("../ui/web/tests/launch.cjs");
  const axe = launch.pinned("axe-core");
  const site = execFileSync("python3", ["-B", join(__dirname, "build.py")], { encoding: "utf8" }).trim();
  const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json" };
  const server = createServer((request, response) => {
    const path = new URL(request.url, "http://x").pathname.replace(/\/$/, "/index.html");
    try {
      const body = readFileSync(join(site, path));
      response.writeHead(200, { "Content-Type": types[extname(path)] }).end(body);
    } catch {
      response.writeHead(404).end();
    }
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 }, reducedMotion: "reduce" });
  page.setDefaultTimeout(10000);
  const problems = [];
  page.on("pageerror", error => problems.push(error.message));
  page.on("console", message => message.type() === "error" && problems.push(message.text()));
  page.on("request", request => request.url().startsWith(origin) || problems.push(request.url()));
  await page.goto(origin + "/");
  await page.waitForSelector("#h-timeline li");
  assert.equal(await page.textContent("#h-queue"), "3,901");
  if (process.env.PS_SCREENSHOTS) {
    await page.screenshot({ path: join(process.env.PS_SCREENSHOTS, "site-desktop.png"), fullPage: true });
  }
  await page.click('[data-hours="168"]');
  assert.equal(await page.textContent("#h-queue"), "902");
  assert.match(await page.textContent("#h-reach"), /^13 of 14/);
  await page.click('[data-view="cleared"]');
  await page.waitForFunction(() => document.querySelector("#h-page").textContent === "Page 1");
  await page.click("#h-next");
  await page.waitForFunction(() => document.querySelector("#h-page").textContent === "Page 2");
  assert.equal(await page.locator("#h-items button").count(), 6);
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const violations = await browser.contexts()[0].newCDPSession(page).then(async session => {
      const { result } = await session.send("Runtime.evaluate", {
        expression: `${axe.source}; axe.run().then(r => JSON.stringify(r.violations.map(v => v.id)))`,
        awaitPromise: true
      });
      return JSON.parse(result.value);
    });
    assert.deepEqual(violations, []);
  }
  assert.deepEqual(problems, []);
});
