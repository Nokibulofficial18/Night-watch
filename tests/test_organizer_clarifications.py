"""Dedicated verification suite for Authoritative Organizer Clarifications 1, 2, and 3."""

from __future__ import annotations

import asyncio
import copy
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from app.domain.constants import CANONICAL_ACK_RESPONSE, FraudFamilyReason, RuleDecision
from app.domain.sequencer import ManualMonotonicClock
from app.main import create_app
from app.rules.aggregation import aggregate_matched_rules
from app.rules.ast_nodes import AllCondition
from app.rules.models import CompiledOutcome, CompiledRule
from app.schemas.events import AnyEvent, RuleDefaultBlock
from app.storage.base import SessionState
from app.storage.memory import InMemorySessionStore
from app.validation.validator import validate_event_dict
from tests.conftest import build_valid_event, make_ruleset, make_session_start


def _synthetic_rule(
    rule_id: str,
    priority: int,
    decision: RuleDecision,
    reason: FraudFamilyReason | str,
    *,
    freeze: bool = False,
    stop: bool = False,
) -> CompiledRule:
    """Construct a CompiledRule directly (also testing arbitrary reason values in unit aggregation)."""
    reason_enum = (
        reason
        if isinstance(reason, FraudFamilyReason)
        else FraudFamilyReason(reason)
    )
    return CompiledRule.create(
        rule_id=rule_id,
        priority=priority,
        enabled=True,
        source_text="synthetic",
        when=AllCondition(()),
        then=CompiledOutcome(decision=decision, reason=reason_enum, freeze=freeze),
        stop=stop,
    )


async def _yield_loop(ticks: int = 5) -> None:
    for _ in range(ticks):
        await asyncio.sleep(0)


# ===========================================================================
# CLARIFICATIONS 1 & 2: Multiple Matched Rules & Winning-Decision reason_codes
# ===========================================================================


def test_clarification_1_and_2_mixed_decisions_keep_only_winning_decision_reasons() -> None:
    """
    Organizer Clarifications 1 & 2 (exact 4-rule structure from organizer example):
    - R-1: APPROVE -> DORMANT_REACTIVATION
    - R-2: HOLD    -> MULE_ACTIVITY
    - R-3: DECLINE -> ACCOUNT_TAKEOVER
    - R-4: HOLD    -> SOCIAL_ENGINEERING_SCAM

    Expected:
    - decision == DECLINE (DECLINE > HOLD > APPROVE)
    - matched_rules == ["R-1", "R-2", "R-3", "R-4"]
    - reason_codes == ["ACCOUNT_TAKEOVER"] (no HOLD or APPROVE reasons leaked!)
    """
    client = TestClient(create_app())
    start = make_session_start("S-CLAR-MIX", balance=100_000)
    start["config"]["rules"] = {
        "version": "R-CLAR-MIX",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1-APPROVE",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, approve it as dormant reactivation, and keep checking the rest.",
            },
            {
                "id": "R-2-HOLD-A",
                "priority": 20,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, hold it as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-3-DECLINE",
                "priority": 30,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, decline it as an account takeover, and keep checking the rest.",
            },
            {
                "id": "R-4-HOLD-B",
                "priority": 40,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, hold it as a social engineering scam, and keep checking the rest.",
            },
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    tr = build_valid_event("TRANSFER", session_id="S-CLAR-MIX", seq=2)
    tr["amount"] = 5_000
    resp = client.post("/decide", json=tr)
    assert resp.status_code == 200
    body = resp.json()
    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == [
        "R-1-APPROVE",
        "R-2-HOLD-A",
        "R-3-DECLINE",
        "R-4-HOLD-B",
    ]
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["balance_after"] == 100_000


def test_clarification_2_multiple_rules_sharing_winning_decision_order_and_deduplication() -> None:
    """
    Verify deterministic first-seen evaluation order ((priority ASC, id ASC)), deduplication,
    and NONE stripping among multiple rules sharing the winning decision while excluding
    lower-priority matched rules.
    """
    client = TestClient(create_app())
    start = make_session_start("S-CLAR-SHARE", balance=100_000)
    start["config"]["rules"] = {
        "version": "R-CLAR-SHARE",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-01-APPROVE",
                "priority": 5,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, approve it as card testing, and keep checking the rest.",
            },
            {
                "id": "R-02-HOLD",
                "priority": 8,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, hold it as dormant reactivation, and keep checking the rest.",
            },
            # Equal priority=10 tiebreak: R-10-B runs AFTER R-10-A
            {
                "id": "R-10-B",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, decline it as an account takeover, and keep checking the rest.",
            },
            {
                "id": "R-10-A",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, decline it as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-20-DUP",
                "priority": 20,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, decline it as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-30-NONE",
                "priority": 30,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, decline it with no fraud reason, and keep checking the rest.",
            },
            {
                "id": "R-40-THIRD",
                "priority": 40,
                "enabled": True,
                "text": "If the amount is at least 100 Taka, decline it as a social engineering scam, and keep checking the rest.",
            },
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    resp = client.post("/decide", json=build_valid_event("TRANSFER", session_id="S-CLAR-SHARE", seq=2))
    assert resp.status_code == 200
    body = resp.json()
    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == [
        "R-01-APPROVE",
        "R-02-HOLD",
        "R-10-A",
        "R-10-B",
        "R-20-DUP",
        "R-30-NONE",
        "R-40-THIRD",
    ]
    # CARD_TESTING (APPROVE) and DORMANT_REACTIVATION (HOLD) excluded;
    # R-10-A (MULE_ACTIVITY) before R-10-B (ACCOUNT_TAKEOVER), R-20-DUP deduplicated,
    # R-30-NONE stripped, R-40-THIRD (SOCIAL_ENGINEERING_SCAM) appended in evaluation order.
    assert body["reason_codes"] == [
        "MULE_ACTIVITY",
        "ACCOUNT_TAKEOVER",
        "SOCIAL_ENGINEERING_SCAM",
    ]


def test_clarification_2_winning_approve_hold_and_decline_cases_and_none_fallback() -> None:
    """
    Cover all three winning decision tiers (APPROVE, HOLD, DECLINE), including when the
    winning rule has reason NONE while a lower-priority matched rule had a non-NONE reason.
    """
    default_block = RuleDefaultBlock(
        decision=RuleDecision.APPROVE,
        reason=FraudFamilyReason.NONE,
    )

    # Case A: Winning APPROVE across multiple APPROVE rules (non-NONE + duplicate + NONE)
    res_approve = aggregate_matched_rules(
        matched_rules=[
            _synthetic_rule("A-1", 10, RuleDecision.APPROVE, FraudFamilyReason.NONE),
            _synthetic_rule("A-2", 20, RuleDecision.APPROVE, FraudFamilyReason.DORMANT_REACTIVATION),
            _synthetic_rule("A-3", 30, RuleDecision.APPROVE, FraudFamilyReason.CARD_TESTING),
            _synthetic_rule("A-4", 40, RuleDecision.APPROVE, FraudFamilyReason.DORMANT_REACTIVATION),
        ],
        default_outcome=default_block,
        facts={},
    )
    assert res_approve.decision == RuleDecision.APPROVE
    assert res_approve.matched_rules == ["A-1", "A-2", "A-3", "A-4"]
    assert res_approve.reason_codes == ["DORMANT_REACTIVATION", "CARD_TESTING"]

    # Case B: Winning HOLD over APPROVE rules -> excludes APPROVE reasons, keeps HOLD order
    res_hold = aggregate_matched_rules(
        matched_rules=[
            _synthetic_rule("A-1", 10, RuleDecision.APPROVE, FraudFamilyReason.DORMANT_REACTIVATION),
            _synthetic_rule("H-1", 20, RuleDecision.HOLD, FraudFamilyReason.SOCIAL_ENGINEERING_SCAM),
            _synthetic_rule("A-2", 25, RuleDecision.APPROVE, FraudFamilyReason.CARD_TESTING),
            _synthetic_rule("H-2", 30, RuleDecision.HOLD, FraudFamilyReason.MULE_ACTIVITY),
            _synthetic_rule("H-3", 40, RuleDecision.HOLD, FraudFamilyReason.SOCIAL_ENGINEERING_SCAM),
        ],
        default_outcome=default_block,
        facts={},
    )
    assert res_hold.decision == RuleDecision.HOLD
    assert res_hold.matched_rules == ["A-1", "H-1", "A-2", "H-2", "H-3"]
    assert res_hold.reason_codes == ["SOCIAL_ENGINEERING_SCAM", "MULE_ACTIVITY"]

    # Case C: Winning HOLD rule has reason NONE while lower-priority matched APPROVE rule had
    # DORMANT_REACTIVATION -> APPROVE reason MUST NOT leak; winning HOLD falls back to ["NONE"]!
    res_hold_none = aggregate_matched_rules(
        matched_rules=[
            _synthetic_rule("A-1", 10, RuleDecision.APPROVE, FraudFamilyReason.DORMANT_REACTIVATION),
            _synthetic_rule("H-NONE", 20, RuleDecision.HOLD, FraudFamilyReason.NONE),
        ],
        default_outcome=default_block,
        facts={},
    )
    assert res_hold_none.decision == RuleDecision.HOLD
    assert res_hold_none.matched_rules == ["A-1", "H-NONE"]
    assert res_hold_none.reason_codes == ["NONE"]

    # Case D: Winning DECLINE over both APPROVE and HOLD rules (with freeze=True on one DECLINE)
    res_decline = aggregate_matched_rules(
        matched_rules=[
            _synthetic_rule("H-1", 10, RuleDecision.HOLD, FraudFamilyReason.MULE_ACTIVITY),
            _synthetic_rule("D-1", 20, RuleDecision.DECLINE, FraudFamilyReason.ACCOUNT_TAKEOVER, freeze=True),
            _synthetic_rule("A-1", 30, RuleDecision.APPROVE, FraudFamilyReason.DORMANT_REACTIVATION),
            _synthetic_rule("D-2", 40, RuleDecision.DECLINE, FraudFamilyReason.CARD_TESTING, freeze=False),
        ],
        default_outcome=default_block,
        facts={},
    )
    assert res_decline.decision == RuleDecision.DECLINE
    assert res_decline.matched_rules == ["H-1", "D-1", "A-1", "D-2"]
    assert res_decline.reason_codes == ["ACCOUNT_TAKEOVER", "CARD_TESTING"]
    assert res_decline.any_matched_decline_freeze is True


# ===========================================================================
# CLARIFICATION 3: Duplicate Deliveries Excluding received_at
# ===========================================================================


def test_clarification_3_same_payload_with_different_received_at_is_duplicate() -> None:
    """
    Same session_id, seq, and payload with different received_at must be treated as a
    duplicate across SESSION_START, money events, telemetry, RULES_UPDATE (200 & 422),
    and SESSION_END without mutating state twice, while keeping Stage-1 validation strict.
    """
    exec_counts: dict[int, int] = {}

    def _hook(_s: SessionState, ev: AnyEvent) -> None:
        exec_counts[ev.seq] = exec_counts.get(ev.seq, 0) + 1

    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store, before_execute_hook=_hook))

    # 1. SESSION_START (seq=1) replayed with a later received_at -> 200 duplicate ACK
    start_orig = make_session_start("S-CLAR-DUP", balance=50_000)
    start_orig["received_at"] = "2026-12-10T22:30:00+06:00"
    r_s1 = client.post("/decide", json=start_orig)
    assert r_s1.status_code == 200 and r_s1.json() == CANONICAL_ACK_RESPONSE

    start_retry = copy.deepcopy(start_orig)
    start_retry["received_at"] = "2026-12-10T22:30:09+06:00"
    r_s1_dup = client.post("/decide", json=start_retry)
    assert r_s1_dup.status_code == 200 and r_s1_dup.json() == CANONICAL_ACK_RESPONSE
    assert exec_counts[1] == 1

    # 2. Money-out TRANSFER (seq=2) replayed with different received_at (+ unlisted extra field)
    tr_orig = build_valid_event(
        "TRANSFER",
        session_id="S-CLAR-DUP",
        seq=2,
        ts="2026-12-10T22:40:00+06:00",
        received_at="2026-12-10T22:40:01+06:00",
    )
    tr_orig["amount"] = 12_000
    r_tr = client.post("/decide", json=tr_orig)
    assert r_tr.status_code == 200
    assert r_tr.json()["balance_after"] == 38_000

    tr_retry = copy.deepcopy(tr_orig)
    tr_retry["received_at"] = "2026-12-10T22:42:55+06:00"
    tr_retry["extra_retry_header"] = "gateway-retry-2"
    r_tr_dup = client.post("/decide", json=tr_retry)
    assert r_tr_dup.status_code == 200
    assert r_tr_dup.json() == r_tr.json()
    assert exec_counts[2] == 1

    # 3. Failed RULES_UPDATE (seq=3 -> 422 COMPILATION_FAILED) replayed with different received_at
    bad_upd = build_valid_event(
        "RULES_UPDATE",
        session_id="S-CLAR-DUP",
        seq=3,
        ts="2026-12-10T22:45:00+06:00",
        received_at="2026-12-10T22:45:00+06:00",
    )
    bad_upd["rules"] = {
        "version": "R-BAD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "BAD-1", "priority": 1, "enabled": True, "text": "Not valid rule syntax at all."}
        ],
    }
    r_upd = client.post("/decide", json=bad_upd)
    assert r_upd.status_code == 422 and r_upd.json() == {"error": "COMPILATION_FAILED"}

    bad_upd_retry = copy.deepcopy(bad_upd)
    bad_upd_retry["received_at"] = "2026-12-10T22:45:19+06:00"
    r_upd_dup = client.post("/decide", json=bad_upd_retry)
    assert r_upd_dup.status_code == 422 and r_upd_dup.json() == {"error": "COMPILATION_FAILED"}
    assert exec_counts[3] == 1

    # 4. Validation is NOT weakened: malformed or missing received_at on a duplicate still returns 400!
    tr_bad_recv = copy.deepcopy(tr_orig)
    tr_bad_recv["received_at"] = "not-a-timestamp"
    assert client.post("/decide", json=tr_bad_recv).status_code == 400

    tr_missing_recv = copy.deepcopy(tr_orig)
    del tr_missing_recv["received_at"]
    r_miss = client.post("/decide", json=tr_missing_recv)
    assert r_miss.status_code == 400 and r_miss.json() == {"error": "MISSING_FIELD"}

    # Verify ledger balance and history length were mutated only once
    session = asyncio.run(store.get_session("S-CLAR-DUP"))
    assert session is not None
    assert session.ledger.get_available_balance("A-113") == 38_000
    assert [e.seq for e in session.history] == [2]


@pytest.mark.parametrize(
    "mutator",
    [
        lambda p: p.__setitem__("ts", "2026-12-10T22:40:01+06:00"),  # Event time ts MUST remain fingerprinted!
        lambda p: p.__setitem__("amount", 15_001),
        lambda p: p.__setitem__("account_id", "A-200"),
        lambda p: p.__setitem__("rail", "RTGS"),
        lambda p: p.__setitem__("device_id", "D-OTHER"),
        lambda p: p.__setitem__("geo", "Chattogram"),
        lambda p: p.__setitem__("memo", "changed memo"),
        lambda p: p.__setitem__("memo", None),
        lambda p: p.pop("memo"),
        lambda p: p["customer"].__setitem__("avg_monthly_out", 99_999),
        lambda p: p["counterparty"].__setitem__("first_seen", "2026-12-01"),
    ],
)
def test_clarification_3_genuinely_different_payload_returns_409_conflict(mutator) -> None:
    """
    Same session_id and seq with ANY genuinely different documented payload field (including ts,
    memo omitted/null/string, or nested fields) must return 409 PAYLOAD_MISMATCH whether
    received_at is identical or different.
    """
    client = TestClient(create_app())
    start = make_session_start(
        "S-CLAR-CONF",
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 100_000},
            {"account_id": "A-200", "customer_id": "C-113", "balance": 100_000},
        ],
    )
    assert client.post("/decide", json=start).status_code == 200

    orig = build_valid_event(
        "TRANSFER",
        session_id="S-CLAR-CONF",
        seq=2,
        ts="2026-12-10T22:40:00+06:00",
        received_at="2026-12-10T22:40:02+06:00",
    )
    assert client.post("/decide", json=orig).status_code == 200

    # Test both with same received_at and with a newer received_at
    for retry_received_at in ("2026-12-10T22:40:02+06:00", "2026-12-10T22:41:30+06:00"):
        mutated = copy.deepcopy(orig)
        mutator(mutated)
        mutated["received_at"] = retry_received_at
        r_conf = client.post("/decide", json=mutated)
        assert r_conf.status_code == 409
        assert r_conf.json() == {"error": "PAYLOAD_MISMATCH"}


def test_clarification_3_same_payload_and_same_received_at_is_duplicate() -> None:
    """Exact byte-identical and key-reordered duplicate with same received_at replays cached response."""
    exec_count = 0

    def _hook(_s: SessionState, ev: AnyEvent) -> None:
        nonlocal exec_count
        if ev.seq == 2:
            exec_count += 1

    client = TestClient(create_app(before_execute_hook=_hook))
    assert client.post("/decide", json=make_session_start("S-CLAR-EXACT")).status_code == 200

    orig = build_valid_event("BILL_PAY", session_id="S-CLAR-EXACT", seq=2)
    r1 = client.post("/decide", json=orig)
    assert r1.status_code == 200

    r2 = client.post("/decide", json=copy.deepcopy(orig))
    reordered = json.dumps(dict(reversed(list(orig.items())))).encode("utf-8")
    r3 = client.post("/decide", content=reordered, headers={"Content-Type": "application/json"})

    assert r2.status_code == 200 and r2.json() == r1.json()
    assert r3.status_code == 200 and r3.json() == r1.json()
    assert exec_count == 1


def test_clarification_3_concurrent_and_inflight_duplicates_with_different_received_at() -> None:
    """
    Verify in-flight duplicate coalescing when concurrent retries carry distinct received_at values,
    both while an event is actively mid-execution AND while buffered behind a missing seq.
    """
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        seq2_started = asyncio.Event()
        release_seq2 = asyncio.Event()
        exec_counts: dict[int, int] = {}

        async def _hook(_s: SessionState, ev: AnyEvent) -> None:
            exec_counts[ev.seq] = exec_counts.get(ev.seq, 0) + 1
            if ev.seq == 2:
                seq2_started.set()
                await release_seq2.wait()

        app = create_app(session_store=store, clock=clock, before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-CLAR-INFLIGHT", balance=60_000))

            # Part A: Active in-flight execution on seq=2
            ev2_base = build_valid_event(
                "TRANSFER",
                session_id="S-CLAR-INFLIGHT",
                seq=2,
                ts="2026-12-10T22:40:00+06:00",
                received_at="2026-12-10T22:40:01+06:00",
            )
            ev2_base["amount"] = 10_000
            t_orig = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev2_base)))
            await seq2_started.wait()

            # Concurrent duplicate with identical received_at AND duplicate with later received_at
            ev2_later_recv = copy.deepcopy(ev2_base)
            ev2_later_recv["received_at"] = "2026-12-10T22:40:05+06:00"

            t_dup_same = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev2_base)))
            t_dup_diff = asyncio.create_task(ac.post("/decide", json=ev2_later_recv))
            await _yield_loop()
            assert not t_dup_same.done() and not t_dup_diff.done()

            # Conflicting payload (different amount + different received_at) rejected immediately with 409
            ev2_conflict = copy.deepcopy(ev2_later_recv)
            ev2_conflict["amount"] = 10_001
            r_conf = await ac.post("/decide", json=ev2_conflict)
            assert r_conf.status_code == 409 and r_conf.json() == {"error": "PAYLOAD_MISMATCH"}

            release_seq2.set()
            r_orig, r_same, r_diff = await asyncio.gather(t_orig, t_dup_same, t_dup_diff)
            assert r_orig.status_code == r_same.status_code == r_diff.status_code == 200
            assert r_orig.json() == r_same.json() == r_diff.json()
            assert r_orig.json()["balance_after"] == 50_000
            assert exec_counts[2] == 1

            # Part B: Buffered out-of-order seq=4 (waiting for missing seq=3) with 5 distinct received_at retries
            ev4_variants = []
            for sec in range(1, 6):
                v = build_valid_event(
                    "BILL_PAY",
                    session_id="S-CLAR-INFLIGHT",
                    seq=4,
                    ts="2026-12-10T22:45:00+06:00",
                    received_at=f"2026-12-10T22:45:0{sec}+06:00",
                )
                v["amount"] = 5_000
                ev4_variants.append(v)

            t4_tasks = [asyncio.create_task(ac.post("/decide", json=v)) for v in ev4_variants]
            await _yield_loop()
            assert all(not t.done() for t in t4_tasks)

            # Supply missing seq=3 -> unblocks all 5 coalesced seq=4 requests with a single execution
            r3 = await ac.post(
                "/decide",
                json=build_valid_event("LOGIN", session_id="S-CLAR-INFLIGHT", seq=3),
            )
            assert r3.status_code == 200
            r4_list = await asyncio.gather(*t4_tasks)
            assert all(r.status_code == 200 for r in r4_list)
            assert all(r.json() == r4_list[0].json() for r in r4_list)
            assert r4_list[0].json()["balance_after"] == 45_000
            assert exec_counts[4] == 1

    asyncio.run(_scenario())


def test_clarification_3_ooo_sequencing_gap_timeout_and_post_rules_update_replay_regression() -> None:
    """
    End-to-end regression combining out-of-order [4, 3] arrival, gap expiration -> 409 STALE_SEQ,
    RULES_UPDATE activation, and replay of an earlier seq with a new received_at returning its
    original pre-update decision without re-evaluating against the new ruleset.
    """
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        app = create_app(clock=clock)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-CLAR-REG", balance=50_000))

            # Out-of-order [3, 2]: seq=3 arrives before seq=2
            ev3 = build_valid_event(
                "TRANSFER",
                session_id="S-CLAR-REG",
                seq=3,
                ts="2026-12-10T22:33:00+06:00",
                received_at="2026-12-10T22:33:01+06:00",
            )
            ev3["amount"] = 10_000
            t3 = asyncio.create_task(ac.post("/decide", json=ev3))
            await _yield_loop()
            assert not t3.done()

            ev2 = build_valid_event("LOGIN", session_id="S-CLAR-REG", seq=2)
            assert (await ac.post("/decide", json=ev2)).status_code == 200
            r3 = await t3
            assert r3.status_code == 200
            assert r3.json()["decision"] == "APPROVE"
            assert r3.json()["balance_after"] == 40_000

            # seq=4 is dropped; seq=5 (RULES_UPDATE to DECLINE everything) arrives and waits 1500ms
            upd5 = build_valid_event("RULES_UPDATE", session_id="S-CLAR-REG", seq=5)
            upd5["rules"] = {
                "version": "R-STRICT",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-DEC-ALL",
                        "priority": 1,
                        "enabled": True,
                        "text": "If the amount is at least 1 Taka, decline it as card testing, and don't check any further rules.",
                    }
                ],
            }
            t5 = asyncio.create_task(ac.post("/decide", json=upd5))
            await _yield_loop()
            clock.advance(1.5)
            assert (await t5).status_code == 200

            # Abandoned seq=4 arriving late returns 409 STALE_SEQ
            r4_late = await ac.post(
                "/decide",
                json=build_valid_event("LOGIN", session_id="S-CLAR-REG", seq=4),
            )
            assert r4_late.status_code == 409 and r4_late.json() == {"error": "STALE_SEQ"}

            # Replay of seq=3 AFTER RULES_UPDATE with a brand-new received_at STILL replays original APPROVE (40,000)!
            ev3_replay = copy.deepcopy(ev3)
            ev3_replay["received_at"] = "2026-12-10T23:15:42+06:00"
            r3_replay = await ac.post("/decide", json=ev3_replay)
            assert r3_replay.status_code == 200
            assert r3_replay.json() == r3.json()

            # New seq=6 uses the updated strict DECLINE ruleset
            ev6 = build_valid_event("BILL_PAY", session_id="S-CLAR-REG", seq=6)
            ev6["amount"] = 500
            r6 = await ac.post("/decide", json=ev6)
            assert r6.status_code == 200
            assert r6.json()["decision"] == "DECLINE"
            assert r6.json()["reason_codes"] == ["CARD_TESTING"]
            assert r6.json()["balance_after"] == 40_000

    asyncio.run(_scenario())
