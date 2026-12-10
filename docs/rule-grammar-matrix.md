# Night Watch — Complete Rule Grammar & Keyword Traceability Matrix (`Phase 5`)

> **Authoritative Sources**:
> - `Problem Set/Night_Watch_Rule_Language.pdf` (§1.1–§1.8, §2 Keyword Table pp. 9–15)
> - `Problem Set/Night_Watch_Problem_Statement.pdf` (§8.2, §8.4, §9, §10.2)
>
> **Compiler & Evaluator Modules**:
> - [lexer.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/lexer.py) — Double-quoted literal extraction (preserving exact case, spacing, and Bangla Unicode), parenthesis balance check, and §1.7 lexical rejection of code identifiers, symbolic operators, comma/decimal/abbreviated numbers, and `unless`.
> - [parser.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/parser.py) — Outcome/stop envelope parser, recursive-descent boolean group parser (`all`, `any`, `not`, empty groups, parentheses, correlatives, colon headers), and all 10 operator leaf parsers.
> - [resolver.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/resolver.py) — Deterministic 93-keyword semantic resolver (`36 event.*` + `8` built-in facts + `49 f.*` semantic signature index from `FEATURE_CATALOG`), plain-word published enum dictionaries, and missing-concept vs. invalid-grammar validator.
> - [ast_nodes.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/ast_nodes.py) / [models.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/models.py) — Immutable AST & pre-sorted `CompiledRuleset` models.
> - [compiler.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/compiler.py) — Atomic `DeterministicRuleCompiler` with SHA-256 content-hash AST cache (zero runtime LLM or `eval`/`exec` dependency).
> - [evaluator.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/evaluator.py) — Strict JSON scalar operator evaluator (`bool != int != str`, Unicode NFC + `.lower()` `contains_any`, missing-fact propagation) and Step-4 `AstRuleEvaluator`.
> - [aggregation.py](file:///e:/programming/Projects/hackathon/Ruet%20Preli/app/rules/aggregation.py) — Isolated multi-rule aggregation function (`aggregate_matched_rules`, Assumption A1).

---

## 1. Sentence Layouts & Outcome Grammar (`Rule Language §1.2, §1.7, §2 Page 15`)

| Construction ID | Spoken Pattern(s) | Compiled Semantics | Implementation | Verifying Test(s) |
| :--- | :--- | :--- | :--- | :--- |
| `layout.condition_first_with_then` | `"If / When / Whenever <COND>, then <ACTION>, <STOP>."` | `when: <COND>`, `then: <ACTION>`, `stop: <STOP>` | `app/rules/parser.py::_extract_outcome_and_condition` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `layout.condition_first_without_then` | `"If / When <COND>, <ACTION>, <STOP>."` | Same | `app/rules/parser.py::_extract_outcome_and_condition` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `layout.condition_first_two_sentences` | `"When <COND>. <ACTION>, <STOP>."` | Same | `app/rules/parser.py::_extract_outcome_and_condition` | `tests/test_phase5_rule_compiler.py::test_all_sentence_layouts_and_all_12_outcome_words` |
| `layout.outcome_first_condition_middle_stop_last` | `"<ACTION> when / if <COND>. Once that matches, <STOP>."` | Same | `app/rules/parser.py::_extract_outcome_and_condition` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `layout.outcome_and_stop_first_condition_last` | `"<ACTION> and <STOP> when / if <COND>."` | Same | `app/rules/parser.py::_extract_outcome_and_condition` | `tests/test_phase5_rule_compiler.py::test_all_sentence_layouts_and_all_12_outcome_words` |
| `outcome.decision_approve` | `"approve [it / this / the payment]"` | `then.decision = "APPROVE"` | `app/rules/parser.py::_ACTION_CLAUSE_RE` | `tests/test_phase5_rule_compiler.py::test_all_sentence_layouts_and_all_12_outcome_words` |
| `outcome.decision_hold` | `"hold [it] [for the analysts]"` | `then.decision = "HOLD"` | `app/rules/parser.py::_ACTION_CLAUSE_RE` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `outcome.decision_decline` | `"decline [it / this / the transfer]"` | `then.decision = "DECLINE"` | `app/rules/parser.py::_ACTION_CLAUSE_RE` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `outcome.reason_*` (all 6) | `"as [an] account takeover"`, `"as mule activity"`, `"as [a] social engineering scam"`, `"as card testing"`, `"as [a] dormant reactivation"`, `"with no fraud reason"` | `then.reason` enum (`ACCOUNT_TAKEOVER` .. `NONE`) | `app/rules/parser.py::_REASON_MAP` | `tests/test_phase5_rule_compiler.py::test_all_sentence_layouts_and_all_12_outcome_words` |
| `outcome.freeze_true` / `false` | `"[and] freeze the account"` (`DECLINE` only; omitted -> `false`; rejected on `HOLD`/`APPROVE` with `422`) | `then.freeze: bool` | `app/rules/parser.py::_extract_outcome_and_condition` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts`, `test_adversarial_invalid_grammar_*` |
| `outcome.stop_true` / `stop_false_continue` | `"[and] don't check any further rules"` (`true`) / `"[and] keep checking the rest"` (`false`) — mandatory | `stop: bool` | `app/rules/parser.py::_STOP_CLAUSE_RE` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts`, `test_adversarial_invalid_grammar_*` |

---

## 2. Boolean Combinators, Grouping & Precedence (`Rule Language §1.3, §1.7`)

| Construction ID | Spoken Pattern(s) | AST Node | Implementation | Verifying Test(s) |
| :--- | :--- | :--- | :--- | :--- |
| `group.top_level_and` | `"C1, and C2[, and C3]"` | `AllCondition((c1, c2, ...))` | `app/rules/parser.py::_try_split_top_level_boolean` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `group.on_top_of_both_of_those` | `"C1, and C2, and on top of both/all of those C3"` | `AllCondition((c1, c2, c3))` | `app/rules/parser.py::_try_split_top_level_boolean` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `group.top_level_or` | `"C1[,] or C2[, or C3]"` | `AnyCondition((c1, c2, ...))` | `app/rules/parser.py::_try_split_top_level_boolean` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting` |
| `group.correlative_both_and` | `"both C1 and C2"` | `AllCondition((c1, c2))` | `app/rules/parser.py::_try_split_correlative_group` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting` |
| `group.correlative_either_or` | `"either C1 or C2 [or C3]"` | `AnyCondition((c1, c2, ...))` | `app/rules/parser.py::_try_split_correlative_group` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts` |
| `group.colon_all_of_these` | `"all of these [hold / are met]: C1; [and] C2"` | `AllCondition((...))` | `app/rules/parser.py::_find_top_level_colon_header`, `_split_colon_group_items` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting` |
| `group.colon_any_one_of_these` | `"any [one] of these [is met]: C1, or C2"` | `AnyCondition((...))` | `app/rules/parser.py::_find_top_level_colon_header`, `_split_colon_group_items` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting` |
| `group.colon_counted_n_things` | `"[when] three things [come together]: C1, C2, and C3"` *(enforces exact item count `N`)* | `AllCondition((...))` | `app/rules/parser.py::_ALL_COLON_HEADER_RE` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_compile_to_exact_published_asts`, `test_adversarial_invalid_grammar_*` |
| `group.parentheses_precedence` | `"(C1 and C2) or C3"` *(while keeping `(transfers, MFS cash-outs, ...)` as leaf event qualifiers)* | `AnyCondition((AllCondition((c1, c2)), c3))` | `app/rules/parser.py::_has_enclosing_outer_parens`, `_is_explanatory_event_parens` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting` |
| `group.not_it_is_not_the_case_that` | `"it is not the case that <group_or_leaf>"` | `NotCondition(child)` | `app/rules/parser.py::parse_condition_tree` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting`, `tests/test_phase5_rule_evaluator.py::test_not_condition_*` |
| `group.empty_all_always_true` | `"all of an empty list of conditions are met, which is always true"` | `AllCondition(())` -> `True` | `app/rules/parser.py::_EMPTY_ALL_GROUP_RE`, `evaluator.py` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_*`, `tests/test_phase5_rule_evaluator.py::test_not_condition_*` |
| `group.empty_any_never_true` | `"any of an empty list of conditions are met, which is never true"` | `AnyCondition(())` -> `False` | `app/rules/parser.py::_EMPTY_ANY_GROUP_RE`, `evaluator.py` | `tests/test_phase5_rule_compiler.py::test_boolean_groups_*`, `tests/test_phase5_rule_evaluator.py::test_not_condition_*` |
| `invalid.bare_and_or` | Ungrouped bare `"A and B or C"` | Rejected (`422 COMPILATION_FAILED`) | `app/rules/parser.py::_try_split_top_level_boolean` | `tests/test_phase5_rule_compiler.py::test_adversarial_invalid_grammar_*` |

---

## 3. All 10 Official Operators & Strict Type Semantics (`Rule Language §1.4, §1.7`)

| Operator | Spoken §1.7 Forms | Strict Runtime Semantics (`app/rules/evaluator.py`) | Verifying Compiler & Evaluator Tests |
| :--- | :--- | :--- | :--- |
| `eq` | `"is <V>"`, `"equals <V>"`, `"is equal to <V>"`, plus natural boolean/enum/type predicates (`"sent by RTGS"`, `"elderly customers"`, `"aged 60 or more"`, `"it's a transfer to a payee they have never paid before"`) | Same JSON type (`bool != int != str`), exact equality (case-sensitive, untrimmed strings). `None` -> `False`. | `test_all_10_operators_and_literal_representations_compile_accurately`, `test_operator_eq_strict_types_null_empty_zero_and_booleans` |
| `neq` | `"is not equal to <V>"`, `"is something other than <V>"`, `"does not equal <V>"`, `"is not <V>"` | Same JSON type (`bool != int != str`) and `fact != value`. Missing/`null` OR type mismatch -> **`False`**. | `test_all_10_operators_*`, `test_operator_neq_strict_types_and_missing_returns_false` |
| `gt` | `"more than <INT>"`, `"greater than <INT>"` | Strict `int` on both sides (`bool` rejected) and `fact > value`. Missing -> `False`. | `test_all_10_operators_*`, `test_operators_gt_gte_lt_lte_boundaries_bigints_and_bool_rejection` |
| `gte` | `"<INT> [unit] or more"`, `"at least <INT> [unit]"` | Strict `int` on both sides (`bool` rejected) and `fact >= value`. Missing -> `False`. | `test_night_0_r1_and_r2_*`, `test_operators_gt_gte_lt_lte_*` |
| `lt` | `"less than <INT>"`, `"fewer than <INT>"` | Strict `int` on both sides (`bool` rejected) and `fact < value`. Missing -> `False`. | `test_all_10_operators_*`, `test_operators_gt_gte_lt_lte_*` |
| `lte` | `"<INT> [unit] or less"`, `"no more than <INT> [unit]"`, `"at most <INT> [unit]"` | Strict `int` on both sides (`bool` rejected) and `fact <= value`. Missing -> `False`. | `test_night_0_r1_and_r2_*`, `test_operators_gt_gte_lt_lte_*` |
| `in` | `"is one of [these:] <LIST>"`, `"is one of an empty list of values, which is never true"` | Fact non-null and equals at least one element of identical JSON type. `[]` -> `False`. Missing -> `False`. | `test_all_10_operators_*`, `test_operators_in_and_not_in_strict_types_empty_arrays_and_missing` |
| `not_in` | `"is none of [these:] <LIST>"` (including 1-element list), `"is none of an empty list of values, which is always true"` | Fact non-null and equals zero elements of identical JSON type. `[]` (when present) -> `True`. **Missing/`null` fact -> `False`**. | `test_all_10_operators_*`, `test_operators_in_and_not_in_strict_types_empty_arrays_and_missing` |
| `contains_any` | `"contains any of these, ignoring case: <STR_LIST>"`, `"contains any of an empty list of values, which is never true"` | Fact is `str`, `value` is `list[str]`, non-empty, and `NFC(needle).lower() in NFC(fact).lower()`. `""` needle matches any present string (not `None`). | `test_all_10_operators_*`, `test_operator_contains_any_unicode_nfc_case_empty_string_and_type_checks` |
| `is_missing` | `"is missing or null"` | `fact_value is None` (`""`, `0`, `False` are present -> `False`). | `test_all_10_operators_*`, `test_operator_is_missing_distinguishes_null_from_empty_zero_and_false` |

---

## 4. Complete Keyword Table Coverage (`Rule Language §2`, All 117 Expanded Entries)

| Sub-Table | Entry Count | Official Scope | Resolver Implementation | Verifying Compiler Test |
| :--- | :-: | :--- | :--- | :--- |
| **Event Types** (p. 9) | `12` | `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`, `SALARY_CREDIT`, `REMITTANCE_IN`, `ANALYST_VERDICT` | `app/rules/resolver.py::EVENT_TYPE_PLAIN_ALIASES`, `parser.py::_try_parse_natural_predicate_leaf` | `tests/test_phase5_rule_compiler.py::test_all_12_event_types_and_published_enums_compile_from_plain_words` |
| **Event Fields** (pp. 10–11) | `36` | `event.type` through `event.verdict` | `app/rules/resolver.py::_SUBJECT_PATTERNS` | `tests/test_phase5_rule_compiler.py::test_all_36_official_event_fields_compile_from_spoken_english` |
| **Built-in Facts** (p. 11) | `8` | `account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.is_new`, `counterparty.first_seen_days`, `counterparty.confirmed_fraud`, `counterparty.mins_since_beneficiary_add` | `app/rules/resolver.py::_SUBJECT_PATTERNS`, `parser.py::_try_parse_*` | `tests/test_phase5_rule_compiler.py::test_all_8_official_builtin_facts_compile_from_spoken_english` |
| **Features** (pp. 11–15) | `49` *(39 rows)* | `f.agents_90m` through `f.tr_max_60m` *(full 49-row catalog in `docs/feature-catalog.md`)* | `app/rules/resolver.py::_CATALOG_BY_SIGNATURE`, `lookup_feature_by_semantics`, `try_resolve_historical_feature_subject` | `tests/test_phase5_rule_compiler.py::test_all_49_official_historical_features_compile_from_spoken_english` |
| **Outcome Words** (p. 15) | `12` | `APPROVE`, `HOLD`, `DECLINE`, 5 fraud families + `NONE`, `freeze`, `stop`, `continue` | `app/rules/parser.py::_ACTION_CLAUSE_RE`, `_STOP_CLAUSE_RE` | `tests/test_phase5_rule_compiler.py::test_night_0_r1_and_r2_*`, `test_all_sentence_layouts_and_all_12_outcome_words` |

---

## 5. Missing Concepts vs. Invalid Grammar (`Rule Language §1.1, §1.6 item 5, §1.8` / A2)

| Input Category | Example | Compiler & Runtime Outcome | Verifying Test |
| :--- | :--- | :--- | :--- |
| **A1. Valid §1.7 sentence referencing uncatalogued concept** | `"If the customer's internal risk score is at least 85, ..."` | Compiles (`200 ACK`) to `LeafCondition("undefined.concept_...", GTE, 85)` -> resolves to `None` (missing) at runtime; omitted from `response.facts`. | `test_valid_undefined_concepts_and_windows_compile_to_missing_facts` |
| **A2. Valid §1.7 sentence referencing unsupported feature window** | `"If the customer has failed to log in 3 or more times in the 15 minutes before this event, ..."` | Compiles (`200 ACK`) to `LeafCondition("undefined.feature_...", GTE, 3)` -> resolves to `None` (missing) at runtime; omitted from `response.facts`. | `test_valid_undefined_concepts_and_windows_compile_to_missing_facts` |
| **B. Invalid or malformed grammar** | Code names (`event.amount`, `f.out_count_10m`, `CARD_TXN`, rule `id`), symbolic ops (`>=`), vague bounds (`over 50000`, `between 10 and 20`, `within 30 minutes`), bad numbers (`50,000`, `50k`, `sixty`, `an hour`, `3.14`), `unless`, forbidden outcome verbs (`block`, `reject`, `flag`, `allow`, `stop it`), missing `stop`/`reason`/condition, `freeze` on `HOLD`/`APPROVE`, bare `A and B or C`, unclosed quotes/parens, count mismatch | Raises `CompilationFailedError` -> HTTP `422 {"error": "COMPILATION_FAILED"}` (consumes `seq`, preserves previous ruleset on `RULES_UPDATE` or activates fallback `default` on `SESSION_START`). | `test_adversarial_invalid_grammar_raises_compilation_failed_never_coerced` (`44` adversarial cases), `tests/test_phase5_ruleset_updates.py` |
