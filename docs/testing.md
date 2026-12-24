# Tests and measurements

## Run them

macOS or Linux with Python 3.12. The browser suites also need Node.js 22 or newer. On Linux ARM64 set `PS_PG_BIN` to a folder with `postgres` and `initdb`. The first run downloads pinned packages, PostgreSQL and Chromium into `out/`.

```sh
python3.12 -B -m unittest discover                          # no packages needed
python3.12 -B tests/service/stand.py test --browser   # everything else
```

## What the suites prove

| Suite | Tests | Runs against |
| --- | ---: | --- |
| Rule, log reader, replay, ERPNext predictions and repair | 64 | Python standard library only |
| HTTP contract and history API | 32 | ASGI, PostgreSQL |
| Storage and worker | 34 | PostgreSQL, real processes |
| Failure and recovery | 15 | HTTP, PostgreSQL, killed and frozen processes |
| Screens and static demo | 24 | Chromium with axe accessibility scans |

A separate browser scenario runs the whole path against PostgreSQL, including a response lost after commit.

| Area | Checked behaviour |
| --- | --- |
| Rule | Totals match a [reference that shares no code with the product](../tests/history/reference.py) on a synthetic log and on the full BPI 2019 log |
| Isolation | Another company cannot read runs, history or use a foreign cursor. Rows are invisible without a company set |
| Idempotency | Ten parallel requests with one key create one run |
| Recovery | A frozen calculation, a killed worker, an expired lease and a stopped database each end in one published result or a clear failure |
| Late writes | PostgreSQL rejects results, errors and renewals from a worker that lost its lease |
| Import | A failed import leaves nothing behind. A published dataset accepts no further items. Labels outside the fixed vocabulary are not stored |
| Screens | Keyboard use, 390 and 1440 px, slow network, HTTP errors, no partial export, axe scans |
| Static demo | Every published number is recalculated from the committed data. The page makes no request to another origin |

## Historical replay

Three runs with the full log, one client, 300 requests per route after 20 warm-up requests. macOS on ARM64 with 10 CPUs, Python 3.12.13, PostgreSQL 16.2. The laptop was in normal use during the runs, so the spread is wide. [Raw results](measurements.json)

| | Result |
| --- | ---: |
| Import of 1,595,923 events | 35, 38 and 79 s |
| Peak memory of the importer | 78–91 MB |
| Table and indexes | 111 MB |

| HTTP request | p50 | p95 |
| --- | ---: | ---: |
| Summary with four waiting times | 14.0–16.9 ms | 15.5–18.9 ms |
| Curve with 29 points | 51.5–65.7 ms | 54.8–175.5 ms |
| First page of a list | 1.2–1.5 ms | 2.8–3.8 ms |
| One item with its events | 1.0–1.4 ms | 2.1–3.2 ms |

Repeat it with the Python from `out/backend-v1/env-*/bin/`.

```sh
python -B -m tests.service.measure_history ~/Downloads/BPI_Challenge_2019.xes
```

## Queue and worker

| 100 jobs, sent by 10 clients at the same time | Jobs per second | 95% done within |
| --- | ---: | ---: |
| One worker | 136 | 64 ms |
| Two workers | 138 | 60 ms |

These are medians of five runs on the same laptop on 24 December 2026. [Raw results](measurements.json). Repeat them with `python -B tests/load/measure.py`. On one laptop a second worker adds little speed. It is there so that the work goes on when the first one dies.

At the normal timings a calculation of 65 seconds finished on its first attempt, after four lease renewals. A frozen one was stopped after 120 seconds, and the same worker completed the retry under the same run ID. Repeat it with `python -B -m tests.service.observe`, which takes about three minutes.

## Not tested

Load on several machines, Windows, Safari, Firefox, physical phones and screen readers. All timings come from one laptop and small samples.
