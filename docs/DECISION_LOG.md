# Technical Decision Log

## 1. Use Decimal for monetary values and gold quantities

**Decision**

Represent INR amounts and gold quantities as `Decimal` values in application code, with explicit quantization rules. Store INR in integer paise and gold grams in integer units of 0.0001 gram through SQLAlchemy custom types.

**Context/problem**

The purchase and SIP flows calculate prices and quantities, so binary floating-point arithmetic could produce rounding errors or inconsistent database values. Financial values must also have predictable rounding behavior.

**Why this approach was chosen**

The implementation in `app/money.py` rejects floats and booleans, rejects non-finite values, and quantizes INR to two decimal places using `ROUND_HALF_UP`. INR is converted to paise for storage and converted back to `Decimal` at read time. SQLite integer columns therefore remain the physical storage format while API and service code work with decimal values.

**Alternatives considered**

- Python `float` values: rejected because they can introduce binary floating-point approximations.
- Storing ordinary SQLite `NUMERIC` or `REAL` values: avoided because SQLite numeric values can pass through floating-point representations.
- Using a floating-point-only third-party money library: not present in the project; the selected implementation has no additional runtime dependency beyond SQLAlchemy.

**Trade-offs**

- Exact decimal and integer-unit storage is clearer and avoids common rounding bugs.
- The application must consistently apply type conversion and rounding at boundaries.
- `Decimal` values are useful for current precision requirements, but the implementation does not provide a general arbitrary-currency or arbitrary-precision financial system.

Relevant implementation evidence: `app/money.py`, `app/models.py`, `tests/test_money.py`, and `tests/test_models.py`.

## 2. Use four-decimal-place gold quantity precision with conservative rounding

**Decision**

Quantize gold quantities to 0.0001 gram and always round down using `ROUND_DOWN`.

**Context/problem**

A purchase amount divided by the gold price can yield more digits than the application can reliably represent or store. Granting the user the full mathematically calculated quantity could imply more gold than the submitted INR amount supports.

**Why this approach was chosen**

`quantize_grams()` returns four-decimal-place gram values and rounds toward zero (`ROUND_DOWN`). Gram values are stored as integer units of 0.0001 gram, and purchase creation rejects quantities that round to zero. This keeps calculations deterministic and prevents upward rounding at the configured precision.

**Alternatives considered**

- Floating-point calculation of grams: rejected for the same precision and consistency reasons as floating-point money.
- `ROUND_HALF_UP` for grams: not used because the implementation specifically chooses downward rounding.
- Greater precision or dynamic precision: not implemented; the project establishes a fixed four-decimal-place quantity.

**Trade-offs**

- Quantities are conservative and reproducible.
- Small purchases may round to zero and be rejected.
- At a higher or lower gold price, the fixed precision can affect the displayed and stored quantity.
- Rounding down creates a small possible understatement compared with an exact division.

Relevant implementation evidence: `app/money.py`, `app/purchases.py`, `tests/test_money.py`, and `tests/test_purchases.py`.

## 3. Keep business actions deterministic and use the LLM only for intent classification

**Decision**

Use deterministic Python service functions for validation, purchase creation, confirmation, SIP lifecycle changes, and scheduling. Use Groq only as an optional classifier and field extractor for chat messages, with an offline rule-based fallback.

**Context/problem**

Chat input is unstructured, but financial state transitions must remain predictable and auditable. Allowing a language model to directly perform transactions would make behavior harder to validate and could produce unsupported actions.

**Why this approach was chosen**

`app/chat.py` constrains the model to a fixed JSON structure and an allowed set of intents. The model cannot execute actions directly. The API then routes the classified intent through existing service functions. The Groq request is optional; if no API key is configured or the request fails, `_rule_classify()` applies deterministic local rules. The system prompt also directs the model not to calculate or execute transactions.

**Alternatives considered**

- Direct LLM tool calls that mutate purchases or SIPs: not used because state changes should be controlled by typed service functions and database transactions.
- LLM-only chat behavior: not used because it would not provide reliable fallback and deterministic validation.
- No LLM integration: possible and supported by the rule-based fallback, but Groq improves English/Hinglish intent recognition when configured.

**Trade-offs**

- Deterministic services make validation and tests repeatable.
- Groq introduces network latency and a 5-second timeout.
- The model can fail or misclassify input, but its output is restricted and classification failures fall back to local rules.
- Pattern-based fallback is intentionally limited and may misclassify ambiguous or complex text.

Relevant implementation evidence: `app/chat.py`, `app/main.py`, `app/purchases.py`, `app/sips.py`, `tests/test_chat.py`, and `.env.example`.

## 4. Require explicit confirmation for purchases and chat-created SIP proposals

**Decision**

Separate proposal or pending creation from final confirmation. Purchases require a random confirmation token and an explicit confirmation request. Chat-created SIPs first create a `SIPProposal` and then require both a confirmation token and explicit confirmation text before creating the SIP.

**Context/problem**

Natural-language or API purchase requests could otherwise be interpreted as an automatic action. The implementation also needs to protect against replay, incorrect ownership, and accidental completion.

**Why this approach was chosen**

The purchase service generates a secure URL-safe token, stores only its SHA-256 hash, and performs a conditional pending-status update before adding a ledger entry. The chat and REST endpoints require the matching purchase ID and token. SIP proposals follow a similar pattern: the token hash is persisted, the proposal status is atomically changed to `confirmed`, and replay is rejected.

**Alternatives considered**

- Completing a purchase in the create request: not used by the implementation.
- Using the raw confirmation token as persistent state: avoided; only a SHA-256 hash is stored.
- Confirmation based solely on intent text: avoided. The chat flow additionally requires IDs and matching tokens.

**Trade-offs**

- The two-step flow makes both purchases and chat SIP creation safer and easier to inspect.
- Users must retain and submit confirmation tokens.
- The current implementation is simulated: confirmation does not move real money or gold.
- Token handling is in-memory/API payload based and does not establish a production authentication or notification system.

Relevant implementation evidence: `app/purchases.py`, `app/models.py`, `app/main.py`, `tests/test_purchases.py`, `tests/test_chat.py`, and `tests/test_api.py`.

## 5. Use database-enforced and service-level idempotency

**Decision**

Use per-user idempotency keys for purchases and SIPs, plus a short-window duplicate-purchase check. Protect SIP installments with a `(sip_id, due_date)` uniqueness constraint and use nested transactions and savepoints for recovery.

**Context/problem**

Retries, concurrent requests, repeated chat confirmations, and repeated scheduler execution can otherwise create duplicate financial records or repeatedly execute the same installment.

**Why this approach was chosen**

Purchase and SIP models include unique constraints on `(user_id, idempotency_key)`. Service functions check existing records and reject conflicting details. Purchases also reject matching pending or recently completed purchases with different keys during a configurable 10-second default window. SIP processing creates one installment row per SIP and due date and handles integrity races. Purchase confirmation atomically transitions the purchase to `completed` and then inserts exactly one ledger entry.

**Alternatives considered**

- Relying only on application checks: insufficient because concurrent requests can race.
- Relying only on database constraints: constraints protect uniqueness but do not consistently return the original object or distinguish conflicting requests.
- Distributing idempotency through an external cache: not implemented; SQLite and SQLAlchemy transactions provide the existing local mechanism.

**Trade-offs**

- Idempotency is robust for the supported local database and concurrent SQLAlchemy transactions.
- The purchase duplicate window is a design-time heuristic, not a complete financial deduplication policy.
- Retry semantics are record-specific and require callers to supply the same key.
- Cross-process behavior depends on the database transaction semantics of the configured SQLite or SQLAlchemy database.

Relevant implementation evidence: `app/models.py`, `app/purchases.py`, `app/sips.py`, `tests/test_purchases.py`, `tests/test_sips.py`, and `tests/test_models.py`.

## 6. Implement SIP schedules as database records advanced by an explicit runner

**Decision**

Represent SIP schedules and individual installments in SQLite and process due SIPs through `run_due_sips()` invoked by an admin-protected API endpoint.

**Context/problem**

Recurring gold investments require persistent state, future due dates, pause/resume/cancel behavior, and repeat-safe processing. The project does not include a separate external scheduler.

**Why this approach was chosen**

`SIP` stores `next_due_date`, amount, frequency, and status. The runner selects active schedules whose due date is on or before an explicitly supplied `as_of` date, processes at most one installment per active SIP per run, and advances the next due date. Daily schedules advance one day, weekly schedules advance seven days, and monthly schedules preserve the intended start day while clamping for shorter months. The endpoint requires `SIP_ADMIN_KEY` and marks unavailable-price installments as failed.

**Alternatives considered**

- A background worker or cron service: not implemented.
- Automatic scheduling inside a background thread or application lifespan: not used.
- Processing every missed installment in a single call: deliberately avoided; the implementation processes at most one due installment per SIP.

**Trade-offs**

- A database-backed runner is explicit and testable.
- Operations require an external invocation of `POST /sips/run-due`; the repository does not include automatic wall-clock scheduling.
- Missed runs do not automatically create all backlogged installments in one call.
- The runner advances schedules even when an installment fails, as evidenced by failed-installment handling.

Relevant implementation evidence: `app/sips.py`, `app/models.py`, `app/main.py`, `tests/test_sips.py`, and `tests/test_api.py`.

## 7. Use SQLite and SQLAlchemy for a small, persistent relational implementation

**Decision**

Use SQLAlchemy 2.x declarative models and SQLite as the default persistence engine, with configurable `DATABASE_URL` support.

**Context/problem**

The application requires users, purchases, ledger entries, SIPs, proposals, and installments with relationships and integrity constraints. A lightweight persistent database is appropriate for the assignment and Docker setup.

**Why this approach was chosen**

`make_engine()` creates a SQLAlchemy engine and enables `check_same_thread=False` for SQLite. `make_session_factory()` supplies request-scoped sessions. The application creates missing tables on startup. The models use foreign keys, unique constraints, and check constraints to supplement service-level validation.

**Alternatives considered**

- In-memory dictionaries or process-local state: rejected because purchases and SIPs must survive application restarts.
- A separate database server: not used in the project dependencies or Compose setup.
- A schema migration framework such as Alembic: not included; startup uses `Base.metadata.create_all`.

**Trade-offs**

- SQLite is simple to run locally and inside Docker.
- The named Docker volume provides persistence across container recreation.
- `create_all` does not perform migrations for already-deployed schema changes.
- SQLite is suitable for this assignment but may require a different database and deployment design for high-concurrency production use.

Relevant implementation evidence: `app/database.py`, `app/models.py`, `app/main.py`, `docker-compose.yml`, and `pyproject.toml`.

## 8. Abstract gold pricing behind a provider interface with a bounded cache

**Decision**

Use a `GoldPriceProvider` interface, a static development implementation, and a `CachedGoldPriceProvider` wrapper with timeout and maximum-age settings.

**Context/problem**

Transactions need a finite, positive INR-per-gram quote, while provider failures should not create purchase records or silently use an indefinitely stale quote.

**Why this approach was chosen**

The static provider reads a configured `GOLD_PRICE_PER_GRAM_INR` value. The cache validates the quote, enforces a positive timeout and cache age, serializes refreshes with a lock, and falls back to a sufficiently fresh cached price when the provider raises an exception. It raises `PriceUnavailableError` when no valid fresh quote exists. The provider interface requires network implementations to pass the timeout to their HTTP client.

**Alternatives considered**

- A hard-coded price with no provider abstraction: not used because the application defines the provider interface and cache separately.
- A live network provider implementation: no concrete HTTP provider is implemented in this codebase. The static provider is the only implementation.
- Unlimited cache fallback or stale fallback: avoided; cache fallback is bounded by `max_age_seconds`.

**Trade-offs**

- The abstraction and cache make provider behavior testable and isolate provider failures.
- Docker and local development use a configurable static price, not a real market-data feed.
- The cache behavior is process-local and is not shared across multiple application instances.
- A provider must implement timeout handling itself; merely accepting a timeout parameter is not enough.

Relevant implementation evidence: `app/gold_price.py`, `app/main.py`, `app/purchases.py`, `app/sips.py`, `tests/test_gold_price.py`, and `docker-compose.yml`.

## 9. Keep user and administrator authorization limitations explicit

**Decision**

Implement ownership checks against supplied `user_id` values and require a separate `SIP_ADMIN_KEY` header for due-SIP processing, while explicitly not presenting supplied user IDs as production authentication.

**Context/problem**

The application needs to prevent operations on other users' purchases or SIPs and to protect the scheduled processing endpoint, but the assignment does not include an identity provider.

**Why this approach was chosen**

Purchase and SIP queries include ownership conditions, and lifecycle and confirmation services accept a user ID and validate ownership. The due-SIP endpoint uses constant-time comparison for a configured admin key. FastAPI application descriptions and chat responses clearly state that `user_id` values are simulated and are not production authentication.

**Alternatives considered**

- Full authentication, authorization, password, or session support: not implemented.
- Unprotected SIP scheduler processing: avoided; the existing endpoint requires a configured key.
- Trusting a user ID by itself as authenticated identity: explicitly rejected as a production control.

**Trade-offs**

- Ownership checks provide isolation within the simulated API.
- Anyone who knows or can supply a target user ID is not prevented from acting as that identity.
- The SIP admin key is a simple shared secret, not a role-based access system.
- Confirmation tokens and logs are handled carefully, but they do not replace authentication or authorization infrastructure.

Relevant implementation evidence: `app/main.py`, `app/purchases.py`, `app/sips.py`, `README.md`, `tests/test_api.py`, and `tests/test_chat.py`.

## 10. Use focused pytest coverage and Docker isolation for the internship deliverable

**Decision**

Use pytest plus FastAPI test clients and in-memory or temporary-file SQLite databases for service, model, API, chat, price, purchase, and SIP tests. Package the API in a non-root Docker container with a named persistent database volume and isolated network.

**Context/problem**

The implementation spans numerical utilities, database constraints, transaction behavior, HTTP validation, chat classification, and scheduling. Docker should demonstrate a consistent runnable environment and avoid using developer host files.

**Why this approach was chosen**

`pyproject.toml` defines pytest discovery and the FastAPI/SQLAlchemy dependencies. Tests cover rounding, constraints, idempotency, ownership, confirmation replay, failed ledger/purchase behavior, SIP recurrence, provider failures, API status codes, and log-safety. The Dockerfile uses Python 3.12 slim, creates a non-root system user, installs the project, and starts Uvicorn. Compose uses port `8017`, a named SQLite volume under `/data`, environment variables, a health check, and a dedicated network.

**Alternatives considered**

- Manual testing only: would not provide repeatable regression coverage.
- Sharing the project database path on the host in Docker: avoided in favor of the named volume for assignment isolation.
- Running the container as root: avoided in the Dockerfile.
- Adding end-to-end real-market or real-payment integrations: not implemented; tests and runtime behavior remain simulated.

**Trade-offs**

- Focused tests make key correctness properties reproducible.
- The suite uses SQLite, static prices, and test overrides rather than external services.
- Docker volume persistence preserves data between container recreations but must be managed explicitly.
- The Docker health check verifies only that `/health` is reachable; it does not validate provider availability or all business workflows.

Relevant implementation evidence: `pyproject.toml`, `tests/`, `Dockerfile`, `docker-compose.yml`, `.dockerignore`, and `README.md`.
