import { mountHistory } from "./history.js";

const $ = id => document.getElementById(id);
const svg = name => document.createElementNS("http://www.w3.org/2000/svg", name);
const itemIds = "ABCDEFGHIJ";
const decisions = { BLOCK: "Block", PASS: "Pass", REVIEW: "Review", EXCLUDED: "Excluded" };
const states = Object.keys(decisions);
const reasons = {
  INVOICE_BEFORE_RECEIPT: ["Invoice first", "before"],
  RECEIPT_BEFORE_INVOICE: ["Receipt first", "after"],
  OUT_OF_SCOPE: ["Out of scope", "The receipt-first rule does not apply to this item."],
  SCOPE_UNCERTAIN: ["Unclear scope", "Check whether this item falls under the rule."],
  REVERSAL: ["Reversal", "A cancellation makes the document sequence uncertain."],
  MULTIPLE_DOCUMENTS: ["Multiple documents", "Check which order, receipt and invoice belong together."],
  INCOMPLETE: ["Missing document", "The log is missing an order, receipt or invoice."],
  AMBIGUOUS_TIME: ["Same timestamp", "Events share a timestamp. Their order is unclear."],
  ORDER_SEQUENCE: ["Order out of sequence", "An event precedes the purchase order."]
};
const actions = {
  ORDER: "Order recorded", INVOICE: "Invoice registered", RECEIPT: "Receipt recorded",
  CANCEL: "Cancellation", CLEAR: "Clearing", OTHER: "Other event"
};
const progress = {
  QUEUED: "Waiting for a worker.",
  RUNNING: "The simulation is running.",
  RETRY_WAIT: "The worker will retry this run automatically."
};
const errors = {
  0: "Connection lost. Check the local service and retry.",
  401: "Token rejected. Enter a valid temporary token.",
  403: "You don’t have permission to do this. Open an existing run or switch users.",
  404: "Run not found.",
  409: "The requested result is not available yet. Retry shortly.",
  422: "The service could not accept these parameters. Check your selection and try again.",
  503: "The service is temporarily unavailable. Retry shortly."
};
const blankWorkspace = $("workspace").cloneNode(true);
const blankRun = $("run").cloneNode(true);
let token = "";
let datasets = [];
let command = null;
let run = null;
let replay = null;

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function chevron() {
  const icon = svg("svg");
  const use = svg("use");
  use.setAttribute("href", "#right");
  icon.setAttribute("aria-hidden", "true");
  icon.append(use);
  return icon;
}

function plural(count, noun) {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function timestamp(value) {
  const iso = new Date(value).toISOString();
  const date = new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC", day: "2-digit", month: "short", year: "numeric"
  }).format(new Date(iso));
  const time = element("time", `${date} · ${iso.slice(11, 19)}`);
  time.dateTime = iso;
  return time;
}

// An operation owns its slot until superseded. Discard late completions even
// when a transport has already buffered the response and ignores abort().
const requests = new Map();

function cancel(...slots) {
  for (const slot of slots) {
    requests.get(slot)?.abort();
    requests.delete(slot);
  }
}

async function execute(slot, load, success, failure) {
  cancel(slot);
  const controller = new AbortController();
  requests.set(slot, controller);
  const { signal } = controller;
  let result;
  try {
    result = await load(signal);
  } catch (error) {
    if (signal.aborted) return;
    if (error.status === 401) signOut(errors[401]);
    else failure(errors[error.status] || "Unexpected service response. Please retry.", error.status);
    return;
  } finally {
    if (!signal.aborted) requests.delete(slot);
  }
  if (!signal.aborted) success(result);
}

function requireValid(condition) {
  if (!condition) throw new Error("Invalid response");
}

async function api(signal, path, post, version = "v1") {
  signal.throwIfAborted();
  const headers = { Authorization: `Bearer ${token}` };
  if (post) {
    headers["Content-Type"] = "application/json";
    headers["Idempotency-Key"] = post.key;
  }
  let response, body;
  try {
    response = await fetch(`/${version}/${path}`, {
      method: post ? "POST" : "GET", headers, body: post?.body,
      mode: "same-origin", credentials: "omit", redirect: "error", cache: "no-store",
      signal: AbortSignal.any([signal, AbortSignal.timeout(15000)])
    });
    if (response.ok) body = await response.text();
  } catch {
    throw new ResponseError(0);
  }
  signal.throwIfAborted();
  if (!response.ok) throw new ResponseError(response.status);
  // Never reuse a reflected secret in a cursor, the DOM or a downloaded result.
  return JSON.parse(body, (_, value) => {
    requireValid(typeof value !== "string" || !value.includes(token));
    return value;
  });
}

class ResponseError extends Error {
  constructor(status) {
    super();
    this.status = status;
  }
}

function validId(id) {
  return typeof id === "string" && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id);
}

// Only project contract fields. Transport and authentication data are never
// part of a run summary or decision, even if an endpoint returns extra keys.
function readSummary(data) {
  const { cases, events, duplicates, decidable, blocked_fraction } = data;
  const counts = Object.fromEntries(states.map(state => [state, data.counts[state]]));
  requireValid([cases, events, duplicates, decidable, ...Object.values(counts)]
    .every(value => Number.isSafeInteger(value) && value >= 0));
  requireValid(cases <= itemIds.length && states.reduce((n, s) => n + counts[s], 0) === cases);
  requireValid(decidable === counts.BLOCK + counts.PASS);
  requireValid(decidable === 0 ? blocked_fraction === null :
    Number.isFinite(blocked_fraction) && blocked_fraction >= 0 && blocked_fraction <= 1);
  return { cases, events, duplicates, decidable, blocked_fraction, counts };
}

function readDecision(data) {
  const { case_id, state, reason, delta_hours } = data;
  requireValid(typeof case_id === "string" && /^[A-J]$/.test(case_id) && states.includes(state));
  requireValid(typeof reason === "string" && (delta_hours === null || Number.isFinite(delta_hours)));
  const timeline = data.timeline.map(({ id, utc, action, scope }) => {
    requireValid([id, utc, action, scope].every(value => typeof value === "string"));
    requireValid(Number.isFinite(Date.parse(utc)));
    return { id, utc, action, scope };
  });
  const result = { case_id, state, reason, delta_hours, timeline };
  for (const key of ["invoice", "receipt"]) {
    if (Object.hasOwn(data, key)) {
      requireValid(typeof data[key] === "string" || data[key] === null);
      result[key] = data[key];
    }
  }
  return result;
}

function resetView() {
  clearTimeout(run?.timer);
  cancel(...requests.keys());
  run = null;
  command = null;
  $("run").replaceWith(blankRun.cloneNode(true));
  $("error").textContent = "";
  $("lookup").reset();
}

// The simulation keeps running in the background. The replay is loaded on first use.
function showView(name) {
  const history = name === "history";
  for (const button of $("views").children) {
    button.setAttribute("aria-pressed", String(button.dataset.view === name));
  }
  $("workspace").hidden = history;
  $("replay").hidden = !history;
  window.history.replaceState(null, "", history ? "#history" : location.pathname);
  if (history && !replay) {
    replay = mountHistory($("replay"), (path, signal) => api(signal, path, undefined, "v2").catch(error => {
      if (error.status === 401 && !signal.aborted) signOut(errors[401]);
      throw error;
    }), { credit: "Data: B. F. van Dongen, BPI Challenge 2019, 4TU.ResearchData, CC BY 4.0. Classified and pseudonymised by ProcessShift." });
  }
  if (history) replay.focus();
  else $("question").focus();
}

for (const button of $("views").children) {
  button.addEventListener("click", () => showView(button.dataset.view));
}

function signOut(message = "") {
  replay?.destroy();
  replay = null;
  $("views").hidden = true;
  $("replay").hidden = true;
  resetView();
  token = "";
  datasets = [];
  $("existing").close();
  $("workspace").replaceWith(blankWorkspace.cloneNode(true));
  $("login").reset();
  $("token").disabled = false;
  $("login").hidden = false;
  $("login-error").textContent = message;
  $("connect").disabled = false;
  $("connect").textContent = "Connect";
  $("switch-user").hidden = true;
  $("token").focus();
}

$("switch-user").addEventListener("click", () => signOut());
window.addEventListener("pagehide", () => signOut());

$("connect").disabled = false;
$("login").addEventListener("submit", event => {
  event.preventDefault();
  if ($("connect").disabled) return;
  token = $("token").value.trim();
  $("token").value = "";
  if (!token) return signOut(errors[401]);
  $("token").disabled = true;
  $("login-error").textContent = "";
  $("connect").disabled = true;
  $("connect").textContent = "Connecting…";
  $("switch-user").hidden = false;
  execute("datasets", async signal => {
    const { items } = await api(signal, "datasets");
    return items.map(({ dataset_id, source_sha256, policy_version }) => {
      requireValid(dataset_id === "demo-01" && policy_version === "RECEIPT_FIRST/v1");
      requireValid(typeof source_sha256 === "string" && /^[a-f0-9]{64}$/.test(source_sha256));
      return { dataset_id, source_sha256, policy_version };
    });
  }, items => {
    datasets = items;
    $("login").hidden = true;
    for (const item of items) $("dataset").add(new Option(item.dataset_id, item.dataset_id));
    for (const id of itemIds) $("case-filter").add(new Option(`Item ${id}`, id));
    $("dataset").addEventListener("change", selectionChanged);
    $("case-filter").addEventListener("change", selectionChanged);
    $("confirm").addEventListener("change", () => {
      if (!$("confirm").checked) selectionChanged();
      else $("start").disabled = false;
    });
    $("command").addEventListener("submit", submit);
    $("retry-run").addEventListener("click", sendCommand);
    $("new-run").addEventListener("click", setup);
    $("open-run").addEventListener("click", () => $("existing").showModal());
    $("workspace").hidden = false;
    $("views").hidden = false;
    setup();
    if (location.hash === "#history") showView("history");
  }, signOut);
});

function setup() {
  resetView();
  $("new-run").hidden = true;
  $("setup").hidden = false;
  $("command").reset();
  $("command").hidden = datasets.length === 0;
  selectionChanged();
  if (!datasets.length) $("error").textContent = "No datasets available. Open a run by ID or switch users.";
  $("question").focus();
}

function selectionChanged() {
  command = null;
  const dataset = datasets[$("dataset").selectedIndex];
  const item = $("case-filter").value;
  $("dataset-name").textContent = dataset?.dataset_id || "";
  $("version").textContent = dataset?.policy_version || "";
  $("confirmation").textContent = `I confirm this simulation for ${item ? "item " + item : "all items"} in ${dataset?.dataset_id || ""}.`;
  $("confirm").checked = false;
  $("start").disabled = true;
  $("start").hidden = false;
  $("retry-run").hidden = true;
  $("submission").textContent = "";
  $("error").textContent = "";
}

function submit(event) {
  event.preventDefault();
  if (command || !$("confirm").checked || $("start").disabled) return;
  command = {
    key: crypto.randomUUID(),
    body: JSON.stringify({
      ...datasets[$("dataset").selectedIndex],
      filters: { case_id: $("case-filter").value || null },
      confirmed: true
    })
  };
  sendCommand();
}

function lockForm(busy) {
  for (const id of ["start", "retry-run", "dataset", "case-filter", "confirm", "open-run"]) {
    $(id).disabled = busy;
  }
}

function sendCommand() {
  if (!command || requests.has("post")) return;
  lockForm(true);
  $("submission").textContent = "Submitting simulation…";
  $("error").textContent = "";
  const snapshot = command;
  execute("post", async signal => {
    let created;
    try {
      created = await api(signal, "runs", snapshot);
    } catch (error) {
      if (signal.aborted || error.status !== 0) throw error;
      $("submission").textContent = "Connection lost. Retrying the same request…";
      created = await api(signal, "runs", snapshot);
    }
    requireValid(validId(created.run_id));
    return created.run_id;
  }, id => {
    lockForm(false);
    openRun(id);
  }, (message, status) => {
    lockForm(false);
    if ([403, 404, 409, 422].includes(status)) {
      selectionChanged();
      if (status === 409) message = "Request conflict. Check the parameters and confirm a new simulation.";
    } else {
      $("submission").textContent = "Run unconfirmed. A retry will reuse the original request key.";
      $("start").hidden = true;
      $("retry-run").hidden = false;
    }
    $("error").textContent = message;
  });
}

$("cancel").addEventListener("click", () => $("existing").close());
$("lookup").addEventListener("submit", event => {
  event.preventDefault();
  const id = $("existing-id").value.toLowerCase();
  if (!validId(id) || id.includes(token.toLowerCase())) return;
  $("existing").close();
  openRun(id);
});

function openRun(id) {
  resetView();
  run = { id, paused: false, state: null };
  $("setup").hidden = true;
  $("new-run").hidden = false;
  $("run").hidden = false;
  $("run-id").textContent = id;
  $("copy-id").addEventListener("click", async () => {
    const feedback = $("copied");
    try {
      await navigator.clipboard.writeText(id);
      feedback.textContent = "Copied";
    } catch {
      feedback.textContent = "Select the ID to copy it manually.";
    }
  });
  $("retry-status").addEventListener("click", () => poll());
  $("pause").addEventListener("click", togglePolling);
  $("audit").addEventListener("toggle", event => {
    if (event.currentTarget.open && event.currentTarget === $("audit")) loadAudit();
  });
  $("retry-audit").addEventListener("click", loadAudit);
  $("question").focus();
  poll();
}

function statusLabel(state) {
  $("status").textContent = state;
  $("status").dataset.state = state;
}

function togglePolling() {
  run.paused = !run.paused;
  $("pause").textContent = run.paused ? "Resume polling" : "Pause polling";
  if (run.paused) {
    clearTimeout(run.timer);
    cancel("status");
    $("message").textContent = "Polling paused. The simulation continues on the server.";
  } else poll();
}

function poll(manual = true) {
  $("retry-status").hidden = true;
  $("pause").hidden = false;
  $("error").textContent = "";
  if (!run.state) statusLabel("Checking…");
  if (manual) $("message").textContent = "Checking run status…";
  execute("status", async signal => {
    const data = await api(signal, `runs/${run.id}`);
    requireValid(data.run_id === run.id && [...Object.keys(progress), "SUCCEEDED", "FAILED"].includes(data.state));
    if (data.state === "SUCCEEDED") data.summary = readSummary(data.summary);
    return data;
  }, data => {
    statusLabel(data.state);
    $("audit").hidden = false;
    if ($("audit").open && run.state !== data.state) loadAudit();
    run.state = data.state;
    if (data.state === "SUCCEEDED") {
      $("progress").hidden = true;
      showResults(data.summary);
    } else if (data.state === "FAILED") {
      $("pause").hidden = true;
      $("message").textContent = `Simulation failed. ${data.code || ""} Check the run history.`;
    } else {
      $("message").textContent = `${progress[data.state]} Pausing status checks leaves the calculation running.`;
      run.timer = setTimeout(() => poll(false), 1000);
    }
  }, (message, status) => {
    $("error").textContent = message;
    $("message").textContent = "";
    $("pause").hidden = true;
    if (status === 404 || status === 403) {
      statusLabel("UNAVAILABLE");
      $("progress").hidden = true;
      $("audit").hidden = true;
    } else {
      $("retry-status").hidden = false;
      if (!run.state) statusLabel("Unavailable");
    }
  });
}

function loadAudit() {
  $("entries").replaceChildren();
  $("audit-message").textContent = "Loading run history…";
  $("retry-audit").hidden = true;
  execute("audit", async signal => {
    const { items } = await api(signal, `runs/${run.id}/audit`);
    return items.map(entry => {
      const row = element("li");
      const actor = [entry.actor, entry.generation == null ? "" : `Attempt ${entry.generation}`, entry.code];
      row.append(timestamp(entry.at), element("code", entry.event), element("small", actor.filter(Boolean).join(" · ")));
      return row;
    });
  }, rows => {
    $("audit-message").textContent = rows.length ? "" : "No history yet.";
    $("entries").replaceChildren(...rows);
  }, message => {
    $("audit-message").textContent = message;
    $("retry-audit").hidden = false;
  });
}

function showResults(summary) {
  run.summary = summary;
  $("results").hidden = false;
  const { cases, events, duplicates, decidable, counts, blocked_fraction } = summary;
  $("total").textContent = plural(cases, "purchase item");
  $("events").textContent = `${plural(events, "event")} · ${plural(duplicates, "duplicate")} removed`;
  if (blocked_fraction === null) {
    $("denominator").textContent = plural(decidable, "decidable item");
    $("rate").parentElement.classList.add("empty");
    $("fraction").textContent = "Insufficient data";
    $("basis").textContent = "No clear, in-scope sequence";
  } else {
    $("denominator").textContent = `${counts.BLOCK} of ${decidable}`;
    const percent = blocked_fraction * 100;
    $("arc").setAttribute("stroke-dasharray", `${percent} 100`);
    $("fraction").textContent = `${Number(percent.toFixed(1))}%`;
    $("basis").textContent = "with a clear, in-scope sequence";
  }

  let offset = 0;
  for (const state of states) {
    const legend = element("li", decisions[state], state);
    legend.append(element("b", counts[state]));
    $("legend").append(legend);
    if (!counts[state]) continue;
    const rect = svg("rect");
    const width = counts[state] / cases * 1000;
    rect.setAttribute("class", state);
    rect.setAttribute("width", width - (offset ? 4 : 0));
    rect.setAttribute("x", offset ? offset + 4 : 0);
    rect.setAttribute("height", 14);
    $("chart").append(rect);
    offset += width;
  }

  for (const state of ["", ...states]) {
    const button = element("button", decisions[state] || "All items");
    button.dataset.status = state;
    button.addEventListener("click", () => selectFilter(state));
    $("filters").append(button);
  }
  $("previous").addEventListener("click", () => loadPage(run.page - 1));
  $("next").addEventListener("click", () => loadPage(run.page + 1));
  $("retry-page").addEventListener("click", () => loadPage(run.page));
  $("retry-detail").addEventListener("click", () => loadDetail(run.selected));
  $("export").addEventListener("click", exportResult);
  selectFilter("");
}

function selectFilter(state) {
  if (run.filter === state) return;
  cancel("export");
  run.filter = state;
  run.cursors = [null];
  for (const button of $("filters").children) {
    button.setAttribute("aria-pressed", String(button.dataset.status === state));
  }
  $("export").disabled = false;
  $("export-scope").textContent = `${decisions[state] || "All items"} · all pages`;
  $("export-message").textContent = "";
  loadPage(0);
}

async function fetchPage(signal, id, status, cursor) {
  const params = new URLSearchParams({ limit: "5" });
  if (status) params.set("status", status);
  if (cursor !== null) params.set("cursor", cursor);
  const page = await api(signal, `runs/${id}/cases?${params}`);
  const items = page.items.map(readDecision);
  const next = page.next_cursor;
  requireValid(items.length <= 5 && items.every(item => !status || item.state === status));
  requireValid(next === null || (typeof next === "string" && next.length > 0 && next.length <= 128 && items.length));
  return { items, next };
}

function badge(state) {
  return element("span", decisions[state], `badge ${state}`);
}

function decisionRow(item) {
  const row = element("li");
  const button = element("button");
  const reason = Object.hasOwn(reasons, item.reason) ? reasons[item.reason][0] : item.reason;
  button.dataset.case = item.case_id;
  button.setAttribute("aria-controls", "detail");
  button.append(element("strong", item.case_id), badge(item.state), element("span", reason), chevron());
  button.addEventListener("click", () => {
    loadDetail(item.case_id);
    if (matchMedia("(max-width: 950px)").matches) {
      $("item").focus({ preventScroll: true });
      $("detail").scrollIntoView({ block: "start" });
    }
  });
  row.append(button);
  return row;
}

function loadPage(index) {
  cancel("detail");
  run.page = index;
  $("previous").disabled = true;
  $("next").disabled = true;
  $("retry-page").hidden = true;
  $("cases").replaceChildren();
  $("page").textContent = "";
  $("page-message").textContent = "Loading decisions…";
  $("detail").hidden = true;
  execute("page", signal => fetchPage(signal, run.id, run.filter, run.cursors[index]), ({ items, next }) => {
    run.cursors.length = index + 1;
    if (next !== null) run.cursors.push(next);
    $("previous").disabled = index === 0;
    $("next").disabled = next === null;
    $("page").textContent = `Page ${index + 1}`;
    $("page-message").textContent = items.length ? "" : "No items match this filter.";
    $("cases").replaceChildren(...items.map(decisionRow));
    const selected = items.find(item => item.state === "BLOCK") || items[0];
    if (selected) loadDetail(selected.case_id);
  }, message => {
    $("page-message").textContent = message;
    $("retry-page").hidden = false;
    $("previous").disabled = index === 0;
  });
}

function eventRow(event, item) {
  const row = element("li");
  const details = element("details");
  const summary = element("summary");
  const name = element("span", Object.hasOwn(actions, event.action) ? actions[event.action] : event.action);
  name.append(element("code", event.id));
  if (item.invoice === event.id) summary.className = item.state;
  if (item.receipt === event.id) summary.className = "PASS";
  summary.append(name, timestamp(event.utc), chevron());
  const raw = element("p", `${event.action} · ${event.scope} · `);
  raw.append(element("span", new Date(event.utc).toISOString()));
  details.append(summary, raw);
  row.append(details);
  return row;
}

function loadDetail(id) {
  run.selected = id;
  for (const button of $("cases").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.case === id));
  }
  $("detail").hidden = false;
  $("retry-detail").hidden = true;
  $("evidence").hidden = true;
  $("item").textContent = `Item ${id}`;
  $("decision").replaceChildren();
  $("explanation").textContent = "Loading event details…";
  $("reason").textContent = "";
  $("timeline").replaceChildren();
  execute("detail", async signal => {
    const data = readDecision(await api(signal, `runs/${run.id}/cases/${id}`));
    requireValid(data.case_id === id);
    return data;
  }, data => {
    $("decision").replaceChildren(badge(data.state));
    $("reason").textContent = data.reason;
    const explanation = Object.hasOwn(reasons, data.reason) ? reasons[data.reason][1] : data.reason;
    if (data.delta_hours !== null) {
      const delta = element("strong", plural(Math.abs(data.delta_hours), "hour"));
      delta.id = "delta";
      $("explanation").replaceChildren("Invoice registered ", delta, ` ${explanation} goods receipt.`);
    } else {
      $("explanation").textContent = explanation;
    }
    $("evidence").hidden = false;
    $("timeline").replaceChildren(...data.timeline.map(event => eventRow(event, data)));
  }, message => {
    $("explanation").textContent = message;
    $("retry-detail").hidden = false;
  });
}

function exportResult() {
  const { id, summary, filter } = run;
  const expected = filter ? summary.counts[filter] : summary.cases;
  $("export").disabled = true;
  $("export-message").className = "";
  $("export-message").textContent = "Loading all pages…";
  execute("export", async signal => {
    const items = [];
    const seen = new Set();
    let cursor = null;
    do {
      requireValid(!seen.has(cursor));
      seen.add(cursor);
      const page = await fetchPage(signal, id, filter, cursor);
      items.push(...page.items);
      requireValid(items.length <= expected);
      cursor = page.next;
    } while (cursor !== null);
    requireValid(items.length === expected && new Set(items.map(item => item.case_id)).size === expected);
    const json = JSON.stringify({ run_id: id, summary, filters: { status: filter || null }, items }, null, 2);
    requireValid(!json.includes(token));
    return json;
  }, json => {
    const link = document.createElement("a");
    const url = URL.createObjectURL(new Blob([json], { type: "application/json" }));
    link.href = url;
    link.download = `processshift-${id}-${filter || "all"}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $("export").disabled = false;
    $("export-message").textContent = `${plural(expected, "item")} prepared for download.`;
  }, message => {
    $("export").disabled = false;
    $("export-message").className = "error";
    $("export-message").textContent = `Export stopped. No file was created. ${message}`;
  });
}
