"""Journal entry and posting persistence (append-only)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.entries import EntryKind, PostingSpec
from ledgerline.domain.records import EntryRecord
from ledgerline.repository.tables import journal_entries, postings


async def insert_entry(
    session: AsyncSession,
    *,
    entry_id: uuid.UUID,
    kind: EntryKind,
    legs: Sequence[PostingSpec],
    description: str | None = None,
    reverses_entry_id: uuid.UUID | None = None,
    refund_of_entry_id: uuid.UUID | None = None,
) -> EntryRecord:
    entry_stmt = (
        insert(journal_entries)
        .values(
            id=entry_id,
            kind=kind.value,
            description=description,
            reverses_entry_id=reverses_entry_id,
            refund_of_entry_id=refund_of_entry_id,
        )
        .returning(journal_entries.c.posted_at)
    )
    posted_at = (await session.execute(entry_stmt)).scalar_one()
    await session.execute(
        insert(postings),
        [
            {
                "entry_id": entry_id,
                "account_id": leg.account_id,
                "currency": leg.currency,
                "amount": leg.amount,
                "posted_at": posted_at,
            }
            for leg in legs
        ],
    )
    return EntryRecord(
        id=entry_id,
        kind=kind,
        description=description,
        reverses_entry_id=reverses_entry_id,
        refund_of_entry_id=refund_of_entry_id,
        posted_at=posted_at,
        postings=tuple(legs),
    )


async def get_entry(
    session: AsyncSession, entry_id: uuid.UUID, *, for_update: bool = False
) -> EntryRecord | None:
    """Load an entry with its postings.

    ``for_update`` takes a row lock on the (immutable) entry row. Row locks do not fire
    UPDATE triggers, so this is how reversals and refunds of the same entry serialize.
    """
    stmt = select(journal_entries).where(journal_entries.c.id == entry_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().one_or_none()
    if row is None:
        return None
    legs_stmt = (
        select(postings.c.account_id, postings.c.amount, postings.c.currency)
        .where(postings.c.entry_id == entry_id)
        .order_by(postings.c.id)
    )
    legs = (await session.execute(legs_stmt)).all()
    return EntryRecord(
        id=row["id"],
        kind=EntryKind(row["kind"]),
        description=row["description"],
        reverses_entry_id=row["reverses_entry_id"],
        refund_of_entry_id=row["refund_of_entry_id"],
        posted_at=row["posted_at"],
        postings=tuple(PostingSpec(a, amt, cur) for a, amt, cur in legs),
    )


async def is_reversed(session: AsyncSession, entry_id: uuid.UUID) -> bool:
    stmt = select(journal_entries.c.id).where(journal_entries.c.reverses_entry_id == entry_id)
    return (await session.execute(stmt)).first() is not None


async def refunded_amount(session: AsyncSession, entry_id: uuid.UUID) -> int:
    """Total already refunded: sum of the credit legs of refunds of ``entry_id``."""
    stmt = (
        select(func.coalesce(func.sum(postings.c.amount), 0))
        .select_from(postings.join(journal_entries, postings.c.entry_id == journal_entries.c.id))
        .where(journal_entries.c.refund_of_entry_id == entry_id, postings.c.amount > 0)
    )
    return int((await session.execute(stmt)).scalar_one())
