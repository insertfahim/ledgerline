"""Transaction boundary with retry of transient concurrency failures."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Final

import structlog
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledgerline import metrics

log = structlog.get_logger(__name__)

SERIALIZATION_FAILURE: Final = "40001"
DEADLOCK_DETECTED: Final = "40P01"
LOCK_NOT_AVAILABLE: Final = "55P03"
QUERY_CANCELED: Final = "57014"
RETRYABLE: Final = frozenset({SERIALIZATION_FAILURE, DEADLOCK_DETECTED})
OVERLOADED: Final = frozenset({LOCK_NOT_AVAILABLE, QUERY_CANCELED})


class ServiceBusy(Exception):
    """``lock_timeout`` or ``statement_timeout`` fired; the client should retry later."""


def sqlstate(exc: DBAPIError) -> str | None:
    """Extract the Postgres SQLSTATE from a wrapped asyncpg error."""
    for candidate in (exc.orig, getattr(exc.orig, "__cause__", None)):
        code = getattr(candidate, "sqlstate", None)
        if isinstance(code, str):
            return code
    return None


class UnitOfWork:
    """Runs a function inside one database transaction, retrying on deadlock or
    serialization failure. The whole function is re-run, so it must be free of
    side effects outside the transaction (all our services are)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], retries: int) -> None:
        self._session_factory = session_factory
        self._retries = retries

    async def run[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        attempt = 0
        while True:
            try:
                async with self._session_factory() as session, session.begin():
                    return await fn(session)
            except DBAPIError as exc:
                state = sqlstate(exc)
                if state in OVERLOADED:
                    raise ServiceBusy("database timeout (lock or statement); retry") from exc
                if state not in RETRYABLE or attempt >= self._retries:
                    raise
                attempt += 1
                metrics.TX_RETRIES.labels(sqlstate=state).inc()
                log.warning("transaction_retry", sqlstate=state, attempt=attempt)
                await asyncio.sleep(random.uniform(0, 0.01 * 2**attempt))

    async def run_snapshot[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        """Read-only REPEATABLE READ transaction: every query sees one consistent snapshot."""
        async with self._session_factory() as session, session.begin():
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            await session.execute(text("SET TRANSACTION READ ONLY"))
            return await fn(session)
