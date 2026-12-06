import pytest

from ledgerline.domain.errors import CurrencyMismatch, UnsupportedCurrency, ValidationFailed
from ledgerline.domain.money import MAX_AMOUNT, Money


def test_arithmetic_is_exact_in_minor_units() -> None:
    assert Money(10, "USD") + Money(20, "USD") == Money(30, "USD")
    assert Money(10, "USD") - Money(25, "USD") == Money(-15, "USD")
    assert -Money(5, "EUR") == Money(-5, "EUR")


def test_rejects_mixing_currencies() -> None:
    with pytest.raises(CurrencyMismatch):
        _ = Money(1, "USD") + Money(1, "EUR")


@pytest.mark.parametrize("bad", [1.5, True, "10"])
def test_rejects_non_integer_amounts(bad: object) -> None:
    with pytest.raises(ValidationFailed):
        Money(bad, "USD")  # type: ignore[arg-type]


def test_rejects_unknown_currency() -> None:
    with pytest.raises(UnsupportedCurrency):
        Money(1, "XXX")


def test_rejects_out_of_range_amounts() -> None:
    with pytest.raises(ValidationFailed):
        Money(MAX_AMOUNT + 1, "USD")


@pytest.mark.parametrize(
    ("money", "rendered"),
    [
        (Money(1234, "USD"), "12.34 USD"),
        (Money(-5, "USD"), "-0.05 USD"),
        (Money(500, "JPY"), "500 JPY"),
        (Money(1001, "KWD"), "1.001 KWD"),
    ],
)
def test_format_respects_minor_unit_exponent(money: Money, rendered: str) -> None:
    assert money.format() == rendered
