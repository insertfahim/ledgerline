# ledgerline

**A correctness-first double-entry payments ledger: balanced, immutable, idempotent and
safe under concurrency, with every invariant enforced in code and again in PostgreSQL.**

[![CI](https://github.com/insertfahim/ledgerline/actions/workflows/ci.yml/badge.svg)](https://github.com/insertfahim/ledgerline/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Checked with mypy](https://img.shields.io/badge/mypy-strict-blue.svg)](https://mypy-lang.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

**▶ Live API:** [ledgerline-wcjx.onrender.com/docs](https://ledgerline-wcjx.onrender.com/docs) (interactive OpenAPI docs; free tier runs API + outbox worker in one container via `docker/start-demo.sh`, and the first request after idle can take ~50s)

FastAPI, SQLAlchemy 2 (async, asyncpg), PostgreSQL 16, Redis Streams, Alembic,
pydantic v2, structlog, Prometheus, pytest with Hypothesis and testcontainers.

## What it guarantees

| Guarantee | How |
|---|---|
| Every entry balances per currency | Validated in the domain layer; a **deferred constraint trigger** rejects unbalanced entries at COMMIT |
| History is immutable | Append-only triggers on entries and postings; corrections are reversals and refunds |
| No overdrafts, no lost updates | Ordered row locks under READ COMMITTED + DB `CHECK (balance - held >= 0)` |
| No deadlocks between transfers | One global lock order (accounts by id) |
| Retries take effect exactly once | Idempotency key committed **in the same transaction** as the money movement |
| Events are never lost or invented | Transactional outbox, at-least-once relay, consumer inbox de-duplication |
| Drift is detected | Snapshot reconciliation: balances sum to zero per currency, caches match postings |
| Money is exact | Integer minor units only; floats, strings and booleans rejected at the API |

## Architecture

```mermaid
flowchart LR
    client([Client]) -- "HTTP + Idempotency-Key" --> api

    subgraph api [API: FastAPI, N uvicorn workers]
        routes[routes / schemas] --> services[services<br/>posting engine, holds,<br/>idempotency, reconciliation]
        services --> repos[repositories<br/>SQLAlchemy Core]
    end

    repos -- "one transaction:<br/>idempotency key + locks + balances +<br/>entry + postings + outbox row" --> pg[(PostgreSQL<br/>triggers + constraints)]

    subgraph worker [Worker]
        relay[outbox relay]
        sweeper[hold expiry]
        recon[reconciliation]
        purge[retention]
    end

    pg -- "FOR UPDATE SKIP LOCKED" --> relay
    relay -- XADD --> redis[(Redis Stream<br/>ledgerline.events)]
    redis -- XREADGROUP --> consumer[consumers<br/>inbox dedup]
    sweeper --> pg
    recon -- "REPEATABLE READ snapshot" --> pg
    api -. /metrics .-> prom[(Prometheus)]
    worker -. :9100/metrics .-> prom
```

Layering: `api` (HTTP) to `service` (use cases, transaction boundary) to `repository`
(SQL) to `domain` (pure rules, no I/O). Every balance change goes through one function,
[`service/ledger.py: post_entry`](src/ledgerline/service/ledger.py). Details are in
[docs/DESIGN.md](docs/DESIGN.md).

## Features

- **Accounts** in any of 13 ISO 4217 currencies, with the correct minor-unit exponents
  (JPY 0, USD 2, KWD 3). System accounts may be allowed to go negative.
- **Journal entries**: transfers, or arbitrary multi-leg, multi-currency entries (FX,
  fees, splits) that must balance per currency.
- **Two-phase payments**: authorize (hold), then capture (full or partial; the remainder
  is released) or void. Holds can expire and a background sweeper releases them.
- **Refunds** (partial, cumulative, capped) and **reversals** (once per entry,
  exclusive with refunds).
- **Point-in-time balances** recomputed from immutable postings: `GET
  /v1/accounts/{id}/balance?as_of=...`.
- **Idempotency** on every mutating endpoint: request fingerprinting, stored responses,
  `409` on key reuse with a different payload, safe under concurrent duplicates.
- **Transactional outbox**, Redis Streams publisher (pluggable), and a consumer with
  transactional de-duplication. Includes an example audit-log consumer.
- **Reconciliation** job, API endpoint and CLI (`ledgerline-reconcile` exits 1 on drift).
- **Operations**: `/healthz`, `/readyz`, Prometheus `/metrics` (multi-process aware),
  JSON structured logs with request ids, OpenAPI docs at `/docs`, env-based config.

## Quickstart

Requires Docker.

```bash
git clone https://github.com/insertfahim/ledgerline.git && cd ledgerline
make up        # postgres, redis, migrations, api (:8000) and worker (:9100)
open http://localhost:8000/docs
```

Run the full test suite (it starts throwaway Postgres and Redis containers):

```bash
make test
```

Other targets: `make lint`, `make typecheck`, `make check` (all three), `make load`,
`make down`. Run `make help` for the list.

## API examples

```bash
key() { uuidgen; }   # any unique string per attempt
api=http://localhost:8000

# A system account representing money outside the ledger, and a customer wallet
world=$(curl -s -X POST $api/v1/accounts -H "Idempotency-Key: $(key)" \
  -H 'Content-Type: application/json' \
  -d '{"name":"external:USD","currency":"USD","allow_negative":true}' | jq -r .id)
alice=$(curl -s -X POST $api/v1/accounts -H "Idempotency-Key: $(key)" \
  -H 'Content-Type: application/json' -d '{"name":"alice","currency":"USD"}' | jq -r .id)
bob=$(curl -s -X POST $api/v1/accounts -H "Idempotency-Key: $(key)" \
  -H 'Content-Type: application/json' -d '{"name":"bob","currency":"USD"}' | jq -r .id)

# Deposit 50.00 USD (amounts are integer cents)
curl -s -X POST $api/v1/transfers -H 'Idempotency-Key: deposit-001' \
  -H 'Content-Type: application/json' \
  -d "{\"source_account_id\":\"$world\",\"destination_account_id\":\"$alice\",\"amount\":5000,\"currency\":\"USD\"}"

# Retry with the same key: same response, no second deposit
curl -si -X POST $api/v1/transfers -H 'Idempotency-Key: deposit-001' \
  -H 'Content-Type: application/json' \
  -d "{\"source_account_id\":\"$world\",\"destination_account_id\":\"$alice\",\"amount\":5000,\"currency\":\"USD\"}" \
  | grep -i idempotent-replayed          # -> idempotent-replayed: true

# Authorize 20.00, capture 15.00 (the other 5.00 is released)
hold=$(curl -s -X POST $api/v1/holds -H "Idempotency-Key: $(key)" \
  -H 'Content-Type: application/json' \
  -d "{\"source_account_id\":\"$alice\",\"destination_account_id\":\"$bob\",\"amount\":2000,\"currency\":\"USD\"}" | jq -r .id)
capture=$(curl -s -X POST $api/v1/holds/$hold/capture -H "Idempotency-Key: $(key)" \
  -H 'Content-Type: application/json' -d '{"amount":1500}' | jq -r .capture_entry_id)

# Refund 5.00 of the capture
curl -s -X POST $api/v1/entries/$capture/refunds -H "Idempotency-Key: $(key)" \
  -H 'Content-Type: application/json' -d '{"amount":500}'

curl -s $api/v1/accounts/$alice     # balance 4000, held 0, available 4000
curl -s $api/v1/reconciliation      # {"ok": true, "currency_totals": {"USD": 0}, ...}
```

Errors use one envelope, `{"error": {"code": "insufficient_funds", "message": "..."}}`.
Codes are stable: `insufficient_funds`, `unbalanced_entry`, `currency_mismatch`,
`account_not_found`, `invalid_hold_state`, `hold_expired`, `already_reversed`,
`refund_exceeds_remaining`, `idempotency_key_reused`, `validation_failed`, `busy` (503).

## Design decisions and tradeoffs

| Decision | Why | Cost |
|---|---|---|
| **Pessimistic locks** (`SELECT ... FOR NO KEY UPDATE`, ordered by id) under **READ COMMITTED** | Hot accounts make conflicts common; waiting in line beats optimistic retry storms or SERIALIZABLE aborts | A hot account is limited to about 200 writes/s (lock hold time) |
| **FIFO advisory lock** per account before the row lock | Row-lock waiters lose their place on every new tuple version; this caused 2.5 to 3.6 s p99 starvation | One extra round trip per transfer |
| **Idempotency key in the business transaction** | No window where the effect is committed but the response is not; duplicates serialize on the unique index | Concurrent duplicates hold a connection while they wait |
| **Business rejections are replayed** | A key names one attempt; one key never yields two outcomes | Client must use a new key after topping up |
| **Cached balance + reconciliation** | O(1) funds check inside the lock window | The cache can drift if bypassed, which reconciliation detects |
| **Signed amounts** (+ credit / - debit) | Global invariant is `SUM = 0` per currency | Readers must know the convention (documented in the API) |
| **Transactional outbox + polling relay** | No dual-write gap; Redis can be down without affecting writes | At-least-once delivery, so consumers must de-duplicate (provided) |
| **Invariants in the DB as well** | Bugs, migrations and manual SQL cannot corrupt the ledger | Trigger cost at COMMIT |

The full reasoning and the alternatives considered are in [docs/DESIGN.md](docs/DESIGN.md).

## Performance

Measured with [`scripts/loadtest.py`](scripts/loadtest.py): a closed loop of N
concurrent aiohttp clients, a fresh `docker compose` stack each time, default INFO JSON
logging. Machine: Apple M4 (10 cores, 16 GB), Docker Desktop, PostgreSQL 16.16, with
the load generator on the same machine. Every request is a full transfer: idempotency
claim, locks, funds check, balance update, entry + 2 postings, outbox row, stored
response, COMMIT with trigger checks. Each run ended with reconciliation `ok=True` and
`USD` summing to 0.

| API processes | scenario | clients | requests | ok req/s | p50 ms | p95 ms | p99 ms | errors |
|---|---|---|---|---|---|---|---|---|
| 1 | disjoint transfers | 32 | 5,000 | 273 | 110.4 | 175.0 | 268.5 | 0 |
| 1 | hot-account transfers | 32 | 5,000 | 222 | 132.5 | 189.8 | 220.1 | 0 |
| 1 | idempotent replays | 32 | 5,000 | 858 | 35.5 | 49.7 | 67.7 | 0 |
| 4 | disjoint transfers | 64 | 10,000 | 800 | 85.7 | 118.4 | 139.1 | 0 |
| 4 | hot-account transfers | 64 | 10,000 | 160 | 369.0 | 621.5 | 768.0 | 0 |
| 4 | idempotent replays | 64 | 10,000 | 1,433 | 44.1 | 86.7 | 126.8 | 0 |

*disjoint*: each client moves money between its own pair of accounts. *hot-account*:
every client debits the same account (worst-case contention). *replay*: the same
completed idempotency key, over and over.

What the numbers show:

- **The API process is the bottleneck for disjoint traffic.** With 1 process, uvicorn
  used 100% of a core while Postgres used about 40%. With 4 processes, the API used
  about 4.3 cores and Postgres about 1.5. Going from 1 to 4 processes gave about 2.9x
  (the 4-process runs also used 64 clients instead of 32).
- **A hot account is bounded by serialized lock hold time, not CPU.** More API
  processes do not help; they only add waiters, which is why p50 rises. The fix is in
  the data model (sub-accounts or batching), described in DESIGN section 12.
- **Hot-account fairness fix, measured during development** (1 process, 32 clients,
  repeated runs). Before advisory locks: 173 to 247 req/s, p99 2,482 to 3,597 ms, and
  in one run 14 requests hit `statement_timeout`. After: 196 to 222 req/s, p99 220 to
  362 ms, no errors. The median rose (everyone now waits in a fair queue) and the tail
  collapsed.
- These are single-machine numbers with client, API and database sharing 10 cores
  through Docker Desktop. They show relative behaviour, not production capacity.

Reproduce with `make up && make load` (or `API_WORKERS=1 make up`).

## Testing strategy

89 tests: 35 unit and property tests that need no Docker, and 54 integration tests
against real PostgreSQL 16 and Redis 7. The integration tests use testcontainers
locally and service containers in CI.

- **Property-based** (Hypothesis, [`tests/property`](tests/property)): random balanced
  multi-currency entries always validate; perturbing any leg is always rejected;
  balances across any sequence of entries sum to zero per currency; reversal restores
  every balance; money arithmetic equals integer arithmetic.
- **Database invariants** ([`test_db_invariants.py`](tests/integration/test_db_invariants.py)):
  raw SQL that bypasses the app is rejected (unbalanced entry, entry without postings,
  UPDATE or DELETE of history, overdraft, currency mismatch).
- **Concurrency** ([`test_concurrency.py`](tests/integration/test_concurrency.py)):
  - 600 random parallel transfers across 20 wallets: no negative balance, total
    conserved, reconciliation clean.
  - 100 parallel debits of 30 from a balance of 1,000: exactly 33 succeed.
  - 300 opposing A->B / B->A transfers: zero deadlocks. Making the code lock per leg in
    leg order makes this test fail.
  - 20 racing capture/void calls on one hold: exactly one wins.
  - 15 parallel refunds: never more than the original amount.
  - A hold authorization does not wait on a concurrent write to the destination account.
- **Idempotency**: replay, payload conflict, stored rejections, and 25 simultaneous
  duplicates yielding exactly one entry.
- **Outbox**: atomic event writes, broker outage and retry, Redis Stream ordering,
  consumer dedup after a simulated relay crash, re-reading unacked messages after a
  consumer crash.
- **HTTP end to end** through the real app, plus migration and model drift detection
  (`alembic` autogenerate diff must be empty) and lock-timeout to 503 mapping.

```bash
make test-unit                       # no Docker needed
make test                            # everything
LEDGERLINE_TEST_DATABASE_URL=... LEDGERLINE_TEST_REDIS_URL=... pytest   # existing servers
```

## Project layout

```
src/ledgerline/
  domain/        money, entries (balancing rule), holds (state machine), errors, records
  repository/    SQLAlchemy Core data access: accounts (lock ordering), entries, holds,
                 idempotency, outbox, inbox
  service/       ledger posting engine, transfers/refunds/reversals, holds, idempotency,
                 reconciliation, maintenance, UnitOfWork (transaction + retry)
  api/           app factory, routes, schemas, error mapping, observability middleware
  outbox/        relay, publishers (Redis Streams, in-memory), de-duplicating consumer
  worker.py      relay, hold expiry, reconciliation, retention loops
  cli.py         ledgerline-reconcile, ledgerline-consume
migrations/      Alembic: schema, triggers, constraints
tests/           unit, property, integration
scripts/         loadtest.py
docs/            DESIGN.md, INTERVIEW_NOTES.md
```

## Configuration

All settings are environment variables with the `LEDGERLINE_` prefix
([`config.py`](src/ledgerline/config.py)); see [`.env.example`](.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `LEDGERLINE_DATABASE_URL` | `postgresql+asyncpg://ledgerline:ledgerline@localhost:5432/ledgerline` | Postgres DSN |
| `LEDGERLINE_REDIS_URL` | `redis://localhost:6379/0` | Event stream |
| `LEDGERLINE_DB_POOL_SIZE` / `_MAX_OVERFLOW` | 20 / 10 | Per-process pool |
| `LEDGERLINE_DB_LOCK_TIMEOUT_MS` / `_STATEMENT_TIMEOUT_MS` | 5000 / 15000 | Fail fast with 503 |
| `LEDGERLINE_MAX_TRANSACTION_RETRIES` | 3 | Deadlock or serialization retries |
| `LEDGERLINE_IDEMPOTENCY_RETENTION_HOURS` | 24 | Key and outbox retention |
| `LEDGERLINE_RECONCILE_INTERVAL_S` | 60 | Reconciliation cadence |
| `WEB_CONCURRENCY` (compose: `API_WORKERS`) | 4 | uvicorn worker processes |

## Roadmap and known limitations

Known limitations:

- **No authentication or multi-tenancy.** Idempotency keys and accounts are global.
  Production would scope keys per client and add authZ.
- **Hot accounts top out around 200 writes/s** on this hardware (one row, serialized).
  Sub-account splitting or batching is designed (DESIGN section 12) but not implemented.
- **Point-in-time balances use transaction start time** (`now()`). A query for "now"
  can miss an entry stamped slightly earlier that commits later. Historical queries are
  stable.
- **Outbox ordering**: per account with one relay, but not global, and not per account
  with several relays.
- **Consumer**: no dead-letter queue (a poison message is retried indefinitely), and no
  `XAUTOCLAIM` takeover of messages held by a dead consumer with a different name.
- **Reconciliation is a full scan**; at scale it would be incremental or per partition.
- **The outbox is polled**; CDC (logical decoding) would cut latency and load.
- **Prometheus multi-process mode** does not prune files of dead uvicorn workers.
- Only a single Postgres primary; no sharding, replicas or partitioning yet.

Roadmap: tenant-scoped API keys; Kafka publisher; DLQ and `XAUTOCLAIM`; hot-account
sub-ledgers; time-partitioned postings with balance snapshots; account statements with
cursor pagination.

## License

[MIT](LICENSE)
