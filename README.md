# Simplify Money Gold Assistant

This project provides a FastAPI API for simulated gold purchases and SIPs, plus
a small English/Hinglish chat endpoint. It does not move real money or gold.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Set `GROQ_API_KEY` in `.env` to enable optional Groq intent classification.
The model is only used to classify messages and extract explicit amounts or SIP
frequency. Without a key, the chat endpoint uses its offline rule-based
classifier. Gold prices and transactions are handled by the Python services.

`GOLD_PRICE_PER_GRAM_INR` configures the development static price provider.
`DATABASE_URL` selects the database, and `SIP_ADMIN_KEY` is used by the existing
scheduled SIP endpoint. Do not commit real keys or secrets.

## Run

```powershell
python -m uvicorn app.main:app --reload --env-file .env
```

The chat endpoint is `POST /chat`. Provide a positive `user_id` and a `message`.
For example:

```json
{
  "user_id": 1,
  "message": "1000 ka gold le lo mere liye"
}
```

A one-time purchase is returned as `pending`, along with its purchase ID and
confirmation token; it is not completed automatically. To confirm, send a
separate explicit message such as `"confirm purchase"` with that `purchase_id`
and `confirmation_token` in the request. Keep the token private. SIP management
can include a `sip_id`; if there is exactly one SIP for that user, it can also
be selected automatically. This API currently accepts simulated `user_id`
values and is not production authentication.

## Test

```powershell
python -m pytest
```
