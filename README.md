# Simplify Money Gold Assistant

## Overview

Simplify Money is a FastAPI assignment application for simulated digital-gold
education, purchase proposals, confirmations, and SIP scheduling. It supports
English and Hinglish chat intent handling, a bounded static or cached gold
price provider, SQLite persistence, idempotent operations, and repeat-safe SIP
processing.

**No real money or gold is transferred.** Purchase and SIP confirmation records
and ledger entries are simulation state only.

## Key features

- English/Hinglish chat for gold education, quantity estimates, gold-versus-FD
  comparisons, purchases, and SIP management
- Optional Groq intent classification with an offline rule-based fallback
- Explicit pending/confirmation flow for chat purchases and SIP proposals
- One-time simulated purchases with INR 10–200,000 limits
- Daily, weekly, and monthly simulated SIP schedules
- Idempotency headers for purchase and direct SIP creation
- SQLite persistence and Docker named-volume storage
- Admin-key protection for scheduled due-SIP processing
- Structured request logging with optional `X-Request-ID`

## Architecture

- `app/main.py` — FastAPI app, request models, routes, exception handling, and
  chat orchestration
- `app/chat.py` — Groq intent classification and offline rule-based fallback
- `app/purchases.py` — purchase validation, pending purchase state, confirmation,
  and simulated ledger entries
- `app/sips.py` — SIP creation, transitions, due installments, and scheduling
- `app/gold_price.py` — static price provider and bounded in-memory cache
- `app/money.py` — Decimal-based INR and gram quantization helpers
- `app/models.py` — SQLAlchemy users, purchases, SIPs, proposals, and ledger
  models
- `app/database.py` — SQLAlchemy engine and session factory
- `tests/` — API, chat, purchase, SIP, money, model, and price-provider tests
- `Dockerfile`, `docker-compose.yml` — container configuration

The application uses Decimal values for INR and grams, SQLite through SQLAlchemy,
and owner checks based on the supplied `user_id`. This is not production
authentication.

## Windows PowerShell setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Configure `.env` before starting:

- `DATABASE_URL=sqlite:///./digital_gold.db` is the local default.
- `GOLD_PRICE_PER_GRAM_INR=6500.00` sets the development static gold price.
- `GROQ_API_KEY` optionally enables Groq intent classification.
- `GROQ_MODEL` defaults to `llama-3.1-8b-instant`.
- `SIP_ADMIN_KEY` protects `POST /sips/run-due`.

Never commit real keys or secrets. Groq, when configured, only classifies chat
intent and extracts explicit fields. If `GROQ_API_KEY` is absent or Groq
classification fails or returns invalid data, `POST /chat` uses the offline
rule-based classifier. Gold prices and simulated transactions remain in Python
services and are not executed by the model.

Start the local API:

```powershell
python -m uvicorn app.main:app --reload --env-file .env
```

Open `http://localhost:8000/redoc` for the generated ReDoc API documentation.

## Run with Docker

Copy `.env.example` to `.env` and set only local, non-sensitive values for
optional configuration.

```powershell
Copy-Item .env.example .env
docker compose -p simplifymoney_ai_assignment -f docker-compose.yml build
docker compose -p simplifymoney_ai_assignment -f docker-compose.yml up -d
Invoke-RestMethod http://localhost:8017/health
```

Docker maps host port `8017` to container port `8000`. The Compose project name
is `simplifymoney_ai_assignment`; SQLite is stored in the isolated named volume
`simplifymoney_ai_data` at `/data/digital_gold.db`.

Stop only this project while preserving its named volume:

```powershell
docker compose -p simplifymoney_ai_assignment -f docker-compose.yml stop
```

Do not remove the named volume unless database reset is intentional.

## API endpoint reference

| Method | Path | Required request data | Purpose |
|---|---|---|---|
| `GET` | `/health` | None | Service health |
| `POST` | `/chat` | `user_id`, `message`; optional `sip_id`, `sip_proposal_id`, `purchase_id`, `confirmation_token` | Chat classification and simulated workflows |
| `POST` | `/purchases/create` | `user_id`, `amount_inr`; header `Idempotency-Key` | Create a pending purchase |
| `POST` | `/purchases/{purchase_id}/confirm` | `user_id`, `confirmation_token` | Confirm one pending purchase once |
| `GET` | `/purchases/{purchase_id}` | Query `user_id` | Retrieve one owned purchase |
| `GET` | `/users/{user_id}/purchases` | Path `user_id` | List purchases for a user |
| `POST` | `/sips` | `user_id`, `amount_inr`, `frequency`, `start_date`; header `Idempotency-Key` | Create an active direct SIP |
| `GET` | `/users/{user_id}/sips` | Path `user_id` | List SIPs for a user |
| `GET` | `/sips/{sip_id}` | Query `user_id` | Retrieve one owned SIP |
| `POST` | `/sips/{sip_id}/pause` | `user_id` | Pause an owned SIP |
| `POST` | `/sips/{sip_id}/resume` | `user_id` | Resume an owned paused SIP |
| `POST` | `/sips/{sip_id}/cancel` | `user_id` | Cancel an owned SIP |
| `POST` | `/sips/run-due` | `as_of`; header `X-Admin-Key` | Run due installments |

`/chat` requires an existing simulated user record. Application startup calls
`Base.metadata.create_all(engine)`, which creates tables but does not insert a
`User` row. The `User` model has an integer primary key and no seed-data setup,
and the API has no user creation endpoint. Therefore, obtain a valid `user_id`
by creating a `User` record directly in the application's database or by using
an already-existing row from the `users` table.

For the local SQLite database, this script creates a user and prints its ID:

```powershell
python -c "import os; from dotenv import load_dotenv; load_dotenv(); from app.database import make_engine, make_session_factory, Base; from app.models import User; engine=make_engine(os.getenv('DATABASE_URL', 'sqlite:///./digital_gold.db')); Base.metadata.create_all(engine); session=make_session_factory(engine)(); user=User(); session.add(user); session.commit(); print(user.id); session.close()"
```

For the Docker Compose database, run the same operation inside the API
container:

```powershell
docker compose -p simplifymoney_ai_assignment -f docker-compose.yml exec api python -c "import os; from app.database import make_engine, make_session_factory, Base; from app.models import User; engine=make_engine(os.getenv('DATABASE_URL')); Base.metadata.create_all(engine); session=make_session_factory(engine)(); user=User(); session.add(user); session.commit(); print(user.id); session.close()"
```

Use the printed ID (or an existing ID from `users`) in the example requests.
Do not use an arbitrary `user_id`: routes that require a user return
`404 User not found` unless that integer exists in the `users` table.

## Example workflows

The following examples assume an existing `user_id` and local API at
`http://localhost:8000`.

### Chat and gold price enquiry

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/chat `
  -ContentType "application/json" `
  -Body '{"user_id":1,"message":"How much gold can I buy for 500 rupees?"}'
```

The `gold_quantity` response includes `amount_inr`, `price_per_gram_inr`, and
`grams`. The price is an indicative configured/static or cached development
value; it is not a live-market or real-purchase quote.

### One-time purchase proposal and explicit confirmation

Create a pending purchase:

```powershell
$purchase = Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/purchases/create `
  -ContentType "application/json" `
  -Headers @{ "Idempotency-Key" = "assignment-purchase-500" } `
  -Body '{"user_id":1,"amount_inr":"500.00"}'
$purchase
```

The response contains `id`, `amount_inr`, `grams`, `price_per_gram_inr`,
`status`, `created_at`, and `confirmation_token` while pending. Confirm it once:

```powershell
Invoke-RestMethod -Method Post `
  -Uri "http://localhost:8000/purchases/$($purchase.id)/confirm" `
  -ContentType "application/json" `
  -Body (@{
    user_id = 1
    confirmation_token = $purchase.confirmation_token
  } | ConvertTo-Json)
```

The chat endpoint can also propose a purchase for a valid explicit amount.
Confirmation through chat requires `purchase_id`, `confirmation_token`, and an
explicit confirmation message.

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/chat `
  -ContentType "application/json" `
  -Body '{"user_id":1,"message":"1000 ka gold le lo mere liye"}'
```

### SIP creation and confirmation

Direct SIP creation is active immediately:

```powershell
$startDate = Get-Date -Format yyyy-MM-dd
$sip = Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/sips `
  -ContentType "application/json" `
  -Headers @{ "Idempotency-Key" = "assignment-sip-500-weekly" } `
  -Body (@{
    user_id = 1
    amount_inr = "500.00"
    frequency = "weekly"
    start_date = $startDate
  } | ConvertTo-Json)
$sip
```

The chat flow instead creates a pending SIP proposal. Creation requires an
explicit amount and one of `daily`, `weekly`, or `monthly`:

```powershell
$proposal = Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/chat `
  -ContentType "application/json" `
  -Body '{"user_id":1,"message":"Create a weekly SIP for INR 500"}'
$proposal.data
```

Confirm only with the returned `sip_proposal_id`, `confirmation_token`, and an
explicit confirmation:

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/chat `
  -ContentType "application/json" `
  -Body (@{
    user_id = 1
    sip_proposal_id = $proposal.data.sip_proposal_id
    confirmation_token = $proposal.data.confirmation_token
    message = "confirm"
  } | ConvertTo-Json)
```

### SIP listing, pause, resume and cancellation

```powershell
Invoke-RestMethod -Uri http://localhost:8000/users/1/sips

Invoke-RestMethod -Method Post `
  -Uri "http://localhost:8000/sips/$($sip.id)/pause" `
  -ContentType "application/json" `
  -Body '{"user_id":1}'

Invoke-RestMethod -Method Post `
  -Uri "http://localhost:8000/sips/$($sip.id)/resume" `
  -ContentType "application/json" `
  -Body '{"user_id":1}'

Invoke-RestMethod -Method Post `
  -Uri "http://localhost:8000/sips/$($sip.id)/cancel" `
  -ContentType "application/json" `
  -Body '{"user_id":1}'
```

Each transition uses `user_id` to verify SIP ownership. Cancelling is terminal
for the current model.

### Run due SIP installments

Set `SIP_ADMIN_KEY` locally or in `.env`, then send the matching
`X-Admin-Key` header:

```powershell
$asOf = Get-Date -Format yyyy-MM-dd
Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/sips/run-due `
  -ContentType "application/json" `
  -Headers @{ "X-Admin-Key" = $env:SIP_ADMIN_KEY } `
  -Body (@{ as_of = $asOf } | ConvertTo-Json)
```

The endpoint returns an array of installment responses. It returns
`401 Admin authorization required` when `SIP_ADMIN_KEY` is unset or empty, when
the `X-Admin-Key` header is missing, or when the header does not exactly match
the configured key.

## Testing

```powershell
python -m pytest
```

For focused suites:

```powershell
python -m pytest tests/test_chat.py
python -m pytest tests/test_api.py
python -m pytest tests/test_purchases.py
python -m pytest tests/test_sips.py
python -m pytest tests/test_gold_price.py
```

## Security and limitations

- No real payments, bank accounts, gold custody, or market settlement are
  implemented.
- `user_id` values are simulated identity values, not production authentication.
  Ownership checks limit resources for the supplied user ID only.
- SIP due processing requires a non-empty `SIP_ADMIN_KEY` and an exact matching
  `X-Admin-Key` header; either missing or mismatched authorization returns 401.
- Confirmation tokens are returned once by the API and should be treated as
  sensitive data.
- Groq is optional and is limited to intent classification and explicit field
  extraction. It cannot execute a purchase or price a transaction.
- The Docker static gold price defaults to `6500.00` and is configuration data,
  not a guarantee or live market quote.
- SQLite, in-memory cache fallback, and the scheduled endpoint are suitable for
  local assignment demonstration, not production financial operations.
- Production use would require real authentication and authorization, audited
  custody and ledger systems, live-quote controls, regulatory review, secrets
  management, monitoring, and reconciliations.

## Assignment Evidence

- [Task 0 Feedback Report](docs/TASK_0_FEEDBACK.md)
- [Kuber.AI Teardown](docs/KUBER_AI_TEARDOWN.md)
- [Decision Log](docs/DECISION_LOG.md)
- [AI Disclosure](docs/AI_DISCLOSURE.md)
