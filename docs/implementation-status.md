# Night Watch — Implementation Status & Requirement Traceability

> **Policy**: No requirement is marked `COMPLETE` unless implemented and verified by passing automated `pytest` test cases.
>
> **Latest Test Run**: `184 passed in 7.34s` (Python 3.14.2, `pytest` 9.2.0) — **Phase 1 Complete**.

---

## Approved Architectural Decisions & Assumptions

1. **Stack & Runtime**: Python + FastAPI + Pydantic v2; single-process deployment; deterministic rule compiler with zero runtime LLM dependency; strict AST evaluator; explicit 49-feature catalog without template-generated names.
2. **Storage Abstraction**: In-memory per-session state (`InMemorySessionStore`) behind an explicit `SessionStore` interface (`app/storage/base.py`).
3. **Architectural Assumption A1 (Multiple Matching Rules with `stop=false`)**:
   - *Not an official PDF requirement* — provisional policy isolated in a single aggregation function (Phase 5):
     - Decision precedence: `DECLINE > HOLD > APPROVE`.
     - `matched_rules`: all matched rule IDs in evaluation order.
     - `reason_codes`: non-`"NONE"` reason codes in first-seen evaluation order with duplicates removed (falling back to `["NONE"]` when no non-`"NONE"` code matched).
     - Subordinate to any more specific official requirement (e.g., Step 5 `HOLD_CAPACITY_EXCEEDED` and Step 6 `FREEZE` rules).
4. **Undefined Concepts vs. Invalid Grammar (A2)**:
   - Valid `Rule Language §1.7` sentences referencing concepts/windows absent from the Keyword Table compile cleanly (`200 ACK`) to missing facts (omitted from `response.facts`).
   - Genuinely invalid grammar fails compilation (`422 COMPILATION_FAILED` on `SESSION_START` / `RULES_UPDATE`) and is never silently coerced into a valid rule.

---

## Phase-by-Phase Requirement Status Matrix

### Phase 1 — Foundation, Schemas, Error Contract & Session Isolation (`COMPLETE`)

| Req ID | Requirement Description | Source Ref | Status | Implementation Module(s) | Verifying Test Reference(s) |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `REQ-P1-01` | Project layout, `pyproject.toml`, `pytest` configuration | Arch §1.2 | `COMPLETE` | `pyproject.toml`, `requirements.txt`, `app/` | Full suite discovery (`184` tests collected) |
| `REQ-P1-02` | `GET /health` returns HTTP `200` `{"status": "ok"}` | PS §5, §12 | `COMPLETE` | `app/api/routes.py`, `app/main.py` | `tests/test_phase1_health_and_errors.py::test_health_endpoint_returns_exact_ok` |
| `REQ-P1-03` | Raw JSON parsing on `POST /decide`; reject broken JSON, non-UTF8, non-object roots, and `NaN`/`Infinity` with `400 MALFORMED_JSON` (never FastAPI default `422`) | PS §5.1, §8.4 | `COMPLETE` | `app/validation/validator.py`, `app/main.py` | `tests/test_phase1_health_and_errors.py::test_raw_json_malformed_or_non_object_returns_400_never_422` |
| `REQ-P1-04` | All 15 official event schemas & nested blocks (`customer`, `counterparty`, `beneficiary`, `merchant`, `config`, `rules`) | PS §7.1–§7.7, RL §1.1 | `COMPLETE` | `app/domain/constants.py`, `app/schemas/events.py` | `tests/test_phase1_schemas_and_validation.py::test_all_15_event_types_registered_and_modeled`, `test_all_15_valid_events_accepted_over_http` |
| `REQ-P1-05` | Canonical 4-field `ACK` response on all 9 non-money event types | PS §8.2 | `COMPLETE` | `app/domain/constants.py`, `app/api/routes.py` | `tests/test_phase1_schemas_and_validation.py::test_all_15_valid_events_accepted_over_http` |
| `REQ-P1-06` | `400 UNKNOWN_TYPE` on unknown string `type`; `400 INVALID_FIELD` on non-string `type`; `400 MISSING_FIELD` on missing/null `type` | PS §7.2, §8.4 | `COMPLETE` | `app/validation/validator.py` | `tests/test_phase1_schemas_and_validation.py::test_unknown_type_returns_400_unknown_type`, `test_non_string_type_returns_400_invalid_field` |
| `REQ-P1-07` | `400 MISSING_FIELD` whenever any required envelope, top-level, nested, or array-item field is absent or `null` | PS §7.3, §8.4 | `COMPLETE` | `app/validation/validator.py` | `tests/test_phase1_schemas_and_validation.py::test_missing_or_null_envelope_field_returns_400_missing_field`, `test_required_fields_absent_or_null_return_400_missing_field`, `test_missing_fields_inside_array_items_return_400_missing_field` |
| `REQ-P1-08` | `counterparty.first_seen` key required (`MISSING_FIELD` if omitted), `null` or valid `YYYY-MM-DD` date allowed (`INVALID_FIELD` otherwise) | PS §7.6, §8.4 | `COMPLETE` | `app/schemas/events.py`, `app/validation/validator.py` | `tests/test_phase1_schemas_and_validation.py::test_counterparty_first_seen_key_required_but_null_or_valid_date_allowed` |
| `REQ-P1-09` | `memo` optional/nullable/empty-string/Bangla Unicode valid on `TRANSFER` & `MFS_CASHOUT`; non-string rejected (`400 INVALID_FIELD`) | PS §7.3, §7.4, RL §1.5 | `COMPLETE` | `app/schemas/events.py` | `tests/test_phase1_schemas_and_validation.py::test_memo_optional_nullable_empty_and_bangla_valid_non_string_invalid` |
| `REQ-P1-10` | Strict JSON type & domain checks (`bool != int`, `int != bool`, whole `+06:00` timestamps, positive `amount`/`seq`/`ref_seq`, `SESSION_START` `seq == 1`, `>64-bit` ints, `avg_monthly_out == 0`, strict enums) | PS §7.2–§7.7, §8.4, RL §1.4 | `COMPLETE` | `app/schemas/events.py` | `tests/test_phase1_schemas_and_validation.py::test_strict_type_and_domain_errors_return_400_invalid_field`, `test_boolean_fields_reject_integers_and_session_start_requires_seq_1`, `test_zero_avg_monthly_out_and_64bit_exceeding_integers_are_valid` |
| `REQ-P1-11` | Ignore undocumented extra fields in request payloads and strip them from canonical payload representation | PS §7.2 | `COMPLETE` | `app/schemas/events.py` | `tests/test_phase1_schemas_and_validation.py::test_extra_unlisted_fields_ignored_and_stripped_from_canonical_payload` |
| `REQ-P1-12` | `400 UNKNOWN_SESSION` when `session_id` has had no `SESSION_START`; `400 UNKNOWN_ACCOUNT` on unknown `account_id` or unknown `INTERNAL` `counterparty.account_id` | PS §7.4, §8.4 | `COMPLETE` | `app/validation/validator.py`, `app/api/routes.py` | `tests/test_phase1_schemas_and_validation.py::test_unknown_session_and_unknown_account_validation` |
| `REQ-P1-13` | `400` invalid events mutate zero state and do not consume `seq` | PS §8.4 | `COMPLETE` | `app/api/routes.py` | `tests/test_phase1_session_isolation.py::test_400_invalid_events_never_mutate_state_or_consume_seq` |
| `REQ-P1-14` | Exact `409` (`PAYLOAD_MISMATCH`, `STALE_SEQ`) & `422` (`COMPILATION_FAILED` restricted strictly to `SESSION_START` and `RULES_UPDATE`, consuming `seq`, preserving session/previous ruleset, replaying `422` on duplicate) error contracts | PS §5.1, §8.4, RL §1.8 | `COMPLETE` | `app/domain/errors.py`, `app/api/routes.py` | `tests/test_phase1_health_and_errors.py::test_error_contract_409_payload_mismatch_and_stale_seq`, `test_422_compilation_failed_allowed_only_on_session_start_and_rules_update`, `test_422_compilation_failed_http_contract_on_session_start_and_rules_update` |
| `REQ-P1-15` | `SessionStore` interface + `InMemorySessionStore` with per-session locks and complete state isolation across concurrent sessions sharing identical account/customer IDs | PS §2, §6, §11 | `COMPLETE` | `app/storage/base.py`, `app/storage/memory.py` | `tests/test_phase1_session_isolation.py::test_in_memory_store_implements_storage_interface`, `test_parallel_sessions_with_identical_accounts_are_strictly_isolated` |

---

### Phases 2–6 — Upcoming Implementation Backlog (`PENDING`)

| Phase | Req ID Range | Scope Summary | Status |
| :--- | :--- | :--- | :---: |
| **Phase 2** | `REQ-P2-01` .. `REQ-P2-06` | Per-session out-of-order sequencer buffer, `config.gap_timeout_ms` (1500 ms) per-missing-slot deadlines, canonical payload idempotency across mid-night updates, in-flight duplicate `Future` coalescing, buffered `409 PAYLOAD_MISMATCH` & post-timeout `409 STALE_SEQ`. | `PENDING` |
| **Phase 3** | `REQ-P3-01` .. `REQ-P3-07` | Atomic banking ledger: opening balances, money-in credits (including frozen accounts), `APPROVE` debits, `HOLD` reservations, `DECLINE` no-ops, `INTERNAL` transfer immediate vs `LEGIT`-captured credits, `FRAUD` hold releases, `confirmed_fraud` payee tracking, Dhaka clock-hour `hold_capacity_per_hour` & `HOLD_CAPACITY_EXCEEDED`, permanent `FREEZE`. | `PENDING` |
| **Phase 4** | `REQ-P4-01` .. `REQ-P4-04` | All 8 built-in facts, explicit catalog of all 49 expanded `f.*` features, entity-indexed session history (`account_id`, `customer.id`, `card_id`, `device_id`, `counterparty.account_id`), exact `[t-W, t]` window & `mins_since_*` floor semantics. | `PENDING` |
| **Phase 5** | `REQ-P5-01` .. `REQ-P5-07` | Deterministic §1.7 rule-language compiler (zero LLM dependency), strict AST evaluator, all 10 operators (`bool != int`, NFC lowercase `contains_any`, missing-fact propagation), `(priority, id)` ordering, `stop`/`freeze`/provisional multi-match policy (A1), `RULES_UPDATE` live swaps, undefined-concept missing-fact binding vs invalid-grammar `422` (A2). | `PENDING` |
| **Phase 6** | `REQ-P6-01` .. `REQ-P6-04` | Full Night 0 (`P-03`) wave-accurate integration suite, exhaustive edge-case & 30-request rush-hour concurrency tests, deployment readiness & final verification before deployment. | `PENDING` |
