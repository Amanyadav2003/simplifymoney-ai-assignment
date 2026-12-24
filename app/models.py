from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.money import GramUnits, INRMinorUnits


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    purchases: Mapped[list["Purchase"]] = relationship(back_populates="user")
    sips: Mapped[list["SIP"]] = relationship(back_populates="user")


class Purchase(Base):
    __tablename__ = "purchases"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_purchase_user_idempotency"),
        CheckConstraint("status IN ('pending', 'completed', 'failed')", name="ck_purchase_status"),
        CheckConstraint("amount_inr > 0", name="ck_purchase_amount_positive"),
        CheckConstraint("grams > 0", name="ck_purchase_grams_positive"),
        CheckConstraint("price_per_gram_inr > 0", name="ck_purchase_price_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_inr: Mapped[Decimal] = mapped_column(INRMinorUnits(), nullable=False)
    grams: Mapped[Decimal] = mapped_column(GramUnits(), nullable=False)
    price_per_gram_inr: Mapped[Decimal] = mapped_column(INRMinorUnits(), nullable=False)
    confirmation_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    user: Mapped[User] = relationship(back_populates="purchases")
    ledger_entry: Mapped["LedgerEntry | None"] = relationship(back_populates="purchase", uselist=False)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("entry_type IN ('purchase', 'refund', 'adjustment')", name="ck_ledger_entry_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    purchase_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchases.id"), nullable=True, unique=True
    )
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_inr: Mapped[Decimal] = mapped_column(INRMinorUnits(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    purchase: Mapped[Purchase | None] = relationship(back_populates="ledger_entry")


class SIP(Base):
    __tablename__ = "sips"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_sip_user_idempotency"),
        CheckConstraint("frequency IN ('daily', 'weekly', 'monthly')", name="ck_sip_frequency"),
        CheckConstraint("status IN ('active', 'paused', 'cancelled')", name="ck_sip_status"),
        CheckConstraint("amount_inr > 0", name="ck_sip_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_inr: Mapped[Decimal] = mapped_column(INRMinorUnits(), nullable=False)
    frequency: Mapped[str] = mapped_column(String(8), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    next_due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    user: Mapped[User] = relationship(back_populates="sips")
    installments: Mapped[list["SIPInstallment"]] = relationship(back_populates="sip")


class SIPProposal(Base):
    __tablename__ = "sip_proposals"
    __table_args__ = (
        CheckConstraint(
            "frequency IN ('daily', 'weekly', 'monthly')",
            name="ck_sip_proposal_frequency",
        ),
        CheckConstraint(
            "status IN ('pending', 'confirmed')",
            name="ck_sip_proposal_status",
        ),
        CheckConstraint("amount_inr > 0", name="ck_sip_proposal_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    amount_inr: Mapped[Decimal] = mapped_column(INRMinorUnits(), nullable=False)
    frequency: Mapped[str] = mapped_column(String(8), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    confirmation_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending")
    sip_id: Mapped[int | None] = mapped_column(ForeignKey("sips.id"), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class SIPInstallment(Base):
    __tablename__ = "sip_installments"
    __table_args__ = (
        UniqueConstraint("sip_id", "due_date", name="uq_sip_installment_due_date"),
        CheckConstraint("status IN ('pending', 'completed', 'failed', 'skipped')", name="ck_sip_installment_status"),
        CheckConstraint("amount_inr > 0", name="ck_sip_installment_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sip_id: Mapped[int] = mapped_column(ForeignKey("sips.id"), nullable=False, index=True)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount_inr: Mapped[Decimal] = mapped_column(INRMinorUnits(), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending")
    purchase_id: Mapped[int | None] = mapped_column(ForeignKey("purchases.id"), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    sip: Mapped[SIP] = relationship(back_populates="installments")
