"""Lock waits beyond ``lock_timeout`` surface as a retryable 503, not a 500."""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledgerline.service import transfers
from ledgerline.service.uow import ServiceBusy, UnitOfWork
from tests.integration.helpers import fund, funding_account, open_account


async def test_lock_timeout_raises_service_busy(
    session_factory: async_sessionmaker[AsyncSession], uow: UnitOfWork
) -> None:
    world, alice, bob = await funding_account(uow), await open_account(uow), await open_account(uow)
    await fund(uow, world.id, alice.id, 100)
    impatient = UnitOfWork(session_factory, retries=0)

    async with session_factory() as blocker, blocker.begin():
        await blocker.execute(
            text("SELECT 1 FROM accounts WHERE id = :id FOR UPDATE"), {"id": alice.id}
        )

        async def transfer(session: AsyncSession) -> object:
            await session.execute(text("SET LOCAL lock_timeout = '100ms'"))
            return await transfers.transfer(
                session,
                source=alice.id,
                destination=bob.id,
                amount=1,
                currency="USD",
                description=None,
            )

        with pytest.raises(ServiceBusy):
            await asyncio.wait_for(impatient.run(transfer), timeout=5)
