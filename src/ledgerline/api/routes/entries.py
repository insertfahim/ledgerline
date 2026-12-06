from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.api.deps import IdempotencyKeyHeader, UowDep, created, respond_idempotently
from ledgerline.api.errors import ERROR_RESPONSES
from ledgerline.api.schemas import (
    EntryOut,
    ManualEntryRequest,
    RefundRequest,
    ReverseRequest,
    TransferRequest,
)
from ledgerline.domain.entries import EntryKind, PostingSpec
from ledgerline.service import transfers
from ledgerline.service.idempotency import StoredResponse

router = APIRouter(prefix="/v1", tags=["entries"], responses=ERROR_RESPONSES)


@router.post("/transfers", status_code=201, response_model=EntryOut)
async def create_transfer(
    body: TransferRequest, request: Request, uow: UowDep, key: IdempotencyKeyHeader
) -> JSONResponse:
    """Move ``amount`` from source to destination as one balanced journal entry."""

    async def operation(session: AsyncSession) -> StoredResponse:
        entry = await transfers.transfer(
            session,
            source=body.source_account_id,
            destination=body.destination_account_id,
            amount=body.amount,
            currency=body.currency,
            description=body.description,
        )
        return created(EntryOut.of(entry))

    return await respond_idempotently(
        uow=uow,
        request=request,
        key=key,
        body=body,
        operation=operation,
        posts_entry=EntryKind.TRANSFER,
    )


@router.post("/entries", status_code=201, response_model=EntryOut)
async def create_entry(
    body: ManualEntryRequest, request: Request, uow: UowDep, key: IdempotencyKeyHeader
) -> JSONResponse:
    """Post an arbitrary multi-leg entry; legs must sum to zero in every currency."""
    legs = [PostingSpec(p.account_id, p.amount, p.currency) for p in body.postings]

    async def operation(session: AsyncSession) -> StoredResponse:
        entry = await transfers.post_manual_entry(session, legs=legs, description=body.description)
        return created(EntryOut.of(entry))

    return await respond_idempotently(
        uow=uow,
        request=request,
        key=key,
        body=body,
        operation=operation,
        posts_entry=EntryKind.MANUAL,
    )


@router.get("/entries/{entry_id}", response_model=EntryOut)
async def get_entry(entry_id: uuid.UUID, uow: UowDep) -> EntryOut:
    return EntryOut.of(await uow.run(lambda s: transfers.get_entry(s, entry_id)))


@router.post("/entries/{entry_id}/reversal", status_code=201, response_model=EntryOut)
async def reverse_entry(
    entry_id: uuid.UUID,
    request: Request,
    uow: UowDep,
    key: IdempotencyKeyHeader,
    body: ReverseRequest | None = None,
) -> JSONResponse:
    """Append the mirror image of an entry. Entries are never edited or deleted."""
    description = body.description if body else None

    async def operation(session: AsyncSession) -> StoredResponse:
        entry = await transfers.reverse(session, entry_id=entry_id, description=description)
        return created(EntryOut.of(entry))

    return await respond_idempotently(
        uow=uow,
        request=request,
        key=key,
        body=body,
        operation=operation,
        posts_entry=EntryKind.REVERSAL,
    )


@router.post("/entries/{entry_id}/refunds", status_code=201, response_model=EntryOut)
async def refund_entry(
    entry_id: uuid.UUID,
    request: Request,
    uow: UowDep,
    key: IdempotencyKeyHeader,
    body: RefundRequest | None = None,
) -> JSONResponse:
    """Refund all or part of a transfer or capture; total refunds never exceed it."""
    amount = body.amount if body else None
    description = body.description if body else None

    async def operation(session: AsyncSession) -> StoredResponse:
        entry = await transfers.refund(
            session, entry_id=entry_id, amount=amount, description=description
        )
        return created(EntryOut.of(entry))

    return await respond_idempotently(
        uow=uow,
        request=request,
        key=key,
        body=body,
        operation=operation,
        posts_entry=EntryKind.REFUND,
    )
