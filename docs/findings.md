# Findings, method and limits

## Question

A company allows invoices to be registered before the goods receipt. It considers requiring the receipt first. How many items would stop, and does the stricter rule catch anything that a later check would miss?

## Data

[BPI Challenge 2019](https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1) by B. F. van Dongen, 4TU.ResearchData, CC BY 4.0. The importer only accepts the exact reference file under the name `bpi-2019` and checks its SHA-256.

| | Items |
| --- | ---: |
| All purchase order items | 251,734 |
| Goods receipt first (`PASS`) | 172,253 |
| Invoice first (`BLOCK`) | 13,883 |
| Unclear history (`REVIEW`) | 50,056 |
| Rule does not apply (`EXCLUDED`) | 15,542 |

An item is assessed only if it is a standard item with three-way matching (order, receipt and invoice are compared), consistent flags and exactly one order, one receipt and one invoice at different times. Services, reversals, repeated documents, dates before 2000 and simultaneous key events go to `REVIEW`. The registration event is `Record Invoice Receipt`. `Vendor creates invoice` does not show that the buyer registered it.

## Results

**Most receipts follow soon.** The median gap from invoice to receipt is 27.7 hours. By 72 hours 9,982 of 13,883 items (71.9%) had a receipt. By 7 days it was 12,981 (93.5%).

**Clearing before the receipt was rare.** Cleared means that the invoice was closed in the books, normally by payment. A payment block holds an invoice until it is released. In 14 of the 13,883 items `Clear Invoice` came before the goods receipt. In all 14, `Remove Payment Block` came first. One was cleared 6.4 hours after registration, so no waiting time in the table reaches it. The other 13 took 16 to 45 days, which is why a check after 7 days still comes in time.

**The step worth watching is the removal of the payment block.** It came before the receipt for 247 early items, including all 14 exceptions. The [challenge description](https://icpmconference.org/2019/icpm-2019/contests-challenges/bpi-challenge-2019/) says that such invoices stay blocked until the goods are received, that a user or a batch job lifts the block, and that an invoice should only be cleared once the goods are there. The log does not tell us why these 14 went through.

## Limits

- One company, one log, looking back. A new rule changes how people behave, and the log cannot show that.
- Timestamps are records. They do not show when goods arrived or whether someone chased the delivery.
- Counted per purchase order item. One invoice can cover several items.
- `REVIEW` items are left out of the queue. The real number of early invoices may be higher.
- 14 exceptions are too few to estimate a rate for another company.
- Amounts, quantities and savings are not assessed.

## Reproduce it

Download `BPI_Challenge_2019.xes` from 4TU (728 MB), then start the service. This works on macOS and Linux with Python 3.12, without Docker.

```sh
python3.12 tests/service/stand.py start
python3.12 tests/service/stand.py import ~/Downloads/BPI_Challenge_2019.xes
```

Calculate the same totals with the [second implementation](../tests/history/reference.py), which shares no code with the importer.

```sh
python3.12 tests/history/check.py --bpi ~/Downloads/BPI_Challenge_2019.xes
```

The static demo in [`site/`](../site) contains the 13,883 early items. A [test](../site/site.test.cjs) recalculates every number above that the page shows. Item numbers are positions in the log. Order numbers, vendors and user names are not imported.
