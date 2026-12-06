"""Concurrency tests: many truly parallel transactions on separate connections."""

import asyncio
import random
from collections.abc import Awaitable
from datetime import UTC, datetime

from prometheus_client import REGISTRY

from ledgerline.domain.errors import DomainError, InsufficientFunds, RefundExceedsRemaining
from ledgerline.domain.records import EntryRecord
from ledgerline.service import accounts, holds, transfers
from ledgerline.service.reconciliation import reconcile
from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import balance_of, fund, funding_account, open_account


async def _outcomes(tasks: list[Awaitable[object]]) -> tuple[int, list[BaseException]]:
    """Run everything at once; return (#successes, unexpected-or-domain errors)."""
    results = await asyncio.gather(*tasks, return_exceptions=True)
    errors = [r for r in results if isinstance(r, BaseException)]
    return len(results) - len(errors), errors


def _deadlock_retries() -> float:
    value = REGISTRY.get_sample_value("ledgerline_transaction_retries_total", {"sqlstate": "40P01"})
    return value or 0.0


def _move(uow: UnitOfWork, src: object, dst: object, amount: int) -> Awaitable[EntryRecord]:
    return uow.run(
        lambda s: transfers.transfer(
            s, source=src, destination=dst, amount=amount, currency="USD", description=None
        )
    )


async def test_random_parallel_transfers_conserve_money_and_never_overdraw(
    uow: UnitOfWork,
) -> None:
    rng = random.Random(1234)
    world = await funding_account(uow)
    wallets = [await open_account(uow) for _ in range(20)]
    for wallet in wallets:
        await fund(uow, world.id, wallet.id, 1_000)

    tasks = []
    for _ in range(600):
        src, dst = rng.sample(wallets, 2)
        tasks.append(_move(uow, src.id, dst.id, rng.randint(1, 400)))
    ok, errors = await _outcomes(tasks)

    assert all(isinstance(e, InsufficientFunds) for e in errors), errors[:3]
    assert ok > 0
    balances = [await balance_of(uow, w.id) for w in wallets]
    assert min(balances) >= 0
    assert sum(balances) == 20 * 1_000
    report = await uow.run_snapshot(reconcile)
    assert report.ok, report


async def test_hot_account_spends_exactly_its_balance(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    hot = await open_account(uow)
    sinks = [await open_account(uow) for _ in range(10)]
    await fund(uow, world.id, hot.id, 1_000)

    ok, errors = await _outcomes([_move(uow, hot.id, sinks[i % 10].id, 30) for i in range(100)])

    assert ok == 33  # floor(1000 / 30): no lost update, no overdraft
    assert len(errors) == 67
    assert all(isinstance(e, InsufficientFunds) for e in errors)
    assert await balance_of(uow, hot.id) == 10


async def test_opposing_transfers_do_not_deadlock(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    a, b = await open_account(uow), await open_account(uow)
    await fund(uow, world.id, a.id, 100_000)
    await fund(uow, world.id, b.id, 100_000)
    deadlocks_before = _deadlock_retries()

    tasks = [_move(uow, a.id, b.id, 7) for _ in range(150)]
    tasks += [_move(uow, b.id, a.id, 5) for _ in range(150)]
    ok, errors = await _outcomes(tasks)

    assert errors == []
    assert ok == 300
    assert _deadlock_retries() == deadlocks_before
    assert await balance_of(uow, a.id) == 100_000 - 150 * 7 + 150 * 5
    assert await balance_of(uow, b.id) == 100_000 + 150 * 7 - 150 * 5


async def test_concurrent_capture_and_void_have_a_single_winner(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    customer, merchant = await open_account(uow), await open_account(uow)
    await fund(uow, world.id, customer.id, 1_000)
    hold = await uow.run(
        lambda s: holds.authorize(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=600,
            currency="USD",
            description=None,
            expires_at=None,
        )
    )
    now = datetime.now(UTC)
    tasks: list[Awaitable[object]] = []
    for i in range(20):
        if i % 2:
            tasks.append(uow.run(lambda s: holds.void(s, hold_id=hold.id)))
        else:
            tasks.append(uow.run(lambda s: holds.capture(s, hold_id=hold.id, amount=None, now=now)))
    ok, errors = await _outcomes(tasks)

    assert ok == 1
    assert all(isinstance(e, DomainError) for e in errors)
    final = await uow.run(lambda s: accounts.get_account(s, customer.id))
    assert final.held == 0
    assert final.balance in (400, 1_000)
    assert (await uow.run_snapshot(reconcile)).ok


async def test_concurrent_refunds_never_exceed_the_payment(uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    customer, merchant = await open_account(uow), await open_account(uow)
    await fund(uow, world.id, customer.id, 1_000)
    payment = await _move(uow, customer.id, merchant.id, 1_000)

    ok, errors = await _outcomes(
        [
            uow.run(
                lambda s: transfers.refund(s, entry_id=payment.id, amount=150, description=None)
            )
            for _ in range(15)
        ]
    )

    assert ok == 6  # 6 * 150 = 900 <= 1000 < 7 * 150
    assert all(isinstance(e, RefundExceedsRemaining) for e in errors)
    assert await balance_of(uow, merchant.id) == 100
