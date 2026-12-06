"""Pydantic v2 request/response models. Amounts are strict integers in minor units."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from ledgerline.domain.entries import EntryKind
from ledgerline.domain.holds import HoldStatus
from ledgerline.domain.money import MAX_AMOUNT, validate_currency
from ledgerline.domain.records import AccountRecord, EntryRecord, HoldRecord

PositiveAmount = Annotated[
    int,
    Field(
        strict=True, gt=0, le=MAX_AMOUNT, description="Minor units (e.g. cents)", examples=[2500]
    ),
]
SignedAmount = Annotated[
    int,
    Field(
        strict=True,
        ge=-MAX_AMOUNT,
        le=MAX_AMOUNT,
        description="Signed minor units: positive = credit, negative = debit",
    ),
]
Currency = Annotated[
    str,
    Field(min_length=3, max_length=3, examples=["USD"]),
    AfterValidator(validate_currency),
]
Description = Annotated[str | None, Field(default=None, max_length=500)]


class RequestModel(BaseModel):
    """Strict base for request bodies: unknown fields are rejected, instances are frozen."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class OpenAccountRequest(RequestModel):
    name: str = Field(min_length=1, max_length=200)
    currency: Currency
    allow_negative: bool = Field(
        default=False, description="Only for system accounts such as external settlement"
    )


class TransferRequest(RequestModel):
    source_account_id: uuid.UUID
    destination_account_id: uuid.UUID
    amount: PositiveAmount
    currency: Currency
    description: Description = None


class PostingIn(RequestModel):
    account_id: uuid.UUID
    amount: SignedAmount
    currency: Currency


class ManualEntryRequest(RequestModel):
    postings: list[PostingIn] = Field(min_length=2, max_length=100)
    description: Description = None


class ReverseRequest(RequestModel):
    description: Description = None


class RefundRequest(RequestModel):
    amount: PositiveAmount | None = Field(default=None, description="Omit to refund the rest")
    description: Description = None


class AuthorizeHoldRequest(RequestModel):
    source_account_id: uuid.UUID
    destination_account_id: uuid.UUID
    amount: PositiveAmount
    currency: Currency
    description: Description = None
    expires_at: datetime | None = None


class CaptureHoldRequest(RequestModel):
    amount: PositiveAmount | None = Field(default=None, description="Omit to capture in full")


class AccountOut(BaseModel):
    id: uuid.UUID
    name: str
    currency: str
    allow_negative: bool
    balance: int
    held: int
    available: int
    created_at: datetime

    @classmethod
    def of(cls, record: AccountRecord) -> AccountOut:
        return cls(
            id=record.id,
            name=record.name,
            currency=record.currency,
            allow_negative=record.allow_negative,
            balance=record.balance,
            held=record.held,
            available=record.available,
            created_at=record.created_at,
        )


class BalanceOut(BaseModel):
    account_id: uuid.UUID
    currency: str
    balance: int
    as_of: datetime


class PostingOut(BaseModel):
    account_id: uuid.UUID
    amount: int
    currency: str


class EntryOut(BaseModel):
    id: uuid.UUID
    kind: EntryKind
    description: str | None
    reverses_entry_id: uuid.UUID | None
    refund_of_entry_id: uuid.UUID | None
    posted_at: datetime
    postings: list[PostingOut]

    @classmethod
    def of(cls, record: EntryRecord) -> EntryOut:
        return cls(
            id=record.id,
            kind=record.kind,
            description=record.description,
            reverses_entry_id=record.reverses_entry_id,
            refund_of_entry_id=record.refund_of_entry_id,
            posted_at=record.posted_at,
            postings=[
                PostingOut(account_id=p.account_id, amount=p.amount, currency=p.currency)
                for p in record.postings
            ],
        )


class HoldOut(BaseModel):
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

    @classmethod
    def of(cls, record: HoldRecord) -> HoldOut:
        return cls(
            id=record.id,
            source_account_id=record.source_account_id,
            destination_account_id=record.destination_account_id,
            currency=record.currency,
            amount=record.amount,
            status=record.status,
            captured_amount=record.captured_amount,
            capture_entry_id=record.capture_entry_id,
            description=record.description,
            expires_at=record.expires_at,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class DriftOut(BaseModel):
    account_id: uuid.UUID
    stored: int
    expected: int


class ReconciliationOut(BaseModel):
    ok: bool
    checked_at: datetime
    accounts_checked: int
    currency_totals: dict[str, int]
    balance_drift: list[DriftOut]
    held_drift: list[DriftOut]
    unbalanced_entries: list[uuid.UUID]


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorOut(BaseModel):
    error: ErrorDetail
