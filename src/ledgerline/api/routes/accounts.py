from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.api.deps import IdempotencyKeyHeader, UowDep, created, respond_idempotently
from ledgerline.api.errors import ERROR_RESPONSES
from ledgerline.api.schemas import AccountOut, BalanceOut, OpenAccountRequest
from ledgerline.service import accounts
from ledgerline.service.idempotency import StoredResponse

router = APIRouter(prefix="/v1/accounts", tags=["accounts"], responses=ERROR_RESPONSES)


@router.post("", status_code=201, response_model=AccountOut)
async def open_account(
    body: OpenAccountRequest, request: Request, uow: UowDep, key: IdempotencyKeyHeader
) -> JSONResponse:
    async def operation(session: AsyncSession) -> StoredResponse:
        account = await accounts.open_account(
            session, name=body.name, currency=body.currency, allow_negative=body.allow_negative
        )
        return created(AccountOut.of(account))

    return await respond_idempotently(
        uow=uow, request=request, key=key, body=body, operation=operation
    )


@router.get("/{account_id}", response_model=AccountOut)
async def get_account(account_id: uuid.UUID, uow: UowDep) -> AccountOut:
    return AccountOut.of(await uow.run(lambda s: accounts.get_account(s, account_id)))


@router.get("/{account_id}/balance", response_model=BalanceOut)
async def get_balance(
    account_id: uuid.UUID,
    uow: UowDep,
    as_of: Annotated[datetime, Query(description="ISO 8601 timestamp with offset")],
) -> BalanceOut:
    """Posted balance at a point in time, recomputed from the immutable postings."""
    view = await uow.run(lambda s: accounts.balance_at(s, account_id, as_of))
    return BalanceOut(
        account_id=view.account_id, currency=view.currency, balance=view.balance, as_of=view.as_of
    )
