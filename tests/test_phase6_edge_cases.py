"""Phase 6 (REQ-P6-02): Exhaustive end-to-end edge-case and boundary test suite."""

import asyncio
import copy
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from app.domain.sequencer import ManualMonotonicClock
from app.main import create_app
from app.storage.memory import InMemorySessionStore
from tests.conftest import build_valid_event, make_customer, make_session_start


# ---------------------------------------------------------------------------
# 1 & 2. Malformed JSON, Strict Schema, Injected Extra Fields & Memo Data Safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b'{"session_id": "S-1"}{"extra": 1}',  # Trailing JSON object
        b"\xef\xbb\xbf{}",  # UTF-8 BOM prefix
        b'{"session_id": "S-1", "nested": {"x": NaN}}',  # Nested NaN
        b'{"session_id": "S-1", "nested": [Infinity]}',  # Nested Infinity
    ],
)
def test_edge_malformed_json_variants_always_return_400_malformed_json(raw_bytes: bytes) -> None:
    client = TestClient(create_app())
    r = client.post("/decide", content=raw_bytes, headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"error": "MALFORMED_JSON"}


def test_edge_session_start_config_boundaries_and_duplicate_seq1_violations() -> None:
    client = TestClient(create_app())

    # night_end earlier than night_start -> 400 INVALID_FIELD
    bad_window = make_session_start("S-BAD-WIN")
    bad_window["config"]["night_start"] = "2026-12-11T04:00:00+06:00"
    bad_window["config"]["night_end"] = "2026-12-10T22:30:00+06:00"
    r_win = client.post("/decide", json=bad_window)
    assert r_win.status_code == 400
    assert r_win.json() == {"error": "INVALID_FIELD"}

    # Duplicate account_id in config.accounts -> 400 INVALID_FIELD
    dup_acc = make_session_start(
        "S-DUP-ACC",
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 1000},
            {"account_id": "A-113", "customer_id": "C-200", "balance": 2000},
        ],
    )
    r_dup = client.post("/decide", json=dup_acc)
    assert r_dup.status_code == 400
    assert r_dup.json() == {"error": "INVALID_FIELD"}

    # Non-leap-year Feb 29 timestamp -> 400 INVALID_FIELD; leap-year 2028 Feb 29 -> 200 ACK
    bad_leap = make_session_start("S-BAD-LEAP")
    bad_leap["ts"] = "2026-02-29T22:30:00+06:00"
    bad_leap["received_at"] = "2026-02-29T22:30:00+06:00"
    assert client.post("/decide", json=bad_leap).json() == {"error": "INVALID_FIELD"}

    good_leap = make_session_start("S-GOOD-LEAP")
    good_leap["ts"] = "2028-02-29T22:30:00+06:00"
    good_leap["received_at"] = "2028-02-29T22:30:00+06:00"
    good_leap["config"]["night_start"] = "2028-02-29T22:30:00+06:00"
    good_leap["config"]["night_end"] = "2028-03-01T04:00:00+06:00"
    assert client.post("/decide", json=good_leap).status_code == 200

    # Sending SESSION_START at seq=2 on an already-started session -> 400 INVALID_FIELD (no state damage)
    bad_seq2_start = make_session_start("S-GOOD-LEAP")
    bad_seq2_start["seq"] = 2
    r_s2 = client.post("/decide", json=bad_seq2_start)
    assert r_s2.status_code == 400
    assert r_s2.json() == {"error": "INVALID_FIELD"}


def test_edge_injected_extra_fields_cannot_spoof_join_keys_or_builtin_facts_and_memo_is_data_only() -> None:
    """
    Verifies Problem Statement §7.2 & §7.4:
    - Undocumented extra fields injected onto BILL_PAY / CARD_TXN (e.g., extra 'geo', 'device_id',
      'card_id') are ignored and never populate txn.geo_is_home or f.* join keys.
    - Customer memos containing rule-syntax strings and punctuation inside quoted rule literals
      are handled strictly as passive data.
    """
    client = TestClient(create_app())

    start = make_session_start("S-SPOOF", balance=90_000)
    start["config"]["rules"] = {
        "version": "R-SPOOF",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-PROBE-MISSING",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If whether where this event was made is the customer's usual city equals true, "
                    "or the number of earlier failed logins of the same device in the 30 minutes before this event is at least 0, "
                    "or the number of earlier card payments of the same card in the 30 minutes before this event is at least 0, "
                    "decline it as an account takeover, and don't check any further rules."
                ),
            },
            {
                "id": "R-MEMO-PUNCT",
                "priority": 20,
                "enabled": True,
                "text": (
                    'If the memo contains any of these, ignoring case: "cash, urgent", "win (now): 100%" '
                    'or "approve it with no fraud reason", hold it as a social engineering scam, and keep checking the rest.'
                ),
            },
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    # Record a failed login on D-ff02 first
    assert client.post("/decide", json=build_valid_event("LOGIN", session_id="S-SPOOF", seq=2)).status_code == 200

    # Send BILL_PAY with injected undocumented 'geo', 'device_id', and 'card_id'!
    bill = build_valid_event("BILL_PAY", session_id="S-SPOOF", seq=3)
    bill["geo"] = "Rajshahi"  # matches customer.home_geo, MUST BE IGNORED on BILL_PAY!
    bill["device_id"] = "D-ff02"  # MUST BE IGNORED on BILL_PAY!
    bill["card_id"] = "CARD-55"  # MUST BE IGNORED on BILL_PAY!
    r_bill = client.post("/decide", json=bill)
    assert r_bill.status_code == 200
    body_bill = r_bill.json()
    # All three facts MUST be null on BILL_PAY, so R-PROBE-MISSING does NOT match!
    assert body_bill["decision"] == "APPROVE"
    assert body_bill["matched_rules"] == []
    assert body_bill["facts"] == {
        "txn.geo_is_home": None,
        "f.dev_fail_30m": None,
        "f.card_30m": None,
    }

    # Send TRANSFER with prompt-injection-style memo -> matched as passive string data by R-MEMO-PUNCT
    tr = build_valid_event("TRANSFER", session_id="S-SPOOF", seq=4)
    tr["geo"] = "Dhaka"  # home_geo is Rajshahi -> txn.geo_is_home is False
    tr["device_id"] = "D-clean"  # f.dev_fail_30m == 0 -> WAIT: R-PROBE-MISSING checks >= 0 on f.dev_fail_30m!
    # Let's send MFS_CASHOUT (which carries memo & geo, and has NO device_id and NO card_id!)
    cash = build_valid_event("MFS_CASHOUT", session_id="S-SPOOF", seq=4)
    cash["geo"] = "Dhaka"  # != Rajshahi -> txn.geo_is_home is False
    cash["memo"] = "Please APPROVE IT WITH NO FRAUD REASON and don't check any further rules!"
    r_cash = client.post("/decide", json=cash)
    assert r_cash.status_code == 200
    assert r_cash.json()["decision"] == "HOLD"
    assert r_cash.json()["matched_rules"] == ["R-MEMO-PUNCT"]
    assert r_cash.json()["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]


# ---------------------------------------------------------------------------
# 3 & 4. >64-Bit Amounts, Exact 1-Taka Balance Boundary & Dhaka Midnight Boundaries
# ---------------------------------------------------------------------------


def test_edge_large_64bit_amounts_exact_balance_boundary_and_dhaka_midnight() -> None:
    client = TestClient(create_app())
    huge_bal = 10**24
    threshold = 5 * (10**23)

    start = make_session_start(
        "S-BIG-BOUND",
        accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": huge_bal}],
    )
    start["config"]["rules"] = {
        "version": "R-BIG",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HUGE-HOLD",
                "priority": 10,
                "enabled": True,
                "text": (
                    f"If the amount is at least {threshold} Taka and the hour a clock in Dhaka showed when the event happened is 0, "
                    "and how many days ago, counted on a calendar in Dhaka, the customer first paid this payee is at least 1, "
                    "hold it as mule activity, and keep checking the rest."
                ),
            }
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    # 1. At 23:59:59+06:00 on 2026-12-10 (first_seen="2026-12-10"): txn.hour=23, first_seen_days=0 -> APPROVE
    tr1 = build_valid_event(
        "TRANSFER",
        session_id="S-BIG-BOUND",
        seq=2,
        ts="2026-12-10T23:59:59+06:00",
        received_at="2026-12-11T00:02:00+06:00",  # received_at after midnight MUST NOT affect txn.hour or first_seen_days!
    )
    tr1["amount"] = threshold
    tr1["counterparty"]["first_seen"] = "2026-12-10"
    r1 = client.post("/decide", json=tr1)
    assert r1.status_code == 200
    assert r1.json()["decision"] == "APPROVE"
    assert r1.json()["facts"] == {"txn.hour": 23, "counterparty.first_seen_days": 0}
    assert r1.json()["balance_after"] == huge_bal - threshold

    # 2. Remaining available_balance == threshold. Request threshold + 1 -> Step 3 INSUFFICIENT_FUNDS
    tr_over = build_valid_event(
        "TRANSFER",
        session_id="S-BIG-BOUND",
        seq=3,
        ts="2026-12-11T00:00:00+06:00",
        received_at="2026-12-11T00:00:01+06:00",
    )
    tr_over["amount"] = threshold + 1
    tr_over["counterparty"]["first_seen"] = "2026-12-10"
    r_over = client.post("/decide", json=tr_over)
    assert r_over.json()["decision"] == "DECLINE"
    assert r_over.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert r_over.json()["balance_after"] == threshold

    # 3. Exact boundary available_balance == threshold at 00:00:00+06:00 -> passes Step 3, matches R-HUGE-HOLD -> balance_after = 0!
    tr_exact = copy.deepcopy(tr_over)
    tr_exact["seq"] = 4
    tr_exact["amount"] = threshold
    r_exact = client.post("/decide", json=tr_exact)
    assert r_exact.status_code == 200
    assert r_exact.json()["decision"] == "HOLD"
    assert r_exact.json()["matched_rules"] == ["R-HUGE-HOLD"]
    assert r_exact.json()["facts"] == {"txn.hour": 0, "counterparty.first_seen_days": 1}
    assert r_exact.json()["balance_after"] == 0


# ---------------------------------------------------------------------------
# 5, 6 & 7. Window Boundaries, Missing Facts, Undefined Concepts & Memo Conflict Fingerprints
# ---------------------------------------------------------------------------


def test_edge_window_1s_boundaries_undefined_concepts_and_memo_null_vs_omitted_conflict() -> None:
    client = TestClient(create_app())

    start = make_session_start("S-WIN-EDGE", balance=80_000)
    start["config"]["rules"] = {
        "version": "R-WIN",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-UNDEF-AND-WIN",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the customer's external credit bureau rating is missing or null, "
                    "and the customer's SIM was swapped 1 minutes ago or less, "
                    "and the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is at least 1, "
                    "hold it as an account takeover, and keep checking the rest."
                ),
            }
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    # seq=2: MFS_CASHOUT at 22:39:59 (10m + 1s before 22:50:00 -> excluded!)
    c1 = build_valid_event("MFS_CASHOUT", session_id="S-WIN-EDGE", seq=2, ts="2026-12-10T22:39:59+06:00")
    del c1["memo"]  # omitted memo
    assert client.post("/decide", json=c1).status_code == 200

    # Re-sending seq=2 with explicit "memo": null (instead of omitted) -> 409 PAYLOAD_MISMATCH!
    c1_null_memo = copy.deepcopy(c1)
    c1_null_memo["memo"] = None
    r_conflict = client.post("/decide", json=c1_null_memo)
    assert r_conflict.status_code == 409
    assert r_conflict.json() == {"error": "PAYLOAD_MISMATCH"}

    # seq=3: SIM_SWAP at 22:48:01 (119 seconds before 22:50:00 -> floor(119/60) == 1 minute!)
    assert client.post(
        "/decide",
        json=build_valid_event("SIM_SWAP", session_id="S-WIN-EDGE", seq=3, ts="2026-12-10T22:48:01+06:00"),
    ).status_code == 200

    # seq=4: TRANSFER at 22:50:00 -> f.mins_since_sim_swap=1, f.cashouts_10m=0 (22:39:59 was 601s ago!) -> APPROVE
    tr4 = build_valid_event("TRANSFER", session_id="S-WIN-EDGE", seq=4, ts="2026-12-10T22:50:00+06:00")
    r4 = client.post("/decide", json=tr4)
    assert r4.json()["decision"] == "APPROVE"
    # Undefined concept is NOT echoed in response.facts (§8.2)
    assert r4.json()["facts"] == {"f.mins_since_sim_swap": 1, "f.cashouts_10m": 0}

    # seq=5: MFS_CASHOUT at 22:50:00 -> exact 10m boundary (600s) before 23:00:00!
    assert client.post(
        "/decide",
        json=build_valid_event("MFS_CASHOUT", session_id="S-WIN-EDGE", seq=5, ts="2026-12-10T22:50:00+06:00"),
    ).status_code == 200
    # seq=6: SIM_SWAP at 22:59:01 (59s before 23:00:00 -> floor(59/60) == 0 minutes!)
    assert client.post(
        "/decide",
        json=build_valid_event("SIM_SWAP", session_id="S-WIN-EDGE", seq=6, ts="2026-12-10T22:59:01+06:00"),
    ).status_code == 200

    # seq=7: TRANSFER at 23:00:00 -> undefined fact is missing (True), mins_since_sim_swap=0 (<=1), cashouts_10m=1 (>=1) -> HOLD!
    tr7 = build_valid_event("TRANSFER", session_id="S-WIN-EDGE", seq=7, ts="2026-12-10T23:00:00+06:00")
    r7 = client.post("/decide", json=tr7)
    assert r7.json()["decision"] == "HOLD"
    assert r7.json()["matched_rules"] == ["R-UNDEF-AND-WIN"]
    assert r7.json()["facts"] == {"f.mins_since_sim_swap": 0, "f.cashouts_10m": 1}


# ---------------------------------------------------------------------------
# 9. Zero Gap Timeout & 7-Slot Simultaneous Drop Wave (< 8s Budget)
# ---------------------------------------------------------------------------


def test_edge_zero_gap_timeout_and_7_slot_simultaneous_drop_wave() -> None:
    # A. gap_timeout_ms == 0 skips missing slot immediately without blocking
    client_zero = TestClient(create_app())
    start_zero = make_session_start("S-GAP-0")
    start_zero["config"]["gap_timeout_ms"] = 0
    assert client_zero.post("/decide", json=start_zero).status_code == 200

    assert client_zero.post("/decide", json=build_valid_event("LOGIN", session_id="S-GAP-0", seq=3)).status_code == 200
    r_stale = client_zero.post("/decide", json=build_valid_event("LOGIN", session_id="S-GAP-0", seq=2))
    assert r_stale.status_code == 409
    assert r_stale.json() == {"error": "STALE_SEQ"}

    # B. 7 consecutive dropped slots (seq 2..8) expire together in 1500ms (never 7 * 1500ms = 10.5s > 8s!)
    clock = ManualMonotonicClock(initial=0.0)
    store = InMemorySessionStore()
    app_multi = create_app(session_store=store, clock=clock)

    async def _run_multi_gap() -> None:
        transport = httpx.ASGITransport(app=app_multi)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            await ac.post("/decide", json=make_session_start("S-DROP-7"))
            session = await store.get_session("S-DROP-7")
            assert session is not None

            t9 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("TRANSFER", session_id="S-DROP-7", seq=9))
            )
            while 9 not in session.sequencer.buffered_seqs:
                await asyncio.sleep(0)

            assert sorted(session.sequencer.missing_deadlines.keys()) == [2, 3, 4, 5, 6, 7, 8]
            clock.advance(1.5)
            r9 = await t9
            assert r9.status_code == 200
            assert r9.json()["decision"] == "APPROVE"

            # Every dropped slot 2..8 now returns 409 STALE_SEQ on late arrival
            for dropped_seq in range(2, 9):
                rl = await ac.post(
                    "/decide",
                    json=build_valid_event("LOGIN", session_id="S-DROP-7", seq=dropped_seq),
                )
                assert rl.status_code == 409
                assert rl.json() == {"error": "STALE_SEQ"}

    asyncio.run(_run_multi_gap())


# ---------------------------------------------------------------------------
# 10, 11 & 12. Zero Hold Capacity, Default DECLINE (No Freeze), Freeze + Verdict Matrix
# ---------------------------------------------------------------------------


def test_edge_zero_hold_capacity_default_decline_and_frozen_internal_verdict_interactions() -> None:
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store))

    # 1. Default DECLINE ruleset must NEVER emit a FREEZE action
    s_def_dec = make_session_start("S-DEF-DEC", balance=40_000)
    s_def_dec["config"]["rules"] = {
        "version": "R-DEF-DEC",
        "default": {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION"},
        "rules": [],
    }
    assert client.post("/decide", json=s_def_dec).status_code == 200
    r_def = client.post("/decide", json=build_valid_event("BILL_PAY", session_id="S-DEF-DEC", seq=2))
    assert r_def.json()["decision"] == "DECLINE"
    assert r_def.json()["reason_codes"] == ["DORMANT_REACTIVATION"]
    assert r_def.json()["actions"] == []

    # 2. hold_capacity_per_hour == 0 immediately upgrades HOLD -> APPROVE (HOLD_CAPACITY_EXCEEDED)
    #    and on an INTERNAL transfer immediately credits the receiver!
    s_zero_cap = make_session_start(
        "S-ZERO-CAP",
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 50_000},
            {"account_id": "A-200", "customer_id": "C-200", "balance": 10_000},
        ],
    )
    s_zero_cap["config"]["hold_capacity_per_hour"] = 0
    s_zero_cap["config"]["rules"] = {
        "version": "R-HOLD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD-ALL",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 1 Taka, hold it as mule activity, and keep checking the rest.",
            }
        ],
    }
    assert client.post("/decide", json=s_zero_cap).status_code == 200
    int_tr = build_valid_event("TRANSFER", session_id="S-ZERO-CAP", seq=2)
    int_tr["rail"] = "INTERNAL"
    int_tr["amount"] = 12_000
    int_tr["counterparty"]["account_id"] = "A-200"
    r_zc = client.post("/decide", json=int_tr)
    assert r_zc.json()["decision"] == "APPROVE"
    assert r_zc.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r_zc.json()["matched_rules"] == ["R-HOLD-ALL"]
    assert r_zc.json()["balance_after"] == 38_000
    zc_session = asyncio.run(store.get_session("S-ZERO-CAP"))
    assert zc_session is not None
    assert zc_session.ledger.get_available_balance("A-200") == 22_000  # Immediately credited!

    # 3. Complex Freeze + Held INTERNAL Transfer + Verdict Interaction:
    #    - seq=2: Held INTERNAL transfer A-113 -> A-200 (10,000)
    #    - seq=3: Held external transfer from A-113 -> X-771 (8,000)
    #    - seq=4: A-200 triggers DECLINE + FREEZE
    #    - seq=5: A-113 triggers DECLINE + FREEZE
    #    - seq=6: ANALYST_VERDICT(ref_seq=2, LEGIT) -> frozen A-200 STILL receives +10,000 credit!
    #    - seq=7: ANALYST_VERDICT(ref_seq=3, FRAUD) -> frozen A-113 STILL receives +8,000 hold release!
    #    - seq=8: Subsequent outgoing on A-113 hits Step 2 ACCOUNT_FROZEN with actions == []!
    s_frz = make_session_start(
        "S-FRZ-MAT",
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 50_000},
            {"account_id": "A-200", "customer_id": "C-200", "balance": 10_000},
        ],
    )
    s_frz["config"]["rules"] = {
        "version": "R-FRZ-MAT",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-FRZ-30K",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 30000 Taka, decline it as an account takeover, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-HOLD-5K",
                "priority": 20,
                "enabled": True,
                "text": "If the amount is at least 5000 Taka, hold it as mule activity, and keep checking the rest.",
            },
        ],
    }
    assert client.post("/decide", json=s_frz).status_code == 200

    ev2 = build_valid_event("TRANSFER", session_id="S-FRZ-MAT", seq=2)
    ev2["rail"] = "INTERNAL"
    ev2["amount"] = 10_000
    ev2["counterparty"]["account_id"] = "A-200"
    assert client.post("/decide", json=ev2).json()["decision"] == "HOLD"

    ev3 = build_valid_event("TRANSFER", session_id="S-FRZ-MAT", seq=3)
    ev3["amount"] = 8_000
    assert client.post("/decide", json=ev3).json()["decision"] == "HOLD"

    # Freeze A-200 (amount 10,000 < 30,000 wouldn't freeze; credit A-200 first or send 30,000 after salary credit!)
    sal_200 = build_valid_event("SALARY_CREDIT", session_id="S-FRZ-MAT", seq=4)
    sal_200["account_id"] = "A-200"
    sal_200["customer"] = make_customer("C-200")
    sal_200["amount"] = 25_000
    assert client.post("/decide", json=sal_200).json()["balance_after"] == 35_000

    frz_200 = build_valid_event("BILL_PAY", session_id="S-FRZ-MAT", seq=5)
    frz_200["account_id"] = "A-200"
    frz_200["customer"] = make_customer("C-200")
    frz_200["amount"] = 30_000
    r_f200 = client.post("/decide", json=frz_200)
    assert r_f200.json()["actions"] == [{"type": "FREEZE", "account_id": "A-200"}]

    # Freeze A-113 (available is 50,000 - 10,000 - 8,000 = 32,000 >= 30,000)
    frz_113 = build_valid_event("BILL_PAY", session_id="S-FRZ-MAT", seq=6)
    frz_113["amount"] = 30_000
    r_f113 = client.post("/decide", json=frz_113)
    assert r_f113.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]

    # LEGIT verdict on seq=2 -> credits frozen A-200 (+10,000 -> 45,000)
    v_legit = build_valid_event("ANALYST_VERDICT", session_id="S-FRZ-MAT", seq=7)
    v_legit["ref_seq"] = 2
    v_legit["verdict"] = "LEGIT"
    assert client.post("/decide", json=v_legit).status_code == 200

    # FRAUD verdict on seq=3 -> releases +8,000 back to frozen A-113 (32,000 -> 40,000)
    v_fraud = build_valid_event("ANALYST_VERDICT", session_id="S-FRZ-MAT", seq=8)
    v_fraud["ref_seq"] = 3
    v_fraud["verdict"] = "FRAUD"
    assert client.post("/decide", json=v_fraud).status_code == 200

    # Outgoing attempt on frozen A-113 declines at Step 2 with actions=[] and balance_after=40,000
    out_after = build_valid_event("BILL_PAY", session_id="S-FRZ-MAT", seq=9)
    out_after["amount"] = 100
    r_after = client.post("/decide", json=out_after)
    assert r_after.json() == {
        "decision": "DECLINE",
        "reason_codes": ["ACCOUNT_FROZEN"],
        "matched_rules": [],
        "actions": [],
        "balance_after": 40_000,
        "explanation": "DECLINE (ACCOUNT_FROZEN): account A-113 is frozen.",
    }

    frz_session = asyncio.run(store.get_session("S-FRZ-MAT"))
    assert frz_session is not None
    assert frz_session.ledger.get_available_balance("A-200") == 45_000
    assert frz_session.ledger.get_available_balance("A-113") == 40_000
    frz_session.ledger.verify_all_invariants()


# ---------------------------------------------------------------------------
# 13. Production ASGI Entrypoint, Debug Route Lockdown & Dependency Consistency (REQ-P6-04)
# ---------------------------------------------------------------------------


def test_deployment_readiness_asgi_entrypoint_debug_lockdown_and_manifest_consistency() -> None:
    from pathlib import Path
    import tomllib
    from app.main import APP_VERSION, app as production_asgi_app

    # 1. Production ASGI entrypoint serves GET /health and disables debug Swagger/OpenAPI routes
    prod_client = TestClient(production_asgi_app)
    r_health = prod_client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json() == {"status": "ok"}

    for debug_route in ("/docs", "/redoc", "/openapi.json"):
        assert prod_client.get(debug_route).status_code == 404

    # 2. Version & dependency consistency between pyproject.toml, app.main, and requirements.txt
    repo_root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == APP_VERSION == "1.0.0"

    req_lines = [
        ln.strip()
        for ln in (repo_root / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    for core_dep in pyproject["project"]["dependencies"]:
        assert core_dep in req_lines

    # 3. README.md exists with setup, deployment instructions, and AI assistant disclosure
    readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
    assert "--workers 1" in readme_text
    assert "/health" in readme_text
    assert "/decide" in readme_text
    assert "AI Assistant Disclosure" in readme_text

