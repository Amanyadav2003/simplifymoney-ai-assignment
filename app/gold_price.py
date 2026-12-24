"""Gold price provider and bounded in-memory cache."""

from abc import ABC, abstractmethod
from decimal import Decimal
from math import isfinite
from threading import Lock
from time import monotonic

from app.money import quantize_inr


class GoldPriceProvider(ABC):
    """Interface for providers that fetch a price within the supplied timeout.

    Network providers must pass this timeout to the HTTP/client request itself;
    accepting the argument without bounding network I/O does not satisfy the contract.
    """

    @abstractmethod
    def get_price_per_gram(self, timeout_seconds: float) -> Decimal:
        """Return a finite, positive Decimal price in INR per gram before timeout."""


class StaticGoldPriceProvider(GoldPriceProvider):
    """Configurable development provider that always returns a fixed price."""

    def __init__(self, price_per_gram: Decimal):
        self._price_per_gram = _validated_price(price_per_gram)

    def get_price_per_gram(self, timeout_seconds: float) -> Decimal:
        return self._price_per_gram


class PriceUnavailableError(RuntimeError):
    """Raised when neither a provider result nor a sufficiently fresh cache exists."""


class CachedGoldPriceProvider:
    """Adds timeout configuration and a maximum-age cache to a price provider."""

    def __init__(
        self,
        provider: GoldPriceProvider,
        timeout_seconds: float = 3.0,
        max_age_seconds: float = 30.0,
        clock=monotonic,
    ):
        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        if not isfinite(max_age_seconds) or max_age_seconds < 0:
            raise ValueError("max_age_seconds cannot be negative")

        self._provider = provider
        self._timeout_seconds = timeout_seconds
        self._max_age_seconds = max_age_seconds
        self._clock = clock
        self._cached_price: Decimal | None = None
        self._cached_at: float | None = None
        self._lock = Lock()

    def get_price_per_gram(self) -> Decimal:
        # Serialize refreshes so simultaneous requests do not race the cache.
        with self._lock:
            try:
                price = _validated_price(
                    self._provider.get_price_per_gram(self._timeout_seconds)
                )
            except Exception as exc:
                if self._has_fresh_cache():
                    return self._cached_price
                raise PriceUnavailableError(
                    "Gold price provider failed and no valid cached price is available"
                ) from exc

            self._cached_price = price
            self._cached_at = self._clock()
            return price

    def _has_fresh_cache(self) -> bool:
        return (
            self._cached_price is not None
            and self._cached_at is not None
            and self._clock() - self._cached_at <= self._max_age_seconds
        )


def _validated_price(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError("Gold price must be a Decimal")
    price = quantize_inr(value)
    if price <= 0:
        raise ValueError("Gold price must be greater than zero")
    return price
