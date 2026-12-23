"""Conservative screening, one XES trace at a time. Unknown labels never pass."""

import argparse
import hashlib
import json
import xml.parsers.expat as expat
import zipfile
import zlib
from collections import Counter
from pathlib import Path

from data.profile_bpi import Profile, profile

from .core import ACTIVITIES, RULE, SCOPES, STATES, judge, parse


class Scan(Profile):
    def __init__(self, mapping):
        super().__init__()
        self.categories_map = mapping["categories"]
        self.activities_map = mapping["activities"]
        for table, allowed in ((self.categories_map, SCOPES), (self.activities_map, ACTIVITIES)):
            if not isinstance(table, dict) or not table or not set(table.values()) <= allowed:
                raise ValueError("check the mapping file")
        self.ids = set()
        self.status = Counter({s: 0 for s in STATES})
        self.reasons = Counter()
        self.transitions = Counter()
        self.samples = {}
        self.skipped = 0

    def start(self, tag, attrs):
        super().start(tag, attrs)
        if self.stack[-1] == "trace":
            self.source_events = []

    def end(self, tag):
        if self.stack[-1] == "event":
            self.source_events.append(self.event)
        if self.stack[-1] == "trace":
            self.evaluate_trace()
        super().end(tag)

    def evaluate_trace(self):
        cid = self.trace.get("concept:name", "")
        if not cid or cid in self.ids:
            raise ValueError("missing or duplicate trace ID, resolve the case key first")
        self.ids.add(cid)
        scope = self.categories_map.get(self.trace.get("Item Category"), "UNKNOWN")
        seq = []
        reason = "EMPTY_TRACE" if not self.source_events else ""
        for pos, event in enumerate(self.source_events):
            action = self.activities_map.get(event.get("concept:name"))
            if not action:
                reason = "UNMAPPED_EVENT"
                break
            try:
                seq.append(
                    parse(
                        dict(
                            case_id=cid,
                            event_id=str(pos + 1),
                            activity=action,
                            scope=scope,
                            occurred_at=event.get("time:timestamp", ""),
                        )
                    )
                )
            except (ValueError, OverflowError):
                reason = "INVALID_EVENT"
                break
        if reason:
            result = dict(state="REVIEW", reason=reason)
        else:
            seq.sort(key=lambda e: e.at)
            result = judge(seq)
        if reason or len({e.at for e in seq}) != len(seq):
            self.skipped += 1
        else:
            self.transitions.update((u.activity, v.activity) for u, v in zip(seq, seq[1:]))
        self.status[result["state"]] += 1
        self.reasons[result["reason"]] += 1
        samples = self.samples.setdefault(result["reason"], [])
        if len(samples) < 3:
            samples.append(
                {
                    "trace_no": self.n["traces"] + 1,
                    "state": result["state"],
                    "hours": result.get("delta_hours"),
                }
            )

    def summary(self):
        result = super().summary()
        n = self.status["BLOCK"] + self.status["PASS"]
        result.update(
            mode="screening_only",
            rule=RULE,
            counts=self.status,
            reasons=self.reasons,
            decidable=n,
            blocked_fraction=self.status["BLOCK"] / n if n else None,
            dfg_skipped=self.skipped,
            edges=[dict(src=a, dst=b, count=v) for (a, b), v in sorted(self.transitions.items())],
            unknown_categories=sorted(set(self.categories) - set(self.categories_map)),
            unknown_activities=sorted(set(self.actions) - set(self.activities_map)),
            example_trace_numbers=self.samples,
        )
        return result


def scan(path, mapping):
    spec = mapping.read_bytes()
    visitor = Scan(json.loads(spec))
    return dict(**profile(path, visitor=visitor), mapping_sha256=hashlib.sha256(spec).hexdigest())


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("file", type=Path)
    cli.add_argument("--mapping", type=Path, required=True)
    args = cli.parse_args()
    try:
        r = scan(args.file, args.mapping)
    except (
        ValueError,
        OSError,
        EOFError,
        RuntimeError,
        zipfile.BadZipFile,
        expat.ExpatError,
        zlib.error,
        KeyError,
        TypeError,
    ) as exc:
        cli.exit(1, f"Inspection stopped: {exc}\n")
    print(json.dumps(r, sort_keys=True, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
