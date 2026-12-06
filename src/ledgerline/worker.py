"""Background worker: outbox relay, hold expiry, reconciliation and housekeeping."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog
from prometheus_client import start_http_server
from redis.asyncio import Redis

from ledgerline import metrics
from ledgerline.config import Settings, get_settings
from ledgerline.db.session import create_engine, create_session_factory
from ledgerline.logging import configure_logging
from ledgerline.outbox.publisher import RedisStreamPublisher
from ledgerline.outbox.relay import OutboxRelay
from ledgerline.repository import outbox as outbox_repo
from ledgerline.service import holds, maintenance
from ledgerline.service.reconciliation import reconcile
from ledgerline.service.uow import UnitOfWork

log = structlog.get_logger(__name__)
HOLD_SWEEP_BATCH = 500


async def every(
    name: str, interval_s: float, job: Callable[[], Awaitable[None]], stop: asyncio.Event
) -> None:
    """Run ``job`` periodically until ``stop`` is set. A failing run is logged with its
    traceback and retried next tick, so one bad dependency cannot kill the worker."""
    while not stop.is_set():
        try:
            await job()
        except Exception:
            log.exception("job_failed", job=name)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except TimeoutError:
            continue


class Jobs:
    def __init__(self, uow: UnitOfWork, relay: OutboxRelay, settings: Settings) -> None:
        self._uow = uow
        self._relay = relay
        self._settings = settings

    async def relay_outbox(self) -> None:
        await self._relay.drain()
        metrics.OUTBOX_PENDING.set(await self._uow.run(outbox_repo.pending_count))

    async def expire_holds(self) -> None:
        now = datetime.now(UTC)
        expired = await self._uow.run(
            lambda s: holds.expire_due(s, now=now, limit=HOLD_SWEEP_BATCH)
        )
        if expired:
            metrics.HOLDS_EXPIRED.inc(expired)
            log.info("holds_expired", count=expired)

    async def reconcile(self) -> None:
        report = await self._uow.run_snapshot(reconcile)
        metrics.RECONCILIATION_DISCREPANCIES.labels(check="currency_totals").set(
            len(report.imbalanced_currencies)
        )
        metrics.RECONCILIATION_DISCREPANCIES.labels(check="balance_drift").set(
            len(report.balance_drift)
        )
        metrics.RECONCILIATION_DISCREPANCIES.labels(check="held_drift").set(len(report.held_drift))
        metrics.RECONCILIATION_DISCREPANCIES.labels(check="unbalanced_entries").set(
            len(report.unbalanced_entries)
        )
        metrics.RECONCILIATION_RUNS.labels(result="ok" if report.ok else "drift").inc()
        if report.ok:
            log.info("reconciliation_ok", accounts=report.accounts_checked)
        else:
            log.error(
                "reconciliation_drift",
                imbalanced_currencies=report.imbalanced_currencies,
                balance_drift=len(report.balance_drift),
                held_drift=len(report.held_drift),
                unbalanced_entries=[str(e) for e in report.unbalanced_entries],
            )

    async def purge(self) -> None:
        retention = timedelta(hours=self._settings.idempotency_retention_hours)
        now = datetime.now(UTC)
        result = await self._uow.run(
            lambda s: maintenance.purge_expired(s, now=now, retention=retention)
        )
        log.info("purged", keys=result.idempotency_keys, outbox=result.outbox_events)


async def run_worker(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    uow = UnitOfWork(create_session_factory(engine), settings.max_transaction_retries)
    publisher = RedisStreamPublisher(redis, settings.outbox_stream, settings.outbox_stream_maxlen)
    jobs = Jobs(uow, OutboxRelay(uow, publisher, settings.outbox_batch_size), settings)
    log.info("worker_started", stream=settings.outbox_stream)
    try:
        await asyncio.gather(
            every("outbox_relay", settings.outbox_poll_interval_s, jobs.relay_outbox, stop),
            every("hold_expiry", settings.hold_sweep_interval_s, jobs.expire_holds, stop),
            every("reconciliation", settings.reconcile_interval_s, jobs.reconcile, stop),
            every("maintenance", settings.maintenance_interval_s, jobs.purge, stop),
        )
    finally:
        await redis.aclose()
        await engine.dispose()
        log.info("worker_stopped")


async def _main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    if settings.worker_metrics_port:
        start_http_server(settings.worker_metrics_port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await run_worker(settings, stop)


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
