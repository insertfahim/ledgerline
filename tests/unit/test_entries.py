import uuid

import pytest

from ledgerline.domain.entries import (
    PostingSpec,
    imbalances,
    net_by_account,
    reversal_postings,
    transfer_postings,
    validate_entry,
)
from ledgerline.domain.errors import UnbalancedEntry, ValidationFailed

A, B, C = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def test_transfer_debits_source_and_credits_destination() -> None:
    debit, credit = transfer_postings(A, B, 100, "USD")
    assert debit == PostingSpec(A, -100, "USD")
    assert credit == PostingSpec(B, 100, "USD")
    validate_entry([debit, credit])


def test_unbalanced_entry_is_rejected_with_detail() -> None:
    with pytest.raises(UnbalancedEntry, match=r"USD: \+10"):
        validate_entry([PostingSpec(A, -90, "USD"), PostingSpec(B, 100, "USD")])


def test_multi_currency_entry_must_balance_per_currency() -> None:
    fx = [
        PostingSpec(A, -100, "USD"),
        PostingSpec(B, 100, "USD"),
        PostingSpec(B, -92, "EUR"),
        PostingSpec(C, 92, "EUR"),
    ]
    validate_entry(fx)
    # Totals that cancel only across currencies are still unbalanced.
    cross = [PostingSpec(A, -100, "USD"), PostingSpec(B, 100, "EUR")]
    assert imbalances(cross) == {"USD": -100, "EUR": 100}
    with pytest.raises(UnbalancedEntry):
        validate_entry(cross)


@pytest.mark.parametrize(
    "postings",
    [
        [PostingSpec(A, -1, "USD")],
        [PostingSpec(A, -1, "USD"), PostingSpec(A, 1, "USD")],
    ],
)
def test_entry_needs_two_distinct_accounts(postings: list[PostingSpec]) -> None:
    with pytest.raises(ValidationFailed):
        validate_entry(postings)


def test_zero_amount_posting_is_rejected() -> None:
    with pytest.raises(ValidationFailed):
        PostingSpec(A, 0, "USD")


@pytest.mark.parametrize(("source", "amount"), [(A, 0), (A, -5), (B, 10)])
def test_transfer_rejects_bad_input(source: uuid.UUID, amount: int) -> None:
    with pytest.raises(ValidationFailed):
        transfer_postings(source, B, amount, "USD")


def test_reversal_nets_every_account_to_zero() -> None:
    original = list(transfer_postings(A, B, 250, "USD"))
    combined = original + reversal_postings(original)
    assert all(delta == 0 for delta in net_by_account(combined).values())
