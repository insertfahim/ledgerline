"""Transactional outbox: events are written in the same transaction as the ledger change."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.repository.tables import outbox


@dataclass(frozen=True, slots=True)
class OutboxMessage:
    id: int
    event_id: uuid.UUID
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]
    created_at: datetime


async def enqueue(
    session: AsyncSession,
    *,
    event_type: str,
    aggregate_type: str,
    aggregate_id: uuid.UUID,
    payload: dict[str, Any],
) -> uuid.UUID:
    event_id = uuid.uuid4()
    await session.execute(
        insert(outbox).values(
            event_id=event_id,
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=str(aggregate_id),
            payload=payload,
        )
    )
    return event_id


async def claim_batch(session: AsyncSession, limit: int) -> list[OutboxMessage]:
    """Lock the oldest unpublished events. SKIP LOCKED lets relays run concurrently."""
    stmt = (
        select(outbox)
        .where(outbox.c.published_at.is_(None))
        .order_by(outbox.c.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = (await session.execute(stmt)).mappings().all()
    return [
        OutboxMessage(
            id=r["id"],
            event_id=r["event_id"],
            event_type=r["event_type"],
            aggregate_type=r["aggregate_type"],
            aggregate_id=r["aggregate_id"],
            payload=r["payload"],
            created_at=r["created_at"],
        )
        for r in rows
    ]


async def mark_published(session: AsyncSession, ids: Sequence[int]) -> None:
    await session.execute(
        update(outbox)
        .where(outbox.c.id.in_(ids))
        .values(published_at=func.now(), attempts=outbox.c.attempts + 1)
    )


async def record_failure(session: AsyncSession, ids: Sequence[int], error: str) -> None:
    await session.execute(
        update(outbox)
        .where(outbox.c.id.in_(ids))
        .values(attempts=outbox.c.attempts + 1, last_error=error[:2000])
    )


async def pending_count(session: AsyncSession) -> int:
    stmt = select(func.count()).select_from(outbox).where(outbox.c.published_at.is_(None))
    return int((await session.execute(stmt)).scalar_one())


async def purge_published_before(session: AsyncSession, cutoff: datetime) -> int:
    result = await session.execute(
        delete(outbox).where(outbox.c.published_at.is_not(None), outbox.c.published_at < cutoff)
    )
    return int(getattr(result, "rowcount", 0) or 0)
