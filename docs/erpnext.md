# ERPNext experiment

**Question.** Can we predict whether ERPNext will accept a draft purchase invoice?

The experiment ran on a disposable ERPNext 16.63.0 site with Frappe 16.65.0 in GitHub Actions. The company, supplier and purchases were synthetic. Each purchase had one line of 10 stock items at €5. Each prediction was recorded before the document was sent, and the result was read back over a new database connection. No invoice was posted or paid.

| Attempt | Input | Receipt exists | Lines are linked | ERPNext |
| --- | --- | --- | --- | --- |
| A | Receipt linked to the invoice | Accept | Accept | One €50 draft |
| B1 | Invoice before delivery | Reject | Reject | Rejected, no draft |
| B2 | Same bill, retried after the receipt | Accept | Accept | One €50 draft |
| **C** | **Receipt exists, its reference is missing** | **Accept** | **Reject** | **Rejected, no draft** |
| D | Receipt requirement switched off | Accept | Accept | One €50 draft |

The simple check matched 4 of 5 outcomes and the link check matched 5 of 5. Five designed cases test behaviour. They do not measure accuracy on real invoices.

## Repairing case C

A [second run](https://github.com/13i4notbih-rgb/process-shift/actions/runs/49554164716) proposed filling in the two missing receipt references. The write stayed blocked until approval, which a script simulated. ERPNext then saved one €50 draft. A retry over new connections made no second insert.

Try the decision yourself. The page works offline and cannot write to an ERP.

```sh
python3 -B -m processshift.review
open out/review/review.html  # macOS
```

[First run](https://github.com/13i4notbih-rgb/process-shift/actions/runs/49551805816) · [Recorded inputs](../examples/invoices.json) · [Recorded outcomes](../examples/erpnext.json) · [Repair record](../examples/repair-run.json) · [Approval step](approval.md) · [Input contract](receipt-links.md) · [Offline walkthrough](demo.md)

To repeat it, run the **ProcessShift ERPNext** workflow. It starts digest-pinned images on an internal Docker network without published ports.
