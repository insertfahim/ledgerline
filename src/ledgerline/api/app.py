"""FastAPI application factory (``uvicorn ledgerline.api.app:create_app --factory``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ledgerline import __version__
from ledgerline.api.errors import install_error_handlers
from ledgerline.api.middleware import ObservabilityMiddleware
from ledgerline.api.routes import accounts, entries, holds, ops
from ledgerline.config import Settings, get_settings
from ledgerline.db.session import create_engine, create_session_factory
from ledgerline.logging import configure_logging
from ledgerline.service.uow import UnitOfWork

DESCRIPTION = """
A correctness-first double-entry ledger.

* Amounts are **integers in minor units** (cents); floats are rejected.
* Every mutating endpoint requires an `Idempotency-Key` header. Retries with the same key
  and payload replay the original response (`Idempotent-Replayed: true`); reusing a key
  with a different payload returns `409 idempotency_key_reused`.
* Posting sign convention: **positive = credit, negative = debit**; every entry sums to
  zero per currency.
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level, settings.log_json)
        engine = create_engine(settings)
        app.state.engine = engine
        app.state.uow = UnitOfWork(create_session_factory(engine), settings.max_transaction_retries)
        yield
        await engine.dispose()

    app = FastAPI(
        title="ledgerline",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(ObservabilityMiddleware)
    for module in (accounts, entries, holds, ops):
        app.include_router(module.router)
    return app
