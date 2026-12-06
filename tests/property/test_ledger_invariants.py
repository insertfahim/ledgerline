"""Property-based tests for the double-entry invariants of the pure domain model."""

import uuid
from collections import defaultdict

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ledgerline.domain.entries import (
    PostingSpec,
    imbalances,
    net_by_account,
    reversal_postings,
    transfer_postings,
    validate_entry,
)
from ledgerline.domain.errors import UnbalancedEntry
from ledgerline.domain.money import MINOR_UNITS, Money

ACCOUNTS = [uuid.UUID(int=i) for i in range(1, 7)]
currencies = st.sampled_from(sorted(MINOR_UNITS))
amounts = st.integers(min_value=1, max_value=10**12)
accounts = st.sampled_from(ACCOUNTS)


@st.composite
def balanced_entries(draw: st.DrawFn) -> list[PostingSpec]:
    """A random balanced entry: N debits in one or more currencies, offset by credits."""
    postings: list[PostingSpec] = []
    for currency in draw(st.lists(currencies, min_size=1, max_size=3, unique=True)):
        debits = draw(st.lists(amounts, min_size=1, max_size=4))
        credit_account = draw(accounts)
        others = st.sampled_from([a for a in ACCOUNTS if a != credit_account])
        debit_accounts = draw(st.lists(others, min_size=len(debits), max_size=len(debits)))
        postings += [
            PostingSpec(acct, -amt, currency)
            for acct, amt in zip(debit_accounts, debits, strict=True)
        ]
        postings.append(PostingSpec(credit_account, sum(debits), currency))
    return draw(st.permutations(postings))


@given(balanced_entries())
def test_generated_balanced_entries_validate(postings: list[PostingSpec]) -> None:
    validate_entry(postings)
    assert imbalances(postings) == {}


@given(balanced_entries(), st.integers(min_value=1, max_value=10**6))
def test_perturbing_any_leg_breaks_balance(postings: list[PostingSpec], delta: int) -> None:
    first, *rest = postings
    # Push the leg away from zero so it stays a valid (non-zero) posting.
    bumped = first.amount + (delta if first.amount > 0 else -delta)
    tampered = [PostingSpec(first.account_id, bumped, first.currency), *rest]
    with pytest.raises(UnbalancedEntry):
        validate_entry(tampered)


@given(st.lists(balanced_entries(), min_size=1, max_size=20))
def test_global_sum_of_balances_is_zero_per_currency(entries: list[list[PostingSpec]]) -> None:
    balances: dict[tuple[uuid.UUID, str], int] = defaultdict(int)
    for entry in entries:
        for p in entry:
            balances[(p.account_id, p.currency)] += p.amount
    per_currency: dict[str, int] = defaultdict(int)
    for (_, currency), balance in balances.items():
        per_currency[currency] += balance
    assert all(total == 0 for total in per_currency.values())


@given(balanced_entries())
def test_reversal_restores_every_balance(postings: list[PostingSpec]) -> None:
    combined = postings + reversal_postings(postings)
    validate_entry(reversal_postings(postings))
    assert all(v == 0 for v in net_by_account(combined).values())


@given(accounts, accounts, amounts, currencies)
def test_transfer_moves_exactly_amount(
    src: uuid.UUID, dst: uuid.UUID, amount: int, currency: str
) -> None:
    if src == dst:
        return
    deltas = net_by_account(transfer_postings(src, dst, amount, currency))
    assert deltas == {src: -amount, dst: amount}


@given(st.lists(st.integers(min_value=-(10**15), max_value=10**15), min_size=1), currencies)
def test_money_addition_matches_integer_addition(values: list[int], currency: str) -> None:
    total = Money(0, currency)
    for v in values:
        total = total + Money(v, currency)
    assert total == Money(sum(values), currency)
