# Interview notes

Talking points for walking through ledgerline, and short answers to likely questions.
Each answer points at the code or test that backs it.

## The 60-second pitch

ledgerline is a double-entry ledger service: accounts, balanced journal entries,
transfers, two-phase holds, refunds and reversals over an HTTP API. The interesting part
is correctness under failure and concurrency. Every invariant is enforced twice, once
in the service layer for good errors and once in Postgres (deferred balance trigger,
append-only triggers, overdraft CHECK, currency-matching composite FK). Concurrency uses
ordered pessimistic locks. Retries are made safe by idempotency keys stored in the same
transaction as the effect. Events leave through a transactional outbox with a
de-duplicating consumer. A reconciliation job proves the global "sum to zero"
invariant. I load-tested it, found hot-account tail-latency starvation, root-caused it
and fixed it with FIFO advisory locks (p99 2.5 to 3.6 s down to about 0.2 to 0.4 s).

## Subtleties worth raising yourself

1. **Idempotency race without an "in-progress" state.** The key row is inserted in the
   business transaction. A concurrent duplicate blocks on the unique index until the
   first commits or aborts, then replays or takes over. (`repository/idempotency.py:
   try_claim`, `test_concurrent_duplicates_execute_exactly_once`)
2. **Deadlock avoidance by global lock order.** Accounts are always locked by one
   `SELECT ... ORDER BY id FOR NO KEY UPDATE`. Postgres locks rows in sort order because
   LockRows sits above Sort. I proved the test is meaningful: switching to per-leg
   locking makes it deadlock. (`test_opposing_transfers_do_not_deadlock`)
3. **Row-lock waiters are not FIFO across tuple versions.** Each UPDATE makes a new
   tuple version, so woken waiters race again. A stable-key advisory lock gives a real
   queue. (`repository/accounts.py: lock_accounts`)
4. **`FOR NO KEY UPDATE` vs `FOR UPDATE`.** FK checks on inserted postings take
   `KEY SHARE` on the account row. `FOR UPDATE` conflicts with that and `NO KEY UPDATE`
   does not.
5. **Deferred constraint trigger.** The entry and its postings are separate INSERTs, so
   "balanced" can only be checked at COMMIT. `DEFERRABLE INITIALLY DEFERRED` does
   exactly that.
6. **Locking an immutable row.** Refunds and reversals serialize on `SELECT ... FOR
   UPDATE` of the original entry. Row locks do not fire UPDATE triggers, so the
   append-only trigger does not interfere.
7. **Outbox vs dual write.** Publishing after COMMIT loses events on a crash;
   publishing before COMMIT announces changes that may roll back. The outbox row
   commits with the change. Delivery is at-least-once, and effects are exactly-once via
   the consumer's inbox table in the same transaction as the handler.
8. **Reconciliation needs one snapshot.** Under READ COMMITTED each query would see a
   different state while transfers run, giving false alarms. Reconciliation runs under
   REPEATABLE READ READ ONLY.
9. **`now()` is transaction start time.** `posted_at` is when the transaction began,
   not when it committed. A point-in-time query for "now" can miss an entry stamped
   slightly earlier that commits a moment later. Historical queries (well in the past)
   are stable. A strict fix is a commit-ordered sequence or log position.
10. **Integers, not floats, and BIGINT overflow.** Amounts are strict ints (pydantic
    rejects `10.5`, `"10"` and `true`). Balances that would overflow BIGINT are rejected
    in code instead of failing in the database.

## Likely questions

**Q: Why not just use SERIALIZABLE isolation?**
Every invariant-bearing read is already a locking read, so READ COMMITTED plus row locks
gives serial-equivalent results for these operations. SERIALIZABLE would add aborts
(`40001`) under contention that clients must retry. On hot accounts that is wasted work.
The UnitOfWork still retries `40001` and `40P01` as a safety net.

**Q: Pessimistic or optimistic locking, and when would you switch?**
Pessimistic, because conflicts concentrate on hot accounts, where optimistic control
turns into retry storms. Optimistic is better when conflicts are rare and transactions
are long or span user think-time. Here transactions are short and contention is real.

**Q: How do you guarantee no overdraft?**
The funds check reads the balance under a row lock, so nobody can change it until we
commit. The check and the update are in the same transaction. The DB `CHECK (balance -
held >= 0)` backs it up. `test_hot_account_spends_exactly_its_balance` sends 100
parallel 30-cent debits at a 1000-cent account: exactly 33 succeed and 10 cents remain.

**Q: What happens if the client times out and retries?**
Same key and payload: if the first attempt committed, the stored response is replayed
with `Idempotent-Replayed: true`. If it is still running, the retry waits for it. If it
rolled back, the retry executes. A different payload under the same key returns 409.

**Q: Why store business errors (e.g. insufficient funds) under the idempotency key?**
The key names an attempt, and the attempt's outcome was a rejection. Re-executing it
later would let one key produce two different outcomes, which breaks the contract. The
client uses a new key for a new attempt.

**Q: Exactly-once delivery?**
Not possible in general between independent systems. ledgerline gives at-least-once
delivery plus idempotent consumption, which yields exactly-once effects. The dedup
record and the consumer's side effects commit together.

**Q: How is the global invariant checked, and what if it fails?**
`SUM(balance)` per currency must be zero; each cached balance must equal the sum of its
postings; `held` must equal pending holds. Drift raises a metric and an error log naming
the accounts. In a real system that pages someone and freezes affected accounts. You do
not auto-correct a ledger: you investigate and post an adjusting entry.

**Q: Why keep a cached balance at all?**
To make the funds check O(1) inside the lock window. The postings remain the source of
truth, and reconciliation proves the cache matches them.

**Q: How would you scale writes 100x?**
1. Scale API processes; the API is the current bottleneck (CPU-bound Python, about
   270 transfers/s per process here).
2. Then Postgres: shard by account id. Same-shard transfers stay single-transaction;
   cross-shard ones become a saga through per-shard clearing accounts (hold, credit,
   capture), each step idempotent.
3. Hot accounts: split into sub-accounts, or batch many small postings into periodic
   net entries.
4. Partition postings by time and keep balance snapshots for point-in-time queries.

**Q: What is the throughput ceiling of one hot account and why?**
About 160 to 220 transfers/s measured here: one row, serialized writers, each holding the
lock for a few round trips until COMMIT. Lowering it means shortening the lock window
(fewer round trips, a stored procedure doing lock, check, update and insert in one call)
or removing the single hot row (sub-accounts, batching).

**Q: How do multi-currency transfers work?**
Each account has one currency. An FX entry has four legs, and each currency balances on
its own: customer USD debit to treasury USD credit, and treasury EUR debit to customer
EUR credit. Rates are the caller's job; the ledger records amounts exactly.

**Q: Why Redis Streams?**
Consumer groups, acknowledgements and pending-entry tracking with very little
infrastructure. The publisher is a Protocol, so swapping in Kafka is a single class.
Streams lack Kafka's partitioned durability and retention controls; for a production
payments bus I would use Kafka.

**Q: What would you change for production?**
AuthN/Z and tenant-scoped idempotency keys; a dead-letter path for poison events and
`XAUTOCLAIM` for dead consumers; CDC instead of polling the outbox; table partitioning;
audit fields such as actor and request id on entries; and running reconciliation
incrementally instead of as full scans.

**Q: What did load testing teach you?**
1. The first load generator (httpx) capped out around 370 req/s, which measured the
   client, not the server. `ab` showed the server doing over 3,000 req/s on `/healthz`.
2. A single API process is CPU-bound. Four processes gave about 2.9x on disjoint
   transfers.
3. Hot accounts showed tail-latency starvation. The fix was FIFO advisory locks; the
   median got slightly worse and the tail got much better, which is the right trade for
   payments.
4. A `statement_timeout` under contention surfaced as a 500. It now maps to a retryable
   503.
