"""Phase 3 tests: Atomic integer banking ledger, 7-step decision pipeline, holds, verdicts, freezes, and capacity."""

import asyncio
import copy
import random
from typing import Any, Callable

from fastapi.testclient import TestClient
import httpx
import pytest

from app.domain.constants import CANONICAL_ACK_RESPONSE, RuleDecision
from app.domain.ledger import MoneyOutEvent, SessionLedger
from app.domain.ledger_models import AccountState, HoldStatus, RuleEvaluationResult, dhaka_hour_bucket
from app.domain.sequencer import ManualMonotonicClock
from app.main import create_app
from app.schemas.events import AccountConfigItem
from app.storage.base import SessionState
from app.storage.memory import InMemorySessionStore
from app.validation.validator import validate_event_dict
from tests.conftest import build_valid_event, make_ruleset, make_session_start


class ProgrammableRuleEvaluator:
    """
    Deterministic Step 4 test double allowing tests to configure rule outcomes
    per seq or via a predicate without implementing Phase 5's NL rule compiler.
    """

    def __init__(
        self,
        default_result: RuleEvaluationResult | None = None,
        by_seq: dict[int, RuleEvaluationResult] | None = None,
        fn: Callable[[SessionState, MoneyOutEvent], RuleEvaluationResult] | None = None,
    ) -> None:
        self.default_result = default_result or RuleEvaluationResult(
            decision=RuleDecision.APPROVE,
            reason_codes=["NONE"],
            matched_rules=[],
            any_matched_decline_freeze=False,
            facts={},
        )
        self.by_seq: dict[int, RuleEvaluationResult] = dict(by_seq or {})
        self.fn = fn
        self.evaluated_seqs: list[int] = []

    def evaluate(self, session: SessionState, event: MoneyOutEvent) -> RuleEvaluationResult:
        self.evaluated_seqs.append(event.seq)
        if self.fn is not None:
            return self.fn(session, event)
        return self.by_seq.get(event.seq, self.default_result)


# ---------------------------------------------------------------------------
# 1. SESSION_START account opening balances & integer invariants
# ---------------------------------------------------------------------------


def test_01_session_start_opening_balances_and_integer_invariants() -> None:
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store))

    start = make_session_start(
        "S-open",
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 80_000},
            {"account_id": "A-200", "customer_id": "C-200", "balance": 125_500},
            {"account_id": "A-ZERO", "customer_id": "C-ZERO", "balance": 0},
        ],
    )
    resp = client.post("/decide", json=start)
    assert resp.status_code == 200
    assert resp.json() == CANONICAL_ACK_RESPONSE

    state = asyncio.run(store.get_session("S-open"))
    assert state is not None
    assert state.ledger.get_available_balance("A-113") == 80_000
    assert state.ledger.get_posted_balance("A-113") == 80_000
    assert state.ledger.get_reserved_amount("A-113") == 0
    assert state.ledger.get_available_balance("A-200") == 125_500
    assert state.ledger.get_available_balance("A-ZERO") == 0
    assert state.ledger.frozen_accounts == set()
    state.ledger.verify_all_invariants()

    # Floating-point and boolean monetary values are strictly rejected by AccountState
    with pytest.raises(TypeError):
        AccountState(
            account_id="A-float",
            customer_id="C-1",
            opening_balance=100.0,  # type: ignore[arg-type]
            available_balance=100,
        )
    with pytest.raises(TypeError):
        AccountState(
            account_id="A-bool",
            customer_id="C-1",
            opening_balance=True,  # type: ignore[arg-type]
            available_balance=1,
        )


# ---------------------------------------------------------------------------
# 2. APPROVE debit across all 4 money-out event types
# ---------------------------------------------------------------------------


def test_02_approve_debits_atomically_across_all_outgoing_types() -> None:
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store))
    assert client.post("/decide", json=make_session_start("S-app", balance=50_000)).status_code == 200

    expected_remaining = 50_000
    outgoing = [
        (2, "TRANSFER", 15_000),
        (3, "MFS_CASHOUT", 5_000),
        (4, "CARD_TXN", 1_200),
        (5, "BILL_PAY", 3_200),
    ]
    for seq, ev_type, amt in outgoing:
        ev = build_valid_event(ev_type, session_id="S-app", seq=seq)
        ev["amount"] = amt
        r = client.post("/decide", json=ev)
        assert r.status_code == 200
        expected_remaining -= amt
        body = r.json()
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["NONE"]
        assert body["matched_rules"] == []
        assert body["actions"] == []
        assert body["balance_after"] == expected_remaining
        assert body["facts"] == {}

    state = asyncio.run(store.get_session("S-app"))
    assert state is not None
    acc = state.accounts["A-113"]
    assert acc.available_balance == 25_600
    assert acc.posted_balance == 25_600
    assert acc.total_approved_debits == 24_400
    assert acc.reserved_amount == 0


# ---------------------------------------------------------------------------
# 3 & 4. HOLD reservation & available balance protection after a hold
# ---------------------------------------------------------------------------


def test_03_and_04_hold_reservation_lowers_available_balance_and_prevents_overspending() -> None:
    evaluator = ProgrammableRuleEvaluator(
        by_seq={
            2: RuleEvaluationResult(
                decision=RuleDecision.HOLD,
                reason_codes=["ACCOUNT_TAKEOVER"],
                matched_rules=["R-ATO-03"],
                facts={"f.mins_since_sim_swap": 15},
            ),
            4: RuleEvaluationResult(
                decision=RuleDecision.APPROVE,
                reason_codes=["NONE"],
                matched_rules=[],
            ),
        }
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))
    assert client.post("/decide", json=make_session_start("S-hold", balance=80_000)).status_code == 200

    # seq=2: HOLD 50,000 Taka -> available_balance drops to 30,000 while posted_balance stays 80,000
    ev2 = build_valid_event("TRANSFER", session_id="S-hold", seq=2)
    ev2["amount"] = 50_000
    r2 = client.post("/decide", json=ev2)
    assert r2.status_code == 200
    assert r2.json()["decision"] == "HOLD"
    assert r2.json()["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert r2.json()["matched_rules"] == ["R-ATO-03"]
    assert r2.json()["balance_after"] == 30_000
    assert r2.json()["facts"] == {"f.mins_since_sim_swap": 15}

    state = asyncio.run(store.get_session("S-hold"))
    assert state is not None
    assert state.ledger.get_available_balance("A-113") == 30_000
    assert state.ledger.get_posted_balance("A-113") == 80_000
    assert state.ledger.get_reserved_amount("A-113") == 50_000
    assert state.ledger.held_transactions[2].status == HoldStatus.OPEN

    # seq=3: Attempt to spend 30,001 Taka -> must DECLINE at Step 3 (INSUFFICIENT_FUNDS), skipping Step 4!
    ev3 = build_valid_event("BILL_PAY", session_id="S-hold", seq=3)
    ev3["amount"] = 30_001
    r3 = client.post("/decide", json=ev3)
    assert r3.status_code == 200
    assert r3.json()["decision"] == "DECLINE"
    assert r3.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert r3.json()["matched_rules"] == []
    assert r3.json()["balance_after"] == 30_000
    assert "facts" not in r3.json()
    assert 3 not in evaluator.evaluated_seqs

    # seq=4: Spend exact remaining available 30,000 Taka -> succeeds!
    ev4 = build_valid_event("BILL_PAY", session_id="S-hold", seq=4)
    ev4["amount"] = 30_000
    r4 = client.post("/decide", json=ev4)
    assert r4.status_code == 200
    assert r4.json()["decision"] == "APPROVE"
    assert r4.json()["balance_after"] == 0
    assert state.ledger.get_posted_balance("A-113") == 50_000
    assert state.ledger.get_reserved_amount("A-113") == 50_000


# ---------------------------------------------------------------------------
# 5. DECLINE no-op (without freeze)
# ---------------------------------------------------------------------------


def test_05_decline_does_not_debit_reserve_or_mutate_unrelated_state() -> None:
    evaluator = ProgrammableRuleEvaluator(
        default_result=RuleEvaluationResult(
            decision=RuleDecision.DECLINE,
            reason_codes=["SOCIAL_ENGINEERING_SCAM"],
            matched_rules=["R-SCAM-01"],
            any_matched_decline_freeze=False,
        )
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))
    assert client.post("/decide", json=make_session_start("S-dec", balance=40_000)).status_code == 200

    ev2 = build_valid_event("MFS_CASHOUT", session_id="S-dec", seq=2)
    ev2["amount"] = 10_000
    r2 = client.post("/decide", json=ev2)
    assert r2.status_code == 200
    body = r2.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]
    assert body["matched_rules"] == ["R-SCAM-01"]
    assert body["actions"] == []
    assert body["balance_after"] == 40_000

    state = asyncio.run(store.get_session("S-dec"))
    assert state is not None
    acc = state.accounts["A-113"]
    assert acc.available_balance == 40_000
    assert acc.posted_balance == 40_000
    assert acc.reserved_amount == 0
    assert acc.is_frozen is False
    assert state.ledger.held_transactions == {}
    assert state.ledger.hourly_holds_used == {}


# ---------------------------------------------------------------------------
# 6. Insufficient funds boundary
# ---------------------------------------------------------------------------


def test_06_insufficient_funds_declines_without_evaluating_rules() -> None:
    evaluator = ProgrammableRuleEvaluator()
    client = TestClient(create_app(rule_evaluator=evaluator))
    assert client.post("/decide", json=make_session_start("S-funds", balance=10_000)).status_code == 200

    ev2 = build_valid_event("CARD_TXN", session_id="S-funds", seq=2)
    ev2["amount"] = 10_001
    r2 = client.post("/decide", json=ev2)
    assert r2.status_code == 200
    body = r2.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 10_000
    assert "facts" not in body
    assert evaluator.evaluated_seqs == []


# ---------------------------------------------------------------------------
# 7 & 8. Frozen-account behavior (Step 2 precedence) & incoming credits into frozen accounts
# ---------------------------------------------------------------------------


def test_07_and_08_frozen_account_blocks_outgoing_even_when_broke_but_accepts_incoming_credits() -> None:
    evaluator = ProgrammableRuleEvaluator(
        by_seq={
            2: RuleEvaluationResult(
                decision=RuleDecision.DECLINE,
                reason_codes=["ACCOUNT_TAKEOVER"],
                matched_rules=["R-ATO-02"],
                any_matched_decline_freeze=True,
            ),
        }
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))
    # Start A-113 with 5,000 Taka and A-200 with 50,000 Taka
    assert client.post("/decide", json=make_session_start("S-frz", balance=5_000)).status_code == 200

    # seq=2: Freeze A-113 via DECLINE + freeze=True
    ev2 = build_valid_event("TRANSFER", session_id="S-frz", seq=2)
    ev2["amount"] = 5_000
    r2 = client.post("/decide", json=ev2)
    assert r2.status_code == 200
    assert r2.json()["decision"] == "DECLINE"
    assert r2.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]
    assert r2.json()["balance_after"] == 5_000

    # seq=3: Outgoing request of 99,999 (> 5,000 balance) from frozen A-113 ->
    # Step 2 (ACCOUNT_FROZEN) MUST take precedence over Step 3 (INSUFFICIENT_FUNDS), with actions=[]!
    ev3 = build_valid_event("BILL_PAY", session_id="S-frz", seq=3)
    ev3["amount"] = 99_999
    r3 = client.post("/decide", json=ev3)
    assert r3.status_code == 200
    assert r3.json()["decision"] == "DECLINE"
    assert r3.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert r3.json()["matched_rules"] == []
    assert r3.json()["actions"] == []
    assert r3.json()["balance_after"] == 5_000
    assert "facts" not in r3.json()
    assert 3 not in evaluator.evaluated_seqs

    # seq=4: SALARY_CREDIT into frozen A-113 -> Step 1 APPROVE (+40,000 -> 45,000)
    ev4 = build_valid_event("SALARY_CREDIT", session_id="S-frz", seq=4)
    ev4["amount"] = 40_000
    r4 = client.post("/decide", json=ev4)
    assert r4.status_code == 200
    assert r4.json()["decision"] == "APPROVE"
    assert r4.json()["reason_codes"] == ["NONE"]
    assert r4.json()["balance_after"] == 45_000
    assert "facts" not in r4.json()

    # seq=5: REMITTANCE_IN into frozen A-113 -> Step 1 APPROVE (+25,000 -> 70,000)
    ev5 = build_valid_event("REMITTANCE_IN", session_id="S-frz", seq=5)
    ev5["amount"] = 25_000
    r5 = client.post("/decide", json=ev5)
    assert r5.status_code == 200
    assert r5.json()["decision"] == "APPROVE"
    assert r5.json()["balance_after"] == 70_000

    # seq=6: Incoming INTERNAL transfer from unfrozen A-200 into frozen A-113 -> credits A-113 (+10,000 -> 80,000)!
    ev6 = build_valid_event("TRANSFER", session_id="S-frz", seq=6)
    ev6["customer"]["id"] = "C-200"
    ev6["account_id"] = "A-200"
    ev6["rail"] = "INTERNAL"
    ev6["counterparty"]["account_id"] = "A-113"
    ev6["amount"] = 10_000
    r6 = client.post("/decide", json=ev6)
    assert r6.status_code == 200
    assert r6.json()["decision"] == "APPROVE"
    assert r6.json()["balance_after"] == 40_000  # A-200: 50,000 - 10,000

    # seq=7: Outgoing MFS_CASHOUT from A-113 is STILL declined with ACCOUNT_FROZEN (balance_after=80,000)
    ev7 = build_valid_event("MFS_CASHOUT", session_id="S-frz", seq=7)
    ev7["amount"] = 1_000
    r7 = client.post("/decide", json=ev7)
    assert r7.json()["decision"] == "DECLINE"
    assert r7.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert r7.json()["balance_after"] == 80_000


# ---------------------------------------------------------------------------
# 9, 10, 11. INTERNAL transfers, LEGIT captured credit, and FRAUD hold release
# ---------------------------------------------------------------------------


def test_09_10_11_internal_transfers_legit_capture_and_fraud_release() -> None:
    evaluator = ProgrammableRuleEvaluator(
        by_seq={
            2: RuleEvaluationResult(decision=RuleDecision.APPROVE, reason_codes=["NONE"]),
            3: RuleEvaluationResult(
                decision=RuleDecision.HOLD,
                reason_codes=["MULE_ACTIVITY"],
                matched_rules=["R-MULE-1"],
            ),
            6: RuleEvaluationResult(
                decision=RuleDecision.HOLD,
                reason_codes=["MULE_ACTIVITY"],
                matched_rules=["R-MULE-1"],
            ),
        }
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))
    # A-113 starts at 80,000; A-200 starts at 50,000
    assert client.post("/decide", json=make_session_start("S-int")).status_code == 200

    # seq=2: Approved INTERNAL transfer A-113 -> A-200 of 20,000 -> immediate credit to A-200 (70,000)
    ev2 = build_valid_event("TRANSFER", session_id="S-int", seq=2)
    ev2["rail"] = "INTERNAL"
    ev2["counterparty"]["account_id"] = "A-200"
    ev2["amount"] = 20_000
    r2 = client.post("/decide", json=ev2)
    assert r2.json()["decision"] == "APPROVE"
    assert r2.json()["balance_after"] == 60_000

    state = asyncio.run(store.get_session("S-int"))
    assert state is not None
    assert state.ledger.get_available_balance("A-200") == 70_000

    # seq=3: Held INTERNAL transfer A-113 -> A-200 of 15,000 -> A-113 available=45,000; A-200 stays 70,000!
    ev3 = build_valid_event("TRANSFER", session_id="S-int", seq=3)
    ev3["rail"] = "INTERNAL"
    ev3["counterparty"]["account_id"] = "A-200"
    ev3["amount"] = 15_000
    r3 = client.post("/decide", json=ev3)
    assert r3.json()["decision"] == "HOLD"
    assert r3.json()["balance_after"] == 45_000
    assert state.ledger.get_available_balance("A-200") == 70_000
    assert state.ledger.get_posted_balance("A-113") == 60_000
    assert state.ledger.get_reserved_amount("A-113") == 15_000

    # seq=4: ANALYST_VERDICT(ref_seq=3, verdict=LEGIT) -> captures A-113 hold and credits A-200 -> 85,000!
    v_legit = build_valid_event("ANALYST_VERDICT", session_id="S-int", seq=4)
    v_legit["ref_seq"] = 3
    v_legit["verdict"] = "LEGIT"
    r4 = client.post("/decide", json=v_legit)
    assert r4.status_code == 200
    assert r4.json() == CANONICAL_ACK_RESPONSE
    assert state.ledger.get_available_balance("A-113") == 45_000
    assert state.ledger.get_posted_balance("A-113") == 45_000
    assert state.ledger.get_reserved_amount("A-113") == 0
    assert state.ledger.get_available_balance("A-200") == 85_000
    assert state.ledger.held_transactions[3].status == HoldStatus.CAPTURED

    # seq=5: Verify A-200 can actually spend its 85,000 balance
    ev5 = build_valid_event("BILL_PAY", session_id="S-int", seq=5)
    ev5["customer"]["id"] = "C-200"
    ev5["account_id"] = "A-200"
    ev5["amount"] = 85_000
    r5 = client.post("/decide", json=ev5)
    assert r5.json()["decision"] == "APPROVE"
    assert r5.json()["balance_after"] == 0

    # seq=6: Held INTERNAL transfer A-113 -> A-200 of 10,000 (A-113 available 45,000 -> 35,000)
    ev6 = build_valid_event("TRANSFER", session_id="S-int", seq=6)
    ev6["rail"] = "INTERNAL"
    ev6["counterparty"]["account_id"] = "A-200"
    ev6["amount"] = 10_000
    r6 = client.post("/decide", json=ev6)
    assert r6.json()["decision"] == "HOLD"
    assert r6.json()["balance_after"] == 35_000
    assert state.ledger.get_available_balance("A-200") == 0

    # seq=7: ANALYST_VERDICT(ref_seq=6, verdict=FRAUD) -> releases 10,000 back to A-113 (45,000), A-200 stays 0!
    v_fraud = build_valid_event("ANALYST_VERDICT", session_id="S-int", seq=7)
    v_fraud["ref_seq"] = 6
    v_fraud["verdict"] = "FRAUD"
    r7 = client.post("/decide", json=v_fraud)
    assert r7.json() == CANONICAL_ACK_RESPONSE
    assert state.ledger.get_available_balance("A-113") == 45_000
    assert state.ledger.get_reserved_amount("A-113") == 0
    assert state.ledger.get_available_balance("A-200") == 0
    assert state.ledger.held_transactions[6].status == HoldStatus.RELEASED
    assert state.ledger.is_confirmed_fraud_counterparty("A-200") is True


# ---------------------------------------------------------------------------
# 12 & 13. Duplicate verdict protection & confirmed-fraud counterparty tracking
# ---------------------------------------------------------------------------


def test_12_and_13_duplicate_verdict_protection_and_confirmed_fraud_across_decisions() -> None:
    evaluator = ProgrammableRuleEvaluator(
        by_seq={
            2: RuleEvaluationResult(decision=RuleDecision.HOLD, reason_codes=["ACCOUNT_TAKEOVER"]),
            5: RuleEvaluationResult(decision=RuleDecision.APPROVE, reason_codes=["NONE"]),
            7: RuleEvaluationResult(decision=RuleDecision.DECLINE, reason_codes=["MULE_ACTIVITY"]),
        }
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))
    assert client.post("/decide", json=make_session_start("S-verd", balance=80_000)).status_code == 200

    # seq=2: HOLD transfer of 10,000 to X-HOLD -> balance 70,000
    ev2 = build_valid_event("TRANSFER", session_id="S-verd", seq=2)
    ev2["amount"] = 10_000
    ev2["counterparty"]["account_id"] = "X-HOLD"
    assert client.post("/decide", json=ev2).json()["balance_after"] == 70_000

    # seq=3: FRAUD verdict on seq=2 -> refunds 10,000 once (balance -> 80,000) & marks X-HOLD fraud
    v3 = build_valid_event("ANALYST_VERDICT", session_id="S-verd", seq=3)
    v3["ref_seq"] = 2
    v3["verdict"] = "FRAUD"
    assert client.post("/decide", json=v3).status_code == 200

    # seq=4: Repeated FRAUD verdict (new seq=4, same ref_seq=2) -> MUST NOT refund a second 10,000!
    v4 = build_valid_event("ANALYST_VERDICT", session_id="S-verd", seq=4)
    v4["ref_seq"] = 2
    v4["verdict"] = "FRAUD"
    assert client.post("/decide", json=v4).status_code == 200

    state = asyncio.run(store.get_session("S-verd"))
    assert state is not None
    assert state.ledger.get_available_balance("A-113") == 80_000
    assert state.ledger.is_confirmed_fraud_counterparty("X-HOLD") is True

    # seq=5: APPROVED transfer to X-APPROVED -> FRAUD verdict at seq=6 marks X-APPROVED fraud with no money effect!
    ev5 = build_valid_event("TRANSFER", session_id="S-verd", seq=5)
    ev5["amount"] = 12_000
    ev5["counterparty"]["account_id"] = "X-APPROVED"
    assert client.post("/decide", json=ev5).json()["balance_after"] == 68_000

    v6 = build_valid_event("ANALYST_VERDICT", session_id="S-verd", seq=6)
    v6["ref_seq"] = 5
    v6["verdict"] = "FRAUD"
    assert client.post("/decide", json=v6).status_code == 200
    assert state.ledger.get_available_balance("A-113") == 68_000
    assert state.ledger.is_confirmed_fraud_counterparty("X-APPROVED") is True

    # seq=7: DECLINED transfer to X-DECLINED -> FRAUD verdict at seq=8 STILL marks X-DECLINED fraud (§10.4)!
    ev7 = build_valid_event("TRANSFER", session_id="S-verd", seq=7)
    ev7["amount"] = 5_000
    ev7["counterparty"]["account_id"] = "X-DECLINED"
    assert client.post("/decide", json=ev7).json()["decision"] == "DECLINE"

    v8 = build_valid_event("ANALYST_VERDICT", session_id="S-verd", seq=8)
    v8["ref_seq"] = 7
    v8["verdict"] = "FRAUD"
    assert client.post("/decide", json=v8).status_code == 200
    assert state.ledger.is_confirmed_fraud_counterparty("X-DECLINED") is True

    # seq=9: Verdict referencing a future event (ref_seq=99) and non-money event -> safe ACK no-op
    v9 = build_valid_event("ANALYST_VERDICT", session_id="S-verd", seq=9)
    v9["ref_seq"] = 99
    v9["verdict"] = "FRAUD"
    assert client.post("/decide", json=v9).json() == CANONICAL_ACK_RESPONSE
    assert state.ledger.get_available_balance("A-113") == 68_000


# ---------------------------------------------------------------------------
# 14. Permanent FREEZE across ruleset updates
# ---------------------------------------------------------------------------


def test_14_permanent_freeze_persists_for_entire_night() -> None:
    evaluator = ProgrammableRuleEvaluator(
        by_seq={
            2: RuleEvaluationResult(
                decision=RuleDecision.HOLD,
                reason_codes=["ACCOUNT_TAKEOVER"],
                matched_rules=["R-1"],
                any_matched_decline_freeze=True,  # Even if True, non-DECLINE never freezes
            ),
            3: RuleEvaluationResult(
                decision=RuleDecision.DECLINE,
                reason_codes=["DORMANT_REACTIVATION"],
                matched_rules=["R-DORM-1"],
                any_matched_decline_freeze=True,
            ),
        }
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))
    assert client.post("/decide", json=make_session_start("S-perm", balance=50_000)).status_code == 200

    # seq=2: Final decision is HOLD -> must NOT freeze
    ev2 = build_valid_event("BILL_PAY", session_id="S-perm", seq=2)
    ev2["amount"] = 5_000
    r2 = client.post("/decide", json=ev2)
    assert r2.json()["decision"] == "HOLD"
    assert r2.json()["actions"] == []

    # seq=3: Final decision is DECLINE with freeze=True -> freezes A-113 permanently
    ev3 = build_valid_event("BILL_PAY", session_id="S-perm", seq=3)
    ev3["amount"] = 5_000
    r3 = client.post("/decide", json=ev3)
    assert r3.json()["decision"] == "DECLINE"
    assert r3.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]

    # seq=4: RULES_UPDATE replacing ruleset completely does NOT unfreeze A-113
    ev4 = build_valid_event("RULES_UPDATE", session_id="S-perm", seq=4)
    ev4["rules"] = make_ruleset("R- permissive")
    assert client.post("/decide", json=ev4).status_code == 200

    # seq=5: Still frozen at Step 2; meanwhile A-200 in the same session is NOT frozen!
    ev5 = build_valid_event("BILL_PAY", session_id="S-perm", seq=5)
    ev5["amount"] = 1_000
    assert client.post("/decide", json=ev5).json()["reason_codes"] == ["ACCOUNT_FROZEN"]

    ev6 = build_valid_event("BILL_PAY", session_id="S-perm", seq=6)
    ev6["customer"]["id"] = "C-200"
    ev6["account_id"] = "A-200"
    ev6["amount"] = 1_000
    assert client.post("/decide", json=ev6).json()["decision"] == "APPROVE"


# ---------------------------------------------------------------------------
# 15, 16, 17, 18. Hourly hold capacity: below, at limit, exceeded, & Dhaka hour boundaries
# ---------------------------------------------------------------------------


def test_15_16_17_18_hold_capacity_below_at_limit_exceeded_and_dhaka_hour_boundaries() -> None:
    evaluator = ProgrammableRuleEvaluator(
        default_result=RuleEvaluationResult(
            decision=RuleDecision.HOLD,
            reason_codes=["CARD_TESTING"],
            matched_rules=["R-CARD-01"],
        )
    )
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, rule_evaluator=evaluator))

    start = make_session_start("S-cap", balance=100_000)
    start["config"]["hold_capacity_per_hour"] = 2
    assert client.post("/decide", json=start).status_code == 200

    # 15. Hold capacity below limit (1st hold in hour 22: 1 < 2 -> HOLD)
    ev2 = build_valid_event(
        "CARD_TXN",
        session_id="S-cap",
        seq=2,
        ts="2026-12-10T22:35:00+06:00",
        received_at="2026-12-10T22:35:01+06:00",
    )
    ev2["amount"] = 1_000
    r2 = client.post("/decide", json=ev2)
    assert r2.json()["decision"] == "HOLD"
    assert r2.json()["reason_codes"] == ["CARD_TESTING"]
    assert r2.json()["matched_rules"] == ["R-CARD-01"]
    assert r2.json()["balance_after"] == 99_000

    # 16. Hold capacity at limit (2nd hold in hour 22: 2 == 2 -> HOLD)
    ev3 = build_valid_event(
        "CARD_TXN",
        session_id="S-cap",
        seq=3,
        ts="2026-12-10T22:45:00+06:00",
        received_at="2026-12-10T22:45:01+06:00",
    )
    ev3["amount"] = 2_000
    r3 = client.post("/decide", json=ev3)
    assert r3.json()["decision"] == "HOLD"
    assert r3.json()["balance_after"] == 97_000

    # Resolve seq=2 hold at 22:50:00 -> capacity MUST NOT come back during hour 22 (§10.3)!
    v4 = build_valid_event(
        "ANALYST_VERDICT",
        session_id="S-cap",
        seq=4,
        ts="2026-12-10T22:50:00+06:00",
        received_at="2026-12-10T22:50:00+06:00",
    )
    v4["ref_seq"] = 2
    v4["verdict"] = "FRAUD"
    assert client.post("/decide", json=v4).status_code == 200  # refunds 1,000 -> available 98,000

    # 17. HOLD_CAPACITY_EXCEEDED at 22:59:59+06:00 (still hour 22!)
    # Also test INTERNAL transfer converted from HOLD -> APPROVE credits A-200 immediately!
    ev5 = build_valid_event(
        "TRANSFER",
        session_id="S-cap",
        seq=5,
        ts="2026-12-10T22:59:59+06:00",
        received_at="2026-12-10T22:59:59+06:00",
    )
    ev5["rail"] = "INTERNAL"
    ev5["counterparty"]["account_id"] = "A-200"
    ev5["amount"] = 8_000
    r5 = client.post("/decide", json=ev5)
    assert r5.status_code == 200
    assert r5.json()["decision"] == "APPROVE"
    assert r5.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r5.json()["matched_rules"] == ["R-CARD-01"]  # matched_rules preserved!
    assert r5.json()["balance_after"] == 90_000  # 98,000 - 8,000 debited immediately

    state = asyncio.run(store.get_session("S-cap"))
    assert state is not None
    assert state.ledger.get_hourly_holds_used("2026-12-10T22") == 2
    assert 5 not in state.ledger.held_transactions
    assert state.ledger.get_available_balance("A-200") == 58_000  # 50,000 + 8,000 immediate credit

    # 18. Dhaka clock-hour boundary: 1 second later at 23:00:00+06:00 -> fresh hour 23 bucket!
    ev6 = build_valid_event(
        "CARD_TXN",
        session_id="S-cap",
        seq=6,
        ts="2026-12-10T23:00:00+06:00",
        received_at="2026-12-10T23:00:00+06:00",
    )
    ev6["amount"] = 3_000
    r6 = client.post("/decide", json=ev6)
    assert r6.json()["decision"] == "HOLD"
    assert r6.json()["reason_codes"] == ["CARD_TESTING"]
    assert r6.json()["balance_after"] == 87_000
    assert state.ledger.get_hourly_holds_used("2026-12-10T23") == 1

    # Midnight rollover check on dhaka_hour_bucket
    assert dhaka_hour_bucket("2026-12-10T23:59:59+06:00") == "2026-12-10T23"
    assert dhaka_hour_bucket("2026-12-11T00:00:00+06:00") == "2026-12-11T00"


# ---------------------------------------------------------------------------
# 19. Atomicity after processing errors (rollback of partial multi-account updates)
# ---------------------------------------------------------------------------


def test_19_atomicity_and_full_rollback_on_mid_transaction_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = SessionLedger.from_account_configs(
        session_id="S-atom",
        hold_capacity_per_hour=5,
        account_items=[
            AccountConfigItem(account_id="A-113", customer_id="C-113", balance=80_000),
            AccountConfigItem(account_id="A-200", customer_id="C-200", balance=50_000),
        ],
    )

    internal_tx = validate_event_dict(
        {
            **build_valid_event("TRANSFER", session_id="S-atom", seq=2),
            "rail": "INTERNAL",
            "counterparty": {
                "account_id": "A-200",
                "bank": "Byte City Bank",
                "name": "Peer",
                "first_seen": None,
            },
            "amount": 25_000,
        }
    )

    # Inject a crash inside _credit_account_raw AFTER _debit_account_raw has already mutated A-113!
    def _exploding_credit(_account: AccountState, _amount: int) -> None:
        raise RuntimeError("simulated mid-transfer crash after sender debit")

    monkeypatch.setattr(SessionLedger, "_credit_account_raw", staticmethod(_exploding_credit))

    with pytest.raises(RuntimeError, match="simulated mid-transfer crash"):
        ledger.apply_approved_money_out(internal_tx)  # type: ignore[arg-type]

    # Sender A-113 debit MUST be 100% rolled back!
    assert ledger.get_available_balance("A-113") == 80_000
    assert ledger.get_posted_balance("A-113") == 80_000
    assert ledger.get_account("A-113").total_approved_debits == 0
    assert ledger.get_available_balance("A-200") == 50_000
    assert ledger.processed_transactions == {}
    ledger.verify_all_invariants()


# ---------------------------------------------------------------------------
# 20. Concurrent transactions against the same account (30-request rush-hour burst)
# ---------------------------------------------------------------------------


def test_20_concurrent_rush_hour_transactions_on_same_account_never_overdraft() -> None:
    async def _scenario() -> None:
        # Every 3rd seq is HOLD, others are APPROVE
        def _eval(_s: SessionState, ev: MoneyOutEvent) -> RuleEvaluationResult:
            if ev.seq % 3 == 0:
                return RuleEvaluationResult(
                    decision=RuleDecision.HOLD,
                    reason_codes=["ACCOUNT_TAKEOVER"],
                    matched_rules=["R-HOLD"],
                )
            return RuleEvaluationResult(decision=RuleDecision.APPROVE, reason_codes=["NONE"])

        store = InMemorySessionStore()
        app = create_app(
            session_store=store,
            rule_evaluator=ProgrammableRuleEvaluator(fn=_eval),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            # Opening balance 100,000; 30 concurrent requests of 10,000 Taka each (seq 2..31)
            start = make_session_start("S-rush", balance=100_000)
            start["config"]["hold_capacity_per_hour"] = 10
            await ac.post("/decide", json=start)

            seqs = list(range(2, 32))
            rng = random.Random(2027)
            shuffled_seqs = list(seqs)
            rng.shuffle(shuffled_seqs)

            tasks: dict[int, asyncio.Task[httpx.Response]] = {}
            for s in shuffled_seqs:
                ts = f"2026-12-10T22:{30 + (s % 25):02d}:{(s % 60):02d}+06:00"
                ev = build_valid_event("BILL_PAY", session_id="S-rush", seq=s, ts=ts, received_at=ts)
                ev["amount"] = 10_000
                tasks[s] = asyncio.create_task(ac.post("/decide", json=ev))

            responses = {s: await tasks[s] for s in seqs}

            # Strictly seq 2..11 (10 transactions * 10,000 = 100,000) succeed (APPROVE or HOLD),
            # and seq 12..31 (20 transactions) are declined with INSUFFICIENT_FUNDS at balance_after=0!
            expected_avail = 100_000
            for s in seqs:
                body = responses[s].json()
                if s <= 11:
                    expected_avail -= 10_000
                    expected_dec = "HOLD" if (s % 3 == 0) else "APPROVE"
                    assert body["decision"] == expected_dec
                    assert body["balance_after"] == expected_avail
                else:
                    assert body["decision"] == "DECLINE"
                    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                    assert body["balance_after"] == 0

            session = await store.get_session("S-rush")
            assert session is not None
            assert session.ledger.get_available_balance("A-113") == 0
            session.ledger.verify_all_invariants()

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 21. Isolation across two sessions with identical account IDs
# ---------------------------------------------------------------------------


def test_21_complete_ledger_isolation_across_sessions_with_identical_account_ids() -> None:
    async def _scenario() -> None:
        def _eval(session: SessionState, ev: MoneyOutEvent) -> RuleEvaluationResult:
            if session.session_id == "S-iso-fraud" and ev.seq == 2:
                return RuleEvaluationResult(
                    decision=RuleDecision.DECLINE,
                    reason_codes=["ACCOUNT_TAKEOVER"],
                    matched_rules=["R-FRZ"],
                    any_matched_decline_freeze=True,
                )
            return RuleEvaluationResult(
                decision=RuleDecision.HOLD,
                reason_codes=["MULE_ACTIVITY"],
                matched_rules=["R-HOLD"],
            )

        store = InMemorySessionStore()
        app = create_app(
            session_store=store,
            rule_evaluator=ProgrammableRuleEvaluator(fn=_eval),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            s1_start = make_session_start("S-iso-fraud", balance=50_000)
            s1_start["config"]["hold_capacity_per_hour"] = 1
            s2_start = make_session_start("S-iso-clean", balance=50_000)
            s2_start["config"]["hold_capacity_per_hour"] = 1
            await asyncio.gather(
                ac.post("/decide", json=s1_start),
                ac.post("/decide", json=s2_start),
            )

            # In S-iso-fraud: freeze A-113 on seq=2 and mark X-771 confirmed_fraud on seq=3
            ev_s1 = build_valid_event("TRANSFER", session_id="S-iso-fraud", seq=2)
            ev_s1["amount"] = 10_000
            r_s1 = await ac.post("/decide", json=ev_s1)
            assert r_s1.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]

            v_s1 = build_valid_event("ANALYST_VERDICT", session_id="S-iso-fraud", seq=3)
            v_s1["ref_seq"] = 2
            v_s1["verdict"] = "FRAUD"
            await ac.post("/decide", json=v_s1)

            # In S-iso-clean: A-113 is unfrozen, has full hold capacity, and X-771 is NOT confirmed_fraud!
            ev_s2 = build_valid_event("TRANSFER", session_id="S-iso-clean", seq=2)
            ev_s2["amount"] = 15_000
            r_s2 = await ac.post("/decide", json=ev_s2)
            assert r_s2.json()["decision"] == "HOLD"
            assert r_s2.json()["balance_after"] == 35_000

            s1 = await store.get_session("S-iso-fraud")
            s2 = await store.get_session("S-iso-clean")
            assert s1 is not None and s2 is not None
            assert s1.ledger.is_frozen("A-113") is True
            assert s2.ledger.is_frozen("A-113") is False
            assert s1.ledger.is_confirmed_fraud_counterparty("X-771") is True
            assert s2.ledger.is_confirmed_fraud_counterparty("X-771") is False
            assert s1.ledger.get_available_balance("A-113") == 50_000
            assert s2.ledger.get_available_balance("A-113") == 35_000

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 22. Combined Phase 1 + Phase 2 + Phase 3 regression (out-of-order verdict + duplicate replay)
# ---------------------------------------------------------------------------


def test_22_combined_out_of_order_verdict_and_idempotent_ledger_replay() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        evaluator = ProgrammableRuleEvaluator(
            by_seq={
                2: RuleEvaluationResult(
                    decision=RuleDecision.HOLD,
                    reason_codes=["MULE_ACTIVITY"],
                    matched_rules=["R-MULE"],
                ),
                4: RuleEvaluationResult(
                    decision=RuleDecision.APPROVE,
                    reason_codes=["NONE"],
                ),
            }
        )
        store = InMemorySessionStore()
        app = create_app(session_store=store, rule_evaluator=evaluator, clock=clock)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            # A-113=80,000, A-200=50,000
            await ac.post("/decide", json=make_session_start("S-p123"))

            # Out-of-order wave:
            # - seq=4: A-200 spends 65,000 (which is ONLY sufficient after seq=3 LEGIT captures seq=2's 20,000 INTERNAL transfer!)
            # - seq=3: ANALYST_VERDICT(ref_seq=2, verdict=LEGIT)
            # - seq=2: Held INTERNAL TRANSFER A-113 -> A-200 of 20,000
            ev4 = build_valid_event("BILL_PAY", session_id="S-p123", seq=4)
            ev4["customer"]["id"] = "C-200"
            ev4["account_id"] = "A-200"
            ev4["amount"] = 65_000

            ev3 = build_valid_event("ANALYST_VERDICT", session_id="S-p123", seq=3)
            ev3["ref_seq"] = 2
            ev3["verdict"] = "LEGIT"

            ev2 = build_valid_event("TRANSFER", session_id="S-p123", seq=2)
            ev2["rail"] = "INTERNAL"
            ev2["counterparty"]["account_id"] = "A-200"
            ev2["amount"] = 20_000

            t4 = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev4)))
            t3 = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev3)))
            await asyncio.sleep(0)
            await asyncio.sleep(0)

            r2 = await ac.post("/decide", json=copy.deepcopy(ev2))
            r3, r4 = await asyncio.gather(t3, t4)

            assert r2.json()["decision"] == "HOLD"
            assert r2.json()["balance_after"] == 60_000
            assert r3.json() == CANONICAL_ACK_RESPONSE
            assert r4.json()["decision"] == "APPROVE"
            assert r4.json()["balance_after"] == 5_000  # 50,000 + 20,000 - 65,000 = 5,000!

            # Re-sending duplicate seq=2 replays original HOLD (balance_after=60,000) without re-holding!
            r2_dup = await ac.post("/decide", json=ev2)
            assert r2_dup.json() == r2.json()

            session = await store.get_session("S-p123")
            assert session is not None
            assert session.ledger.get_available_balance("A-113") == 60_000
            assert session.ledger.get_available_balance("A-200") == 5_000
            session.ledger.verify_all_invariants()

    asyncio.run(_scenario())
