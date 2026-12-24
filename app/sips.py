"""Gold SIP creation and simulated installment processing."""

import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.gold_price import CachedGoldPriceProvider, PriceUnavailableError
from app.models import SIP, SIPInstallment
from app.money import quantize_inr
from app.purchases import (
    MAX_PURCHASE_INR,
    MIN_PURCHASE_INR,
    PurchaseValidationError,
    confirm_purchase,
    create_pending_purchase,
)


class SIPValidationError(ValueError):
    """Raised when SIP details are invalid."""


class SIPIdempotencyConflictError(ValueError):
    """Raised when an idempotency key is reused for different SIP details."""


class SIPNotFoundError(LookupError):
    """Raised when a SIP is missing or is not owned by the requesting user."""


class SIPStateError(ValueError):
    """Raised when a SIP cannot transition to the requested state."""


def create_sip(
    session: Session,
    user_id: int,
    amount_inr: Decimal,
    frequency: str,
    start_date: date,
    idempotency_key: str,
) -> SIP:
    """Create or return an idempotent SIP schedule."""
    amount = _validated_amount(amount_inr)
    if frequency not in ("daily", "weekly", "monthly"):
        raise SIPValidationError("Frequency must be daily, weekly, or monthly")
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise SIPValidationError("A valid start_date is required")
    if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 128:
        raise ValueError("Idempotency key must contain 1 to 128 characters")

    with _transaction(session):
        existing = session.scalar(
            select(SIP).where(
                SIP.user_id == user_id,
                SIP.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            if (
                existing.amount_inr != amount
                or existing.frequency != frequency
                or existing.start_date != start_date
            ):
                raise SIPIdempotencyConflictError(
                    "Idempotency key was already used with different SIP details"
                )
            return existing

        if start_date < date.today():
            raise SIPValidationError("SIP start_date cannot be in the past")

        sip = SIP(
            user_id=user_id,
            idempotency_key=idempotency_key,
            amount_inr=amount,
            frequency=frequency,
            start_date=start_date,
            next_due_date=start_date,
            status="active",
        )
        session.add(sip)
        session.flush()
        return sip


def run_due_sips(
    session: Session,
    price_provider: CachedGoldPriceProvider,
    as_of: date,
) -> list[SIPInstallment]:
    """Process at most one due installment per active SIP without real-world execution."""
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValueError("as_of must be a date")

    with _transaction(session):
        due_sip_ids = session.scalars(
            select(SIP.id)
            .where(SIP.status == "active", SIP.next_due_date <= as_of)
            .order_by(SIP.id)
        ).all()
        processed: list[SIPInstallment] = []

        for sip_id in due_sip_ids:
            with session.begin_nested():
                sip = session.scalar(
                    select(SIP).where(SIP.id == sip_id).with_for_update()
                )
                if sip is None or sip.status != "active" or sip.next_due_date > as_of:
                    continue

                due_date = sip.next_due_date
                installment = session.scalar(
                    select(SIPInstallment).where(
                        SIPInstallment.sip_id == sip.id,
                        SIPInstallment.due_date == due_date,
                    )
                )
                if installment is not None:
                    if installment.status == "pending":
                        installment.status = "failed"
                    sip.next_due_date = next_due_date(sip, due_date)
                    session.flush()
                    processed.append(installment)
                    continue

                installment = SIPInstallment(
                    sip_id=sip.id,
                    due_date=due_date,
                    amount_inr=sip.amount_inr,
                    status="pending",
                )
                try:
                    with session.begin_nested():
                        session.add(installment)
                        session.flush()
                except IntegrityError:
                    # Another scheduler may have inserted this (SIP, due date).
                    existing = session.scalar(
                        select(SIPInstallment).where(
                            SIPInstallment.sip_id == sip.id,
                            SIPInstallment.due_date == due_date,
                        )
                    )
                    if existing is None:
                        raise
                    sip.next_due_date = next_due_date(sip, due_date)
                    session.flush()
                    processed.append(existing)
                    continue

                try:
                    with session.begin_nested():
                        pending = create_pending_purchase(
                            session,
                            price_provider,
                            sip.user_id,
                            sip.amount_inr,
                            f"sip-{sip.id}-{due_date.isoformat()}",
                            duplicate_window_seconds=0,
                        )
                        if pending.confirmation_token is None:
                            installment.status = "failed"
                        else:
                            purchase = confirm_purchase(
                                session,
                                pending.purchase.id,
                                sip.user_id,
                                pending.confirmation_token,
                            )
                            installment.purchase_id = purchase.id
                            installment.status = "completed"
                        session.flush()
                except (PriceUnavailableError, PurchaseValidationError, ValueError):
                    installment.status = "failed"

                sip.next_due_date = next_due_date(sip, due_date)
                session.flush()
                processed.append(installment)

        return processed


def pause_sip(session: Session, user_id: int, sip_id: int) -> SIP:
    """Pause one SIP owned by the user."""
    with _transaction(session):
        sip = _owned_sip(session, user_id, sip_id)
        if sip.status == "cancelled":
            raise SIPStateError("A cancelled SIP cannot be paused")
        sip.status = "paused"
        session.flush()
        return sip


def resume_sip(session: Session, user_id: int, sip_id: int) -> SIP:
    """Resume one paused SIP owned by the user."""
    with _transaction(session):
        sip = _owned_sip(session, user_id, sip_id)
        if sip.status == "cancelled":
            raise SIPStateError("A cancelled SIP cannot be resumed")
        sip.status = "active"
        session.flush()
        return sip


def cancel_sip(session: Session, user_id: int, sip_id: int) -> SIP:
    """Cancel one SIP owned by the user."""
    with _transaction(session):
        sip = _owned_sip(session, user_id, sip_id)
        sip.status = "cancelled"
        session.flush()
        return sip


def next_due_date(sip: SIP, due_date: date) -> date:
    """Calculate the next schedule date, preserving a monthly SIP's intended day."""
    if sip.frequency == "daily":
        return due_date + timedelta(days=1)
    if sip.frequency == "weekly":
        return due_date + timedelta(days=7)
    if sip.frequency == "monthly":
        year = due_date.year + (due_date.month == 12)
        month = 1 if due_date.month == 12 else due_date.month + 1
        intended_day = sip.start_date.day
        return date(year, month, min(intended_day, calendar.monthrange(year, month)[1]))
    raise SIPValidationError(f"Unsupported SIP frequency: {sip.frequency}")


def _validated_amount(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError("SIP amount must be a Decimal")
    amount = quantize_inr(value)
    if amount < MIN_PURCHASE_INR or amount > MAX_PURCHASE_INR:
        raise SIPValidationError("SIP amount must be between INR 10 and INR 200000")
    return amount


def _owned_sip(session: Session, user_id: int, sip_id: int) -> SIP:
    sip = session.scalar(
        select(SIP).where(SIP.id == sip_id, SIP.user_id == user_id).with_for_update()
    )
    if sip is None:
        raise SIPNotFoundError("SIP was not found for this user")
    return sip


def _transaction(session: Session):
    return session.begin_nested() if session.in_transaction() else session.begin()
