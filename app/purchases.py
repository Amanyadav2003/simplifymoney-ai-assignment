"""Simulated gold purchase creation and confirmation services."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
import hashlib
import secrets

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.gold_price import CachedGoldPriceProvider
from app.models import LedgerEntry, Purchase, utc_now
from app.money import quantize_grams, quantize_inr

MIN_PURCHASE_INR = Decimal("10.00")
MAX_PURCHASE_INR = Decimal("200000.00")
DEFAULT_DUPLICATE_WINDOW_SECONDS = 10


class PurchaseValidationError(ValueError):
    """Raised when a requested purchase amount is outside supported limits."""


class IdempotencyConflictError(ValueError):
    """Raised when an idempotency key is reused for different purchase details."""


class DuplicatePurchaseError(ValueError):
    """Raised when a similar pending request was just submitted with another key."""


class ConfirmationError(ValueError):
    """Raised when a purchase cannot be confirmed with the supplied token."""


@dataclass(frozen=True)
class PendingPurchase:
    purchase: Purchase
    # A retry using the same idempotency key gets the purchase but not a new token.
    confirmation_token: str | None


def create_pending_purchase(
    session: Session,
    price_provider: CachedGoldPriceProvider,
    user_id: int,
    amount_inr: Decimal,
    idempotency_key: str,
    duplicate_window_seconds: int = DEFAULT_DUPLICATE_WINDOW_SECONDS,
) -> PendingPurchase:
    """Create one pending simulated purchase; this does not move money or gold."""
    amount = _validated_amount(amount_inr)
    if not idempotency_key or len(idempotency_key) > 128:
        raise ValueError("Idempotency key must contain 1 to 128 characters")
    if duplicate_window_seconds < 0:
        raise ValueError("duplicate_window_seconds cannot be negative")

    with _transaction(session):
        existing = session.scalar(
            select(Purchase).where(
                Purchase.user_id == user_id,
                Purchase.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            if existing.amount_inr != amount:
                raise IdempotencyConflictError(
                    "Idempotency key was already used with a different amount"
                )
            return PendingPurchase(existing, None)

        if duplicate_window_seconds:
            cutoff = utc_now() - timedelta(seconds=duplicate_window_seconds)
            recent_pending = session.scalar(
                select(Purchase).where(
                    Purchase.user_id == user_id,
                    Purchase.amount_inr == amount,
                    Purchase.status.in_(("pending", "completed")),
                    Purchase.created_at >= cutoff,
                ).limit(1)
            )
            if recent_pending is not None:
                raise DuplicatePurchaseError(
                    f"A matching recent purchase already exists (purchase {recent_pending.id})"
                )

        # Do not persist a pending purchase unless a current price is available.
        price = quantize_inr(price_provider.get_price_per_gram())
        if price <= 0:
            raise ValueError("Gold price must be greater than zero")

        grams = quantize_grams(amount / price)
        if grams <= 0:
            raise PurchaseValidationError("Purchase amount is too small for the current gold price")

        confirmation_token = secrets.token_urlsafe(32)
        purchase = Purchase(
            user_id=user_id,
            idempotency_key=idempotency_key,
            amount_inr=amount,
            grams=grams,
            price_per_gram_inr=price,
            confirmation_token_hash=_hash_token(confirmation_token),
            status="pending",
        )
        session.add(purchase)
        session.flush()
        return PendingPurchase(purchase, confirmation_token)


def confirm_purchase(
    session: Session,
    purchase_id: int,
    user_id: int,
    confirmation_token: str,
) -> Purchase:
    """Complete a pending purchase once and add its single simulated ledger entry."""
    token_hash = _hash_token(confirmation_token)
    with _transaction(session):
        result = session.execute(
            update(Purchase)
            .where(
                Purchase.id == purchase_id,
                Purchase.user_id == user_id,
                Purchase.status == "pending",
                Purchase.confirmation_token_hash == token_hash,
            )
            .values(status="completed", confirmation_token_hash=None)
        )
        if result.rowcount != 1:
            raise ConfirmationError(
                "Purchase does not belong to this user, is not pending, "
                "or the confirmation token is invalid"
            )

        purchase = session.get(Purchase, purchase_id)
        session.add(
            LedgerEntry(
                user_id=purchase.user_id,
                purchase_id=purchase.id,
                entry_type="purchase",
                amount_inr=purchase.amount_inr,
            )
        )
        session.flush()
        return purchase


def _validated_amount(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError("Purchase amount must be a Decimal")
    amount = quantize_inr(value)
    if amount < MIN_PURCHASE_INR or amount > MAX_PURCHASE_INR:
        raise PurchaseValidationError("Purchase amount must be between INR 10 and INR 200000")
    return amount


def _hash_token(token: str) -> str:
    if not isinstance(token, str) or not token:
        raise ConfirmationError("A confirmation token is required")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _transaction(session: Session):
    # Respect a transaction already opened by the caller while keeping each
    # service operation atomic within that transaction.
    return session.begin_nested() if session.in_transaction() else session.begin()
