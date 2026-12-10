# Night Watch — Backend Architecture & Persistence Evaluation

> **Distinction of Authority**: Throughout this document, **[PDF Requirement]** denotes hard constraints explicitly stated in `Night_Watch_Problem_Statement.pdf` and `Night_Watch_Rule_Language.pdf`, while **[Architectural Recommendation]** denotes our proposed Python / FastAPI engineering design to satisfy those constraints reliably within a solo-developer 4-hour build window and a 48-hour unattended evaluation window.

---

## 1. Proposed Modular Architecture

### 1.1 High-Level Component Diagram

```mermaid
flowchart TD
    Client["Grader HTTPS Requests (Concurrent Nights & Rush Bursts)"]
    API["api/routes.py (FastAPI: GET /health, POST /decide)"]
    Val["validation/validator.py (Raw JSON + Strict Schema Validator -> 400)"]
    Reg["engine/session_registry.py (Per-session_id Isolation & TTL Eviction)"]
    Seq["engine/sequencer.py (Per-Session Out-of-Order Buffer, Gap Timer, Idempotency -> 409)"]
    Comp["rules/compiler.py (Deterministic §1.7 Parser + Optional LLM Fallback + SHA256 Cache -> 422)"]
    Pipe["engine/pipeline.py (7-Step Money Pipeline, ACK & Analyst Verdict Handlers)"]
    Feat["features/extractor.py (8 Built-in Facts + 49 Indexed f.* Features)"]
    Eval["rules/evaluator.py (Strict-Typed Boolean AST & Priority Evaluator)"]
    Led["domain/ledger.py (Atomic Accounts, Open Holds, Hourly Capacity, Freeze Set)"]

    Client --> API
    API --> Val
    Val -->|Valid Envelope & Schema| Reg
    Reg --> Seq
    Seq -->|In-Order seq Turn| Pipe
    Pipe -->|SESSION_START / RULES_UPDATE| Comp
    Pipe -->|Step 4 Money-Out| Feat
    Feat --> Eval
    Pipe --> Led
```

### 1.2 Proposed Package Layout **[Architectural Recommendation]**

```text
app/
├── main.py                  # FastAPI app wiring, raw error handlers (prevent default FastAPI 422!)
├── api/
│   └── routes.py            # GET /health, POST /decide
├── domain/
│   ├── constants.py         # Enums, 15 event types, reason codes, error codes
│   ├── models.py            # Typed domain dataclasses / strict Pydantic models
│   ├── errors.py            # NightWatchError(status_code, error_code)
│   └── ledger.py            # Account state, holds table, freeze set, confirmed_fraud set, hourly capacity
├── validation/
│   └── validator.py         # Deterministic 2-stage validator (Stateless 400 checks + Session/Account 400 checks)
├── features/
│   ├── catalog.py           # Exact 49-feature semantic table + 8 built-in facts + 36 event.* paths
│   └── extractor.py         # Indexed session history & window/latest feature computation
├── rules/
│   ├── ast_nodes.py         # CompiledRule, LeafCond, AllCond, AnyCond, NotCond
│   ├── compiler.py          # §1.7 deterministic recursive-descent compiler + optional LLM fallback + cache
│   └── evaluator.py         # Strict-type operator evaluator (NFC contains_any, bool!=int, missing propagation)
└── engine/
    ├── session_registry.py  # Thread/async-safe session map + post-SESSION_END TTL reaper
    ├── sequencer.py         # Per-session out-of-order coordinator, gap timer, duplicate & conflict detector
    └── pipeline.py          # 7-step money decision pipeline + non-money ACK & ANALYST_VERDICT processors
```

### 1.3 Crucial FastAPI Caveat: Suppressing Default `422` Validation Errors **[Architectural Recommendation]**
- **[PDF Requirement]**: HTTP `422` (`{"error": "COMPILATION_FAILED"}`) is **only** permitted on `SESSION_START` and `RULES_UPDATE`. All malformed JSON, missing fields, and wrong types **must** return HTTP `400` with `{"error": "MALFORMED_JSON" | "MISSING_FIELD" | "INVALID_FIELD" | "UNKNOWN_TYPE" | "UNKNOWN_SESSION" | "UNKNOWN_ACCOUNT"}`.
- **[Architectural Recommendation]**: `POST /decide` must accept raw `fastapi.Request` bytes (`await request.body()`), parse via `json.loads()` directly (catching `json.JSONDecodeError` and non-`dict` roots as `400 MALFORMED_JSON`), and validate via an explicit strict validator rather than FastAPI's automatic body injection (or override `RequestValidationError` carefully), guaranteeing FastAPI **never** emits its built-in `422 {"detail": [...]}` response.

---

## 2. Event Processing & Two-Stage Validation Pipeline

### 2.1 Layered Request Execution Order **[Architectural Recommendation]**
Because invalid (`400`) requests must **change no state, not be stored, and not take their `seq`'s turn** **[PDF Requirement §8.4]**, validation runs **before** sequence registration or state mutation:

1. **Stage 1 — Stateless Structural Validation (`400`, outside session lock)**:
   - Parse raw body as UTF-8 JSON; verify top-level value is `dict` (`400 MALFORMED_JSON`).
   - Verify envelope fields (`session_id`, `seq`, `type`, `ts`, `received_at`) are present and non-`null` (`400 MISSING_FIELD`).
   - Verify `type` is a `str` (`400 INVALID_FIELD` if non-string) and belongs to the 15 official event types (`400 UNKNOWN_TYPE` if unknown string).
   - Verify envelope types & formats (`session_id` is `str`; `seq` is strict `int` [not `bool`] and `>= 1`; if `type == "SESSION_START"`, `seq == 1`; `ts` and `received_at` match `YYYY-MM-DDTHH:MM:SS+06:00` with valid calendar date/time) (`400 INVALID_FIELD`).
   - Verify all required fields and nested blocks for `type` are present and non-`null` — enforcing `counterparty.first_seen` key presence while allowing `null` value, and allowing `memo` absence/`null` (`400 MISSING_FIELD`).
   - Verify all field types, strict integer checks (`not isinstance(v, bool)`), domain bounds (`amount >= 1`, `ref_seq >= 1`, `account_age_days >= 0`, `last_active_days >= 0`, `avg_monthly_out >= 0`, `hold_capacity_per_hour >= 0`, `gap_timeout_ms >= 0`), enums (`rail`, `entry_mode`, `verdict`, `segment`, `age_band`), and `first_seen` `YYYY-MM-DD` date validity (`400 INVALID_FIELD`).
   - Strip undocumented extra fields into a normalized canonical payload representation (while keeping a canonical payload fingerprint for idempotency checks per §7.2).

2. **Stage 2 — Session Lookup & Account Validation (`400`, under session lock)**:
   - If `type != "SESSION_START"` and `session_id` does not exist in `SessionRegistry`: return `400 UNKNOWN_SESSION`.
   - Wait: What if `type != "SESSION_START"` arrives *before* `SESSION_START`? **[PDF Requirement §6]** explicitly guarantees: *"The grader sends `SESSION_START` alone and waits for your ACK before sending anything else in that night."* Thus any request for an uninitialized `session_id` with `type != "SESSION_START"` is genuinely an `UNKNOWN_SESSION` validation test!
   - If `type` is one of the 6 money events and `account_id` is not in `session.accounts`: return `400 UNKNOWN_ACCOUNT`.
   - If `type == "TRANSFER"` and `rail == "INTERNAL"` and `counterparty.account_id` is not in `session.accounts`: return `400 UNKNOWN_ACCOUNT`.

3. **Stage 3 — Idempotency, Conflict, and Gap Sequencing (`200`/`422` replay or `409`)**:
   - Check duplicate / `409 PAYLOAD_MISMATCH` / `409 STALE_SEQ` (Sections 3 & 4).
   - Hold until `seq == session.next_expected_seq` (or gap deadline expires).

4. **Stage 4 — Atomic Domain Execution (`200` or `422`)**:
   - Execute control event (`SESSION_START`, `RULES_UPDATE`, `SESSION_END`), resolution event (`ANALYST_VERDICT`), telemetry ACK event, or 7-step money decision pipeline.
   - Store immutable `(status_code, response_dict, canonical_payload)` under `seq`, append valid event to session history, increment `next_expected_seq = seq + 1`, and notify waiting higher-`seq` requests.

---

## 3. Out-of-Order Event Handling & Gap Timeout Design

### 3.1 Constraints Summary **[PDF Requirement §6, §6.2, §8.4]**
- Events within a night are numbered `seq = 1 ... N` (`1 = SESSION_START`, `N = SESSION_END`).
- `SESSION_START` (`seq = 1`) always arrives alone first before `seq >= 2`.
- Later events (`seq >= 2`, including `SESSION_END`, `RULES_UPDATE`, `ANALYST_VERDICT`, and money events) may arrive out of order or be dropped completely.
- `config.gap_timeout_ms` (`1500 ms` in every night): how long to wait for a missing event before giving up its slot.
- Wave stagger: `<= 100 ms`; per-request HTTP timeout: `8000 ms`; late copy of dropped event: `>= 4000 ms` after slot given up (`409 STALE_SEQ`).

### 3.2 Per-Session Sequencer State Machine **[Architectural Recommendation]**
Each `SessionContext` maintains:
- `next_seq: int` (initialized to `1`, becomes `2` after `SESSION_START` completes).
- `completed: dict[int, StoredRecord]` — `seq -> (canonical_payload, http_status, response_body)`.
- `buffered: dict[int, BufferedEntry]` — out-of-order events (`seq > next_seq`) currently waiting for their turn, each holding `(canonical_payload, validated_event, result_future)`.
- `missing_deadlines: dict[int, float]` — monotonic clock deadline (`time.monotonic() + gap_timeout_ms / 1000.0`) for each currently missing slot `s` (`next_seq <= s < max_buffered_seq`) recorded **the first time** any event with `seq > s` arrives.
- `cond: asyncio.Condition` — coordinates arrivals and gap deadline expirations within the session.

### 3.3 Why Per-Missing-Slot First-Jump Deadlines Beat Sequential Reset Timers **[Architectural Recommendation]**
Consider what happens when an out-of-order/drop wave loses multiple events (e.g., `seq = 3` and `seq = 4` are both dropped, and `seq = 5` arrives at `T = 0 ms`):
- If a naive sequencer waited `1500 ms` for `3` and *then* started a fresh `1500 ms` timer for `4`, losing 6 events in a wave would stall `seq = 9` for `6 * 1.5 s = 9.0 s > 8.0 s`, causing an **HTTP timeout failure**!
- Because wave stagger is at most `100 ms` **[PDF Requirement §6.2]**, the arrival of `seq = 5` at `T = 0 ms` proves the night has already passed both `3` and `4`. Recording `missing_deadlines[s] = now + gap_timeout_ms` when `s` is first jumped over ensures:
  1. Every missing slot `s` gets a full `1500 ms` grace window (`15x` the `100 ms` max wave stagger) after a higher-`seq` arrival.
  2. When `T = 1500 ms` arrives, all expired missing slots below the lowest buffered `seq` are marked **given up** (`next_seq` advances past them), and buffered events execute immediately in ascending `seq` order (`~1.5 s` total latency, leaving `> 6.4 s` headroom below the `8 s` HTTP timeout even if one of the buffered events is a `RULES_UPDATE`!).
  3. If a new gap appears in a *later* wave (e.g., `seq = 8` arrives at `T = 3000 ms` without `7`), `7` was never jumped over before `T = 3000 ms`, so `7` receives a fresh `3000 + 1500 = 4500 ms` deadline.

```mermaid
sequenceDiagram
    participant G as Grader
    participant S as SessionSequencer (next_seq=3)
    participant P as DecisionPipeline

    G->>S: POST /decide (seq=4, T=0ms)
    Note over S: seq 4 > next_seq 3<br/>Buffer seq=4, set deadline[3] = T+1500ms
    alt seq=3 arrives within 1500ms (e.g. T=60ms)
        G->>S: POST /decide (seq=3, T=60ms)
        S->>P: Execute seq=3 (next_seq -> 4)
        P-->>G: HTTP 200 (response for seq=3)
        S->>P: Immediately pop & execute buffered seq=4 (next_seq -> 5)
        P-->>G: HTTP 200 (response for seq=4)
    else seq=3 dropped (T=1500ms reached)
        Note over S: Give up slot 3 (next_seq -> 4)
        S->>P: Pop & execute buffered seq=4 (next_seq -> 5)
        P-->>G: HTTP 200 (response for seq=4)
        G->>S: POST /decide (late copy seq=3, T>=5500ms)
        Note over S: seq 3 < next_seq 5 and 3 not in completed
        S-->>G: HTTP 409 {"error": "STALE_SEQ"}
    end
```

---

## 4. Duplicate, In-Flight Coalescing & Conflict (`409`) Handling

When a Stage-2-validated event with sequence number `seq` enters `SessionSequencer` under `session.lock`:

| Condition | Action | HTTP Outcome |
| :--- | :--- | :--- |
| `seq in session.completed` and `payload == completed[seq].payload` | Duplicate of already-processed event. Return stored `(status, body)` verbatim without re-running rules or mutating state (even if stored status was `422` or ruleset changed since). | Stored `200` or `422` |
| `seq in session.completed` and `payload != completed[seq].payload` | Conflicting payload for processed `seq`. | `409 PAYLOAD_MISMATCH` |
| `seq in session.buffered` and `payload == buffered[seq].payload` | **Concurrent in-flight duplicate** (second copy arrived while first copy is still waiting for an earlier gap!). Attach caller to `buffered[seq].result_future` so both receive the single execution result. | Same `200`/`422` once turn arrives |
| `seq in session.buffered` and `payload != buffered[seq].payload` | Conflicting payload against an already-received buffered `seq`. | `409 PAYLOAD_MISMATCH` |
| `seq < session.next_seq` and `seq not in session.completed` | Slot `seq` timed out earlier and was given up. | `409 STALE_SEQ` |
| `seq >= session.next_seq` (new) | Register in sequencer; execute immediately if `seq == next_seq`, else buffer and await turn/deadline. | `200` (or `422` on failed compile) |

### Canonical Payload Comparison **[Architectural Recommendation]**
- Per Problem Statement §7.2 (*"Fields that are not listed in this document may appear on any event. Ignore them."*), canonicalize each validated event to a normalized Python `dict` containing **only the documented fields for that `type`** (distinguishing `memo` absent/null consistently or keeping documented field values exact, including `ts` and `received_at`). Python `dict == dict` comparison is naturally key-order-independent and type-strict (modulo `bool`/`int` check: in Python `{ "a": True } == { "a": 1 }` evaluates to `True`! Therefore canonical payload equality **must** compare `(type(v), v)` recursively or canonical JSON string `json.dumps(canonical_dict, sort_keys=True)` where `true` and `1` serialize distinctly as `"true"` vs `"1"`!).
  > **Critical Python Detail**: Using `json.dumps(canonical_dict, sort_keys=True, ensure_ascii=False)` for payload fingerprinting completely eliminates Python's `True == 1` dictionary equality pitfall!

---

## 5. Rule Compilation Subsystem Architecture

### 5.1 Design Goals **[Architectural Recommendation]**
Compiling natural-language rules (`Rule Language §1.7`) is the highest-leverage component in Night Watch (driving **18 marks** in Facts & Features + **14 marks** in Rule Engine + **12 marks** in Consequences = **44+ marks directly**, while bounded by the **8-second** request timeout).

### 5.2 Three-Layer Hybrid Compiler **[Architectural Recommendation]**
1. **Layer 1 — Global Content-Hash AST Cache (`dict[str, CompiledRule]`)**:
   - Keyed by `sha256(rule.text.encode("utf-8"))`.
   - Zero-cost instant hits across repeated rule phrasings, retries, or identical rules shared across nights.
2. **Layer 2 — Deterministic §1.7 Recursive-Descent & Semantic Signature Compiler (Primary, `< 1 ms`)**:
   - Exploits the 11 strict invariants guaranteed by `Rule Language §1.7`:
     - **Outcome Splitter & Extractor**: Deterministic extraction of decision (`approve`, `hold`, `decline`), fraud family (`as an account takeover`, `as mule activity`, `as a social engineering scam`, `as card testing`, `as a dormant reactivation`, `with no fraud reason`), optional `freeze the account`, and mandatory stop clause (`don't check any further rules` vs `keep checking the rest`), whether placed at the start, end, or second sentence of `text`.
     - **Boolean Group Parser**: Parses explicit grouping markers (`when N things come together:`, `all of these:`, `any one of these:`, `both ... and ...`, `either ... or ...`, `and on top of both of those either ... or ...`, `it is not the case that ...`, and explicit empty-group phrases `all of an empty list of conditions...` / `any of an empty list of conditions...`) up to depth 5.
     - **Leaf Operator & Literal Extractor**: Preserves double-quoted strings (including Bangla Unicode) via placeholder tokenization before clause splitting; parses exact digits (`-?\d+`), explicit type-mismatch markers (`the number 1`, `the string "7000"`), plain-word published enums (`RTGS`, `ELDERLY`, `60+`, `POS`, etc.), and the exact §1.7 operator phrases (`is missing or null`, `contains any of these, ignoring case:`, `is one of`, `is none of`, `is not equal to`, `is something other than`, `or more` / `at least`, `or less` / `no more than`, `more than`, `less than`).
     - **93-Keyword Semantic Resolver**: Maps the subject phrase of each leaf to its unique `(category, metric, event_types, join_key, filter, window, include_current)` entry in the 93-keyword catalog (`36 event.* + 8 built-in + 49 f.*`). If a well-formed clause describes a metric/window absent from the catalog (e.g., 15-minute failed logins or risk score), binds it to `__undefined_fact__` (which evaluates as `missing` and is omitted from `response.facts`, per §1.1 & §1.6 item 5).
3. **Layer 3 — Optional Fast Structured-Output LLM Fallback with Strict Verifier (Configurable)**:
   - Only invoked if Layer 2 encounters an unrecognized syntactic phrasing and an API key is configured, within a strict `3.5 s` timeout budget.
   - Constrained by JSON Schema + deterministic post-verification (checking that every number, quoted string, `stop` boolean, `freeze` boolean, `decision`, and `reason` matches Layer 2's lexical invariants, and normalizing any non-table keyword to `__undefined_fact__`).
   - Only if all layers fail to produce a valid AST does the endpoint return `422 {"error": "COMPILATION_FAILED"}` while preserving §1.8 session/ruleset semantics.

---

## 6. Session Isolation, Concurrency & Atomic Ledger Updates

### 6.1 Session Isolation **[PDF Requirement §2, §6, §11]**
- Every `session_id` encapsulates its own completely isolated `SessionContext`:
  - `config`, `accounts` ledger, `open_holds` map (`seq -> HoldRecord`), `frozen_accounts` set, `confirmed_fraud_payees` set, `hourly_holds_used` counter (`YYYY-MM-DDTHH -> int`), `active_ruleset`, `history` list + entity indexes, and `sequencer` buffers.
- Zero global mutable banking or rule state is shared across sessions (the only shared read-through structure is the pure functional `rule_text -> CompiledRule` immutable AST cache).
- **Post-Session Memory Management **[Architectural Recommendation]****:
  - Over a 48-hour evaluation window, hundreds of simulated micro-nights may run.
  - Once `SESSION_END` (`seq = N`) is processed (or a session has been completely idle for `> 15 minutes`), a background TTL reaper evicts old sessions after a `10-minute` grace window (long enough for any late dropped-event `409 STALE_SEQ` or duplicate checks of that night to finish), keeping RAM usage flat (`< 50 MB`).

### 6.2 Concurrency & Atomic Ledger Updates Under Rush Hour **[PDF Requirement §3, §6.2, §10]**
- **The Threat**: During a rush-hour burst (~30 simultaneous requests), multiple withdrawals/transfers for the same `account_id` (and same Dhaka clock hour for `hold_capacity_per_hour`) arrive concurrently over separate HTTP connections.
- **How Atomicity Is Guaranteed **[Architectural Recommendation]****:
  1. **Single-Process `asyncio` Event Loop (`uvicorn app.main:app --workers 1`)**:
     - Running inside a single Python OS process ensures all concurrent requests for `session_id` share the same in-memory `SessionContext` and `asyncio.Condition`.
  2. **Strict Single-Writer Serialization per Session**:
     - Although 30 HTTP requests for `session_id` arrive concurrently and validate Stage 1 in parallel, Stage 4 (the decision pipeline: reading `account.balance`, evaluating rules/features, checking/incrementing `hourly_holds_used`, freezing accounts, debiting/holding/crediting `accounts`, and appending to `history`) executes **strictly sequentially one `seq` at a time inside the session's critical section, with zero `await` points between Step 1 and Step 7**!
     - Because Python `asyncio` cooperative multitasking cannot preempt synchronous code that contains no `await`, Steps 1–7 execute as an **indivisible atomic transaction** in `< 0.2 ms` per money event!
     - Note on `RULES_UPDATE` compilation: if Layer 3 (async external LLM fallback) were ever awaited during a `RULES_UPDATE`, compilation happens while holding the `seq` turn lock so `seq + 1` still waits for `RULES_UPDATE` to finish before evaluating Step 4.
  3. **Cross-Session Parallelism**:
     - Locks are strictly **per-`session_id`**, never global. Night `S-001` waiting `1500 ms` on a dropped `seq` gap has zero blocking impact on Nights `S-002` through `S-020`.

### 6.3 Indexed Feature Computation Performance **[Architectural Recommendation]**
- In a night of $M$ events (typically tens to a few hundred, or even thousands), computing up to 49 features by naively scanning all $M$ events could still be fast, **but** indexing processed history per session by join key makes feature extraction $O(K)$ where $K$ is only that customer/account/card/device/payee's events in the night:
  - `by_account[account_id]: list[HistoryEvent]`
  - `by_customer[customer_id]: list[HistoryEvent]`
  - `by_card[card_id]: list[HistoryEvent]`
  - `by_device[device_id]: list[HistoryEvent]`
  - `by_counterparty[cp_account_id]: list[HistoryEvent]`
- Since events are appended in strict `seq` (and therefore strict ascending `ts`) order, reverse iteration from the end of the entity's list stops **as soon as `past.ts < current.ts - window_sec`** (and finds `latest` / `mins_since_*` on the very first qualifying match!). Every feature computes in microseconds.

---

## 7. Persistence Decision & Deployment Implications

### 7.1 Architectural Evaluation: SQLite vs. Single-Process In-Memory Store

| Evaluation Criterion | Primary Transactional SQLite DB | Multi-Worker + External DB (Postgres/Redis) | **Single-Worker In-Memory Store (+ Optional Write-Behind WAL)** |
| :--- | :--- | :--- | :--- |
| **Cross-Night Persistence Needed?** | **No** — PDF §2 & §6: *"Every night has its own new `session_id`, and nights are fully isolated. Nothing carries over from one night to another."* | **No** | **Matches spec natively** |
| **Crash/Downtime Rerun Behavior** | PDF §5.1: *"Server down or unreachable: Every check until it recovers fails. There are no reruns."* | Same | Same |
| **Out-of-Order Held HTTP Connections (`1500 ms`)** | Cannot hold/wake `asyncio.Future` across processes via SQLite without high-latency DB polling loops | Requires Redis Pub/Sub coordination complexity | **Native sub-ms `asyncio.Condition` wakeups in-process** |
| **Rush-Hour Write Contention (30 concurrent reqs x multiple nights)** | **High Risk**: SQLite has a single file-level write lock (`BEGIN IMMEDIATE`), serializing **all** nights together and risking `SQLITE_BUSY` timeouts | Low contention, high operational complexity & network hops | **Zero lock contention across nights; `< 0.2 ms` per event in RAM** |
| **64-bit / >32-bit Integer Support** | SQLite `INTEGER` is signed **64-bit max** (`2^63 - 1`); overflows if ruleset tests integers `> 64-bit` (Rule Language §1.4: *"may exceed 32 bits"*) | 64-bit / `NUMERIC` | **Python native `int` has unlimited arbitrary precision** |
| **Free-Tier Hosting Ephemeral Disk** | Local SQLite file is wiped on container redeploy/restart anyway; slow IOPS on free-tier shared disks | Extra managed DB service failure point over 48h | **Zero disk IOPS bottleneck; zero external DB failure modes** |
| **4-Hour Solo Build Complexity** | Medium-High (async SQLite locking, schema migrations, JSON serialization) | Too high for 4-hour build | **Minimal, deterministic, 100% unit-testable** |

### 7.2 Persistence Decision **[Architectural Recommendation]**
- **Decision**: Use **Single-Process In-Memory State (`SessionRegistry` + per-session `SessionContext`)** as the authoritative runtime store, **without** SQLite in the hot request path.
- *(Optional Diagnostic Add-on)*: At most, structured JSON stdout logging (or an optional non-blocking background ring-buffer log) for observability, never blocking `/decide`.

### 7.3 Deployment Constraints & Production Configuration **[Architectural Recommendation]**
1. **Single Worker Mandate**:
   - **MUST** deploy with `--workers 1` (`uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`).
   - Running multiple workers (`--workers > 1`) without shared IPC would route different events of the same `session_id` to separate OS processes, breaking session state, balances, and out-of-order holding (`UNKNOWN_SESSION` / stale balances)!
2. **48-Hour Hosting Readiness**:
   - Deploy on a container platform with automatic HTTPS and fast wake/always-on capability (e.g., Render, Railway, Fly.io, Cloud Run with `--max-instances=1` / session affinity — **critical warning for serverless platforms like Cloud Run**: if using Cloud Run, you **must** set `--max-instances=1` so concurrent bursts of 30 requests do not autoscale to a second stateless container instance mid-night! A single persistent VM/container on Railway, Render, Fly.io, or a VPS with `max-instances=1` avoids horizontal split-brain completely).
   - Cold-start safety: `GET /health` responds immediately (`< 5 ms` once Python boots), well inside the grader's **90-second** health readiness allowance **[PDF Requirement §5, §12]**.
3. **Submission Freeze Discipline**:
   - All commits, environment variables, and deployments must be finalized and smoke-tested against `GET /health` and the full `Night_Watch_Night_0.json` replay over HTTPS **before 10:00 PM BST** **[PDF Requirement §4]**.
