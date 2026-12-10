# Night Watch — Rule Language & Complete Keyword Table Reference

> **Source of Truth**: Derived strictly from `Problem Set/Night_Watch_Rule_Language.pdf` (16 pages), cross-referenced against `Problem Set/Night_Watch_Problem_Statement.pdf` (§8, §9, §10) and `Problem Set/Night_Watch_Night_0.json`.
>
> **Completeness Guarantee**: Zero omissions. Every AST structure, operator, missing/type-mismatch edge case, spoken-English convention, and **all 107 rows / 117 expanded keywords** across all 5 sub-tables of `Rule Language §2` are documented below.

---

## 1. Ruleset & Compiled Rule Structure (Rule Language §1.1, §1.2)

### 1.1 Wire Format Received from Grader
Rulesets arrive inside `SESSION_START.config.rules` and as a **complete replacement** in each `RULES_UPDATE.rules`:

```json
{
  "version": "string",
  "default": {
    "decision": "APPROVE" | "HOLD" | "DECLINE",
    "reason": "ACCOUNT_TAKEOVER" | "MULE_ACTIVITY" | "SOCIAL_ENGINEERING_SCAM" | "CARD_TESTING" | "DORMANT_REACTIVATION" | "NONE"
  },
  "rules": [
    {
      "id": "string",
      "priority": 10,
      "enabled": true,
      "text": "Natural English rule specification"
    }
  ]
}
```

**Grader Well-Formedness Guarantees (§1.1)**:
- Rulesets from the grader are **always well-formed**: exact JSON fields, valid values, **at most 5 levels of condition nesting**, and `text` strings strictly following Section 1.7 conventions.
- You never need to schema-validate the inner structure of a well-formed ruleset beyond standard top-level request checks.
- **Deliberate Undefined Concepts (§1.1, §1.6 item 5)**: *"A rule may, on purpose, mention something the keyword table does not define."* Such a phrase **must compile** (do NOT return `422`) and must evaluate at runtime as a **missing fact**.

### 1.2 Target Compiled Rule Semantics

```json
{
  "id": "string",
  "when": "<condition>",
  "then": {
    "decision": "APPROVE" | "HOLD" | "DECLINE",
    "reason": "<fraud_family_or_NONE>",
    "freeze": false
  },
  "stop": true
}
```

| Field | Type | Specification |
| :--- | :--- | :--- |
| `version` | `string` | Ruleset identifier (for logging only; ungraded). |
| `default` | `object` | `{decision, reason}` applied when **no enabled rule matches** (or after a `422` failed `SESSION_START`). |
| `id` | `string` | Unique within the ruleset. Echoed in `matched_rules`. **Never mentioned inside `text`.** |
| `priority` | `integer` | **Lower integer is evaluated first.** Ties are broken by `id` in **ascending Unicode code-point order** (`rule.id` standard lexicographical string sort). |
| `enabled` | `boolean` | When `false`, the rule is **skipped completely** (neither evaluated nor counted when determining which facts to include in `response.facts`). |
| `when` | `condition` | Boolean AST tree (`true` or `false`; max depth 5). |
| `then.decision` | `enum` | `"APPROVE"`, `"HOLD"`, or `"DECLINE"`. |
| `then.reason` | `enum` | `"ACCOUNT_TAKEOVER"`, `"MULE_ACTIVITY"`, `"SOCIAL_ENGINEERING_SCAM"`, `"CARD_TESTING"`, `"DORMANT_REACTIVATION"`, or `"NONE"`. |
| `then.freeze` | `boolean` | Only permitted (`true`) on `DECLINE` rules. If not stated in `text`, defaults to `false`. |
| `stop` | `boolean` | Always explicitly stated in `text`. If `true` **and this rule matches**, no subsequent rule is evaluated. A `stop: true` rule that does **not** match has no effect. |

---

## 2. Condition AST Structures (Rule Language §1.3)

Every condition evaluates strictly to boolean `true` or `false` — **there is no third/unknown/null truth value and evaluation never raises a runtime error**:

| AST Node Form | Evaluates to `true` When | Empty / Boundary Semantics |
| :--- | :--- | :--- |
| `{"fact": f, "op": o, "value": v}` | Comparison of fact `f` against `v` under operator `o` succeeds (Section 3). | Missing facts or type mismatches yield `false` for all operators except `is_missing`. |
| `{"all": [c1, c2, ...]}` | **Every** child condition is `true` (logical `AND`). | **An empty `all: []` is `true`.** |
| `{"any": [c1, c2, ...]}` | **At least one** child condition is `true` (logical `OR`). | **An empty `any: []` is `false`.** |
| `{"not": c}` | Child condition `c` evaluates to `false` (logical `NOT`). | Inverts `false` (including `false` produced by a missing fact or type mismatch!) into `true`. |

---

## 3. Operators & Strict Type Semantics (Rule Language §1.4)

### 3.1 All 10 Operators

| Operator | Expected `value` Type | Evaluates to `true` When |
| :--- | :--- | :--- |
| `eq` | Same JSON type as fact | Fact is present (non-null), has the **exact same JSON type** as `value`, and equals `value`. Strings are compared **case-sensitively with no whitespace trimming**. |
| `neq` | Same JSON type as fact | Fact is present (non-null), has the **exact same JSON type** as `value`, and does not equal `value`. *(Returns `false` if fact is missing/null or of a different JSON type!)* |
| `gt` | `integer` | Fact is present, is a JSON number (not boolean!), and `fact > value`. |
| `gte` | `integer` | Fact is present, is a JSON number (not boolean!), and `fact >= value`. |
| `lt` | `integer` | Fact is present, is a JSON number (not boolean!), and `fact < value`. |
| `lte` | `integer` | Fact is present, is a JSON number (not boolean!), and `fact <= value`. |
| `in` | `array` | Fact is present (non-null) and equals at least one element in `value` of the **exact same JSON type**. Empty array `[]` -> `false`. |
| `not_in` | `array` | Fact is present (non-null) and equals **none** of the elements in `value` (elements of a different JSON type never equal the fact). Empty array `[]` (when fact is present) -> `true`. *(Returns `false` if fact itself is missing/null!)* |
| `contains_any` | `array<string>` | Fact is present and is a JSON `string`, `value` is a list of strings, and after **Unicode NFC normalization and lower-casing (`.lower()` / casefolding per spec "Unicode NFC normalization and lower-casing of both sides")** of both the fact and each candidate element, the fact contains at least one element as a substring. Empty array `[]` -> `false`. An empty-string element `""` matches any present string (including `""`). |
| `is_missing` | *(ignored / `null` or `true`)* | Fact is **missing (absent, inapplicable to event type, or undefined in keyword table) or `null`**. |

### 3.2 Critical Missing-Fact & Strict-Type Rules (§1.4)
1. **Missing / `null` / Type-Mismatch Leaf Rule**:
   - For **every operator except `is_missing`** — **including `neq` and `not_in`** — the leaf condition evaluates to **`false`** whenever:
     - The fact is absent, `null`, inapplicable to the current event type (e.g., `event.merchant.category` on a `TRANSFER`), or undefined in the keyword table; OR
     - The fact's JSON type is incompatible with the operator (e.g., `contains_any` on a number/boolean, `gt` on a string/boolean) or differs from `value`'s JSON type (in `eq`/`neq`).
   - Wrapping that leaf in `{"not": ...}` **intentionally flips that `false` to `true`**.
2. **Python Boolean-is-Int Trap**:
   - JSON distinguishes `string`, `number`, and `boolean`. **Booleans are NOT numbers.**
   - Example from §1.4: `{"fact": "counterparty.is_new", "op": "eq", "value": 1}` **must evaluate to `false`** even when `counterparty.is_new` is `true`! (In Python, `True == 1` and `isinstance(True, int)` are `True`, so strict type checking `type(a) is type(b)` or explicitly excluding `bool` from `int` checks is mandatory.)
   - Similarly, inside `in` and `not_in`, `true` never equals `1` and `false` never equals `0`.
3. **Arbitrary-Precision Integers**:
   - Every number in a ruleset and every numeric fact is a whole integer and **may exceed 32-bit signed range** (Python's native arbitrary-precision `int` handles this natively; avoid 32-bit C/SQLite overflows if ever serialized).
4. **Empty String Presence (§1.5)**:
   - An empty string `""` is **present** (NOT missing/null). `is_missing` on `""` is `false`.

---

## 4. Facts & Feature Computation Rules (Rule Language §1.5, §1.6)

Every leaf `fact` belongs to one of **three categories** (anything outside the keyword table is treated as always missing):

### 4.1 Category 1: Event Fields (`event.<path>`)
- Reads directly from the current event's documented fields via dotted path (`event.amount`, `event.customer.segment`, `event.counterparty.first_seen`, etc.).
- Missing if the path does not exist on this event type, is omitted (`memo`), or has value `null` (`memo: null`, `counterparty.first_seen: null`).
- Array elements cannot be addressed.
- **Never echoed in `response.facts`** (Problem Statement §8.2).

### 4.2 Category 2: Built-in Facts (8 Total)
Computed from current event + current ledger/fraud state just before applying this event:

| Keyword | JSON Type | Applicability | Exact Formula / Definition |
| :--- | :--- | :--- | :--- |
| `account.balance` | `integer` | Money-out events only (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`); missing otherwise | Available balance of `event.account_id` **just before** this event (`opening + credits - approved_debits - open_holds`). |
| `txn.hour` | `integer` | Money-out events only; missing otherwise | Hour on a 24-hour clock in Dhaka (`UTC+06:00`) when `event.ts` occurred (`0..23`). |
| `txn.geo_is_home` | `boolean` | Money-out events carrying `geo` (`TRANSFER`, `MFS_CASHOUT`); **missing** on `CARD_TXN`, `BILL_PAY`, and non-money-out | `event.geo == event.customer.home_geo` (exact case-sensitive equality). |
| `txn.amount_pct_of_monthly_avg` | `integer` | Money-out events only; missing otherwise | $\lfloor \frac{\text{amount} \times 100}{\max(1, \text{customer.avg\_monthly\_out})} \rfloor$ (`(amount * 100) // max(1, avg_monthly_out)`). |
| `counterparty.is_new` | `boolean` | `TRANSFER` only; missing on all other events | `true` if `event.counterparty.first_seen is null`, else `false`. |
| `counterparty.first_seen_days` | `integer` | `TRANSFER` only; **missing** if `first_seen is null` or not `TRANSFER` | Calendar days difference in Dhaka (`(dhaka_date(event.ts) - parse_date(first_seen)).days`). |
| `counterparty.confirmed_fraud` | `boolean` | `TRANSFER` only; missing on all other events | `true` if an earlier processed `ANALYST_VERDICT` in this session had `verdict == "FRAUD"` targeting an earlier processed `TRANSFER` to `event.counterparty.account_id` (regardless of that earlier transfer's decision); otherwise `false`. |
| `counterparty.mins_since_beneficiary_add` | `integer` | `TRANSFER` only; **missing** if never added in this night's processed history or not `TRANSFER` | $\lfloor \frac{t_{\text{current}} - t_{\text{add}}}{60\text{ s}} \rfloor$ since the latest processed `BENEFICIARY_ADD` in this session with `past.customer.id == current.customer.id` and `past.beneficiary.account_id == current.counterparty.account_id`. |

### 4.3 Category 3: Historical Features (`f.<name>`) — Six Invariants (§1.6)
1. **Definition of History ("earlier")**: Every valid, non-duplicate event **already processed in this night, in `seq` order, whatever decision it received** (`APPROVE`, `HOLD`, `DECLINE` — including `ACCOUNT_FROZEN` and `INSUFFICIENT_FUNDS` — or `ACK`). Lost/given-up events, invalid `400`/`409` requests, and duplicate deliveries are **excluded** from history.
2. **Retroactive Full-Night Visibility**: A feature sees **everything already processed tonight**, including events that arrived before the `RULES_UPDATE` whose rule first references that feature. Earlier decisions never retroactively change.
3. **Entity Key Matching & Missing Key Rule**:
   - A past event qualifies only if it shares the exact same value at the feature's join key (`account_id`, `customer.id`, `card_id`, `device_id`, or `counterparty.account_id`).
   - **If the current event has no value (absent or `null`) at the feature's join key, the entire feature evaluates to `missing` (`null` in `facts`)!** (For example, if a rule reads `f.card_30m` [key: `card_id`] or `f.cp_senders_30m` [key: `counterparty.account_id`] during an `MFS_CASHOUT`, that feature is `missing`/`null`, NOT `0`!)
   - A past event lacking a value at the join key never counts.
4. **Window Boundaries & Minutes Rounding**:
   - *"In the $W$ minutes before this event (both ends of the window included)"* means closed interval:
     $$t_{\text{past}} \in [t_{\text{current}} - W \text{ minutes},\; t_{\text{current}}]$$
     i.e., `0 <= (current_ts_sec - past_ts_sec) <= W * 60` (and since `ts` strictly increases with `seq`, `past_ts_sec < current_ts_sec` for all earlier events).
   - *"Whole minutes, rounded down"* (`mins_since_*`) means integer floor division: `(current_ts_sec - latest_past_ts_sec) // 60`.
5. **Undefined Features**: Any metric, filter, or window not present in the keyword table (e.g., failed logins in `15` minutes, outgoing count in `45` minutes, or a customer risk score) is a **missing fact** — never compute custom ad-hoc features.
6. **Lazy Step-4 Scope**: Features are computed **only** for money-out events that reach Step 4 (the rule engine).

---

## 5. Complete Keyword Table (`Rule Language §2`, Pages 9–15)

### 5.1 Sub-Table A: Event Types (12 Entries — Page 9)

| # | Keyword | Plain Name in Spoken English | Meaning |
| :- | :--- | :--- | :--- |
| 1 | `LOGIN` | `login` | Customer tried to log in, on a device, from a place; `success` says whether it worked. |
| 2 | `DEVICE_CHANGE` | `device change` | Customer moved the account from an old device to a new one. |
| 3 | `SIM_SWAP` | `SIM swap` | Customer's SIM card was replaced. |
| 4 | `PASSWORD_RESET` | `password reset` | Customer's password was reset, by a method such as `SMS_OTP` or `CALL_CENTER`. |
| 5 | `BENEFICIARY_ADD` | `beneficiary add` | Customer saved a new payee (beneficiary). |
| 6 | `TRANSFER` | `transfer` | Money sent from customer's account to a payee account, at this bank or another, over a rail. |
| 7 | `MFS_CASHOUT` | `MFS cash-out` | Cash taken out of customer's account through a mobile financial services agent. |
| 8 | `CARD_TXN` | `card payment` | Payment with customer's card at a merchant, online or at a point of sale. |
| 9 | `BILL_PAY` | `bill payment` | Bill paid from customer's account (electricity, gas, ...). |
| 10 | `SALARY_CREDIT` | `salary credit` | Salary paid into customer's account. |
| 11 | `REMITTANCE_IN` | `incoming remittance` | Money sent into customer's account from abroad. |
| 12 | `ANALYST_VERDICT` | `analyst verdict` | Bank's analysts' verdict (`FRAUD` or `LEGIT`) on an earlier event. |

### 5.2 Sub-Table B: Event Fields (36 Entries — Pages 10–11)

| # | Keyword | Meaning |
| :- | :--- | :--- |
| 1 | `event.type` | The event type, one of the event types above. |
| 2 | `event.amount` | The amount in whole Taka (money events). |
| 3 | `event.account_id` | The customer's own account at the bank (money events). |
| 4 | `event.customer.id` | The customer. |
| 5 | `event.customer.segment` | Customer's segment: `STUDENT`, `SALARIED`, `BUSINESS`, `ELDERLY`, `EXPAT_FAMILY`, or `GENERAL`. |
| 6 | `event.customer.age_band` | Customer's age band: `18-25`, `26-35`, `36-45`, `46-59`, or `60+`. |
| 7 | `event.customer.account_age_days` | Days since the customer's account was opened. |
| 8 | `event.customer.last_active_days` | Days since the customer was last active before tonight. |
| 9 | `event.customer.avg_monthly_out` | Customer's average monthly outgoing amount in Taka. |
| 10 | `event.customer.home_geo` | Customer's usual city or district. |
| 11 | `event.geo` | Where this event was made (transfer, MFS cash-out, login). |
| 12 | `event.device_id` | The device used (transfer, login, password reset). |
| 13 | `event.rail` | The transfer rail: `NPSB`, `BEFTN`, `RTGS`, or `INTERNAL`. |
| 14 | `event.memo` | Free text customer wrote on a transfer or MFS cash-out; may be absent or `null`. |
| 15 | `event.counterparty.account_id` | The payee's account (transfer). |
| 16 | `event.counterparty.bank` | The payee's bank (transfer). |
| 17 | `event.counterparty.name` | The payee's name (transfer). |
| 18 | `event.counterparty.first_seen` | The date this customer first paid this payee, or `null` if never (transfer). |
| 19 | `event.agent_id` | The MFS agent who paid the cash out. |
| 20 | `event.card_id` | The card used (card payment). |
| 21 | `event.merchant.id` | The merchant (card payment). |
| 22 | `event.merchant.category` | What the merchant sells, e.g. `GROCERY` (card payment). |
| 23 | `event.merchant.country` | The merchant's country, e.g. `BD` (card payment). |
| 24 | `event.entry_mode` | How the card was used: `ONLINE` or `POS`. |
| 25 | `event.biller_category` | What kind of bill, e.g. `ELECTRICITY` (bill payment). |
| 26 | `event.source` | Who paid the salary (salary credit). |
| 27 | `event.source_country` | Where the remittance came from (incoming remittance). |
| 28 | `event.success` | Whether the login worked (login). |
| 29 | `event.old_device_id` | The device before the change (device change). |
| 30 | `event.new_device_id` | The device after the change (device change). |
| 31 | `event.method` | How the password was reset, e.g. `SMS_OTP` or `CALL_CENTER` (password reset). |
| 32 | `event.beneficiary.account_id` | The account saved as a payee (beneficiary add). |
| 33 | `event.beneficiary.bank` | The saved payee's bank (beneficiary add). |
| 34 | `event.beneficiary.name` | The saved payee's name (beneficiary add). |
| 35 | `event.ref_seq` | The `seq` of the earlier event the verdict is about (analyst verdict). |
| 36 | `event.verdict` | `FRAUD` or `LEGIT` (analyst verdict). |

### 5.3 Sub-Table C: Built-In Facts (8 Entries — Page 11)
*(Full formulas also detailed in Section 4.2 above.)*

1. `account.balance` — What the customer could still spend from `account_id` just before this event. Money-out events only.
2. `txn.hour` — The hour a clock in Dhaka showed when the event happened, `0-23`. Money-out events only.
3. `txn.geo_is_home` — Whether `geo` is exactly `customer.home_geo`. Money-out events that carry a `geo`; missing on the others.
4. `txn.amount_pct_of_monthly_avg` — `floor(amount * 100 / max(1, avg_monthly_out))`. Money-out events only.
5. `counterparty.is_new` — Whether this is a transfer to a payee this customer has never paid before: `first_seen` is `null`. Transfers only; missing on every other event.
6. `counterparty.first_seen_days` — How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if `first_seen` is `null`. Transfers only.
7. `counterparty.confirmed_fraud` — Whether the bank's analysts have confirmed this payee as a fraudster (a `FRAUD` verdict on an earlier transfer to it). Transfers only.
8. `counterparty.mins_since_beneficiary_add` — Full minutes that had passed, when this event happened, since this customer last added this payee as a beneficiary (`beneficiary.account_id` equal to `counterparty.account_id`). Missing if never. Transfers only.

### 5.4 Sub-Table D: Features (All 39 Rows / 49 Expanded `f.*` Keywords — Pages 11–15)

> **Notation**:
> - `OUT_4` = `{TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY}` (in spoken English, **always** enumerated with all four kinds).
> - All windowed features use inclusive interval `[t - W min, t]`.
> - For `distinct` counts, `"values of different types differ"` (`(type(v), v)`).
> - If the current event lacks the **Join Key**, the feature is **Missing (`null`)** per §1.6 item 3.

| Row | Keyword(s) | Metric & Target | Qualifying Event Types | Join Key | Extra Filter | Window | Current Event Counts? | If None Qualify |
| :- | :--- | :--- | :--- | :--- | :--- | :-: | :-: | :-: |
| 1 | `f.agents_90m` | `distinct(event.agent_id)` | `MFS_CASHOUT` | `account_id` | — | `90m` | **Yes** | `0` |
| 2 | `f.bills_20m` | `count` | `BILL_PAY` | `account_id` | — | `20m` | No | `0` |
| 3 | `f.card_30m` | `count` | `CARD_TXN` | `card_id` | — | `30m` | No | `0` |
| 4 | `f.card_cnt_5m` | `count` | `CARD_TXN` | `card_id` | — | `5m` | No | `0` |
| 5 | `f.card_count_10m` | `count` | `CARD_TXN` | `card_id` | — | `10m` | No | `0` |
| 6 | `f.card_max_120m` | `max(event.amount)` | `CARD_TXN` | `card_id` | — | `120m` | **Yes** | **Missing** |
| 7 | `f.card_max_30m` | `max(event.amount)` | `CARD_TXN` | `card_id` | — | `30m` | No | **Missing** |
| 8 | `f.card_txn_15m` | `count` | `CARD_TXN` | `card_id` | — | `15m` | No | `0` |
| 9 | `f.cash_count_60m` | `count` | `MFS_CASHOUT` | **`customer.id`** | — | `60m` | No | `0` |
| 10 | `f.cash_max_45m` | `max(event.amount)` | `MFS_CASHOUT` | `account_id` | — | `45m` | No | **Missing** |
| 11 | `f.cashouts_10m` | `count` | `MFS_CASHOUT` | `account_id` | — | `10m` | No | `0` |
| 12 | `f.cp_senders_30m` | `distinct(event.account_id)` | `TRANSFER` | `counterparty.account_id` | — | `30m` | **Yes** | `0` |
| 13 | `f.cust_amt_60m` | `sum(event.amount)` *(skip if no amount)* | `TRANSFER, LOGIN` | `customer.id` | — | `60m` | No | `0` |
| 14 | `f.dev_big_60m` | `count` | `TRANSFER, MFS_CASHOUT` | `device_id` | `event.amount >= 10000` | `60m` | No | `0` |
| 15 | `f.dev_fail_30m` | `count` | `LOGIN` | `device_id` | `event.success == false` | `30m` | No | `0` |
| 16 | `f.dev_people_60m` | `distinct(event.customer.id)` | `LOGIN, TRANSFER` | `device_id` | — | `60m` | No | `0` |
| 17 | `f.devices_60m` | `distinct(event.device_id)` | `LOGIN` | `customer.id` | — | `60m` | No | `0` |
| 18 | `f.failed_25m` | `count` | `LOGIN` | `customer.id` | `event.success == false` | `25m` | No | `0` |
| 19 | `f.failed_logins_20m`<br>`f.failed_logins_30m`<br>`f.failed_logins_45m`<br>`f.failed_logins_60m` | `count` *(only N in {20, 30, 45, 60} defined)* | `LOGIN` | `customer.id` | `event.success == false` | `20m`<br>`30m`<br>`45m`<br>`60m` | No | `0` |
| 20 | `f.last_memo` | `latest(event.memo)` | `TRANSFER` | `account_id` | — | Full night | No | **Missing** *(also missing if latest has no/null memo)* |
| 21 | `f.last_out_memo` | `latest(event.memo)` | `TRANSFER, MFS_CASHOUT` | `account_id` | — | Full night | No | **Missing** *(also missing if latest has no/null memo)* |
| 22 | `f.last_reset_method` | `latest(event.method)` | `PASSWORD_RESET` | `customer.id` | — | Full night | No | **Missing** *(also missing if latest has no/null method)* |
| 23 | `f.mins_since_device_change` | `floor_mins_since_latest` | `DEVICE_CHANGE` | `customer.id` | — | Full night | No | **Missing** |
| 24 | `f.mins_since_fail` | `floor_mins_since_latest` | `LOGIN` | `customer.id` | `event.success == false` | Full night | No | **Missing** |
| 25 | `f.mins_since_login` | `floor_mins_since_latest` | `LOGIN` | `customer.id` | `event.success == true` | Full night | No | **Missing** |
| 26 | `f.mins_since_out` | `floor_mins_since_latest` | `OUT_4` | `account_id` | — | Full night | No | **Missing** |
| 27 | `f.mins_since_reset` | `floor_mins_since_latest` | `PASSWORD_RESET` | `customer.id` | — | Full night | No | **Missing** |
| 28 | `f.mins_since_sim_swap` | `floor_mins_since_latest` | `SIM_SWAP` | `customer.id` | — | Full night | No | **Missing** |
| 29 | `f.new_device` | `latest(event.new_device_id)` | `DEVICE_CHANGE` | `customer.id` | — | Full night | No | **Missing** *(also missing if latest has no `new_device_id`)* |
| 30 | `f.out_cnt_60m` | `count` | `OUT_4` | `account_id` | — | `60m` | No | `0` |
| 31 | `f.out_count_10m`<br>`f.out_count_15m`<br>`f.out_count_20m`<br>`f.out_count_25m`<br>`f.out_count_30m` | `count` *(only N in {10, 15, 20, 25, 30} defined)* | `OUT_4` | `account_id` | — | `10m`<br>`15m`<br>`20m`<br>`25m`<br>`30m` | No | `0` |
| 32 | `f.out_new_sum_90m` | `sum(event.amount)` *(skip if no amount)* | `TRANSFER` | `account_id` | `counterparty.first_seen` missing or `null` | `90m` | No | `0` |
| 33 | `f.out_sum_30m_inc` | `sum(event.amount)` *(skip if no amount)* | `OUT_4` | `account_id` | — | `30m` | **Yes** | `0` |
| 34 | `f.out_sum_15m`<br>`f.out_sum_30m`<br>`f.out_sum_60m`<br>`f.out_sum_90m` | `sum(event.amount)` *(skip if no amount; only N in {15, 30, 60, 90} defined)* | `OUT_4` | `account_id` | — | `15m`<br>`30m`<br>`60m`<br>`90m` | No | `0` |
| 35 | `f.payers_60m` | `distinct(event.account_id)` | `TRANSFER` | `counterparty.account_id` | — | `60m` | **No** | `0` |
| 36 | `f.senders_15m` | `distinct(event.account_id)` | `TRANSFER` | `counterparty.account_id` | — | `15m` | **Yes** | `0` |
| 37 | `f.senders_to_cp_60m` | `distinct(event.account_id)` | `TRANSFER` | `counterparty.account_id` | — | `60m` | **Yes** | `0` |
| 38 | `f.small_card_10m` | `count` | `CARD_TXN` | `card_id` | `event.amount <= 100` | `10m` | No | `0` |
| 39 | `f.tr_max_60m` | `max(event.amount)` | `TRANSFER` | `account_id` | — | `60m` | No | **Missing** |

#### High-Risk Naming Asymmetries in Sub-Table D (Compiler Must Map by Exact Table Entry, Never by Template!)
1. **Card count windows**: `5m` -> `f.card_cnt_5m`; `10m` -> `f.card_count_10m`; `15m` -> `f.card_txn_15m`; `30m` -> `f.card_30m`.
2. **Failed login windows**: `25m` -> `f.failed_25m`; `{20, 30, 45, 60}m` -> `f.failed_logins_{N}m`.
3. **Outgoing count windows**: `60m` -> `f.out_cnt_60m`; `{10, 15, 20, 25, 30}m` -> `f.out_count_{N}m`.
4. **Outgoing 30m sum inclusion**: Current event included -> `f.out_sum_30m_inc`; current event excluded -> `f.out_sum_30m`.
5. **Payee distinct senders**:
   - `15m` (current included) -> `f.senders_15m`
   - `30m` (current included) -> `f.cp_senders_30m`
   - `60m` (current **included**) -> `f.senders_to_cp_60m`
   - `60m` (current **excluded**) -> `f.payers_60m`
6. **MFS cash-out counts**: `10m` by `account_id` -> `f.cashouts_10m`; `60m` by **`customer.id`** -> `f.cash_count_60m`.

### 5.5 Sub-Table E: Outcome Words (12 Entries — Page 15)

| # | Keyword | Spoken Phrase in Rule Text |
| :- | :--- | :--- |
| 1 | `APPROVE` | `"approve"` (e.g., `approve it`) |
| 2 | `HOLD` | `"hold"` (e.g., `hold it`, `hold it for the analysts`) |
| 3 | `DECLINE` | `"decline"` (e.g., `decline it`) |
| 4 | `ACCOUNT_TAKEOVER` | `"account takeover"` (`as an account takeover`) |
| 5 | `MULE_ACTIVITY` | `"mule activity"` (`as mule activity`) |
| 6 | `SOCIAL_ENGINEERING_SCAM` | `"social engineering scam"` (`as a social engineering scam`) |
| 7 | `CARD_TESTING` | `"card testing"` (`as card testing`) |
| 8 | `DORMANT_REACTIVATION` | `"dormant reactivation"` (`as a dormant reactivation`) |
| 9 | `NONE` | `"no fraud reason"` (`with no fraud reason`) |
| 10 | `freeze` (`true`) | `"freeze the account"` (`and freeze the account`; omitted when `false`) |
| 11 | `stop` (`true`) | `"don't check any further rules"` (`and don't check any further rules`) |
| 12 | `continue` (`stop: false`) | `"keep checking the rest"` (`and keep checking the rest`) |

---

## 6. Natural-Language Interpretation Conventions ("How the Desk Speaks" — Rule Language §1.7)

While sentence order (condition-first vs outcome-first, one sentence vs two) and phrasing vary freely across rules and updates, the desk **strictly adheres** to these 11 lexical and structural invariants:

1. **No Code Identifiers**: `text` never contains code names (`f.*`, `event.*`, `CARD_TXN`, rule `id`). Every fact/feature is described unambiguously by its semantic meaning so that **at most one** keyword in Section 5 fits (and if none fits, it is an intentionally undefined missing fact). Outgoing payments (`OUT_4`) are **always** spoken with all four kinds (`transfers, MFS cash-outs, card payments or bill payments`).
2. **Exact Digit Literals**: Numbers are always written in raw Arabic digits (`50000`, `60`, `-5`) — **never** spelled out (`sixty`), rounded, abbreviated (`50k`, `"an hour"`), or formatted with commas (`50,000`). Units `"Taka"` or `"minutes"` may follow.
3. **Exact Double-Quoted Open Strings**: Open text values (memo substrings, names, places/`geo`, merchant/biller categories, password reset methods, device/account/card/agent IDs) appear **inside double quotes `""`** with exact case, spacing, and Bangla Unicode preserved (e.g., `"Cash"`, `"GROCERY"`).
4. **Plain-Word Published Enums**: Fixed enums (`rail`, `customer.segment`, `customer.age_band`, `entry_mode`, `verdict`) may be spoken in plain English uniquely matching one enum value (e.g., `"sent by RTGS"` -> `"RTGS"`, `"elderly customers"` -> `"ELDERLY"`, `"aged 60 or more"` -> `"60+"`, `"at a point of sale"` -> `"POS"`, `"online"` -> `"ONLINE"`, `"expat family"` -> `"EXPAT_FAMILY"`).
5. **Explicit Type Annotations on Mismatches**: Booleans are `true`/`false`; null is `null`. Whenever a literal's JSON type intentionally differs from the fact's natural type, the text explicitly names the type: `"the number 1"`, `"the string \"7000\""`.
6. **Canonical Comparison Phrases**:
   - `gte`: `"X or more"`, `"at least X"` (also `"at least"` / `"or more"`)
   - `lte`: `"X or less"`, `"no more than X"` (note also feature definition phrasing `"at most 100"`)
   - `gt`: `"more than X"`
   - `lt`: `"less than X"`
   - **Forbidden vague prepositions**: Never `"over"`, `"under"`, `"above"`, `"below"`, `"up to"`, `"within"`, `"between"`, `"around"`, `"about"`.
7. **Negation & Missingness**:
   - `neq`: `"is not equal to"`, `"is something other than"` (never used for list exclusion).
   - `not`: `"it is not the case that ..."`, stated once over the entire condition or group it negates.
   - `is_missing`: `"is missing or null"`.
   - `"unless"` is **never** used.
8. **Lists & Substrings**:
   - `in` / `not_in`: `"is one of"` / `"is none of"` listing every element in order — **even for a single-element list** (`"is none of these: \"BD\""` -> `not_in: ["BD"]`, distinct from `neq`).
   - `contains_any`: `"contains any of these, ignoring case: ..."`.
   - **Empty Lists / Empty Boolean Groups**: Explicitly spoken with their truth effect, e.g., `"one of an empty list of values, which is never true"` (`in: []`), `"all of an empty list of conditions are met, which is always true"` (`all: []`), `"any of an empty list of conditions..., which is never true"` (`any: []`).
9. **Unambiguous Boolean Grouping**:
   - Never an unparenthesized/ambiguous `"A and B or C"`.
   - Nested `all`/`any` are explicitly structured via `"both ... and ..."`, `"either ... or ..."`, `"all of these: ..."`, `"any one of these: ..."`, `"and on top of both of those either ... or ..."`, or a counted list (`"three things: ..."` / `"when three things come together: ..."`).
10. **Zero Filler / Zero Implicit Checks**: Every spoken clause maps to part of the rule, with no narrative preamble (`"this one is about SIM swaps"`) and no unstated fraud heuristics. Reason codes and customer memos are context only — **enforce `text` literally even if it appears counter-intuitive**.
11. **Fixed Outcome Vocabulary**:
    - Outcome is always stated completely, once, using exact stems (`approve`, `hold`, `decline`; the 5 fraud families or `with no fraud reason`; optional `and freeze the account`; mandatory `and don't check any further rules` or `and keep checking the rest`).
    - Synonyms `"stop"`, `"block"`, `"reject"`, `"flag"`, and `"allow"` are **never** used for outcomes.

---

## 7. Rule Priority, Evaluation Order, Outcomes, Freeze & Stop Semantics

### 7.1 Deterministic Evaluation Algorithm
When a valid, new money-out event reaches Step 4 of the decision pipeline:
1. **Compute Graded `facts` Map**:
   - Identify every built-in fact and `f.*` feature referenced anywhere in the `when` AST of **all `enabled: true` rules** in the live ruleset (excluding `event.*` fields and excluding undefined non-table keywords).
   - Compute each value against current event + pre-event state/history, serializing missing values as JSON `null`.
2. **Sort Enabled Rules**:
   - Filter to `rule.enabled == true`.
   - Sort ascending by `(rule.priority, rule.id)` (integer `priority` first; ties broken by ascending Unicode code-point order of `rule.id`).
3. **Evaluate Sequentially**:
   - Iterate sorted rules:
     - Evaluate `rule.when` (`true` or `false`).
     - If `true`:
       - Append `rule.id` to `matched_rules`.
       - Record matched rule's `then` outcome (`decision`, `reason`, `freeze`).
       - If `rule.stop == true`, **halt rule evaluation immediately**.
       - If `rule.stop == false`, continue to the next enabled rule.
4. **Resolve Step-4 Decision & Reason Codes**:
   - **If `matched_rules` is empty** (or if live ruleset failed compilation on `SESSION_START` with `422`):
     - `decision = ruleset.default.decision`
     - `reason_codes = [ruleset.default.reason]`
     - `freeze_triggered = false`
   - **If 1 rule matched**:
     - `decision = rule.then.decision`
     - `reason_codes = [rule.then.reason]`
     - `freeze_triggered = (decision == "DECLINE" and rule.then.freeze)`
   - **If 2+ rules matched (`stop: false` on earlier match[es])** *(see Identified Ambiguity Note below)*:
     - `matched_rules`: all matched rule IDs in evaluation order (explicit in Problem Statement §8.2).
     - `decision` *(recommended resolution of PDF ambiguity)*: severity precedence `DECLINE > HOLD > APPROVE`.
     - `reason_codes` *(recommended resolution of PDF ambiguity)*: ordered unique non-`"NONE"` `then.reason` codes from matched rules in evaluation order, falling back to `["NONE"]` if all matched rules had `"NONE"`.
     - `freeze_triggered`: `true` iff final decision after Step 5 is `"DECLINE"` and **at least one** matched rule with `then.decision == "DECLINE"` had `then.freeze == true` (explicit in Problem Statement §10.2 Step 6).
5. **Post-Rule Pipeline (Steps 5–7)**:
   - **Step 5 (Hold Capacity Override)**: If `decision == "HOLD"` and the Dhaka clock hour of `event.ts` already reached `hold_capacity_per_hour`, override `decision = "APPROVE"` and `reason_codes = ["HOLD_CAPACITY_EXCEEDED"]` while keeping `matched_rules` intact.
   - **Step 6 (Freeze Action)**: Emit `actions = [{"type": "FREEZE", "account_id": event.account_id}]` and permanently freeze `event.account_id` for the rest of the night iff `decision == "DECLINE"` and `freeze_triggered == true`; else `actions = []`.

> **Ambiguity Note on Multi-Match Aggregation**: As noted in `docs/requirements.md` §9, neither PDF explicitly specifies a formula when two rules with *different* decisions or *duplicate* reason codes both match (`stop: false`). Severity precedence (`DECLINE > HOLD > APPROVE`) and first-seen deduplication of non-`"NONE"` reason codes (with `["NONE"]` fallback) are the standard fraud-engine semantics consistent with Night 0's `R-ATO-03` (`HOLD` + `stop: false`) and Problem Statement §8.2 (`"From the matched rules... Order matters. [\"NONE\"] when there is nothing to report"`) and §10.2 Step 6 (`"The final decision is DECLINE and any matched DECLINE rule has \"freeze\": true"`).

---

## 8. Compilation Failure Behavior (`422 COMPILATION_FAILED` — Rule Language §1.8)

1. **Allowed Events Only**: HTTP `422` with body `{"error": "COMPILATION_FAILED"}` is permitted **only** on `SESSION_START` and `RULES_UPDATE`. Returning `422` on any other event type fails every check on that event.
2. **Latency Budget**: Compilation runs synchronously inside the request and counts toward the **8-second** per-request timeout.
3. **State & Sequence Effects When `422` Is Returned**:
   - Unlike `400` validation errors, a `422` **does consume its `seq`'s turn** in the night!
   - A duplicate delivery of that `seq` (same payload) **must return the exact same `422 {"error": "COMPILATION_FAILED"}`**.
   - **On `SESSION_START` (`seq = 1`) failure**: The session **is still created** with its `config` (`night_start`, `night_end`, `hold_capacity_per_hour`, `gap_timeout_ms`) and `accounts` opening balances, **but with no compiled rules**: every subsequent money-out event reaching Step 4 receives `config.rules.default` (`decision` and `reason`, `matched_rules: []`, `facts: {}`).
   - **On `RULES_UPDATE` failure**: The **previous active ruleset remains in force** for subsequent events.
4. **Scoring Cost**: The expected response to every valid `SESSION_START` and `RULES_UPDATE` is always `200 ACK`. Returning `422` fails that event's own checks, and all subsequent events in the night are still graded against the *true* ruleset — costing marks on every subsequent event whose `decision`, `reason_codes`, `matched_rules`, `actions`, or `facts` differ.
5. **Crucial Distinction — Undefined Keyword != Compilation Failure**: If a rule follows §1.7 grammar and mentions a concept not in the Keyword Table (e.g., `"the customer's credit score is at least 700"` or `"failed logins in the 15 minutes before this event"`), compilation **must succeed (`200 ACK`)** and bind that leaf to an always-missing fact.
