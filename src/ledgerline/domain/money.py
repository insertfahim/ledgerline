"""Currencies and money amounts in integer minor units.

Floats never represent money anywhere in ledgerline: amounts are ``int`` counts of
the currency's minor unit (cents for USD, yen for JPY, fils for KWD).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ledgerline.domain.errors import CurrencyMismatch, UnsupportedCurrency, ValidationFailed

# ISO 4217 code -> number of minor-unit digits. Deliberately a small, explicit allow-list.
MINOR_UNITS: Final[dict[str, int]] = {
    "USD": 2,
    "EUR": 2,
    "GBP": 2,
    "CAD": 2,
    "AUD": 2,
    "CHF": 2,
    "SGD": 2,
    "INR": 2,
    "BDT": 2,
    "JPY": 0,
    "KRW": 0,
    "KWD": 3,
    "BHD": 3,
}

# Postgres BIGINT bounds; every stored amount and balance must fit.
MAX_AMOUNT: Final[int] = 2**63 - 1


def validate_currency(code: str) -> str:
    """Return the currency code if supported, otherwise raise."""
    if code not in MINOR_UNITS:
        raise UnsupportedCurrency(f"unsupported currency {code!r}")
    return code


@dataclass(frozen=True, slots=True)
class Money:
    """An exact amount of a single currency, in minor units. May be negative."""

    amount: int
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount, bool) or not isinstance(self.amount, int):
            raise ValidationFailed("money amounts must be integers in minor units")
        if abs(self.amount) > MAX_AMOUNT:
            raise ValidationFailed("amount exceeds the supported range")
        validate_currency(self.currency)

    def __add__(self, other: Money) -> Money:
        self._require_same_currency(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._require_same_currency(other)
        return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> Money:
        return Money(-self.amount, self.currency)

    def is_positive(self) -> bool:
        return self.amount > 0

    def format(self) -> str:
        """Human-readable decimal rendering, e.g. ``12.34 USD``; display only."""
        digits = MINOR_UNITS[self.currency]
        sign = "-" if self.amount < 0 else ""
        whole, frac = divmod(abs(self.amount), 10**digits)
        if digits == 0:
            return f"{sign}{whole} {self.currency}"
        return f"{sign}{whole}.{frac:0{digits}d} {self.currency}"

    def _require_same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise CurrencyMismatch(f"cannot combine {self.currency} with {other.currency}")
