# ProcessShift

**Test a purchasing rule on past data before you enforce it.**

A common control in accounts payable is "no goods receipt, no invoice". Switch it on in an ERP and some invoices that used to go through will stop. ProcessShift replays a purchase history against the new rule and shows which items would stop, for how long, and which of them a check would really need to catch.

![Replay of 251,734 purchase items with a 72 hour waiting time](docs/images/replay.png)

## What a real log shows

The replay ran on the [BPI Challenge 2019](https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1) log, a public purchase history of one company with 1,595,923 events and 251,734 purchase order items.

| If early invoices wait | Still without a receipt | Exceptions a check still reaches in time |
| --- | ---: | ---: |
| No wait, block at once | 13,883 | 14 of 14 |
| 24 hours | 7,656 | 13 of 14 |
| 72 hours | 3,901 | 13 of 14 |
| 7 days | **902** | **13 of 14** |

- A **goods receipt** is the warehouse record that a delivery arrived. An early invoice is one registered before it. There were 13,883, or 7.5% of the 186,136 items with a clear order of events.
- An **exception** is an early invoice that was cleared before the goods receipt was recorded. Cleared means closed in the books, normally because it was paid. There were only 14.
- So a hard block would stop 13,883 items to catch 14. Waiting 7 days before asking someone to check leaves 94% fewer items and still reaches 13 of the 14.

This is a look back at recorded timestamps in one log. It is not a client deployment and it does not measure savings. [Method and limits](docs/findings.md)

## Try it

**[Open the live demo](https://13i4notbih-rgb.github.io/process-shift/).** Nothing to install. To run the same page locally with Python 3.11 or newer:

```sh
python3 -B site/build.py
python3 -m http.server -d out/site 8080   # open http://127.0.0.1:8080
```

This is the screen above with the 13,883 real early items.

**The full service.** Docker with Compose.

```sh
python3 -B scripts/demo_env.py     # random credentials in .env, ignored by Git
docker compose up --build --wait
# open http://127.0.0.1:8000/operator/#history and sign in with PS_A_TOKEN from .env
```

It starts PostgreSQL, the API and a worker with a small synthetic history. Without Docker, `python3.12 -B integration/service/stand.py start` runs the same service with a private PostgreSQL on macOS or Linux. [Import the full log](docs/findings.md#reproduce-it)

## How it is built

```mermaid
flowchart LR
  log[Event log<br/>XES] --> imp[Importer<br/>one transaction]
  imp --> db[(PostgreSQL 16<br/>row-level security)]
  ui[Operator screen] --> api[FastAPI<br/>v1 and v2]
  api --> db
  db -- "leased jobs" --> worker[Worker]
  worker --> calc[Isolated<br/>calculation process]
  worker -- "publish once" --> db
```

- **Companies are separated in the database.** Row-level security is forced on every table with company data. Another company's run looks the same as one that does not exist.
- **Each service has its own database role.** The importer can add a new history but cannot change a published one. The worker can only call four queue functions.
- **A retry does not create a second run.** The same key and body return the same run, even if the first response was lost.
- **A crashed or stuck worker does not corrupt a result.** Its lease expires, another worker takes over, and PostgreSQL rejects anything the first one sends late.
- **The queue is tested on a small fixed sample.** Simulation runs use a 10-item training log, which keeps every failure test exact. The historical replay handles the full log.
- **Unclear data is never guessed.** 50,056 items had an unclear history. They are counted and shown, but never added to the queue.

Python 3.12, FastAPI, Pydantic, psycopg 3, PostgreSQL 16, plain JavaScript with a strict content security policy, Playwright and axe. [Architecture and decisions](docs/architecture.md)

## How it is checked

| Suite | Tests | What it runs against |
| --- | ---: | --- |
| Rules, reports, repair and intent search | 88 | Python standard library only |
| HTTP contract and history API | 32 | ASGI, PostgreSQL |
| Storage and worker | 34 | PostgreSQL, real processes |
| Failure and recovery | 15 | HTTP, PostgreSQL, killed and frozen processes |
| Screens and static demo | 24 | Chromium with axe accessibility scans |

A separate browser scenario runs the whole path against PostgreSQL, including a response lost after commit. Expected totals come from a [second implementation](acceptance/history/reference.py) that shares no code with the product and agrees with it on the full log. On one laptop the full log imported in 35 to 79 seconds over three runs, and the four-window summary had a p95 below 20 ms over HTTP. [Evidence and measurements](docs/testing.md)

```sh
python3.12 -B integration/service/stand.py test --browser
```

## Tested against a real ERP

A second rule, `RECEIPT_LINK/v1`, predicts whether ERPNext will accept a draft invoice. It was tested in GitHub Actions on a disposable ERPNext 16.63.0 site with five synthetic invoices. Checking only that a receipt exists predicted 4 of 5 outcomes. Checking the links between document lines predicted all 5. The missed case was then repaired after a simulated approval, and a retry created no duplicate. [ERPNext experiment](docs/erpnext.md)

## Repository

| Path | Contents |
| --- | --- |
| [`starter/`](starter), [`processshift/`](processshift) | The two rules, offline reports and the approval step |
| [`service/`](service) | API, worker, storage, migrations and history import |
| [`ui/`](ui), [`site/`](site) | Operator screens and the static demo |
| [`lab/`](lab) | ERPNext experiment |
| [`acceptance/`](acceptance), [`integration/`](integration) | Independent expected results, failure tests and the local stand |
| [`question_search/`](question_search) | Text matching that suggests a report for a question, [measured on 32 control questions](docs/intent-assistant.md) |

## License

Code: [MIT](LICENSE). Demo data is derived from B. F. van Dongen, *BPI Challenge 2019*, 4TU.ResearchData, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). It was classified, filtered to early invoices and pseudonymised.
