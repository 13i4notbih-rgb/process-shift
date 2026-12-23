# Receipt link input contract

One array entry describes one draft attempt **at the moment of registration**. See [the five recorded examples](../examples/invoices.json). Include only information available at that time. A later receipt must never be attached retroactively to the first attempt.

| Field | Meaning |
| --- | --- |
| `attempt` | Unique attempt ID. B1 and B2 reuse a supplier bill but need distinct attempt IDs. |
| `scope` | Use `standard_stock` only for an ordinary single-line stock purchase with no return, stock update from the invoice, supplier bypass, split deliveries or partial quantities. Other scopes require review. |
| `required` | Boolean recording the receipt requirement in Buying Settings when the draft was attempted. |
| `order` | A submitted order with `name`, `line`, `company`, `supplier`, `item_code` and numeric `docstatus` equal to 1. |
| `receipts` | An empty list means no submitted receipt exists. A single receipt has the same six fields as the order, plus `purchase_order` and `purchase_order_item`. An unknown or incomplete history requires review. |
| `invoice` | The proposed draft line with `company`, `supplier`, `bill`, `item_code`, `purchase_order`, `po_detail`, `purchase_receipt` and `pr_detail`. |

Use the ERP child record identifier for each line. An item code or row position cannot identify the order line. Both receipt fields set to JSON `null` explicitly represent an unlinked invoice. An omitted key leaves the link unknown. Conflicting references, multiple receipts and partially supplied links produce `REVIEW` even if a receipt is optional.

| Result | Operator response |
| --- | --- |
| `READY` | The receipt rule passed. Normal ERP checks and approvals still apply. |
| `BLOCK / RECEIPT_PENDING` | Wait for a submitted receipt. Search for an existing draft before retrying. |
| `BLOCK / LINK_MISSING` | Match the order line to its receipt, verify both references and submit the corrected draft for approval. |
| `REVIEW` | Ask the source system or an operator for missing or conflicting evidence. Do not create a document automatically. |

The caller must validate the declared scope, completeness of the source export and quantities. A snapshot assumes one ERP site. Do not combine data from different sites. This tool cannot validate accounting periods, permissions, payment conditions, tax, concurrency or multi-line allocations. It never writes to the ERP.

## Evidence boundary

The lab prints `PS_INPUT` and `PS_PREDICT` before inserting a draft. It records `PS_CASE` after reading back a draft or verifying rejection and absence of that bill. For the built-in demo, the input file digest is checked against the evidence file. The default CLI recomputes predictions without passing the observed outcomes to the rule. The CI suite compares the offline decisions with the recorded pre-insert predictions. A custom file never inherits those outcomes.
