// Answers the same requests as the v2 API from one static file. Used only by the public demo.
const MINUTE_US = 60_000_000;
const HOUR_US = 60 * MINUTE_US;
const WINDOWS = [0, 24, 72, 168];

export function createSource(data) {
  const at = name => data.activities.indexOf(name);
  const [INVOICE, RECEIPT, CLEAR] = ["Record Invoice Receipt", "Record Goods Receipt", "Clear Invoice"].map(at);
  const early = data.early.map(([no, start, ...flat]) => {
    const events = [];
    for (let i = 0; i < flat.length; i += 2) events.push([flat[i], start + flat[i + 1]]);
    const first = kind => events.find(([name]) => name === kind)?.[1];
    const invoice = first(INVOICE), receipt = first(RECEIPT), cleared = first(CLEAR);
    return {
      id: "P" + String(no).padStart(7, "0"), no, events, invoice, receipt,
      gap: (receipt - invoice) * MINUTE_US,
      clearedAfter: cleared < receipt ? (cleared - invoice) * MINUTE_US : null
    };
  }).sort((a, b) => b.gap - a.gap || a.no - b.no);
  const byId = new Map(early.map(row => [row.id, row]));
  const exceptions = early.filter(row => row.clearedAfter !== null);
  const utc = minutes => new Date(minutes * 60_000).toISOString().replace(".000Z", "Z");

  const window_ = hours => {
    const queue = early.filter(row => row.gap > hours * HOUR_US).length;
    return { hours, within_window: early.length - queue, would_escalate: queue };
  };

  function page(rows, query) {
    const start = Number(query.get("cursor") || 0);
    const end = start + Number(query.get("limit"));
    return {
      items: rows.slice(start, end).map(row => ({ case_id: row.id, gap_us: row.gap })),
      next_cursor: end < rows.length ? String(end) : null
    };
  }

  return async function load(path) {
    const { pathname, searchParams: query } = new URL(path, "https://demo.invalid/");
    const [, , , route, id] = pathname.split("/");
    if (!route) return { items: [data.dataset] };
    if (route === "summary") {
      return {
        ...data.dataset, counts: data.counts, decidable: data.counts.PASS + data.counts.BLOCK,
        cleared_before_receipt: exceptions.length, thresholds: WINDOWS.map(window_),
        exception_reach: WINDOWS.map(hours => ({
          hours, reached: exceptions.filter(row => row.clearedAfter > hours * HOUR_US).length
        }))
      };
    }
    if (route === "curve") return { points: Array.from({ length: 29 }, (_, i) => window_(i * 12)) };
    const hours = Number(query.get("hours")) * HOUR_US;
    if (route === "escalations") return page(early.filter(row => row.gap > hours), query);
    if (route === "received") {
      const after = Number(query.get("after")) * HOUR_US;
      return page(early.filter(row => row.gap > after && row.gap <= hours), query);
    }
    if (route === "cleared-first") return page(exceptions, query);
    const row = byId.get(id);
    if (!row) throw Object.assign(new Error("Not found"), { status: 404 });
    return {
      case_id: row.id, state: "BLOCK", gap_us: row.gap, cleared_before_receipt: row.clearedAfter !== null,
      invoice_utc: utc(row.invoice), receipt_utc: utc(row.receipt),
      timeline: row.events.map(([name, minutes]) => ({ activity: data.activities[name], utc: utc(minutes) }))
    };
  };
}
