# Night Watch — Production Deployment Readiness & Checklist (`REQ-P6-04`)

> **Target Submission Window**: 10 December 2026 before `10:00 PM BST (UTC+06:00)`
> **48-Hour Automated Evaluation Window**: 10 December 2026 `10:00 PM` – 12 December 2026 `10:00 PM BST`

---

## 1. Repository Audit Summary (`REQ-P6-04`)

| Audit Item | Verified Status | Evidence / Location |
| :--- | :---: | :--- |
| **Production ASGI Entry Point** | **PASS** | `app.main:app` (`create_app()` in [main.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/main.py)) |
| **Dependency & Version Consistency** | **PASS** | `version = "1.0.0"` aligned across [pyproject.toml](file:///e:/programming/Projects/hackathon/Ruet%20Preli/pyproject.toml) and `APP_VERSION` in [main.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/main.py); runtime dependencies (`fastapi>=0.115.0`, `pydantic>=2.7.0`, `uvicorn>=0.30.0`) synchronized with [requirements.txt](file:///e:/programming/Projects/hackathon/Ruet%20Preli/requirements.txt). |
| **Environment-Variable Handling** | **PASS** | Zero mandatory env vars; optional `LOG_LEVEL` (default `INFO`) in `app/main.py` and `${PORT:-8000}` in startup commands. |
| **No Hard-Coded Secrets** | **PASS** | `.env` gitignored; zero API keys, tokens, or credentials anywhere in `app/`, `tests/`, or `docs/`. |
| **Zero External LLM / API Dependency** | **PASS** | `DeterministicRuleCompiler` ([compiler.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/compiler.py)) compiles §1.7 English rules locally in `< 1 ms` with SHA-256 caching; zero outbound network calls. |
| **`GET /health` Readiness** | **PASS** | Returns HTTP `200` `{"status": "ok"}` in `< 5 ms` (well inside the `90 s` cold-start budget, `PS §5, §12`). |
| **`POST /decide` Contract** | **PASS** | Raw byte JSON parsing; exact `200`, `400`, `409`, and `422` contracts; zero default FastAPI `422` leaks. |
| **8-Second Request Timeout Compatibility** | **PASS** | Per-missing-slot monotonic `1500 ms` deadlines (`SessionSequencer`) expire multi-slot drops simultaneously in `~1.5 s` (`> 6.4 s` margin below `8.0 s`); sub-millisecond rule compilation & indexed feature evaluation. |
| **Single-Process State Constraints** | **PASS** | Documented clearly in `README.md` and Section 2 below (`--workers 1` and `max-instances = 1` mandatory). |
| **Logging & Exception Handling** | **PASS** | Structured `night_watch` logger (`422` logged at `WARNING`, `400`/`409` at `DEBUG`, unhandled `Exception` safety net logs traceback and returns JSON `500 {"error": "INTERNAL_ERROR"}`). |
| **No Debug-Only Production Behavior** | **PASS** | `docs_url=None`, `redoc_url=None`, `openapi_url=None` verified `404` by automated test; `reload` disabled in production command. |
| **README & AI Assistant Disclosure** | **PASS** | Complete setup, testing, single-worker deployment guide, and explicit AI Assistant Disclosure in [README.md](file:///e:/programming/Projects/hackathon/Ruet%20Preli/README.md). |

---

## 2. Recommended Hosting Configuration & Critical Constraints

### Mandatory Single-Instance / Single-Worker Rules
Because per-session ledgers, historical entity indexes, idempotency caches, and `asyncio` out-of-order gap futures reside in process memory:

1. **Uvicorn Worker Count**: **MUST** be `--workers 1`.
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --timeout-keep-alive 30
   ```
   *(Never add `--reload` in production, and never run `--workers 2+`.)*
2. **Horizontal Scaling**: **MUST** pin the service to **1 instance** (`min_instances = 1`, `max_instances = 1`):
   - **Railway / Render (Web Service)**: Set instance count = `1`; use always-on / non-sleeping plan if available during the 48-hour evaluation window (note: `GET /health` allows up to `90 s` cold start before the first night, `PS §5`, but once a night starts, keeping `min_instances = 1` prevents mid-evaluation sleep).
   - **Fly.io**: Set `min_machines_running = 1` and keep exactly **1 Machine** in `fly.toml` (`auto_stop_machines = "off"` for the 48h window).
   - **Google Cloud Run**: Explicitly pass `--min-instances=1 --max-instances=1 --concurrency=80 --timeout=30` so a 30-request rush-hour burst is handled concurrently by the single `asyncio` event loop instead of spinning up a second stateless container!
   - **Linux VPS + Caddy / Nginx**: Run a single `systemd` `uvicorn` service (`--workers 1`) behind Caddy automatic Let's Encrypt TLS (`reverse_proxy 127.0.0.1:8000`).
3. **Public HTTPS**: Ensure the submitted Base URL uses **`https://`** with a valid TLS certificate and no trailing path/auth proxy (so `<BASE_URL>/health` and `<BASE_URL>/decide` resolve directly).

---

## 3. Pre-Submission Verification Steps (Run Before `10:00 PM BST`)

- [ ] **1. Full Local Test Gate**: Run `python -m pytest -v` and confirm `0` failures.
- [ ] **2. Clean Git State**: Confirm no uncommitted files, no `.env` or temporary artifacts tracked (`git status`), and push final commit **before `10:00 PM BST`** (no commits or redeploys after submission lock, `PS §4`).
- [ ] **3. Deploy Single-Instance HTTPS Service**: Deploy with `--workers 1` and `max-instances = 1`.
- [ ] **4. Live HTTPS `/health` Probe**:
  ```bash
  curl -i https://<BASE_URL>/health
  # Must return HTTP 200 with {"status":"ok"}
  ```
- [ ] **5. Live HTTPS `/decide` Night 0 Smoke Test** (using a disposable `session_id` like `"S-SMOKE-01"` so `"S-014"` stays completely unused, even though every grader night uses a fresh `session_id` per `PS §6`):
  - Send `SESSION_START` (`seq=1`) -> verify `200 {"decision":"ACK",...}`.
  - Send Night 0 sequence (`[2, 4, 3, 5, 6, 7]` under `"S-SMOKE-01"`) -> verify `seq=6` returns `HOLD`, `["ACCOUNT_TAKEOVER"]`, `["R-ATO-03"]`, `balance_after: 65000`, and exact `facts`.
- [ ] **6. Submit Official Form Before `10:00 PM BST`**:
  1. Public HTTPS Base URL (no trailing slash unless specified by form).
  2. GitHub Repository URL (public or shared with organizer GitHub account).
  3. Explanation video link.
- [ ] **7. 48-Hour Monitoring (`10 Dec 10:00 PM – 12 Dec 10:00 PM BST`)**:
  - Keep hosting billing/credits active and container running continuously for the entire 48-hour evaluation window without triggering any redeploy or git push.
