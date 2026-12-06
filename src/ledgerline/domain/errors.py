"""Domain errors. Each carries a stable machine-readable code."""

from __future__ import annotations


class DomainError(Exception):
    """Base class for business-rule violations."""

    code: str = "domain_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ValidationFailed(DomainError):
    code = "validation_failed"


class UnsupportedCurrency(ValidationFailed):
    code = "unsupported_currency"


class UnbalancedEntry(ValidationFailed):
    code = "unbalanced_entry"


class CurrencyMismatch(ValidationFailed):
    code = "currency_mismatch"


class NotFound(DomainError):
    code = "not_found"


class AccountNotFound(NotFound):
    code = "account_not_found"


class EntryNotFound(NotFound):
    code = "entry_not_found"


class HoldNotFound(NotFound):
    code = "hold_not_found"


class InsufficientFunds(DomainError):
    code = "insufficient_funds"


class Conflict(DomainError):
    code = "conflict"


class InvalidHoldState(Conflict):
    code = "invalid_hold_state"


class HoldExpired(Conflict):
    code = "hold_expired"


class AlreadyReversed(Conflict):
    code = "already_reversed"


class RefundExceedsRemaining(DomainError):
    code = "refund_exceeds_remaining"


class NotRefundable(DomainError):
    code = "not_refundable"


class IdempotencyKeyReused(Conflict):
    code = "idempotency_key_reused"
