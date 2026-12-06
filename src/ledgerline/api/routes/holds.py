from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.api.deps import (
    IdempotencyKeyHeader,
    UowDep,
    created,
    ok,
    respond_idempotently,
)
from ledgerline.api.errors import ERROR_RESPONSES
from ledgerline.api.schemas import AuthorizeHoldRequest, CaptureHoldRequest, HoldOut
from ledgerline.domain.entries import EntryKind
from ledgerline.service import holds
from ledgerline.service.idempotency import StoredResponse

router = APIRouter(prefix="/v1/holds", tags=["holds"], responses=ERROR_RESPONSES)


@router.post("", status_code=201, response_model=HoldOut)
async def authorize(
    body: AuthorizeHoldRequest, request: Request, uow: UowDep, key: IdempotencyKeyHeader
) -> JSONResponse:
    """Phase one: reserve funds on the source account."""

    async def operation(session: AsyncSession) -> StoredResponse:
        hold = await holds.authorize(
            session,
            source=body.source_account_id,
            destination=body.destination_account_id,
            amount=body.amount,
            currency=body.currency,
            description=body.description,
            expires_at=body.expires_at,
        )
        return created(HoldOut.of(hold))

    return await respond_idempotently(
        uow=uow, request=request, key=key, body=body, operation=operation
    )


@router.get("/{hold_id}", response_model=HoldOut)
async def get_hold(hold_id: uuid.UUID, uow: UowDep) -> HoldOut:
    return HoldOut.of(await uow.run(lambda s: holds.get_hold(s, hold_id)))


@router.post("/{hold_id}/capture", response_model=HoldOut)
async def capture(
    hold_id: uuid.UUID,
    request: Request,
    uow: UowDep,
    key: IdempotencyKeyHeader,
    body: CaptureHoldRequest | None = None,
) -> JSONResponse:
    """Phase two: move the captured amount and release the rest of the reservation."""
    amount = body.amount if body else None

    async def operation(session: AsyncSession) -> StoredResponse:
        hold = await holds.capture(session, hold_id=hold_id, amount=amount, now=datetime.now(UTC))
        return ok(HoldOut.of(hold))

    return await respond_idempotently(
        uow=uow,
        request=request,
        key=key,
        body=body,
        operation=operation,
        posts_entry=EntryKind.HOLD_CAPTURE,
    )


@router.post("/{hold_id}/void", response_model=HoldOut)
async def void(
    hold_id: uuid.UUID, request: Request, uow: UowDep, key: IdempotencyKeyHeader
) -> JSONResponse:
    """Cancel a pending hold and release the reserved funds."""

    async def operation(session: AsyncSession) -> StoredResponse:
        return ok(HoldOut.of(await holds.void(session, hold_id=hold_id)))

    return await respond_idempotently(
        uow=uow, request=request, key=key, body=None, operation=operation
    )
