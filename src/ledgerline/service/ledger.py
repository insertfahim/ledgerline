"""The single code path that writes journal entries and moves balances."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.entries import EntryKind, PostingSpec, net_by_account, validate_entry
from ledgerline.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    InsufficientFunds,
    ValidationFailed,
)
from ledgerline.domain.money import MAX_AMOUNT
from ledgerline.domain.records import AccountRecord, EntryRecord
from ledgerline.repository import accounts as accounts_repo
from ledgerline.repository import entries as entries_repo
from ledgerline.service import events


async def lock_and_verify(
    session: AsyncSession, required: Mapping[uuid.UUID, str]
) -> dict[uuid.UUID, AccountRecord]:
    """Lock the given accounts (in id order) and check they exist in the expected currency."""
    locked = await accounts_repo.lock_accounts(session, required)
    for account_id, currency in required.items():
        account = locked.get(account_id)
        if account is None:
            raise AccountNotFound(f"account {account_id} does not exist")
        if account.currency != currency:
            raise CurrencyMismatch(f"account {account_id} holds {account.currency}, not {currency}")
    return locked


def check_funds(
    locked: Mapping[uuid.UUID, AccountRecord],
    balance_deltas: Mapping[uuid.UUID, int],
    held_deltas: Mapping[uuid.UUID, int],
) -> None:
    """Reject changes that would overdraw an account or overflow BIGINT."""
    for account_id in set(balance_deltas) | set(held_deltas):
        account = locked[account_id]
        balance = account.balance + balance_deltas.get(account_id, 0)
        held = account.held + held_deltas.get(account_id, 0)
        if abs(balance) > MAX_AMOUNT or held > MAX_AMOUNT:
            raise ValidationFailed(f"account {account_id} balance would overflow")
        spends = balance_deltas.get(account_id, 0) < 0 or held_deltas.get(account_id, 0) > 0
        if spends and not account.allow_negative and balance - held < 0:
            raise InsufficientFunds(
                f"account {account_id} has {account.available} available "
                f"and would be short by {held - balance}"
            )


async def post_entry(
    session: AsyncSession,
    *,
    kind: EntryKind,
    legs: Sequence[PostingSpec],
    description: str | None = None,
    reverses_entry_id: uuid.UUID | None = None,
    refund_of_entry_id: uuid.UUID | None = None,
    release_held: Mapping[uuid.UUID, int] | None = None,
) -> EntryRecord:
    """Validate, lock, check funds, apply balances, append the entry and its outbox event.

    ``release_held`` frees reserved funds in the same step (used by hold capture), so the
    funds check sees the hold released and the capture debit applied atomically.
    """
    validate_entry(legs)
    balance_deltas = net_by_account(legs)
    held_deltas = {acct: -amount for acct, amount in (release_held or {}).items()}
    required = {leg.account_id: leg.currency for leg in legs}
    locked = await lock_and_verify(session, required)
    check_funds(locked, balance_deltas, held_deltas)
    await accounts_repo.apply_changes(session, balance_deltas, held_deltas)
    entry = await entries_repo.insert_entry(
        session,
        entry_id=uuid.uuid4(),
        kind=kind,
        legs=legs,
        description=description,
        reverses_entry_id=reverses_entry_id,
        refund_of_entry_id=refund_of_entry_id,
    )
    await events.entry_posted(session, entry)
    return entry
