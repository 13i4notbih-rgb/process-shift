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

The same run then proposed to fill in the two missing receipt references. The write stayed blocked until approval, which a script simulated. ERPNext then saved one €50 draft. A retry over new connections made no second insert.

- **A proposal needs exactly one match.** One submitted receipt line has to fit the order, its line, the company, the supplier and the item. With two receipts, a partial link or an unknown setting there is no proposal.
- **The approval is tied to what was seen.** It names a hash of the site, the invoice and the change. If one of them changes before the write, the approval no longer counts.
- **The bill is reserved before the insert.** After a lost answer the program does not insert again. It looks the bill up in ERPNext and confirms the draft only if every field fits.

Tests simulate a second worker during the insert, a crash after it and a timeout. Changes made in ERPNext at the same moment by somebody else are not covered.

## Evidence

[Recorded run](https://github.com/za9oruiko/process-shift/actions/runs/51407034981) · [Invoices](../erpnext_lab/recorded/invoices.json) · [Outcomes](../erpnext_lab/recorded/outcomes.json) · [Repair](../erpnext_lab/recorded/repair.json) · [The rule](../erpnext_lab/links.py) · [The repair](../erpnext_lab/repair.py)

To repeat it, run the **ProcessShift ERPNext** workflow. It starts pinned images on an internal Docker network without published ports.
