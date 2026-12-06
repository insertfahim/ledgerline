"""Idempotency key storage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.repository.tables import idempotency_keys


@dataclass(frozen=True, slots=True)
class StoredKey:
    fingerprint: str
    response_status: int
    response_body: dict[str, Any]


async def try_claim(session: AsyncSession, key: str, fingerprint: str) -> bool:
    """Insert the key; ``False`` if it already exists.

    If another transaction inserted the same key and has not committed yet, Postgres makes
    this INSERT wait on the unique index until that transaction finishes. So a concurrent
    retry blocks, then either sees the committed response or (if the first attempt rolled
    back) claims the key itself. No "in progress" state or polling is needed.
    """
    stmt = (
        insert(idempotency_keys)
        .values(key=key, request_fingerprint=fingerprint)
        .on_conflict_do_nothing(index_elements=[idempotency_keys.c.key])
        .returning(idempotency_keys.c.key)
    )
    return (await session.execute(stmt)).first() is not None


async def get_completed(session: AsyncSession, key: str) -> StoredKey:
    stmt = select(
        idempotency_keys.c.request_fingerprint,
        idempotency_keys.c.response_status,
        idempotency_keys.c.response_body,
    ).where(idempotency_keys.c.key == key)
    fingerprint, status, body = (await session.execute(stmt)).one()
    return StoredKey(fingerprint=fingerprint, response_status=status, response_body=body)


async def save_response(session: AsyncSession, key: str, status: int, body: dict[str, Any]) -> None:
    stmt = (
        update(idempotency_keys)
        .where(idempotency_keys.c.key == key)
        .values(response_status=status, response_body=body)
    )
    await session.execute(stmt)


async def purge_older_than(session: AsyncSession, cutoff: datetime) -> int:
    result = await session.execute(
        delete(idempotency_keys).where(idempotency_keys.c.created_at < cutoff)
    )
    return int(getattr(result, "rowcount", 0) or 0)
