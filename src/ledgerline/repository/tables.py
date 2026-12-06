"""Core ``Table`` handles; repositories use Core statements, not the ORM unit of work."""

from __future__ import annotations

from sqlalchemy import Table

from ledgerline.db.models import (
    Account,
    Base,
    Hold,
    IdempotencyKey,
    JournalEntry,
    OutboxEvent,
    Posting,
    ProcessedEvent,
)


def _table(model: type[Base]) -> Table:
    table = model.__table__
    assert isinstance(table, Table)
    return table


accounts = _table(Account)
journal_entries = _table(JournalEntry)
postings = _table(Posting)
holds = _table(Hold)
idempotency_keys = _table(IdempotencyKey)
outbox = _table(OutboxEvent)
processed_events = _table(ProcessedEvent)
