"""Account persistence and row locking."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime

from sqlalchemy import BigInteger, RowMapping, column, func, insert, select, text, update, values
from sqlalchemy.dialects.postgresql import UUID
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


# Advisory keys are taken in key order, so the order is global and deadlock-free.
_ADVISORY_LOCKS = text(
    "SELECT pg_advisory_xact_lock(k) FROM ("
    " SELECT DISTINCT hashtextextended(id::text, 0) AS k"
    " FROM unnest(CAST(:ids AS uuid[])) AS id ORDER BY k) AS keys"
)


async def lock_accounts(
    session: AsyncSession, account_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, AccountRecord]:
    """Lock accounts for a balance change; returns their current state.

    1. ``pg_advisory_xact_lock`` per account, in key order. Advisory locks wait in a FIFO
       queue on a *stable* key. Row-lock waiters lose their queue position whenever the
       row is updated (each UPDATE creates a new tuple version), which under a hot
       account produced multi-second p99 starvation; see README "Performance".
    2. ``SELECT ... ORDER BY id FOR NO KEY UPDATE``: the row locks are what actually
       guarantee correctness, also against writers that skip step 1. Postgres places
       LockRows above the Sort, so rows are locked in id order. ``NO KEY UPDATE`` rather
       than ``FOR UPDATE`` because we never change the key, so it does not block the
       ``KEY SHARE`` locks that FK checks take for postings inserted by other transactions.

    Every multi-account code path goes through here, giving one global lock order.
    """
    ids = sorted(set(account_ids))
    await session.execute(_ADVISORY_LOCKS, {"ids": ids})
    stmt = (
        select(accounts)
        .where(accounts.c.id.in_(ids))
        .order_by(accounts.c.id)
        .with_for_update(key_share=True)
    )
    rows = (await session.execute(stmt)).mappings().all()
    return {row["id"]: _to_record(row) for row in rows}


async def apply_changes(
    session: AsyncSession,
    balance_deltas: Mapping[uuid.UUID, int],
    held_deltas: Mapping[uuid.UUID, int],
) -> None:
    """Apply signed balance/held deltas in one statement. Caller must hold the row locks."""
    rows = [
        (account_id, balance_deltas.get(account_id, 0), held_deltas.get(account_id, 0))
        for account_id in sorted(set(balance_deltas) | set(held_deltas))
    ]
    if not rows:
        return
    deltas = values(
        column("id", UUID(as_uuid=True)),
        column("balance_delta", BigInteger),
        column("held_delta", BigInteger),
        name="deltas",
    ).data(rows)
    stmt = (
        update(accounts)
        .where(accounts.c.id == deltas.c.id)
        .values(
            balance=accounts.c.balance + deltas.c.balance_delta,
            held=accounts.c.held + deltas.c.held_delta,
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
