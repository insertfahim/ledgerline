"""Journal entry construction and the double-entry balancing rule.

Sign convention (used everywhere, including the database):
    a posting ``amount`` is signed; **positive = credit, negative = debit**.
An account's balance is the sum of its postings, so a customer wallet goes up when
credited. Because every entry sums to zero per currency, the sum of all balances in a
currency is always zero: that is the global invariant reconciliation checks.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ledgerline.domain.errors import UnbalancedEntry, ValidationFailed
from ledgerline.domain.money import MAX_AMOUNT, validate_currency


class EntryKind(StrEnum):
    MANUAL = "manual"
    TRANSFER = "transfer"
    HOLD_CAPTURE = "hold_capture"
    REFUND = "refund"
    REVERSAL = "reversal"


@dataclass(frozen=True, slots=True)
class PostingSpec:
    """One leg of a journal entry, before it is persisted."""

    account_id: uuid.UUID
    amount: int
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount, bool) or not isinstance(self.amount, int):
            raise ValidationFailed("posting amounts must be integers in minor units")
        if self.amount == 0:
            raise ValidationFailed("posting amount must be non-zero")
        if abs(self.amount) > MAX_AMOUNT:
            raise ValidationFailed("posting amount exceeds the supported range")
        validate_currency(self.currency)


def imbalances(postings: Iterable[PostingSpec]) -> dict[str, int]:
    """Return the non-zero per-currency sums. An empty dict means balanced."""
    totals: dict[str, int] = defaultdict(int)
    for posting in postings:
        totals[posting.currency] += posting.amount
    return {currency: total for currency, total in totals.items() if total != 0}


def validate_entry(postings: Sequence[PostingSpec]) -> None:
    """Enforce the double-entry rules on a proposed set of postings."""
    if len(postings) < 2:
        raise ValidationFailed("an entry needs at least two postings")
    off = imbalances(postings)
    if off:
        detail = ", ".join(f"{cur}: {total:+d}" for cur, total in sorted(off.items()))
        raise UnbalancedEntry(f"debits and credits differ ({detail})")
    if len({p.account_id for p in postings}) < 2:
        raise ValidationFailed("an entry must touch at least two distinct accounts")


def transfer_postings(
    source: uuid.UUID, destination: uuid.UUID, amount: int, currency: str
) -> tuple[PostingSpec, PostingSpec]:
    """Debit ``source`` and credit ``destination`` by ``amount``."""
    if amount <= 0:
        raise ValidationFailed("transfer amount must be positive")
    if source == destination:
        raise ValidationFailed("source and destination must differ")
    return (
        PostingSpec(account_id=source, amount=-amount, currency=currency),
        PostingSpec(account_id=destination, amount=amount, currency=currency),
    )


def reversal_postings(postings: Iterable[PostingSpec]) -> list[PostingSpec]:
    """Mirror every leg, so original + reversal nets to zero on every account."""
    return [PostingSpec(p.account_id, -p.amount, p.currency) for p in postings]


def net_by_account(postings: Iterable[PostingSpec]) -> dict[uuid.UUID, int]:
    """Net signed change each account would see if these postings were applied."""
    deltas: dict[uuid.UUID, int] = defaultdict(int)
    for posting in postings:
        deltas[posting.account_id] += posting.amount
    return dict(deltas)
