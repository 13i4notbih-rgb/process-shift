// Historical replay. Shared by the authenticated operator and the static public demo.
// The host passes load(path, signal), so this module never sees a token.
const WINDOWS = [0, 24, 72, 168];
const HOUR_US = 3_600_000_000;
const PAGE = 8;
const ID = /^P\d{7,9}$/;
const states = { PASS: "Goods first", BLOCK: "Invoice first", REVIEW: "Unclear order", EXCLUDED: "Out of scope" };
const kinds = { "public-log": "Real public log", synthetic: "Synthetic sample", custom: "Custom log" };
const windowNames = { 0: "No wait", 24: "24 hours", 72: "72 hours", 168: "7 days" };
const messages = {
  0: "Connection lost. Check the service and retry.",
  404: "This dataset or item is not available.",
  422: "The service rejected this selection. Choose another one.",
  503: "The service is temporarily unavailable. Retry shortly."
};

// A literal without interpolation. Everything from the API is added as text.
const MARKUP = `
  <div class="heading">
    <div>
      <label class="dataset-label" for="h-dataset">Dataset</label>
      <select id="h-dataset"></select>
      <h1 tabindex="-1" id="h-title">How long should an early invoice wait?</h1>
      <p class="lead">These invoices were registered before their goods receipt. Pick a waiting
        time to see how many would still have no receipt and need a check.</p>
    </div>
  </div>
  <p id="h-error" class="error" role="alert"></p>
  <button id="h-retry" hidden>Retry</button>
  <p id="h-loading" role="status"></p>
  <div id="h-body" hidden>
    <section class="panel h-answer" aria-label="Waiting time">
      <div class="h-impact">
        <h2 id="h-after"></h2>
        <p id="h-queue" role="status"></p>
        <p id="h-of"></p>
        <p id="h-received"></p>
      <p id="h-reach"></p>
      </div>
      <figure>
        <figcaption>Early items still without a goods receipt, by days waited</figcaption>
        <div id="h-chart"></div>
      </figure>
      <div id="h-windows" role="group" aria-label="Waiting time"></div>
    </section>
    <section class="panel h-sources" aria-labelledby="h-basis">
      <div class="split"><h2 id="h-basis"></h2><p id="h-origin"></p></div>
      <div id="h-bar" aria-hidden="true"></div>
      <ul id="h-legend"></ul>
      <p id="h-rate"></p>
    </section>
    <div id="h-views" role="group" aria-label="Choose items"></div>
    <p id="h-view-note"></p>
    <div class="explorer">
      <section class="panel" id="h-list" aria-label="Purchase items">
        <div class="columns" aria-hidden="true"><span>Item</span><span>Invoice to receipt</span></div>
        <p id="h-page-message" role="status"></p>
        <ul id="h-items"></ul>
        <div class="pagination split">
          <span id="h-page" role="status"></span>
          <div class="actions">
            <button id="h-previous">Previous</button><button id="h-next">Next</button>
            <button id="h-retry-page" hidden>Retry page</button>
          </div>
        </div>
      </section>
      <article class="panel" id="h-detail" aria-labelledby="h-item">
        <h2 id="h-item" tabindex="-1">Item</h2>
        <p id="h-explanation" role="status"></p>
        <button id="h-retry-detail" hidden>Retry item</button>
        <div id="h-evidence" hidden>
          <div id="h-scale"></div>
          <div class="split"><h3>Recorded events</h3><span class="utc">UTC</span></div>
          <ol id="h-timeline"></ol>
        </div>
        <a class="back" href="#h-views">Back to items</a>
      </article>
    </div>
  </div>
  <footer class="h-notes">
    A retrospective model of recorded timestamps, counted per purchase order item. Registering an invoice
    early can be normal. “Unclear order” items are never added to the queue. The log does not show when
    goods physically arrived or how long a check takes.
    <span id="h-credit"></span>
  </footer>`;

const number = new Intl.NumberFormat("en-US");
const percent = (part, whole) => `${(part / whole * 100).toFixed(1)}%`;
const plural = (count, noun) => `${number.format(count)} ${noun}${count === 1 ? "" : "s"}`;

function el(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function check(condition) {
  if (!condition) throw new Error("Invalid response");
}

const count = value => Number.isSafeInteger(value) && value >= 0;

// Exact down to the microsecond, because one microsecond can decide a case.
export function duration(us) {
  const parts = [];
  let rest = us;
  for (const [size, unit] of [[24 * HOUR_US, "d"], [HOUR_US, "h"], [60_000_000, "min"]]) {
    const n = Math.floor(rest / size);
    rest -= n * size;
    if (n) parts.push(`${n} ${unit}`);
  }
  if (rest) {
    const fraction = String(rest % 1_000_000).padStart(6, "0").replace(/0+$/, "");
    parts.push(`${Math.floor(rest / 1_000_000)}${fraction && "." + fraction} s`);
  }
  return parts.join(" ") || "0 s";
}

function timestamp(value) {
  // Date would drop microseconds, so take the time from the UTC string itself.
  const match = /^(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d(?:\.\d{1,6})?)(?:Z|\+00:00)$/.exec(value);
  check(match);
  const day = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "2-digit", month: "short", year: "numeric" })
    .format(new Date(match[1] + "T00:00:00Z"));
  const time = el("time", `${day} · ${match[2]}`);
  time.dateTime = value;
  return time;
}

function readWindows(items) {
  check(Array.isArray(items) && items.length > 1);
  return items.map(({ hours, within_window, would_escalate }, index) => {
    check([hours, within_window, would_escalate].every(count));
    check(!index || hours > items[index - 1].hours);
    return { hours, within: within_window, queue: would_escalate };
  });
}

function readSummary(data) {
  const counts = Object.fromEntries(Object.keys(states).map(state => [state, data.counts[state]]));
  check([data.cases, data.events, data.cleared_before_receipt, ...Object.values(counts)].every(count));
  check(Object.values(counts).reduce((a, b) => a + b, 0) === data.cases);
  const thresholds = readWindows(data.thresholds);
  check(thresholds.length === WINDOWS.length);
  check(thresholds.every((row, i) => row.hours === WINDOWS[i] && row.within + row.queue === counts.BLOCK));
  const reach = data.exception_reach.map(({ hours, reached }) => ({ hours, reached }));
  check(reach.length === WINDOWS.length && reach.every((r, i) =>
    r.hours === WINDOWS[i] && count(r.reached) && r.reached <= data.cleared_before_receipt));
  return {
    reach, id: data.dataset_id, kind: data.source_kind, hash: data.source_sha256, cases: data.cases,
    events: data.events, counts, cleared: data.cleared_before_receipt, thresholds
  };
}

function readCase(data, id) {
  check(data.case_id === id && Object.hasOwn(states, data.state) && Number.isSafeInteger(data.gap_us));
  return {
    id, gap: data.gap_us, cleared: data.cleared_before_receipt === true,
    invoice: data.invoice_utc, receipt: data.receipt_utc,
    timeline: data.timeline.map(({ activity, utc }) => {
      check(typeof activity === "string" && (utc === null || typeof utc === "string"));
      return { activity, utc };
    })
  };
}

export function mountHistory(root, load, { credit } = {}) {
  root.innerHTML = MARKUP;
  const $ = id => root.querySelector("#h-" + id);
  const slots = new Map();
  let summary, curve, hours = 72, view = "waiting", page = 0, cursors = [null], selected, item;

  // The newest request in a slot wins. A late answer for an old selection is dropped.
  async function run(slot, work, done, failed) {
    slots.get(slot)?.abort();
    const controller = new AbortController();
    slots.set(slot, controller);
    try {
      const result = await work(controller.signal);
      if (!controller.signal.aborted) done(result);
    } catch (error) {
      if (!controller.signal.aborted) failed(messages[error.status] || "Unexpected service response. Please retry.");
    }
  }

  function stop(...names) {
    for (const name of names) slots.get(name)?.abort();
  }

  const row = () => summary.thresholds.find(w => w.hours === hours);
  const before = () => WINDOWS[WINDOWS.indexOf(hours) - 1];

  function open(id) {
    stop("page", "detail");
    $("body").hidden = true;
    $("retry").hidden = true;
    $("error").textContent = "";
    $("loading").textContent = "Loading dataset…";
    const path = `history/${encodeURIComponent(id)}`;
    run("dataset", async signal => {
      const [totals, points] = await Promise.all([load(path + "/summary", signal), load(path + "/curve", signal)]);
      const result = readSummary(totals);
      check(result.id === id);
      return [result, readWindows(points.points)];
    }, ([totals, points]) => {
      [summary, curve] = [totals, points];
      hours = 72;
      view = "waiting";
      $("loading").textContent = "";
      $("body").hidden = false;
      showSources();
      select();
    }, message => {
      $("loading").textContent = "";
      $("error").textContent = message;
      $("retry").hidden = false;
      $("retry").onclick = () => open(id);
    });
  }

  function showSources() {
    const { cases, events, counts, kind } = summary;
    $("basis").textContent = plural(cases, "purchase item");
    $("origin").textContent = `${kinds[kind] || kind} · ${plural(events, "event")}`;
    $("bar").replaceChildren();
    $("legend").replaceChildren();
    for (const [state, name] of Object.entries(states)) {
      if (counts[state]) {
        const part = el("span", "", state);
        part.style.flexGrow = counts[state];
        $("bar").append(part);
      }
      const entry = el("li", name, state);
      entry.append(el("b", number.format(counts[state])));
      $("legend").append(entry);
    }
    const clear = counts.PASS + counts.BLOCK;
    $("rate").textContent = clear
      ? `Of ${number.format(clear)} items with a clear order of events, ${number.format(counts.BLOCK)} (${percent(counts.BLOCK, clear)}) had the invoice first.`
      : "No item has a clear order of events, so there is no share to report.";
    $("credit").textContent = kind === "public-log" && credit ? credit : "";
  }

  function select() {
    const total = summary.counts.BLOCK;
    const { queue, within } = row();
    $("after").textContent = hours ? `After ${windowNames[hours]}` : "Without waiting";
    $("queue").textContent = number.format(queue);
    $("of").textContent = `of ${plural(total, "early item")} would still need a check`;
    $("received").textContent = hours && total ? `${number.format(within)} (${percent(within, total)}) had a goods receipt by then` : "";
    const { reached } = summary.reach.find(r => r.hours === hours);
    $("reach").textContent = summary.cleared
      ? `${number.format(reached)} of ${plural(summary.cleared, "item")} cleared before the receipt would have been checked first` : "";
    $("windows").replaceChildren(...summary.thresholds.map(w => {
      const button = el("button");
      button.dataset.hours = w.hours;
      button.setAttribute("aria-pressed", String(w.hours === hours));
      button.append(el("span", windowNames[w.hours]), el("b", number.format(w.queue)));
      button.addEventListener("click", () => {
        if (hours === w.hours) return;
        hours = w.hours;
        if (view === "received" && !hours) view = "waiting";
        select();
        $("windows").querySelector("[aria-pressed=true]").focus();
      });
      return button;
    }));
    draw();
    showViews();
  }

  function showViews() {
    const { queue, within } = row();
    const views = { waiting: ["Still waiting", queue] };
    if (hours) {
      const earlier = summary.thresholds.find(w => w.hours === before());
      views.received = [`Received ${before() ? `after ${before()} h, ` : ""}within ${hours} h`, within - earlier.within];
    }
    views.cleared = ["Cleared before receipt", summary.cleared];
    $("views").replaceChildren(...Object.entries(views).map(([name, [label, total]]) => {
      const button = el("button", label);
      button.dataset.view = name;
      button.setAttribute("aria-pressed", String(name === view));
      button.append(el("b", number.format(total)));
      button.addEventListener("click", () => {
        if (view === name) return;
        view = name;
        showViews();
        $("views").querySelector("[aria-pressed=true]").focus();
      });
      return button;
    }));
    $("view-note").textContent = {
      waiting: "Longest delay first.",
      received: "These items left the queue because of the longer wait.",
      cleared: `${number.format(summary.cleared)} of ${plural(summary.counts.BLOCK, "early item")} had “Clear Invoice” recorded before the goods receipt. This list does not depend on the waiting time.`
    }[view];
    cursors = [null];
    loadPage(0);
  }

  function endpoint(cursor) {
    const params = new URLSearchParams({ limit: String(PAGE) });
    if (view === "received") params.set("after", before());
    if (view !== "cleared") params.set("hours", hours);
    if (cursor !== null) params.set("cursor", cursor);
    const name = { waiting: "escalations", received: "received", cleared: "cleared-first" }[view];
    return `history/${encodeURIComponent(summary.id)}/${name}?${params}`;
  }

  function loadPage(index) {
    stop("detail");
    page = index;
    $("items").replaceChildren();
    $("detail").hidden = true;
    $("retry-page").hidden = true;
    $("previous").disabled = $("next").disabled = true;
    $("page").textContent = "";
    $("page-message").textContent = "Loading items…";
    run("page", async signal => {
      const data = await load(endpoint(cursors[index]), signal);
      check(Array.isArray(data.items) && data.items.length <= PAGE);
      check(data.items.every(({ case_id, gap_us }) => ID.test(case_id) && count(gap_us)));
      check(data.next_cursor === null || (typeof data.next_cursor === "string" && data.items.length));
      return data;
    }, ({ items, next_cursor }) => {
      cursors.length = index + 1;
      if (next_cursor !== null) cursors.push(next_cursor);
      $("previous").disabled = index === 0;
      $("next").disabled = next_cursor === null;
      $("page").textContent = items.length ? `Page ${index + 1}` : "";
      $("page-message").textContent = items.length ? "" : "No items in this group.";
      $("items").replaceChildren(...items.map(({ case_id, gap_us }) => {
        const line = el("li");
        const button = el("button");
        button.dataset.case = case_id;
        button.setAttribute("aria-controls", "h-detail");
        button.append(el("strong", case_id), el("span", duration(gap_us)));
        button.addEventListener("click", () => {
          loadCase(case_id);
          if (matchMedia("(max-width: 950px)").matches) {
            $("item").focus({ preventScroll: true });
            $("detail").scrollIntoView({ block: "start" });
          }
        });
        line.append(button);
        return line;
      }));
      if (items.length) loadCase(items[0].case_id);
    }, message => {
      $("page-message").textContent = message;
      $("retry-page").hidden = false;
      $("previous").disabled = index === 0;
    });
  }

  function loadCase(id) {
    selected = id;
    item = null;
    for (const button of $("items").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.case === id));
    }
    $("detail").hidden = false;
    $("evidence").hidden = true;
    $("retry-detail").hidden = true;
    $("item").textContent = `Item ${id}`;
    $("explanation").textContent = "Loading events…";
    run("detail", async signal => {
      const data = readCase(await load(`history/${encodeURIComponent(summary.id)}/cases/${id}`, signal), id);
      return [data, data.timeline.map(eventRow), timestamp(data.invoice), timestamp(data.receipt)];
    }, ([data, rows, invoice, receipt]) => {
      item = data;
      $("explanation").replaceChildren("Goods receipt recorded ", el("strong", duration(data.gap)), " after the invoice.");
      if (data.cleared) $("explanation").append(" The invoice was already cleared by then.");
      $("timeline").replaceChildren(...rows);
      $("evidence").hidden = false;
      showScale(invoice, receipt);
    }, message => {
      $("explanation").textContent = message;
      $("retry-detail").hidden = false;
    });
  }

  function eventRow({ activity, utc }) {
    const mark = { "Record Invoice Receipt": "BLOCK", "Record Goods Receipt": "PASS", "Clear Invoice": "REVIEW" }[activity];
    const line = el("li", "", mark || "");
    line.append(el("span", activity), utc ? timestamp(utc) : el("em", "No valid time"));
    return line;
  }

  // One line from invoice to receipt, with the moment a person would be asked.
  function showScale(invoice, receipt) {
    const limit = view === "cleared" ? 0 : hours * HOUR_US;
    const late = item.gap > limit;
    const end = Math.max(item.gap, limit);
    const at = value => (value / end * 100).toFixed(2) + "%";
    const track = el("div", "", "track");
    const wait = el("span", "", "wait");
    wait.style.width = at(Math.min(limit, item.gap));
    track.append(wait);
    for (const [name, value] of [["invoice", 0], ["check", limit], ["receipt", item.gap]]) {
      if (name === "check" && (view === "cleared" || !limit || !late)) continue;
      const dot = el("i", "", name);
      dot.style.left = at(value);
      track.append(dot);
    }
    const facts = el("dl");
    const fact = (name, label, value) => {
      const group = el("div", "", name);
      group.append(el("dt", label));
      const body = el("dd");
      body.append(value);
      group.append(body);
      facts.append(group);
    };
    fact("invoice", "Invoice registered", invoice);
    if (view !== "cleared") {
      fact("check", "Check requested", late ? (hours ? `${windowNames[hours]} later` : "Immediately") : "Not needed");
    }
    fact("receipt", "Goods receipt", receipt);
    $("scale").replaceChildren(track, facts);
  }

  function draw() {
    const box = $("chart");
    const width = box.clientWidth;
    if (!curve || !width) return;
    const height = width < 480 ? 190 : 230;
    const pad = { left: 54, right: 14, top: 14, bottom: 26 };
    const max = Math.max(curve[0].queue, 1);
    const last = curve.at(-1).hours;
    const x = h => pad.left + h / last * (width - pad.left - pad.right);
    const y = n => height - pad.bottom - n / max * (height - pad.top - pad.bottom);
    const plot = svg("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "img" });
    plot.setAttribute("aria-label", `Queue falls from ${number.format(max)} without waiting to ${number.format(curve.at(-1).queue)} after ${last / 24} days. The buttons below list exact values.`);
    const step = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000, 1000000].find(s => max / s <= 3) || max;
    for (let n = 0; n <= max; n += step) {
      plot.append(svg("line", { x1: pad.left, x2: width - pad.right, y1: y(n), y2: y(n), class: "grid" }),
        svg("text", { x: pad.left - 8, y: y(n) + 4, "text-anchor": "end" }, number.format(n)));
    }
    for (let day = 0; day * 24 <= last; day += 2) {
      plot.append(svg("text", { x: x(day * 24), y: height - 6, "text-anchor": "middle" }, day === 0 ? "0" : `${day} d`));
    }
    const line = curve.map((p, i) => `${i ? "L" : "M"}${x(p.hours).toFixed(1)} ${y(p.queue).toFixed(1)}`).join("");
    plot.append(svg("path", { d: `${line}L${x(last)} ${y(0)}L${x(0)} ${y(0)}Z`, class: "area" }), svg("path", { d: line, class: "line" }));
    const current = row();
    plot.append(svg("line", { x1: x(hours), x2: x(hours), y1: y(current.queue), y2: y(0), class: "drop" }));
    for (const w of summary.thresholds) {
      plot.append(svg("circle", { cx: x(w.hours), cy: y(w.queue), r: w.hours === hours ? 7 : 4.5, class: w.hours === hours ? "on" : "" }));
    }
    const hover = svg("line", { y1: pad.top, y2: y(0), class: "cross", visibility: "hidden" });
    const tip = el("div", "", "tip");
    tip.hidden = true;
    plot.append(hover);
    plot.addEventListener("pointermove", event => {
      const position = (event.clientX - plot.getBoundingClientRect().left - pad.left) / (width - pad.left - pad.right) * last;
      const near = curve.reduce((a, b) => Math.abs(b.hours - position) < Math.abs(a.hours - position) ? b : a);
      hover.setAttribute("x1", x(near.hours));
      hover.setAttribute("x2", x(near.hours));
      hover.setAttribute("visibility", "visible");
      tip.replaceChildren(el("b", number.format(near.queue)), ` after ${near.hours} h`);
      tip.hidden = false;
      tip.style.left = Math.min(x(near.hours) + 10, width - 130) + "px";
    });
    plot.addEventListener("pointerleave", () => {
      hover.setAttribute("visibility", "hidden");
      tip.hidden = true;
    });
    box.replaceChildren(plot, tip);
  }

  $("previous").addEventListener("click", () => loadPage(page - 1));
  $("next").addEventListener("click", () => loadPage(page + 1));
  $("retry-page").addEventListener("click", () => loadPage(page));
  $("retry-detail").addEventListener("click", () => loadCase(selected));
  $("dataset").addEventListener("change", event => open(event.target.value));
  const resize = new ResizeObserver(() => summary && draw());
  resize.observe($("chart"));

  function start() {
    $("retry").hidden = true;
    $("error").textContent = "";
    $("loading").textContent = "Loading datasets…";
    run("datasets", async signal => {
      const { items } = await load("history", signal);
      return items.map(({ dataset_id, source_kind, cases }) => {
        check(typeof dataset_id === "string" && count(cases));
        return new Option(`${dataset_id} · ${kinds[source_kind] || source_kind} · ${plural(cases, "item")}`, dataset_id);
      });
    }, options => {
      $("loading").textContent = options.length ? "" : "No history imported for this company yet. See the README for the import command.";
      $("dataset").replaceChildren(...options);
      $("dataset").disabled = options.length < 2;
      if (options.length) open(options[0].value);
    }, message => {
      $("loading").textContent = "";
      $("error").textContent = message;
      $("retry").hidden = false;
      $("retry").onclick = start;
    });
  }
  start();

  return {
    focus: () => $("title").focus(),
    destroy() {
      stop(...slots.keys());
      resize.disconnect();
      root.replaceChildren();
    }
  };
}
