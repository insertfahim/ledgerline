"""Outbox relay: moves committed events from Postgres to the broker, at least once."""

from __future__ import annotations

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline import metrics
from ledgerline.outbox.publisher import EventPublisher, PublishError
from ledgerline.repository import outbox as outbox_repo
from ledgerline.service.uow import UnitOfWork

log = structlog.get_logger(__name__)


class OutboxRelay:
    """Publishes a batch, then marks it published, inside one DB transaction.

    If the process dies after the broker accepted the batch but before COMMIT, the rows
    stay unpublished and are sent again: delivery is at-least-once, never at-most-once.
    Consumers de-duplicate on ``event_id``. Rows are claimed with SKIP LOCKED, so several
    relays can run, at the cost of strict cross-relay ordering (see docs/DESIGN.md).
    """

    def __init__(self, uow: UnitOfWork, publisher: EventPublisher, batch_size: int) -> None:
        self._uow = uow
        self._publisher = publisher
        self._batch_size = batch_size

    async def relay_once(self) -> int:
        """Relay one batch; returns the number of events published."""
        return await self._uow.run(self._relay_batch)

    async def drain(self) -> int:
        """Relay until the outbox is empty or publishing fails."""
        total = 0
        while (published := await self.relay_once()) > 0:
            total += published
            if published < self._batch_size:
                break
        return total

    async def _relay_batch(self, session: AsyncSession) -> int:
        batch = await outbox_repo.claim_batch(session, self._batch_size)
        if not batch:
            return 0
        ids = [message.id for message in batch]
        try:
            await self._publisher.publish(batch)
        except PublishError as exc:
            metrics.OUTBOX_PUBLISH_FAILURES.inc()
            log.warning("outbox_publish_failed", batch=len(batch), error=str(exc))
            await outbox_repo.record_failure(session, ids, str(exc))
            return 0
        await outbox_repo.mark_published(session, ids)
        metrics.OUTBOX_PUBLISHED.inc(len(batch))
        return len(batch)
