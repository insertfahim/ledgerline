"""Redis Streams consumer with transactional de-duplication (the "inbox" pattern).

The inbox insert and the handler's own writes share one DB transaction, so an event's
effects are applied exactly once even though the stream delivers at least once.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.repository import inbox
from ledgerline.service.uow import UnitOfWork

log = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DeliveredEvent:
    event_id: uuid.UUID
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]


EventHandler = Callable[[AsyncSession, DeliveredEvent], Awaitable[None]]


def parse_event(fields: dict[str, str]) -> DeliveredEvent:
    return DeliveredEvent(
        event_id=uuid.UUID(fields["event_id"]),
        event_type=fields["event_type"],
        aggregate_type=fields["aggregate_type"],
        aggregate_id=fields["aggregate_id"],
        payload=json.loads(fields["payload"]),
    )


class StreamConsumer:
    def __init__(
        self,
        *,
        redis: Redis,
        uow: UnitOfWork,
        stream: str,
        group: str,
        consumer_name: str,
        handler: EventHandler,
    ) -> None:
        self._redis = redis
        self._uow = uow
        self._stream = stream
        self._group = group
        self._name = consumer_name
        self._handler = handler

    async def ensure_group(self) -> None:
        try:
            await self._redis.xgroup_create(self._stream, self._group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def consume_once(self, *, count: int = 100, block_ms: int = 1_000) -> int:
        """Process one batch; returns how many events had effects (duplicates excluded).

        Messages this consumer received but never acknowledged (e.g. it crashed) are
        re-read first via id ``0``; then new messages via ``>``.
        """
        batch = await self._read("0", count, None) or await self._read(">", count, block_ms)
        applied = 0
        for message_id, fields in batch:
            if fields is None:
                # Pending entry whose payload was trimmed (MAXLEN) before we processed it.
                log.error("stream_entry_trimmed_before_processing", message_id=message_id)
            elif await self._uow.run(partial(self._apply, event=parse_event(fields))):
                applied += 1
            await self._redis.xack(self._stream, self._group, message_id)
        return applied

    async def _read(
        self, start: str, count: int, block_ms: int | None
    ) -> list[tuple[str, dict[str, str] | None]]:
        # RESP2 reply shape (decode_responses=True): [[stream, [(id, {field: value}), ...]]]
        response: Any = await self._redis.xreadgroup(
            self._group, self._name, {self._stream: start}, count=count, block=block_ms
        )
        if not response:
            return []
        _, messages = response[0]
        return [(message_id, fields) for message_id, fields in messages]

    async def _apply(self, session: AsyncSession, event: DeliveredEvent) -> bool:
        if not await inbox.mark_processed(session, self._group, event.event_id):
            log.info("duplicate_event_skipped", event_id=str(event.event_id))
            return False
        await self._handler(session, event)
        return True
