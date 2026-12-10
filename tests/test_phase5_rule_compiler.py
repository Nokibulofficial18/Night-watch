"""Phase 5 deterministic rule compiler tests: complete §1.7 grammar, all 117 §2 keywords, and 422 checks."""

import ast
from pathlib import Path
from typing import Any

import pytest

from app.domain.constants import EventType, FraudFamilyReason, RuleDecision
from app.domain.errors import CompilationFailedError
from app.domain.facts import ALL_BUILTIN_FACT_NAMES, ALL_EVENT_FIELD_NAMES
from app.domain.feature_catalog import ALL_FEATURE_NAMES
from app.rules.ast_nodes import (
    AllCondition,
    AnyCondition,
    LeafCondition,
    NotCondition,
    Operator,
    ast_depth,
    condition_to_dict,
)
from app.rules.compiler import DeterministicRuleCompiler
from app.schemas.events import RawRuleItem, RulesetBlock

# ---------------------------------------------------------------------------
# Self-Verifying Grammar Construction Coverage Registry
# ---------------------------------------------------------------------------

DOCUMENTED_GRAMMAR_CONSTRUCTIONS: frozenset[str] = frozenset(
    {
        # Sentence & Envelope Layouts (§1.7)
        "layout.condition_first_with_then",
        "layout.condition_first_without_then",
        "layout.condition_first_two_sentences",
        "layout.outcome_first_condition_middle_stop_last",
        "layout.outcome_and_stop_first_condition_last",
        # Outcome Decisions, Fraud Families, Freeze & Stop (§1.2, §1.7, §2 p. 15)
        "outcome.decision_approve",
        "outcome.decision_hold",
        "outcome.decision_decline",
        "outcome.reason_account_takeover",
        "outcome.reason_mule_activity",
        "outcome.reason_social_engineering_scam",
        "outcome.reason_card_testing",
        "outcome.reason_dormant_reactivation",
        "outcome.reason_none",
        "outcome.freeze_true",
        "outcome.freeze_omitted_false",
        "outcome.stop_true",
        "outcome.stop_false_continue",
        # Boolean Grouping, Precedence & Parentheses (§1.3, §1.7)
        "group.top_level_and",
        "group.top_level_or",
        "group.on_top_of_both_of_those",
        "group.correlative_both_and",
        "group.correlative_either_or",
        "group.colon_all_of_these",
        "group.colon_any_one_of_these",
        "group.colon_counted_n_things",
        "group.parentheses_precedence",
        "group.not_it_is_not_the_case_that",
        "group.empty_all_always_true",
        "group.empty_any_never_true",
        "group.nested_5_levels",
        # All 10 Operators & Spoken Forms (§1.4, §1.7)
        "op.eq",
        "op.neq_is_not_equal_to",
        "op.neq_is_something_other_than",
        "op.gte_or_more",
        "op.gte_at_least",
        "op.lte_or_less",
        "op.lte_no_more_than",
        "op.gt_more_than",
        "op.lt_less_than",
        "op.in_multi_element",
        "op.in_single_element",
        "op.in_empty_list",
        "op.not_in_multi_element",
        "op.not_in_single_element",
        "op.not_in_empty_list",
        "op.contains_any_ignoring_case",
        "op.contains_any_empty_list",
        "op.is_missing_or_null",
        # Types, Literals, Enums & Unicode (§1.4, §1.7)
        "literal.integer_positive_zero_negative_64bit",
        "literal.quoted_open_text_case_spacing_bangla",
        "literal.boolean_true_false_and_null",
        "literal.explicit_type_mismatch_number_and_string",
        "literal.plain_enum_rail_segment_age_entry_verdict_event_type",
        # Complete Keyword Table Coverage (§2 pp. 9-15)
        "keywords.all_12_event_types",
        "keywords.all_36_event_fields",
        "keywords.all_8_builtin_facts",
        "keywords.all_49_historical_features",
        # Missing Concepts vs Invalid Grammar (§1.1, §1.6 item 5, §1.8 / A2)
        "missing.undefined_concept_noun_phrase",
        "missing.undefined_feature_window",
        "invalid.code_identifiers_and_rule_id",
        "invalid.vague_boundaries_and_bad_numbers",
        "invalid.unless_and_outcome_synonyms_and_bad_freeze",
        "invalid.bare_and_or_and_broken_syntax",
    }
)

VERIFIED_CONSTRUCTIONS: set[str] = set()


def mark_verified(*construction_ids: str) -> None:
    for cid in construction_ids:
        assert cid in DOCUMENTED_GRAMMAR_CONSTRUCTIONS, f"Unknown construction ID: {cid}"
        VERIFIED_CONSTRUCTIONS.add(cid)


def compile_text(
    text: str,
    *,
    rule_id: str = "R-TEST-01",
    priority: int = 10,
    enabled: bool = True,
) -> Any:
    compiler = DeterministicRuleCompiler()
    return compiler.compile_rule_item(
        RawRuleItem(id=rule_id, priority=priority, enabled=enabled, text=text)
    )


# ---------------------------------------------------------------------------
# 0. Security Invariant: Zero eval() / exec() in app/rules/
# ---------------------------------------------------------------------------


def test_compiler_and_evaluator_never_call_eval_or_exec() -> None:
    rules_dir = Path(__file__).resolve().parents[1] / "app" / "rules"
    py_files = list(rules_dir.glob("*.py"))
    assert len(py_files) >= 6
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec", "compile"}, (
                    f"Forbidden dynamic execution call '{node.func.id}' in {path.name}"
                )


# ---------------------------------------------------------------------------
# 1. Exact Night 0 Official Rule Compilation (Rule Language §1.7 Page 8)
# ---------------------------------------------------------------------------


def test_night_0_r1_and_r2_compile_to_exact_published_asts() -> None:
    r1_ato_02 = (
        "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
        "they have never paid before, and on top of both of those either the amount is 50000 Taka "
        "or more or the account has already sent 1 or more outgoing payments (transfers, MFS "
        "cash-outs, card payments or bill payments) in the 10 minutes before this one, then "
        "decline it as an account takeover, freeze the account, and don't check any further rules."
    )
    r2_ato_02 = (
        "Decline it as an account takeover and freeze the account when three things come together: "
        "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee "
        "this customer has never paid before, and either the amount is at least 50000 Taka or this "
        "account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment "
        "or bill payment) in the 10 minutes before this one. Once that matches, don't check any "
        "further rules."
    )
    r2_ato_03 = (
        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
        "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account "
        "takeover, and keep checking the rest."
    )

    expected_ato_02_dict = {
        "id": "R-ATO-02",
        "when": {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        },
        "then": {
            "decision": "DECLINE",
            "reason": "ACCOUNT_TAKEOVER",
            "freeze": True,
        },
        "stop": True,
    }

    c_r1 = compile_text(r1_ato_02, rule_id="R-ATO-02")
    c_r2_02 = compile_text(r2_ato_02, rule_id="R-ATO-02")
    c_r2_03 = compile_text(r2_ato_03, rule_id="R-ATO-03", priority=20)

    assert c_r1.to_dict() == expected_ato_02_dict
    assert c_r2_02.to_dict() == expected_ato_02_dict
    assert c_r2_03.to_dict() == {
        "id": "R-ATO-03",
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {
            "decision": "HOLD",
            "reason": "ACCOUNT_TAKEOVER",
            "freeze": False,
        },
        "stop": False,
    }

    mark_verified(
        "layout.condition_first_with_then",
        "layout.condition_first_without_then",
        "layout.outcome_first_condition_middle_stop_last",
        "outcome.decision_decline",
        "outcome.decision_hold",
        "outcome.reason_account_takeover",
        "outcome.freeze_true",
        "outcome.freeze_omitted_false",
        "outcome.stop_true",
        "outcome.stop_false_continue",
        "group.top_level_and",
        "group.on_top_of_both_of_those",
        "group.correlative_either_or",
        "group.colon_counted_n_things",
        "op.lte_or_less",
        "op.gte_or_more",
        "op.gte_at_least",
        "op.eq",
    )


# ---------------------------------------------------------------------------
# 2. All Sentence Layouts & All 12 Outcome Words (§1.7 & §2 Page 15)
# ---------------------------------------------------------------------------


def test_all_sentence_layouts_and_all_12_outcome_words() -> None:
    # Two-sentence condition-first + APPROVE + NONE
    r_approve = compile_text(
        "When the amount is 500 Taka or less. Approve it with no fraud reason, and don't check any further rules."
    )
    assert r_approve.then.decision == RuleDecision.APPROVE
    assert r_approve.then.reason == FraudFamilyReason.NONE
    assert r_approve.then.freeze is False
    assert r_approve.stop is True

    # Full outcome + stop first, condition last + MULE_ACTIVITY
    r_mule = compile_text(
        "Hold it for the analysts as mule activity and keep checking the rest when the amount is at least 10000 Taka."
    )
    assert r_mule.then.decision == RuleDecision.HOLD
    assert r_mule.then.reason == FraudFamilyReason.MULE_ACTIVITY
    assert r_mule.stop is False

    # SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION
    r_scam = compile_text(
        "If elderly customers, hold it as a social engineering scam, and keep checking the rest."
    )
    assert r_scam.then.reason == FraudFamilyReason.SOCIAL_ENGINEERING_SCAM
    assert condition_to_dict(r_scam.when) == {
        "fact": "event.customer.segment",
        "op": "eq",
        "value": "ELDERLY",
    }

    r_card = compile_text(
        "If it's a card payment, decline it as card testing, freeze the account, and don't check any further rules."
    )
    assert r_card.then.reason == FraudFamilyReason.CARD_TESTING
    assert r_card.then.freeze is True

    r_dormant = compile_text(
        "If the customer was last active 180 days ago or more, hold it as a dormant reactivation, and keep checking the rest."
    )
    assert r_dormant.then.reason == FraudFamilyReason.DORMANT_REACTIVATION
    assert condition_to_dict(r_dormant.when) == {
        "fact": "event.customer.last_active_days",
        "op": "gte",
        "value": 180,
    }

    mark_verified(
        "layout.condition_first_two_sentences",
        "layout.outcome_and_stop_first_condition_last",
        "outcome.decision_approve",
        "outcome.reason_mule_activity",
        "outcome.reason_social_engineering_scam",
        "outcome.reason_card_testing",
        "outcome.reason_dormant_reactivation",
        "outcome.reason_none",
    )


# ---------------------------------------------------------------------------
# 3. Boolean Combinators, Empty Groups, Negation, Parentheses & 5-Level Nesting
# ---------------------------------------------------------------------------


def test_boolean_groups_empty_groups_negation_parentheses_and_5_level_nesting() -> None:
    # Top-level OR
    r_or = compile_text(
        "If the amount is more than 80000 Taka or the transfer rail is RTGS, hold it as mule activity, and keep checking the rest."
    )
    assert isinstance(r_or.when, AnyCondition) and len(r_or.when.children) == 2

    # Empty all & empty any (§1.3 & §1.7)
    r_empty_all = compile_text(
        "If all of an empty list of conditions are met, which is always true, approve it with no fraud reason, and keep checking the rest."
    )
    assert r_empty_all.when == AllCondition(())

    r_empty_any = compile_text(
        "If any of an empty list of conditions are met, which is never true, decline it as card testing, and don't check any further rules."
    )
    assert r_empty_any.when == AnyCondition(())

    # Parentheses disambiguating (A and B) or C
    r_parens = compile_text(
        "If (the amount is at least 20000 Taka and the payee is new) or sent by RTGS, hold it as an account takeover, and keep checking the rest."
    )
    assert condition_to_dict(r_parens.when) == {
        "any": [
            {
                "all": [
                    {"fact": "event.amount", "op": "gte", "value": 20000},
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                ]
            },
            {"fact": "event.rail", "op": "eq", "value": "RTGS"},
        ]
    }

    # 5-level deep nested AST using colon headers, not, both..and, and either..or
    r_deep = compile_text(
        "If all of these hold: "
        "the amount is at least 1000 Taka; "
        "and any one of these is met: "
        "sent by RTGS, "
        "or it is not the case that both the payee is new and either the Dhaka clock hour is less than 5 or the Dhaka clock hour is no more than 2, "
        "then hold it as mule activity, and keep checking the rest."
    )
    assert ast_depth(r_deep.when) == 6  # Root All(1) -> Any(2) -> Not(3) -> All(4) -> Any(5) -> Leaf(6): 5 container levels!
    assert isinstance(r_deep.when, AllCondition)
    second_child = r_deep.when.children[1]
    assert isinstance(second_child, AnyCondition)
    assert isinstance(second_child.children[1], NotCondition)

    mark_verified(
        "group.top_level_or",
        "group.correlative_both_and",
        "group.colon_all_of_these",
        "group.colon_any_one_of_these",
        "group.parentheses_precedence",
        "group.not_it_is_not_the_case_that",
        "group.empty_all_always_true",
        "group.empty_any_never_true",
        "group.nested_5_levels",
    )


# ---------------------------------------------------------------------------
# 4. All 10 Operators, Strict Type Annotations, Unicode & Enum Literals
# ---------------------------------------------------------------------------


def test_all_10_operators_and_literal_representations_compile_accurately() -> None:
    huge = 10**22
    cases: list[tuple[str, dict[str, Any]]] = [
        (
            f"If the amount equals {huge}, hold it as mule activity, and keep checking the rest.",
            {"fact": "event.amount", "op": "eq", "value": huge},
        ),
        (
            "If the amount is not equal to -5, approve it with no fraud reason, and keep checking the rest.",
            {"fact": "event.amount", "op": "neq", "value": -5},
        ),
        (
            'If the merchant\'s country is something other than "BD", hold it as card testing, and keep checking the rest.',
            {"fact": "event.merchant.country", "op": "neq", "value": "BD"},
        ),
        (
            "If the amount is more than 0 Taka, approve it with no fraud reason, and keep checking the rest.",
            {"fact": "event.amount", "op": "gt", "value": 0},
        ),
        (
            "If the amount is less than 100 Taka, hold it as card testing, and keep checking the rest.",
            {"fact": "event.amount", "op": "lt", "value": 100},
        ),
        (
            "If the amount is no more than 250 Taka, hold it as card testing, and keep checking the rest.",
            {"fact": "event.amount", "op": "lte", "value": 250},
        ),
        (
            'If the transfer rail is one of "NPSB", "BEFTN" or "RTGS", approve it with no fraud reason, and keep checking the rest.',
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "BEFTN", "RTGS"]},
        ),
        (
            'If the merchant\'s country is one of these: "BD", approve it with no fraud reason, and keep checking the rest.',
            {"fact": "event.merchant.country", "op": "in", "value": ["BD"]},
        ),
        (
            "If the transfer rail is one of an empty list of values, which is never true, decline it as mule activity, and don't check any further rules.",
            {"fact": "event.rail", "op": "in", "value": []},
        ),
        (
            'If the merchant\'s country is none of "BD" or "IN", hold it as card testing, and keep checking the rest.',
            {"fact": "event.merchant.country", "op": "not_in", "value": ["BD", "IN"]},
        ),
        (
            'If the merchant\'s country is none of these: "BD", hold it as card testing, and keep checking the rest.',
            {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]},
        ),
        (
            "If the transfer rail is none of an empty list of values, which is always true, approve it with no fraud reason, and keep checking the rest.",
            {"fact": "event.rail", "op": "not_in", "value": []},
        ),
        (
            'If the memo contains any of these, ignoring case: "Cash", "জরুরি টাকা" or "  exact  spacing  ", hold it as a social engineering scam, and keep checking the rest.',
            {
                "fact": "event.memo",
                "op": "contains_any",
                "value": ["Cash", "জরুরি টাকা", "  exact  spacing  "],
            },
        ),
        (
            "If the memo contains any of an empty list of values, which is never true, hold it as a social engineering scam, and keep checking the rest.",
            {"fact": "event.memo", "op": "contains_any", "value": []},
        ),
        (
            "If the memo is missing or null, approve it with no fraud reason, and keep checking the rest.",
            {"fact": "event.memo", "op": "is_missing", "value": None},
        ),
        # Explicit §1.4 & §1.7 type mismatches
        (
            "If whether the payee is new equals the number 1, decline it as an account takeover, and don't check any further rules.",
            {"fact": "counterparty.is_new", "op": "eq", "value": 1},
        ),
        (
            'If the amount equals the string "7000", decline it as an account takeover, and don\'t check any further rules.',
            {"fact": "event.amount", "op": "eq", "value": "7000"},
        ),
        (
            "If whether the payee is new equals false, approve it with no fraud reason, and keep checking the rest.",
            {"fact": "counterparty.is_new", "op": "eq", "value": False},
        ),
        (
            "If the memo equals null, approve it with no fraud reason, and keep checking the rest.",
            {"fact": "event.memo", "op": "eq", "value": None},
        ),
    ]
    for text, expected_when in cases:
        compiled = compile_text(text)
        assert condition_to_dict(compiled.when) == expected_when
        # Verify strict types on 1 vs True
        if expected_when["value"] == 1:
            assert type(compiled.when.value) is int
        if expected_when["value"] is False:
            assert type(compiled.when.value) is bool

    mark_verified(
        "op.neq_is_not_equal_to",
        "op.neq_is_something_other_than",
        "op.lte_no_more_than",
        "op.gt_more_than",
        "op.lt_less_than",
        "op.in_multi_element",
        "op.in_single_element",
        "op.in_empty_list",
        "op.not_in_multi_element",
        "op.not_in_single_element",
        "op.not_in_empty_list",
        "op.contains_any_ignoring_case",
        "op.contains_any_empty_list",
        "op.is_missing_or_null",
        "literal.integer_positive_zero_negative_64bit",
        "literal.quoted_open_text_case_spacing_bangla",
        "literal.boolean_true_false_and_null",
        "literal.explicit_type_mismatch_number_and_string",
    )


# ---------------------------------------------------------------------------
# 5. Complete Keyword Table Verification: 12 Event Types, 36 Fields, 8 Facts, 49 Features
# ---------------------------------------------------------------------------


def test_all_12_event_types_and_published_enums_compile_from_plain_words() -> None:
    event_type_phrases = [
        ("it's a login", "LOGIN"),
        ("this event is a device change", "DEVICE_CHANGE"),
        ("this event is a SIM swap", "SIM_SWAP"),
        ("this event is a password reset", "PASSWORD_RESET"),
        ("this event is a beneficiary add", "BENEFICIARY_ADD"),
        ("it's a transfer", "TRANSFER"),
        ("this event is an MFS cash-out", "MFS_CASHOUT"),
        ("it's a card payment", "CARD_TXN"),
        ("this event is a bill payment", "BILL_PAY"),
        ("this event is a salary credit", "SALARY_CREDIT"),
        ("this event is an incoming remittance", "REMITTANCE_IN"),
        ("this event is an analyst verdict", "ANALYST_VERDICT"),
    ]
    seen_types: set[str] = set()
    for phrase, expected_type in event_type_phrases:
        rule = compile_text(
            f"If {phrase}, hold it as an account takeover, and keep checking the rest."
        )
        assert condition_to_dict(rule.when) == {
            "fact": "event.type",
            "op": "eq",
            "value": expected_type,
        }
        seen_types.add(expected_type)
    assert len(seen_types) == 12

    # Published enum plain-word phrases (§1.7)
    enum_cases = [
        ("sent by RTGS", "event.rail", "RTGS"),
        ("it's an internal transfer", "event.rail", "INTERNAL"),
        ("for expat family customers", "event.customer.segment", "EXPAT_FAMILY"),
        ("the customer is a student", "event.customer.segment", "STUDENT"),
        ("aged 60 or more", "event.customer.age_band", "60+"),
        ("the customer is aged 18-25", "event.customer.age_band", "18-25"),
        ("the card was used at a point of sale", "event.entry_mode", "POS"),
        ("it's an online card payment", "event.entry_mode", "ONLINE"),
        ("the analyst verdict is fraud", "event.verdict", "FRAUD"),
        ("the analyst verdict is legit", "event.verdict", "LEGIT"),
    ]
    for phrase, expected_fact, expected_val in enum_cases:
        rule = compile_text(
            f"If {phrase}, hold it as an account takeover, and keep checking the rest."
        )
        assert condition_to_dict(rule.when) == {
            "fact": expected_fact,
            "op": "eq",
            "value": expected_val,
        }

    mark_verified(
        "keywords.all_12_event_types",
        "literal.plain_enum_rail_segment_age_entry_verdict_event_type",
    )


def test_all_36_official_event_fields_compile_from_spoken_english() -> None:
    phrases_by_field: dict[str, str] = {
        "event.type": "the event type is transfer",
        "event.amount": "the amount is at least 1000 Taka",
        "event.account_id": 'the customer\'s own account at the bank is "A-113"',
        "event.customer.id": 'the customer is "C-113"',
        "event.customer.segment": "the customer's segment is salaried",
        "event.customer.age_band": "the customer's age band is 26-35",
        "event.customer.account_age_days": "days since the customer's account was opened is less than 30",
        "event.customer.last_active_days": "days since the customer was last active before tonight is at least 90",
        "event.customer.avg_monthly_out": "the customer's average monthly outgoing amount in Taka is 0",
        "event.customer.home_geo": 'the customer\'s usual city or district is "Rajshahi"',
        "event.geo": 'where this event was made is "Dhaka"',
        "event.device_id": 'the device used is "D-ff02"',
        "event.rail": "the transfer rail is NPSB",
        "event.memo": 'the memo is "gift"',
        "event.counterparty.account_id": 'the payee\'s account is "X-771"',
        "event.counterparty.bank": 'the payee\'s bank is "Eastern Bank"',
        "event.counterparty.name": 'the payee\'s name is "Rakib Traders"',
        "event.counterparty.first_seen": 'the date this customer first paid this payee is "2026-01-01"',
        "event.agent_id": 'the MFS agent who paid the cash out is "AG-901"',
        "event.card_id": 'the card used is "CARD-55"',
        "event.merchant.id": 'the merchant is "M-101"',
        "event.merchant.category": 'what the merchant sells is "GROCERY"',
        "event.merchant.country": 'the merchant\'s country is "BD"',
        "event.entry_mode": "how the card was used is online",
        "event.biller_category": 'what kind of bill is "ELECTRICITY"',
        "event.source": 'who paid the salary is "ByteCorp Ltd"',
        "event.source_country": 'where the remittance came from is "MY"',
        "event.success": "whether the login worked is false",
        "event.old_device_id": 'the device before the change is "D-old1"',
        "event.new_device_id": 'the device after the change is "D-new2"',
        "event.method": 'how the password was reset is "SMS_OTP"',
        "event.beneficiary.account_id": 'the account saved as a payee is "X-771"',
        "event.beneficiary.bank": 'the saved payee\'s bank is "Eastern Bank"',
        "event.beneficiary.name": 'the saved payee\'s name is "Rakib Traders"',
        "event.ref_seq": "the earlier event the verdict is about is 4",
        "event.verdict": "the analyst verdict is FRAUD",
    }
    assert set(phrases_by_field.keys()) == set(ALL_EVENT_FIELD_NAMES)
    for expected_field, clause in phrases_by_field.items():
        compiled = compile_text(
            f"If {clause}, hold it as an account takeover, and keep checking the rest."
        )
        assert isinstance(compiled.when, LeafCondition)
        assert compiled.when.fact == expected_field

    mark_verified("keywords.all_36_event_fields")


def test_all_8_official_builtin_facts_compile_from_spoken_english() -> None:
    phrases_by_builtin: dict[str, str] = {
        "account.balance": "what the customer could still spend just before this event is less than 20000 Taka",
        "txn.hour": "the hour a clock in Dhaka showed when the event happened is no more than 4",
        "txn.geo_is_home": "this transfer was made outside the customer's usual city",
        "txn.amount_pct_of_monthly_avg": "the amount is 250 percent or more of the customer's average monthly outgoing amount",
        "counterparty.is_new": "it's a transfer to a payee this customer has never paid before",
        "counterparty.first_seen_days": "how many days ago, counted on a calendar in Dhaka, the customer first paid this payee is less than 3",
        "counterparty.confirmed_fraud": "the bank's analysts have confirmed this payee as a fraudster",
        "counterparty.mins_since_beneficiary_add": "full minutes that had passed, when this event happened, since this customer last added this payee as a beneficiary is 15 or less",
    }
    assert set(phrases_by_builtin.keys()) == set(ALL_BUILTIN_FACT_NAMES)
    for expected_fact, clause in phrases_by_builtin.items():
        compiled = compile_text(
            f"If {clause}, decline it as an account takeover, and don't check any further rules."
        )
        assert isinstance(compiled.when, LeafCondition)
        assert compiled.when.fact == expected_fact

    mark_verified("keywords.all_8_builtin_facts")


def test_all_49_official_historical_features_compile_from_spoken_english() -> None:
    out4 = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"
    phrases_by_feature: dict[str, str] = {
        "f.agents_90m": "the number of different MFS agents among the earlier MFS cash-outs of the same account in the 90 minutes before this event, including this event, is at least 3",
        "f.bills_20m": "the number of earlier bill payments of the same account in the 20 minutes before this event is at least 2",
        "f.card_30m": "the number of earlier card payments of the same card in the 30 minutes before this event is at least 4",
        "f.card_cnt_5m": "the number of earlier card payments of the same card in the 5 minutes before this event is at least 2",
        "f.card_count_10m": "the number of earlier card payments of the same card in the 10 minutes before this event is at least 3",
        "f.card_max_120m": "the largest amount among the earlier card payments of the same card in the 120 minutes before this event, including this event, is at least 25000 Taka",
        "f.card_max_30m": "the largest amount among the earlier card payments of the same card in the 30 minutes before this event is at least 10000 Taka",
        "f.card_txn_15m": "the number of earlier card payments of the same card in the 15 minutes before this event is at least 3",
        "f.cash_count_60m": "the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event is at least 2",
        "f.cash_max_45m": "the largest amount among the earlier MFS cash-outs of the same account in the 45 minutes before this event is at least 15000 Taka",
        "f.cashouts_10m": "the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is at least 2",
        "f.cp_senders_30m": "the number of different sending accounts among the earlier transfers to the same payee account in the 30 minutes before this event, including this event, is at least 3",
        "f.cust_amt_60m": "the sum of amounts over the earlier transfers or logins of the same customer in the 60 minutes before this event is at least 50000 Taka",
        "f.dev_big_60m": "the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 in the 60 minutes before this event is at least 2",
        "f.dev_fail_30m": "the number of earlier failed logins of the same device in the 30 minutes before this event is at least 3",
        "f.dev_people_60m": "the number of different customers among the earlier logins or transfers of the same device in the 60 minutes before this event is at least 2",
        "f.devices_60m": "the number of different devices among the earlier logins of the same customer in the 60 minutes before this event is at least 2",
        "f.failed_25m": "the customer has failed to log in 3 or more times in the 25 minutes before this event",
        "f.failed_logins_20m": "the customer has failed to log in 2 or more times in the 20 minutes before this event",
        "f.failed_logins_30m": "the customer has failed to log in 2 or more times in the 30 minutes before this event",
        "f.failed_logins_45m": "the customer has failed to log in 2 or more times in the 45 minutes before this event",
        "f.failed_logins_60m": "the customer has failed to log in 4 or more times in the 60 minutes before this event",
        "f.last_memo": 'the memo of the latest earlier transfer of the same account is "bonus"',
        "f.last_out_memo": 'the memo of the latest earlier transfer or MFS cash-out of the same account is "cash"',
        "f.last_reset_method": 'the method of the latest earlier password reset of the same customer is "CALL_CENTER"',
        "f.mins_since_device_change": "the customer's latest device change was 30 minutes ago or less",
        "f.mins_since_fail": "the customer's latest failed login was 10 minutes ago or less",
        "f.mins_since_login": "the customer's latest successful login was 5 minutes ago or less",
        "f.mins_since_out": f"whole minutes since the latest earlier {out4} of the same account is 2 or less",
        "f.mins_since_reset": "the customer's password was reset 20 minutes ago or less",
        "f.mins_since_sim_swap": "the customer's SIM was swapped 60 minutes ago or less",
        "f.new_device": 'the new device of the latest earlier device change of the same customer is "D-new2"',
        "f.out_cnt_60m": f"the number of earlier {out4} of the same account in the 60 minutes before this event is at least 5",
        "f.out_count_10m": f"this account already made at least 1 {out4} in the 10 minutes before this one",
        "f.out_count_15m": f"the number of earlier {out4} of the same account in the 15 minutes before this event is at least 2",
        "f.out_count_20m": f"the number of earlier {out4} of the same account in the 20 minutes before this event is at least 2",
        "f.out_count_25m": f"the number of earlier {out4} of the same account in the 25 minutes before this event is at least 3",
        "f.out_count_30m": f"the number of earlier {out4} of the same account in the 30 minutes before this event is at least 3",
        "f.out_new_sum_90m": "the sum of amounts over the earlier transfers of the same account to new payees in the 90 minutes before this event is at least 40000 Taka",
        "f.out_sum_30m_inc": f"the sum of amounts over the earlier {out4} of the same account in the 30 minutes before this event, including this event, is at least 60000 Taka",
        "f.out_sum_15m": f"the sum of amounts over the earlier {out4} of the same account in the 15 minutes before this event is at least 20000 Taka",
        "f.out_sum_30m": f"the sum of amounts over the earlier {out4} of the same account in the 30 minutes before this event is at least 30000 Taka",
        "f.out_sum_60m": f"the sum of amounts over the earlier {out4} of the same account in the 60 minutes before this event is at least 50000 Taka",
        "f.out_sum_90m": f"the sum of amounts over the earlier {out4} of the same account in the 90 minutes before this event is at least 75000 Taka",
        "f.payers_60m": "the number of different sending accounts among the earlier transfers to the same payee account in the 60 minutes before this event is at least 3",
        "f.senders_15m": "the number of different sending accounts among the earlier transfers to the same payee account in the 15 minutes before this event, including this event, is at least 2",
        "f.senders_to_cp_60m": "the number of different sending accounts among the earlier transfers to the same payee account in the 60 minutes before this event, including this event, is at least 4",
        "f.small_card_10m": "the number of earlier card payments of the same card whose amount is at most 100 in the 10 minutes before this event is at least 3",
        "f.tr_max_60m": "the largest amount among the earlier transfers of the same account in the 60 minutes before this event is at least 30000 Taka",
    }

    assert len(phrases_by_feature) == 49
    assert set(phrases_by_feature.keys()) == set(ALL_FEATURE_NAMES)

    for expected_feature, clause in phrases_by_feature.items():
        compiled = compile_text(
            f"If {clause}, hold it for the analysts as mule activity, and keep checking the rest."
        )
        assert isinstance(compiled.when, LeafCondition), f"Failed on {expected_feature}"
        assert compiled.when.fact == expected_feature, (
            f"Expected {expected_feature}, got {compiled.when.fact!r} for clause: {clause}"
        )

    mark_verified("keywords.all_49_historical_features")


# ---------------------------------------------------------------------------
# 6. Missing Concepts vs. Genuinely Invalid Grammar (Rule Language §1.1, §1.6, §1.8 / A2)
# ---------------------------------------------------------------------------


def test_valid_undefined_concepts_and_windows_compile_to_missing_facts() -> None:
    compiler = DeterministicRuleCompiler()
    rs = RulesetBlock.model_validate(
        {
            "version": "R-UNDEF",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-U-1",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the customer's internal risk score is at least 85, hold it as an account takeover, and keep checking the rest.",
                },
                {
                    "id": "R-U-2",
                    "priority": 20,
                    "enabled": True,
                    # 15-minute failed logins window does NOT exist in Keyword Table (only 20, 25, 30, 45, 60)
                    "text": "If the customer has failed to log in 3 or more times in the 15 minutes before this event, decline it as an account takeover, and don't check any further rules.",
                },
                {
                    "id": "R-U-3",
                    "priority": 30,
                    "enabled": True,
                    # Outgoing count in 45 minutes does NOT exist in Keyword Table (only 10, 15, 20, 25, 30, 60)
                    "text": "If the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 45 minutes before this event is at least 3, hold it as mule activity, and keep checking the rest.",
                },
            ],
        }
    )

    compiled_rs = compiler.compile_ruleset(rs)
    assert len(compiled_rs.rules) == 3
    for r in compiled_rs.rules:
        assert isinstance(r.when, LeafCondition)
        assert r.when.fact.startswith("undefined.")
    # Problem Statement §8.2: non-table undefined facts are NOT included in gradable response.facts
    assert compiled_rs.enabled_gradable_facts == ()

    mark_verified(
        "missing.undefined_concept_noun_phrase",
        "missing.undefined_feature_window",
    )


@pytest.mark.parametrize(
    "invalid_text",
    [
        # Empty / gibberish
        "",
        "   ",
        "This is not a rule at all.",
        # Forbidden code identifiers & rule ID (§1.7 Names)
        "If event.amount is at least 50000, hold it as an account takeover, and keep checking the rest.",
        "If f.out_count_10m is at least 1, hold it as an account takeover, and keep checking the rest.",
        "If account.balance is less than 1000, hold it as an account takeover, and keep checking the rest.",
        "If counterparty.is_new is true, hold it as an account takeover, and keep checking the rest.",
        "If it's a CARD_TXN, hold it as card testing, and keep checking the rest.",
        "If account_id is \"A-113\", hold it as an account takeover, and keep checking the rest.",
        "If the amount is at least 50000, hold it as ACCOUNT_TAKEOVER, and keep checking the rest.",
        "If the amount for R-ADV-99 is at least 50000, hold it as an account takeover, and keep checking the rest.",
        # Symbolic operators
        "If the amount >= 50000, hold it as an account takeover, and keep checking the rest.",
        "If the amount == 50000, hold it as an account takeover, and keep checking the rest.",
        # Forbidden vague boundaries & bad numbers (§1.7 Numbers & Boundaries)
        "If the amount is over 50000 Taka, hold it as an account takeover, and keep checking the rest.",
        "If the amount is under 100 Taka, hold it as card testing, and keep checking the rest.",
        "If the amount is above 50000 Taka, hold it as an account takeover, and keep checking the rest.",
        "If the amount is below 100 Taka, hold it as card testing, and keep checking the rest.",
        "If the amount is between 10000 and 50000 Taka, hold it as an account takeover, and keep checking the rest.",
        "If the amount is around 50000 Taka, hold it as an account takeover, and keep checking the rest.",
        "If the customer's SIM was swapped within 60 minutes, hold it as an account takeover, and keep checking the rest.",
        "If the amount is 50,000 Taka or more, hold it as an account takeover, and keep checking the rest.",
        "If the amount is 50k or more, hold it as an account takeover, and keep checking the rest.",
        "If the amount is 500.50 or more, hold it as an account takeover, and keep checking the rest.",
        "If the customer's SIM was swapped in an hour, hold it as an account takeover, and keep checking the rest.",
        "If the customer's SIM was swapped sixty minutes ago or less, hold it as an account takeover, and keep checking the rest.",
        "If the customer has failed to log in two or more times in the 45 minutes before this event, hold it as an account takeover, and keep checking the rest.",
        # Forbidden 'unless', outcome synonyms, missing stop/reason, illegal freeze
        "Approve it with no fraud reason and keep checking the rest unless the amount is at least 50000 Taka.",
        "If the amount is at least 50000 Taka, block it as an account takeover, and don't check any further rules.",
        "If the amount is at least 50000 Taka, reject it as an account takeover, and don't check any further rules.",
        "If the amount is at least 50000 Taka, flag it as an account takeover, and keep checking the rest.",
        "If the amount is at least 50000 Taka, allow it with no fraud reason, and keep checking the rest.",
        "If the amount is at least 50000 Taka, stop it as an account takeover, and don't check any further rules.",
        "If the amount is at least 50000 Taka, hold it as an account takeover.",  # missing stop
        "If the amount is at least 50000 Taka, decline it, and don't check any further rules.",  # missing reason
        "If the amount is at least 50000 Taka, hold it as an account takeover, freeze the account, and keep checking the rest.",  # freeze on HOLD
        "If the amount is at least 50000 Taka, approve it with no fraud reason, freeze the account, and don't check any further rules.",  # freeze on APPROVE
        "Decline it as an account takeover and don't check any further rules.",  # missing condition
        # Bare 'A and B or C', unbalanced quotes/parens, count mismatch, type syntax errors
        "If the amount is at least 50000 Taka and the payee is new or sent by RTGS, decline it as an account takeover, and don't check any further rules.",
        'If the memo is "unclosed quote, hold it as an account takeover, and keep checking the rest.',
        "If (the amount is at least 50000 Taka, hold it as an account takeover, and keep checking the rest.",
        "Decline it as an account takeover when three things come together: the amount is at least 50000 Taka, and the payee is new. Once that matches, don't check any further rules.",
        'If the amount is at least "fifty", hold it as an account takeover, and keep checking the rest.',
        "If the memo contains any of these, ignoring case: 12345, hold it as an account takeover, and keep checking the rest.",
        'If the memo contains "cash", hold it as an account takeover, and keep checking the rest.',
        "If the memo is unquoted_word_here, hold it as an account takeover, and keep checking the rest.",
        "If the customer's SIM card, hold it as an account takeover, and keep checking the rest.",
        "If the amount is is 50000 Taka, hold it as an account takeover, and keep checking the rest.",
    ],
)
def test_adversarial_invalid_grammar_raises_compilation_failed_never_coerced(
    invalid_text: str,
) -> None:
    with pytest.raises(CompilationFailedError):
        compile_text(invalid_text, rule_id="R-ADV-99")

    mark_verified(
        "invalid.code_identifiers_and_rule_id",
        "invalid.vague_boundaries_and_bad_numbers",
        "invalid.unless_and_outcome_synonyms_and_bad_freeze",
        "invalid.bare_and_or_and_broken_syntax",
    )


def test_duplicate_rule_ids_in_ruleset_raise_compilation_failed_and_cache_works() -> None:
    compiler = DeterministicRuleCompiler()
    text = "If the amount is at least 50000 Taka, hold it as an account takeover, and keep checking the rest."
    rs_dup = RulesetBlock.model_validate(
        {
            "version": "R-DUP",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {"id": "R-1", "priority": 10, "enabled": True, "text": text},
                {"id": "R-1", "priority": 20, "enabled": True, "text": text},
            ],
        }
    )
    with pytest.raises(CompilationFailedError):
        compiler.compile_ruleset(rs_dup)

    # Cache populated once for identical text across valid distinct rule IDs
    rs_ok = RulesetBlock.model_validate(
        {
            "version": "R-OK",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {"id": "R-1", "priority": 10, "enabled": True, "text": text},
                {"id": "R-2", "priority": 20, "enabled": False, "text": text},
            ],
        }
    )
    compiled = compiler.compile_ruleset(rs_ok)
    assert compiler.cache_size == 1
    assert len(compiled.rules) == 2
    assert len(compiled.sorted_enabled_rules) == 1


# ---------------------------------------------------------------------------
# 7. Final Gate: Every Documented Grammar Construction Must Be Verified Above
# ---------------------------------------------------------------------------


def test_zz_grammar_coverage_gate_verifies_every_documented_construction_tested() -> None:
    untested = DOCUMENTED_GRAMMAR_CONSTRUCTIONS - VERIFIED_CONSTRUCTIONS
    assert untested == set(), f"Untested documented grammar constructions: {sorted(untested)}"
