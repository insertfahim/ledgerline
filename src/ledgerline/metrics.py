"""Prometheus metrics (default registry; one process per container)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "ledgerline_http_requests_total", "HTTP requests", ["method", "route", "status"]
)
HTTP_LATENCY = Histogram(
    "ledgerline_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)
ENTRIES_POSTED = Counter("ledgerline_entries_posted_total", "Committed journal entries", ["kind"])
DOMAIN_REJECTIONS = Counter(
    "ledgerline_domain_rejections_total", "Requests rejected by business rules", ["code"]
)
IDEMPOTENT_REPLAYS = Counter(
    "ledgerline_idempotent_replays_total", "Responses replayed from an idempotency key"
)
TX_RETRIES = Counter(
    "ledgerline_transaction_retries_total",
    "Transactions retried after a transient failure",
    ["sqlstate"],
)
OUTBOX_PUBLISHED = Counter("ledgerline_outbox_published_total", "Outbox events published")
OUTBOX_PUBLISH_FAILURES = Counter(
    "ledgerline_outbox_publish_failures_total", "Failed outbox publish attempts"
)
OUTBOX_PENDING = Gauge("ledgerline_outbox_pending", "Unpublished outbox events")
HOLDS_EXPIRED = Counter("ledgerline_holds_expired_total", "Holds released by the expiry sweeper")
RECONCILIATION_RUNS = Counter(
    "ledgerline_reconciliation_runs_total", "Reconciliation runs", ["result"]
)
RECONCILIATION_DISCREPANCIES = Gauge(
    "ledgerline_reconciliation_discrepancies",
    "Discrepancies found by the latest reconciliation run",
    ["check"],
)
