from datetime import UTC, datetime, timedelta

import pytest

from ledgerline.domain.errors import HoldExpired, InvalidHoldState, ValidationFailed
from ledgerline.domain.holds import HoldStatus, ensure_capturable, ensure_voidable

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_pending_hold_can_be_partially_captured() -> None:
    ensure_capturable(HoldStatus.PENDING, 100, 40, NOW + timedelta(minutes=5), NOW)


@pytest.mark.parametrize("status", [HoldStatus.CAPTURED, HoldStatus.VOIDED, HoldStatus.EXPIRED])
def test_only_pending_holds_transition(status: HoldStatus) -> None:
    with pytest.raises(InvalidHoldState):
        ensure_capturable(status, 100, 100, None, NOW)
    with pytest.raises(InvalidHoldState):
        ensure_voidable(status)


def test_expired_hold_cannot_be_captured() -> None:
    with pytest.raises(HoldExpired):
        ensure_capturable(HoldStatus.PENDING, 100, 100, NOW, NOW)


@pytest.mark.parametrize("capture", [0, 101])
def test_capture_amount_bounds(capture: int) -> None:
    with pytest.raises(ValidationFailed):
        ensure_capturable(HoldStatus.PENDING, 100, capture, None, NOW)
