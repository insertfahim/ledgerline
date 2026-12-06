"""Mapping of domain errors to HTTP responses with a stable error envelope."""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ledgerline import metrics
from ledgerline.api.schemas import ErrorOut
from ledgerline.domain import errors as e
from ledgerline.service.idempotency import StoredResponse
from ledgerline.service.uow import ServiceBusy

log = structlog.get_logger(__name__)

# Most specific classes first; the first isinstance match wins.
STATUS_BY_ERROR: tuple[tuple[type[e.DomainError], int], ...] = (
    (e.NotFound, 404),
    (e.Conflict, 409),
    (e.InsufficientFunds, 422),
    (e.RefundExceedsRemaining, 422),
    (e.NotRefundable, 422),
    (e.ValidationFailed, 422),
)

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorOut} for status in (404, 409, 422, 503)
}


def error_body(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def status_for(exc: e.DomainError) -> int:
    return next((status for cls, status in STATUS_BY_ERROR if isinstance(exc, cls)), 400)


def domain_error_response(exc: e.DomainError) -> StoredResponse:
    metrics.DOMAIN_REJECTIONS.labels(code=exc.code).inc()
    return StoredResponse(status_for(exc), error_body(exc.code, exc.message))


async def _on_domain_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, e.DomainError)
    response = domain_error_response(exc)
    return JSONResponse(response.body, status_code=response.status)


async def _on_busy(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(error_body("busy", str(exc)), status_code=503, headers={"Retry-After": "1"})


async def _on_validation(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    details = "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
    )
    return JSONResponse(error_body("validation_failed", details), status_code=422)


async def _on_unexpected(request: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled_error", path=request.url.path, error=type(exc).__name__)
    return JSONResponse(error_body("internal_error", "internal server error"), status_code=500)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(e.DomainError, _on_domain_error)
    app.add_exception_handler(ServiceBusy, _on_busy)
    app.add_exception_handler(RequestValidationError, _on_validation)
    app.add_exception_handler(Exception, _on_unexpected)
