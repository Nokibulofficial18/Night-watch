"""Phase 5 AST & operator evaluator tests: all 10 operators, strict JSON types, NFC Unicode, priority, stop, freeze, and A1 aggregation."""

from typing import Any
import unicodedata

from fastapi.testclient import TestClient
import pytest

from app.domain.constants import Decision, FraudFamilyReason, RuleDecision
from app.main import create_app
from app.rules.ast_nodes import (
    ALL_OPERATORS,
    AllCondition,
    AnyCondition,
    LeafCondition,
    NotCondition,
    Operator,
)
from app.rules.compiler import DeterministicRuleCompiler
from app.rules.evaluator import AstRuleEvaluator, evaluate_condition, evaluate_operator
from app.schemas.events import RulesetBlock, SessionConfigBlock
from app.storage.base import SessionState
from app.validation.validator import validate_event_dict
from tests.conftest import build_valid_event, make_session_start


def make_eval_session(rules_payload: dict[str, Any], *, balance: int = 100_000) -> SessionState:
    compiler = DeterministicRuleCompiler()
    start_dict = make_session_start("S-EVAL", balance=balance)
    start_dict["config"]["rules"] = rules_payload
    config = SessionConfigBlock.model_validate(start_dict["config"])
    compiled = compiler.compile_ruleset(config.rules)
    return SessionState.from_session_start(
        session_id="S-EVAL",
        config=config,
        active_raw_ruleset=config.rules,
        compiled_ruleset=compiled,
    )


# ---------------------------------------------------------------------------
# 1. Exhaustive Unit Tests for All 10 Official Operators (Rule Language §1.4)
# ---------------------------------------------------------------------------


def test_all_10_official_operators_registered() -> None:
    assert {op.value for op in ALL_OPERATORS} == {
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
        "is_missing",
    }


def test_operator_eq_strict_types_null_empty_zero_and_booleans() -> None:
    # Exact same-type matches
    assert evaluate_operator(Operator.EQ, 0, 0) is True
    assert evaluate_operator(Operator.EQ, -5, -5) is True
    assert evaluate_operator(Operator.EQ, 10**22, 10**22) is True
    assert evaluate_operator(Operator.EQ, True, True) is True
    assert evaluate_operator(Operator.EQ, False, False) is True
    assert evaluate_operator(Operator.EQ, "", "") is True
    assert evaluate_operator(Operator.EQ, "Cash", "Cash") is True

    # Exact case-sensitivity and no whitespace trimming on strings
    assert evaluate_operator(Operator.EQ, "Cash", "cash") is False
    assert evaluate_operator(Operator.EQ, "Cash", " Cash ") is False

    # Strict bool != int != str (§1.4: "whether the payee is new equals the number 1" -> false!)
    assert evaluate_operator(Operator.EQ, True, 1) is False
    assert evaluate_operator(Operator.EQ, 1, True) is False
    assert evaluate_operator(Operator.EQ, False, 0) is False
    assert evaluate_operator(Operator.EQ, 0, False) is False
    assert evaluate_operator(Operator.EQ, 7000, "7000") is False
    assert evaluate_operator(Operator.EQ, "7000", 7000) is False
    assert evaluate_operator(Operator.EQ, True, "true") is False

    # Missing / null fact or null value -> always False for eq
    assert evaluate_operator(Operator.EQ, None, None) is False
    assert evaluate_operator(Operator.EQ, None, 0) is False
    assert evaluate_operator(Operator.EQ, None, False) is False
    assert evaluate_operator(Operator.EQ, None, "") is False
    assert evaluate_operator(Operator.EQ, 0, None) is False


def test_operator_neq_strict_types_and_missing_returns_false() -> None:
    # Same JSON type, unequal values -> True
    assert evaluate_operator(Operator.NEQ, 10, 20) is True
    assert evaluate_operator(Operator.NEQ, 0, 1) is True
    assert evaluate_operator(Operator.NEQ, True, False) is True
    assert evaluate_operator(Operator.NEQ, "BD", "IN") is True
    assert evaluate_operator(Operator.NEQ, "Cash", "cash") is True
    assert evaluate_operator(Operator.NEQ, "", " ") is True

    # Same JSON type, equal values -> False
    assert evaluate_operator(Operator.NEQ, 10, 10) is False
    assert evaluate_operator(Operator.NEQ, False, False) is False
    assert evaluate_operator(Operator.NEQ, "", "") is False

    # CRITICAL (§1.4 Wanted Box): Missing/null OR type mismatch returns False even for neq!
    assert evaluate_operator(Operator.NEQ, None, "BD") is False
    assert evaluate_operator(Operator.NEQ, None, 0) is False
    assert evaluate_operator(Operator.NEQ, None, None) is False
    assert evaluate_operator(Operator.NEQ, True, 1) is False
    assert evaluate_operator(Operator.NEQ, True, 0) is False
    assert evaluate_operator(Operator.NEQ, 7000, "9999") is False
    assert evaluate_operator(Operator.NEQ, 100, None) is False


def test_operators_gt_gte_lt_lte_boundaries_bigints_and_bool_rejection() -> None:
    big = 10**25
    # Boundaries
    assert evaluate_operator(Operator.GT, 10, 9) is True
    assert evaluate_operator(Operator.GT, 10, 10) is False
    assert evaluate_operator(Operator.GTE, 10, 10) is True
    assert evaluate_operator(Operator.GTE, 9, 10) is False
    assert evaluate_operator(Operator.LT, -5, 0) is True
    assert evaluate_operator(Operator.LT, 0, 0) is False
    assert evaluate_operator(Operator.LTE, 0, 0) is True
    assert evaluate_operator(Operator.LTE, 1, 0) is False
    assert evaluate_operator(Operator.GT, big + 1, big) is True
    assert evaluate_operator(Operator.LTE, big, big) is True

    # Booleans, strings, floats, and None MUST return False on all 4 numeric operators
    for op in (Operator.GT, Operator.GTE, Operator.LT, Operator.LTE):
        assert evaluate_operator(op, None, 0) is False
        assert evaluate_operator(op, True, 0) is False
        assert evaluate_operator(op, False, 1) is False
        assert evaluate_operator(op, 1, True) is False
        assert evaluate_operator(op, "50", 10) is False
        assert evaluate_operator(op, 50.0, 10) is False


def test_operators_in_and_not_in_strict_types_empty_arrays_and_missing() -> None:
    # in: positive, negative, empty array, mixed-type elements
    assert evaluate_operator(Operator.IN, "RTGS", ["NPSB", "BEFTN", "RTGS"]) is True
    assert evaluate_operator(Operator.IN, "SWIFT", ["NPSB", "BEFTN", "RTGS"]) is False
    assert evaluate_operator(Operator.IN, "RTGS", []) is False
    assert evaluate_operator(Operator.IN, True, [1, "true", 0]) is False
    assert evaluate_operator(Operator.IN, True, [1, True]) is True
    assert evaluate_operator(Operator.IN, 1, [True, "1"]) is False
    assert evaluate_operator(Operator.IN, 0, [False, 0]) is True
    assert evaluate_operator(Operator.IN, "", [""]) is True
    assert evaluate_operator(Operator.IN, None, [None, "BD"]) is False

    # not_in: positive, negative, empty array -> True, missing fact -> False!
    assert evaluate_operator(Operator.NOT_IN, "US", ["BD", "IN"]) is True
    assert evaluate_operator(Operator.NOT_IN, "BD", ["BD", "IN"]) is False
    assert evaluate_operator(Operator.NOT_IN, "BD", ["BD"]) is False
    assert evaluate_operator(Operator.NOT_IN, "BD", []) is True
    assert evaluate_operator(Operator.NOT_IN, 0, []) is True
    assert evaluate_operator(Operator.NOT_IN, "", []) is True
    # Element of different type never equals fact: True is NOT in [1, 0, "true"] -> True!
    assert evaluate_operator(Operator.NOT_IN, True, [1, 0, "true"]) is True
    # Missing/null fact on not_in MUST be False (§1.4 Wanted Box)
    assert evaluate_operator(Operator.NOT_IN, None, ["BD"]) is False
    assert evaluate_operator(Operator.NOT_IN, None, []) is False


def test_operator_contains_any_unicode_nfc_case_empty_string_and_type_checks() -> None:
    # Case-insensitive ASCII substring matching
    assert evaluate_operator(Operator.CONTAINS_ANY, "Invest BONUS today", ["cash", "bonus"]) is True
    assert evaluate_operator(Operator.CONTAINS_ANY, "Monthly rent", ["cash", "bonus"]) is False

    # Empty array -> False
    assert evaluate_operator(Operator.CONTAINS_ANY, "Invest bonus", []) is False

    # Empty-string element "" matches ANY present string (including ""), but NOT None! (§1.4)
    assert evaluate_operator(Operator.CONTAINS_ANY, "anything", [""]) is True
    assert evaluate_operator(Operator.CONTAINS_ANY, "", [""]) is True
    assert evaluate_operator(Operator.CONTAINS_ANY, "", ["a"]) is False
    assert evaluate_operator(Operator.CONTAINS_ANY, None, [""]) is False

    # Unicode NFC normalization: decomposed NFD haystack vs composed NFC needle (and vice versa)
    latin_nfd = unicodedata.normalize("NFD", "Café Bonus")  # 'e' + '\u0301'
    latin_nfc_needle = unicodedata.normalize("NFC", "CAFÉ")  # '\u00c9'
    assert latin_nfd != unicodedata.normalize("NFC", "Café Bonus")
    assert evaluate_operator(Operator.CONTAINS_ANY, latin_nfd, [latin_nfc_needle]) is True
    assert evaluate_operator(Operator.CONTAINS_ANY, latin_nfc_needle, [unicodedata.normalize("NFD", "café")]) is True

    # Bangla Unicode NFC normalization: decomposed ড় (\u09a1\u09bc) & ো (\u09c7\u09be) vs composed NFC
    bangla_decomposed = "ব\u09a1\u09bc ল\u09c7\u09beন বোনাস"
    bangla_composed_needle = unicodedata.normalize("NFC", "বড় লোন")
    assert evaluate_operator(Operator.CONTAINS_ANY, bangla_decomposed, [bangla_composed_needle]) is True

    # Non-string fact or non-string array element -> False
    assert evaluate_operator(Operator.CONTAINS_ANY, 12345, ["123"]) is False
    assert evaluate_operator(Operator.CONTAINS_ANY, True, ["true"]) is False
    assert evaluate_operator(Operator.CONTAINS_ANY, "12345", [123]) is False


def test_operator_is_missing_distinguishes_null_from_empty_zero_and_false() -> None:
    assert evaluate_operator(Operator.IS_MISSING, None, None) is True
    assert evaluate_operator(Operator.IS_MISSING, None, True) is True
    # Present values (including "", 0, False) are NOT missing! (§1.4, §1.5)
    assert evaluate_operator(Operator.IS_MISSING, "", None) is False
    assert evaluate_operator(Operator.IS_MISSING, 0, None) is False
    assert evaluate_operator(Operator.IS_MISSING, False, None) is False
    assert evaluate_operator(Operator.IS_MISSING, "null", None) is False


def test_not_condition_inverts_missing_and_type_mismatch_false_into_true() -> None:
    lookup = lambda name: {"counterparty.is_new": True}.get(name, None)

    # §1.4 example: counterparty.is_new (True) eq 1 (int) -> False; wrapped in not -> True!
    mismatch_leaf = LeafCondition("counterparty.is_new", Operator.EQ, 1)
    assert evaluate_condition(mismatch_leaf, lookup) is False
    assert evaluate_condition(NotCondition(mismatch_leaf), lookup) is True

    # Missing fact with not_in ["BD"] -> False; wrapped in not -> True! (§1.4 Wanted Box)
    missing_not_in = LeafCondition("event.merchant.country", Operator.NOT_IN, ["BD"])
    assert evaluate_condition(missing_not_in, lookup) is False
    assert evaluate_condition(NotCondition(missing_not_in), lookup) is True

    # Empty all -> True; empty any -> False
    assert evaluate_condition(AllCondition(()), lookup) is True
    assert evaluate_condition(AnyCondition(()), lookup) is False


# ---------------------------------------------------------------------------
# 2. Priority Ordering, Disabled Rules, Stop, Freeze & Multi-Match (A1 & A5)
# ---------------------------------------------------------------------------


def test_priority_codepoint_tiebreak_disabled_skip_and_stop_short_circuit() -> None:
    ruleset = {
        "version": "R-ORDER",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-DISABLED-00",
                "priority": -100,
                "enabled": False,
                "text": "If the number of earlier card payments of the same card in the 30 minutes before this event is at least 0, decline it as card testing, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-B",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 5000 Taka, decline it as mule activity, and don't check any further rules.",
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 5000 Taka, hold it as an account takeover, and keep checking the rest.",
            },
            {
                "id": "R-C-AFTER-STOP",
                "priority": 20,
                "enabled": True,
                "text": "If what the customer could still spend just before this event is at least 1 Taka, hold it as a social engineering scam, and keep checking the rest.",
            },
        ],
    }
    session = make_eval_session(ruleset)
    evaluator = AstRuleEvaluator()
    ev = validate_event_dict(build_valid_event("TRANSFER", session_id="S-EVAL", seq=2))

    result = evaluator.evaluate(session, ev)
    # R-DISABLED-00 skipped completely (f.card_30m NOT in facts!).
    # Tie at priority 10 broken by id ascending: "R-A" < "R-B"!
    # R-A matches (HOLD, ACCOUNT_TAKEOVER, stop=False) -> R-B matches (DECLINE, MULE_ACTIVITY, stop=True) -> stops before R-C-AFTER-STOP!
    assert result.matched_rules == ["R-A", "R-B"]
    assert result.decision == RuleDecision.DECLINE  # Clarification 1: DECLINE > HOLD > APPROVE
    assert result.reason_codes == ["MULE_ACTIVITY"]  # Clarification 2: reasons only from winning DECLINE rule(s)
    assert result.any_matched_decline_freeze is False
    # A5 (§8.2): account.balance IS read by enabled rule R-C-AFTER-STOP, while disabled R-DISABLED-00's f.card_30m is excluded!
    assert result.facts == {"account.balance": 100000}


def test_multi_match_reason_deduplication_none_stripping_and_empty_ruleset_default() -> None:
    ruleset = {
        "version": "R-MULTI",
        "default": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION"},
        "rules": [
            {
                "id": "R-1",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is at least 1000 Taka, approve it with no fraud reason, and keep checking the rest.",
            },
            {
                "id": "R-2",
                "priority": 2,
                "enabled": True,
                "text": "If the amount is at least 2000 Taka, hold it as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-3",
                "priority": 3,
                "enabled": True,
                "text": "If the amount is at least 3000 Taka, hold it as mule activity, and keep checking the rest.",
            },
        ],
    }
    session = make_eval_session(ruleset)
    evaluator = AstRuleEvaluator()

    # Amount 15,000 matches R-1 (APPROVE, NONE), R-2 (HOLD, MULE_ACTIVITY), R-3 (HOLD, MULE_ACTIVITY)
    ev_high = validate_event_dict(build_valid_event("TRANSFER", session_id="S-EVAL", seq=2))
    res_high = evaluator.evaluate(session, ev_high)
    assert res_high.decision == RuleDecision.HOLD
    assert res_high.matched_rules == ["R-1", "R-2", "R-3"]
    assert res_high.reason_codes == ["MULE_ACTIVITY"]  # NONE stripped, duplicate MULE_ACTIVITY removed!

    # Amount 1,500 matches ONLY R-1 (APPROVE, NONE) -> reason_codes falls back to ["NONE"]
    ev_mid_dict = build_valid_event("TRANSFER", session_id="S-EVAL", seq=3)
    ev_mid_dict["amount"] = 1500
    res_mid = evaluator.evaluate(session, validate_event_dict(ev_mid_dict))
    assert res_mid.decision == RuleDecision.APPROVE
    assert res_mid.matched_rules == ["R-1"]
    assert res_mid.reason_codes == ["NONE"]

    # Amount 500 matches ZERO rules -> uses ruleset default (HOLD, DORMANT_REACTIVATION)
    ev_low_dict = build_valid_event("TRANSFER", session_id="S-EVAL", seq=4)
    ev_low_dict["amount"] = 500
    res_low = evaluator.evaluate(session, validate_event_dict(ev_low_dict))
    assert res_low.decision == RuleDecision.HOLD
    assert res_low.matched_rules == []
    assert res_low.reason_codes == ["DORMANT_REACTIVATION"]

    # Empty ruleset: rules == []
    empty_session = make_eval_session(
        {
            "version": "R-EMPTY",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        }
    )
    res_empty = evaluator.evaluate(empty_session, ev_high)
    assert res_empty.decision == RuleDecision.APPROVE
    assert res_empty.matched_rules == []
    assert res_empty.reason_codes == ["NONE"]
    assert res_empty.facts == {}


def test_pipeline_integration_freeze_hold_capacity_and_money_in_non_money_bypass() -> None:
    client = TestClient(create_app())

    start = make_session_start("S-PIPE", balance=50_000)
    start["config"]["hold_capacity_per_hour"] = 1
    start["config"]["rules"] = {
        "version": "R-PIPE",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD-10K",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 10000 Taka, hold it for the analysts as an account takeover, and keep checking the rest.",
            },
            {
                "id": "R-DECLINE-FRZ-40K",
                "priority": 20,
                "enabled": True,
                "text": "If what the customer could still spend just before this event is at least 1 Taka and the amount is at least 40000 Taka, decline it as mule activity, freeze the account, and don't check any further rules.",
            },
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    # 1. Non-money LOGIN & money-in SALARY_CREDIT bypass outgoing rules completely
    assert client.post("/decide", json=build_valid_event("LOGIN", session_id="S-PIPE", seq=2)).json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
    sal = build_valid_event("SALARY_CREDIT", session_id="S-PIPE", seq=3)
    sal["amount"] = 50_000  # Even >= 40,000, money-in NEVER runs rules or freezes!
    r_sal = client.post("/decide", json=sal)
    assert r_sal.json()["decision"] == "APPROVE"
    assert r_sal.json()["matched_rules"] == []
    assert "facts" not in r_sal.json()
    assert r_sal.json()["balance_after"] == 100_000

    # 2. First 15,000 TRANSFER -> matches R-HOLD-10K -> HOLD (consumes 1/1 hourly capacity)
    tr1 = build_valid_event("TRANSFER", session_id="S-PIPE", seq=4)
    tr1["amount"] = 15_000
    r_tr1 = client.post("/decide", json=tr1)
    assert r_tr1.json()["decision"] == "HOLD"
    assert r_tr1.json()["matched_rules"] == ["R-HOLD-10K"]
    assert r_tr1.json()["facts"] == {"account.balance": 100_000}
    assert r_tr1.json()["balance_after"] == 85_000

    # 3. Second 15,000 TRANSFER in same Dhaka hour -> HOLD upgraded at Step 5 to APPROVE HOLD_CAPACITY_EXCEEDED
    tr2 = build_valid_event("TRANSFER", session_id="S-PIPE", seq=5)
    tr2["amount"] = 15_000
    r_tr2 = client.post("/decide", json=tr2)
    assert r_tr2.json()["decision"] == "APPROVE"
    assert r_tr2.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r_tr2.json()["matched_rules"] == ["R-HOLD-10K"]
    assert r_tr2.json()["balance_after"] == 70_000

    # 4. 45,000 TRANSFER -> matches BOTH R-HOLD-10K and R-DECLINE-FRZ-40K -> DECLINE + FREEZE!
    tr3 = build_valid_event("TRANSFER", session_id="S-PIPE", seq=6)
    tr3["amount"] = 45_000
    r_tr3 = client.post("/decide", json=tr3)
    assert r_tr3.json()["decision"] == "DECLINE"
    assert r_tr3.json()["matched_rules"] == ["R-HOLD-10K", "R-DECLINE-FRZ-40K"]
    assert r_tr3.json()["reason_codes"] == ["MULE_ACTIVITY"]
    assert r_tr3.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]
    assert r_tr3.json()["balance_after"] == 70_000

    # 5. Subsequent money-out stops at Step 2 ACCOUNT_FROZEN without running rules
    tr4 = build_valid_event("BILL_PAY", session_id="S-PIPE", seq=7)
    tr4["amount"] = 500
    r_tr4 = client.post("/decide", json=tr4)
    assert r_tr4.json()["decision"] == "DECLINE"
    assert r_tr4.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert r_tr4.json()["matched_rules"] == []
    assert "facts" not in r_tr4.json()
