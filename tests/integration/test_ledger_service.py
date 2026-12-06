import uuid
from datetime import timedelta

import pytest

from ledgerline.domain.entries import EntryKind, PostingSpec
from ledgerline.domain.errors import (
    AccountNotFound,
    AlreadyReversed,
    CurrencyMismatch,
    InsufficientFunds,
    NotRefundable,
    RefundExceedsRemaining,
    UnsupportedCurrency,
)
from ledgerline.service import accounts, transfers
from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import balance_of, fund, funding_account, open_account


async def test_transfer_moves_money_and_records_both_legs(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    alice, bob = await open_account(uow), await open_account(uow)
    await fund(uow, world.id, alice.id, 10_000)

    entry = await uow.run(
        lambda s: transfers.transfer(
            s, source=alice.id, destination=bob.id, amount=2_500, currency="USD", description="x"
        )
    )

    assert entry.kind is EntryKind.TRANSFER
    assert set(entry.postings) == {
        PostingSpec(alice.id, -2_500, "USD"),
        PostingSpec(bob.id, 2_500, "USD"),
    }
    assert await balance_of(uow, alice.id) == 7_500
    assert await balance_of(uow, bob.id) == 2_500
    assert await balance_of(uow, world.id) == -10_000


async def test_overdraft_is_rejected_and_nothing_is_written(uow: UnitOfWork) -> None:
    alice, bob = await open_account(uow), await open_account(uow)
    with pytest.raises(InsufficientFunds):
        await uow.run(
            lambda s: transfers.transfer(
                s, source=alice.id, destination=bob.id, amount=1, currency="USD", description=None
            )
        )
    assert await balance_of(uow, alice.id) == 0
    assert await balance_of(uow, bob.id) == 0


async def test_currency_and_existence_are_checked(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    euro = await open_account(uow, "EUR")
    with pytest.raises(CurrencyMismatch):
        await fund(uow, world.id, euro.id, 100, "USD")
    with pytest.raises(AccountNotFound):
        await fund(uow, world.id, uuid.uuid4(), 100)
    with pytest.raises(UnsupportedCurrency):
        await open_account(uow, "XYZ")


async def test_multi_currency_manual_entry_balances_per_currency(uow: UnitOfWork) -> None:
    usd_world, eur_world = await funding_account(uow, "USD"), await funding_account(uow, "EUR")
    alice_usd, alice_eur = await open_account(uow, "USD"), await open_account(uow, "EUR")
    await fund(uow, usd_world.id, alice_usd.id, 10_000)
    # FX conversion: Alice sells 100.00 USD for 92.00 EUR via the treasury accounts.
    legs = [
        PostingSpec(alice_usd.id, -10_000, "USD"),
        PostingSpec(usd_world.id, 10_000, "USD"),
        PostingSpec(eur_world.id, -9_200, "EUR"),
        PostingSpec(alice_eur.id, 9_200, "EUR"),
    ]
    await uow.run(lambda s: transfers.post_manual_entry(s, legs=legs, description="fx"))
    assert await balance_of(uow, alice_usd.id) == 0
    assert await balance_of(uow, alice_eur.id) == 9_200


async def test_reversal_restores_balances_once(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    alice = await open_account(uow)
    await fund(uow, world.id, alice.id, 5_000)
    original = await uow.run(
        lambda s: transfers.transfer(
            s, source=world.id, destination=alice.id, amount=700, currency="USD", description=None
        )
    )
    reversal = await uow.run(lambda s: transfers.reverse(s, entry_id=original.id, description=None))
    assert reversal.reverses_entry_id == original.id
    assert await balance_of(uow, alice.id) == 5_000
    with pytest.raises(AlreadyReversed):
        await uow.run(lambda s: transfers.reverse(s, entry_id=original.id, description=None))


async def test_partial_refunds_are_capped_at_the_original_amount(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    customer, merchant = await open_account(uow), await open_account(uow)
    await fund(uow, world.id, customer.id, 10_000)
    payment = await uow.run(
        lambda s: transfers.transfer(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=6_000,
            currency="USD",
            description="order",
        )
    )

    await uow.run(
        lambda s: transfers.refund(s, entry_id=payment.id, amount=2_000, description=None)
    )
    with pytest.raises(RefundExceedsRemaining):
        await uow.run(
            lambda s: transfers.refund(s, entry_id=payment.id, amount=4_001, description=None)
        )
    rest = await uow.run(
        lambda s: transfers.refund(s, entry_id=payment.id, amount=None, description=None)
    )

    assert rest.refund_of_entry_id == payment.id
    assert await balance_of(uow, customer.id) == 10_000
    assert await balance_of(uow, merchant.id) == 0
    with pytest.raises(RefundExceedsRemaining):
        await uow.run(
            lambda s: transfers.refund(s, entry_id=payment.id, amount=1, description=None)
        )
    with pytest.raises(NotRefundable):
        await uow.run(lambda s: transfers.reverse(s, entry_id=payment.id, description=None))


async def test_refund_requires_destination_funds(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    customer, merchant, supplier = [await open_account(uow) for _ in range(3)]
    await fund(uow, world.id, customer.id, 1_000)
    payment = await uow.run(
        lambda s: transfers.transfer(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=1_000,
            currency="USD",
            description=None,
        )
    )
    await fund(uow, merchant.id, supplier.id, 900)  # merchant spends the proceeds
    with pytest.raises(InsufficientFunds):
        await uow.run(
            lambda s: transfers.refund(s, entry_id=payment.id, amount=None, description=None)
        )


async def test_point_in_time_balance_is_derived_from_postings(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    alice = await open_account(uow)
    first = await uow.run(
        lambda s: transfers.transfer(
            s,
            source=world.id,
            destination=alice.id,
            amount=1_000,
            currency="USD",
            description=None,
        )
    )
    second = await uow.run(
        lambda s: transfers.transfer(
            s,
            source=world.id,
            destination=alice.id,
            amount=500,
            currency="USD",
            description=None,
        )
    )
    # Use database timestamps so host/DB clock skew cannot affect the assertion.
    instants = [first.posted_at - timedelta(microseconds=1), first.posted_at, second.posted_at]
    balances = [
        (await uow.run(lambda s, t=t: accounts.balance_at(s, alice.id, t))).balance
        for t in instants
    ]
    assert balances == [0, 1_000, 1_500]
