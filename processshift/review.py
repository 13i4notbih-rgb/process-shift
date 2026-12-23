"""Generate offline review pages and record explicit decisions in a local ledger."""

from __future__ import annotations

import argparse
import json
import tempfile
from contextlib import closing
from html import escape
from pathlib import Path
from string import Template

from .__main__ import unique
from .links import identifier
from .repair import Ledger, preview, scan

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/repair-run.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def save(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        f.write(text)
    Path(f.name).replace(path)


def sheet(plan, history, proof=None):
    """The page exports files locally. The CLI recomputes any approved change."""
    snapshot = plan["snapshot"]
    receipt = snapshot["receipts"][0]
    invoice = snapshot["invoice"]
    verified = preview(plan)
    terms = snapshot.get("terms")
    amount = "One line"
    if proof:
        amount = f"{terms['qty']} units × {terms['unit_eur']} € · {terms['total_eur']} €"
    meta = dict(id=plan["id"], history=history, after=verified)
    if proof:
        meta["proof"] = dict(
            run=int(proof["run"]),
            draft=proof["result"]["draft"],
            events=proof["result"]["audit"],
            version=proof["versions"]["erpnext"],
        )
    fields = dict(
        bill=invoice["bill"],
        supplier=invoice["supplier"],
        company=invoice["company"],
        item=invoice["item_code"],
        amount=amount,
        order=invoice["purchase_order"],
        po_line=invoice["po_detail"],
        receipt=receipt["name"],
        pr_line=receipt["line"],
        short=plan["id"][:12],
    )
    template = Template(Path(__file__).with_name("review.html").read_text(encoding="utf-8"))
    data = json.dumps(meta, ensure_ascii=True).replace("<", "\\u003c").replace("&", "\\u0026")
    return template.substitute(data=data, **{k: escape(str(v)) for k, v in fields.items()})


def recorded(proof):
    """Validate the initial rejection and the separate retry before showing them."""
    from lab.check_repair import verify_repair
    from lab.verify import compare

    rows = compare(proof["inputs"], proof["predictions"], proof["attempts"])
    if any(row["predicted"] != row["observed"] for row in rows):
        raise ValueError("Unexpected recorded prediction")
    result = proof["result"]
    plan = result["plan"]
    entries = list(proof["inputs"])
    verify_repair(
        ["PS_PROPOSAL " + json.dumps(plan), "PS_REPAIR " + json.dumps(result), "PS_COMPLETE"],
        entries[3],
    )
    if result["draft"] in {row.get("invoice") for row in proof["attempts"]}:
        raise ValueError("Correction reused a control draft")
    # The retry read additional terms and modification dates from the ERP.
    entries[3] = plan["snapshot"]
    return entries, plan["site"]


def run(folder, *, source=None, site=None, decision=None):
    folder = folder.resolve()
    proof = None
    if source is None:
        proof = read(EXAMPLE)
        entries, site = recorded(proof)
    else:
        entries = read(source)
        if not identifier(site):
            raise ValueError("Provide --site for a custom input")
    plans = scan(entries, site)
    if proof and plans != [proof["result"]["plan"]]:
        raise ValueError("Unexpected recorded case")
    paths = {
        p["id"]: ("review.html" if source is None else f"review-{p['id']}.html") for p in plans
    }
    reserved = {"queue.json", "review.sqlite3", "review.sqlite3-journal", *paths.values()}
    reserved.update("corrected-" + p["id"] + ".json" for p in plans)
    if any(
        path and path.resolve() in {(folder / name).resolve() for name in reserved}
        for path in (source, decision)
    ):
        raise ValueError("Refusing to overwrite an input file")
    folder.mkdir(parents=True, exist_ok=True)
    with closing(Ledger(folder / "review.sqlite3")) as store:
        for p in plans:
            store.register(p)
        if decision:
            ticket = read(decision)
            if not isinstance(ticket, dict) or set(ticket) != {"id", "decision", "actor"}:
                raise ValueError("Expected id, decision and actor only")
            pid = ticket["id"]
            if not isinstance(pid, str) or pid not in paths:
                raise ValueError("Unknown or stale decision. Check the current source and site")
            store.decide(pid, ticket["decision"], ticket["actor"])
        queue = []
        for plan in plans:
            pid = plan["id"]
            state = store.get(pid)["state"]
            if state == "APPROVED":
                target = folder / f"corrected-{pid}.json"
                if not target.exists():
                    fixed = store.reviewed_copy(pid, plan["snapshot"], site)
                    save(target, json.dumps([fixed], ensure_ascii=False, indent=2) + "\n")
                elif read(target) != [preview(plan)]:
                    raise ValueError("Existing corrected file differs from the reviewed patch")
            history = store.history(pid)
            save(folder / paths[pid], sheet(plan, history, proof))
            queue.append(
                dict(
                    id=pid,
                    attempt=plan["snapshot"]["attempt"],
                    state=state,
                    changes=plan["changes"],
                    page=paths[pid],
                    history=history,
                )
            )
        save(folder / "queue.json", json.dumps(queue, indent=2, ensure_ascii=False) + "\n")
        return queue


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=Path("out/review"))
    cli.add_argument("--input", type=Path, help="Local list of invoice attempts")
    cli.add_argument("--site", help="Stable source site identifier for --input")
    cli.add_argument("--decision", type=Path, help="Import one explicitly selected review ticket")
    args = cli.parse_args()
    if args.site and not args.input:
        cli.error("--site requires --input")
    try:
        queue = run(args.out, source=args.input, site=args.site, decision=args.decision)
    except (OSError, KeyError, TypeError, ValueError, RecursionError) as exc:
        cli.error(str(exc))
    print("Eligible attempts:", len(queue))
    for job in queue:
        print(job["state"], (args.out / job["page"]).resolve())


if __name__ == "__main__":
    main()
