from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP

from sqlalchemy.types import Integer, TypeDecorator


INR_QUANTUM = Decimal("0.01")
GRAMS_QUANTUM = Decimal("0.0001")


def _as_decimal(value: Decimal | str | int) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Money and quantity values must not be floats or booleans")
    if not isinstance(value, (Decimal, str, int)):
        raise TypeError("Value must be a Decimal, string, or integer")

    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Value must be a valid decimal number") from exc

    if not result.is_finite():
        raise ValueError("Value must be finite")
    return result


def quantize_inr(value: Decimal | str | int) -> Decimal:
    """Return an INR amount rounded to paise using half-up rounding."""
    return _as_decimal(value).quantize(INR_QUANTUM, rounding=ROUND_HALF_UP)


def quantize_grams(value: Decimal | str | int) -> Decimal:
    """Return a gold quantity at four decimal places, always rounded down."""
    return _as_decimal(value).quantize(GRAMS_QUANTUM, rounding=ROUND_DOWN)


def decimal_to_paise(value: Decimal | str | int) -> int:
    """Convert an INR amount to integer paise after rounding to two places."""
    return int(quantize_inr(value) * 100)


def paise_to_decimal(value: int) -> Decimal:
    """Convert integer paise to a Decimal INR amount."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("Paise storage values must be integers")
    return (Decimal(value) / 100).quantize(INR_QUANTUM)


def decimal_to_grams_units(value: Decimal | str | int) -> int:
    """Convert grams to units of 0.0001g, rounding down to that precision."""
    return int(quantize_grams(value) * 10000)


def grams_units_to_decimal(value: int) -> Decimal:
    """Convert integer units of 0.0001g to a Decimal gram quantity."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("Gram storage values must be integers")
    return (Decimal(value) / 10000).quantize(GRAMS_QUANTUM)


class INRMinorUnits(TypeDecorator[Decimal]):
    """Store INR as exact integer paise while exposing Decimal values to Python."""

    # SQLite NUMERIC values can pass through binary floating point; integer units avoid that.
    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else decimal_to_paise(value)

    def process_result_value(self, value, dialect):
        return None if value is None else paise_to_decimal(value)


class GramUnits(TypeDecorator[Decimal]):
    """Store grams as exact integer units of 0.0001g."""

    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else decimal_to_grams_units(value)

    def process_result_value(self, value, dialect):
        return None if value is None else grams_units_to_decimal(value)
