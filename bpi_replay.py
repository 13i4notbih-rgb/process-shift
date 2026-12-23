"""ProcessShift · BPI 2019. Run inside the starter directory with Python 3.11+.

python3 -B bpi_replay.py
python3 -B bpi_replay.py --self-test

No network or third-party packages. This extension uses data/profile_bpi.py and
starter/core.py. It writes only out/bpi-analysis.json. Source:
van Dongen, B.F. (2019), Dataset BPI Challenge 2019, 4TU.Centre for Research Data,
https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1 .
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from statistics import median

ROOT = Path.cwd()
if not (ROOT / "starter/core.py").is_file():
    ROOT = Path(__file__).resolve().parent
if not (ROOT / "starter/core.py").is_file() or not (ROOT / "data/profile_bpi.py").is_file():
    sys.exit("Run this command from the ProcessShift folder.")
sys.path.insert(0, str(ROOT))

from data.profile_bpi import Profile, profile
from starter.core import RULE, STATES, Event, judge

VERSION = "bpi-2019-01"
REFERENCE_SHA = "af63bc687fc4152f2123b05c3af7772b37ef3fce2d3f67f812666c9e356baae7"
BEFORE = "3-way match, invoice before GR"
AFTER = "3-way match, invoice after GR"
EXEMPT = {"2-way match", "Consignment"}
CATEGORIES = (BEFORE, AFTER, "2-way match", "Consignment")
# Map evidence separately from policy. All original labels remain available
# for routes. Context events cannot substitute for a receipt or invoice.
KEYS = {
    "Create Purchase Order Item": "ORDER",
    "Record Goods Receipt": "RECEIPT",
    "Record Invoice Receipt": "INVOICE",
    "Clear Invoice": "CLEAR",
}
REVERSALS = {
    "Cancel Goods Receipt",
    "Cancel Invoice Receipt",
    "Cancel Subsequent Invoice",
    "Delete Purchase Order Item",
    "Reactivate Purchase Order Item",
    "Record Subsequent Invoice",
    "Vendor creates debit memo",
    "SRM: Deleted",
}
SERVICES = {"Record Service Entry Sheet"}
CONTEXT = {
    "Block Purchase Order Item",
    "Change Approval for Purchase Order",
    "Change Currency",
    "Change Delivery Indicator",
    "Change Final Invoice Indicator",
    "Change Price",
    "Change Quantity",
    "Change Rejection Indicator",
    "Change Storage Location",
    "Change payment term",
    "Create Purchase Requisition Item",
    "Receive Order Confirmation",
    "Release Purchase Order",
    "Release Purchase Requisition",
    "Remove Payment Block",
    "SRM: Awaiting Approval",
    "SRM: Change was Transmitted",
    "SRM: Complete",
    "SRM: Created",
    "SRM: Document Completed",
    "SRM: Held",
    "SRM: In Transfer to Execution Syst.",
    "SRM: Incomplete",
    "SRM: Ordered",
    "SRM: Transaction Completed",
    "SRM: Transfer Failed (E.Sys.)",
    "Set Payment Block",
    "Update Order Confirmation",
    "Vendor creates invoice",
}
MAPPING = {
    **KEYS,
    **dict.fromkeys(REVERSALS, "CORRECTION"),
    **dict.fromkeys(SERVICES, "SERVICE"),
    **dict.fromkeys(CONTEXT, "CONTEXT"),
}
EXTRA = ("Item Type", "Goods Receipt", "GR-Based Inv. Verif.")
UTC = UTC


def flag(s):
    v = s.strip().casefold()
    if v in ("true", "1", "yes", "x"):
        return True
    if v in ("false", "0", "no"):
        return False
    return None


def assess(trace, seq):
    """Classify a purchase item. Decision scope = historical chronology only."""
    category = trace.get("Item Category", "")
    if not seq or any(not name or at is None for name, at in seq):
        return "REVIEW", "INVALID", None
    types = {MAPPING.get(name) for name, _ in seq}
    if None in types:
        return "REVIEW", "UNMAPPED", None
    if category in EXEMPT:
        return "EXCLUDED", "OUT_OF_SCOPE", None
    if category not in (BEFORE, AFTER):
        return "REVIEW", "SCOPE_UNCERTAIN", None
    item = trace.get("Item Type", "").strip().casefold()
    if item == "service" or "SERVICE" in types:
        return "REVIEW", "SERVICE", None
    if item != "standard":
        return "REVIEW", "NOT_STANDARD", None
    if flag(trace.get(EXTRA[1], "")) is not True or flag(trace.get(EXTRA[2], "")) is not (
        category == AFTER
    ):
        return "REVIEW", "FLAGS", None
    if "CORRECTION" in types:
        return "REVIEW", "REVERSAL", None
    docs = [
        Event("item", str(i), at, KEYS[name], "GOODS")
        for i, (name, at) in enumerate(seq)
        if name in KEYS and KEYS[name] != "CLEAR"
    ]
    if not docs:
        return "REVIEW", "INCOMPLETE", None
    if any(e.at.year < 2000 for e in docs):
        return "REVIEW", "OLD_DATE", None
    decision = judge(sorted(docs, key=lambda e: e.at))
    return decision["state"], decision["reason"], decision["delta_hours"]


def brief(seq):
    return [{"activity": name, "utc": at.isoformat() if at else None} for name, at in seq[:16]]


class Replay(Profile):
    """Walk one XES trace at a time. Never link items across traces."""

    def __init__(self, verbose=True):
        super().__init__()
        self.verbose = verbose
        self.ids = set()
        self.status = Counter(dict.fromkeys(STATES, 0))
        self.why = Counter()
        self.groups = defaultdict(Counter)
        self.samples = defaultdict(list)
        self.tie_status = Counter()
        self.skipped = Counter()
        self.routes = Counter()
        self.edges = Counter()
        self.years = Counter()
        self.early = Counter()
        self.earliest_example = None
        self.item_types = Counter()
        self.flag_pairs = Counter()
        self.hours = []
        self.receipt_pairs = Counter()
        self.chart_cases = 0
        self.chart_events = 0

    def start(self, tag, attrs):
        super().start(tag, attrs)
        if self.stack[-1] == "trace":
            self.seq = []
        elif len(self.stack) > 1 and self.stack[-2] == "trace" and attrs.get("key") in EXTRA:
            key = attrs["key"]
            if key in self.trace:
                raise ValueError("Duplicate attribute " + key)
            self.trace[key] = attrs.get("value", "").strip()

    def timestamp(self, raw):
        # The base visitor accepts both +01:00 and +0100, and normalises to UTC.
        previous = self.n["usable_time"]
        super().timestamp(raw)
        at = self.prev if self.n["usable_time"] > previous else None
        name = self.event.get("concept:name", "")
        self.seq.append((name, at))
        if at is not None:
            self.years[at.year] += 1
            if at.year < 2000:
                self.early[name] += 1
            if at == self.earliest and (not self.earliest_example or at < self.earliest_example[0]):
                self.earliest_example = (at, name, self.n["traces"] + 1)

    def end(self, tag):
        if self.stack[-1] == "trace":
            self.finish_item()
        super().end(tag)
        if (
            self.verbose
            and self.n["traces"]
            and self.n["traces"] % 50000 == 0
            and self.stack == ["log"]
        ):
            print(f"  {self.n['traces']:,} items…", flush=True)

    def finish_item(self):
        cid = self.trace.get("concept:name")
        if not cid or cid in self.ids:
            raise ValueError(
                f"No unique item ID in trace {self.n['traces'] + 1}. Analysis stopped."
            )
        self.ids.add(cid)
        cat = self.trace.get("Item Category") or "(unknown)"
        self.item_types[self.trace.get(EXTRA[0]) or "(unknown)"] += 1
        self.flag_pairs[(cat, self.trace.get(EXTRA[1], ""), self.trace.get(EXTRA[2], ""))] += 1
        seq = self.seq
        if not seq or any(not name or at is None for name, at in seq):
            self.skipped["invalid"] += 1
        else:
            if any(a[1] > b[1] for a, b in zip(seq, seq[1:])):
                seq.sort(key=lambda pair: pair[1])
            if self.tied:
                self.skipped["ties"] += 1
            else:
                path = tuple(name for name, at in seq)
                self.chart_cases += 1
                self.chart_events += len(seq)
                self.routes[path] += 1
                self.edges.update(zip(path, path[1:]))
            if cat in (BEFORE, AFTER):
                gr = [t for a, t in seq if a == "Record Goods Receipt"]
                ir = [t for a, t in seq if a == "Record Invoice Receipt"]
                if len(gr) == len(ir) == 1:
                    self.receipt_pairs[
                        "invoice_first"
                        if ir[0] < gr[0]
                        else "receipt_first"
                        if ir[0] > gr[0]
                        else "tie"
                    ] += 1
                else:
                    self.receipt_pairs["not_one_pair"] += 1
        state, reason, delta = assess(self.trace, seq)
        self.status[state] += 1
        self.why[reason] += 1
        self.groups[cat][state] += 1
        if self.tied:
            self.tie_status[state] += 1
        if state == "BLOCK":
            self.hours.append(delta)
        if len(self.samples[reason]) < 3:
            events = [(a, t) for a, t in seq if MAPPING.get(a) != "CONTEXT"]
            self.samples[reason].append(
                dict(
                    trace_no=self.n["traces"] + 1,
                    state=state,
                    category=cat,
                    delta_hours=delta,
                    events=brief(events),
                    omitted=max(0, len(events) - 16),
                )
            )
        self.decided(state, reason)

    def decided(self, state, reason):
        """Extension point. self.trace and self.seq hold the item just classified."""

    def summary(self):
        p = super().summary()
        n = sum(self.status.values())
        if (
            n != self.n["traces"]
            or n != sum(self.why.values())
            or sum(self.edges.values()) != self.chart_events - self.chart_cases
            or sum(self.routes.values()) + sum(self.skipped.values()) != n
            or sum(self.tie_status.values()) != self.n["traces_with_ties"]
        ):
            raise ValueError("Control totals do not match.")
        lo = self.earliest_example
        ordered = self.status["PASS"] + self.status["BLOCK"]
        p.update(
            version=VERSION,
            rule=RULE,
            assessment="Chronology screen for standard 3-way items only",
            counts=self.status,
            reasons=self.why,
            by_category=self.groups,
            decidable=ordered,
            blocked_fraction=self.status["BLOCK"] / ordered if ordered else None,
            block_gap_median_h=median(self.hours) if self.hours else None,
            traces_with_ties_by_status=self.tie_status,
            item_types=self.item_types,
            category_flags=[
                dict(category=c, goods_receipt=g, gr_based=v, count=n)
                for (c, g, v), n in self.flag_pairs.most_common()
            ],
            raw_three_way_pairs=self.receipt_pairs,
            activity_map=MAPPING,
            unknown_actions=sorted(set(self.actions) - set(MAPPING)),
            by_year=dict(self.years),
            events_before_2000=self.early,
            oldest=dict(utc=lo[0].isoformat(), activity=lo[1], trace_no=lo[2]) if lo else None,
            samples=self.samples,
            graph_cases=self.chart_cases,
            graph_events=self.chart_events,
            graph_skipped=self.skipped,
            variant_count=len(self.routes),
            top_variants=[
                dict(path=list(path[:16]), count=c, omitted=max(0, len(path) - 16))
                for path, c in self.routes.most_common(12)
            ],
            direct_edges=[dict(src=a, dst=b, count=c) for (a, b), c in self.edges.most_common()],
        )
        return p


def self_test():
    import gzip
    from tempfile import TemporaryDirectory

    def check(ok, label):
        if not ok:
            raise RuntimeError(f"Self-test failed: {label}")

    check(len(MAPPING) == 42, "42 labels")
    f = {"Item Category": BEFORE, "Item Type": "Standard", EXTRA[1]: "true", EXTRA[2]: "false"}
    names = {
        "o": "Create Purchase Order Item",
        "r": "Record Goods Receipt",
        "i": "Record Invoice Receipt",
        "v": "Vendor creates invoice",
        "x": "Cancel Goods Receipt",
        "s": "Record Service Entry Sheet",
        "?": "unknown",
        "c": "Clear Invoice",
    }

    def events(keys):
        return [(names[k], datetime(2018, 1, j, tzinfo=UTC)) for j, k in enumerate(keys, 1)]

    for keys, expected in [
        ("oir", "BLOCK"),
        ("ori", "PASS"),
        ("ovr", "REVIEW"),
        ("orri", "REVIEW"),
        ("orix", "REVIEW"),
        ("orsi", "REVIEW"),
        ("o?i", "REVIEW"),
        ("", "REVIEW"),
    ]:
        check(assess(f, events(keys))[0] == expected, keys or "empty")
    check(assess({**f, "Item Category": "2-way match"}, events("oi"))[0] == "EXCLUDED", "scope")
    check(assess({**f, EXTRA[2]: "true"}, events("ori"))[1] == "FLAGS", "flags")
    check(assess({**f, "Item Type": "Service"}, events("ori"))[1] == "SERVICE", "services")
    for day, reason in [(2, "AMBIGUOUS_TIME"), (1, "AMBIGUOUS_TIME")]:
        seq = events("oir")
        seq[-1] = (names["r"], datetime(2018, 1, day, tzinfo=UTC))
        check(assess(f, seq)[1] == reason, "critical time")
    seq = events("ori")
    seq[0] = (seq[0][0], datetime(1948, 1, 26, tzinfo=UTC))
    check(assess(f, seq)[1] == "OLD_DATE", "old date")
    # A before-order context outlier and a tie between non-critical events.
    xml = ['<log xmlns="http://www.xes-standard.org/">']
    for idx, keys in enumerate(("ovir", "ori", "oir", "orir", "oi", "ovri", "orix", "ori")):
        attrs = {**f, "concept:name": str(idx)}
        if idx == 4:
            attrs["Item Category"] = "2-way match"
        if idx == 7:
            attrs.update({"Item Category": AFTER, EXTRA[2]: "true"})
        xml.append("<trace>")
        for k, v in attrs.items():
            xml.append(f'<string key="{k}" value="{v}"/>')
        for s, (a, t) in enumerate(events(keys)):
            if idx == 0 and s == 1:
                t = datetime(1948, 1, 26, tzinfo=UTC)
            if idx == 2 and s == 2:
                t = datetime(2018, 1, 2, tzinfo=UTC)
            if idx == 5 and s == 1:
                t = datetime(2018, 1, 1, tzinfo=UTC)
            raw = t.isoformat().replace("+00:00", "+0000")
            xml.append(
                f'<event><string key="concept:name" value="{a}"/><date key="time:timestamp" value="{raw}"/></event>'
            )
        xml.append("</trace>")
    xml.append("</log>")
    with TemporaryDirectory() as folder:
        path = Path(folder) / "mini.xes_.gz"
        path.write_bytes(gzip.compress("".join(xml).encode()))
        p = profile(path, visitor=Replay(False))
        check(p["counts"] == {"PASS": 3, "BLOCK": 1, "REVIEW": 3, "EXCLUDED": 1}, str(p["counts"]))
        check(
            p["graph_cases"] == 6 and p["traces_with_ties_by_status"] == {"PASS": 1, "REVIEW": 1},
            "ties",
        )
        check(p["oldest"]["activity"] == names["v"] and p["oldest"]["trace_no"] == 1, "origin")
        check(p["block_gap_median_h"] == 24, "median")
        check(p["oldest"]["utc"].startswith("1948"), "oldest date")
        json.dumps(p)
    print("Self-test on synthetic traces passed.", flush=True)


def write_report(dest, text):
    from tempfile import NamedTemporaryFile

    with NamedTemporaryFile(mode="w", dir=dest.parent, encoding="utf-8", delete=False) as handle:
        handle.write(text)
    Path(handle.name).replace(dest)


def main():
    parser = argparse.ArgumentParser(description="Classify the reference BPI Challenge 2019 log")
    parser.add_argument("--self-test", action="store_true", help="Run the self-test only")
    parser.add_argument("--file", type=Path, default=Path.home() / "Downloads/log_IEEE.xes_.gz")
    parser.add_argument("--profile", type=Path, default=ROOT / "out/bpi-profile.json")
    args = parser.parse_args()
    self_test()
    if args.self_test:
        return
    if not args.file.is_file():
        sys.exit(f"File not found: {args.file}. Set the path with --file.")
    previous = None
    if args.profile.is_file():
        previous = json.loads(args.profile.read_text(encoding="utf-8-sig"))
        if previous.get("xes_sha256") != REFERENCE_SHA:
            sys.exit("The hash in bpi-profile.json is not the reference log.")
        if set(previous["activity_counts"]) != set(MAPPING) or set(
            previous["item_category_counts"]
        ) != set(CATEGORIES):
            sys.exit("The profile uses a different vocabulary.")
    print("Reading the local XES file. Progress every 50,000 items.", flush=True)
    start = time.monotonic()
    p = profile(args.file, visitor=Replay())
    if not p["counts_match"] or p["xes_sha256"] != REFERENCE_SHA:
        sys.exit("This is not the reference log. No report written.")
    if previous:
        for field in (
            "observed",
            "activity_counts",
            "item_category_counts",
            "first_utc",
            "last_utc",
            "attribute_counts",
        ):
            if p[field] != previous[field]:
                sys.exit("Mismatch with the profile: " + field)
    if p["unknown_actions"] or not p["decidable"]:
        print("Check the categories, flags and review reasons.", flush=True)
    p["module_sha256"] = sha256(Path(__file__).read_bytes()).hexdigest()
    directory = ROOT / "out"
    directory.mkdir(exist_ok=True)
    result = json.dumps(p, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    write_report(directory / "bpi-analysis.json", result)
    print("Reference log confirmed. Totals match.", dict(p["counts"]))
    print(
        f"Finished in {time.monotonic() - start:.1f}s. Summary: {directory / 'bpi-analysis.json'}"
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError) as err:
        sys.exit(f"Analysis stopped: {err}")
