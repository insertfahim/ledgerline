"""Account persistence and row locking."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime

from sqlalchemy import RowMapping, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.records import AccountRecord
from ledgerline.repository.tables import accounts, postings


def _to_record(row: RowMapping) -> AccountRecord:
    return AccountRecord(
        id=row["id"],
        name=row["name"],
        currency=row["currency"],
        allow_negative=row["allow_negative"],
        balance=row["balance"],
        held=row["held"],
        created_at=row["created_at"],
    )


async def insert_account(
    session: AsyncSession, account_id: uuid.UUID, name: str, currency: str, allow_negative: bool
) -> AccountRecord:
    stmt = (
        insert(accounts)
        .values(id=account_id, name=name, currency=currency, allow_negative=allow_negative)
        .returning(accounts)
    )
    row = (await session.execute(stmt)).mappings().one()
    return _to_record(row)


async def get_account(session: AsyncSession, account_id: uuid.UUID) -> AccountRecord | None:
    row = (
        (await session.execute(select(accounts).where(accounts.c.id == account_id)))
        .mappings()
        .one_or_none()
    )
    return _to_record(row) if row else None


async def lock_accounts(
    session: AsyncSession, account_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, AccountRecord]:
    """``SELECT ... FOR UPDATE`` the accounts, acquiring row locks in ascending id order.

    Postgres places the LockRows node above the Sort, so rows are locked in ``ORDER BY``
    order. Every code path that locks several accounts goes through here, which gives a
    single global lock order and therefore no lock-order deadlocks between transfers.
    """
    ids = sorted(set(account_ids))
    stmt = select(accounts).where(accounts.c.id.in_(ids)).order_by(accounts.c.id).with_for_update()
    rows = (await session.execute(stmt)).mappings().all()
    return {row["id"]: _to_record(row) for row in rows}


async def apply_changes(
    session: AsyncSession,
    balance_deltas: Mapping[uuid.UUID, int],
    held_deltas: Mapping[uuid.UUID, int],
) -> None:
    """Apply signed balance/held deltas. Caller must already hold the row locks."""
    for account_id in sorted(set(balance_deltas) | set(held_deltas)):
        stmt = (
            update(accounts)
            .where(accounts.c.id == account_id)
            .values(
                balance=accounts.c.balance + balance_deltas.get(account_id, 0),
                held=accounts.c.held + held_deltas.get(account_id, 0),
                updated_at=func.now(),
            )
        )
        await session.execute(stmt)


async def balance_as_of(session: AsyncSession, account_id: uuid.UUID, as_of: datetime) -> int:
    """Balance derived from the immutable postings, ignoring the cached column."""
    stmt = select(func.coalesce(func.sum(postings.c.amount), 0)).where(
        postings.c.account_id == account_id, postings.c.posted_at <= as_of
    )
    return int((await session.execute(stmt)).scalar_one())
