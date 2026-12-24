from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base
from app.gold_price import (
    CachedGoldPriceProvider,
    GoldPriceProvider,
    PriceUnavailableError,
    StaticGoldPriceProvider,
)
from app.models import LedgerEntry, Purchase, User
from app.purchases import (
    ConfirmationError,
    DuplicatePurchaseError,
    IdempotencyConflictError,
    PurchaseValidationError,
    confirm_purchase,
    create_pending_purchase,
)


def setup_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine, expire_on_commit=False)
    user = User()
    session.add(user)
    session.commit()
    return session, user.id


def price_provider(price="6500.00"):
    return CachedGoldPriceProvider(StaticGoldPriceProvider(Decimal(price)))


@pytest.mark.parametrize(
    ("amount", "expected_grams"),
    [
        ("10.00", "0.0015"),
        ("500.00", "0.0769"),
        ("200000.00", "30.7692"),
    ],
)
def test_valid_purchase_amounts_calculate_grams_downward(amount, expected_grams):
    session, user_id = setup_session()

    result = create_pending_purchase(
        session, price_provider(), user_id, Decimal(amount), f"key-{amount}"
    )

    assert result.purchase.amount_inr == Decimal(amount)
    assert result.purchase.grams == Decimal(expected_grams)
    assert result.purchase.status == "pending"
    assert result.purchase.price_per_gram_inr == Decimal("6500.00")
    assert session.scalar(select(func.count(Purchase.id))) == 1
    assert session.scalar(select(func.count(LedgerEntry.id))) == 0


@pytest.mark.parametrize("amount", ["9.99", "200000.01", "-1.00", "0.00"])
def test_invalid_purchase_amounts_are_rejected_without_purchase(amount):
    session, user_id = setup_session()

    with pytest.raises(PurchaseValidationError):
        create_pending_purchase(
            session, price_provider(), user_id, Decimal(amount), "invalid-key"
        )

    assert session.scalar(select(func.count(Purchase.id))) == 0


def test_idempotency_key_returns_same_pending_purchase_without_duplication():
    session, user_id = setup_session()
    first = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "same-key"
    )
    retry = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "same-key"
    )

    assert retry.purchase.id == first.purchase.id
    assert retry.confirmation_token is None
    assert session.scalar(select(func.count(Purchase.id))) == 1


def test_idempotency_key_cannot_be_reused_for_another_amount():
    session, user_id = setup_session()
    create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "same-key"
    )

    with pytest.raises(IdempotencyConflictError):
        create_pending_purchase(
            session, price_provider(), user_id, Decimal("501.00"), "same-key"
        )


def test_short_window_duplicate_detection_rejects_different_key():
    session, user_id = setup_session()
    create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "first-key"
    )

    with pytest.raises(DuplicatePurchaseError):
        create_pending_purchase(
            session, price_provider(), user_id, Decimal("500.00"), "second-key"
        )
    assert session.scalar(select(func.count(Purchase.id))) == 1


def test_confirmation_is_single_use_and_creates_exactly_one_ledger_entry():
    session, user_id = setup_session()
    pending = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "purchase-key"
    )

    confirmed = confirm_purchase(
        session, pending.purchase.id, user_id, pending.confirmation_token
    )
    assert confirmed.status == "completed"
    assert session.scalar(select(func.count(LedgerEntry.id))) == 1

    with pytest.raises(ConfirmationError):
        confirm_purchase(
            session, pending.purchase.id, user_id, pending.confirmation_token
        )
    assert session.scalar(select(func.count(LedgerEntry.id))) == 1


def test_user_cannot_confirm_another_users_purchase():
    session, owner_id = setup_session()
    other_user = User()
    session.add(other_user)
    session.commit()
    pending = create_pending_purchase(
        session, price_provider(), owner_id, Decimal("500.00"), "owned-key"
    )

    with pytest.raises(ConfirmationError):
        confirm_purchase(
            session, pending.purchase.id, other_user.id, pending.confirmation_token
        )

    assert pending.purchase.status == "pending"
    assert session.scalar(select(func.count(LedgerEntry.id))) == 0
    confirm_purchase(session, pending.purchase.id, owner_id, pending.confirmation_token)
    assert session.scalar(select(func.count(LedgerEntry.id))) == 1


def test_recently_completed_same_amount_is_a_duplicate():
    session, user_id = setup_session()
    pending = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "first-key"
    )
    confirm_purchase(session, pending.purchase.id, user_id, pending.confirmation_token)

    with pytest.raises(DuplicatePurchaseError):
        create_pending_purchase(
            session,
            price_provider(),
            user_id,
            Decimal("500.00"),
            "second-key",
        )
    assert session.scalar(select(func.count(Purchase.id))) == 1


def test_same_amount_is_allowed_after_duplicate_window_expires():
    session, user_id = setup_session()
    first = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "first-key"
    )
    first.purchase.created_at = first.purchase.created_at - timedelta(seconds=11)
    session.flush()

    second = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "second-key"
    )

    assert second.purchase.id != first.purchase.id
    assert session.scalar(select(func.count(Purchase.id))) == 2


def test_failed_ledger_insert_rolls_back_purchase_completion():
    session, user_id = setup_session()
    pending = create_pending_purchase(
        session, price_provider(), user_id, Decimal("500.00"), "purchase-key"
    )
    session.add(
        LedgerEntry(
            user_id=user_id,
            purchase_id=pending.purchase.id,
            entry_type="purchase",
            amount_inr=Decimal("500.00"),
        )
    )
    session.commit()

    with pytest.raises(IntegrityError):
        confirm_purchase(
            session, pending.purchase.id, user_id, pending.confirmation_token
        )
    session.rollback()
    session.refresh(pending.purchase)

    assert pending.purchase.status == "pending"
    assert session.scalar(select(func.count(LedgerEntry.id))) == 1


def test_purchase_is_not_created_when_price_is_unavailable():
    session, user_id = setup_session()

    class TimeoutProvider(GoldPriceProvider):
        def get_price_per_gram(self, timeout_seconds):
            raise TimeoutError("provider timed out")

    provider = CachedGoldPriceProvider(TimeoutProvider())

    with pytest.raises(PriceUnavailableError):
        create_pending_purchase(
            session, provider, user_id, Decimal("500.00"), "unavailable-key"
        )
    assert session.scalar(select(func.count(Purchase.id))) == 0
