# Review a missing purchase receipt link

A delivery is already recorded. During migration, an invoice kept the purchase order reference but lost the receipt reference. The warehouse should not receive the goods twice. The narrow repair here attaches the existing receipt and its line to a copy of the invoice.

## Reproduce the decision offline

From the repository root, run `python3 -B -m processshift.review`. Open `out/review/review.html` in your browser. The demo uses [the second lab run](../examples/repair-run.json). Receipt line IDs differ between disposable sites, including the first [preflight example](../examples/invoices.json).

| Button | Local effect |
| --- | --- |
| Approve | Enable download of the corrected snapshot and an approval ticket |
| Reject | Enable download of a rejection ticket only |
| Download decision JSON | Save the decision for import into the local ledger |
| Completed ERPNext test | Show the independent CI experiment and its six audit events |

The standalone HTML file is a snapshot. Reloading it discards unsaved choices. To persist a decision, download the ticket and run the following command using its actual path.

```bash
python3 -B -m processshift.review --decision "$HOME/Downloads/ProcessShift-decision.json"
```

Reopen the generated page to see the saved decision. The CLI writes `queue.json`, `review.sqlite3` and the page to `out/review/`. Approval also writes `corrected-<id>.json`. A second decision on the same proposal is refused. Use a separate output directory to try the other path without erasing any history.

```bash
python3 -B -m processshift.review --out out/another-review
```

For custom input, use a local JSON list following the [input contract](receipt-links.md). Keep the same input, site and directory when importing the ticket.

```bash
python3 -B -m processshift.review --input examples/invoices.json --site training --out out/training
```

Each eligible attempt gets a separate page. Other attempts remain available for diagnosis through `python3 -B -m processshift --input examples/invoices.json`. Use a fresh directory per dataset. Older exports may remain in reused directories. Treat the current queue as the index.

## What makes a proposal eligible?

The receipt must be mandatory. One submitted receipt row must match the submitted order, its row, company, supplier and stock item. Both invoice references must be explicitly null. Missing keys, partial or conflicting links, more than one receipt and unsupported policies produce no proposal. The check relies on the list supplied by the source being complete.

| Invoice field | Before | Proposed value for PS-C |
| --- | --- | --- |
| `purchase_receipt` | null | `MAT-PRE-2026-00003` |
| `pr_detail` | null | `e56qs2a8fj` |

A SHA-256 ID binds the site, rule version, source snapshot and changes. The ticket contains only the ID, decision and actor. The CLI rereads the source and computes the change itself. A changed input invalidates the ticket. Neither a ticket nor an exported snapshot can initiate an ERP operation.

## What the disposable ERP lab checks

The [integration workflow](../.github/workflows/erpnext-lab.yml) creates synthetic documents, verifies the initial rejection and restores the mandatory receipt setting after the policy control. The [adapter](../lab/repair_trial.py) reads the matching receipt, checks amounts, dates and warehouse, and limits itself to the test site. It uses the original rejected input to build a single-line draft. The test only supports ten units at €5 each.

1. With approval pending, attempt to apply the plan. Verify zero inserts and no draft for this bill.
2. Record an explicit decision. CI uses `ci:test-reviewer` for a reproducible approval. A human can decide in an interactive lab.
3. Reread the source, including order and receipt modification dates. Stop if anything in the captured proposal has changed.
4. Reserve the bill key in SQLite and commit before any insert. Look for an existing invoice and verify all captured fields. If none exists, insert a draft and read it back through a fresh ERP connection.
5. Reopen SQLite, reconnect to ERPNext, replay the request and verify the same single draft. The integration checks the bill number, links, totals, quantity, warehouse, unit, date and draft status. It never submits or pays an invoice.

For a manual terminal decision, use an empty disposable environment after the workflow's installation step. Run these commands **in place of** the fixture step. The script prints the proposal, then asks for `approve` or `reject`. The automated verifier expects fixture approval, so use the printed `PS_REPAIR` record for a manual trial. Remove the disposable lab after the test.

```bash
docker cp processshift ps-erp:/tmp/processshift
docker cp lab ps-erp:/tmp/lab
docker exec -it -e PS_REVIEW_MODE=interactive -e PYTHONPATH=/tmp ps-erp ./env/bin/python -u /tmp/lab/experiment.py
```

## Failure boundaries

- Workers sharing one ledger reserve the same bill only once using site, company, supplier and supplier bill number. If another worker has already reserved it, a competing proposal goes to review.
- A lost response can leave the attempt in `UNKNOWN`. A terminated worker can leave `SUBMITTING`. Both prevent automatic reinsertion. `Ledger.reconcile` only reads the ERP and confirms a single verified match. Conflicting records require investigation.
- The [unit tests](../tests/test_repair.py) simulate concurrent connections and a crash after a commit. The hosted lab tests sequential replay with fresh connections. Independent writers, different ledger files and races with ERP edits would require server-side constraints and version checks.
- The operator label is self-declared. Anyone who controls the files can change them. A production rollout would require authenticated roles, a protected audit trail and a persistent shared database. The lab ledger is temporary. Its audit events are included in the run summary.
- No model, paid API, production ERP or public endpoint participates in the decision.
