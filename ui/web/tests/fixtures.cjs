const { randomUUID } = require("node:crypto");
const { join } = require("node:path");

const dataset = {
  dataset_id: "demo-01",
  policy_version: "RECEIPT_FIRST/v1",
  source_sha256: "699ee06ce5c453b8c768fa92c07a20a7ab9c52b9cf58c43fc85c6c248c8efd18"
};

function decision(case_id, state, reason, delta_hours, actions) {
  const timeline = actions.map(([action, utc, scope = "GOODS"], index) => ({
    action, utc, scope, id: case_id.toLowerCase() + (index + 1)
  }));
  const result = { case_id, state, reason, delta_hours, timeline };
  if (delta_hours !== null) {
    result.receipt = timeline.find(event => event.action === "RECEIPT").id;
    result.invoice = timeline.find(event => event.action === "INVOICE").id;
  }
  return result;
}

const order = ["ORDER", "2025-02-01T10:00:00Z"];
const invoice = ["INVOICE", "2025-02-02T10:00:00Z"];
const receipt = ["RECEIPT", "2025-02-02T10:00:00Z"];
const later = ["INVOICE", "2025-02-03T10:00:00Z"];
const all = [
  decision("A", "PASS", "RECEIPT_BEFORE_INVOICE", -24, [order, receipt, later, ["CLEAR", "2025-02-04T10:00:00Z"]]),
  decision("B", "BLOCK", "INVOICE_BEFORE_RECEIPT", 72, [order, invoice, ["RECEIPT", "2025-02-05T10:00:00Z"], ["CLEAR", "2025-02-07T10:00:00Z"]]),
  decision("C", "REVIEW", "SCOPE_UNCERTAIN", null, [order, [...invoice, "EXEMPT"]]),
  decision("D", "EXCLUDED", "OUT_OF_SCOPE", null, [[...order, "EXEMPT"], [...invoice, "EXEMPT"]]),
  decision("E", "REVIEW", "AMBIGUOUS_TIME", null, [order, receipt, ["INVOICE", "2025-02-02T11:00:00+01:00"]]),
  decision("F", "REVIEW", "MULTIPLE_DOCUMENTS", null, [order, receipt, ["RECEIPT", "2025-02-02T12:00:00Z"], later]),
  decision("G", "REVIEW", "INCOMPLETE", null, [order, invoice]),
  decision("H", "REVIEW", "REVERSAL", null, [order, receipt, ["CANCEL", "2025-02-02T10:30:00Z"], later]),
  decision("I", "PASS", "RECEIPT_BEFORE_INVOICE", -1, [order, receipt, ["INVOICE", "2025-02-02T11:00:00Z"]]),
  decision("J", "BLOCK", "INVOICE_BEFORE_RECEIPT", 2.5, [
    ["ORDER", "2025-05-04T16:00:00Z"], ["INVOICE", "2025-05-06T11:30:00+02:00"], ["RECEIPT", "2025-05-06T12:00:00Z"]
  ])
];

const summary = {
  events: 31, duplicates: 1, cases: 10, counts: { PASS: 2, BLOCK: 2, REVIEW: 5, EXCLUDED: 1 },
  decidable: 4, blocked_fraction: 0.5
};
const single = {
  events: 3, duplicates: 0, cases: 1, counts: { PASS: 0, BLOCK: 0, REVIEW: 1, EXCLUDED: 0 },
  decidable: 0, blocked_fraction: null
};
const ids = { all: randomUUID(), single: randomUUID(), other: randomUUID() };
const audit = ["RUN_CREATED", "JOB_CLAIMED", "ATTEMPT_FAILED", "RETRY_SCHEDULED", "JOB_CLAIMED", "RUN_SUCCEEDED"]
  // Deliberately non-monotonic times ensure the UI preserves server order.
  .map((event, index) => ({
    event, at: `2026-03-01T01:00:0${[0, 1, 3, 2, 4, 5][index]}Z`, actor: index ? "worker" : "analyst",
    request_id: ids.other, generation: [null, 1, 1, 1, 2, 2][index],
    code: index === 2 ? "PROCESSING_ERROR" : null
  }));

const csp = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const origin = "http://127.0.0.1";
const fail = status => ({ status, json: { code: "NOT_VISIBLE", request_id: ids.other } });

function respond({ path, query, payload }, size) {
  if (path === "/v1/datasets") return { json: { items: [dataset] } };
  if (path === "/v1/runs") return { status: 202, json: { run_id: payload.filters.case_id === "E" ? ids.single : ids.all } };
  const [, , , id, route, item] = path.split("/");
  if (![ids.all, ids.single].includes(id)) return fail(404);
  const items = id === ids.all ? all : [all[4]];
  if (!route) return { json: { run_id: id, state: "SUCCEEDED", summary: id === ids.all ? summary : single } };
  if (route === "audit") return { json: { items: audit } };
  if (route !== "cases") return fail(404);
  if (item) return { json: items.find(row => row.case_id === item) };
  const rows = items.filter(row => !query.status || row.state === query.status);
  const start = query.cursor ? Number(query.cursor.split("+")[0]) : 0;
  const end = start + Math.min(size, Number(query.limit));
  const next_cursor = end < rows.length ? `${end}+${query.status || "all"}&more=` : null;
  return { json: { items: rows.slice(start, end), next_cursor } };
}

// Chromium never reaches a socket. Fulfil the document and its two assets
// from this directory, and answer every API request from test data.
async function fixture(browser, options = {}) {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 980 }, timezoneId: "America/New_York",
    reducedMotion: "reduce", serviceWorkers: "block"
  });
  page.setDefaultTimeout(5000);
  const model = {
    page, token: randomUUID(), calls: [], problems: [], size: 5,
    intercept: () => undefined
  };
  if (options.ignoreAbort) await page.addInitScript(() => {
    const fetch = window.fetch;
    window.abortCount = 0;
    window.fetch = (url, init) => {
      init.signal.addEventListener("abort", () => window.abortCount++);
      return fetch(url, { ...init, signal: undefined });
    };
  });
  page.on("pageerror", error => model.problems.push(error.name));
  page.on("console", msg => {
    if (msg.text().includes(model.token)) model.problems.push("Credential in console");
    if (msg.text().toLowerCase().includes("content security policy")) model.problems.push("CSP violation");
  });
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || request.url().includes(model.token)) {
      model.problems.push("Unexpected destination or credential in URL");
      return route.abort();
    }
    const assets = { "/operator/": "index.html", "/operator/styles.css": "styles.css", "/operator/app.js": "app.js", "/operator/history.js": "../history/history.js", "/operator/history.css": "../history/history.css" };
    if (Object.hasOwn(assets, path)) {
      return route.fulfill({ path: join(__dirname, "..", assets[path]), headers: { "Content-Security-Policy": csp } });
    }
    if (!/^\/v[12]\//.test(path)) {
      model.problems.push("Unexpected request");
      return route.abort();
    }
    const headers = request.headers();
    if (headers.authorization !== `Bearer ${model.token}`) model.problems.push("Missing or stale authorization");
    const call = {
      path, query: Object.fromEntries(url.searchParams), method: request.method(),
      key: headers["idempotency-key"], payload: request.postDataJSON()
    };
    model.calls.push(call);
    const defaultResponse = () => respond(call, model.size);
    const reply = await model.intercept(call, defaultResponse) || defaultResponse();
    if (reply === "disconnect") return route.abort("connectionreset");
    return route.fulfill(reply);
  });
  await page.goto(origin + "/operator/");
  model.connect = async () => {
    await page.fill("#token", model.token);
    await page.press("#token", "Enter");
  };
  model.open = async id => {
    await page.click("#open-run");
    await page.fill("#existing-id", id);
    await page.press("#existing-id", "Enter");
  };
  model.start = async (item = "") => {
    await page.selectOption("#case-filter", item);
    await page.check("#confirm");
    await page.click("#start");
  };
  return model;
}

module.exports = { fixture, fail, dataset, summary, all, single, ids, audit };
