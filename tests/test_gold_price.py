from decimal import Decimal

import pytest

from app.gold_price import (
    CachedGoldPriceProvider,
    GoldPriceProvider,
    PriceUnavailableError,
    StaticGoldPriceProvider,
)


class FlakyProvider(GoldPriceProvider):
    def __init__(self, result):
        self.result = result
        self.timeout_received = None

    def get_price_per_gram(self, timeout_seconds):
        self.timeout_received = timeout_seconds
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_static_provider_returns_configured_decimal_price():
    provider = StaticGoldPriceProvider(Decimal("6500.00"))

    assert provider.get_price_per_gram(1.0) == Decimal("6500.00")


def test_provider_timeout_uses_valid_cache_and_passes_configured_timeout():
    clock = [100.0]
    provider = FlakyProvider(Decimal("6500.00"))
    cached = CachedGoldPriceProvider(provider, timeout_seconds=0.25, clock=lambda: clock[0])

    assert cached.get_price_per_gram() == Decimal("6500.00")
    provider.result = TimeoutError("provider timed out")
    assert cached.get_price_per_gram() == Decimal("6500.00")
    assert provider.timeout_received == 0.25


def test_expired_cache_is_not_used_after_provider_timeout():
    clock = [100.0]
    provider = FlakyProvider(Decimal("6500.00"))
    cached = CachedGoldPriceProvider(
        provider, max_age_seconds=5, clock=lambda: clock[0]
    )
    assert cached.get_price_per_gram() == Decimal("6500.00")

    provider.result = TimeoutError("provider timed out")
    clock[0] = 105.001
    with pytest.raises(PriceUnavailableError):
        cached.get_price_per_gram()


def test_timeout_without_cache_refuses_price():
    cached = CachedGoldPriceProvider(
        FlakyProvider(TimeoutError("provider timed out"))
    )

    with pytest.raises(PriceUnavailableError):
        cached.get_price_per_gram()


@pytest.mark.parametrize(
    "invalid_price",
    [
        Decimal("0"),
        Decimal("-1"),
        Decimal("NaN"),
        Decimal("Infinity"),
        6500.0,
        "6500.00",
    ],
)
def test_invalid_provider_prices_are_rejected(invalid_price):
    cached = CachedGoldPriceProvider(FlakyProvider(invalid_price))

    with pytest.raises(PriceUnavailableError):
        cached.get_price_per_gram()


def test_invalid_provider_price_can_use_only_a_fresh_valid_cache():
    clock = [100.0]
    provider = FlakyProvider(Decimal("6500.00"))
    cached = CachedGoldPriceProvider(
        provider, max_age_seconds=5, clock=lambda: clock[0]
    )
    assert cached.get_price_per_gram() == Decimal("6500.00")

    provider.result = Decimal("NaN")
    clock[0] = 105.001
    with pytest.raises(PriceUnavailableError):
        cached.get_price_per_gram()
