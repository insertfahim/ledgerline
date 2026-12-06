"""Ledger-wide invariant checks (run inside a REPEATABLE READ snapshot)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.holds import HoldStatus
from ledgerline.repository.tables import accounts, holds, postings

SAMPLE_LIMIT = 100


@dataclass(frozen=True, slots=True)
class AccountDrift:
    account_id: uuid.UUID
    stored: int
    expected: int


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    checked_at: datetime
    accounts_checked: int
    currency_totals: dict[str, int]
    balance_drift: list[AccountDrift]
    held_drift: list[AccountDrift]
    unbalanced_entries: list[uuid.UUID]

    @property
    def imbalanced_currencies(self) -> dict[str, int]:
        return {cur: total for cur, total in self.currency_totals.items() if total != 0}

    @property
    def ok(self) -> bool:
        return not (
            self.imbalanced_currencies
            or self.balance_drift
            or self.held_drift
            or self.unbalanced_entries
        )


async def _currency_totals(session: AsyncSession) -> dict[str, int]:
    """Global invariant: account balances in each currency sum to exactly zero."""
    stmt = select(accounts.c.currency, func.sum(accounts.c.balance)).group_by(accounts.c.currency)
    return {cur: int(total) for cur, total in (await session.execute(stmt)).all()}


async def _balance_drift(session: AsyncSession) -> list[AccountDrift]:
    """Cached ``accounts.balance`` must equal the sum of the account's postings."""
    derived = (
        select(postings.c.account_id, func.sum(postings.c.amount).label("total"))
        .group_by(postings.c.account_id)
        .subquery()
    )
    expected = func.coalesce(derived.c.total, 0)
    stmt = (
        select(accounts.c.id, accounts.c.balance, expected)
        .outerjoin(derived, derived.c.account_id == accounts.c.id)
        .where(accounts.c.balance != expected)
        .limit(SAMPLE_LIMIT)
    )
    return [AccountDrift(a, int(s), int(e)) for a, s, e in (await session.execute(stmt)).all()]


async def _held_drift(session: AsyncSession) -> list[AccountDrift]:
    """Cached ``accounts.held`` must equal the sum of the account's pending holds."""
    pending = (
        select(holds.c.source_account_id, func.sum(holds.c.amount).label("total"))
        .where(holds.c.status == HoldStatus.PENDING.value)
        .group_by(holds.c.source_account_id)
        .subquery()
    )
    expected = func.coalesce(pending.c.total, 0)
    stmt = (
        select(accounts.c.id, accounts.c.held, expected)
        .outerjoin(pending, pending.c.source_account_id == accounts.c.id)
        .where(accounts.c.held != expected)
        .limit(SAMPLE_LIMIT)
    )
    return [AccountDrift(a, int(s), int(e)) for a, s, e in (await session.execute(stmt)).all()]


async def _unbalanced_entries(session: AsyncSession) -> list[uuid.UUID]:
    stmt = (
        select(postings.c.entry_id)
        .group_by(postings.c.entry_id, postings.c.currency)
        .having(func.sum(postings.c.amount) != 0)
        .limit(SAMPLE_LIMIT)
    )
    return list((await session.execute(stmt)).scalars().all())


async def reconcile(session: AsyncSession) -> ReconciliationReport:
    checked_at = (await session.execute(select(func.now()))).scalar_one()
    count = (await session.execute(select(func.count()).select_from(accounts))).scalar_one()
    return ReconciliationReport(
        checked_at=checked_at,
        accounts_checked=int(count),
        currency_totals=await _currency_totals(session),
        balance_drift=await _balance_drift(session),
        held_drift=await _held_drift(session),
        unbalanced_entries=await _unbalanced_entries(session),
    )
