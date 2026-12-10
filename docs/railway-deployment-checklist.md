# Night Watch — Railway Deployment & 48-Hour Availability Checklist

Use this checklist to prepare, deploy, verify, and lock the **Night Watch** service on **Railway** for the **RUET CSE FEST 2K27 BYTE CITY AI Hackathon**.

---

## 1. Pre-Deployment Repository Preparation

- [ ] `app/main.py` exposes `app = create_app()` (`app.main:app`) with `/docs`, `/redoc`, and `/openapi.json` disabled.
- [ ] `requirements.txt` contains strictly production packages (`fastapi`, `pydantic`, `uvicorn`) with dev packages separated into `requirements-dev.txt`.
- [ ] `.python-version` is present at repo root and set to `3.12`.
- [ ] `railway.toml` is present at repo root with:
  - `startCommand = "uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1"`
  - `healthcheckPath = "/health"`
  - `healthcheckTimeout = 90`
  - `numReplicas = 1`
- [ ] `.gitignore` excludes `.env`, `.venv/`, and `__pycache__/`; no secrets or `.env` files exist in the repository.
- [ ] Full automated test suite passes locally (`python -m pytest -v` -> **380 passed, 0 failed**).
- [ ] Local Uvicorn smoke test passes when bound to an injected `PORT` environment variable with `--workers 1`.

---

## 2. Railway Project & Service Configuration

- [ ] Railway service is connected to the GitHub repository and target branch (`main`).
- [ ] **Start Command** resolves to `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1` (from `railway.toml` or **Settings -> Deploy -> Custom Start Command**).
- [ ] **Custom Build Command** is left blank (uses Railway's default Python builder with `.python-version` and `requirements.txt`).
- [ ] **Replicas** is set to **`1`** (**Settings -> Deploy -> Replicas = 1**).
- [ ] **Serverless / App Sleeping** is **OFF / Disabled** (**Settings -> Deploy**) so the container never scales to zero.
- [ ] **Healthcheck Path** is `/health` with timeout `90` seconds.
- [ ] **Variables**: No unnecessary `PORT` override or external LLM/API keys are set (`LOG_LEVEL=INFO` optional).
- [ ] **Public Networking**: Public HTTPS domain (`https://<service>.up.railway.app`) is generated under **Settings -> Networking -> Public Networking**.

---

## 3. Deployment & Log Verification

- [ ] Build succeeds using Python `3.12` and installs only `fastapi`, `pydantic`, and `uvicorn` (plus transitive runtime packages).
- [ ] Deploy Logs show `INFO [night_watch] Night Watch v1.0.0 starting (storage=in-memory, workers=1, port=...)`.
- [ ] Deploy Logs show Uvicorn listening on `http://0.0.0.0:<PORT>` with a single server process.
- [ ] Railway `/health` readiness check succeeds and deployment status becomes **Active** (green).

---

## 4. Live HTTPS Endpoint Verification

- [ ] `GET https://<domain>/health` returns HTTP `200` with `{"status":"ok"}`.
- [ ] `GET https://<domain>/docs` returns HTTP `404` (debug UI disabled).
- [ ] `POST https://<domain>/decide` with a valid `SESSION_START` (using a dedicated smoke-test `session_id`) returns HTTP `200` `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
- [ ] `POST https://<domain>/decide` with a valid outgoing money event returns HTTP `200` with exact decision fields (`decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, `explanation`, `facts`).
- [ ] Re-sending the identical `POST /decide` event replays the exact HTTP `200` response (idempotency verified).
- [ ] `POST https://<domain>/decide` with malformed JSON returns HTTP `400` `{"error":"MALFORMED_JSON"}` (never FastAPI's default `422`).
- [ ] End-to-end HTTPS round-trip completes well under the 8-second challenge timeout (`< 500 ms` typical).

---

## 5. Submission Freeze & 48-Hour Availability Lock

- [ ] Base HTTPS URL submitted cleanly **without** trailing `/` and **without** `/decide` or `/health` suffix (e.g. `https://<service>.up.railway.app`).
- [ ] Automatic GitHub push deployments are **disabled** in **Service -> Settings -> Source** before the `10:00 PM BST` submission freeze.
- [ ] No commits are pushed to the connected deployment branch and no Railway Variables/Settings are edited during the **48-hour post-deadline evaluation window** (preventing container restarts that clear in-memory session state).
- [ ] Railway account billing/credit balance has sufficient headroom to keep 1 lightweight Python container continuously active for at least **48+ hours** without suspension.
