import json
import logging
import hashlib
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.database import make_session_factory
from app.gold_price import (
    CachedGoldPriceProvider,
    GoldPriceProvider,
    StaticGoldPriceProvider,
)
from app.main import create_app
from app.models import LedgerEntry, Purchase, SIP, SIPInstallment, User


class UnavailableGoldPriceProvider(GoldPriceProvider):
    def get_price_per_gram(self, timeout_seconds):
        raise TimeoutError("provider unavailable")


@pytest.fixture
def api(tmp_path):
    database_path = (tmp_path / "api.sqlite").as_posix()
    app = create_app(
        f"sqlite:///{database_path}",
        CachedGoldPriceProvider(StaticGoldPriceProvider(Decimal("6500.00"))),
    )
    factory = make_session_factory(app.state.engine)
    with TestClient(app) as client:
        with factory() as session:
            user = User()
            other_user = User()
            session.add_all([user, other_user])
            session.commit()
            user_id, other_user_id = user.id, other_user.id
        yield client, app, factory, user_id, other_user_id
    app.state.engine.dispose()


def test_health_returns_ok_and_request_id(api):
    client, _, _, _, _ = api

    response = client.get("/health", headers={"X-Request-ID": "test-request"})

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"] == "test-request"


def test_purchase_create_confirm_and_safe_responses(api):
    client, _, factory, user_id, _ = api
    headers = {"Idempotency-Key": "purchase-once"}
    created = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers=headers,
    )

    assert created.status_code == 201
    purchase_data = created.json()
    assert purchase_data["status"] == "pending"
    assert purchase_data["confirmation_token"]
    assert "confirmation_token_hash" not in purchase_data

    confirmed = client.post(
        f"/purchases/{purchase_data['id']}/confirm",
        json={
            "user_id": user_id,
            "confirmation_token": purchase_data["confirmation_token"],
        },
    )

    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "completed"
    assert "confirmation_token" not in confirmed.json()
    details = client.get(
        f"/purchases/{purchase_data['id']}", params={"user_id": user_id}
    )
    assert details.status_code == 200
    assert "confirmation_token_hash" not in details.json()
    with factory() as session:
        assert session.scalar(select(func.count(LedgerEntry.id))) == 1


def test_purchase_created_response_schema_and_database_token_handling(api):
    client, app, factory, user_id, _ = api

    openapi = app.openapi()
    response_schema = openapi["components"]["schemas"]["PurchaseCreatedResponse"]
    assert "confirmation_token" in response_schema["properties"]
    assert "confirmation_token_hash" not in response_schema["properties"]

    created = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers={"Idempotency-Key": "raw-token-regression"},
    )

    assert created.status_code == 201
    purchase_data = created.json()
    raw_token = purchase_data["confirmation_token"]
    assert raw_token
    assert "confirmation_token_hash" not in purchase_data

    with factory() as session:
        purchase = session.scalar(
            select(Purchase).where(Purchase.id == purchase_data["id"])
        )
        assert purchase.confirmation_token_hash == hashlib.sha256(
            raw_token.encode("utf-8")
        ).hexdigest()
        assert purchase.confirmation_token_hash != raw_token


def test_purchase_logs_are_json_with_request_context_but_no_token(api, caplog):
    client, _, _, user_id, _ = api
    caplog.set_level(logging.INFO, logger="app.api")

    response = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers={
            "Idempotency-Key": "logged-purchase",
            "X-Request-ID": "safe-log-test",
        },
    )
    token = response.json()["confirmation_token"]
    entries = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.api"
    ]

    assert response.status_code == 201
    assert any(
        entry["event"] == "purchase_created"
        and entry["request_id"] == "safe-log-test"
        and entry["user_id"] == user_id
        for entry in entries
    )
    assert any(
        entry["event"] == "request_completed" and entry["user_id"] == user_id
        for entry in entries
    )
    assert all(token not in record.getMessage() for record in caplog.records)


def test_purchase_requires_idempotency_and_retries_without_new_token(api):
    client, _, factory, user_id, _ = api
    body = {"user_id": user_id, "amount_inr": "500.00"}

    assert client.post("/purchases/create", json=body).status_code == 400
    first = client.post(
        "/purchases/create", json=body, headers={"Idempotency-Key": "same"}
    )
    retry = client.post(
        "/purchases/create", json=body, headers={"Idempotency-Key": "same"}
    )

    assert first.status_code == 201
    assert retry.status_code == 200
    assert first.json()["id"] == retry.json()["id"]
    assert first.json()["confirmation_token"]
    assert retry.json()["confirmation_token"] is None
    with factory() as session:
        assert session.scalar(select(func.count(Purchase.id))) == 1


def test_purchase_rejects_conflicting_idempotency_and_invalid_amount(api):
    client, _, _, user_id, _ = api
    headers = {"Idempotency-Key": "conflict"}
    assert client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "9.99"},
        headers=headers,
    ).status_code == 400
    assert client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers=headers,
    ).status_code == 201

    conflict = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "501.00"},
        headers=headers,
    )

    assert conflict.status_code == 409
    assert "confirmation_token" not in conflict.text


def test_purchase_confirmation_and_reads_enforce_ownership(api):
    client, _, _, user_id, other_user_id = api
    created = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers={"Idempotency-Key": "owner-only"},
    ).json()

    assert client.get(
        f"/purchases/{created['id']}", params={"user_id": other_user_id}
    ).status_code == 404
    denied = client.post(
        f"/purchases/{created['id']}/confirm",
        json={
            "user_id": other_user_id,
            "confirmation_token": created["confirmation_token"],
        },
    )

    assert denied.status_code == 404
    assert client.get(f"/users/{other_user_id}/purchases").json() == []
    assert client.post(
        f"/purchases/{created['id']}/confirm",
        json={"user_id": user_id, "confirmation_token": "wrong-token"},
    ).status_code == 409


def test_sip_creation_idempotency_and_lifecycle(api):
    client, _, factory, user_id, _ = api
    body = {
        "user_id": user_id,
        "amount_inr": "500.00",
        "frequency": "daily",
        "start_date": date.today().isoformat(),
    }
    headers = {"Idempotency-Key": "sip-once"}

    created = client.post("/sips", json=body, headers=headers)
    duplicate = client.post("/sips", json=body, headers=headers)
    assert created.status_code == 201
    assert duplicate.status_code == 200
    assert created.json()["id"] == duplicate.json()["id"]
    sip_id = created.json()["id"]
    assert client.get(f"/users/{user_id}/sips").json()[0]["id"] == sip_id
    assert client.get(f"/sips/{sip_id}", params={"user_id": user_id}).status_code == 200

    paused = client.post(f"/sips/{sip_id}/pause", json={"user_id": user_id})
    resumed = client.post(f"/sips/{sip_id}/resume", json={"user_id": user_id})
    cancelled = client.post(f"/sips/{sip_id}/cancel", json={"user_id": user_id})
    assert paused.json()["status"] == "paused"
    assert resumed.json()["status"] == "active"
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(
        f"/sips/{sip_id}/resume", json={"user_id": user_id}
    ).status_code == 409
    with factory() as session:
        assert session.scalar(select(func.count(SIP.id))) == 1


def test_sip_ownership_invalid_amount_and_idempotency_conflict(api):
    client, _, _, user_id, other_user_id = api
    body = {
        "user_id": user_id,
        "amount_inr": "500.00",
        "frequency": "weekly",
        "start_date": date.today().isoformat(),
    }
    headers = {"Idempotency-Key": "sip-owner"}
    assert client.post(
        "/sips",
        json={**body, "amount_inr": "0"},
        headers={"Idempotency-Key": "invalid"},
    ).status_code == 400
    created = client.post("/sips", json=body, headers=headers).json()
    assert client.get(
        f"/sips/{created['id']}", params={"user_id": other_user_id}
    ).status_code == 404
    assert client.post(
        f"/sips/{created['id']}/pause", json={"user_id": other_user_id}
    ).status_code == 404
    conflict = client.post(
        "/sips",
        json={**body, "amount_inr": "501.00"},
        headers=headers,
    )
    assert conflict.status_code == 409


def test_sip_rejects_invalid_frequency_and_unknown_user(api):
    client, _, factory, user_id, _ = api
    body = {
        "user_id": user_id,
        "amount_inr": "500.00",
        "frequency": "hourly",
        "start_date": date.today().isoformat(),
    }

    invalid_frequency = client.post(
        "/sips", json=body, headers={"Idempotency-Key": "invalid-frequency"}
    )
    unknown_user = client.post(
        "/sips",
        json={**body, "user_id": user_id + 1000, "frequency": "daily"},
        headers={"Idempotency-Key": "unknown-user"},
    )

    assert invalid_frequency.status_code == 400
    assert unknown_user.status_code == 404
    with factory() as session:
        assert session.scalar(select(func.count(SIP.id))) == 0


def test_run_due_sips_rejects_missing_or_incorrect_admin_key(api, monkeypatch):
    client, _, factory, user_id, _ = api
    monkeypatch.setenv("SIP_ADMIN_KEY", "expected-admin-key")
    today = date.today()
    created = client.post(
        "/sips",
        json={
            "user_id": user_id,
            "amount_inr": "500.00",
            "frequency": "daily",
            "start_date": today.isoformat(),
        },
        headers={"Idempotency-Key": "unauthorized-due-sip"},
    )
    assert created.status_code == 201

    unauthorized = client.post(
        "/sips/run-due", json={"as_of": today.isoformat()}
    )
    incorrect_key = client.post(
        "/sips/run-due",
        json={"as_of": today.isoformat()},
        headers={"X-Admin-Key": "wrong-admin-key"},
    )

    assert unauthorized.status_code == 401
    assert incorrect_key.status_code == 401
    with factory() as session:
        assert session.scalar(select(func.count(SIPInstallment.id))) == 0
        assert session.scalar(select(func.count(LedgerEntry.id))) == 0
        sip = session.get(SIP, created.json()["id"])
        assert sip.next_due_date == today


def test_run_due_sips_requires_explicit_date_and_processes_simulated_installment(
    api, monkeypatch
):
    client, _, factory, user_id, _ = api
    monkeypatch.setenv("SIP_ADMIN_KEY", "valid-admin-key")
    today = date.today()
    created = client.post(
        "/sips",
        json={
            "user_id": user_id,
            "amount_inr": "500.00",
            "frequency": "daily",
            "start_date": today.isoformat(),
        },
        headers={"Idempotency-Key": "due-sip"},
    )
    assert created.status_code == 201

    headers = {"X-Admin-Key": "valid-admin-key"}
    missing_as_of = client.post("/sips/run-due", json={}, headers=headers)
    processed = client.post(
        "/sips/run-due", json={"as_of": today.isoformat()}, headers=headers
    )

    assert missing_as_of.status_code == 400
    assert processed.status_code == 200
    assert len(processed.json()) == 1
    assert processed.json()[0]["status"] == "completed"
    with factory() as session:
        assert session.scalar(select(func.count(SIPInstallment.id))) == 1
        assert session.scalar(select(func.count(LedgerEntry.id))) == 1


def test_sensitive_values_never_appear_in_logs(api, caplog, monkeypatch):
    client, _, factory, user_id, _ = api
    admin_key = "private-admin-key"
    monkeypatch.setenv("SIP_ADMIN_KEY", admin_key)
    caplog.set_level(logging.INFO, logger="app.api")

    purchase = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers={
            "Idempotency-Key": "sensitive-log-check",
            "X-Request-ID": "sensitive-purchase",
        },
    )
    token = purchase.json()["confirmation_token"]
    with factory() as session:
        token_hash = session.scalar(
            select(Purchase.confirmation_token_hash).where(
                Purchase.id == purchase.json()["id"]
            )
        )

    today = date.today()
    sip = client.post(
        "/sips",
        json={
            "user_id": user_id,
            "amount_inr": "500.00",
            "frequency": "daily",
            "start_date": today.isoformat(),
        },
        headers={"Idempotency-Key": "sensitive-log-sip"},
    )
    due = client.post(
        "/sips/run-due",
        json={"as_of": today.isoformat()},
        headers={"X-Admin-Key": admin_key, "X-Request-ID": "sensitive-run-due"},
    )
    records = [record for record in caplog.records if record.name == "app.api"]
    entries = [json.loads(record.getMessage()) for record in records]
    log_text = "\n".join(record.getMessage() for record in records)

    assert purchase.status_code == 201
    assert sip.status_code == 201
    assert due.status_code == 200
    assert token and token_hash
    assert token not in log_text
    assert token_hash not in log_text
    assert admin_key not in log_text
    assert all("request_id" in entry and entry["request_id"] for entry in entries)


def test_gold_price_unavailable_returns_503_without_creating_purchase(api):
    client, app, factory, user_id, _ = api
    app.state.price_provider = CachedGoldPriceProvider(UnavailableGoldPriceProvider())

    response = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "500.00"},
        headers={"Idempotency-Key": "unavailable"},
    )

    assert response.status_code == 503
    assert "Traceback" not in response.text
    with factory() as session:
        assert session.scalar(select(func.count(Purchase.id))) == 0


def test_invalid_json_and_unknown_routes_do_not_expose_internal_details(api):
    client, _, _, user_id, _ = api

    invalid = client.post(
        "/purchases/create",
        json={"user_id": user_id, "amount_inr": "not-money"},
        headers={"Idempotency-Key": "invalid-json"},
    )

    assert invalid.status_code == 400
    assert invalid.json() == {"detail": "Invalid request data"}
    assert client.get("/purchases/999", params={"user_id": user_id}).status_code == 404
