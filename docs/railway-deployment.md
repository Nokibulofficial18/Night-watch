# Night Watch — Railway Production Deployment Guide

This document provides the verified production configuration and step-by-step runbook for deploying **Night Watch** on **Railway** from its connected GitHub repository for the **RUET CSE FEST 2K27 BYTE CITY AI Hackathon** (including the mandatory **48-hour post-deadline evaluation window**).

---

## 1. Verified Application Entry Point

- **ASGI Entry Point**: `app.main:app`
- **Source File**: `app/main.py` (`app = create_app()` at module level)
- **Exposed Challenge Endpoints** (`app/api/routes.py`):
  - `GET /health` -> HTTP `200` `{"status": "ok"}`
  - `POST /decide` -> Raw UTF-8 JSON event ingestion (`SESSION_START`, `RULES_UPDATE`, all 13 telemetry/money/verdict event types, and strict `400` / `409` / `422` error contracts)
- **Debug Route Lockdown**: `/docs`, `/redoc`, and `/openapi.json` are explicitly disabled (`None`) in production.

---

## 2. Exact Railway Start Command

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

This command is pre-configured in `railway.toml` under `[deploy].startCommand`. Railway executes `startCommand` inside a POSIX shell, automatically expanding `$PORT` to the container port assigned by Railway's runtime.

---

## 3. Build Configuration

Railway builds the repository directly from root configuration files with zero custom build scripts or destructive startup steps:

| File | Role During Railway Build & Deploy |
| :--- | :--- |
| `railway.toml` | Declares `startCommand`, `healthcheckPath = "/health"`, `healthcheckTimeout = 90`, `numReplicas = 1`, and `ON_FAILURE` restart policy. |
| `.python-version` | Pins the Railway builder (Railpack / Nixpacks) to Python `3.12`. |
| `requirements.txt` | Installs **only** the 3 production runtime dependencies (`fastapi>=0.115.0`, `pydantic>=2.7.0`, `uvicorn>=0.30.0`). |
| `requirements-dev.txt` | Keeps local test dependencies (`pytest`, `httpx`, `anyio`) separate so Railway does not install development-only packages in production. |

No custom build command is required; leave **Custom Build Command** empty in the Railway dashboard so the default Python builder runs `pip install -r requirements.txt` cleanly.

---

## 4. Python Version

- **Configured Railway Runtime**: **Python `3.12`** (pinned in `.python-version`).
- **Compatibility**: `pyproject.toml` requires `>=3.11`. All 47 Python modules across `app/` and `tests/` are verified AST-compatible with Python `3.12` and pass the entire 380-test suite on Python `3.14.2`.
- **Why `3.12` on Railway**: Python `3.12` is natively cached across both Railway Railpack and Nixpacks builders with prebuilt Linux `manylinux` binary wheels for `pydantic-core` and `uvicorn`, ensuring fast, deterministic builds without Rust compilation overhead.

---

## 5. Required Environment Variables

**No custom environment variables, secrets, database URLs, or external LLM/API keys are required.**

- The natural-language rule compiler (`app/rules/`) is 100% deterministic in pure Python and never calls OpenAI, Gemini, or any external network service at runtime.
- Never commit a `.env` file (excluded via `.gitignore`).

| Variable | Required? | Default | Notes |
| :--- | :--- | :--- | :--- |
| `PORT` | Injected by Railway | *(Auto-set by Railway)* | **Do not manually hardcode `PORT` in Railway Variables** unless matching a custom target port; let Railway inject `$PORT` automatically. |
| `LOG_LEVEL` | Optional | `INFO` | Controls `night_watch` stdout log verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Keep at `INFO` in production. |

---

## 6. Healthcheck Configuration

Configured automatically via `railway.toml` (and verifiable in **Service -> Settings -> Deploy -> Healthcheck**):

- **Healthcheck Path**: `/health`
- **Expected Response**: HTTP `200 OK` with body `{"status":"ok"}`
- **Healthcheck Timeout**: `90` seconds (`healthcheckTimeout = 90`, matching the 90-second startup allowance in Problem Statement §5)

Railway waits for `GET /health` to return `200` on `$PORT` before routing live HTTPS traffic to the deployment.

---

## 7. Networking Instructions

- **Host Binding**: Uvicorn **must** bind to `--host 0.0.0.0` (all container interfaces), never `127.0.0.1` or `localhost`. Binding to `127.0.0.1` inside a Railway container causes healthchecks and public proxy requests to fail with `502 Bad Gateway`.
- **Port Binding**: Uvicorn **must** bind to `--port $PORT` so it listens on the exact dynamic TCP port Railway routes external HTTPS traffic to.
- **Request Timeouts**: Railway's public HTTPS proxy easily accommodates the hackathon grader's strict **8-second per-request timeout** (Night Watch processes typical events in `< 2 ms` and resolves worst-case multi-slot out-of-order network gaps in `1500 ms`).

---

## 8. One-Replica and One-Worker Requirements (Critical)

Night Watch maintains all active session state (`InMemorySessionStore`), `SessionSequencer` out-of-order buffers and `asyncio.Future` duplicate coalescers, `IdempotencyStore` canonical SHA-256 fingerprints, `SessionHistory` entity indexes, and `SessionLedger` integer account balances **in memory inside a single Python process**.

You **must** enforce all three of the following constraints on Railway:

1. **Exactly One Uvicorn Worker**: `--workers 1` in the start command (never `--workers 2+`, and never multi-worker Gunicorn). Multiple workers spawn separate OS processes with separate RAM; a `TRANSFER` hitting Worker B after `SESSION_START` hit Worker A would fail with `400 {"error": "UNKNOWN_SESSION"}`.
2. **Exactly One Railway Replica**: `numReplicas = 1` in `railway.toml` and **Replicas = `1`** in **Service -> Settings -> Deploy**. Never enable multi-replica horizontal scaling or multi-region replicas.
3. **Disable Serverless / App Sleeping**: In **Service -> Settings -> Deploy**, verify **Serverless (Enable App Sleeping)** is **OFF / Disabled**. If App Sleeping is enabled, Railway stops the container after idle periods and **erases all in-memory sessions** if the evaluator pauses between grading waves.

---

## 9. How to Generate a Public Railway Domain

1. Open your project in the **Railway Dashboard** and click your **Night Watch** service.
2. Go to the **Settings** tab -> scroll to **Networking** -> **Public Networking**.
3. Click **Generate Domain** (creates an HTTPS URL such as `https://night-watch-production.up.railway.app`).
4. If Railway prompts for a target port, either leave it auto-detected or verify it matches the port Railway injects (do not set an arbitrary mismatched static port).
5. **Submission URL Format**: Copy the base HTTPS URL **without** a trailing slash and **without** `/decide` or `/health` appended (for example: `https://night-watch-production.up.railway.app`). The grader appends `/health` and `/decide` automatically.

---

## 10. How to Test `/health` and `/decide`

Replace `https://<YOUR_RAILWAY_DOMAIN>` below with your generated `*.up.railway.app` URL. Always use a dedicated smoke-test `session_id` (such as `S-RAILWAY-SMOKE-01`) that will not collide with judge sessions.

### Linux / macOS / Git Bash (`curl`)

```bash
# 1. Verify GET /health returns HTTP 200 {"status":"ok"}
curl -i https://<YOUR_RAILWAY_DOMAIN>/health

# 2. Verify POST /decide accepts SESSION_START
# Expected: HTTP 200 {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
curl -i -X POST https://<YOUR_RAILWAY_DOMAIN>/decide \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "S-RAILWAY-SMOKE-01",
    "seq": 1,
    "type": "SESSION_START",
    "ts": "2026-12-10T22:00:00+06:00",
    "received_at": "2026-12-10T22:00:00+06:00",
    "config": {
      "night_start": "2026-12-10T22:00:00+06:00",
      "night_end": "2026-12-11T06:00:00+06:00",
      "gap_timeout_ms": 1500,
      "hold_capacity_per_hour": 5,
      "accounts": [
        {"account_id": "A-SMOKE-1", "customer_id": "C-SMOKE-1", "balance": 50000}
      ],
      "rules": {
        "version": "R-SMOKE-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
          {
            "id": "R-HIGH-AMT",
            "priority": 10,
            "enabled": true,
            "text": "If the amount is at least 20000 Taka, hold it as mule activity, and don'\''t check any further rules."
          }
        ]
      }
    }
  }'

# 3. Verify POST /decide evaluates an outgoing TRANSFER (HTTP 200 HOLD, balance_after: 25000)
curl -i -X POST https://<YOUR_RAILWAY_DOMAIN>/decide \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "S-RAILWAY-SMOKE-01",
    "seq": 2,
    "type": "TRANSFER",
    "ts": "2026-12-10T22:01:00+06:00",
    "received_at": "2026-12-10T22:01:00+06:00",
    "account_id": "A-SMOKE-1",
    "customer": {
      "id": "C-SMOKE-1",
      "segment": "SALARIED",
      "age_band": "26-35",
      "account_age_days": 400,
      "last_active_days": 1,
      "avg_monthly_out": 40000,
      "home_geo": "BD-DHA"
    },
    "amount": 25000,
    "rail": "NPSB",
    "device_id": "D-SMOKE-1",
    "geo": "BD-DHA",
    "counterparty": {
      "account_id": "X-999",
      "bank": "BRAC",
      "name": "Test Receiver",
      "first_seen": null
    }
  }'

# 4. Verify malformed JSON preserves HTTP 400 {"error":"MALFORMED_JSON"}
curl -i -X POST https://<YOUR_RAILWAY_DOMAIN>/decide \
  -H "Content-Type: application/json" \
  -d '{"broken_json": '
```

### Windows PowerShell (`curl.exe`)

```powershell
$BASE = "https://<YOUR_RAILWAY_DOMAIN>"
curl.exe -i "$BASE/health"
curl.exe -i -X POST "$BASE/decide" -H "Content-Type: application/json" -d "{`"broken`":"
```

---

## 11. How to Inspect Deployment Logs

1. In the **Railway Dashboard**, click your **Night Watch** service -> open the **Deployments** tab.
2. Click the active (top) deployment card:
   - **Build Logs**: Confirm Python `3.12` is selected and `fastapi`, `pydantic`, and `uvicorn` install without errors.
   - **Deploy Logs**: Confirm the startup banner and Uvicorn listener appear:
     ```text
     INFO [night_watch] Night Watch v1.0.0 starting (storage=in-memory, workers=1, port=...)
     INFO:     Started server process [1]
     INFO:     Application startup complete.
     INFO:     Uvicorn running on http://0.0.0.0:... (Press CTRL+C to quit)
     ```
3. **Privacy & Security Guarantee**: `app/main.py` logs startup/shutdown lifecycle events, `422 COMPILATION_FAILED` rule-syntax diagnostics, and unhandled `500` exception tracebacks (`method`, `path`, exception class, and stack trace) **without ever logging request bodies, account balances, customer identifiers, memos, headers, or secrets**.

---

## 12. How to Disable Automatic Deployments During the Contest Freeze

Because Night Watch uses in-memory storage, **any redeployment or container restart during grading immediately wipes active grader sessions**. Before the **10:00 PM BST submission deadline** and throughout the **48-hour evaluation window**:

1. **Disable Branch Auto-Deploys in Railway**:
   - Go to **Service -> Settings -> Source** (under **Triggers** / **Connected Repo**).
   - Disable automatic deployments on push (disconnect auto-deploy trigger or enable manual-only deployment) and ensure **PR Deploys / PR Environments** are disabled.
2. **Freeze Git & Dashboard Changes**:
   - Do **not** `git push` to the connected `main` branch during the 48-hour evaluation window.
   - Do **not** add, edit, or delete Variables in Railway (editing Variables triggers an automatic container restart).
   - Do **not** click **Redeploy** or **Restart** on the active deployment while the evaluation window is open.

---

## 13. Known Limitations of In-Memory State

- **Volatility Across Restarts**: All sessions, sequence watermarks, out-of-order buffers, idempotency caches, historical feature timelines, and account balances reside in Python process memory (`InMemorySessionStore`). Any container restart, crash, redeploy, variable edit, or Serverless sleep resets the store to empty.
- **Strict Single-Instance Bound**: The service cannot be horizontally scaled across multiple replicas or multiple Uvicorn workers without sticky external coordination; `numReplicas = 1` and `--workers 1` are mandatory.
- **Memory Growth Over Many Sessions**: Each evaluation session is lightweight (integer balances, compact frozen dataclasses in `SessionHistory`, and SHA-256 fingerprint strings in `IdempotencyStore`). Under standard Railway Hobby/Trial memory limits (`512 MB` – `8 GB`), thousands of sessions fit comfortably in RAM, provided you avoid submitting massive synthetic load tests against the production instance once frozen for judging.
