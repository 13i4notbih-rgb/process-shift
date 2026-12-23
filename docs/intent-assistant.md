# Choosing a purchase report from a question

Run `python3 -B -m processshift.demo` from the repository root with Python 3.11+. Open the printed path in a browser. The generated `out/demo/index.html` contains the data, search code and UI. No model, key, server or package installation is needed.

## Try it

1. Select **DE · Deutsch** and **Use an example**. “Wie oft kam die Rechnung bisher vor der Ware?” asks about the recorded sequence. Press **Suggest view** or Enter. Inspect the nearest example and select **Confirm As recorded**.
2. Select **EN · English** and try “What if invoice entry required a goods receipt first?” Confirm **Receipt first** to check the stricter rule. In the bundled CSV, 2 of 4 assessable items would be blocked. Follow **See source events** to inspect B. Invoice b2 came 72 hours before receipt b3. This interval does not measure payment delay.
3. Try “Und wenn wir das ändern?” in German for a clarification and “Disallow payment before goods arrive.” in English for the scope limit. Neither offers confirmation. These four examples come from the development set.

You can use the manual view buttons immediately. Edits, language changes, cancel, manual selection and filter changes discard a pending suggestion. Confirmation selects the view, filters to invoice-first items when available and expands the first matching trace. A log with no assessable items shows that limitation and all traces. The separate historical BPI figures and ERPNext evidence never enter the calculation.

The field accepts 1–400 Unicode code points and rejects blank text. Questions stay in page memory. The app does not log them. Only an explicit operator action in the separate [PS-C review](approval.md) can create a decision or download. A change of view leaves that decision intact. Reloading clears unsaved choices.

## Reproduce the comparison

Use Node 18+ for the tests and comparison. The commands below use the standard libraries of Python and Node. The two comparison commands print JSON with per-ID results, nearest development IDs, scores, margins, confusion matrices and metrics. Neither emits question text.

```bash
python3 -B -m unittest discover -v
python3 -B -m processshift.demo
node tests/demo-ui.cjs
node tests/intent-search.cjs
python3 -B -m question_search.compare --calibrate
python3 -B -m question_search.questions acceptance/intent-eval.csv
python3 -B -m question_search.compare --control
```

The `question_search.questions` command checks the CSV format only. The last command checks the control hash and class balance, then measures frozen settings. It supplies unlabelled questions to Node over stdin. Python joins predictions to expected labels afterwards.

## Frozen protocol · examples-v1

[One matcher](../processshift/intent.js) runs in the browser and in [Node](../question_search/intent_batch.cjs). The index uses the 24 German and English rows of [question_search/intents.csv](../question_search/intents.csv), three per intent per language. The file also has 12 Russian rows, which nothing uses. They stay because the file is part of the frozen protocol. Each question searches only its selected language. Text is lowercased, normalized with NFKC, mapped from ß to ss and split into Unicode letter and number runs.

| Method | Minimum score | Minimum lead over a different class | Correct on development leave-one-out | MANUAL |
| --- | ---: | ---: | ---: | ---: |
| Word overlap | 0.10 | 0.04 | 2/24 | 7 |
| Character TF-IDF | 0.15 | 0.04 | 2/24 | 8 |
| Guided search, used in the page | 0.30 | 0.08 | 18/24 | 6 |

- **Word overlap** uses the Jaccard similarity of distinct tokens.
- **Character TF-IDF** uses 3–5 character fragments of the space-joined tokens with one boundary space at either end. Weight is `(1 + ln(count)) × (1 + ln((1 + N) / (1 + df)))`. The candidate examples supply document frequencies. Unseen query fragments have zero document frequency and contribute to the query norm. Ranking uses cosine similarity.
- **Guided search** combines 60% character similarity and 40% cosine similarity of binary wording cues. These hand-written DE/EN cues cover history, conditions, comparisons, brief references, payment and interventions. They came from the task and development examples. A pair with no character overlap scores zero. The closest example supplies the label. Scope checks can only withhold a suggestion. In particular, detected payment constraints and ERP operations cannot select a report, and a receipt-first proposal needs invoice or receipt terminology. The percentage shown in the page measures wording similarity. It has no probabilistic interpretation.

For each method, [calibration](../question_search/compare.py) removes each development row before building the index and computing IDF. The nearest example of a different class determines the lead. A weak score or a small lead returns MANUAL. The grid tests score floors from 0.10 to 0.50 in steps of 0.05 and margin floors from 0.02 to 0.10 in steps of 0.02. Selection maximizes four-class macro-F1, then correct answers, then minimizes false RECEIPT_FIRST suggestions. Remaining ties prefer the higher score floor, then the higher margin floor. The page uses guided search based on this development comparison. These tuning results cannot estimate performance on new questions.

SHA-256 inputs and matcher at freeze

| File | SHA-256 |
| --- | --- |
| `question_search/intents.csv` | `e41109c4f70e8719186a1137341e6f935bd8704ebd9efa5639a477046dd525b5` |
| `acceptance/intent-eval.csv` | `b525abb71e0a477d86ba0251d71e7c445f486571c0d8799e571c3662aa11e474` |
| `processshift/intent.js` | `fc26082960f36f83d6ea5cf50061177070cedf174ee112f0d7f43dd0f2b56c1a` |

## Control results

On 15 December 2026, the code and thresholds were frozen before the first control run. A clean clone scored all [32 questions](../acceptance/intent-eval.csv) with Python 3.12.13 and Node 24.11.0. There are four questions for each intent in each language. The matcher and thresholds were left unchanged after scoring.

**Guided search matched 21/32.** It declined to choose on seven questions and misclassified four. English historical questions were especially difficult, with just one of four correct. Both simpler methods matched 11/32. Plain character TF-IDF had slightly lower macro-F1 than word overlap and made two false receipt-first suggestions.

Accuracy uses all rows. MANUAL counts as a miss for the expected intent. Macro-F1 averages the four intent F1 scores, including any class with zero correct predictions. Each false R is a RECEIPT_FIRST suggestion for a different expected intent.

| Method | Set | Correct | Accuracy | Macro-F1 | MANUAL | Manual rate | False R |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Guided (page) | All | 21/32 | 65.625% | 0.7213 | 7 | 21.875% | 1 |
| Guided (page) | DE | 11/16 | 68.750% | 0.7698 | 4 | 25.000% | 0 |
| Guided (page) | EN | 10/16 | 62.500% | 0.6526 | 3 | 18.750% | 1 |
| Character TF-IDF | All | 11/32 | 34.375% | 0.4287 | 14 | 43.750% | 2 |
| Character TF-IDF | DE | 6/16 | 37.500% | 0.4286 | 7 | 43.750% | 1 |
| Character TF-IDF | EN | 5/16 | 31.250% | 0.3976 | 7 | 43.750% | 1 |
| Word overlap | All | 11/32 | 34.375% | 0.4319 | 14 | 43.750% | 0 |
| Word overlap | DE | 7/16 | 43.750% | 0.5060 | 7 | 43.750% | 0 |
| Word overlap | EN | 4/16 | 25.000% | 0.3095 | 7 | 43.750% | 0 |

### Error review

- **Payment and ERP writes.** D13 and E13 concern payment. D14 and E14 ask for ERP changes. The page returned UNSUPPORTED for all four. No method offered a confirmable view on these requests. Word overlap abstained on E13 and E14. Plain TF-IDF abstained on D14 and E14. All other predictions in this group were UNSUPPORTED.
- **Wrong direction.** E16 asks to lift a requirement. The page suggested imposing it. It matched development example 013 because the documents and rule vocabulary overlap. D16 had the same risk, but competing classes were too close and the page abstained. Plain TF-IDF returned RECEIPT_FIRST on both. Word overlap suggested history for E16.
- **Wrong scope.** The payment cue also matched the department name in E08, obscuring a valid invoice registration question. D15 and E15 concern purchase order approval. The page treated both as ambiguous. Word overlap proposed history for E15.
- **Missed coverage.** D02, D05, E01, E02 and E04 lacked sufficient evidence for a view. D06 had a lead below 0.08. Together with D16, these make up all seven manual fallbacks.

A suggestion alone cannot apply a view. Check the direction of the proposed rule before confirming. This small open test covers only two languages and four intents. It does not estimate ERP accuracy or authorize unattended decisions. Changes to the wording cues or thresholds would need a new independent test set.

### Results by question ID

R = RECEIPT_FIRST, B = SHOW_BASELINE, C = CLARIFY, U = UNSUPPORTED, M = MANUAL. D identifies German, E identifies English. The final columns give the nearest development ID, similarity and lead for the page. Displayed scores are rounded after the decision.

| ID | Expected | Page | TF-IDF | Words | Nearest | Similarity | Lead |
| --- | --- | --- | --- | --- | --- | ---: | ---: |
| D01 | B | B | M | B | 005 | 0.505 | 0.364 |
| D02 | B | M | M | M | 001 | 0.082 | 0.051 |
| D03 | B | B | B | B | 004 | 0.626 | 0.484 |
| D04 | B | B | B | B | 005 | 0.601 | 0.507 |
| D05 | R | M | R | R | 001 | 0.155 | 0.062 |
| D06 | R | M | M | M | 001 | 0.541 | 0.073 |
| D07 | R | R | R | R | 002 | 0.649 | 0.184 |
| D08 | R | R | U | U | 001 | 0.598 | 0.175 |
| D09 | C | C | M | M | 007 | 0.456 | 0.430 |
| D10 | C | C | M | M | 007 | 0.420 | 0.371 |
| D11 | C | C | M | U | 008 | 0.560 | 0.378 |
| D12 | C | C | B | M | 009 | 0.502 | 0.329 |
| D13 | U | U | U | U | 010 | 0.910 | 0.700 |
| D14 | U | U | M | U | 011 | 0.481 | 0.434 |
| D15 | U | C | U | M | 008 | 0.409 | 0.294 |
| D16 | U | M | R | M | 002 | 0.585 | 0.029 |
| E01 | B | M | M | M | 024 | 0.080 | 0.006 |
| E02 | B | M | C | C | 020 | 0.092 | 0.040 |
| E03 | B | B | B | B | 018 | 0.494 | 0.425 |
| E04 | B | M | B | M | 017 | 0.132 | 0.026 |
| E05 | R | R | M | R | 015 | 0.530 | 0.410 |
| E06 | R | R | C | C | 014 | 0.498 | 0.257 |
| E07 | R | R | R | R | 013 | 0.556 | 0.445 |
| E08 | R | U | M | U | 022 | 0.413 | 0.332 |
| E09 | C | C | M | M | 019 | 0.404 | 0.357 |
| E10 | C | C | C | C | 019 | 0.575 | 0.534 |
| E11 | C | C | M | M | 019 | 0.410 | 0.353 |
| E12 | C | C | B | M | 021 | 0.572 | 0.354 |
| E13 | U | U | U | M | 022 | 0.563 | 0.511 |
| E14 | U | U | M | M | 023 | 0.439 | 0.398 |
| E15 | U | C | M | B | 019 | 0.439 | 0.364 |
| E16 | U | R | R | B | 013 | 0.615 | 0.456 |

### Confusion matrices

Each cell lists counts in the order **R / B / C / U / M**. Rows are expected intents, columns identify the method. Each group of four rows covers the same questions.

| Set | Expected | Guided (page) | Character TF-IDF | Word overlap |
| --- | --- | --- | --- | --- |
| All | R | 5 / 0 / 0 / 1 / 2 | 3 / 0 / 1 / 1 / 3 | 4 / 0 / 1 / 2 / 1 |
| All | B | 0 / 4 / 0 / 0 / 4 | 0 / 4 / 1 / 0 / 3 | 0 / 4 / 1 / 0 / 3 |
| All | C | 0 / 0 / 8 / 0 / 0 | 0 / 2 / 1 / 0 / 5 | 0 / 0 / 1 / 1 / 6 |
| All | U | 1 / 0 / 2 / 4 / 1 | 2 / 0 / 0 / 3 / 3 | 0 / 2 / 0 / 2 / 4 |
| DE | R | 2 / 0 / 0 / 0 / 2 | 2 / 0 / 0 / 1 / 1 | 2 / 0 / 0 / 1 / 1 |
| DE | B | 0 / 3 / 0 / 0 / 1 | 0 / 2 / 0 / 0 / 2 | 0 / 3 / 0 / 0 / 1 |
| DE | C | 0 / 0 / 4 / 0 / 0 | 0 / 1 / 0 / 0 / 3 | 0 / 0 / 0 / 1 / 3 |
| DE | U | 0 / 0 / 1 / 2 / 1 | 1 / 0 / 0 / 2 / 1 | 0 / 0 / 0 / 2 / 2 |
| EN | R | 3 / 0 / 0 / 1 / 0 | 1 / 0 / 1 / 0 / 2 | 2 / 0 / 1 / 1 / 0 |
| EN | B | 0 / 1 / 0 / 0 / 3 | 0 / 2 / 1 / 0 / 1 | 0 / 1 / 1 / 0 / 2 |
| EN | C | 0 / 0 / 4 / 0 / 0 | 0 / 1 / 1 / 0 / 2 | 0 / 0 / 1 / 0 / 3 |
| EN | U | 1 / 0 / 1 / 2 / 0 | 1 / 0 / 0 / 1 / 2 | 0 / 2 / 0 / 0 / 2 |

### Verification record

- **Automated, in the repository.** All Python tests of that date passed. The BPI self-test, original CLI reports, both review exports, demo interactions and matcher checks passed. The Python calibration test needs Node and skips if Node is missing. This run had no skips.
- **Additional local checks.** Repeated builds produced byte-identical HTML without changing the existing review ledger or other report contents. A second scoring run produced identical JSON. A separate calculation reproduced all nine sets of accuracy, macro-F1, MANUAL, false R and confusion counts. The page contained exactly the 24 development examples and no control questions.
- **Browser automation.** Offline Chromium over `file://` at 390 and 1440 px passed keyboard selection, cancellation, stale confirmations, literal text, length limits, evidence navigation and preservation of both PS-C decisions. The assistant produced no requests, downloads or console messages. Separate CSV copies changed the result to 1 of 3, 0 of 1 and no assessable items while the BPI and ERP sections stayed independent.
- **Visual inspection.** Desktop and mobile screenshots were inspected for wrapping, readable controls and the distinction between suggestion and result. The narrow layout wraps the question above the language picker and button. Other browser engines and assistive technologies were not tested.

SHA-256 of the `--control` JSON including the final newline on macOS with the versions above is `81137237d8b39b6f87192c578809dd91d1ac76cf0bf3384f2ddf75a9a4429b9c`.
