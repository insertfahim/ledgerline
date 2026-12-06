"""FastAPI dependencies and the idempotent-response helper shared by mutating routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline import metrics
from ledgerline.api.errors import domain_error_response
from ledgerline.domain.entries import EntryKind
from ledgerline.service import idempotency
from ledgerline.service.idempotency import StoredResponse
from ledgerline.service.uow import UnitOfWork


def get_uow(request: Request) -> UnitOfWork:
    uow = request.app.state.uow
    assert isinstance(uow, UnitOfWork)
    return uow


UowDep = Annotated[UnitOfWork, Depends(get_uow)]
IdempotencyKeyHeader = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r"^[\x21-\x7e]+$",
        description="Client-generated unique key (e.g. a UUID) naming this attempt",
    ),
]

Operation = Callable[[AsyncSession], Awaitable[StoredResponse]]


async def respond_idempotently(
    *,
    uow: UnitOfWork,
    request: Request,
    key: str,
    body: BaseModel | None,
    operation: Operation,
    posts_entry: EntryKind | None = None,
) -> JSONResponse:
    """Execute ``operation`` once per key and return the (possibly replayed) response."""
    payload = body.model_dump(mode="json") if body is not None else {}
    fingerprint = idempotency.fingerprint(request.method, request.url.path, payload)
    result = await uow.run(
        lambda session: idempotency.execute(
            session,
            key=key,
            request_fingerprint=fingerprint,
            operation=operation,
            on_domain_error=domain_error_response,
        )
    )
    headers = {}
    if result.replayed:
        metrics.IDEMPOTENT_REPLAYS.inc()
        headers["Idempotent-Replayed"] = "true"
    elif posts_entry is not None and result.status < 300:
        metrics.ENTRIES_POSTED.labels(kind=posts_entry.value).inc()
    return JSONResponse(result.body, status_code=result.status, headers=headers)


def created(model: BaseModel) -> StoredResponse:
    return StoredResponse(201, model.model_dump(mode="json"))


def ok(model: BaseModel) -> StoredResponse:
    return StoredResponse(200, model.model_dump(mode="json"))
