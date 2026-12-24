# ProcessShift

**Test a purchasing rule on past data before you enforce it.**

Many companies want the rule "no goods receipt, no invoice". Switch it on in an ERP system, and some purchases that used to go through will stop. ProcessShift replays past purchases against this rule. It shows how many items would have been held, for how long, and which of them were cleared before the goods arrived.

**[Open the live demo](https://za9oruiko.github.io/process-shift/)** (nothing to install)

![Replay of 251,734 purchase items with a waiting time of 72 hours](docs/images/replay.png)

## The result on real data

The [BPI Challenge 2019](https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1) log is the public purchase history of one company: 1.6 million events, 251,734 purchase items. In 13,883 of them the invoice came before the goods. Only 14 of these were cleared, which normally means paid, before the goods had arrived.

| If an early invoice may wait | Items to check | Of the 14, caught in time |
| --- | ---: | ---: |
| not at all | 13,883 | 14 |
| 24 hours | 7,656 | 13 |
| 72 hours | 3,901 | 13 |
| **7 days** | **902** | **13** |

So a hard block would stop 13,883 items to catch 14. A check after 7 days cuts the list by 94% and still catches 13. [Method and limits](docs/findings.md)

## How it works

```mermaid
flowchart LR
  log[Event log] --> imp[Importer] --> db[(PostgreSQL)]
  ui[Screen] --> api[FastAPI] --> db
  db -- jobs --> worker[Worker] -- results --> db
```

The numbers above come from the importer. It reads the log once, and after that the screen answers from the database. The queue and the worker run on a small sample of 10 items. They show how a calculation gets through crashes and lost answers.

- **Companies are kept apart by the database.** Row-level security is on for every table with company data, so a forgotten filter in a query shows nothing foreign.
- **A repeated request does not start a second run,** even if the first answer got lost.
- **A worker may crash.** Its job goes to another worker, and PostgreSQL refuses whatever the first one sends too late.
- **Unclear data is not guessed.** 50,056 items have an unclear history. They are counted and shown, but not judged.

More in [Architecture and decisions](docs/architecture.md).

## Run it

```sh
python3 service/demo_env.py          # random passwords in .env
docker compose up --build --wait
```

Open http://127.0.0.1:8000/operator/#history and sign in with `PS_A_TOKEN` from `.env`. It starts with a small made-up history. [Replay the full log, without Docker](docs/findings.md#reproduce-it)

## Tests

169 tests run on every push, against a real PostgreSQL and in a real browser. They kill and freeze workers, stop the database and cut off answers. The numbers above are also calculated by a [second program](tests/history/reference.py) that shares no code with the first. [What is tested](docs/testing.md)

A separate experiment used a real ERPNext 16 and five made-up invoices: will the system accept them? A check of the links between order, receipt and invoice predicted all five outcomes. [The experiment](docs/erpnext.md)

## Folders

| Folder | Contents |
| --- | --- |
| [`processshift`](processshift) | The rule, and the replay of a log |
| [`service`](service) | API, worker, database, import |
| [`ui`](ui), [`site`](site) | The screens and the public demo |
| [`erpnext_lab`](erpnext_lab) | The experiment with ERPNext |
| [`tests`](tests) | Tests of the whole system, and the second calculation |

## Limits

One rule, one log, one company, looking back. The log says when something was recorded, not when it happened. This is a personal project and not in use at a company.

## License

[MIT](LICENSE). The demo data comes from B. F. van Dongen, *BPI Challenge 2019*, 4TU.ResearchData, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). It was classified, reduced to early invoices and pseudonymised.
