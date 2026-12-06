# ledgerline design

This document explains what ledgerline guarantees, how the guarantees are enforced, and
which alternatives were rejected and why. The code is the final authority; file paths
are given so each claim can be checked.

## 1. Goals and non-goals

**Goals**

1. **Money is never created or destroyed by accident.** Every journal entry balances per
   currency, and the sum of all balances in a currency is always exactly zero.
2. **History is immutable.** Entries and postings are append-only. Corrections are new
   entries (reversals, refunds), never edits.
3. **No lost updates and no overdrafts under concurrency.** Any number of parallel
   requests against the same accounts produce the same result as some serial order.
4. **Exactly-once effects for retried requests.** A client may retry any mutating call
   with the same `Idempotency-Key` and the effect happens once.
5. **Reliable event publication.** Every committed ledger change emits a domain event,
   delivered at least once, with no dual-write gap.
6. **Detectable drift.** A reconciliation job proves the invariants hold and reports
   precisely where they do not.

**Non-goals (deliberately out of scope)**

- Authentication, authorization and multi-tenancy (keys and accounts are global).
- FX rate sourcing. Multi-currency entries are supported, but the caller supplies the
  amounts in each currency.
- Horizontal sharding. The design notes how it would shard (section 10); the code runs
  against one Postgres primary.
- Account statements, pagination APIs or reporting beyond point-in-time balance.

## 2. Data model

```mermaid
erDiagram
    accounts ||--o{ postings : "has"
    journal_entries ||--|{ postings : "consists of (>= 2)"
    journal_entries |o--o| journal_entries : "reverses (at most once)"
    journal_entries |o--o{ journal_entries : "refund_of"
    accounts ||--o{ holds : "source / destination"
    holds |o--o| journal_entries : "capture_entry"

    accounts {
        uuid id PK
        char3 currency
        bool allow_negative
        bigint balance "cached sum of postings"
        bigint held "sum of pending holds"
    }
    journal_entries {
        uuid id PK
        text kind
        uuid reverses_entry_id "UNIQUE"
        uuid refund_of_entry_id
        timestamptz posted_at
    }
    postings {
        bigint id PK
        uuid entry_id FK
        uuid account_id FK
        char3 currency "FK with account_id"
        bigint amount "non-zero; + credit, - debit"
        timestamptz posted_at
    }
    holds {
        uuid id PK
        bigint amount
        text status "pending|captured|voided|expired"
        bigint captured_amount
        timestamptz expires_at
    }
```

Supporting tables: `idempotency_keys` (key, request fingerprint, stored response),
`outbox` (events awaiting publication) and `processed_events` (consumer inbox).
Schema: `migrations/versions/0001_initial_schema.py`; models: `src/ledgerline/db/models.py`.

**Money representation.** Every amount is a signed 64-bit integer count of the
currency's minor unit (cents, yen, fils). The API rejects floats, strings and booleans
(`Field(strict=True)`), and the currency allow-list records each currency's exponent
(`JPY` 0, `USD` 2, `KWD` 3) for display only. Overflow beyond `BIGINT` is rejected in
code before it can reach the database.

**Sign convention.** A posting's `amount` is positive for a credit and negative for a
debit, and an account's balance is the sum of its postings. One rule for every account
type makes the global invariant a plain `SUM(balance) = 0` per currency. A customer
wallet's balance goes up when it is credited. A system account that represents money
outside the ledger (for example `external:USD`) carries `allow_negative = true` and goes
negative as it funds wallets.

**Cached balance.** `accounts.balance` is a denormalised running total, updated in the
same transaction as the postings. It makes the funds check O(1). The postings stay the
source of truth, and reconciliation verifies the cache against them.

## 3. Invariants and where they are enforced

Each invariant is checked in the service layer, so a violation becomes a clear 4xx
error. Most are enforced again by the database, which is the last line of defence
against bugs, future code paths and manual `psql` sessions.

| Invariant | Application | Database |
|---|---|---|
| Entry balances per currency | `domain.entries.validate_entry` | deferred constraint trigger `postings_balanced` (checked at COMMIT) |
| Entry has at least 2 postings | `validate_entry` | deferred trigger `journal_entries_have_postings` |
| Entries and postings are immutable | no update or delete code paths exist | `BEFORE UPDATE OR DELETE` triggers raise |
| Posting currency = account currency | `service.ledger.lock_and_verify` | composite FK `(account_id, currency) -> accounts(id, currency)` |
| No overdraft | `service.ledger.check_funds` under row lock | `CHECK (allow_negative OR balance - held >= 0)` |
| Posting amount non-zero | `PostingSpec.__post_init__` | `CHECK (amount <> 0)` |
| Reversed at most once | lock original entry, check | `UNIQUE (reverses_entry_id)` |
| Refunds <= original amount | lock original entry, sum refunds | (application only) |
| Hold transitions only from `pending` | `domain.holds.ensure_*` under row lock | `CHECK status IN (...)`, `captured_amount <= amount` |

The balance trigger is **deferred**: it runs at COMMIT, after the entry row and all its
postings have been inserted, and rejects the whole transaction if any currency group
does not sum to zero. `tests/integration/test_db_invariants.py` writes plain SQL that
bypasses the application, to prove these constraints fire.

## 4. Architecture

```
api/         FastAPI routes, pydantic schemas, error envelope, ASGI middleware
service/     use cases: ledger posting engine, transfers, holds, idempotency,
             reconciliation, retention; UnitOfWork = transaction + retry boundary
repository/  SQLAlchemy Core statements; never commits
domain/      pure rules and immutable records: Money, PostingSpec, hold states, errors
outbox/      relay (DB -> broker), publishers, de-duplicating stream consumer
worker.py    background loops: relay, hold expiry, reconciliation, retention
```

Dependencies point inward. The domain layer imports nothing from other layers, and the
repositories know nothing about HTTP. A service function receives an `AsyncSession`
and runs entirely inside a transaction that the caller (`UnitOfWork.run`) owns. That
makes every use case atomic and safe to re-run on retry.

All balance changes go through one function, `service.ledger.post_entry`:

```
validate_entry(legs)                    # pure, before any I/O
lock_and_verify(accounts)               # advisory + row locks, existence, currency
check_funds(deltas, held deltas)        # against the locked, current rows
apply_changes(deltas)                   # one UPDATE ... FROM (VALUES ...)
insert_entry(entry, postings)           # append-only
enqueue outbox event                    # same transaction
```

### Request lifecycle (transfer with an idempotency key)

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API (FastAPI)
    participant P as PostgreSQL
    C->>A: POST /v1/transfers (Idempotency-Key: k)
    A->>P: BEGIN (READ COMMITTED)
    A->>P: INSERT idempotency_keys(k, fingerprint) ON CONFLICT DO NOTHING
    alt key already exists
        P-->>A: no row (waits first if k is still in flight)
        A->>P: SELECT stored response
        A-->>C: replay stored response (or 409 if fingerprint differs)
    else key claimed
        A->>P: SAVEPOINT
        A->>P: pg_advisory_xact_lock(...) per account (key order)
        A->>P: SELECT accounts ... ORDER BY id FOR NO KEY UPDATE
        A->>A: check funds
        A->>P: UPDATE accounts (balances), INSERT entry, postings, outbox
        A->>P: RELEASE SAVEPOINT; UPDATE idempotency_keys SET response
        A->>P: COMMIT (deferred balance trigger runs here)
        A-->>C: 201 Created
    end
```

## 5. Concurrency control

**Choice: pessimistic row locks under READ COMMITTED, with a single global lock order.**

Every code path that changes balances locks the affected account rows with
`SELECT ... ORDER BY id FOR NO KEY UPDATE` (`repository/accounts.py: lock_accounts`)
before it reads balances. Postgres places the LockRows node above the Sort, so rows
are locked in ascending id order. All multi-account operations lock in the same order,
so two transfers cannot deadlock on lock order (A->B racing B->A). The
`test_opposing_transfers_do_not_deadlock` test checks this. Making the code lock rows
one at a time in leg order makes that test fail with deadlocks (`40P01`); this was
verified during development.

Lock order across resource types: idempotency key, then the entry or hold row being
acted on (refund, reversal, capture, void), then accounts in id order. The hold expiry
sweeper locks all source accounts of a batch in one sorted call, for the same reason.

**Why READ COMMITTED and not SERIALIZABLE.** Every read that feeds an invariant is a
locking read, so it sees the latest committed version of the row and keeps others out
until COMMIT. Under READ COMMITTED each statement takes a fresh snapshot, so the funds
check after the lock sees the previous writer's committed balance. SERIALIZABLE would
add predicate-lock tracking and abort transactions with `40001` under contention.
Clients would then retry, and on a hot account the abort rate rises with load. The
`UnitOfWork` does retry `40001` and `40P01` with jittered backoff, as a safety net.

**Why pessimistic and not optimistic (version column + compare-and-swap).** Optimistic
concurrency wins when conflicts are rare. A payments ledger has hot accounts (a
merchant's settlement account, a fee account) where conflicts are the common case.
Under optimistic control those become retry storms: each loser has redone the whole
transaction and still has to try again. A row lock makes losers wait in line, without
wasted work. The cost is that a hot account's throughput is bounded by how long the
lock is held, so that window is kept short (validation happens before locking, and all
deltas are applied in one statement).

**FIFO fairness for hot accounts (advisory locks).** In the first load tests, the
hot-account scenario showed a p99 of 2.5 to 3.6 s, and statement timeouts in one run.
The cause is that a row-lock waiter holds its queue position only for one tuple
version. Each UPDATE creates a new version, so waiters woken by a commit race again
for the new version, and an unlucky one can lose many times in a row. Taking
`pg_advisory_xact_lock(hash(account_id))` first, in key order, puts writers in a FIFO
queue on a stable key. The p99 fell to about 0.2 to 0.4 s at similar throughput (see the
README). The row locks are still taken: they are what guarantees correctness, also
against any writer that skips the advisory step.

**Why `FOR NO KEY UPDATE`.** We never change an account's key. `FOR UPDATE` would
conflict with the `FOR KEY SHARE` locks that foreign-key checks take when other
transactions insert postings that reference the account. `NO KEY UPDATE` excludes the
other writers without that conflict.

**Timeouts.** `lock_timeout` (5 s) and `statement_timeout` (15 s) are set per
connection. Either one surfaces as `503 busy` with `Retry-After`, never as a 500, and
the transaction rolls back completely, including the idempotency claim.

## 6. Idempotency

`service/idempotency.py`, `repository/idempotency.py`.

- **Fingerprint.** SHA-256 of `METHOD path` plus the canonical JSON of the validated
  request body (sorted keys, so field order and whitespace do not matter).
- **Atomic with the effect.** The key row is inserted in the same transaction as the
  money movement. Either both commit, and later retries replay the stored response, or
  neither does, and a retry runs afresh. This removes the "effect committed but the
  response was lost" window that a separate idempotency store has.
- **Concurrent duplicates.** `INSERT ... ON CONFLICT DO NOTHING` on the primary key.
  If another transaction has inserted the same key but not committed, Postgres makes
  the second INSERT wait on the unique index until the first finishes. It then either
  sees the committed row and replays it, or (if the first rolled back) claims the key.
  No `in_progress` state, polling or distributed lock is needed.
  `test_concurrent_duplicates_execute_exactly_once` fires 25 identical requests at once
  and asserts exactly one entry is created.
- **Key reuse with a different payload** returns `409 idempotency_key_reused`.
- **Business rejections are stored.** An `insufficient_funds` result is a response too.
  Replaying the same key returns the same 422 even if the account has been funded
  since. This matches how payment APIs treat a key: it names one attempt. Partial writes
  of the rejected operation are rolled back to a savepoint first.
- **Retention.** Keys are purged after `LEDGERLINE_IDEMPOTENCY_RETENTION_HOURS`
  (default 24). After that a key can be reused.

## 7. Holds (two-phase movement), refunds and reversals

- **Authorize** locks only the source account, checks `available = balance - held`,
  and increments `held`. The money does not move. The destination is checked without a
  lock (the composite FK re-checks it), so many customers authorizing payments to one
  merchant do not queue on the merchant's row.
- **Capture** locks the hold row, checks it is pending and unexpired, and posts the
  transfer for the captured amount. In the same entry it releases the full hold
  (`release_held`), so a partial capture frees the remainder at once.
- **Void** releases `held`. **Expiry**: a worker sweeps pending holds past
  `expires_at` (claimed with `FOR UPDATE SKIP LOCKED`, so several sweepers can run) and
  releases them. A capture after expiry is rejected even before the sweeper runs.
- **Reversal** appends the mirror image of an entry. `UNIQUE(reverses_entry_id)`
  backs up the check that an entry is reversed at most once. Reversals and refunds of
  the same entry are mutually exclusive: both lock the original entry row first. Row
  locks do not fire UPDATE triggers, so locking an immutable row is allowed.
- **Refund** moves money back from the original credit account to the original debit
  account. Cumulative refunds are capped at the original amount, and concurrent refunds
  are serialized by the lock on the original entry.

## 8. Transactional outbox and event delivery

Writing to Postgres and then publishing to a broker is a dual write. A crash between
the two either loses the event or publishes an event for a change that rolled back.
Instead, `post_entry` inserts the event into the `outbox` table in the ledger
transaction, so the event exists if and only if the change committed.

**Relay** (`outbox/relay.py`): claim a batch of unpublished rows
`FOR UPDATE SKIP LOCKED`, publish them to Redis Streams (`XADD`, pipelined), mark them
published, COMMIT. A crash after `XADD` but before COMMIT re-sends the batch, so delivery
is **at-least-once**. A broker failure increments `attempts`, records `last_error` and
retries on the next tick.

**Consumer** (`outbox/consumer.py`): reads with `XREADGROUP`. In one DB transaction it
inserts `(consumer, event_id)` into `processed_events` (`ON CONFLICT DO NOTHING`) and
runs the handler. A duplicate inserts nothing, the handler is skipped, and the message
is still acknowledged. Effects are therefore exactly-once even though delivery is not.
On restart the consumer first re-reads its own unacknowledged messages (id `0`).

**Ordering.** Outbox ids follow insert order, not commit order, so globally the stream
is only roughly ordered. Per account it is ordered with a single relay: two entries
touching the same account are serialized by its row lock. The second inserts its outbox
row only after the first has committed, so it gets a higher id and becomes visible
later. With several relays and SKIP LOCKED, batches can interleave, and consumers that
need per-account order must handle that (see limitations).

The publisher is a `Protocol` (`outbox/publisher.py`). Kafka, SNS or another broker
can be added by implementing `publish(messages)`.

## 9. Reconciliation

`service/reconciliation.py` runs in a **REPEATABLE READ, READ ONLY** transaction, so
all checks see one consistent snapshot even while transfers continue:

1. `SUM(balance) GROUP BY currency` must be 0 for every currency.
2. Each account's cached `balance` must equal `SUM(postings.amount)`.
3. Each account's `held` must equal the sum of its pending holds.
4. No `(entry, currency)` group of postings may have a non-zero sum.

The worker runs it every 60 s, exports `ledgerline_reconciliation_discrepancies{check}`
gauges and logs an `error` with the offending accounts. `GET /v1/reconciliation` and
the `ledgerline-reconcile` CLI (exit code 1 on drift) run it on demand.
`test_drift_in_cached_balances_is_detected` corrupts a balance with raw SQL and asserts
the report pinpoints it.

## 10. Failure modes

| Failure | Behaviour |
|---|---|
| API crashes mid-request | Transaction rolls back: no entry, no idempotency row. Client retry with the same key executes once. |
| API crashes after COMMIT, before responding | Client retries with the same key and gets the stored response (`Idempotent-Replayed: true`). |
| Two identical requests in parallel | Second waits on the key's unique index, then replays. Exactly one effect. |
| Deadlock / serialization failure | Whole unit of work retried (up to `max_transaction_retries`) with jittered backoff. |
| Hot-account lock wait > `lock_timeout` | 503 with `Retry-After`; nothing committed. |
| Bug writes an unbalanced entry | Deferred trigger aborts the COMMIT. |
| Someone edits a posting in `psql` | Trigger raises; history stays intact. |
| Someone edits `accounts.balance` in `psql` | Overdraft CHECK still applies. Reconciliation reports the drift on its next run. |
| Redis down | Relay records failures and retries. The API is unaffected: events wait in the outbox. |
| Relay crashes after XADD, before COMMIT | Batch re-published; consumers de-duplicate on `event_id`. |
| Consumer crashes mid-batch | Unacked messages are re-read on restart; the inbox makes the re-run a no-op for processed events. |
| Worker down | Holds past expiry cannot be captured (checked at capture time) but keep funds reserved until the sweeper runs again. Events accumulate in the outbox (`ledgerline_outbox_pending`). |

## 11. Alternatives considered

| Decision | Alternative | Why not |
|---|---|---|
| Pessimistic locks, READ COMMITTED | SERIALIZABLE everywhere | Abort-and-retry under contention; hot accounts would thrash. |
| Pessimistic locks | Optimistic version column | Retry storms on hot accounts; wasted work on every conflict. |
| Cached balance column, verified by reconciliation | Compute balances from postings on every read | O(postings) funds check inside the lock window. |
| Cached balance updated by the service | Trigger-maintained balance | Viable and harder to bypass. Chose explicit code so the funds check and the update share one locked read; reconciliation catches drift. |
| Single signed `amount` | Separate debit/credit columns | One sum per currency expresses the invariant; the direction is still unambiguous. |
| Idempotency row in the business transaction | Redis or separate-transaction idempotency store | A separate store reopens the gap between effect and record. |
| Transactional outbox | Publish after commit / 2PC | Publish-after-commit loses events on crash; 2PC is not supported by Redis and couples availability. |
| Outbox polling | Logical decoding / Debezium CDC | CDC is better at scale but adds infrastructure; polling with SKIP LOCKED is simple and adequate here. |
| Advisory FIFO queue + row locks | Row locks only | Measured multi-second p99 starvation on hot accounts. |

## 12. Scaling path

- **API**: stateless; scale horizontally. The API is CPU-bound in Python (section on
  performance in the README). More processes or hosts scale disjoint traffic until
  Postgres becomes the limit.
- **Hot accounts** are bounded by lock hold time on one row (about 160 to 220 transfers/s
  measured here). Standard remedies: split a hot account into N sub-accounts and
  aggregate them for reporting, or batch postings to a hot account (accumulate in a
  buffer, post one net entry every few ms).
- **Sharding**: shard by account id. Transfers within a shard keep single-transaction
  semantics. Cross-shard transfers become a saga over a clearing account per shard, for
  example a hold on shard A, a credit on shard B, then capture on A, with idempotency
  keys on each step and reconciliation per shard plus a cross-shard clearing check.
- **History growth**: partition `postings` by time. Store periodic balance snapshots so
  point-in-time queries sum from the nearest snapshot instead of from the beginning.
