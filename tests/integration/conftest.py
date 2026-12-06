"""Integration fixtures backed by a real PostgreSQL (and Redis where needed).

Set ``LEDGERLINE_TEST_DATABASE_URL`` / ``LEDGERLINE_TEST_REDIS_URL`` to use existing
servers (CI service containers); otherwise throwaway containers are started with
testcontainers. Tests never touch the database named by ``LEDGERLINE_DATABASE_URL``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from ledgerline.config import Settings
from ledgerline.db.session import create_engine, create_session_factory
from ledgerline.service.uow import UnitOfWork

ROOT = Path(__file__).resolve().parents[2]
TABLES = "outbox, processed_events, idempotency_keys, holds, postings, journal_entries, accounts"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/integration" in str(item.path):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if url := os.environ.get("LEDGERLINE_TEST_DATABASE_URL"):
        yield url
        return
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    if url := os.environ.get("LEDGERLINE_TEST_REDIS_URL"):
        yield url
        return
    from testcontainers.community.redis import RedisContainer

    with RedisContainer("redis:7-alpine") as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest.fixture(scope="session")
def migrated_database(database_url: str) -> str:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = database_url
    config.attributes["configure_logger"] = False
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    return database_url


@pytest.fixture(scope="session")
def settings(migrated_database: str) -> Settings:
    return Settings(
        database_url=migrated_database,
        db_pool_size=40,
        db_max_overflow=10,
        db_lock_timeout_ms=10_000,
        max_transaction_retries=5,
        log_json=False,
    )


@pytest.fixture(scope="session")
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(settings)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(engine)


@pytest.fixture
def uow(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> UnitOfWork:
    return UnitOfWork(session_factory, settings.max_transaction_retries)


@pytest.fixture(autouse=True)
async def clean_database(engine: AsyncEngine) -> None:
    # TRUNCATE does not fire the row-level append-only triggers, so tests can reset state.
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def redis(redis_url: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(redis_url, decode_responses=True)
    await client.flushdb()
    yield client
    await client.aclose()
