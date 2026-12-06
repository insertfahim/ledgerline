"""Consumer-side inbox (processed event ids) for de-duplication."""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.repository.tables import processed_events


async def mark_processed(session: AsyncSession, consumer: str, event_id: uuid.UUID) -> bool:
    """Record the event as processed; ``False`` if this consumer already processed it."""
    stmt = (
        insert(processed_events)
        .values(consumer=consumer, event_id=event_id)
        .on_conflict_do_nothing()
        .returning(processed_events.c.event_id)
    )
    return (await session.execute(stmt)).first() is not None
