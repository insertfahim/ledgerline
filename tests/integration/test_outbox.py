"""Outbox relay and consumer: at-least-once delivery, exactly-once effects."""

import json

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.outbox.consumer import DeliveredEvent, StreamConsumer
from ledgerline.outbox.publisher import InMemoryPublisher, RedisStreamPublisher
from ledgerline.outbox.relay import OutboxRelay
from ledgerline.repository import outbox as outbox_repo
from ledgerline.repository.tables import outbox
from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import fund, funding_account, open_account

STREAM = "test.events"


async def _seed_events(uow: UnitOfWork) -> None:
    world, alice = await funding_account(uow), await open_account(uow)
    await fund(uow, world.id, alice.id, 100)  # 2x account.opened + 1x entry.posted


async def test_events_are_written_atomically_with_the_ledger_change(uow: UnitOfWork) -> None:
    await _seed_events(uow)
    types = await uow.run(lambda s: _all(s, select(outbox.c.event_type).order_by(outbox.c.id)))
    assert types == ["account.opened", "account.opened", "entry.posted"]


async def test_relay_retries_after_broker_failure(uow: UnitOfWork) -> None:
    await _seed_events(uow)
    publisher = InMemoryPublisher()
    publisher.fail_next = 1
    relay = OutboxRelay(uow, publisher, batch_size=10)

    assert await relay.relay_once() == 0
    assert await uow.run(outbox_repo.pending_count) == 3
    assert await relay.drain() == 3
    assert await uow.run(outbox_repo.pending_count) == 0
    attempts = await uow.run(lambda s: _all(s, select(func.max(outbox.c.attempts))))
    assert attempts == [2]


async def test_relay_publishes_to_redis_stream_in_order(uow: UnitOfWork, redis: Redis) -> None:
    await _seed_events(uow)
    relay = OutboxRelay(uow, RedisStreamPublisher(redis, STREAM, maxlen=1000), batch_size=2)

    assert await relay.drain() == 3

    entries = await redis.xrange(STREAM)
    assert [fields["event_type"] for _, fields in entries] == [
        "account.opened",
        "account.opened",
        "entry.posted",
    ]
    posted = json.loads(entries[-1][1]["payload"])
    assert sorted(p["amount"] for p in posted["postings"]) == [-100, 100]


async def test_consumer_deduplicates_redelivered_events(uow: UnitOfWork, redis: Redis) -> None:
    await _seed_events(uow)
    publisher = RedisStreamPublisher(redis, STREAM, maxlen=1000)
    batch = await uow.run(lambda s: outbox_repo.claim_batch(s, 10))
    # Simulate a relay crash after XADD but before COMMIT: the batch is published twice.
    await publisher.publish(batch)
    await publisher.publish(batch)

    seen: list[DeliveredEvent] = []

    async def handler(_: AsyncSession, event: DeliveredEvent) -> None:
        seen.append(event)

    consumer = StreamConsumer(
        redis=redis, uow=uow, stream=STREAM, group="audit", consumer_name="c1", handler=handler
    )
    await consumer.ensure_group()
    await consumer.ensure_group()  # idempotent

    applied = await consumer.consume_once(block_ms=100)

    assert applied == 3
    assert len(seen) == 3
    assert len({e.event_id for e in seen}) == 3
    assert await consumer.consume_once(block_ms=10) == 0
    pending = await redis.xpending(STREAM, "audit")
    assert pending["pending"] == 0


async def test_consumer_reprocesses_unacked_messages_after_crash(
    uow: UnitOfWork, redis: Redis
) -> None:
    await _seed_events(uow)
    await OutboxRelay(uow, RedisStreamPublisher(redis, STREAM, maxlen=1000), 10).drain()
    calls = 0

    async def crashing(_: AsyncSession, event: DeliveredEvent) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("consumer crashed mid-batch")

    consumer = StreamConsumer(
        redis=redis, uow=uow, stream=STREAM, group="g", consumer_name="c1", handler=crashing
    )
    await consumer.ensure_group()
    with pytest.raises(RuntimeError, match="crashed"):
        await consumer.consume_once(block_ms=100)

    # On restart the consumer first re-reads its own unacknowledged messages.
    assert await consumer.consume_once(block_ms=100) == 3
    assert (await redis.xpending(STREAM, "g"))["pending"] == 0


async def _all(session: AsyncSession, stmt: object) -> list[object]:
    return list((await session.execute(stmt)).scalars().all())  # type: ignore[call-overload]
