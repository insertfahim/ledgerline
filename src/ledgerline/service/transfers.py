"""Transfers, manual entries, reversals and refunds."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.entries import (
    EntryKind,
    PostingSpec,
    reversal_postings,
    transfer_postings,
)
from ledgerline.domain.errors import (
    AlreadyReversed,
    EntryNotFound,
    NotRefundable,
    RefundExceedsRemaining,
    ValidationFailed,
)
from ledgerline.domain.records import EntryRecord
from ledgerline.repository import entries as entries_repo
from ledgerline.service.ledger import post_entry

REVERSIBLE = frozenset({EntryKind.MANUAL, EntryKind.TRANSFER, EntryKind.HOLD_CAPTURE})
REFUNDABLE = frozenset({EntryKind.TRANSFER, EntryKind.HOLD_CAPTURE})


async def transfer(
    session: AsyncSession,
    *,
    source: uuid.UUID,
    destination: uuid.UUID,
    amount: int,
    currency: str,
    description: str | None,
) -> EntryRecord:
    legs = transfer_postings(source, destination, amount, currency)
    return await post_entry(session, kind=EntryKind.TRANSFER, legs=legs, description=description)


async def post_manual_entry(
    session: AsyncSession, *, legs: Sequence[PostingSpec], description: str | None
) -> EntryRecord:
    """Arbitrary balanced multi-leg entry (e.g. fees, FX, splits)."""
    return await post_entry(session, kind=EntryKind.MANUAL, legs=legs, description=description)


async def get_entry(session: AsyncSession, entry_id: uuid.UUID) -> EntryRecord:
    entry = await entries_repo.get_entry(session, entry_id)
    if entry is None:
        raise EntryNotFound(f"entry {entry_id} does not exist")
    return entry


async def _lock_entry(session: AsyncSession, entry_id: uuid.UUID) -> EntryRecord:
    entry = await entries_repo.get_entry(session, entry_id, for_update=True)
    if entry is None:
        raise EntryNotFound(f"entry {entry_id} does not exist")
    return entry


async def reverse(
    session: AsyncSession, *, entry_id: uuid.UUID, description: str | None
) -> EntryRecord:
    """Append a mirror-image entry. The original is never modified.

    Lock order: the original entry row first, then accounts (inside ``post_entry``).
    The ``UNIQUE(reverses_entry_id)`` constraint is a second line of defence.
    """
    original = await _lock_entry(session, entry_id)
    if original.kind not in REVERSIBLE:
        raise ValidationFailed(f"{original.kind.value} entries cannot be reversed")
    if await entries_repo.is_reversed(session, entry_id):
        raise AlreadyReversed(f"entry {entry_id} has already been reversed")
    if await entries_repo.refunded_amount(session, entry_id) > 0:
        raise NotRefundable(f"entry {entry_id} has refunds; refund the remainder instead")
    return await post_entry(
        session,
        kind=EntryKind.REVERSAL,
        legs=reversal_postings(original.postings),
        description=description or f"reversal of {entry_id}",
        reverses_entry_id=entry_id,
    )


async def refund(
    session: AsyncSession, *, entry_id: uuid.UUID, amount: int | None, description: str | None
) -> EntryRecord:
    """Full or partial refund of a transfer/capture; cumulative refunds are capped."""
    original = await _lock_entry(session, entry_id)
    if original.kind not in REFUNDABLE:
        raise NotRefundable(f"{original.kind.value} entries cannot be refunded")
    if await entries_repo.is_reversed(session, entry_id):
        raise NotRefundable(f"entry {entry_id} was reversed")
    debit = next(p for p in original.postings if p.amount < 0)
    credit = next(p for p in original.postings if p.amount > 0)
    remaining = credit.amount - await entries_repo.refunded_amount(session, entry_id)
    if remaining == 0:
        raise RefundExceedsRemaining(f"entry {entry_id} is already fully refunded")
    refund_amount = remaining if amount is None else amount
    if refund_amount <= 0:
        raise ValidationFailed("refund amount must be positive")
    if refund_amount > remaining:
        raise RefundExceedsRemaining(f"refund of {refund_amount} exceeds remaining {remaining}")
    legs = transfer_postings(credit.account_id, debit.account_id, refund_amount, credit.currency)
    return await post_entry(
        session,
        kind=EntryKind.REFUND,
        legs=legs,
        description=description or f"refund of {entry_id}",
        refund_of_entry_id=entry_id,
    )
