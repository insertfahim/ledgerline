"""Small builders shared by integration tests."""

from __future__ import annotations

import uuid

from ledgerline.domain.records import AccountRecord
from ledgerline.service import accounts, transfers
from ledgerline.service.uow import UnitOfWork


async def open_account(
    uow: UnitOfWork, currency: str = "USD", *, allow_negative: bool = False, name: str = "acct"
) -> AccountRecord:
    return await uow.run(
        lambda s: accounts.open_account(
            s, name=name, currency=currency, allow_negative=allow_negative
        )
    )


async def funding_account(uow: UnitOfWork, currency: str = "USD") -> AccountRecord:
    """A system account allowed to go negative: the ledger's view of outside money."""
    return await open_account(uow, currency, allow_negative=True, name=f"external:{currency}")


async def fund(
    uow: UnitOfWork, source: uuid.UUID, target: uuid.UUID, amount: int, currency: str = "USD"
) -> None:
    await uow.run(
        lambda s: transfers.transfer(
            s,
            source=source,
            destination=target,
            amount=amount,
            currency=currency,
            description="funding",
        )
    )


async def balance_of(uow: UnitOfWork, account_id: uuid.UUID) -> int:
    account = await uow.run(lambda s: accounts.get_account(s, account_id))
    return account.balance


async def available_of(uow: UnitOfWork, account_id: uuid.UUID) -> int:
    account = await uow.run(lambda s: accounts.get_account(s, account_id))
    return account.available
