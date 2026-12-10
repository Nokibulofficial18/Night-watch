# Night Watch — Complete System Requirements Specification

> **Source of Truth**: Derived strictly from `Problem Set/Night_Watch_Problem_Statement.pdf` (17 pages), cross-referenced against `Problem Set/Night_Watch_Rule_Language.pdf` (16 pages) and `Problem Set/Night_Watch_Night_0.json`.
>
> **Convention**: Everything in Sections 1–8 is an **explicit requirement stated in the official PDFs**. Section 9 isolates **identified specification ambiguities and edge-case nuances** rather than silently guessing.

---

## 1. Round Overview, Time Limits & Deployment Constraints

### 1.1 Contest & Evaluation Timeline (Problem Statement §4, §12, §13)
All times are **Bangladesh Standard Time (`UTC+06:00`)**:

| Milestone | Window / Deadline | Requirement |
| :--- | :--- | :--- |
| **Problem Release & Build Window** | 10 Dec 2026, `6:00 PM – 10:00 PM` | Build, deploy, and self-test. No live leaderboard and no grader access during the contest. |
| **Submission Lock** | 10 Dec 2026, `10:00 PM` | Submit via official form: (1) public HTTPS base URL, (2) GitHub repository (public or shared with organizer GitHub account), (3) explanation video (tie-breaker only). **No redeploys or commits after `10:00 PM`.** |
| **48-Hour Evaluation Window** | 10 Dec 2026, `10:00 PM` – 12 Dec 2026, `10:00 PM` | Service **must stay up for the entire 48-hour window**. If server is down or unreachable, every check until recovery fails with **no reruns**. |
| **Finalists Announcement** | 14 Dec 2026, `10:00 PM` | Top 40 finalists announced for Onsite Final (1–2 Jan 2027 at RUET). |

### 1.2 Runtime & Reliability Limits (Problem Statement §5, §6.2, §12)

| Parameter | Specified Value | Enforcement / Notes |
| :--- | :--- | :--- |
| **Protocol & Hosting** | Public **HTTPS** base URL | Self-deployed on any hosting provider. A small free-tier instance is sufficient if efficient. No frontend is required or judged. |
| **Health Readiness** | Up to **90 seconds** | `GET /health` must return HTTP `200` within 90 s before the first night (accommodates free-tier cold starts). **Enforced.** |
| **Per-Request Timeout** | **8 seconds** (`8000 ms`) | Every `POST /decide` request must return within 8 s — **including** time spent holding back out-of-order events and compiling natural-language rulesets. **Enforced.** |
| **Gap Timeout (`config.gap_timeout_ms`)** | **1500 ms** in every night | Configured per session in `SESSION_START` (`config.gap_timeout_ms`). Maximum wait for a missing earlier `seq` before giving up its slot. |
| **Out-of-Order Wave Stagger** | At most **100 ms** | Stagger between requests inside an out-of-order delivery wave. |
| **Late Copy of Dropped Event** | At least **4 seconds** after slot given up | When a dropped event arrives late (after the night moved past its `seq`), it arrives `>= 4 s` after its slot was given up and must receive `409 STALE_SEQ`. |
| **Concurrent Load / Rush Hour** | Multiple nights concurrently; bursts up to **~30 requests** | Several `session_id` nights run simultaneously; rush-hour waves send up to ~30 concurrent requests (including simultaneous hits to the same account). |

---

## 2. Endpoints & HTTP Behavior

The grader calls **only two endpoints** (Problem Statement §5):

### 2.1 `GET /health`
- **Request**: `GET /health` (no parameters or body).
- **Success Response**: HTTP `200` with exact JSON body:
  ```json
  {"status": "ok"}
  ```
- **Behavior**: Grader polls/waits up to 90 seconds for HTTP `200` before starting the first simulated night.

### 2.2 `POST /decide`
- **Request**: `POST /decide` with a JSON object representing a single event (Section 4). Every event type uses this route, discriminated by `type`.
- **Synchronous Contract**: No callbacks, no webhooks, no polling endpoints, and no outbound calls required from the bank mechanics; every decision is returned synchronously in the HTTP response.

### 2.3 Grader HTTP Status Handling (Problem Statement §5.1)

| Service Reply | Grader Treatment |
| :--- | :--- |
| **HTTP `200`** with valid JSON body | Compared field-by-field against expected response (status, `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and each graded entry in `facts`). |
| **HTTP `400` or `409`** with `{"error": "<CODE>"}` | Passes **only** if the expected answer is that exact HTTP status and error code (Section 6). |
| **HTTP `422`** with `{"error": "COMPILATION_FAILED"}` | Allowed **only** on `SESSION_START` and `RULES_UPDATE` (Rule Language §1.8). Never the expected answer — that event's own checks fail, the event **does** consume its `seq`, and the night continues. |
| **Any other HTTP status**, or non-JSON body | Every check on that event fails. |
| **No response within 8 seconds** | Timeout. Every check on that event fails, and in grader tracking the timed-out event has no effect on your money. |
| **Server down or unreachable** | Every check fails until the service recovers. No reruns. |

---

## 3. Event Types & Decision Classification (All 15 Event Types)

> **Important Finding on Event Type Count**: Although the prompt mentions 14 event types, `Problem Statement §7.3` (pages 8–9) actually defines **15 event types** (`14` rows on page 8 plus `TRANSFER` at the top of page 9). Specifically, there are **12 domain/rule-keyword event types** (listed in `Rule Language §2`, page 9) plus **3 session/ruleset lifecycle control event types** (`SESSION_START`, `RULES_UPDATE`, `SESSION_END`) = **15 total event types**.
>
> **Crucial Distinction**: Not every event receives a fraud evaluation or money decision. Only the **4 money-out event types** can enter the fraud rule engine, **2 money-in event types** are unconditionally credited and approved without rule evaluation, and the remaining **9 non-money event types** always return a plain `ACK` (Problem Statement §8.2, §10.1, §10.2).

### 3.1 Master Event Type Matrix (Problem Statement §7.3, §8.2, §10.1, §10.2)

| # | `type` | Category | Reaches Rule Engine? | Valid `decision` Values | Required Fields (in addition to 5 envelope fields) | Optional Fields |
| :- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `SESSION_START` | Non-money (Control) | No | `"ACK"` | `config` | — |
| 2 | `RULES_UPDATE` | Non-money (Control) | No | `"ACK"` | `rules` | — |
| 3 | `SESSION_END` | Non-money (Control) | No | `"ACK"` | *(none)* | — |
| 4 | `LOGIN` | Non-money (Telemetry) | No | `"ACK"` | `customer`, `device_id`, `geo`, `success` | — |
| 5 | `SIM_SWAP` | Non-money (Telemetry) | No | `"ACK"` | `customer` | — |
| 6 | `DEVICE_CHANGE` | Non-money (Telemetry) | No | `"ACK"` | `customer`, `old_device_id`, `new_device_id` | — |
| 7 | `PASSWORD_RESET` | Non-money (Telemetry) | No | `"ACK"` | `customer`, `device_id`, `method` | — |
| 8 | `BENEFICIARY_ADD` | Non-money (Telemetry) | No | `"ACK"` | `customer`, `beneficiary` | — |
| 9 | `ANALYST_VERDICT` | Non-money (Resolution) | No | `"ACK"` | `ref_seq`, `verdict` | — |
| 10 | `SALARY_CREDIT` | **Money-In** | No (Step 1 exit) | `"APPROVE"` | `customer`, `account_id`, `amount`, `source` | — |
| 11 | `REMITTANCE_IN` | **Money-In** | No (Step 1 exit) | `"APPROVE"` | `customer`, `account_id`, `amount`, `source_country` | — |
| 12 | `TRANSFER` | **Money-Out** | Yes (if Steps 2–3 pass) | `"APPROVE"`, `"HOLD"`, `"DECLINE"` | `customer`, `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty` | `memo` (absent, `null`, or `string`) |
| 13 | `MFS_CASHOUT` | **Money-Out** | Yes (if Steps 2–3 pass) | `"APPROVE"`, `"HOLD"`, `"DECLINE"` | `customer`, `account_id`, `amount`, `agent_id`, `geo` | `memo` (absent, `null`, or `string`) |
| 14 | `CARD_TXN` | **Money-Out** | Yes (if Steps 2–3 pass) | `"APPROVE"`, `"HOLD"`, `"DECLINE"` | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` | — |
| 15 | `BILL_PAY` | **Money-Out** | Yes (if Steps 2–3 pass) | `"APPROVE"`, `"HOLD"`, `"DECLINE"` | `customer`, `account_id`, `amount`, `biller_category` | — |

---

## 4. Request Schemas (Problem Statement §7)

Every request to `POST /decide` is a single JSON object containing the **envelope** plus type-specific fields.
- **Extra/Unknown Fields Rule (§7.2)**: *"Fields that are not listed in this document may appear on any event. Ignore them."*
- **Nullability Rule (§7.3, §7.6, §8.4)**: Every listed field for an event type is **required and must not be `null`**, with **only two exceptions**:
  1. `memo` (on `TRANSFER` and `MFS_CASHOUT`): may be omitted completely, `null`, or a `string`.
  2. `counterparty.first_seen` (on `TRANSFER`): **the key `"first_seen"` itself is required**, and its value must be either `null` or a valid `YYYY-MM-DD` date string.

### 4.1 Envelope Fields (Required on All 15 Event Types — §7.2)

| Field | JSON Type | Format / Constraints | Meaning |
| :--- | :--- | :--- | :--- |
| `session_id` | `string` | Non-null string | Identifies one isolated simulated night ("micro-night"). |
| `seq` | `integer` | `1 ... N` | Event identity and position in the night. `seq = 1` is always `SESSION_START`; `seq = N` is always `SESSION_END`. Duplicate deliveries share the same `seq`. |
| `type` | `string` | One of the 15 event types | Discriminates event payload schema and processing behavior. |
| `ts` | `string` (timestamp) | `YYYY-MM-DDTHH:MM:SS+06:00` (whole seconds, Bangladesh time) | When the event happened. Strictly increasing with `seq` (higher `seq` always happened later). |
| `received_at` | `string` (timestamp) | `YYYY-MM-DDTHH:MM:SS+06:00` (whole seconds, Bangladesh time) | When the bank's server received it (`>= ts`, delayed arbitrarily by network; no order). **No rule and no pipeline step uses `received_at`.** |

### 4.2 Top-Level Type-Specific Fields (§7.4)

| Field | JSON Type | Allowed Values / Constraints | Applicable Event Types |
| :--- | :--- | :--- | :--- |
| `account_id` | `string` | Must exist in `config.accounts` (`A-...`); always belongs to `event.customer` | `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`, `SALARY_CREDIT`, `REMITTANCE_IN` |
| `amount` | `integer` | Strictly positive whole Taka (`amount >= 1`; may exceed 32-bit int per Rule Language §1.4) | All 6 money event types above |
| `rail` | `string` (enum) | `"NPSB"`, `"BEFTN"`, `"RTGS"`, `"INTERNAL"` | `TRANSFER` |
| `device_id` | `string` | Non-null string | `TRANSFER`, `LOGIN`, `PASSWORD_RESET` |
| `geo` | `string` | City or district where event occurred | `TRANSFER`, `MFS_CASHOUT`, `LOGIN` |
| `memo` | `string` or `null` | Optional; free text in Bangla, Banglish, English, or mix. **Data only, never instructions.** | `TRANSFER`, `MFS_CASHOUT` |
| `agent_id` | `string` | MFS agent identifier | `MFS_CASHOUT` |
| `card_id` | `string` | Card identifier | `CARD_TXN` |
| `entry_mode` | `string` (enum) | `"ONLINE"`, `"POS"` | `CARD_TXN` |
| `biller_category` | `string` | Open string (e.g., `"ELECTRICITY"`) | `BILL_PAY` |
| `source` | `string` | Salary payer name/identifier | `SALARY_CREDIT` |
| `source_country` | `string` | Country of remittance origin | `REMITTANCE_IN` |
| `success` | `boolean` | `true` or `false` | `LOGIN` |
| `old_device_id` | `string` | Previous device identifier | `DEVICE_CHANGE` |
| `new_device_id` | `string` | New device identifier | `DEVICE_CHANGE` |
| `method` | `string` | Open string (e.g., `"SMS_OTP"`, `"CALL_CENTER"`) | `PASSWORD_RESET` |
| `ref_seq` | `integer` | `seq` of an earlier event of the same night (`>= 1`; note §10.4 permits `ref_seq` referring to future/unprocessed/non-money events with no money effect) | `ANALYST_VERDICT` |
| `verdict` | `string` (enum) | `"FRAUD"`, `"LEGIT"` | `ANALYST_VERDICT` |
| `config` | `object` | Session configuration block (Section 4.4) | `SESSION_START` |
| `rules` | `object` | Complete replacement ruleset block (Section 4.5) | `RULES_UPDATE` |

### 4.3 Nested Entity Blocks (§7.5, §7.6)

#### `customer` Block (Required on all events except `SESSION_START`, `RULES_UPDATE`, `SESSION_END`, `ANALYST_VERDICT`)
A customer's profile never changes within a night, though repeated on every customer event. Each customer owns **exactly one** account.

| Field | JSON Type | Allowed Values / Constraints |
| :--- | :--- | :--- |
| `id` | `string` | Customer identifier (`C-...`) |
| `segment` | `string` (enum) | `"STUDENT"`, `"SALARIED"`, `"BUSINESS"`, `"ELDERLY"`, `"EXPAT_FAMILY"`, `"GENERAL"` |
| `age_band` | `string` (enum) | `"18-25"`, `"26-35"`, `"36-45"`, `"46-59"`, `"60+"` |
| `account_age_days` | `integer` | Days since account opened (`>= 0`) |
| `last_active_days` | `integer` | Days since last activity before tonight (`>= 0`) |
| `avg_monthly_out` | `integer` | Average monthly outgoing Taka (`>= 0`; explicitly **can be `0`**) |
| `home_geo` | `string` | Customer's usual city or district |

#### `counterparty` Block (Required on `TRANSFER`)

| Field | JSON Type | Allowed Values / Constraints |
| :--- | :--- | :--- |
| `account_id` | `string` | Payee account (`A-...` at Byte City Bank or `X-...` external). On `rail == "INTERNAL"`, **must** be an `A-...` account present in `config.accounts`. |
| `bank` | `string` | Payee's bank |
| `name` | `string` | Payee's name (free text) |
| `first_seen` | `string` (date) or `null` | `YYYY-MM-DD` date when customer first paid this payee, or `null` if never. **Key is required.** |

#### `beneficiary` Block (Required on `BENEFICIARY_ADD`)

| Field | JSON Type | Allowed Values / Constraints |
| :--- | :--- | :--- |
| `account_id` | `string` | Account added as beneficiary |
| `bank` | `string` | Beneficiary's bank |
| `name` | `string` | Beneficiary's name |

#### `merchant` Block (Required on `CARD_TXN`)

| Field | JSON Type | Allowed Values / Constraints |
| :--- | :--- | :--- |
| `id` | `string` | Merchant identifier |
| `category` | `string` | Open string (e.g., `"GROCERY"`) |
| `country` | `string` | Open string (e.g., `"BD"`) |

### 4.4 `config` Block on `SESSION_START` (§7.7)

| Field | JSON Type | Constraints / Meaning |
| :--- | :--- | :--- |
| `night_start` | `string` (timestamp) | `YYYY-MM-DDTHH:MM:SS+06:00` |
| `night_end` | `string` (timestamp) | `YYYY-MM-DDTHH:MM:SS+06:00` |
| `hold_capacity_per_hour` | `integer` | Maximum final `HOLD` decisions allowed per Dhaka clock hour (`>= 0`) |
| `gap_timeout_ms` | `integer` | Milliseconds to wait for a missing `seq` (`1500` in every night per §6.2) |
| `accounts` | `array<object>` | List of `{ "account_id": string, "customer_id": string, "balance": integer }` giving every `A-` account of the night and its opening balance |
| `rules` | `object` (ruleset) | Initial live ruleset from the start of the night (Section 4.5) |

### 4.5 `rules` Block (Inside `SESSION_START.config.rules` and `RULES_UPDATE.rules` — Rule Language §1.1, §1.2)
Per Rule Language §1.1: *"Rulesets from the grader are always well-formed: exactly these fields, valid values, at most 5 levels of nesting, and texts that follow Section 1.7. You never need to validate a ruleset."*

```json
{
  "version": "R-1",
  "default": {
    "decision": "APPROVE",
    "reason": "NONE"
  },
  "rules": [
    {
      "id": "R-ATO-02",
      "priority": 10,
      "enabled": true,
      "text": "If the customer's SIM was swapped 60 minutes ago or less, ..."
    }
  ]
}
```

---

## 5. Response Schemas (Problem Statement §8)

Enum values must match **exact uppercase with underscores**. Unlisted extra fields in responses are ignored by the grader, while all graded fields are compared strictly.

### 5.1 Non-Money Events (All 9 ACK Event Types — §8.2)
Every valid non-money event (`SESSION_START`, `RULES_UPDATE`, `SESSION_END`, `LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`) returns HTTP `200` with:

```json
{
  "decision": "ACK",
  "reason_codes": ["NONE"],
  "matched_rules": [],
  "actions": []
}
```
*(Verified identically across deliveries `seq` 1, 2, 3, 4, 5, and 7 in `Night_Watch_Night_0.json`.)*

### 5.2 Money-In Events (`SALARY_CREDIT`, `REMITTANCE_IN` — §8.1, §8.2, §10.2 Step 1)
Money-in events bypass the rule engine (do not reach Step 4) and return HTTP `200` with:

```json
{
  "decision": "APPROVE",
  "reason_codes": ["NONE"],
  "matched_rules": [],
  "actions": [],
  "balance_after": 95000,
  "explanation": "Credited incoming salary/remittance."
}
```
*(Per §8.2: responses that did not reach the rule engine may omit `facts` or send `{}`.)*

### 5.3 Money-Out Events Declined Pre-Rules (Pipeline Steps 2 & 3 — §8.2, §10.2)
When declined due to `ACCOUNT_FROZEN` (Step 2) or `INSUFFICIENT_FUNDS` (Step 3), rules are **not** evaluated:

```json
{
  "decision": "DECLINE",
  "reason_codes": ["ACCOUNT_FROZEN"],
  "matched_rules": [],
  "actions": [],
  "balance_after": 65000,
  "explanation": "Account A-113 is frozen."
}
```
*(Or `"reason_codes": ["INSUFFICIENT_FUNDS"]` for Step 3; `facts` omitted or `{}`.)*

### 5.4 Money-Out Events Reaching the Rule Engine (Pipeline Steps 4–7 — §8.1, §8.2, §10.2)
Returns HTTP `200` with all 7 fields:

```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  },
  "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: ..."
}
```

### 5.5 Response Field Rules (§8.2, §8.3)

| Field | Type | Specification |
| :--- | :--- | :--- |
| `decision` | `enum` | `"APPROVE"`, `"HOLD"`, or `"DECLINE"` for money-out; `"APPROVE"` for money-in; `"ACK"` for all other events. |
| `reason_codes` | `array<string>` | Reason codes from matched rules, or one system code from the pipeline, or `[default.reason]` when no rule matches. **Order matters.** `["NONE"]` when there is nothing to report. |
| `matched_rules` | `array<string>` | Rule `id`s of matched rules **in evaluation order**. `[]` if no rule matched or rules were not evaluated. Unchanged at Step 5 even if `HOLD` becomes `APPROVE` (`HOLD_CAPACITY_EXCEEDED`). |
| `actions` | `array<object>` | `[]`, or `[{"type": "FREEZE", "account_id": "<account_id>"}]` when final decision is `DECLINE` and any matched `DECLINE` rule has `"freeze": true` (Step 6). Note: if an account was *already* frozen earlier, subsequent events exit at Step 2 with `actions: []`. |
| `balance_after` | `integer` | Available balance of `event.account_id` **after** applying this event's money effect. Required on money events; omit or `null` on non-money events. |
| `facts` | `object` | Required on every response that **reached the rule engine** (Step 4). Must contain the computed value of **every `f.*` feature and every built-in fact read by any `enabled: true` rule of the live ruleset**, with `null` for missing values. **Must NOT echo** `event.*` fields, disabled rules' facts, or unreferenced features. Undefined names not in the keyword table are ungraded (`null` or omitted). Omit or `{}` when Step 4 was not reached. |
| `explanation` | `string` | Required on **every money event**. Human-readable summary faithful to the rules/facts; **not scored**. |

### 5.6 Complete Reason Code Catalog (§8.3)

| Category | Code | Meaning |
| :--- | :--- | :--- |
| **Fraud Families** *(set by rules)* | `ACCOUNT_TAKEOVER` | Attacker took control of the account and is moving money out. |
| | `MULE_ACTIVITY` | Account is receiving and passing on stolen money. |
| | `SOCIAL_ENGINEERING_SCAM` | Real customer tricked by criminal into sending money. |
| | `CARD_TESTING` | Stolen card probed with small charges before larger ones. |
| | `DORMANT_REACTIVATION` | Long-inactive account suddenly woken up and emptied. |
| | `NONE` | Nothing to report. |
| **System Codes** *(set by pipeline only, never by rules)* | `ACCOUNT_FROZEN` | Source account (`account_id`) is frozen (Step 2). |
| | `INSUFFICIENT_FUNDS` | Source account's available balance `< amount` (Step 3). |
| | `HOLD_CAPACITY_EXCEEDED` | Rules decided `HOLD`, but this Dhaka clock hour's analyst hold capacity was already exhausted (Step 5). |

---

## 6. Validation & Error Conditions (Problem Statement §8.4)

Every error response has HTTP status `400`, `409`, or `422` and exact JSON body:
```json
{"error": "<CODE>"}
```
Both HTTP status and `error` code are graded.

### 6.1 Complete Error Catalog

| HTTP Status | `error` Code | Trigger Condition | State / Sequence Impact |
| :- | :--- | :--- | :--- |
| `400` | `MALFORMED_JSON` | Request body is not valid JSON, or top-level JSON value is not a JSON object (`{...}`). | **No state change.** Not stored, not added to history, does **not** consume `seq` (grader may later send a valid event with that `seq`, or never). |
| `400` | `MISSING_FIELD` | Any required field (envelope, top-level for `type`, or inside required nested blocks `customer`, `counterparty`, `beneficiary`, `merchant`, `config`, `config.accounts[*]`, `rules`) is absent, or present with value `null` (except `memo` which may be absent/`null`, and `counterparty.first_seen` whose key is required but value may be `null`). | **No state change.** Does not consume `seq`. |
| `400` | `UNKNOWN_TYPE` | `type` is a string that is not one of the 15 defined event types. | **No state change.** Does not consume `seq`. |
| `400` | `INVALID_FIELD` | Any field has the wrong JSON type (strict typing: booleans are not integers, floats/strings are not integers) or an impossible domain value: `amount <= 0`, non-integer `amount`/`seq`/`ref_seq`/account fields, `seq < 1`, `SESSION_START` with `seq != 1`, negative `account_age_days`/`last_active_days`/`avg_monthly_out`/`hold_capacity_per_hour`/`gap_timeout_ms`, unknown enum value (`rail`, `entry_mode`, `verdict`, `customer.segment`, `customer.age_band`), malformed `YYYY-MM-DDTHH:MM:SS+06:00` timestamp, malformed `YYYY-MM-DD` `counterparty.first_seen`, non-string `memo` when non-null, etc. | **No state change.** Does not consume `seq`. |
| `400` | `UNKNOWN_SESSION` | `type != "SESSION_START"` and `session_id` has not had a `SESSION_START`. | **No state change.** Does not consume `seq`. |
| `400` | `UNKNOWN_ACCOUNT` | On any money event, `account_id` is not in `config.accounts`; OR on a `TRANSFER` with `rail == "INTERNAL"`, `counterparty.account_id` is not in `config.accounts`. | **No state change.** Does not consume `seq`. |
| `409` | `PAYLOAD_MISMATCH` | An event arrives with a `seq` that you already have (already processed or currently buffered) in this `session_id`, but with a different payload. | **No state change.** Original stored response/state remains untouched. |
| `409` | `STALE_SEQ` | An event arrives after the night has already moved past its `seq` without it (its gap timed out and its slot was given up). | **No state change.** Event is NOT processed and NOT added to history. |
| `422` | `COMPILATION_FAILED` | Allowed **only** on a valid `SESSION_START` or `RULES_UPDATE` when its natural-language ruleset cannot be compiled (Rule Language §1.8). Never the expected answer. | **Consumes `seq`!** Stored under `seq` (duplicates replay the same `422`). On failed `SESSION_START`, session exists with `config` and `accounts` but no rules (all Step 4 events get `default`). On failed `RULES_UPDATE`, previous ruleset stays in force. |

> **Single-Fault Guarantee (§8.4)**: *"Each invalid test event has **exactly one** problem."*

### 6.2 Duplicate Delivery (Idempotency — Problem Statement §6, §8.4, Rule Language §1.8)
- When an event arrives with the **same `session_id`, same `seq`, and same payload** as an already-received event:
  - Return **the exact same HTTP status and JSON response** given to that `seq` the first time — **even if `RULES_UPDATE`, account balances, freezes, or holds have changed since** (including replaying `422 {"error":"COMPILATION_FAILED"}` if the first delivery returned `422`).
  - Do **not** re-apply any ledger effect, hold capacity deduction, freeze, or analyst verdict, and do **not** add a second copy to night history.

---

## 7. Banking Mechanics (Problem Statement §10)

### 7.1 Accounts & Available Balance (§10.1)
- Every `A-...` account starts the session with its `balance` in `SESSION_START.config.accounts`.
- **Available Balance invariant**:
  $$\text{available\_balance} = \text{opening\_balance} + \sum \text{credits} - \sum \text{approved\_debits} - \sum \text{open\_reserved\_holds}$$
- Money effects:
  - **Money-In (`SALARY_CREDIT`, `REMITTANCE_IN`)**: Always `APPROVE`; immediately credits `amount` to `account_id`, **even if `account_id` is frozen**.
  - **Money-Out `APPROVE`**: Immediately debits `amount` from `account_id`. If `type == "TRANSFER"` and `rail == "INTERNAL"`, immediately credits `amount` to `counterparty.account_id` (even if the receiving account is frozen).
  - **Money-Out `HOLD`**: Reserves `amount` from `account_id` (lowering `account_id`'s available balance immediately). On an `INTERNAL` transfer, the receiving `counterparty.account_id` is **not** credited while held.
  - **Money-Out `DECLINE`**: Zero effect on any balance.

### 7.2 The 7-Step Decision Pipeline for Valid, New Money Events (§10.2)
Non-money events skip this pipeline completely (after applying their control/verdict state transition and recording in history, they return `ACK`). Every valid, non-duplicate money event executes Steps 1–7 in strict order; Steps 1, 2, or 3 terminate the pipeline early (storing the response and appending the event to history), whereas Step 4 always flows through Steps 5, 6, and 7:

1. **Money coming in**: If `SALARY_CREDIT` or `REMITTANCE_IN`, credit `amount` to `account_id`; respond `APPROVE` with `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`, `balance_after`, `explanation`. Do not run rules. Store under `seq` and end.
2. **Frozen account**: If `account_id` is frozen, respond `DECLINE` with `reason_codes: ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`, `balance_after` (unchanged), `explanation`. Do not run rules. Store under `seq` and end.
3. **Funds**: If `account_id`'s available balance `< amount`, respond `DECLINE` with `reason_codes: ["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`, `balance_after` (unchanged), `explanation`. Do not run rules. Store under `seq` and end. *(Note: `available_balance == amount` passes Step 3.)*
4. **Rule engine**: Compute required built-in facts and `f.*` features for `enabled: true` rules of the live ruleset, and evaluate rules in `(priority ASC, id ASC)` order (Rule Language §1).
5. **Hold capacity**: If Step 4 produced `decision == "HOLD"` and the analyst hold capacity for this event's Dhaka clock hour is already exhausted (`used_holds_in_hour >= config.hold_capacity_per_hour`):
   - `decision` becomes `"APPROVE"`.
   - `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`.
   - `matched_rules` **does not change**.
6. **Freeze**: If the final `decision` is `"DECLINE"` and **any matched `DECLINE` rule** has `"freeze": true`:
   - `actions = [{"type": "FREEZE", "account_id": "<account_id>"}]`.
   - Mark `account_id` frozen for the remainder of the night.
   - Otherwise `actions = []`.
7. **Apply and store**: Apply the final money effect (`APPROVE` debit [+ internal credit], `HOLD` reservation + increment hour's hold counter, or `DECLINE` no-op), set `balance_after` to `account_id`'s resulting available balance, record the event in session history, and store the response under `seq`.

### 7.3 HOLD & Analyst Hourly Capacity (§10.3)
- Analysts can take at most `config.hold_capacity_per_hour` holds in **each hour by the Dhaka clock (`UTC+06:00`)** in which the held events happened (`ts` date + hour `00..23`, e.g., `2026-12-10T23`).
- **Only final `HOLD` decisions** consume capacity; a `HOLD` converted into `APPROVE` at Step 5 does not.
- **Capacity never comes back** during that clock hour, even if an `ANALYST_VERDICT` resolves an earlier hold within the same hour.

### 7.4 Analyst Verdicts (§10.4)
When an `ANALYST_VERDICT` (`ref_seq`, `verdict`) is processed at its `seq`:
1. **Hold Resolution (Money Effect)**:
   - Applies **only if** `ref_seq` was already processed in this night, its **final stored decision** was `"HOLD"`, and that hold is **still open**:
     - `verdict == "FRAUD"` (**released**): Returns the reserved `amount` to the sender's `account_id` available balance (`available_balance += ref_event.amount`) and closes the hold.
     - `verdict == "LEGIT"` (**captured**): Finalizes the debit (sender's available balance is unchanged because the reservation already deducted `amount`), closes the hold, and **if `ref_event` was an `INTERNAL` `TRANSFER`**, immediately credits `ref_event.amount` to `ref_event.counterparty.account_id`.
   - In **every other case** (`ref_seq` was not a `HOLD`, was converted to `APPROVE` at Step 5, was already resolved by an earlier verdict, was never processed/dropped, is still in the future `ref_seq > current_seq`, or was not a money event): **zero money effect**.
2. **Confirmed Fraudster Payee Tagging**:
   - If `verdict == "FRAUD"` and `ref_seq` refers to an already-processed `TRANSFER` event — **whatever decision you made on that transfer (`APPROVE`, `HOLD`, or `DECLINE`)** — its `counterparty.account_id` is permanently marked as a confirmed fraudster for the rest of this session (`counterparty.confirmed_fraud = true` on all subsequent `TRANSFER` events in this session to that `counterparty.account_id`).
   - A repeated verdict on the same `ref_seq` changes nothing further.
3. **Response**: Always HTTP `200` `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.

### 7.5 Account Freeze (§10.5)
- Triggered only at Step 6 when a money-out event's final decision is `DECLINE` and at least one matched `DECLINE` rule specifies `"freeze": true`.
- Every subsequent money-out event from that `account_id` is declined at Step 2 (`["ACCOUNT_FROZEN"]`) without running rules.
- Incoming money (`SALARY_CREDIT`, `REMITTANCE_IN`, and incoming credits from `INTERNAL` transfers) is **unaffected** and continues to credit normally.
- Lasts for the rest of the night (`session_id`) and **cannot be undone**.

---

## 8. Scoring & Ranking (Problem Statement §6.1, §11)

### 8.1 The Nine Scoring Dimensions (100 Marks Total)
Each graded field of each response on hidden nights is **one check**: HTTP status / error code, `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and **each individual key-value inside `facts`**. Every check belongs to **exactly one** dimension:

| # | Dimension | Marks | Formula |
| :- | :--- | :-: | :--- |
| 1 | **Facts & features** | **18** | $\text{Marks} \times \frac{\text{checks passed in dimension}}{\text{total checks in dimension}}$ |
| 2 | **Rule engine** | **14** | Same proportional ratio |
| 3 | **Concurrency** | **12** | Same proportional ratio |
| 4 | **Out-of-order handling** | **12** | Same proportional ratio |
| 5 | **Consequences (Taka)** | **12** | Average night Taka score over fraud nights $\times 12$ (Section 8.2) |
| 6 | **Ledger** | **10** | Same proportional ratio |
| 7 | **Idempotency** | **9** | Same proportional ratio |
| 8 | **Validation** | **7** | Same proportional ratio |
| 9 | **Isolation** | **6** | Same proportional ratio |
| | **Total** | **100** | Sum of all 9 dimensions |

### 8.2 Key Grading Properties (§6.1, §11, §11.1)
- **Graded against your own night**: After a wrong answer, your night's ledger/state diverges (and attackers whose attack succeeded may return later in the same night — §6.1). Every subsequent answer is compared against what a **correct service would answer given your earlier answers**, so a single mistake does not cascade-fail every later `balance_after` check. Duplicates must still repeat your own first answer.
- **Rules graded by effect**: No separate mark for AST representation; mistranslating English loses marks wherever it alters `decision`, `reason_codes`, `matched_rules`, `actions`, or `facts` (and causes downstream fraud consequences).
- **Per-night independence**: Each night (`session_id`) is completely isolated and scored independently.
- **Taka Saved & Consequence Marks (§11.1)**:
  On every hidden night containing fraud:
  $$\text{Saved} = (\text{Taka of fraud held or declined}) - 1.5 \times (\text{Taka of legitimate payments held or declined})$$
  $$\text{Night Taka Score} = \min\left(1, \max\left(0, \frac{\text{Saved}_{\text{you}}}{\text{Saved}_{\text{correct service}}}\right)\right)$$
  $$\text{Consequence Marks} = 12 \times \text{Average}(\text{Night Taka Score over fraud nights})$$
  - Declining everything scores `0`.
  - **Enforcing the official ruleset exactly always scores `1.0` (`12/12`)**, even on nights where the desk's rules miss fraud or hold an honest customer (as seen in Night 0 `P-03`, where `saved_reference = -22500.0` and `saved_if_answered = -22500.0`). Never invent extra fraud checks.

### 8.3 Tie-Breaking & Final Ranking (§11.2)
1. **Total score** (out of 100 marks).
2. **Total Taka saved** across evaluation nights.
3. **Explanation video** (human review for ties only).

---

## 9. Identified Specification Ambiguities & Edge-Case Analysis

In keeping with strict engineering discipline (*identify ambiguities rather than silently guessing*), the following areas are underspecified or require explicit interpretation choices across the two PDFs:

1. **Multi-Rule Match Aggregation (`stop: false`) for `decision` and `reason_codes`**:
   - *What is explicit*: Rules are sorted by `(priority ASC, id ASC)`. Disabled rules are skipped. When `stop: true` matches, evaluation stops. When `stop: false` matches, evaluation continues. `matched_rules` lists all matched rule IDs in evaluation order. Step 6 checks whether *"the final decision is `DECLINE` and any matched `DECLINE` rule has `"freeze": true`"*.
   - *What is omitted in both PDFs*: Neither PDF explicitly states how `decision` is chosen if two rules with **different** decisions both match (e.g., Rule A says `HOLD, stop: false` and Rule B says `DECLINE` or `APPROVE`), nor whether `reason_codes` deduplicates repeated fraud family codes or strips `"NONE"` when paired with a non-`"NONE"` code.
   - *Analysis & Recommended Resolution* (detailed further in `docs/rule-language.md` §7):
     - **Decision Precedence**: Severity ordering `DECLINE > HOLD > APPROVE` aligns with banking risk semantics (why Night 0 `R-ATO-03` says *"hold it for the analysts..., and keep checking the rest"* — continuing allows either another `HOLD` rule to attach an additional fraud family or a subsequent `DECLINE` rule to escalate to `DECLINE`, whereas allowlist `APPROVE` rules use `stop: true`).
     - **Reason Codes**: Collect `rule.then.reason` from matched rules in evaluation order, deduplicate while preserving first-seen order, and omit `"NONE"` if at least one non-`"NONE"` fraud family matched (returning `["NONE"]` only if all matched rules had `"NONE"`, or no rule matched and `default.reason == "NONE"`).

2. **`facts` Set When an Earlier Rule Stops Evaluation (`stop: true`)**:
   - *What is explicit*: Problem Statement §8.2 states: *"Every response that reached the rule engine carries the value of **every feature and every built-in fact that an enabled rule of the live ruleset reads**, computed for this event, with `null` for a missing value. Do not echo `event.*` fields, disabled rules' facts, or features no rule reads."*
   - *Subtlety*: Does *"that an enabled rule of the live ruleset reads"* mean the **static union** across all `enabled: true` rules in the active ruleset, even if an earlier priority rule matched with `stop: true` (or short-circuited inside `all`/`any`)?
   - *Analysis*: Yes — §8.2 explicitly defines the excluded sets (`event.*`, disabled rules' facts, and features *no* rule reads) without excluding enabled rules skipped after `stop: true` or short-circuited boolean branches (confirmed in Night 0 `seq: 6` where `R-ATO-02` failed but all its built-in/feature facts were still emitted alongside `R-ATO-03`'s facts). Computing the static union over all `enabled: true` rules of the live ruleset matches the literal wording of §8.2.

3. **Payload Comparison Scope for Duplicate vs `409 PAYLOAD_MISMATCH`**:
   - *What is explicit*: §6 says *"same `seq`, same payload"*; §7.2 says *"Fields that are not listed in this document may appear on any event. Ignore them."*
   - *Subtlety*: Could a duplicate delivery carry different unlisted extra fields or different JSON key ordering?
   - *Analysis*: JSON object equality must be key-order-independent. Comparing canonicalized documented fields for that event `type` (plus envelope fields `session_id`, `seq`, `type`, `ts`, `received_at`, while ignoring undocumented extra fields per §7.2) strictly obeys both §6 and §7.2.

4. **Multi-Gap Timeout Timing**:
   - *What is explicit*: `gap_timeout_ms = 1500` ms; HTTP timeout = `8000` ms; wave stagger `<= 100` ms.
   - *Subtlety*: If multiple consecutive events (`seq = 3` and `seq = 4`) are lost before `seq = 5` arrives, waiting `1500 ms` sequentially per slot could exceed `8000 ms` if `>= 6` consecutive slots were dropped (`6 * 1.5 s = 9 s`).
   - *Analysis*: Assigning each missing slot `s < arrived_seq` a deadline of `first_jumped_at + gap_timeout_ms` gives every missing slot a full 1500 ms wait after a later event proves the stream moved past `s`, while keeping worst-case wait bounded to ~1.5 s.

5. **Validation Edge Cases Under the Single-Fault Guarantee**:
   - `type` as non-string (e.g., `type: 123`): `INVALID_FIELD` (wrong JSON type per §7.2/§8.4) vs `UNKNOWN_TYPE` (string not in known event types).
   - Cross-field invariants (`account_id` belonging to `event.customer.id` in `config.accounts`, `INTERNAL` transfer self-transfer `counterparty.account_id == account_id`, `ts` strictly increasing with `seq`): §7.2–7.5 state these as data invariants, while §8.4 guarantees *"Each invalid test event has **exactly one** problem."* Validating `account_id` customer ownership and `ts` format cleanly while treating `UNKNOWN_ACCOUNT` specifically for missing `account_id` / internal `counterparty.account_id` in `config.accounts` prevents misclassifying `UNKNOWN_ACCOUNT` vs `INVALID_FIELD`.
