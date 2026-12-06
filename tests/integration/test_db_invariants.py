"""The database rejects invalid ledger states even when application checks are bypassed."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import fund, funding_account, open_account


async def _seed(uow: UnitOfWork) -> tuple[uuid.UUID, uuid.UUID]:
    world = await funding_account(uow)
    alice = await open_account(uow)
    await fund(uow, world.id, alice.id, 1_000)
    return world.id, alice.id


async def _insert_raw_entry(engine: AsyncEngine, legs: list[tuple[uuid.UUID, str, int]]) -> None:
    """Write an entry with plain SQL, bypassing every application-level check."""
    entry = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO journal_entries (id, kind) VALUES (:id, 'manual')"), {"id": entry}
        )
        await conn.execute(
            text(
                "INSERT INTO postings (entry_id, account_id, currency, amount) "
                "VALUES (:e, :a, :c, :amt)"
            ),
            [{"e": entry, "a": a, "c": c, "amt": amt} for a, c, amt in legs],
        )


async def test_postings_and_entries_are_append_only(engine: AsyncEngine, uow: UnitOfWork) -> None:
    await _seed(uow)
    for statement in (
        "UPDATE postings SET amount = amount * 2",
        "DELETE FROM postings",
        "UPDATE journal_entries SET description = 'edited'",
        "DELETE FROM journal_entries",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with engine.begin() as conn:
                await conn.execute(text(statement))


async def test_unbalanced_entry_fails_at_commit(engine: AsyncEngine, uow: UnitOfWork) -> None:
    world, alice = await _seed(uow)
    with pytest.raises(DBAPIError, match="unbalanced"):
        await _insert_raw_entry(engine, [(world, "USD", -100), (alice, "USD", 99)])


async def test_entry_without_postings_is_rejected(engine: AsyncEngine) -> None:
    with pytest.raises(DBAPIError, match="at least 2 required"):
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO journal_entries (id, kind) VALUES (:id, 'manual')"),
                {"id": uuid.uuid4()},
            )


async def test_overdraft_check_constraint_backstops_the_service(
    engine: AsyncEngine, uow: UnitOfWork
) -> None:
    _, alice = await _seed(uow)
    with pytest.raises(DBAPIError, match="ck_accounts_no_overdraft"):
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE accounts SET held = balance + 1 WHERE id = :id"), {"id": alice}
            )


async def test_posting_currency_must_match_account(engine: AsyncEngine, uow: UnitOfWork) -> None:
    world, alice = await _seed(uow)
    with pytest.raises(DBAPIError, match="fk_postings_account_currency"):
        await _insert_raw_entry(engine, [(world, "EUR", -100), (alice, "EUR", 100)])
