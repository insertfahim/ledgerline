"""Command-line entry points."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from dataclasses import asdict

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.config import get_settings
from ledgerline.db.session import create_engine, create_session_factory
from ledgerline.logging import configure_logging
from ledgerline.outbox.consumer import DeliveredEvent, StreamConsumer
from ledgerline.service.reconciliation import ReconciliationReport, reconcile
from ledgerline.service.uow import UnitOfWork

log = structlog.get_logger("ledgerline.consumer")


async def _reconcile() -> ReconciliationReport:
    settings = get_settings()
    engine = create_engine(settings)
    try:
        uow = UnitOfWork(create_session_factory(engine), settings.max_transaction_retries)
        return await uow.run_snapshot(reconcile)
    finally:
        await engine.dispose()


def reconcile_main() -> None:
    """``ledgerline-reconcile``: print the report as JSON; exit 1 if any check fails."""
    report = asyncio.run(_reconcile())
    print(json.dumps({"ok": report.ok, **asdict(report)}, default=str, indent=2))
    sys.exit(0 if report.ok else 1)


async def _log_event(_: AsyncSession, event: DeliveredEvent) -> None:
    log.info("event", event_id=str(event.event_id), type=event.event_type, payload=event.payload)


async def _consume(group: str, name: str) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    consumer = StreamConsumer(
        redis=redis,
        uow=UnitOfWork(create_session_factory(engine), settings.max_transaction_retries),
        stream=settings.outbox_stream,
        group=group,
        consumer_name=name,
        handler=_log_event,
    )
    try:
        await consumer.ensure_group()
        while True:
            await consumer.consume_once()
    finally:
        await redis.aclose()
        await engine.dispose()


def consume_main() -> None:
    """``ledgerline-consume [group] [name]``: an example audit-log consumer."""
    group = sys.argv[1] if len(sys.argv) > 1 else "audit-log"
    name = sys.argv[2] if len(sys.argv) > 2 else "consumer-1"
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_consume(group, name))
