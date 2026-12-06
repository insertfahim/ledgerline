"""Retention housekeeping for idempotency keys and delivered outbox rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.repository import idempotency as idem_repo
from ledgerline.repository import outbox as outbox_repo


@dataclass(frozen=True, slots=True)
class PurgeResult:
    idempotency_keys: int
    outbox_events: int


async def purge_expired(
    session: AsyncSession, *, now: datetime, retention: timedelta
) -> PurgeResult:
    """After ``retention`` a key may be reused; clients must not retry that late."""
    cutoff = now - retention
    return PurgeResult(
        idempotency_keys=await idem_repo.purge_older_than(session, cutoff),
        outbox_events=await outbox_repo.purge_published_before(session, cutoff),
    )
