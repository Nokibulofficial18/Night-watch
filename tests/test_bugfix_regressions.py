"""Regression tests for F01, F17, F48, BUILTINS mappings, and received_at >= ts validation."""

from __future__ import annotations

import copy

from fastapi.testclient import TestClient
import pytest

from app.domain.constants import CANONICAL_ACK_RESPONSE
from app.domain.errors import CompilationFailedError
from app.main import create_app
from app.rules.ast_nodes import LeafCondition, Operator
from app.rules.parser import parse_single_rule
from app.rules.resolver import resolve_subject_identifier
from tests.conftest import build_valid_event, make_customer, make_session_start


def _compile(text: str, rule_id: str = "R-REG") -> LeafCondition:
    rule = parse_single_rule(rule_id=rule_id, priority=10, enabled=True, text=text)
    assert isinstance(rule.when, LeafCondition)
    return rule.when


# ---------------------------------------------------------------------------
# 1. F01 — "different cash-out agents" -> f.agents_90m
# ---------------------------------------------------------------------------


def test_regression_f01_different_cashout_agents_resolves_to_agents_90m_and_holds() -> None:
    leaf = _compile(
        "If the number of different cash-out agents used by the same account in the 90 minutes "
        "before this event, including this event is equal to 2, then hold it for the analysts "
        "as mule activity, and don't check any further rules."
    )
    assert leaf == LeafCondition("f.agents_90m", Operator.EQ, 2)

    client = TestClient(create_app())
    start = make_session_start(
        "S-REG-F01",
        accounts=[{"account_id": "A-701", "customer_id": "C-701", "balance": 100_000}],
    )
    start["ts"] = "2026-12-09T21:00:00+06:00"
    start["received_at"] = "2026-12-09T21:00:00+06:00"
    start["config"]["night_start"] = "2026-12-09T21:00:00+06:00"
    start["config"]["night_end"] = "2026-12-10T06:00:00+06:00"
    start["config"]["rules"]["rules"] = []
    assert client.post("/decide", json=start).status_code == 200

    # seq=2: older than 90m before 23:13:20 -> excluded
    for seq, ts, amt, agent in [
        (2, "2026-12-09T21:16:40+06:00", 31, "G-OLD"),
        (3, "2026-12-09T23:11:40+06:00", 10, "G-T"),
        (4, "2026-12-09T23:12:30+06:00", 11, "G-T"),
    ]:
        ev = build_valid_event("MFS_CASHOUT", session_id="S-REG-F01", seq=seq, ts=ts, received_at=ts)
        ev["account_id"] = "A-701"
        ev["customer"] = make_customer("C-701")
        ev["amount"] = amt
        ev["agent_id"] = agent
        assert client.post("/decide", json=ev).status_code == 200

    upd = build_valid_event(
        "RULES_UPDATE",
        session_id="S-REG-F01",
        seq=5,
        ts="2026-12-09T23:13:19+06:00",
        received_at="2026-12-09T23:13:19+06:00",
    )
    upd["rules"] = {
        "version": "V2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "H-MEASURE",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the number of different cash-out agents used by the same account in the "
                    "90 minutes before this event, including this event is equal to 2, then hold "
                    "it for the analysts as mule activity, and don't check any further rules."
                ),
            }
        ],
    }
    r_upd = client.post("/decide", json=upd)
    assert r_upd.status_code == 200
    assert r_upd.json() == CANONICAL_ACK_RESPONSE

    ev6 = build_valid_event(
        "MFS_CASHOUT",
        session_id="S-REG-F01",
        seq=6,
        ts="2026-12-09T23:13:20+06:00",
        received_at="2026-12-09T23:13:20+06:00",
    )
    ev6["account_id"] = "A-701"
    ev6["customer"] = make_customer("C-701")
    ev6["amount"] = 12
    ev6["agent_id"] = "G-NEW"
    r6 = client.post("/decide", json=ev6)
    assert r6.status_code == 200
    body6 = r6.json()
    assert body6["decision"] == "HOLD"
    assert body6["matched_rules"] == ["H-MEASURE"]
    assert body6["facts"] == {"f.agents_90m": 2}


# ---------------------------------------------------------------------------
# 2. F17 & F48 — Embedded Amount Filter vs Outer Count Comparison
# ---------------------------------------------------------------------------


def test_regression_f17_and_f48_embedded_amount_filter_with_outer_count_comparison_and_malformed_rejection() -> None:
    # Direct compile checks for f.dev_big_60m and f.small_card_10m across eq / gte / neq
    leaf_f17 = _compile(
        "If the number of earlier transfers or MFS cash-outs on the same device with an amount "
        "of at least 10000 Taka in the 60 minutes before this event is equal to 1, then hold it "
        "for the analysts as an account takeover, and don't check any further rules."
    )
    assert leaf_f17 == LeafCondition("f.dev_big_60m", Operator.EQ, 1)

    leaf_f48 = _compile(
        "If the number of earlier card payments of the same card with an amount of at most "
        "100 Taka in the 10 minutes before this event is equal to 1, then hold it for the "
        "analysts as card testing, and don't check any further rules."
    )
    assert leaf_f48 == LeafCondition("f.small_card_10m", Operator.EQ, 1)

    leaf_f48_short = _compile(
        "If the number of earlier card payments of at most 100 Taka on the same card in the "
        "10 minutes before this event is equal to 1, hold it as card testing, and keep checking the rest."
    )
    assert leaf_f48_short == LeafCondition("f.small_card_10m", Operator.EQ, 1)

    # Malformed numeric RHS expressions MUST still raise CompilationFailedError
    for bad_rule in (
        'If the amount is at least "fifty", hold it as an account takeover, and keep checking the rest.',
        "If the amount is 50k or more, hold it as an account takeover, and keep checking the rest.",
        (
            'If the number of earlier card payments of the same card with an amount of at most '
            '100 Taka in the 10 minutes before this event is at least "one", hold it as card testing, '
            "and don't check any further rules."
        ),
    ):
        with pytest.raises(CompilationFailedError):
            parse_single_rule(rule_id="R-BAD-NUM", priority=10, enabled=True, text=bad_rule)

    client = TestClient(create_app())

    # HTTP workflow A: f.dev_big_60m
    s17 = make_session_start(
        "S-REG-F17",
        accounts=[{"account_id": "A-701", "customer_id": "C-701", "balance": 100_000}],
    )
    s17["config"]["rules"]["rules"] = []
    assert client.post("/decide", json=s17).status_code == 200

    for seq, ts, amt, dev in [
        (2, "2026-12-10T22:56:40+06:00", 10_000, "D-K"),  # qualifies (>= 10000 on D-K)
        (3, "2026-12-10T23:06:40+06:00", 9_999, "D-K"),   # < 10000 -> excluded
        (4, "2026-12-10T23:08:20+06:00", 12_001, "D-OTHER"),  # different device -> excluded
    ]:
        ev = build_valid_event("TRANSFER", session_id="S-REG-F17", seq=seq, ts=ts, received_at=ts)
        ev["account_id"] = "A-701"
        ev["customer"] = make_customer("C-701")
        ev["amount"] = amt
        ev["device_id"] = dev
        assert client.post("/decide", json=ev).status_code == 200

    upd17 = build_valid_event(
        "RULES_UPDATE",
        session_id="S-REG-F17",
        seq=5,
        ts="2026-12-10T23:13:19+06:00",
        received_at="2026-12-10T23:13:19+06:00",
    )
    upd17["rules"] = {
        "version": "V2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "H-DEV-BIG",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the number of earlier transfers or MFS cash-outs on the same device "
                    "with an amount of at least 10000 Taka in the 60 minutes before this event "
                    "is equal to 1, then hold it for the analysts as an account takeover, and "
                    "don't check any further rules."
                ),
            }
        ],
    }
    r_u17 = client.post("/decide", json=upd17)
    assert r_u17.status_code == 200 and r_u17.json() == CANONICAL_ACK_RESPONSE

    tr17 = build_valid_event(
        "TRANSFER",
        session_id="S-REG-F17",
        seq=6,
        ts="2026-12-10T23:13:20+06:00",
        received_at="2026-12-10T23:13:20+06:00",
    )
    tr17["account_id"] = "A-701"
    tr17["customer"] = make_customer("C-701")
    tr17["amount"] = 10_003
    tr17["device_id"] = "D-K"
    r_tr17 = client.post("/decide", json=tr17)
    assert r_tr17.status_code == 200
    assert r_tr17.json()["decision"] == "HOLD"
    assert r_tr17.json()["facts"] == {"f.dev_big_60m": 1}

    # HTTP workflow B: f.small_card_10m
    s48 = make_session_start(
        "S-REG-F48",
        accounts=[{"account_id": "A-701", "customer_id": "C-701", "balance": 100_000}],
    )
    s48["config"]["rules"]["rules"] = []
    assert client.post("/decide", json=s48).status_code == 200

    for seq, ts, amt, cid in [
        (2, "2026-12-10T23:04:00+06:00", 100, "K-44"),   # qualifies (<= 100 on K-44 within 10m)
        (3, "2026-12-10T23:05:50+06:00", 101, "K-44"),   # > 100 -> excluded
        (4, "2026-12-10T23:06:40+06:00", 50, "K-ALT"),   # different card -> excluded
    ]:
        ev = build_valid_event("CARD_TXN", session_id="S-REG-F48", seq=seq, ts=ts, received_at=ts)
        ev["account_id"] = "A-701"
        ev["customer"] = make_customer("C-701")
        ev["amount"] = amt
        ev["card_id"] = cid
        assert client.post("/decide", json=ev).status_code == 200

    upd48 = build_valid_event(
        "RULES_UPDATE",
        session_id="S-REG-F48",
        seq=5,
        ts="2026-12-10T23:13:19+06:00",
        received_at="2026-12-10T23:13:19+06:00",
    )
    upd48["rules"] = {
        "version": "V2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "H-SMALL-CARD",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the number of earlier card payments of the same card with an amount "
                    "of at most 100 Taka in the 10 minutes before this event is equal to 1, "
                    "then hold it for the analysts as card testing, and don't check any further rules."
                ),
            }
        ],
    }
    r_u48 = client.post("/decide", json=upd48)
    assert r_u48.status_code == 200 and r_u48.json() == CANONICAL_ACK_RESPONSE

    card48 = build_valid_event(
        "CARD_TXN",
        session_id="S-REG-F48",
        seq=6,
        ts="2026-12-10T23:13:20+06:00",
        received_at="2026-12-10T23:13:20+06:00",
    )
    card48["account_id"] = "A-701"
    card48["customer"] = make_customer("C-701")
    card48["amount"] = 100
    card48["card_id"] = "K-44"
    r_c48 = client.post("/decide", json=card48)
    assert r_c48.status_code == 200
    assert r_c48.json()["decision"] == "HOLD"
    assert r_c48.json()["facts"] == {"f.small_card_10m": 1}


# ---------------------------------------------------------------------------
# 3. BUILTINS — Direct Mappings & Midnight Transfer HOLD
# ---------------------------------------------------------------------------


def test_regression_builtins_english_mappings_and_midnight_transfer_hold() -> None:
    # Direct subject-to-fact mappings
    assert resolve_subject_identifier("the transaction hour") == "txn.hour"
    assert (
        resolve_subject_identifier(
            "whether the payment location matches the customer's home city"
        )
        == "txn.geo_is_home"
    )
    assert (
        resolve_subject_identifier(
            "whether the bank has confirmed this payee as a fraudster"
        )
        == "counterparty.confirmed_fraud"
    )

    # Direct full-rule compilation checks
    assert _compile(
        "If the transaction hour is equal to 0, then hold it for the analysts as mule activity, and don't check any further rules."
    ) == LeafCondition("txn.hour", Operator.EQ, 0)
    assert _compile(
        "If whether the payment location matches the customer's home city is equal to false, then hold it for the analysts as mule activity, and don't check any further rules."
    ) == LeafCondition("txn.geo_is_home", Operator.EQ, False)
    assert _compile(
        "If whether the bank has confirmed this payee as a fraudster is equal to true, then hold it for the analysts as mule activity, and don't check any further rules."
    ) == LeafCondition("counterparty.confirmed_fraud", Operator.EQ, True)

    # Complete HTTP ruleset update + midnight transfer verification
    client = TestClient(create_app())
    start = make_session_start(
        "S-REG-BUILTINS",
        accounts=[{"account_id": "A-701", "customer_id": "C-701", "balance": 20_000}],
    )
    start["ts"] = "2026-12-09T21:00:00+06:00"
    start["received_at"] = "2026-12-09T21:00:00+06:00"
    start["config"]["night_start"] = "2026-12-09T21:00:00+06:00"
    start["config"]["night_end"] = "2026-12-10T06:00:00+06:00"
    start["config"]["rules"]["rules"] = []
    assert client.post("/decide", json=start).status_code == 200

    badd = build_valid_event(
        "BENEFICIARY_ADD",
        session_id="S-REG-BUILTINS",
        seq=2,
        ts="2026-12-09T23:58:50+06:00",
        received_at="2026-12-09T23:58:50+06:00",
    )
    badd["customer"] = {
        "id": "C-701",
        "segment": "GENERAL",
        "age_band": "36-45",
        "account_age_days": 900,
        "last_active_days": 2,
        "home_geo": "Khulna",
        "avg_monthly_out": 10_000,
    }
    badd["beneficiary"] = {
        "account_id": "X-818",
        "bank": "Harbor Bank",
        "name": "Sundar Trading",
    }
    assert client.post("/decide", json=badd).status_code == 200

    upd = build_valid_event(
        "RULES_UPDATE",
        session_id="S-REG-BUILTINS",
        seq=3,
        ts="2026-12-09T23:59:50+06:00",
        received_at="2026-12-09T23:59:50+06:00",
    )
    upd["rules"] = {
        "version": "V2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "B-TIME",
                "priority": 0,
                "enabled": True,
                "text": "If the transaction hour is equal to 0, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-BAL",
                "priority": 1,
                "enabled": True,
                "text": "If the available balance is more than 999999 Taka, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-GEO",
                "priority": 2,
                "enabled": True,
                "text": "If whether the payment location matches the customer's home city is equal to false, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-PCT",
                "priority": 3,
                "enabled": True,
                "text": "If the amount as a percentage of the customer's average monthly outgoing amount is more than 70, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-AGE",
                "priority": 4,
                "enabled": True,
                "text": "If the number of days since this customer first paid this payee is more than 90, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-ADD",
                "priority": 5,
                "enabled": True,
                "text": "If the number of full minutes since this customer last added this payee as a beneficiary is less than 1, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-NEW",
                "priority": 6,
                "enabled": True,
                "text": "If whether the payee is new is equal to true, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
            {
                "id": "B-FRAUD",
                "priority": 7,
                "enabled": True,
                "text": "If whether the bank has confirmed this payee as a fraudster is equal to true, then hold it for the analysts as mule activity, and don't check any further rules.",
            },
        ],
    }
    r_upd = client.post("/decide", json=upd)
    assert r_upd.status_code == 200
    assert r_upd.json() == CANONICAL_ACK_RESPONSE

    tr_midnight = {
        "session_id": "S-REG-BUILTINS",
        "seq": 4,
        "type": "TRANSFER",
        "ts": "2026-12-10T00:00:00+06:00",
        "received_at": "2026-12-10T00:00:00+06:00",
        "customer": copy.deepcopy(badd["customer"]),
        "account_id": "A-701",
        "amount": 299,
        "rail": "NPSB",
        "geo": "Khulna",
        "device_id": "D-K",
        "counterparty": {
            "account_id": "X-818",
            "bank": "Harbor Bank",
            "name": "Sundar Trading",
            "first_seen": "2026-12-09",
        },
    }
    r_tr = client.post("/decide", json=tr_midnight)
    assert r_tr.status_code == 200
    body_tr = r_tr.json()
    assert body_tr["decision"] == "HOLD"
    assert body_tr["matched_rules"] == ["B-TIME"]
    assert body_tr["facts"] == {
        "txn.hour": 0,
        "account.balance": 20_000,
        "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": 2,
        "counterparty.first_seen_days": 1,
        "counterparty.mins_since_beneficiary_add": 1,
        "counterparty.is_new": False,
        "counterparty.confirmed_fraud": False,
    }


# ---------------------------------------------------------------------------
# 4. Timestamp Validation — received_at >= ts (400 INVALID_FIELD, seq preserved)
# ---------------------------------------------------------------------------


def test_regression_received_at_earlier_than_ts_rejected_without_consuming_seq() -> None:
    client = TestClient(create_app())

    # 4a. SESSION_START with received_at < ts rejected (400 INVALID_FIELD) without creating session
    bad_start = make_session_start("S-REG-TS", balance=50_000)
    bad_start["ts"] = "2026-12-10T22:30:00+06:00"
    bad_start["received_at"] = "2026-12-10T22:29:59+06:00"
    r_bad_start = client.post("/decide", json=bad_start)
    assert r_bad_start.status_code == 400
    assert r_bad_start.json() == {"error": "INVALID_FIELD"}

    # Corrected SESSION_START at same seq=1 with equal timestamps (received_at == ts) succeeds!
    good_start = copy.deepcopy(bad_start)
    good_start["received_at"] = "2026-12-10T22:30:00+06:00"
    r_good_start = client.post("/decide", json=good_start)
    assert r_good_start.status_code == 200
    assert r_good_start.json() == CANONICAL_ACK_RESPONSE

    # 4b. Money-out event at seq=2 with received_at < ts rejected; seq=2 not consumed & balance untouched
    bad_ev2 = build_valid_event(
        "BILL_PAY",
        session_id="S-REG-TS",
        seq=2,
        ts="2026-12-10T22:40:10+06:00",
        received_at="2026-12-10T22:40:09+06:00",
    )
    bad_ev2["amount"] = 5_000
    r_bad_ev2 = client.post("/decide", json=bad_ev2)
    assert r_bad_ev2.status_code == 400
    assert r_bad_ev2.json() == {"error": "INVALID_FIELD"}

    # Corrected seq=2 with equal timestamp (received_at == ts) succeeds and debits once (45,000)
    equal_ev2 = copy.deepcopy(bad_ev2)
    equal_ev2["received_at"] = "2026-12-10T22:40:10+06:00"
    r_eq_ev2 = client.post("/decide", json=equal_ev2)
    assert r_eq_ev2.status_code == 200
    assert r_eq_ev2.json()["decision"] == "APPROVE"
    assert r_eq_ev2.json()["balance_after"] == 45_000
