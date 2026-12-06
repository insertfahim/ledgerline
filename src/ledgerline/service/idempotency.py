"""Exactly-once request semantics on top of at-least-once clients.

The idempotency key row is written in the *same transaction* as the business effect,
so either both commit (and retries replay the stored response) or neither does (and a
retry executes the request afresh). See ``repository.idempotency.try_claim`` for how
concurrent duplicates are serialized by the unique index.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.errors import DomainError, IdempotencyKeyReused
from ledgerline.repository import idempotency as idem_repo


@dataclass(frozen=True, slots=True)
class StoredResponse:
    status: int
    body: dict[str, Any]
    replayed: bool = False


def fingerprint(method: str, path: str, payload: dict[str, Any]) -> str:
    """Stable hash of the request: canonical JSON, so key order/whitespace don't matter."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{method.upper()} {path}\n{canonical}".encode()).hexdigest()


async def execute(
    session: AsyncSession,
    *,
    key: str,
    request_fingerprint: str,
    operation: Callable[[AsyncSession], Awaitable[StoredResponse]],
    on_domain_error: Callable[[DomainError], StoredResponse],
) -> StoredResponse:
    """Run ``operation`` at most once per key; replay its stored outcome afterwards.

    Business-rule rejections (insufficient funds, ...) are outcomes too: they are stored
    and replayed, matching how payment APIs treat a key as naming one attempt. The
    rejected operation's partial writes are rolled back to a savepoint first.
    """
    if not await idem_repo.try_claim(session, key, request_fingerprint):
        stored = await idem_repo.get_completed(session, key)
        if stored.fingerprint != request_fingerprint:
            raise IdempotencyKeyReused(
                "this Idempotency-Key was already used with a different request"
            )
        return StoredResponse(stored.response_status, stored.response_body, replayed=True)
    try:
        async with session.begin_nested():
            response = await operation(session)
    except DomainError as exc:
        response = on_domain_error(exc)
    await idem_repo.save_response(session, key, response.status, response.body)
    return response
