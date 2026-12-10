# Night Watch — Verification & Test Plan

> **Source Verification**: Every Night 0 delivery, wave instruction, timestamp, fact calculation, and expected HTTP status/body below has been verified line-by-line against `Problem Set/Night_Watch_Night_0.json` (Night `P-03`, session `S-014`).

---

## 1. Night 0 (`P-03`, Session `S-014`) Complete Delivery Mapping

### 1.1 Night 0 Top-Level Simulation Metadata
- **`night`**: `"P-03"`, **`path`**: `"main"`
- **`waves`**: `[{"kind": "ooo", "order": [4, 3]}]`
  - **Crucial Replay Note**: Although `deliveries[2]` lists `seq: 3` and `deliveries[3]` lists `seq: 4` in sequence order in the JSON array, both carry `"wave": "ooo", "block": 0`. Per `waves[0].order = [4, 3]` (and matching `received_at`: `seq 4` at `23:05:04` vs `seq 3` at `23:06:10`), the grader transmits **`seq: 4` first and `seq: 3` second** concurrently (staggered `<= 100 ms`). Our `pytest` Night 0 harness must test **both** concurrent out-of-order wave transmission `[4, 3]` and sequential checks.
- **Taka Saved Verification**:
  - `saved_reference = -22500.0`, `saved_if_answered = -22500.0`, `night_taka = null`.
  - Why `-22500.0`? `seq: 6` is a `15000` Taka transfer with no subsequent `FRAUD` verdict (`0 - 1.5 * 15000 = -22500.0`), demonstrating Problem Statement §11.1: enforcing the live ruleset accurately matches `saved_reference` (`100%` match).

### 1.2 All Seven Night 0 Deliveries Mapped End-to-End

| JSON Idx | Grader Send Order | `seq` | `wave` | `type` | `ts` (`+06:00`) | `received_at` (`+06:00`) | Key Input Payload & Internal Engine State Transition | Expected HTTP Status & Exact JSON Body |
| :-: | :-: | :-: | :-: | :--- | :--- | :--- | :--- | :--- |
| `0` | **1st** (alone, awaited) | `1` | `"seq"` | `SESSION_START` | `22:30:00` | `22:30:00` | Initializes `S-014`: `night_start=22:30:00`, `night_end=04:00:00 (+1d)`, `hold_capacity_per_hour=5`, `gap_timeout_ms=1500`, `accounts=[{A-113, C-113, balance: 80000}]`. Compiles ruleset `R-1` (`default: APPROVE/NONE`, rule `R-ATO-02` prio `10`, enabled `true`). Advances `next_seq -> 2`. | **`200`**<br>`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |
| `1` | **2nd** | `2` | `"seq"` | `LOGIN` | `22:40:00` | `22:40:02` | `customer=C-113`, `device_id="D-ff02"`, `geo="Dhaka"`, `success=false`. Appended to history (failed login #1 at `22:40:00`). Advances `next_seq -> 3`. | **`200`**<br>`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |
| `3` | **3rd** *(ooo block 0, sent 1st)* | `4` | `"ooo"` (`block: 0`) | `SIM_SWAP` | `23:05:00` | `23:05:04` | `customer=C-113`. Arrives while `next_seq == 3`! **Held in sequencer buffer** (deadline for slot `3` set to `+1500 ms`). Unblocked immediately after `seq: 3` finishes; records `SIM_SWAP` at `23:05:00` in history; advances `next_seq -> 5`. | **`200`**<br>`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |
| `2` | **4th** *(ooo block 0, sent 2nd)* | `3` | `"ooo"` (`block: 0`) | `LOGIN` | `23:03:00` | `23:06:10` | `customer=C-113`, `device_id="D-ff02"`, `geo="Dhaka"`, `success=false`. Arrives within `<= 100 ms` while `seq: 4` is waiting. Matches `next_seq == 3`; processed **before** `seq: 4` (failed login #2 at `23:03:00`); advances `next_seq -> 4` and wakes `seq: 4`. | **`200`**<br>`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |
| `4` | **5th** | `5` | `"seq"` | `RULES_UPDATE` | `23:10:00` | `23:10:00` | Replaces ruleset `R-1` with `R-2`:<br>• `R-ATO-02` (prio `10`, enabled `true`, `DECLINE` / `ACCOUNT_TAKEOVER`, `freeze: true`, `stop: true`)<br>• `R-ATO-03` (prio `20`, enabled `true`, `HOLD` / `ACCOUNT_TAKEOVER`, `freeze: false`, `stop: false` — newly reads `f.failed_logins_45m`). Advances `next_seq -> 6`. | **`200`**<br>`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |
| `5` | **6th** | `6` | `"seq"` | `TRANSFER` | `23:20:00` | `23:20:03` | `customer=C-113`, `account_id="A-113"`, `amount=15000`, `rail="NPSB"`, `device_id="D-ff02"`, `geo="Dhaka"`, `counterparty={X-771, Eastern Bank, Rakib Traders, first_seen: null}`, `memo="invest bonus"`.<br>• Steps 1–3 pass (`80000 >= 15000`).<br>• Step 4 facts across enabled `R-2` rules:<br>  - `f.mins_since_sim_swap`: `(23:20:00 - 23:05:00)//60 = 15`<br>  - `counterparty.is_new`: `first_seen is null -> true`<br>  - `f.out_count_10m`: outgoing of `A-113` in `[23:10, 23:20]` -> `0`<br>  - `f.failed_logins_45m`: failed logins of `C-113` in `[22:35, 23:20]` -> `seq 2 (22:40)` + `seq 3 (23:03)` = `2`<br>• `R-ATO-02` (`15<=60 and true and (15000>=50000 or 0>=1)`) -> `false`.<br>• `R-ATO-03` (`2>=2 and 15<=60`) -> `true` (`HOLD`, `ACCOUNT_TAKEOVER`, `stop: false`).<br>• Step 5: hour `2026-12-10T23` holds `0 < 5` -> `1/5` used, stays `HOLD`.<br>• Step 6: not `DECLINE` -> `actions: []`.<br>• Step 7: reserves `15000` -> `balance_after = 65000`. Advances `next_seq -> 7`. | **`200`**<br>`{"decision":"HOLD","reason_codes":["ACCOUNT_TAKEOVER"],"matched_rules":["R-ATO-03"],"actions":[],"balance_after":65000,"facts":{"f.mins_since_sim_swap":15,"counterparty.is_new":true,"f.out_count_10m":0,"f.failed_logins_45m":2},"explanation":"..."}` *(Note: `explanation` is required string, ungraded)* |
| `6` | **7th** | `7` | `"seq"` | `SESSION_END` | `23:30:00` | `23:30:00` | Marks session `S-014` ended at `seq = 7`. Advances `next_seq -> 8`. | **`200`**<br>`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` |

---

## 2. Comprehensive Edge-Case Test Catalog

### 2.1 Request Validation & Schema Edge Cases (`400` Family)
1. **Non-Object & Broken JSON (`400 MALFORMED_JSON`)**:
   - Truncated JSON `{"session_id": "S-1"`, empty body `""`, JSON array `[{}]`, JSON string `"hello"`, JSON number `42`, JSON `null`.
   - Verify status is **`400`** (never FastAPI's default `422`!).
2. **`counterparty.first_seen` Asymmetry (`400 MISSING_FIELD` vs `200` vs `400 INVALID_FIELD`)**:
   - `"first_seen"` key omitted from `counterparty` -> **`400 MISSING_FIELD`**.
   - `"first_seen": null` -> **Valid (`200`)** (`counterparty.is_new == true`, `counterparty.first_seen_days == null`).
   - `"first_seen": "2026-02-30"` or `"10-12-2026"` or `12345` -> **`400 INVALID_FIELD`**.
3. **`memo` Optionality & Empty String (`200` vs `400 INVALID_FIELD`)**:
   - `memo` key omitted on `TRANSFER` / `MFS_CASHOUT` -> **Valid (`200`)** (`event.memo` is missing).
   - `"memo": null` -> **Valid (`200`)** (`event.memo` is missing).
   - `"memo": ""` -> **Valid (`200`)** (`event.memo` is **present** per Rule Language §1.5; `is_missing` is `false`!).
   - `"memo": 999` or `"memo": ["x"]` -> **`400 INVALID_FIELD`**.
4. **Strict JSON Types — Python `bool`-is-`int` & Float Rejection (`400 INVALID_FIELD`)**:
   - `"amount": true`, `"seq": true`, `"account_age_days": false`, `"hold_capacity_per_hour": true` -> **`400 INVALID_FIELD`**.
   - `"amount": 100.0` or `"amount": "100"` or `"amount": 0` or `"amount": -50` -> **`400 INVALID_FIELD`**.
   - `"success": 1` or `"success": "true"` on `LOGIN` -> **`400 INVALID_FIELD`**.
5. **Timestamp Format Strictness (`400 INVALID_FIELD`)**:
   - UTC `Z` suffix (`2026-12-10T17:00:00Z`), wrong offset (`+00:00`), fractional seconds (`22:30:00.123+06:00`), or impossible date (`2026-11-31T22:30:00+06:00`) -> **`400 INVALID_FIELD`**.
6. **Unknown Extra Fields Ignored (§7.2)**:
   - Extra fields on top-level event (`"debug_trace": 123`) and inside `customer` / `merchant` -> **Ignored, valid `200`**; moreover, an extra `"geo": "Dhaka"` injected onto a `CARD_TXN` must **not** make `txn.geo_is_home` non-null!
7. **Account Scope on `TRANSFER` (`400 UNKNOWN_ACCOUNT`)**:
   - `rail: "NPSB"` with `counterparty.account_id: "X-999"` (not in `config.accounts`) -> **Valid (`200`)**.
   - `rail: "INTERNAL"` with `counterparty.account_id: "X-999"` or `"A-999"` (not in `config.accounts`) -> **`400 UNKNOWN_ACCOUNT`**.
   - Any money event (`SALARY_CREDIT`, `BILL_PAY`, etc.) with `account_id: "A-999"` (not in `config.accounts`) -> **`400 UNKNOWN_ACCOUNT`**.

### 2.2 Rule Language, Operators & Compiler Edge Cases
1. **Strict Type Mismatches in Conditions (§1.4)**:
   - `{"fact": "counterparty.is_new", "op": "eq", "value": 1}` -> **`false`** (even when `is_new` is `true`).
   - `{"fact": "counterparty.is_new", "op": "neq", "value": 1}` -> **`false`** (type mismatch yields `false` even on `neq`!).
   - `{"not": {"fact": "counterparty.is_new", "op": "neq", "value": 1}}` -> **`true`** (`not` flips `false` to `true`!).
   - `{"fact": "event.amount", "op": "in", "value": ["15000", true]}` -> **`false`**.
   - `{"fact": "event.amount", "op": "not_in", "value": ["15000", true]}` when `amount == 15000` -> **`true`** (present fact equals none of the elements).
2. **Missing Facts Across Operators (§1.4)**:
   - Missing fact (e.g., `event.memo` when `null`, or `f.tr_max_60m` with no prior transfers, or `event.merchant.country` on a `TRANSFER`) tested with `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` -> **ALL return `false`**!
   - Same missing fact tested with `is_missing` -> **`true`**.
   - `{"not": {"fact": "event.memo", "op": "neq", "value": "gift"}}` when `memo` is `null` -> inner leaf is `false`, outer `not` is **`true`**!
3. **Unicode NFC & Bangla `contains_any` (§1.4)**:
   - Decomposed (NFD) vs composed (NFC) Bangla characters (e.g., `য` + nukta `়` -> `য়`, or `ড` + `়` -> `ড়`) and mixed-case English/Banglish (`"URGENT বিকাশ CashOut"`) matched against `["বিকাশ", "urgent"]` -> **`true`**.
   - `contains_any` with `[""]` on `memo: "hello"` or `memo: ""` -> **`true`**; on `memo: null` -> **`false`**.
   - `contains_any` with `[]` -> **`false`**.
4. **Empty Condition Lists & Empty Value Lists (§1.3, §1.4, §1.7)**:
   - `{"all": []}` -> **`true`**; `{"any": []}` -> **`false`**.
   - `in: []` -> **`false`**; `not_in: []` -> **`true`** (if fact is present) / **`false`** (if fact is missing!).
5. **`> 32-bit` / `> 64-bit` Large Integers (§1.4)**:
   - Amounts and rule thresholds like `5000000000000` (`5 * 10^12`, `> 2^32`) and `10^20` (`> 2^63`) evaluate exact integer comparisons and `txn.amount_pct_of_monthly_avg` floor division without float precision drift or overflow.
6. **Deliberate Undefined Rule Concepts (§1.1, §1.6 item 5, §8.2)**:
   - Spoken rule mentioning `"the customer's external bureau score is at least 650"` or `"failed logins in the 15 minutes before this event"`:
     - Must return **`200 ACK`** on `SESSION_START` / `RULES_UPDATE` (NOT `422`!).
     - Leaf evaluates as `missing` (`false` for `gte 650`; `true` for `is_missing`).
     - Undefined concept is omitted from `response.facts`.
7. **All Irregular Keyword Naming Pairs (§2 Sub-Table D)**:
   - Unit tests verifying exact compiler mapping for every irregular pair:
     - `f.card_cnt_5m` / `f.card_count_10m` / `f.card_txn_15m` / `f.card_30m`
     - `f.failed_25m` vs `f.failed_logins_{20,30,45,60}m`
     - `f.out_cnt_60m` vs `f.out_count_{10,15,20,25,30}m`
     - `f.out_sum_30m_inc` vs `f.out_sum_{15,30,60,90}m`
     - `f.payers_60m` (60m, current excluded) vs `f.senders_to_cp_60m` (60m, current included) vs `f.cp_senders_30m` (30m, current included) vs `f.senders_15m` (15m, current included)
     - `f.cash_count_60m` (`customer.id`) vs `f.cashouts_10m` (`account_id`)
     - `f.last_memo` (`TRANSFER`) vs `f.last_out_memo` (`TRANSFER, MFS_CASHOUT`)
8. **Priority Tie-Breaking & Disabled Rules (§1.2, PS §8.2)**:
   - Two enabled rules sharing `priority: 10` with IDs `"R-B"` and `"R-A"` -> evaluated in ascending code-point order `"R-A"` then `"R-B"`.
   - Rule with `enabled: false` referencing `f.bills_20m` -> neither evaluated nor included in `response.facts`.

### 2.3 Feature & Banking Pipeline Edge Cases
1. **Exact Window Boundary & Rounding (§1.6 item 4)**:
   - Past event at `22:50:00`, current event at `23:00:00` (`10m` window `[22:50:00, 23:00:00]`): **counts** (both ends included). Past event at `22:49:59`: **does not count**.
   - `SIM_SWAP` at `23:00:00`, `TRANSFER` at `23:01:59` (`119` seconds later): `f.mins_since_sim_swap == 1` (rounded down).
2. **`avg_monthly_out == 0` Division Guard (§1.5)**:
   - `customer.avg_monthly_out = 0`, `amount = 500` -> `txn.amount_pct_of_monthly_avg = floor(500 * 100 / max(1, 0)) = 50000` (no `ZeroDivisionError`).
3. **Declined Events Still Count in Feature History (§1.6 item 1)**:
   - `seq 2`: `TRANSFER` declined by `INSUFFICIENT_FUNDS` (or `ACCOUNT_FROZEN` or fraud rule).
   - `seq 3`: `SALARY_CREDIT` replenishes funds.
   - `seq 4`: `TRANSFER` 2 minutes later -> `f.out_count_10m` **includes `seq 2`** (`== 1`), and `f.last_memo` reads `seq 2`'s memo!
4. **Missing Join Key on Current Event (§1.6 item 3)**:
   - Rule reads `f.card_30m` (join key `card_id`) and `f.dev_fail_30m` (join key `device_id`).
   - Current event is `BILL_PAY` (has neither `card_id` nor `device_id`) -> `facts["f.card_30m"] = null` and `facts["f.dev_fail_30m"] = null` (**not `0`**!).
5. **Pipeline Short-Circuit Precedence (PS §10.2)**:
   - Frozen account receives `SALARY_CREDIT` -> Step 1 `APPROVE` (credited!).
   - Frozen account with `balance: 0` attempts `BILL_PAY` of `500` -> Step 2 `DECLINE` with `["ACCOUNT_FROZEN"]` (Step 2 runs before Step 3 `INSUFFICIENT_FUNDS`), `facts` omitted.
   - Unfrozen account with `balance: 500` attempts `BILL_PAY` of `500` -> passes Step 3 (`500 < 500` is false), enters Step 4 with `account.balance == 500`.
6. **Hold Capacity Clock-Hour Bucket & Non-Restoration (PS §10.2 Step 5, §10.3)**:
   - `hold_capacity_per_hour = 1`.
   - `22:55:00`: `HOLD` #1 -> final `HOLD` (`22` hour bucket = `1/1`).
   - `22:56:00`: `ANALYST_VERDICT` resolves `HOLD` #1 (`FRAUD` or `LEGIT`).
   - `22:58:00`: Rule matches `HOLD` #2 -> **capacity does NOT come back** -> converted at Step 5 to `decision: "APPROVE"`, `reason_codes: ["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules: ["R-..."]` preserved, money immediately debited!
   - `23:00:00`: Rule matches `HOLD` #3 -> **new Dhaka clock hour `23`** (`0/1` used) -> final `HOLD` succeeds!
7. **`INTERNAL` Transfer + `ANALYST_VERDICT` Matrix (PS §10.1, §10.4)**:
   - `INTERNAL` `TRANSFER` (`A-1 -> A-2`, `10000` Taka):
     - On direct `APPROVE` (or Step 5 `HOLD_CAPACITY_EXCEEDED` -> `APPROVE`): `A-1` debited `10000`, `A-2` credited `10000` **immediately**.
     - On `HOLD`: `A-1` balance lowered by `10000`, `A-2` unchanged.
       - If `ANALYST_VERDICT(LEGIT)` arrives: `A-1` unchanged, `A-2` credited `10000`; second `ANALYST_VERDICT(LEGIT or FRAUD)` on same `ref_seq` is a **no-op**.
       - If `ANALYST_VERDICT(FRAUD)` arrives: `A-1` refunded `+10000`, `A-2` unchanged, AND `A-2` is now marked `counterparty.confirmed_fraud = true`!
8. **`confirmed_fraud` Regardless of Original Transfer Decision (PS §10.4)**:
   - `seq 2`: `TRANSFER` to `X-666` gets `APPROVE` (or `DECLINE`).
   - `seq 3`: `ANALYST_VERDICT(ref_seq=2, verdict="FRAUD")` -> no money effect (was not an open `HOLD`), **but** marks `X-666` as confirmed fraudster!
   - `seq 4`: Another customer in the same night sends `TRANSFER` to `X-666` -> `counterparty.confirmed_fraud == true`!
   - `ANALYST_VERDICT` with `ref_seq: 99` (in the future) or `ref_seq` pointing to a `LOGIN` or `MFS_CASHOUT` -> `200 ACK`, zero money effect, zero crash.

---

## 3. Concurrency Scenarios (`pytest-asyncio` Parallel Load Suite)

1. **C-1: 30-Request Same-Account Rush-Hour Overdraft Test**:
   - Account `A-1` starts with `50,000` Taka. Fire 30 concurrent `BILL_PAY` requests (`seq = 2..31`, each `amount = 10,000`) in shuffled task startup order within 20 ms.
   - **Expected**: Strictly `seq = 2, 3, 4, 5, 6` get `APPROVE` with `balance_after` `40000, 30000, 20000, 10000, 0`; `seq = 7..31` get `DECLINE` (`INSUFFICIENT_FUNDS`, `balance_after: 0`). Available balance never goes negative and never depends on network arrival jitter.
2. **C-2: Concurrent Hourly Hold Capacity Race**:
   - `hold_capacity_per_hour = 3`. Fire 15 concurrent `TRANSFER`s across 15 different accounts (`seq = 2..16`) in the same Dhaka hour, all matching a `HOLD` rule.
   - **Expected**: Exactly `seq = 2, 3, 4` receive `HOLD`; `seq = 5..16` receive `APPROVE` with `["HOLD_CAPACITY_EXCEEDED"]`.
3. **C-3: Simultaneous Duplicate Request Coalescing**:
   - Fire 5 identical copies of `seq = 2` (`TRANSFER`, `amount = 10000`) at the exact same instant (`asyncio.gather`) while `seq = 2` is either executing or waiting behind missing `seq = 2` (`seq = 3` duplicated 5x).
   - **Expected**: Account is debited **once** (`balance_after = 70000` on all 5 responses), and `f.out_count_10m` on `seq = 4` counts `1` (not `5`).
4. **C-4: Concurrent Multi-Session Isolation Under Gap Stall**:
   - Session `S-slow` has `seq = 2` dropped and `seq = 3` waiting the full `1500 ms` gap timeout.
   - Simultaneously, 10 other sessions (`S-fast-1` .. `S-fast-10`) each stream 20 sequential/rush events.
   - **Expected**: All 10 fast sessions finish in `< 150 ms` total (completely unblocked by `S-slow`'s `1500 ms` wait) with zero cross-session state leakage.

---

## 4. Out-of-Order & Duplicate Delivery Scenarios

1. **OOO-1: Night 0 Wave (`[4, 3]`) & Reversed Money Wave (`[6, 5, 4, 3, 2]`)**:
   - Send 5 money-out / telemetry events in reverse order staggered by `20 ms` (`< 100 ms`).
   - **Expected**: All 5 requests block cleanly until `seq = 2` arrives at `80 ms`, then execute in exact `2 -> 3 -> 4 -> 5 -> 6` order and all return within `< 150 ms`.
2. **OOO-2: Out-of-Order `RULES_UPDATE` & Money Event**:
   - `seq = 3` (`TRANSFER`) arrives `50 ms` **before** `seq = 2` (`RULES_UPDATE` that adds a `DECLINE` rule matching `seq = 3`).
   - **Expected**: `seq = 3` waits for `seq = 2`; `seq = 2` installs the new ruleset; `seq = 3` is evaluated against the **new** ruleset and gets `DECLINE`.
3. **OOO-3: Out-of-Order `SESSION_END`**:
   - `seq = 4` (`SESSION_END`) arrives `40 ms` before `seq = 3` (`TRANSFER`).
   - **Expected**: `seq = 4` waits for `seq = 3`; `seq = 3` processes normally; then `seq = 4` returns `ACK`.
4. **OOO-4: Single Dropped Event + Late Copy (`409 STALE_SEQ`)**:
   - After `seq = 1`, omit `seq = 2` and send `seq = 3` at `T = 0`.
   - **Expected**: `seq = 3` waits `~1500 ms` (`gap_timeout_ms`), gives up slot `2`, processes `seq = 3`, and returns HTTP `200` in `~1.55 s` (`<< 8 s`).
   - At `T = 5600 ms` (`>= 4 s` after slot `2` was given up), send `seq = 2`:
   - **Expected**: Returns **`409 {"error": "STALE_SEQ"}`**, balance and history unchanged.
5. **OOO-5: Multi-Gap Drop Wave (`seq 2..8` all dropped, `seq 9` sent)**:
   - Omit `7` consecutive events (`seq = 2..8`) and send `seq = 9` at `T = 0`.
   - **Expected**: Per-missing-slot timer expires all 7 missing slots together at `T = 1500 ms`, returning `seq = 9` in **`~1.55 s`** (well under the `8 s` HTTP timeout!). Subsequent late copies of `seq = 2..8` all receive `409 STALE_SEQ`.
6. **DUP-1: Duplicate Delivery After `RULES_UPDATE` and Freeze**:
   - `seq = 2` (`TRANSFER`) returns `200 APPROVE` (`balance_after: 70000`).
   - `seq = 3` (`RULES_UPDATE`) and `seq = 4` (`TRANSFER` triggering `DECLINE` + `FREEZE`, `balance_after: 70000`).
   - Re-send exact `seq = 2` payload -> **Expected**: Returns exact original `200 APPROVE` with `balance_after: 70000` (NOT `ACCOUNT_FROZEN`!).
7. **DUP-2: `409 PAYLOAD_MISMATCH` on Completed & Buffered Events**:
   - Re-send `seq = 2` with `amount` changed from `10000` to `10001` (or `memo` changed) -> **`409 {"error": "PAYLOAD_MISMATCH"}`**.
   - While `seq = 4` is buffered waiting for missing `seq = 3`, send another `seq = 4` with different `amount` -> **`409 {"error": "PAYLOAD_MISMATCH"}`**, while original buffered `seq = 4` still completes cleanly!
8. **DUP-3: `400` Does Not Consume `seq`, Whereas `422` Consumes `seq`**:
   - Send `seq = 2` with missing `amount` -> `400 MISSING_FIELD`. Then send valid `seq = 2` -> **`200`** (NOT `409 PAYLOAD_MISMATCH`!).
   - Simulate uncompilable ruleset on `seq = 5` (`RULES_UPDATE`) -> `422 COMPILATION_FAILED` (`seq = 5` consumed, previous ruleset kept). Re-send identical `seq = 5` -> **`422 COMPILATION_FAILED`**. Re-send `seq = 5` with mutated payload -> **`409 PAYLOAD_MISMATCH`**.

---

## 5. Scoring Dimension -> Test Suite Traceability Matrix (100 Marks)

| Scoring Dimension | Marks | Target Pytest Modules | Key Assertions Covered |
| :--- | :-: | :--- | :--- |
| **1. Facts & features** | **18** | `tests/test_builtin_facts.py`<br>`tests/test_all_49_features.py`<br>`tests/test_night0.py` | Exact values & `null` missingness for all 8 built-in facts and all 49 `f.*` features; inclusive `[t-W, t]` windows; `include_current` flags; missing join-key -> `null`; retroactive history across `RULES_UPDATE`; declined events included in history; no `event.*` or disabled-rule leakage into `response.facts`. |
| **2. Rule engine** | **14** | `tests/test_rule_compiler.py`<br>`tests/test_rule_evaluator.py`<br>`tests/test_night0.py` | Spoken-English §1.7 translation across varied wordings/nestings (up to depth 5); all 10 operators with strict JSON typing (`bool != int`), NFC Bangla `contains_any`, missing-fact `false` + `not` inversion; `(priority, id)` ordering; `stop` vs continue; `default` fallback; undefined concepts treated as missing facts (not `422`). |
| **3. Concurrency** | **12** | `tests/test_concurrency.py` | 30-request rush-hour bursts on a single account (zero race/overdraft); concurrent hourly hold capacity exhaustion; simultaneous in-flight duplicate coalescing. |
| **4. Out-of-order handling** | **12** | `tests/test_out_of_order.py`<br>`tests/test_night0.py` | Night 0 `[4, 3]` wave; reversed money/rules/verdict/end waves; `1500 ms` gap timeout recovery; multi-gap drop wave completing `< 2 s` (`<< 8 s`); late dropped copies rejected with `409 STALE_SEQ`. |
| **5. Consequences (Taka)** | **12** | `tests/test_consequences_taka.py`<br>`tests/test_night0.py` | Multi-stage attack night simulations (ATO, mule fan-in `f.cp_senders_30m`, card testing `f.small_card_10m`, dormant reactivation, social engineering memo); `Saved` formula verification matching reference rules 1:1 without invented rules. |
| **6. Ledger** | **10** | `tests/test_ledger_mechanics.py` | Opening balances; money-in credits even when frozen; `APPROVE` debit vs `HOLD` reservation vs `DECLINE` no-op; `INTERNAL` transfer immediate vs `LEGIT`-captured credit; `FRAUD` hold release; Step 2 `ACCOUNT_FROZEN` & Step 3 `INSUFFICIENT_FUNDS`; Step 5 `HOLD_CAPACITY_EXCEEDED` by Dhaka clock hour; Step 6 `FREEZE` persistence. |
| **7. Idempotency** | **9** | `tests/test_idempotency.py` | Exact replay of stored `200` (and `422`) responses across mid-night `RULES_UPDATE`, freezes, and balance changes; `409 PAYLOAD_MISMATCH` on completed and buffered `seq`; Python `bool`/`int` safe payload fingerprinting. |
| **8. Validation** | **7** | `tests/test_validation.py` | All six `400` error codes (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) across all 15 event types; `first_seen` key-required/null-allowed vs `memo` optional; `400` zero state/sequence mutation; zero accidental FastAPI `422` leaks. |
| **9. Isolation** | **6** | `tests/test_isolation.py` | Parallel sessions sharing identical `account_id` (`A-113`), `customer.id` (`C-113`), `card_id`, `device_id`, and `counterparty.account_id` (`confirmed_fraud`) with completely independent balances, freezes, holds, rulesets, and gap timers. |
| **Total** | **100** | **Full Automated Suite** | Plus `GET /health` readiness (`200 {"status": "ok"}`) and `< 8 s` latency assertions on every test. |
