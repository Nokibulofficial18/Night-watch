# Night Watch — Real-Time Banking Fraud Rule Engine

**RUET CSE FEST 2K27 — BYTE CITY AI Hackathon (Mission 01: Online Preliminary)**

Night Watch is a deterministic, single-process asynchronous HTTP rule-engine service built with **Python**, **FastAPI**, and **Pydantic v2**. It ingests real-time banking telemetry and transaction streams over `POST /decide`, reorders out-of-order network deliveries per session with `1500 ms` per-slot gap deadlines, maintains an atomic arbitrary-precision integer ledger, indexes full-night historical features across 5 entity keys, and compiles spoken natural-language fraud rulesets (`Rule Language §1.7`) into strict typed ASTs in sub-millisecond time with **zero runtime LLM or external API dependency**.

---

## Architecture Summary

- **API & Validation (`app/api/routes.py`, `app/validation/validator.py`, `app/schemas/events.py`)**:
  - Exposes `GET /health` (`200 {"status": "ok"}`) and `POST /decide`.
  - Parses raw UTF-8 RFC-8259 JSON bytes directly so FastAPI never leaks a default `422` validation error; enforces all 15 official event schemas and the exact `400` (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`), `409` (`PAYLOAD_MISMATCH`, `STALE_SEQ`), and `422` (`COMPILATION_FAILED` on `SESSION_START` / `RULES_UPDATE` only) error contracts.
- **Per-Session Sequencer & Idempotency (`app/domain/sequencer.py`, `app/domain/idempotency.py`, `app/domain/dispatcher.py`)**:
  - Strictly isolated per `session_id` (`InMemorySessionStore` behind `SessionStore`).
  - Buffers out-of-order arrivals (`seq > next_expected_seq`), assigns independent monotonic `config.gap_timeout_ms` (`1500 ms`) deadlines per missing slot so multi-gap drops expire concurrently well inside the `8 s` request timeout, coalesces concurrent identical duplicates onto one shared `asyncio.Future`, and replays immutable stored `200`/`422` outcomes across mid-night `RULES_UPDATE`s.
- **Atomic Integer Banking Ledger (`app/domain/ledger.py`, `app/domain/transaction_processor.py`)**:
  - Enforces the 7-step money decision pipeline (`SALARY_CREDIT` / `REMITTANCE_IN`, `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, Rule Engine, Dhaka `UTC+06:00` hourly `HOLD_CAPACITY_EXCEEDED`, permanent `FREEZE`, and atomic balance application) plus `ANALYST_VERDICT` (`FRAUD` release + `confirmed_fraud` counterparty tagging, `LEGIT` capture + deferred `INTERNAL` transfer credit).
- **Built-in Facts & 49-Feature Engine (`app/domain/history.py`, `app/domain/facts.py`, `app/domain/feature_catalog.py`, `app/domain/features.py`)**:
  - Computes all 8 built-in facts, all 36 `event.<path>` fields, and an explicit literal catalog of all 49 expanded `f.*` historical features indexed by `account_id`, `customer.id`, `card_id`, `device_id`, and `counterparty.account_id`.
- **Deterministic Natural-Language Rule Compiler & AST Evaluator (`app/rules/`)**:
  - Compiles all documented `Rule Language §1.7` constructions and all 117 `§2` Keyword Table entries into immutable ASTs with SHA-256 content-hash caching (`< 1 ms`), strict JSON scalar typing (`bool != int != str`), Unicode NFC lowercase `contains_any`, missing-fact propagation, `(priority ASC, id ASC)` evaluation order, and atomic `RULES_UPDATE` swaps.

---

## Local Setup & Testing

### Prerequisites
- Python `3.11+` (tested on Python `3.14.2`)

### Installation
```bash
python -m venv .venv

# Windows PowerShell (includes pytest & httpx for local testing)
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

# Linux / macOS (includes pytest & httpx for local testing)
source .venv/bin/activate
pip install -r requirements-dev.txt

# Production runtime only (FastAPI, Pydantic, Uvicorn)
pip install -r requirements.txt
```

### Run the Automated Test Suite
```bash
python -m pytest -v
```

---

## Production Execution & Public HTTPS Deployment

### Start the Production ASGI Server
```bash
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1
```

### Critical Single-Process Deployment Constraint
> **IMPORTANT**: Night Watch stores isolated per-session state, active `asyncio` out-of-order gap buffers, and atomic account ledgers **in memory within a single OS process**.
> - Always run Uvicorn with **`--workers 1`** (never `--workers > 1` or Gunicorn multi-worker).
> - On container platforms (Render, Railway, Fly.io, Google Cloud Run, VPS), configure **exactly `1` container instance** (`max-instances = 1`, horizontal autoscaling disabled) behind public HTTPS so all requests for a `session_id` hit the same process throughout the 48-hour evaluation window.

### Optional Environment Variables
No secrets or external API keys are required.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `PORT` | `8000` | TCP port bound by Uvicorn in container environments. |
| `LOG_LEVEL` | `INFO` | Application logger verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

### Container `Dockerfile` Example
```dockerfile
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOG_LEVEL=INFO
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
```

### Post-Deploy Smoke Check
```bash
curl -i https://<YOUR_PUBLIC_HTTPS_BASE_URL>/health
# Expected: HTTP/2 200  {"status":"ok"}
```

See [docs/railway-deployment.md](docs/railway-deployment.md), [docs/railway-deployment-checklist.md](docs/railway-deployment-checklist.md), and [docs/deployment-checklist.md](docs/deployment-checklist.md) for complete Railway configuration and 48-hour reliability checklists.

---

## Documentation Index

- [docs/requirements.md](docs/requirements.md) — Complete API, schema, validation, banking, and scoring specification.
- [docs/rule-language.md](docs/rule-language.md) — Operators, missing-fact semantics, and 117-entry Keyword Table reference.
- [docs/architecture.md](docs/architecture.md) — Concurrency, sequencing, and single-process persistence design.
- [docs/feature-catalog.md](docs/feature-catalog.md) — Traceability for all 8 built-in facts and 49 `f.*` features.
- [docs/rule-grammar-matrix.md](docs/rule-grammar-matrix.md) — Grammar construction, operator, and keyword parser matrix.
- [docs/test-plan.md](docs/test-plan.md) & [docs/phase6-test-report.md](docs/phase6-test-report.md) — Test plan and final Phase 6 verification report.
- [docs/deployment-checklist.md](docs/deployment-checklist.md) — General production deployment and 48-hour uptime checklist.
- [docs/railway-deployment.md](docs/railway-deployment.md) — Railway production deployment guide (single-worker, single-replica, `/health`, domain, freeze controls, and in-memory state caveats).
- [docs/railway-deployment-checklist.md](docs/railway-deployment-checklist.md) — Concise step-by-step Railway pre-flight, deployment, verification, and 48-hour availability checklist.
- [docs/implementation-status.md](docs/implementation-status.md) — End-to-end requirement traceability matrix (`REQ-P1` – `REQ-P6`).

---

## AI Assistant Disclosure

This project was developed by a neuroblitzzzzzz team human developer with assistance from an AI coding assistant (**Antigravity / Google DeepMind**) during the RUET CSE FEST 2K27 BYTE CITY AI Hackathon build window. The AI assistant was used under human direction and review for specification analysis, modular FastAPI/domain/compiler code generation, automated `pytest` test suite authoring, and technical documentation. At runtime, the deployed Night Watch service executes **100% deterministically in pure Python with zero LLM or external AI API calls**.
