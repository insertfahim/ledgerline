"""Two-phase money movement: authorize (hold) -> capture or void (or expire)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.entries import EntryKind, transfer_postings
from ledgerline.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    HoldNotFound,
    ValidationFailed,
)
from ledgerline.domain.holds import HoldStatus, ensure_capturable, ensure_voidable
from ledgerline.domain.money import validate_currency
from ledgerline.domain.records import HoldRecord
from ledgerline.repository import accounts as accounts_repo
from ledgerline.repository import holds as holds_repo
from ledgerline.service import events
from ledgerline.service.ledger import check_funds, lock_and_verify, post_entry


async def authorize(
    session: AsyncSession,
    *,
    source: uuid.UUID,
    destination: uuid.UUID,
    amount: int,
    currency: str,
    description: str | None,
    expires_at: datetime | None,
) -> HoldRecord:
    """Reserve ``amount`` on ``source``: it stops being available but is not yet moved."""
    if amount <= 0:
        raise ValidationFailed("hold amount must be positive")
    if source == destination:
        raise ValidationFailed("source and destination must differ")
    validate_currency(currency)
    # Only the source is locked: authorizations to a popular merchant must not
    # serialize on the merchant's row. The destination is just checked (the composite
    # FK on holds re-checks existence and currency at INSERT).
    await _require_account(session, destination, currency)
    locked = await lock_and_verify(session, {source: currency})
    held_deltas = {source: amount}
    check_funds(locked, {}, held_deltas)
    await accounts_repo.apply_changes(session, {}, held_deltas)
    hold = await holds_repo.insert_hold(
        session,
        hold_id=uuid.uuid4(),
        source=source,
        destination=destination,
        currency=currency,
        amount=amount,
        description=description,
        expires_at=expires_at,
    )
    await events.hold_changed(session, hold)
    return hold


async def _require_account(session: AsyncSession, account_id: uuid.UUID, currency: str) -> None:
    account = await accounts_repo.get_account(session, account_id)
    if account is None:
        raise AccountNotFound(f"account {account_id} does not exist")
    if account.currency != currency:
        raise CurrencyMismatch(f"account {account_id} holds {account.currency}, not {currency}")


async def get_hold(session: AsyncSession, hold_id: uuid.UUID) -> HoldRecord:
    hold = await holds_repo.get_hold(session, hold_id)
    if hold is None:
        raise HoldNotFound(f"hold {hold_id} does not exist")
    return hold


async def _lock_hold(session: AsyncSession, hold_id: uuid.UUID) -> HoldRecord:
    hold = await holds_repo.get_hold(session, hold_id, for_update=True)
    if hold is None:
        raise HoldNotFound(f"hold {hold_id} does not exist")
    return hold


async def capture(
    session: AsyncSession, *, hold_id: uuid.UUID, amount: int | None, now: datetime
) -> HoldRecord:
    """Move up to the held amount; any uncaptured remainder is released in the same entry."""
    hold = await _lock_hold(session, hold_id)
    capture_amount = hold.amount if amount is None else amount
    ensure_capturable(hold.status, hold.amount, capture_amount, hold.expires_at, now)
    entry = await post_entry(
        session,
        kind=EntryKind.HOLD_CAPTURE,
        legs=transfer_postings(
            hold.source_account_id, hold.destination_account_id, capture_amount, hold.currency
        ),
        description=hold.description or f"capture of hold {hold.id}",
        release_held={hold.source_account_id: hold.amount},
    )
    captured = await holds_repo.set_status(
        session,
        hold.id,
        HoldStatus.CAPTURED,
        captured_amount=capture_amount,
        capture_entry_id=entry.id,
    )
    await events.hold_changed(session, captured)
    return captured


async def void(session: AsyncSession, *, hold_id: uuid.UUID) -> HoldRecord:
    hold = await _lock_hold(session, hold_id)
    ensure_voidable(hold.status)
    await accounts_repo.lock_accounts(session, [hold.source_account_id])
    await accounts_repo.apply_changes(session, {}, {hold.source_account_id: -hold.amount})
    voided = await holds_repo.set_status(session, hold.id, HoldStatus.VOIDED)
    await events.hold_changed(session, voided)
    return voided


async def expire_due(session: AsyncSession, *, now: datetime, limit: int) -> int:
    """Release pending holds past their expiry. Returns how many were expired.

    All source accounts of the batch are locked in one sorted call so the sweeper obeys
    the same global account lock order as transfers.
    """
    due = await holds_repo.lock_due_for_expiry(session, now, limit)
    if not due:
        return 0
    released: dict[uuid.UUID, int] = defaultdict(int)
    for hold in due:
        released[hold.source_account_id] -= hold.amount
    await accounts_repo.lock_accounts(session, released)
    await accounts_repo.apply_changes(session, {}, released)
    for hold in due:
        expired = await holds_repo.set_status(session, hold.id, HoldStatus.EXPIRED)
        await events.hold_changed(session, expired)
    return len(due)
