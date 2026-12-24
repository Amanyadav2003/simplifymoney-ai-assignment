from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Purchase, SIP, SIPInstallment, User


def make_engine():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def make_sip(user_id, idempotency_key="sip-key", amount=Decimal("500.00")):
    return SIP(
        user_id=user_id,
        idempotency_key=idempotency_key,
        amount_inr=amount,
        frequency="monthly",
        start_date=date(2026, 1, 31),
        next_due_date=date(2026, 1, 31),
    )


def test_schema_has_core_tables_and_sip_due_date_uniqueness():
    engine = make_engine()

    inspector = inspect(engine)
    assert {"users", "purchases", "ledger_entries", "sips", "sip_installments"} <= set(
        inspector.get_table_names()
    )
    unique_constraints = inspector.get_unique_constraints("sip_installments")
    assert any(constraint["column_names"] == ["sip_id", "due_date"] for constraint in unique_constraints)
    sip_constraints = inspector.get_unique_constraints("sips")
    assert any(constraint["column_names"] == ["user_id", "idempotency_key"] for constraint in sip_constraints)
    purchase_constraints = inspector.get_unique_constraints("purchases")
    assert any(
        constraint["column_names"] == ["user_id", "idempotency_key"]
        for constraint in purchase_constraints
    )


def test_sqlite_round_trip_preserves_decimal_model_values():
    engine = make_engine()

    with Session(engine) as session:
        user = User()
        session.add(user)
        session.flush()
        session.add(
            Purchase(
                user_id=user.id,
                idempotency_key="test-key",
                amount_inr=Decimal("1250.50"),
                grams=Decimal("0.1234"),
                price_per_gram_inr=Decimal("10125.75"),
                status="completed",
            )
        )
        sip = make_sip(user.id)
        session.add(sip)
        session.flush()
        session.add(
            SIPInstallment(
                sip_id=sip.id,
                due_date=date(2026, 1, 31),
                amount_inr=Decimal("500.00"),
            )
        )
        session.commit()

        purchase = session.query(Purchase).one()
        installment = session.query(SIPInstallment).one()
        assert purchase.amount_inr == Decimal("1250.50")
        assert purchase.grams == Decimal("0.1234")
        assert purchase.price_per_gram_inr == Decimal("10125.75")
        assert installment.amount_inr == Decimal("500.00")

        stored_values = session.execute(
            text(
                "SELECT amount_inr, grams, price_per_gram_inr "
                "FROM purchases WHERE id = :purchase_id"
            ),
            {"purchase_id": purchase.id},
        ).one()
        assert stored_values == (125050, 1234, 1012575)
        assert all(type(value) is int for value in stored_values)

def test_duplicate_purchase_idempotency_key_is_rejected_for_same_user():
    engine = make_engine()
    with Session(engine) as session:
        user = User()
        session.add(user)
        session.flush()
        first = Purchase(
            user_id=user.id,
            idempotency_key="same-key",
            amount_inr=Decimal("1.00"),
            grams=Decimal("0.0001"),
            price_per_gram_inr=Decimal("1.00"),
        )
        second = Purchase(
            user_id=user.id,
            idempotency_key="same-key",
            amount_inr=Decimal("1.00"),
            grams=Decimal("0.0001"),
            price_per_gram_inr=Decimal("1.00"),
        )
        session.add_all([first, second])
        with pytest.raises(IntegrityError):
            session.commit()

def test_duplicate_sip_idempotency_key_is_rejected_for_same_user():
    engine = make_engine()
    with Session(engine) as session:
        user = User()
        session.add(user)
        session.flush()
        session.add_all([make_sip(user.id, "same-key"), make_sip(user.id, "same-key")])
        with pytest.raises(IntegrityError):
            session.commit()


def test_duplicate_sip_installment_due_date_is_rejected():
    engine = make_engine()
    with Session(engine) as session:
        user = User()
        session.add(user)
        session.flush()
        sip = make_sip(user.id)
        session.add(sip)
        session.flush()
        session.add_all(
            [
                SIPInstallment(sip_id=sip.id, due_date=date(2026, 1, 31), amount_inr=Decimal("500.00")),
                SIPInstallment(sip_id=sip.id, due_date=date(2026, 1, 31), amount_inr=Decimal("500.00")),
            ]
        )
        with pytest.raises(IntegrityError):
            session.commit()


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("purchase", "amount_inr", Decimal("0")),
        ("purchase", "amount_inr", Decimal("-1.00")),
        ("purchase", "grams", Decimal("0")),
        ("purchase", "grams", Decimal("-0.0001")),
        ("purchase", "price_per_gram_inr", Decimal("0")),
        ("purchase", "price_per_gram_inr", Decimal("-1.00")),
        ("sip", "amount_inr", Decimal("0")),
        ("sip", "amount_inr", Decimal("-1.00")),
        ("installment", "amount_inr", Decimal("0")),
        ("installment", "amount_inr", Decimal("-1.00")),
    ],
)
def test_database_rejects_non_positive_financial_values(kind, field, value):
    engine = make_engine()
    with Session(engine) as session:
        user = User()
        session.add(user)
        session.flush()

        if kind == "purchase":
            record = Purchase(
                user_id=user.id,
                idempotency_key="invalid-value",
                amount_inr=Decimal("1.00"),
                grams=Decimal("0.0001"),
                price_per_gram_inr=Decimal("1.00"),
            )
        elif kind == "sip":
            record = make_sip(user.id)
        else:
            sip = make_sip(user.id)
            session.add(sip)
            session.flush()
            record = SIPInstallment(
                sip_id=sip.id,
                due_date=date(2026, 1, 31),
                amount_inr=Decimal("1.00"),
            )

        setattr(record, field, value)
        session.add(record)
        with pytest.raises(IntegrityError):
            session.commit()
