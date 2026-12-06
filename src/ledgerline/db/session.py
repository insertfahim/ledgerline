"""Engine and session factory configuration."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ledgerline.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    """READ COMMITTED is deliberate: every invariant-bearing read takes a row lock.

    See docs/DESIGN.md ("Concurrency control") for why this beats SERIALIZABLE here.
    """
    return create_async_engine(
        settings.database_url,
        isolation_level="READ COMMITTED",
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "lock_timeout": str(settings.db_lock_timeout_ms),
                "statement_timeout": str(settings.db_statement_timeout_ms),
                "application_name": "ledgerline",
            }
        },
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
