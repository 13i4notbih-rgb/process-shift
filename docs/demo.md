# Show the effect of a receipt-first rule in 90 seconds

Run this from the repository root with Python 3.11 or newer.

```bash
python3 -B -m processshift.demo
open out/demo/index.html  # macOS
```

Open the printed path in any browser with JavaScript enabled. The single HTML file works over `file://`. It includes all data, styles and scripts. Only the optional source links need internet access. No server, credentials, packages or XES file are required. The build writes only `out/demo/index.html` and leaves the other reports and the review ledger alone.

## Walkthrough

| Time | Show | Explain |
| --- | --- | --- |
| 0–25 s | In **Policy impact**, switch to **As recorded**, then back to **Receipt first**. Expand item B if needed. | In the [training CSV](../examples/demo.csv), invoice b2 preceded receipt b3 by 72 hours. The stricter rule would stop registration at b2. The interval cannot establish a payment delay. |
| 25–35 s | Select **All** or filter by result. | Of 10 items, 2 pass and 2 would be blocked. Only those 4 have a clear, in-scope sequence. Another 5 need review and 1 is exempt. Switch views to compare the same items. |
| 35–50 s | Point to **Historical risk estimate**. | The [previous BPI 2019 replay](findings.md) could assess 186,136 of 251,734 items. For 13,883 (7.46%), the invoice came first under a policy that allowed it. This figure estimates exposure to a rule change. The demo neither reprocesses the [original log](https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1) nor counts ERP failures in it. |
| 50–70 s | Open **ERPNext test** and compare A, B1, B2, C and D. | In a [separate synthetic run](../examples/repair-run.json), checking receipt presence matched 4/5 attempts. Checking document links matched 5/5. For PS-C the goods had arrived but the invoice omitted both receipt references. The CSV and ERP identifiers are independent. |
| 70–90 s | Choose **Review invoice PS-C**. Inspect both fields, decide and download the decision. Expand **Completed ERPNext test**. | Approval unlocks a copy with only `purchase_receipt` and `pr_detail` filled in. Rejection offers just the decision. The completed test used simulated approval, saved one draft and created zero duplicates on retry. Your choice cannot change that history or write to ERPNext. |

Use Tab and Shift+Tab to move between controls, Enter to follow links and Enter or Space to activate buttons and disclosure rows. The demo starts on **Block** with item B expanded. It preserves the filter when changing views. All event times are UTC.

## Save a local choice

Download **decision JSON** before reloading. The page resets on reload. Save the **corrected copy** separately if you approved it. To try both choices, rename each decision download before taking the next one. Use the actual paths and separate fresh output directories for the [existing importer](approval.md).

```bash
python3 -B -m processshift.review --decision "$HOME/Downloads/approve.json" --out out/demo-approved
python3 -B -m processshift.review --decision "$HOME/Downloads/reject.json" --out out/demo-rejected
```

The importer verifies the original proposal ID and recomputes approved changes. Only the approval directory should contain `corrected-<id>.json`. A ticket records a local choice without authenticating the reviewer. Keep the two source examples intact. If validation fails, restore the named example from the same revision and rebuild.

## Check the walkthrough

```bash
python3 -B -m unittest tests.test_demo -v
python3 -B -m processshift.demo
node tests/demo-ui.cjs
```

The Python tests build from isolated copies. The Node test runs the generated script with a small DOM double and imports each download in a fresh temporary directory. Node is only needed for the UI test.
