"""Health, readiness, metrics and on-demand reconciliation."""

from __future__ import annotations

import os

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest, multiprocess
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ledgerline.api.deps import UowDep
from ledgerline.api.schemas import ReconciliationOut
from ledgerline.service.reconciliation import reconcile

router = APIRouter(tags=["operations"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness: the process is up and serving requests."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Readiness: the database is reachable."""
    engine: AsyncEngine = request.app.state.engine
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        return JSONResponse({"status": "unavailable", "detail": type(exc).__name__}, 503)
    return JSONResponse({"status": "ready"})


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> Response:
    """With several uvicorn workers each process writes its samples to
    ``PROMETHEUS_MULTIPROC_DIR``; aggregate them so one scrape sees the whole API."""
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/v1/reconciliation", response_model=ReconciliationOut)
async def run_reconciliation(uow: UowDep) -> ReconciliationOut:
    """Check all ledger invariants against one consistent snapshot (full scan)."""
    report = await uow.run_snapshot(reconcile)
    return ReconciliationOut.model_validate(report, from_attributes=True)
