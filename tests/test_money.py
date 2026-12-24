from decimal import Decimal

import pytest

from app.money import (
    decimal_to_grams_units,
    decimal_to_paise,
    grams_units_to_decimal,
    paise_to_decimal,
    quantize_grams,
    quantize_inr,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12", Decimal("12.00")),
        ("12.345", Decimal("12.35")),
        ("12.344", Decimal("12.34")),
        ("-1.235", Decimal("-1.24")),
    ],
)
def test_quantize_inr_uses_two_places_and_half_up(value, expected):
    assert quantize_inr(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.12349", Decimal("0.1234")),
        ("0.12340", Decimal("0.1234")),
        ("1.99999", Decimal("1.9999")),
        ("-0.12349", Decimal("-0.1234")),
    ],
)
def test_quantize_grams_always_rounds_down(value, expected):
    assert quantize_grams(value) == expected


@pytest.mark.parametrize("value", [12.5, True, float("nan"), "NaN", "Infinity"])
def test_quantizers_reject_floats_booleans_and_non_finite_values(value):
    with pytest.raises((TypeError, ValueError)):
        quantize_inr(value)


def test_quantizers_reject_invalid_strings():
    with pytest.raises(ValueError):
        quantize_grams("not-an-amount")


def test_inr_storage_conversion_keeps_two_decimal_places_exactly():
    assert decimal_to_paise(Decimal("1250.50")) == 125050
    assert paise_to_decimal(125050) == Decimal("1250.50")
    assert decimal_to_paise("12.345") == 1235
    assert paise_to_decimal(1) == Decimal("0.01")


def test_grams_storage_conversion_keeps_four_decimal_places_exactly():
    assert decimal_to_grams_units(Decimal("0.1234")) == 1234
    assert grams_units_to_decimal(1234) == Decimal("0.1234")
    assert decimal_to_grams_units("0.12349") == 1234
    assert grams_units_to_decimal(1) == Decimal("0.0001")


@pytest.mark.parametrize(
    "convert",
    [decimal_to_paise, decimal_to_grams_units],
)
@pytest.mark.parametrize("value", [12.5, True, False])
def test_storage_conversions_reject_floats_and_booleans(convert, value):
    with pytest.raises(TypeError):
        convert(value)


@pytest.mark.parametrize("convert", [paise_to_decimal, grams_units_to_decimal])
@pytest.mark.parametrize("value", [1.0, True])
def test_reverse_storage_conversions_require_integer_units(convert, value):
    with pytest.raises(TypeError):
        convert(value)
