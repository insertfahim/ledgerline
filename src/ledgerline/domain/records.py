"""Immutable read models returned by repositories and services."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from ledgerline.domain.entries import EntryKind, PostingSpec
from ledgerline.domain.holds import HoldStatus


@dataclass(frozen=True, slots=True)
class AccountRecord:
    id: uuid.UUID
    name: str
    currency: str
    allow_negative: bool
    balance: int
    held: int
    created_at: datetime

    @property
    def available(self) -> int:
        """Spendable funds: posted balance minus funds reserved by pending holds."""
        return self.balance - self.held


@dataclass(frozen=True, slots=True)
class EntryRecord:
    id: uuid.UUID
    kind: EntryKind
    description: str | None
    reverses_entry_id: uuid.UUID | None
    refund_of_entry_id: uuid.UUID | None
    posted_at: datetime
    postings: tuple[PostingSpec, ...]


@dataclass(frozen=True, slots=True)
class HoldRecord:
    id: uuid.UUID
    source_account_id: uuid.UUID
    destination_account_id: uuid.UUID
    currency: str
    amount: int
    status: HoldStatus
    captured_amount: int | None
    capture_entry_id: uuid.UUID | None
    description: str | None
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
