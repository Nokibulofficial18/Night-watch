# Night Watch — Official Built-in Fact & 49-Feature Catalog (`Phase 4`)

> **Authoritative Sources**:
> - `Problem Set/Night_Watch_Problem_Statement.pdf` (§7.2, §7.5, §7.6, §8.2, §10.1, §10.4)
> - `Problem Set/Night_Watch_Rule_Language.pdf` (§1.3, §1.4, §1.5, §1.6, §2 Keyword Table pp. 9–15)
>
> **Implementation Modules**:
> - [history.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/domain/history.py) — Per-session `SessionHistory` & entity indexes (`account_id`, `customer.id`, `card_id`, `device_id`, `counterparty.account_id`, plus `(customer.id, beneficiary.account_id)`).
> - [facts.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/domain/facts.py) — All 8 official built-in facts (`BUILTIN_FACT_SPECS`, `compute_builtin_fact`) and all 36 official `event.<path>` readers (`read_event_field`).
> - [feature_catalog.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/domain/feature_catalog.py) — Explicit 49-entry `FEATURE_CATALOG` (zero string-template generation).
> - [features.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/domain/features.py) — Historical feature calculation engine (`compute_feature`) and Phase 5 rule-engine interface (`FactFeatureEngine`).

---

## 1. All 8 Official Built-in Facts (`Rule Language §1.5`, `§2` Page 11)

All built-in facts are computed strictly against **pre-event** session ledger and historical state at Step 4 of the banking decision pipeline (`TransactionProcessor._run_pipeline`). Missing values serialize to JSON `null` (`None` in Python).

| # | Built-in Fact | JSON Type | Event Scope | Source Fields & Session State | Exact Formula / Semantics | Missing (`null`) When | Source PDF Reference | Implementation | Verifying Tests |
| :- | :--- | :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `account.balance` | `int` | Money-out (`OUT_4`) | `event.account_id`, `session.ledger.available_balance` | Pre-event available balance (`posted_balance - open_holds`) of `event.account_id` in whole Taka. | Non-money-out event (or unknown account). | PS §10.1 (p. 12); RL §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_account_balance_txn_hour_geo_and_pct_monthly_avg`, `test_http_buffered_future_event_does_not_leak_into_earlier_feature_calculation` |
| 2 | `txn.hour` | `int` | Money-out (`OUT_4`) | `event.ts` (never `received_at`) | Dhaka (`UTC+06:00`) clock hour `0..23` extracted from `event.ts`. | Non-money-out event. | PS §7.2 (p. 8); RL §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_account_balance_txn_hour_geo_and_pct_monthly_avg` |
| 3 | `txn.geo_is_home` | `bool` | `TRANSFER`, `MFS_CASHOUT` | `event.geo`, `event.customer.home_geo` | Exact case-sensitive equality `event.geo == event.customer.home_geo`. | `CARD_TXN`, `BILL_PAY`, or any non-money-out event (including `LOGIN`). | RL §1.4 (p. 4), §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_account_balance_txn_hour_geo_and_pct_monthly_avg` |
| 4 | `txn.amount_pct_of_monthly_avg` | `int` | Money-out (`OUT_4`) | `event.amount`, `event.customer.avg_monthly_out` | Integer floor `(event.amount * 100) // max(1, event.customer.avg_monthly_out)`. | Non-money-out event (including `SALARY_CREDIT`, `REMITTANCE_IN`). | PS §7.5 (p. 9); RL §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_account_balance_txn_hour_geo_and_pct_monthly_avg`, `test_http_declined_and_held_transactions_count_in_history_and_64bit_integer_precision` |
| 5 | `counterparty.is_new` | `bool` | `TRANSFER` only | `event.counterparty.first_seen` | `True` iff `event.counterparty.first_seen is None`, else `False`. | Every event type other than `TRANSFER`. | PS §7.6 (p. 9); RL §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_counterparty_new_first_seen_days_fraud_and_beneficiary_mins`, `test_http_end_to_end_night_0_ooo_and_retroactive_rules_update_facts` |
| 6 | `counterparty.first_seen_days` | `int` | `TRANSFER` only | `event.ts`, `event.counterparty.first_seen` | `(dhaka_calendar_date(event.ts) - iso_date(first_seen)).days` counted on a Dhaka (`UTC+06:00`) calendar. | Non-`TRANSFER` event, or `counterparty.first_seen` is `null`. | PS §7.6 (p. 9); RL §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_counterparty_new_first_seen_days_fraud_and_beneficiary_mins` |
| 7 | `counterparty.confirmed_fraud` | `bool` | `TRANSFER` only | `event.counterparty.account_id`, `session.ledger.confirmed_fraud_counterparties` | `True` iff an earlier processed `ANALYST_VERDICT` (`verdict == "FRAUD"`) referenced an earlier processed `TRANSFER` to `counterparty.account_id` (regardless of original transfer decision). | Every event type other than `TRANSFER`. | PS §10.4 (p. 14); RL §1.5 (p. 5), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_counterparty_new_first_seen_days_fraud_and_beneficiary_mins` |
| 8 | `counterparty.mins_since_beneficiary_add` | `int` | `TRANSFER` only | `event.ts`, `event.customer.id`, `event.counterparty.account_id`, `session.history[BENEFICIARY_ADD]` | `(curr_epoch_sec - latest_add_epoch_sec) // 60` for latest earlier processed `BENEFICIARY_ADD` with `customer.id == event.customer.id` and `beneficiary.account_id == event.counterparty.account_id`. | Non-`TRANSFER` event, or no matching earlier `BENEFICIARY_ADD` in this session. | RL §1.5 (p. 5), §1.6 (p. 6), §2 (p. 11) | `app/domain/facts.py::compute_builtin_fact` | `tests/test_phase4_features.py::test_builtin_facts_counterparty_new_first_seen_days_fraud_and_beneficiary_mins`, `test_http_cross_session_feature_and_history_isolation` |

---

## 2. Complete 49-Entry Historical Feature Catalog (`Rule Language §1.6`, `§2` Pages 11–15)

### Universal Historical Feature Rules (`Rule Language §1.6`)
1. **`OUT_4` Shorthand**: `{TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY}`.
2. **Join-Key Missingness (§1.6 item 3)**: If the **current event** lacks a value at the feature's **Entity Key** (e.g., `card_id` on a `TRANSFER`, `device_id` on an `MFS_CASHOUT` or `BILL_PAY`, `counterparty.account_id` on a `CARD_TXN`), the feature immediately returns **Missing (`null`)** — never `0`. Any historical event lacking that entity key never counts.
3. **Closed Time-Window Interval (§1.6 item 4)**: Every windowed feature uses `[t - W*60, t]` in `event.ts` epoch seconds (**both endpoints included**). `received_at` and wall-clock time are never used.
4. **Minutes Floor Rounding**: All `mins_since_*` features compute `(t_curr_sec - t_latest_sec) // 60` (whole minutes rounded down).
5. **Distinct Value Typing**: All `DISTINCT_COUNT` features skip events missing the target field and compare values by `(type(v), v)` (*"values of different types differ"*).
6. **Latest Field Extraction (`f.last_memo`, `f.last_out_memo`, `f.last_reset_method`, `f.new_device`)**: Finds the single latest earlier qualifying event first; returns `null` if none exists **or** if *that* latest event has no/null value at the target field (does not fall back to older events). Empty string `""` is present (`""`), not missing (`Rule Language §1.3`).
7. **Processed Stream Scope**: Features evaluate over all domain events (`LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`, `SALARY_CREDIT`, `REMITTANCE_IN`, `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`) already processed before `event.seq` in `seq` order (including earlier `HOLD` or `DECLINE` transactions, excluding `400` rejected requests, buffered future out-of-order events, expired gaps, and lifecycle control events `SESSION_START`, `RULES_UPDATE`, `SESSION_END`).

### Explicit 49-Feature Traceability Table

| # | Row | Page | Feature Name | Entity Key | Qualifying Event Types | Extra Filter | Window | Counts Current? | Aggregation & Target | Type | If Empty (Key Present) | Verifying Test(s) in `tests/test_phase4_features.py` |
| :- | :-: | :-: | :--- | :--- | :--- | :--- | :-: | :-: | :--- | :-: | :-: | :--- |
| 1 | 1 | 11 | `f.agents_90m` | `account_id` | `MFS_CASHOUT` | — | `90m` | **Yes** | `distinct(agent_id)` | `int` | `0` | `test_mfs_and_bill_features_and_account_vs_customer_scope` |
| 2 | 2 | 12 | `f.bills_20m` | `account_id` | `BILL_PAY` | — | `20m` | No | `count` | `int` | `0` | `test_mfs_and_bill_features_and_account_vs_customer_scope` |
| 3 | 3 | 12 | `f.card_30m` | `card_id` | `CARD_TXN` | — | `30m` | No | `count` | `int` | `0` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 4 | 4 | 12 | `f.card_cnt_5m` | `card_id` | `CARD_TXN` | — | `5m` | No | `count` | `int` | `0` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 5 | 5 | 12 | `f.card_count_10m` | `card_id` | `CARD_TXN` | — | `10m` | No | `count` | `int` | `0` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 6 | 6 | 12 | `f.card_max_120m` | `card_id` | `CARD_TXN` | — | `120m` | **Yes** | `max(amount)` | `int` | `null` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 7 | 7 | 12 | `f.card_max_30m` | `card_id` | `CARD_TXN` | — | `30m` | No | `max(amount)` | `int` | `null` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 8 | 8 | 12 | `f.card_txn_15m` | `card_id` | `CARD_TXN` | — | `15m` | No | `count` | `int` | `0` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 9 | 9 | 12 | `f.cash_count_60m` | `customer.id` | `MFS_CASHOUT` | — | `60m` | No | `count` | `int` | `0` | `test_mfs_and_bill_features_and_account_vs_customer_scope` |
| 10 | 10 | 12 | `f.cash_max_45m` | `account_id` | `MFS_CASHOUT` | — | `45m` | No | `max(amount)` | `int` | `null` | `test_mfs_and_bill_features_and_account_vs_customer_scope` |
| 11 | 11 | 12 | `f.cashouts_10m` | `account_id` | `MFS_CASHOUT` | — | `10m` | No | `count` | `int` | `0` | `test_mfs_and_bill_features_and_account_vs_customer_scope` |
| 12 | 12 | 12 | `f.cp_senders_30m` | `counterparty.account_id` | `TRANSFER` | — | `30m` | **Yes** | `distinct(account_id)` | `int` | `0` | `test_all_4_counterparty_distinct_sender_features_and_inclusion_asymmetry` |
| 13 | 13 | 12 | `f.cust_amt_60m` | `customer.id` | `TRANSFER, LOGIN` | — | `60m` | No | `sum(amount)` *(skip no amount)* | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 14 | 14 | 12 | `f.dev_big_60m` | `device_id` | `TRANSFER, MFS_CASHOUT` | `amount >= 10000` | `60m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 15 | 15 | 13 | `f.dev_fail_30m` | `device_id` | `LOGIN` | `success == false` | `30m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 16 | 16 | 13 | `f.dev_people_60m` | `device_id` | `LOGIN, TRANSFER` | — | `60m` | No | `distinct(customer.id)` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 17 | 17 | 13 | `f.devices_60m` | `customer.id` | `LOGIN` | — | `60m` | No | `distinct(device_id)` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 18 | 18 | 13 | `f.failed_25m` | `customer.id` | `LOGIN` | `success == false` | `25m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 19 | 19 | 13 | `f.failed_logins_20m` | `customer.id` | `LOGIN` | `success == false` | `20m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 20 | 19 | 13 | `f.failed_logins_30m` | `customer.id` | `LOGIN` | `success == false` | `30m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 21 | 19 | 13 | `f.failed_logins_45m` | `customer.id` | `LOGIN` | `success == false` | `45m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features`, `test_http_end_to_end_night_0_ooo_and_retroactive_rules_update_facts` |
| 22 | 19 | 13 | `f.failed_logins_60m` | `customer.id` | `LOGIN` | `success == false` | `60m` | No | `count` | `int` | `0` | `test_all_10_customer_and_device_login_and_activity_features` |
| 23 | 20 | 13 | `f.last_memo` | `account_id` | `TRANSFER` | — | Full night | No | `latest(memo)` | `str` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 24 | 21 | 13 | `f.last_out_memo` | `account_id` | `TRANSFER, MFS_CASHOUT` | — | Full night | No | `latest(memo)` | `str` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 25 | 22 | 13 | `f.last_reset_method` | `customer.id` | `PASSWORD_RESET` | — | Full night | No | `latest(method)` | `str` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 26 | 23 | 13 | `f.mins_since_device_change` | `customer.id` | `DEVICE_CHANGE` | — | Full night | No | `floor_mins_since_latest` | `int` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 27 | 24 | 13 | `f.mins_since_fail` | `customer.id` | `LOGIN` | `success == false` | Full night | No | `floor_mins_since_latest` | `int` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 28 | 25 | 14 | `f.mins_since_login` | `customer.id` | `LOGIN` | `success == true` | Full night | No | `floor_mins_since_latest` | `int` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 29 | 26 | 14 | `f.mins_since_out` | `account_id` | `OUT_4` | — | Full night | No | `floor_mins_since_latest` | `int` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 30 | 27 | 14 | `f.mins_since_reset` | `customer.id` | `PASSWORD_RESET` | — | Full night | No | `floor_mins_since_latest` | `int` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 31 | 28 | 14 | `f.mins_since_sim_swap` | `customer.id` | `SIM_SWAP` | — | Full night | No | `floor_mins_since_latest` | `int` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases`, `test_http_end_to_end_night_0_ooo_and_retroactive_rules_update_facts` |
| 32 | 29 | 14 | `f.new_device` | `customer.id` | `DEVICE_CHANGE` | — | Full night | No | `latest(new_device_id)` | `str` | `null` | `test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases` |
| 33 | 30 | 14 | `f.out_cnt_60m` | `account_id` | `OUT_4` | — | `60m` | No | `count` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 34 | 31 | 14 | `f.out_count_10m` | `account_id` | `OUT_4` | — | `10m` | No | `count` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features`, `test_http_end_to_end_night_0_ooo_and_retroactive_rules_update_facts` |
| 35 | 31 | 14 | `f.out_count_15m` | `account_id` | `OUT_4` | — | `15m` | No | `count` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 36 | 31 | 14 | `f.out_count_20m` | `account_id` | `OUT_4` | — | `20m` | No | `count` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 37 | 31 | 14 | `f.out_count_25m` | `account_id` | `OUT_4` | — | `25m` | No | `count` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 38 | 31 | 14 | `f.out_count_30m` | `account_id` | `OUT_4` | — | `30m` | No | `count` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 39 | 32 | 14 | `f.out_new_sum_90m` | `account_id` | `TRANSFER` | `first_seen is null` | `90m` | No | `sum(amount)` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 40 | 33 | 14 | `f.out_sum_30m_inc` | `account_id` | `OUT_4` | — | `30m` | **Yes** | `sum(amount)` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 41 | 34 | 14 | `f.out_sum_15m` | `account_id` | `OUT_4` | — | `15m` | No | `sum(amount)` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 42 | 34 | 14 | `f.out_sum_30m` | `account_id` | `OUT_4` | — | `30m` | No | `sum(amount)` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 43 | 34 | 14 | `f.out_sum_60m` | `account_id` | `OUT_4` | — | `60m` | No | `sum(amount)` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 44 | 34 | 14 | `f.out_sum_90m` | `account_id` | `OUT_4` | — | `90m` | No | `sum(amount)` | `int` | `0` | `test_all_15_outgoing_count_sum_and_max_features` |
| 45 | 35 | 14 | `f.payers_60m` | `counterparty.account_id` | `TRANSFER` | — | `60m` | No | `distinct(account_id)` | `int` | `0` | `test_all_4_counterparty_distinct_sender_features_and_inclusion_asymmetry` |
| 46 | 36 | 14 | `f.senders_15m` | `counterparty.account_id` | `TRANSFER` | — | `15m` | **Yes** | `distinct(account_id)` | `int` | `0` | `test_all_4_counterparty_distinct_sender_features_and_inclusion_asymmetry` |
| 47 | 37 | 15 | `f.senders_to_cp_60m` | `counterparty.account_id` | `TRANSFER` | — | `60m` | **Yes** | `distinct(account_id)` | `int` | `0` | `test_all_4_counterparty_distinct_sender_features_and_inclusion_asymmetry` |
| 48 | 38 | 15 | `f.small_card_10m` | `card_id` | `CARD_TXN` | `amount <= 100` | `10m` | No | `count` | `int` | `0` | `test_all_8_card_features_scopes_windows_filters_and_current_inclusion` |
| 49 | 39 | 15 | `f.tr_max_60m` | `account_id` | `TRANSFER` | — | `60m` | No | `max(amount)` | `int` | `null` | `test_all_15_outgoing_count_sum_and_max_features` |

*(In addition to the group tests listed above, `test_every_feature_empty_history_and_missing_join_key_behavior` runs parameterized over all 49 `ALL_FEATURE_NAMES`, and `test_feature_catalog_source_declares_all_49_names_literally_without_templates` verifies AST-level literal declaration without templates.)*
