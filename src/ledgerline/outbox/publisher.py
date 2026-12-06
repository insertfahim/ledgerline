"""Pluggable event publishers used by the outbox relay."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from ledgerline.repository.outbox import OutboxMessage


class PublishError(Exception):
    """The broker did not accept the batch; the relay will retry it."""


class EventPublisher(Protocol):
    async def publish(self, messages: Sequence[OutboxMessage]) -> None:
        """Publish all messages or raise ``PublishError``. Must be safe to repeat."""


def to_stream_fields(message: OutboxMessage) -> dict[str, str]:
    return {
        "event_id": str(message.event_id),
        "event_type": message.event_type,
        "aggregate_type": message.aggregate_type,
        "aggregate_id": message.aggregate_id,
        "created_at": message.created_at.isoformat(),
        "payload": json.dumps(message.payload, separators=(",", ":")),
    }


class RedisStreamPublisher:
    """Appends each event to a Redis Stream (``XADD``) in one pipelined round trip."""

    def __init__(self, redis: Redis, stream: str, maxlen: int) -> None:
        self._redis = redis
        self._stream = stream
        self._maxlen = maxlen

    async def publish(self, messages: Sequence[OutboxMessage]) -> None:
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                for message in messages:
                    pipe.xadd(
                        self._stream,
                        to_stream_fields(message),  # type: ignore[arg-type]
                        maxlen=self._maxlen,
                        approximate=True,
                    )
                await pipe.execute()
        except RedisError as exc:
            raise PublishError(f"redis publish failed: {exc}") from exc


class InMemoryPublisher:
    """Test double that records published messages and can simulate broker outages."""

    def __init__(self) -> None:
        self.published: list[OutboxMessage] = []
        self.fail_next = 0

    async def publish(self, messages: Sequence[OutboxMessage]) -> None:
        if self.fail_next > 0:
            self.fail_next -= 1
            raise PublishError("simulated broker outage")
        self.published.extend(messages)
