# Architecture and decisions

## Two paths

**Simulation (v1).** This path shows the queue and its recovery on a fixed training log with 10 items. The database accepts only that sample. An analyst confirms a rule and starts a run. The API stores the run and its job in one transaction and answers `202`. A worker leases the job, calculates it in a separate process and publishes the summary, the decisions and the audit entry together.

**Historical replay (v2).** An importer reads an event log once and stores one row per item. The API answers from those rows. Nothing is recalculated when someone changes the waiting time.

```mermaid
sequenceDiagram
  participant UI as Operator
  participant API
  participant DB as PostgreSQL
  participant W as Worker
  UI->>API: POST /v1/runs with an idempotency key
  API->>DB: run + job + audit, one transaction
  API-->>UI: 202 and run ID
  W->>DB: claim (SKIP LOCKED, 60 s lease)
  W->>W: calculate in a separate process
  W->>DB: renew every 15 s
  W->>DB: publish if owner, attempt and lease still match
  UI->>API: GET run, decisions, audit
```

## Decisions

| Decision | Reason | Cost |
| --- | --- | --- |
| Queue in PostgreSQL, no message broker | A run and its job commit together, so neither can exist alone | Workers poll the database |
| Leases with an attempt number | A worker that was paused and wakes up late cannot overwrite a newer result | Recovery waits until the lease expires |
| Calculation in its own process | A stuck calculation can be stopped after 120 s without restarting the worker | About 2 ms to start each one, about 30 ms after an idle period |
| Forced row-level security | A forgotten filter in a query returns no foreign rows | The company must be set in every transaction |
| One database role per service | A fault in the importer cannot touch runs or the audit log | More setup |
| Import in one transaction, then closed | A reader sees a whole dataset or none, and it never changes afterwards | A failed import starts again from the beginning |
| Gaps stored as whole microseconds | Rounded hours would move items across a threshold | Conversion for display |
| Signed page cursors | A cursor only works for the same company, dataset and filter | Cursors stop working when the service gets new keys |
| Same screen for service and static demo | One implementation to test. A test compares their numbers with the reference | The data source is passed in as a function |

## Access

| Role | Can do |
| --- | --- |
| `ps_migrate` | Owns the schema |
| `ps_api` | Read its company's rows, create runs |
| `ps_worker` | Call `claim`, `renew`, `fail` and `publish` |
| `ps_import` | Add a new history. A trigger rejects additions to a published one. No update, no delete, no access to runs or audit |

The bearer token decides the company and the user's role. A missing run and another company's run both return `404`. The screen keeps the token in memory only. Its content security policy blocks inline scripts and other origins.

## API

| Route | Purpose |
| --- | --- |
| `POST /v1/runs` | Start a run. The same key and body return the same run, a different body returns `409` |
| `GET /v1/runs/{id}`, `/cases`, `/cases/{case}`, `/audit` | Status, decisions, source events and history |
| `GET /v2/history/{dataset}/summary`, `/curve` | Totals and the effect of each waiting time |
| `GET /v2/history/{dataset}/escalations`, `/received`, `/cleared-first`, `/cases/{case}` | The items behind each number |

Contracts: [`openapi.json`](../service/contracts/openapi.json) for v1 and `/v2/openapi.json` on a running service.

## Not included

Single sign-on, user management, retention rules, monitoring, backups and deployment to several nodes. The three identities are fixed local tokens. The process isolation protects against faults, not against untrusted code.
