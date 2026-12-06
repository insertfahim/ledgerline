"""Account operations."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.errors import AccountNotFound
from ledgerline.domain.money import validate_currency
from ledgerline.domain.records import AccountRecord
from ledgerline.repository import accounts as accounts_repo
from ledgerline.service import events


@dataclass(frozen=True, slots=True)
class PointInTimeBalance:
    account_id: uuid.UUID
    currency: str
    balance: int
    as_of: datetime


async def open_account(
    session: AsyncSession, *, name: str, currency: str, allow_negative: bool
) -> AccountRecord:
    """``allow_negative`` is for system accounts (e.g. an external settlement account
    that funds the ledger); customer accounts can never go below zero."""
    account = await accounts_repo.insert_account(
        session, uuid.uuid4(), name, validate_currency(currency), allow_negative
    )
    await events.account_opened(session, account)
    return account


async def get_account(session: AsyncSession, account_id: uuid.UUID) -> AccountRecord:
    account = await accounts_repo.get_account(session, account_id)
    if account is None:
        raise AccountNotFound(f"account {account_id} does not exist")
    return account


async def balance_at(
    session: AsyncSession, account_id: uuid.UUID, as_of: datetime
) -> PointInTimeBalance:
    """Posted balance at ``as_of``, recomputed from the immutable postings."""
    account = await get_account(session, account_id)
    balance = await accounts_repo.balance_as_of(session, account_id, as_of)
    return PointInTimeBalance(account.id, account.currency, balance, as_of)
