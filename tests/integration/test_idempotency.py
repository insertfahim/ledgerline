import asyncio
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.errors import DomainError, IdempotencyKeyReused
from ledgerline.repository.tables import journal_entries
from ledgerline.service import idempotency, transfers
from ledgerline.service.idempotency import StoredResponse
from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import balance_of, fund, funding_account, open_account


def _error(exc: DomainError) -> StoredResponse:
    return StoredResponse(422, {"error": {"code": exc.code}})


async def _transfer_once(uow: UnitOfWork, key: str, payload: dict[str, Any]) -> StoredResponse:
    async def operation(session: AsyncSession) -> StoredResponse:
        entry = await transfers.transfer(session, description=None, currency="USD", **payload)
        return StoredResponse(201, {"entry_id": str(entry.id)})

    fp = idempotency.fingerprint("POST", "/v1/transfers", {k: str(v) for k, v in payload.items()})
    return await uow.run(
        lambda s: idempotency.execute(
            s, key=key, request_fingerprint=fp, operation=operation, on_domain_error=_error
        )
    )


async def _entry_count(uow: UnitOfWork) -> int:
    return await uow.run(lambda s: _scalar(s, select(func.count()).select_from(journal_entries)))


async def _scalar(session: AsyncSession, stmt: Any) -> int:
    return int((await session.execute(stmt)).scalar_one())


async def test_retry_with_same_key_replays_without_reexecuting(uow: UnitOfWork) -> None:
    world, alice = await funding_account(uow), await open_account(uow)
    payload = {"source": world.id, "destination": alice.id, "amount": 300}

    first = await _transfer_once(uow, "key-1", payload)
    second = await _transfer_once(uow, "key-1", payload)

    assert (first.replayed, second.replayed) == (False, True)
    assert second.body == first.body
    assert await balance_of(uow, alice.id) == 300


async def test_same_key_with_different_payload_is_rejected(uow: UnitOfWork) -> None:
    world, alice = await funding_account(uow), await open_account(uow)
    await _transfer_once(uow, "key-2", {"source": world.id, "destination": alice.id, "amount": 1})
    with pytest.raises(IdempotencyKeyReused):
        await _transfer_once(
            uow, "key-2", {"source": world.id, "destination": alice.id, "amount": 2}
        )


async def test_business_rejections_are_stored_and_replayed(uow: UnitOfWork) -> None:
    world, alice, bob = await funding_account(uow), await open_account(uow), await open_account(uow)
    payload = {"source": alice.id, "destination": bob.id, "amount": 50}

    rejected = await _transfer_once(uow, "key-3", payload)
    await fund(uow, world.id, alice.id, 1_000)
    replay = await _transfer_once(uow, "key-3", payload)

    assert rejected.status == 422
    assert replay.replayed
    assert replay.body == {"error": {"code": "insufficient_funds"}}
    assert await balance_of(uow, bob.id) == 0


async def test_concurrent_duplicates_execute_exactly_once(uow: UnitOfWork) -> None:
    world, alice = await funding_account(uow), await open_account(uow)
    payload = {"source": world.id, "destination": alice.id, "amount": 10}
    before = await _entry_count(uow)

    results = await asyncio.gather(*(_transfer_once(uow, "race", payload) for _ in range(25)))

    assert sum(not r.replayed for r in results) == 1
    assert len({r.body["entry_id"] for r in results}) == 1
    assert await _entry_count(uow) == before + 1
    assert await balance_of(uow, alice.id) == 10
