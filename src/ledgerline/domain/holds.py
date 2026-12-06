"""Two-phase payment holds (authorize -> capture | void | expire)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from ledgerline.domain.errors import HoldExpired, InvalidHoldState, ValidationFailed


class HoldStatus(StrEnum):
    PENDING = "pending"
    CAPTURED = "captured"
    VOIDED = "voided"
    EXPIRED = "expired"


def ensure_capturable(
    status: HoldStatus,
    amount: int,
    capture_amount: int,
    expires_at: datetime | None,
    now: datetime,
) -> None:
    """A hold can be captured once, while pending and unexpired, for at most its amount."""
    if status is not HoldStatus.PENDING:
        raise InvalidHoldState(f"hold is {status.value}; only pending holds can be captured")
    if expires_at is not None and expires_at <= now:
        raise HoldExpired("hold has expired")
    if capture_amount <= 0:
        raise ValidationFailed("capture amount must be positive")
    if capture_amount > amount:
        raise ValidationFailed("capture amount exceeds the held amount")


def ensure_voidable(status: HoldStatus) -> None:
    if status is not HoldStatus.PENDING:
        raise InvalidHoldState(f"hold is {status.value}; only pending holds can be voided")
