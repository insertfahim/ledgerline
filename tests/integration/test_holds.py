from datetime import UTC, datetime, timedelta

import pytest

from ledgerline.domain.errors import HoldExpired, InsufficientFunds, InvalidHoldState
from ledgerline.domain.holds import HoldStatus
from ledgerline.domain.records import AccountRecord
from ledgerline.service import holds, transfers
from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import available_of, balance_of, fund, funding_account, open_account


async def _setup(uow: UnitOfWork, funds: int = 10_000) -> tuple[AccountRecord, AccountRecord]:
    world = await funding_account(uow)
    customer, merchant = await open_account(uow), await open_account(uow)
    await fund(uow, world.id, customer.id, funds)
    return customer, merchant


async def test_authorize_reserves_funds_without_moving_them(uow: UnitOfWork) -> None:
    customer, merchant = await _setup(uow)
    hold = await uow.run(
        lambda s: holds.authorize(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=4_000,
            currency="USD",
            description=None,
            expires_at=None,
        )
    )
    assert hold.status is HoldStatus.PENDING
    assert await balance_of(uow, customer.id) == 10_000
    assert await available_of(uow, customer.id) == 6_000
    # Reserved funds cannot be spent by a concurrent transfer.
    with pytest.raises(InsufficientFunds):
        await uow.run(
            lambda s: transfers.transfer(
                s,
                source=customer.id,
                destination=merchant.id,
                amount=6_001,
                currency="USD",
                description=None,
            )
        )


async def test_partial_capture_moves_amount_and_releases_remainder(uow: UnitOfWork) -> None:
    customer, merchant = await _setup(uow)
    hold = await uow.run(
        lambda s: holds.authorize(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=4_000,
            currency="USD",
            description=None,
            expires_at=None,
        )
    )
    captured = await uow.run(
        lambda s: holds.capture(s, hold_id=hold.id, amount=3_000, now=datetime.now(UTC))
    )
    assert captured.status is HoldStatus.CAPTURED
    assert captured.captured_amount == 3_000
    assert captured.capture_entry_id is not None
    assert await balance_of(uow, customer.id) == 7_000
    assert await available_of(uow, customer.id) == 7_000
    assert await balance_of(uow, merchant.id) == 3_000
    with pytest.raises(InvalidHoldState):
        await uow.run(
            lambda s: holds.capture(s, hold_id=hold.id, amount=None, now=datetime.now(UTC))
        )
    with pytest.raises(InvalidHoldState):
        await uow.run(lambda s: holds.void(s, hold_id=hold.id))


async def test_void_releases_the_reservation(uow: UnitOfWork) -> None:
    customer, merchant = await _setup(uow)
    hold = await uow.run(
        lambda s: holds.authorize(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=10_000,
            currency="USD",
            description=None,
            expires_at=None,
        )
    )
    voided = await uow.run(lambda s: holds.void(s, hold_id=hold.id))
    assert voided.status is HoldStatus.VOIDED
    assert await available_of(uow, customer.id) == 10_000


async def test_authorize_beyond_available_is_rejected(uow: UnitOfWork) -> None:
    customer, merchant = await _setup(uow, funds=100)
    with pytest.raises(InsufficientFunds):
        await uow.run(
            lambda s: holds.authorize(
                s,
                source=customer.id,
                destination=merchant.id,
                amount=101,
                currency="USD",
                description=None,
                expires_at=None,
            )
        )


async def test_expired_holds_are_swept_and_cannot_be_captured(uow: UnitOfWork) -> None:
    customer, merchant = await _setup(uow)
    now = datetime.now(UTC)
    hold = await uow.run(
        lambda s: holds.authorize(
            s,
            source=customer.id,
            destination=merchant.id,
            amount=2_500,
            currency="USD",
            description=None,
            expires_at=now + timedelta(seconds=30),
        )
    )
    later = now + timedelta(minutes=1)
    with pytest.raises(HoldExpired):
        await uow.run(lambda s: holds.capture(s, hold_id=hold.id, amount=None, now=later))

    assert await uow.run(lambda s: holds.expire_due(s, now=now, limit=10)) == 0
    assert await uow.run(lambda s: holds.expire_due(s, now=later, limit=10)) == 1
    assert (await uow.run(lambda s: holds.get_hold(s, hold.id))).status is HoldStatus.EXPIRED
    assert await available_of(uow, customer.id) == 10_000
