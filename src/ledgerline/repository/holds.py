"""Hold (authorization) persistence."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import RowMapping, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.holds import HoldStatus
from ledgerline.domain.records import HoldRecord
from ledgerline.repository.tables import holds


def _to_record(row: RowMapping) -> HoldRecord:
    return HoldRecord(
        id=row["id"],
        source_account_id=row["source_account_id"],
        destination_account_id=row["destination_account_id"],
        currency=row["currency"],
        amount=row["amount"],
        status=HoldStatus(row["status"]),
        captured_amount=row["captured_amount"],
        capture_entry_id=row["capture_entry_id"],
        description=row["description"],
        expires_at=row["expires_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def insert_hold(
    session: AsyncSession,
    *,
    hold_id: uuid.UUID,
    source: uuid.UUID,
    destination: uuid.UUID,
    currency: str,
    amount: int,
    description: str | None,
    expires_at: datetime | None,
) -> HoldRecord:
    stmt = (
        insert(holds)
        .values(
            id=hold_id,
            source_account_id=source,
            destination_account_id=destination,
            currency=currency,
            amount=amount,
            status=HoldStatus.PENDING.value,
            description=description,
            expires_at=expires_at,
        )
        .returning(holds)
    )
    return _to_record((await session.execute(stmt)).mappings().one())


async def get_hold(
    session: AsyncSession, hold_id: uuid.UUID, *, for_update: bool = False
) -> HoldRecord | None:
    stmt = select(holds).where(holds.c.id == hold_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().one_or_none()
    return _to_record(row) if row else None


async def set_status(
    session: AsyncSession,
    hold_id: uuid.UUID,
    status: HoldStatus,
    *,
    captured_amount: int | None = None,
    capture_entry_id: uuid.UUID | None = None,
) -> HoldRecord:
    stmt = (
        update(holds)
        .where(holds.c.id == hold_id)
        .values(
            status=status.value,
            captured_amount=captured_amount,
            capture_entry_id=capture_entry_id,
            updated_at=func.now(),
        )
        .returning(holds)
    )
    return _to_record((await session.execute(stmt)).mappings().one())


async def lock_due_for_expiry(session: AsyncSession, now: datetime, limit: int) -> list[HoldRecord]:
    """Pending holds past expiry. SKIP LOCKED lets several sweepers run without blocking
    on (or double-processing) holds that a capture/void is already working on."""
    stmt = (
        select(holds)
        .where(holds.c.status == HoldStatus.PENDING.value, holds.c.expires_at <= now)
        .order_by(holds.c.expires_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return [_to_record(row) for row in (await session.execute(stmt)).mappings().all()]
