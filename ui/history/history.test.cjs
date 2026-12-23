const { test: nodeTest, before, after } = require("node:test");
const test = (name, fn) => nodeTest(name, { timeout: 30000 }, fn);
const assert = require("node:assert/strict");
const launch = require("../web/tests/launch.cjs");
const { fixture, fail } = require("../web/tests/fixtures.cjs");

const HOUR = 3600e6;
const gaps = [0.5, 24, 24 + 1 / HOUR, 72, 72 + 1 / HOUR, 168, 169].map((h, i) => ({
  case_id: `P000000${i + 1}`, gap_us: Math.round(h * HOUR)
})).reverse();
const window_ = hours => {
  const queue = gaps.filter(g => g.gap_us > hours * HOUR).length;
  return { hours, within_window: gaps.length - queue, would_escalate: queue };
};
const dataset = {
  dataset_id: "mini-01", source_kind: "synthetic", source_sha256: "0".repeat(64),
  rules_version: "test", events: 59, cases: 19
};
const summary = {
  ...dataset, decidable: 9, cleared_before_receipt: 1, counts: { PASS: 2, BLOCK: 7, REVIEW: 8, EXCLUDED: 2 },
  thresholds: [0, 24, 72, 168].map(window_),
  exception_reach: [0, 24, 72, 168].map(hours => ({ hours, reached: hours < 168 ? 1 : 0 }))
};
const curve = { points: Array.from({ length: 29 }, (_, i) => window_(i * 12)) };

function answer({ path, query }) {
  if (!path.startsWith("/v2/")) return undefined;
  if (path === "/v2/history") return { json: { items: [dataset] } };
  const [, , , id, route, item] = path.split("/");
  if (id !== "mini-01") return fail(404);
  if (route === "summary") return { json: summary };
  if (route === "curve") return { json: curve };
  if (route === "cases") {
    const { gap_us } = gaps.find(g => g.case_id === item);
    const at = us => new Date(Date.UTC(2019, 0, 2) + Math.floor(us / 1000)).toISOString().slice(0, 23)
      + String(us % 1000).padStart(3, "0") + "Z";
    return { json: {
      case_id: item, state: "BLOCK", reason: "INVOICE_BEFORE_RECEIPT", category: "x", gap_us,
      cleared_before_receipt: item === "P0000007", invoice_utc: at(0), receipt_utc: at(gap_us),
      timeline: [
        { activity: "Create Purchase Order Item", utc: "2018-12-31T00:00:00Z" },
        { activity: "Record Invoice Receipt", utc: at(0) },
        { activity: "Record Goods Receipt", utc: at(gap_us) }
      ]
    } };
  }
  let rows = gaps;
  if (route === "escalations") rows = gaps.filter(g => g.gap_us > query.hours * HOUR);
  if (route === "received") rows = gaps.filter(g => g.gap_us > query.after * HOUR && g.gap_us <= query.hours * HOUR);
  if (route === "cleared-first") rows = gaps.slice(0, 1);
  const start = Number(query.cursor || 0);
  const end = start + 2; // Smaller pages than requested, so navigation is exercised
  return { json: { items: rows.slice(start, end), next_cursor: end < rows.length ? String(end) : null } };
}

let browser;
before(async () => { browser = await launch(); });
after(async () => { await browser?.close(); });

async function screen(t, intercept, options) {
  const m = await fixture(browser, options);
  t.after(async () => {
    await m.page.context().close();
    assert.deepEqual(m.problems, []);
  });
  m.intercept = async call => (intercept && await intercept(call)) || answer(call);
  await m.connect();
  await m.page.click('[data-view="history"]');
  return m;
}

const until = (page, selector, text) => page.waitForFunction(([s, value]) =>
  document.querySelector(s)?.textContent.includes(value), [selector, text]);
const ids = page => page.locator("#h-items button").evaluateAll(nodes => nodes.map(n => n.dataset.case));

test("windows change the queue, the list and the evidence, and return to the same state", async t => {
  const { page } = await screen(t);
  await until(page, "#h-queue", "3");
  await until(page, "#h-item", "P0000007");
  for (const [hours, queue, received] of [[0, 7, null], [24, 5, 2], [72, 3, 2], [168, 1, 2], [0, 7, null]]) {
    await page.click(`[data-hours="${hours}"]`);
    assert.equal(await page.textContent("#h-queue"), String(queue));
    assert.equal(await page.textContent('[data-view="waiting"] b'), String(queue));
    assert.equal(await page.locator('[data-view="received"]').count(), received === null ? 0 : 1);
    if (received !== null) assert.equal(await page.textContent('[data-view="received"] b'), String(received));
    assert.equal(await page.locator("[data-hours]:focus").getAttribute("data-hours"), String(hours));
  }
  assert.match(await page.textContent("#h-reach"), /^1 of 1 item cleared before the receipt /);
  await page.click('[data-hours="72"]');
  await page.click('[data-view="received"]');
  await until(page, "#h-item", "P0000004");
  assert.deepEqual(await ids(page), ["P0000004", "P0000003"]);
  await page.click('[data-case="P0000003"]');
  await until(page, "#h-explanation", "1 d 0.000001 s");
  assert.match(await page.textContent("#h-scale"), /Not needed/);
  assert.match(await page.textContent("#h-timeline"), /00:00:00\.000001/);
});

test("pages reset with the selection and exceptions ignore the waiting time", async t => {
  const m = await screen(t);
  const { page } = m;
  await until(page, "#h-item", "P0000007");
  await page.click("#h-next");
  await until(page, "#h-page", "Page 2");
  assert.deepEqual(await ids(page), ["P0000005"]);
  assert.ok(await page.isDisabled("#h-next"));
  await page.click('[data-hours="24"]');
  await until(page, "#h-page", "Page 1");
  assert.equal(m.calls.filter(c => c.path.endsWith("/escalations")).at(-1).query.cursor, undefined);
  await page.click('[data-view="cleared"]');
  await until(page, "#h-explanation", "already cleared");
  assert.deepEqual(Object.keys(m.calls.filter(c => c.path.endsWith("/cleared-first")).at(-1).query), ["limit"]);
  assert.match(await page.textContent("#h-view-note"), /1 of 7 early items/);
});

test("a late answer for an earlier selection never replaces the current one", async t => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  let entered;
  const started = new Promise(resolve => { entered = resolve; });
  const { page } = await screen(t, async ({ path, query }) => {
    if (path.endsWith("/escalations") && query.hours === "24") {
      entered();
      await held;
    }
  }, { ignoreAbort: true });
  await until(page, "#h-item", "P0000007");
  await page.click('[data-hours="24"]');
  await started;
  await page.click('[data-hours="168"]');
  await until(page, "#h-page", "Page 1");
  const response = page.waitForResponse(r => r.url().includes("hours=24"));
  release();
  await response;
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.deepEqual(await ids(page), ["P0000007"]);
  assert.equal(await page.textContent("#h-queue"), "1");
});

test("each failed step can be retried on its own, 401 signs out", async t => {
  const broken = new Map([["/v2/history", 503], ["summary", 404], ["escalations", 503], ["P0000007", 422]]);
  const { page } = await screen(t, ({ path }) => {
    const key = [...broken.keys()].find(k => path.endsWith(k));
    if (key) return fail(broken.get(key));
  });
  await until(page, "#h-error", "temporarily unavailable");
  broken.delete("/v2/history");
  await page.click("#h-retry");
  await until(page, "#h-error", "not available");
  assert.ok(await page.isHidden("#h-body"));
  broken.delete("summary");
  await page.click("#h-retry");
  await until(page, "#h-page-message", "temporarily unavailable");
  broken.delete("escalations");
  await page.click("#h-retry-page");
  await until(page, "#h-explanation", "rejected");
  broken.set("P0000007", 401);
  await page.click("#h-retry-detail");
  await page.waitForSelector("#login");
  assert.equal(await page.locator("#replay *").count(), 0);
  assert.ok(await page.isHidden("#views"));
});

test("inconsistent totals are refused, empty companies and empty groups are explained", async t => {
  let mode = "bad";
  const { page } = await screen(t, ({ path }) => {
    if (mode === "bad" && path.endsWith("/summary")) {
      return { json: { ...summary, thresholds: summary.thresholds.map(w => ({ ...w, within_window: w.within_window + 1 })) } };
    }
    if (mode === "zero") {
      const zero = w => ({ ...w, within_window: 0, would_escalate: 0 });
      if (path.endsWith("/summary")) {
        return { json: { ...summary, cases: 8, decidable: 0, cleared_before_receipt: 0,
          exception_reach: summary.exception_reach.map(r => ({ ...r, reached: 0 })),
          counts: { PASS: 0, BLOCK: 0, REVIEW: 8, EXCLUDED: 0 }, thresholds: summary.thresholds.map(zero) } };
      }
      if (path.endsWith("/curve")) return { json: { points: curve.points.map(zero) } };
      if (path.endsWith("/escalations")) return { json: { items: [], next_cursor: null } };
    }
    if (mode === "none" && path === "/v2/history") return { json: { items: [] } };
  });
  await until(page, "#h-error", "Unexpected service response");
  mode = "zero";
  await page.click("#h-retry");
  await until(page, "#h-page-message", "No items in this group.");
  assert.match(await page.textContent("#h-rate"), /no share to report/);
  assert.ok(await page.isHidden("#h-detail"));
  mode = "none";
  await page.click("#switch-user");
  await page.waitForSelector("#login");
});

test("switching views keeps both screens, switching users clears the replay", async t => {
  const m = await screen(t);
  const { page } = m;
  await until(page, "#h-item", "P0000007");
  const requests = m.calls.length;
  await page.click('[data-view="simulation"]');
  assert.ok(await page.isVisible("#setup"));
  assert.ok(await page.isHidden("#replay"));
  await page.click('[data-view="history"]');
  assert.ok(await page.isVisible("#h-body"));
  assert.equal(m.calls.length, requests);
  await page.click("#switch-user");
  assert.equal(await page.locator("#replay *").count(), 0);
});

test("phone, tablet and desktop widths do not overflow and work by keyboard", async t => {
  const { page } = await screen(t);
  await until(page, "#h-item", "P0000007");
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), String(width));
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.focus('[data-hours="24"]');
  await page.keyboard.press("Enter");
  await until(page, "#h-page", "Page 1");
  await page.focus("#h-items li:nth-child(2) button");
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "h-item");
});
