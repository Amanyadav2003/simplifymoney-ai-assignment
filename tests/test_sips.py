from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database import Base
from app.gold_price import (
    CachedGoldPriceProvider,
    GoldPriceProvider,
    PriceUnavailableError,
    StaticGoldPriceProvider,
)
from app.models import LedgerEntry, Purchase, SIP, SIPInstallment, User
from app.sips import (
    SIPIdempotencyConflictError,
    SIPNotFoundError,
    SIPStateError,
    SIPValidationError,
    cancel_sip,
    create_sip,
    pause_sip,
    resume_sip,
    run_due_sips,
)


def setup_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine, expire_on_commit=False)
    user = User()
    session.add(user)
    session.commit()
    return session, user.id


def price_provider():
    return CachedGoldPriceProvider(StaticGoldPriceProvider(Decimal("6500.00")))


def make_sip(session, user_id, start_date, frequency="daily", key="sip-key"):
    return create_sip(
        session,
        user_id,
        Decimal("500.00"),
        frequency,
        start_date,
        key,
    )


@pytest.mark.parametrize("frequency", ["daily", "weekly", "monthly"])
def test_create_sip_supports_each_frequency(frequency):
    session, user_id = setup_session()
    start_date = date.today()

    sip = make_sip(session, user_id, start_date, frequency)

    assert sip.frequency == frequency
    assert sip.amount_inr == Decimal("500.00")
    assert sip.start_date == start_date
    assert sip.next_due_date == start_date
    assert sip.status == "active"


def test_create_sip_rejects_past_start_date():
    session, user_id = setup_session()

    with pytest.raises(SIPValidationError, match="cannot be in the past"):
        make_sip(session, user_id, date.today() - timedelta(days=1))

    assert session.scalar(select(func.count(SIP.id))) == 0


def test_duplicate_sip_idempotency_returns_existing_sip():
    session, user_id = setup_session()
    start_date = date.today()
    first = make_sip(session, user_id, start_date)

    retry = make_sip(session, user_id, start_date)

    assert retry.id == first.id
    assert session.scalar(select(func.count(SIP.id))) == 1


def test_same_sip_idempotency_key_with_different_details_conflicts():
    session, user_id = setup_session()
    start_date = date.today()
    make_sip(session, user_id, start_date)

    with pytest.raises(SIPIdempotencyConflictError):
        create_sip(
            session,
            user_id,
            Decimal("501.00"),
            "daily",
            start_date,
            "sip-key",
        )


def test_monthly_schedule_restores_intended_day_after_short_month():
    session, user_id = setup_session()
    sip = make_sip(session, user_id, date(2027, 1, 31), "monthly")

    result = run_due_sips(session, price_provider(), date(2027, 1, 31))
    assert result[0].due_date == date(2027, 1, 31)
    assert sip.next_due_date == date(2027, 2, 28)

    result = run_due_sips(session, price_provider(), date(2027, 2, 28))
    assert result[0].due_date == date(2027, 2, 28)
    assert sip.next_due_date == date(2027, 3, 31)


def test_run_due_sip_creates_one_purchase_and_one_ledger_entry():
    session, user_id = setup_session()
    today = date.today()
    make_sip(session, user_id, today)

    installments = run_due_sips(session, price_provider(), today)

    assert not session.in_transaction()
    assert len(installments) == 1
    assert installments[0].status == "completed"
    assert installments[0].purchase_id is not None
    assert session.scalar(select(func.count(Purchase.id))) == 1
    assert session.scalar(select(func.count(LedgerEntry.id))) == 1
    purchase = session.get(Purchase, installments[0].purchase_id)
    assert purchase.status == "completed"
    assert purchase.amount_inr == Decimal("500.00")
    assert purchase.ledger_entry.purchase_id == purchase.id


@pytest.mark.parametrize(
    ("frequency", "days"),
    [("daily", 1), ("weekly", 7)],
)
def test_daily_and_weekly_schedules_advance_correctly(frequency, days):
    session, user_id = setup_session()
    today = date.today()
    sip = make_sip(session, user_id, today, frequency)

    run_due_sips(session, price_provider(), today)

    assert sip.next_due_date == today + timedelta(days=days)


def test_run_due_sips_does_not_run_future_installment():
    session, user_id = setup_session()
    start_date = date.today() + timedelta(days=1)
    make_sip(session, user_id, start_date)

    assert run_due_sips(session, price_provider(), date.today()) == []
    assert session.scalar(select(func.count(SIPInstallment.id))) == 0
    assert session.scalar(select(func.count(Purchase.id))) == 0


@pytest.mark.parametrize("status", ["paused", "cancelled"])
def test_run_due_sips_skips_paused_or_cancelled_sip(status):
    session, user_id = setup_session()
    sip = make_sip(session, user_id, date.today())
    sip.status = status
    session.commit()

    assert run_due_sips(session, price_provider(), date.today()) == []
    assert session.scalar(select(func.count(SIPInstallment.id))) == 0


def test_pause_resume_and_cancel_sip():
    session, user_id = setup_session()
    sip = make_sip(session, user_id, date.today())

    assert pause_sip(session, user_id, sip.id).status == "paused"
    assert resume_sip(session, user_id, sip.id).status == "active"
    assert cancel_sip(session, user_id, sip.id).status == "cancelled"
    with pytest.raises(SIPStateError, match="cannot be resumed"):
        resume_sip(session, user_id, sip.id)


def test_sip_lifecycle_checks_user_ownership():
    session, user_id = setup_session()
    sip = make_sip(session, user_id, date.today())
    other_user = User()
    session.add(other_user)
    session.commit()

    for operation in (pause_sip, resume_sip, cancel_sip):
        with pytest.raises(SIPNotFoundError):
            operation(session, other_user.id, sip.id)

    assert sip.status == "active"


def test_duplicate_installment_execution_does_not_duplicate_purchase_or_ledger():
    session, user_id = setup_session()
    today = date.today()
    sip = make_sip(session, user_id, today)
    first = run_due_sips(session, price_provider(), today)[0]
    sip.next_due_date = first.due_date
    session.commit()

    repeated = run_due_sips(session, price_provider(), today)

    assert len(repeated) == 1
    assert repeated[0].id == first.id
    assert session.scalar(select(func.count(SIPInstallment.id))) == 1
    assert session.scalar(select(func.count(Purchase.id))) == 1
    assert session.scalar(select(func.count(LedgerEntry.id))) == 1


def test_price_provider_failure_marks_installment_failed_without_purchase():
    class UnavailableProvider(GoldPriceProvider):
        def get_price_per_gram(self, timeout_seconds):
            raise TimeoutError("provider timed out")

    session, user_id = setup_session()
    sip = make_sip(session, user_id, date.today())
    provider = CachedGoldPriceProvider(UnavailableProvider())

    installments = run_due_sips(session, provider, date.today())

    assert len(installments) == 1
    assert installments[0].status == "failed"
    assert installments[0].purchase_id is None
    assert sip.next_due_date == date.today() + timedelta(days=1)
    assert session.scalar(select(func.count(Purchase.id))) == 0
    assert session.scalar(select(func.count(LedgerEntry.id))) == 0


def test_same_amount_sips_both_complete_without_recent_purchase_collision():
    session, user_id = setup_session()
    today = date.today()
    make_sip(session, user_id, today, key="first-sip")
    make_sip(session, user_id, today, key="second-sip")

    installments = run_due_sips(session, price_provider(), today)

    assert len(installments) == 2
    assert all(installment.status == "completed" for installment in installments)
    assert session.scalar(select(func.count(Purchase.id))) == 2
    assert session.scalar(select(func.count(LedgerEntry.id))) == 2


def test_provider_unavailable_error_is_handled_as_failed_installment():
    class RaisingProvider:
        def get_price_per_gram(self):
            raise PriceUnavailableError("No current quote")

    session, user_id = setup_session()
    make_sip(session, user_id, date.today())

    installments = run_due_sips(session, RaisingProvider(), date.today())

    assert installments[0].status == "failed"
    assert session.scalar(select(func.count(Purchase.id))) == 0
