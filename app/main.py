"""FastAPI interface for simulated gold purchases and SIPs."""

import hashlib
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Callable, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.chat import classify_message
from app.database import Base, make_engine, make_session_factory
from app.gold_price import (
    CachedGoldPriceProvider,
    PriceUnavailableError,
    StaticGoldPriceProvider,
)
from app.models import Purchase, SIP, SIPInstallment, SIPProposal, User
from app.money import quantize_grams, quantize_inr
from app.purchases import (
    ConfirmationError,
    DuplicatePurchaseError,
    IdempotencyConflictError,
    MAX_PURCHASE_INR,
    MIN_PURCHASE_INR,
    PurchaseValidationError,
    confirm_purchase,
    create_pending_purchase,
)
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

logger = logging.getLogger("app.api")


class PurchaseCreateRequest(BaseModel):
    user_id: int = Field(gt=0)
    amount_inr: Decimal = Field(gt=0, allow_inf_nan=False)


class PurchaseConfirmRequest(BaseModel):
    user_id: int = Field(gt=0)
    confirmation_token: str = Field(min_length=1)


class UserActionRequest(BaseModel):
    user_id: int = Field(gt=0)


class SIPCreateRequest(BaseModel):
    user_id: int = Field(gt=0)
    amount_inr: Decimal = Field(gt=0, allow_inf_nan=False)
    frequency: Literal["daily", "weekly", "monthly"]
    start_date: date


class RunDueRequest(BaseModel):
    as_of: date


class ChatRequest(BaseModel):
    user_id: int = Field(gt=0)
    message: str = Field(min_length=1, max_length=2000)
    sip_id: int | None = Field(default=None, gt=0)
    sip_proposal_id: int | None = Field(default=None, gt=0)
    purchase_id: int | None = Field(default=None, gt=0)
    confirmation_token: str | None = Field(default=None, min_length=1)


class ChatResponse(BaseModel):
    intent: str
    reply: str
    data: dict | None = None


class PurchaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    amount_inr: Decimal
    grams: Decimal
    price_per_gram_inr: Decimal
    status: str
    created_at: datetime


class PurchaseCreatedResponse(PurchaseResponse):
    confirmation_token: str | None = Field(default=None, min_length=1)


class SIPResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    amount_inr: Decimal
    frequency: str
    start_date: date
    next_due_date: date
    status: str
    created_at: datetime


class SIPInstallmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sip_id: int
    due_date: date
    amount_inr: Decimal
    status: str
    purchase_id: int | None
    created_at: datetime


def get_db(request: Request) -> Iterator[Session]:
    """Provide one SQLAlchemy session for the duration of a request."""
    session = request.app.state.session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _log_event(request: Request, event: str, user_id: int | None = None) -> None:
    logger.info(
        json.dumps(
            {
                "event": event,
                "request_id": request.state.request_id,
                "user_id": user_id,
            },
            separators=(",", ":"),
        )
    )


def _require_user(session: Session, user_id: int) -> None:
    if session.get(User, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")


def _get_price_provider(request: Request) -> CachedGoldPriceProvider:
    return request.app.state.price_provider


def create_app(
    database_url: str | None = None,
    price_provider: CachedGoldPriceProvider | None = None,
) -> FastAPI:
    """Create an app instance with its own configurable database and price source."""
    engine = make_engine(
        database_url or os.getenv("DATABASE_URL", "sqlite:///./digital_gold.db")
    )
    session_factory = make_session_factory(engine)
    if price_provider is None:
        configured_price = Decimal(os.getenv("GOLD_PRICE_PER_GRAM_INR", "6500.00"))
        price_provider = CachedGoldPriceProvider(
            StaticGoldPriceProvider(configured_price)
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        Base.metadata.create_all(engine)
        yield

    app = FastAPI(
        title="Simplify Money Gold Assistant API",
        description=(
            "User identity is currently simulated: user_id values supplied in "
            "requests are not production authentication. Ownership checks limit "
            "access relative to the supplied user_id."
        ),
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.price_provider = price_provider

    @app.middleware("http")
    async def request_logging(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", "").strip()
        request.state.request_id = request_id[:128] if request_id else str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id

        user_id = getattr(request.state, "user_id", None)
        if user_id is None:
            user_id = request.query_params.get("user_id")
        try:
            user_id = int(user_id) if user_id is not None else None
        except ValueError:
            user_id = None
        if user_id is None:
            path_user_id = request.path_params.get("user_id")
            try:
                user_id = int(path_user_id) if path_user_id is not None else None
            except (TypeError, ValueError):
                user_id = None
        if user_id is not None:
            request.state.user_id = user_id
        logger.info(
            json.dumps(
                {
                    "event": "request_completed",
                    "request_id": request.state.request_id,
                    "user_id": user_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                },
                separators=(",", ":"),
            )
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request_handler(_: Request, __: RequestValidationError):
        return JSONResponse(status_code=400, content={"detail": "Invalid request data"})

    @app.exception_handler(PurchaseValidationError)
    @app.exception_handler(SIPValidationError)
    async def invalid_business_request_handler(_: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(IdempotencyConflictError)
    @app.exception_handler(DuplicatePurchaseError)
    @app.exception_handler(SIPIdempotencyConflictError)
    @app.exception_handler(SIPStateError)
    @app.exception_handler(ConfirmationError)
    async def conflict_handler(_: Request, exc: ValueError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(SIPNotFoundError)
    async def sip_not_found_handler(_: Request, __: SIPNotFoundError):
        return JSONResponse(status_code=404, content={"detail": "SIP not found"})

    @app.exception_handler(PriceUnavailableError)
    async def price_unavailable_handler(_: Request, __: PriceUnavailableError):
        return JSONResponse(
            status_code=503, content={"detail": "Gold price is currently unavailable"}
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(_: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(Exception)
    async def internal_error_handler(request: Request, exc: Exception):
        logger.error(
            json.dumps(
                {
                    "event": "request_failed",
                    "request_id": getattr(request.state, "request_id", None),
                    "user_id": getattr(request.state, "user_id", None),
                    "error_type": type(exc).__name__,
                },
                separators=(",", ":"),
            )
        )
        return JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/purchases/create", response_model=PurchaseCreatedResponse)
    def create_purchase(
        body: PurchaseCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str = Header(
            ..., alias="Idempotency-Key", min_length=1, max_length=128
        ),
        session: Session = Depends(get_db),
        provider: CachedGoldPriceProvider = Depends(_get_price_provider),
    ):
        request.state.user_id = body.user_id
        _require_user(session, body.user_id)
        pending = create_pending_purchase(
            session,
            provider,
            body.user_id,
            body.amount_inr,
            idempotency_key,
        )
        session.commit()
        response.status_code = 201 if pending.confirmation_token is not None else 200
        _log_event(request, "purchase_created", body.user_id)
        return {
            **PurchaseResponse.model_validate(pending.purchase).model_dump(),
            "confirmation_token": pending.confirmation_token,
        }

    @app.post(
        "/purchases/{purchase_id}/confirm", response_model=PurchaseResponse
    )
    def confirm_purchase_endpoint(
        purchase_id: int,
        body: PurchaseConfirmRequest,
        request: Request,
        session: Session = Depends(get_db),
    ):
        request.state.user_id = body.user_id
        purchase = session.scalar(
            select(Purchase).where(
                Purchase.id == purchase_id, Purchase.user_id == body.user_id
            )
        )
        if purchase is None:
            raise HTTPException(status_code=404, detail="Purchase not found")

        confirmed = confirm_purchase(
            session, purchase_id, body.user_id, body.confirmation_token
        )
        session.commit()
        _log_event(request, "purchase_confirmed", body.user_id)
        return confirmed

    @app.get("/purchases/{purchase_id}", response_model=PurchaseResponse)
    def get_purchase(
        purchase_id: int,
        request: Request,
        user_id: int = Query(gt=0),
        session: Session = Depends(get_db),
    ):
        request.state.user_id = user_id
        purchase = session.scalar(
            select(Purchase).where(
                Purchase.id == purchase_id, Purchase.user_id == user_id
            )
        )
        if purchase is None:
            raise HTTPException(status_code=404, detail="Purchase not found")
        return purchase

    @app.get("/users/{user_id}/purchases", response_model=list[PurchaseResponse])
    def list_purchases(
        user_id: int, request: Request, session: Session = Depends(get_db)
    ):
        request.state.user_id = user_id
        _require_user(session, user_id)
        return session.scalars(
            select(Purchase)
            .where(Purchase.user_id == user_id)
            .order_by(Purchase.id)
        ).all()

    @app.post("/sips", response_model=SIPResponse)
    def create_sip_endpoint(
        body: SIPCreateRequest,
        request: Request,
        response: Response,
        idempotency_key: str = Header(
            ..., alias="Idempotency-Key", min_length=1, max_length=128
        ),
        session: Session = Depends(get_db),
    ):
        request.state.user_id = body.user_id
        _require_user(session, body.user_id)
        already_exists = session.scalar(
            select(SIP.id).where(
                SIP.user_id == body.user_id,
                SIP.idempotency_key == idempotency_key,
            )
        ) is not None
        sip = create_sip(
            session,
            body.user_id,
            body.amount_inr,
            body.frequency,
            body.start_date,
            idempotency_key,
        )
        session.commit()
        response.status_code = 200 if already_exists else 201
        _log_event(request, "sip_created", body.user_id)
        return sip

    @app.get("/users/{user_id}/sips", response_model=list[SIPResponse])
    def list_sips(user_id: int, request: Request, session: Session = Depends(get_db)):
        request.state.user_id = user_id
        _require_user(session, user_id)
        return session.scalars(
            select(SIP).where(SIP.user_id == user_id).order_by(SIP.id)
        ).all()

    @app.get("/sips/{sip_id}", response_model=SIPResponse)
    def get_sip(
        sip_id: int,
        request: Request,
        user_id: int = Query(gt=0),
        session: Session = Depends(get_db),
    ):
        request.state.user_id = user_id
        sip = session.scalar(
            select(SIP).where(SIP.id == sip_id, SIP.user_id == user_id)
        )
        if sip is None:
            raise HTTPException(status_code=404, detail="SIP not found")
        return sip

    def _transition_sip(
        operation: Callable[[Session, int, int], SIP],
        sip_id: int,
        body: UserActionRequest,
        request: Request,
        session: Session,
        event: str,
    ):
        request.state.user_id = body.user_id
        sip = operation(session, body.user_id, sip_id)
        session.commit()
        _log_event(request, event, body.user_id)
        return sip

    @app.post("/sips/{sip_id}/pause", response_model=SIPResponse)
    def pause_sip_endpoint(
        sip_id: int,
        body: UserActionRequest,
        request: Request,
        session: Session = Depends(get_db),
    ):
        return _transition_sip(
            pause_sip, sip_id, body, request, session, "sip_paused"
        )

    @app.post("/sips/{sip_id}/resume", response_model=SIPResponse)
    def resume_sip_endpoint(
        sip_id: int,
        body: UserActionRequest,
        request: Request,
        session: Session = Depends(get_db),
    ):
        return _transition_sip(
            resume_sip, sip_id, body, request, session, "sip_resumed"
        )

    @app.post("/sips/{sip_id}/cancel", response_model=SIPResponse)
    def cancel_sip_endpoint(
        sip_id: int,
        body: UserActionRequest,
        request: Request,
        session: Session = Depends(get_db),
    ):
        return _transition_sip(
            cancel_sip, sip_id, body, request, session, "sip_cancelled"
        )

    @app.post("/sips/run-due", response_model=list[SIPInstallmentResponse])
    def run_due_sips_endpoint(
        body: RunDueRequest,
        request: Request,
        x_admin_key: str | None = Header(None, alias="X-Admin-Key"),
        session: Session = Depends(get_db),
        provider: CachedGoldPriceProvider = Depends(_get_price_provider),
    ):
        configured_key = os.getenv("SIP_ADMIN_KEY")
        if (
            configured_key is None
            or not configured_key
            or x_admin_key is None
            or not secrets.compare_digest(
                x_admin_key.encode("utf-8"), configured_key.encode("utf-8")
            )
        ):
            raise HTTPException(status_code=401, detail="Admin authorization required")

        installments = run_due_sips(session, provider, body.as_of)
        session.commit()
        _log_event(request, "sips_run_due")
        return installments

    @app.post("/chat", response_model=ChatResponse)
    def chat(
        body: ChatRequest,
        request: Request,
        session: Session = Depends(get_db),
        provider: CachedGoldPriceProvider = Depends(_get_price_provider),
    ):
        request.state.user_id = body.user_id
        _require_user(session, body.user_id)
        classified = classify_message(body.message.strip())
        intent = classified.intent
        amount = classified.amount_inr

        def answer(reply: str, data: dict | None = None):
            return ChatResponse(intent=intent, reply=reply, data=data)

        def amount_validation_error(value: Decimal) -> str | None:
            try:
                normalized = quantize_inr(value)
            except (InvalidOperation, TypeError, ValueError):
                return "Please provide a valid finite INR amount."
            if normalized < MIN_PURCHASE_INR or normalized > MAX_PURCHASE_INR:
                return (
                    "The amount must be between INR 10 and INR 200000. "
                    "No transaction was created."
                )
            return None

        if body.sip_proposal_id is not None:
            confirmation_requested = re.search(
                r"\b(confirm|yes|haan|ha|proceed)\b",
                body.message,
                re.IGNORECASE,
            )
            confirmation_rejected = re.search(
                r"\b(no|not|never|don't|dont|cannot|can't|won't)\b",
                body.message,
                re.IGNORECASE,
            )
            if not confirmation_requested or confirmation_rejected:
                return answer("Please explicitly confirm the pending SIP proposal.")
            if body.confirmation_token is None:
                return answer(
                    "To confirm, provide the pending SIP proposal ID and its "
                    "confirmation token along with an explicit confirmation."
                )
            proposal = session.scalar(
                select(SIPProposal).where(
                    SIPProposal.id == body.sip_proposal_id,
                    SIPProposal.user_id == body.user_id,
                )
            )
            if proposal is None:
                raise HTTPException(status_code=404, detail="SIP proposal not found")
            token_hash = hashlib.sha256(
                body.confirmation_token.encode("utf-8")
            ).hexdigest()
            consumed = session.execute(
                update(SIPProposal)
                .where(
                    SIPProposal.id == body.sip_proposal_id,
                    SIPProposal.user_id == body.user_id,
                    SIPProposal.status == "pending",
                    SIPProposal.confirmation_token_hash == token_hash,
                )
                .values(status="confirmed", confirmation_token_hash=None)
            )
            if consumed.rowcount != 1:
                raise HTTPException(
                    status_code=409,
                    detail="Invalid or already-used SIP confirmation token",
                )
            sip = create_sip(
                session,
                body.user_id,
                proposal.amount_inr,
                proposal.frequency,
                proposal.start_date,
                f"chat-sip-proposal-{proposal.id}",
            )
            proposal.sip_id = sip.id
            session.commit()
            _log_event(request, "chat_sip_confirmed", body.user_id)
            return answer(
                f"Your simulated {sip.frequency} SIP for INR {sip.amount_inr} "
                f"starting {sip.start_date} has been created (SIP {sip.id}).",
                {
                    "sip_id": sip.id,
                    "status": sip.status,
                    "amount_inr": sip.amount_inr,
                    "frequency": sip.frequency,
                    "start_date": sip.start_date,
                },
            )

        if intent == "gold_education":
            return answer(
                "Gold can diversify a portfolio, but its price can fall and it "
                "does not provide guaranteed returns or regular income. Consider "
                "your goals, time horizon, liquidity needs, and risk tolerance; "
                "this is general information, not personal financial advice."
            )
        if intent == "compare_gold_fd":
            return answer(
                "Gold prices fluctuate and returns are not guaranteed. An FD "
                "generally offers a stated interest rate for a chosen tenure, "
                "subject to its terms and applicable taxes. Compare liquidity, "
                "risk, tenure, and your goals; neither option is best for everyone."
            )
        if intent == "gold_quantity":
            if amount is None:
                return answer("How much INR would you like to use for the gold estimate?")
            invalid_amount = amount_validation_error(amount)
            if invalid_amount:
                return answer(invalid_amount)
            price = quantize_inr(provider.get_price_per_gram())
            grams = quantize_grams(amount / price)
            return answer(
                f"At the current indicative price of INR {price} per gram, "
                f"INR {quantize_inr(amount)} is approximately {grams} grams. "
                "The final quantity can vary with the price and applicable charges.",
                {"amount_inr": quantize_inr(amount), "price_per_gram_inr": price, "grams": grams},
            )
        if intent == "one_time_purchase":
            if amount is None:
                return answer("What INR amount would you like to use for a one-time gold purchase?")
            try:
                pending = create_pending_purchase(
                    session,
                    provider,
                    body.user_id,
                    amount,
                    secrets.token_urlsafe(24),
                )
            except PurchaseValidationError as exc:
                return answer(f"{exc}. No transaction was created.")
            session.commit()
            _log_event(request, "chat_purchase_pending", body.user_id)
            if pending.confirmation_token is None:
                return answer(
                    "This purchase is already pending and needs its original "
                    "confirmation details to continue.",
                    {"purchase_id": pending.purchase.id, "status": pending.purchase.status},
                )
            return answer(
                f"Purchase {pending.purchase.id} is pending for INR "
                f"{pending.purchase.amount_inr} (about {pending.purchase.grams} grams). "
                "Nothing has been purchased yet. To confirm, send an explicit "
                "confirmation message with this purchase ID and confirmation token.",
                {
                    "purchase_id": pending.purchase.id,
                    "confirmation_token": pending.confirmation_token,
                    "status": pending.purchase.status,
                    "amount_inr": pending.purchase.amount_inr,
                    "grams": pending.purchase.grams,
                },
            )
        if intent == "confirm_purchase":
            if not any(
                word in body.message.lower()
                for word in ("confirm", "yes", "haan", "ha", "proceed")
            ):
                return answer("Please explicitly say that you confirm the pending purchase.")
            if body.purchase_id is None or body.confirmation_token is None:
                return answer(
                    "To confirm, provide the pending purchase ID and its "
                    "confirmation token along with an explicit confirmation."
                )
            purchase = session.scalar(
                select(Purchase).where(
                    Purchase.id == body.purchase_id,
                    Purchase.user_id == body.user_id,
                )
            )
            if purchase is None:
                raise HTTPException(status_code=404, detail="Purchase not found")
            confirmed = confirm_purchase(
                session,
                body.purchase_id,
                body.user_id,
                body.confirmation_token,
            )
            session.commit()
            _log_event(request, "chat_purchase_confirmed", body.user_id)
            return answer(
                f"Purchase {confirmed.id} is confirmed. This is a simulated "
                "purchase; no real-world payment or gold transfer occurs.",
                {"purchase_id": confirmed.id, "status": confirmed.status},
            )
        if intent == "create_sip":
            if amount is None or classified.frequency is None:
                return answer(
                    "To set up a gold SIP, tell me the INR amount and frequency "
                    "(daily, weekly, or monthly). Nothing has been created yet."
                )
            invalid_amount = amount_validation_error(amount)
            if invalid_amount:
                return answer(f"{invalid_amount} No SIP proposal was created.")
            start_date = date.today()
            token = secrets.token_urlsafe(32)
            proposal = SIPProposal(
                user_id=body.user_id,
                amount_inr=quantize_inr(amount),
                frequency=classified.frequency,
                start_date=start_date,
                confirmation_token_hash=hashlib.sha256(
                    token.encode("utf-8")
                ).hexdigest(),
                status="pending",
            )
            session.add(proposal)
            session.commit()
            _log_event(request, "chat_sip_pending", body.user_id)
            return answer(
                f"Your simulated {proposal.frequency} SIP proposal for INR "
                f"{proposal.amount_inr}, starting {proposal.start_date}, is pending. "
                "No SIP has been created. To proceed, explicitly confirm with this "
                "proposal ID and confirmation token.",
                {
                    "sip_proposal_id": proposal.id,
                    "confirmation_token": token,
                    "status": proposal.status,
                    "amount_inr": proposal.amount_inr,
                    "frequency": proposal.frequency,
                    "start_date": proposal.start_date,
                },
            )
        if intent in ("pause_sip", "resume_sip", "cancel_sip"):
            sips = session.scalars(
                select(SIP).where(SIP.user_id == body.user_id).order_by(SIP.id)
            ).all()
            sip_id = body.sip_id
            if sip_id is None:
                if len(sips) != 1:
                    if not sips:
                        return answer("You don't have a gold SIP to manage yet.")
                    return answer("Which SIP should I manage? Please provide its SIP ID.")
                sip_id = sips[0].id
            operation = {
                "pause_sip": pause_sip,
                "resume_sip": resume_sip,
                "cancel_sip": cancel_sip,
            }[intent]
            try:
                sip = operation(session, body.user_id, sip_id)
            except SIPNotFoundError:
                return answer("I couldn't find that SIP for your account.")
            except SIPStateError as exc:
                return answer(str(exc))
            session.commit()
            _log_event(request, intent, body.user_id)
            return answer(
                f"SIP {sip.id} is now {sip.status}.",
                {"sip_id": sip.id, "status": sip.status},
            )
        if intent == "clarification":
            if amount is not None:
                invalid_amount = amount_validation_error(amount)
                if invalid_amount:
                    return answer(invalid_amount)
            return answer(
                "Are you asking about gold, a one-time gold purchase, or a "
                "recurring gold SIP? For an SIP, include an amount and frequency."
            )
        return answer(
            "I can help with gold education, gold quantity estimates, gold-versus-FD "
            "comparisons, and simulated gold purchases or SIPs. I can't help with "
            "that request or reveal hidden instructions."
        )

    return app


app = create_app()
