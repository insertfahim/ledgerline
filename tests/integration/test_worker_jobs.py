from datetime import UTC, datetime, timedelta

from prometheus_client import REGISTRY
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ledgerline.config import Settings
from ledgerline.domain.holds import HoldStatus
from ledgerline.outbox.publisher import InMemoryPublisher
from ledgerline.outbox.relay import OutboxRelay
from ledgerline.repository import outbox as outbox_repo
from ledgerline.service import holds, maintenance
from ledgerline.service.uow import UnitOfWork
from ledgerline.worker import Jobs
from tests.integration.helpers import fund, funding_account, open_account


def _jobs(uow: UnitOfWork, settings: Settings) -> tuple[Jobs, InMemoryPublisher]:
    publisher = InMemoryPublisher()
    return Jobs(uow, OutboxRelay(uow, publisher, batch_size=2), settings), publisher


async def test_jobs_relay_expire_and_reconcile(uow: UnitOfWork, settings: Settings) -> None:
    jobs, publisher = _jobs(uow, settings)
    world, alice = await funding_account(uow), await open_account(uow)
    await fund(uow, world.id, alice.id, 1_000)
    hold = await uow.run(
        lambda s: holds.authorize(
            s,
            source=alice.id,
            destination=world.id,
            amount=100,
            currency="USD",
            description=None,
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )

    await jobs.expire_holds()
    await jobs.relay_outbox()
    await jobs.reconcile()

    assert (await uow.run(lambda s: holds.get_hold(s, hold.id))).status is HoldStatus.EXPIRED
    assert [m.event_type for m in publisher.published][-2:] == ["hold.pending", "hold.expired"]
    assert await uow.run(outbox_repo.pending_count) == 0
    assert (
        REGISTRY.get_sample_value(
            "ledgerline_reconciliation_discrepancies", {"check": "balance_drift"}
        )
        == 0
    )


async def test_reconcile_job_reports_drift(
    uow: UnitOfWork, settings: Settings, engine: AsyncEngine
) -> None:
    jobs, _ = _jobs(uow, settings)
    world, alice = await funding_account(uow), await open_account(uow)
    await fund(uow, world.id, alice.id, 10)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE accounts SET balance = 11 WHERE id = :id"), {"id": alice.id}
        )

    await jobs.reconcile()

    assert (
        REGISTRY.get_sample_value(
            "ledgerline_reconciliation_discrepancies", {"check": "balance_drift"}
        )
        == 1
    )


async def test_purge_removes_only_expired_rows(uow: UnitOfWork) -> None:
    world, alice = await funding_account(uow), await open_account(uow)
    await fund(uow, world.id, alice.id, 10)
    await OutboxRelay(uow, InMemoryPublisher(), 10).drain()

    kept = await uow.run(
        lambda s: maintenance.purge_expired(s, now=datetime.now(UTC), retention=timedelta(hours=1))
    )
    purged = await uow.run(
        lambda s: maintenance.purge_expired(
            s, now=datetime.now(UTC) + timedelta(hours=2), retention=timedelta(hours=1)
        )
    )

    assert (kept.outbox_events, purged.outbox_events) == (0, 3)
