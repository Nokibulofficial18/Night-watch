"""Phase 1 tests: All 15 event schemas, strict JSON typing, and 400 validation errors."""

import copy
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.domain.constants import (
    ALL_EVENT_TYPES,
    CANONICAL_ACK_RESPONSE,
    MONEY_EVENT_TYPES,
    NON_MONEY_EVENT_TYPES,
    EventType,
)
from app.schemas.events import EVENT_MODEL_BY_TYPE
from app.validation.validator import validate_event_dict
from tests.conftest import build_valid_event, make_session_start


def test_all_15_event_types_registered_and_modeled() -> None:
    assert len(ALL_EVENT_TYPES) == 15
    assert set(EVENT_MODEL_BY_TYPE.keys()) == set(EventType)
    assert len(NON_MONEY_EVENT_TYPES) == 9
    assert len(MONEY_EVENT_TYPES) == 6


def test_all_15_valid_events_accepted_over_http(client: TestClient) -> None:
    # 1. SESSION_START (seq=1)
    start = make_session_start("S-all15")
    r_start = client.post("/decide", json=start)
    assert r_start.status_code == 200
    assert r_start.json() == CANONICAL_ACK_RESPONSE

    # 2..14: All non-start/non-end events
    middle_types = [
        "LOGIN",
        "SIM_SWAP",
        "DEVICE_CHANGE",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "ANALYST_VERDICT",
        "RULES_UPDATE",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
    ]
    seq = 2
    for ev_type in middle_types:
        ts = f"2026-12-10T22:{30 + seq:02d}:00+06:00"
        payload = build_valid_event(
            ev_type,
            session_id="S-all15",
            seq=seq,
            ts=ts,
            received_at=ts,
        )
        resp = client.post("/decide", json=payload)
        assert resp.status_code == 200, f"Event {ev_type} failed: {resp.text}"
        body = resp.json()
        if EventType(ev_type) in NON_MONEY_EVENT_TYPES:
            assert body == CANONICAL_ACK_RESPONSE
        else:
            assert body["decision"] in {"APPROVE", "HOLD", "DECLINE"}
            assert isinstance(body["balance_after"], int)
            assert isinstance(body["explanation"], str)
        seq += 1

    # 15. SESSION_END
    end_payload = build_valid_event(
        "SESSION_END",
        session_id="S-all15",
        seq=seq,
        ts="2026-12-10T23:55:00+06:00",
        received_at="2026-12-10T23:55:00+06:00",
    )
    r_end = client.post("/decide", json=end_payload)
    assert r_end.status_code == 200
    assert r_end.json() == CANONICAL_ACK_RESPONSE


@pytest.mark.parametrize("bad_type", ["WIRE_TRANSFER", "CARD_PAYMENT", "login", ""])
def test_unknown_type_returns_400_unknown_type(client: TestClient, bad_type: str) -> None:
    payload = build_valid_event("LOGIN")
    payload["type"] = bad_type
    resp = client.post("/decide", json=payload)
    assert resp.status_code == 400
    assert resp.json() == {"error": "UNKNOWN_TYPE"}


@pytest.mark.parametrize("non_str_type", [123, True, ["LOGIN"], {"name": "LOGIN"}])
def test_non_string_type_returns_400_invalid_field(
    client: TestClient,
    non_str_type: Any,
) -> None:
    payload = build_valid_event("LOGIN")
    payload["type"] = non_str_type
    resp = client.post("/decide", json=payload)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize("env_key", ["session_id", "seq", "type", "ts", "received_at"])
@pytest.mark.parametrize("mode", ["omit", "null"])
def test_missing_or_null_envelope_field_returns_400_missing_field(
    client: TestClient,
    env_key: str,
    mode: str,
) -> None:
    payload = build_valid_event("LOGIN")
    if mode == "omit":
        del payload[env_key]
    else:
        payload[env_key] = None
    resp = client.post("/decide", json=payload)
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}


@pytest.mark.parametrize(
    ("event_type", "field_path"),
    [
        ("SESSION_START", ("config",)),
        ("SESSION_START", ("config", "night_start")),
        ("SESSION_START", ("config", "night_end")),
        ("SESSION_START", ("config", "hold_capacity_per_hour")),
        ("SESSION_START", ("config", "gap_timeout_ms")),
        ("SESSION_START", ("config", "accounts")),
        ("SESSION_START", ("config", "rules")),
        ("SESSION_START", ("config", "rules", "version")),
        ("SESSION_START", ("config", "rules", "default")),
        ("SESSION_START", ("config", "rules", "default", "decision")),
        ("SESSION_START", ("config", "rules", "default", "reason")),
        ("SESSION_START", ("config", "rules", "rules")),
        ("RULES_UPDATE", ("rules",)),
        ("LOGIN", ("customer",)),
        ("LOGIN", ("customer", "id")),
        ("LOGIN", ("customer", "segment")),
        ("LOGIN", ("customer", "age_band")),
        ("LOGIN", ("customer", "account_age_days")),
        ("LOGIN", ("customer", "last_active_days")),
        ("LOGIN", ("customer", "avg_monthly_out")),
        ("LOGIN", ("customer", "home_geo")),
        ("LOGIN", ("device_id",)),
        ("LOGIN", ("geo",)),
        ("LOGIN", ("success",)),
        ("SIM_SWAP", ("customer",)),
        ("DEVICE_CHANGE", ("old_device_id",)),
        ("DEVICE_CHANGE", ("new_device_id",)),
        ("PASSWORD_RESET", ("device_id",)),
        ("PASSWORD_RESET", ("method",)),
        ("BENEFICIARY_ADD", ("beneficiary",)),
        ("BENEFICIARY_ADD", ("beneficiary", "account_id")),
        ("BENEFICIARY_ADD", ("beneficiary", "bank")),
        ("BENEFICIARY_ADD", ("beneficiary", "name")),
        ("ANALYST_VERDICT", ("ref_seq",)),
        ("ANALYST_VERDICT", ("verdict",)),
        ("SALARY_CREDIT", ("account_id",)),
        ("SALARY_CREDIT", ("amount",)),
        ("SALARY_CREDIT", ("source",)),
        ("REMITTANCE_IN", ("source_country",)),
        ("TRANSFER", ("rail",)),
        ("TRANSFER", ("device_id",)),
        ("TRANSFER", ("geo",)),
        ("TRANSFER", ("counterparty",)),
        ("TRANSFER", ("counterparty", "account_id")),
        ("TRANSFER", ("counterparty", "bank")),
        ("TRANSFER", ("counterparty", "name")),
        ("MFS_CASHOUT", ("agent_id",)),
        ("MFS_CASHOUT", ("geo",)),
        ("CARD_TXN", ("card_id",)),
        ("CARD_TXN", ("merchant",)),
        ("CARD_TXN", ("merchant", "id")),
        ("CARD_TXN", ("merchant", "category")),
        ("CARD_TXN", ("merchant", "country")),
        ("CARD_TXN", ("entry_mode",)),
        ("BILL_PAY", ("biller_category",)),
    ],
)
@pytest.mark.parametrize("mode", ["omit", "null"])
def test_required_fields_absent_or_null_return_400_missing_field(
    client: TestClient,
    event_type: str,
    field_path: tuple[str, ...],
    mode: str,
) -> None:
    seq = 1 if event_type == "SESSION_START" else 2
    payload = build_valid_event(event_type, seq=seq)
    target = payload
    for key in field_path[:-1]:
        target = target[key]
    leaf = field_path[-1]
    if mode == "omit":
        del target[leaf]
    else:
        target[leaf] = None

    resp = client.post("/decide", json=payload)
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}


def test_missing_fields_inside_array_items_return_400_missing_field(client: TestClient) -> None:
    # Missing balance in config.accounts[0]
    p1 = make_session_start("S-arr-1")
    del p1["config"]["accounts"][0]["balance"]
    r1 = client.post("/decide", json=p1)
    assert r1.status_code == 400
    assert r1.json() == {"error": "MISSING_FIELD"}

    # Null text in config.rules.rules[0]
    p2 = make_session_start("S-arr-2")
    p2["config"]["rules"]["rules"][0]["text"] = None
    r2 = client.post("/decide", json=p2)
    assert r2.status_code == 400
    assert r2.json() == {"error": "MISSING_FIELD"}


def test_counterparty_first_seen_key_required_but_null_or_valid_date_allowed(
    client: TestClient,
) -> None:
    client.post("/decide", json=make_session_start("S-fs"))

    # 1. Key omitted -> 400 MISSING_FIELD
    omitted = build_valid_event("TRANSFER", session_id="S-fs", seq=2)
    del omitted["counterparty"]["first_seen"]
    r_omit = client.post("/decide", json=omitted)
    assert r_omit.status_code == 400
    assert r_omit.json() == {"error": "MISSING_FIELD"}

    # 2. Value is null -> 200 valid
    null_fs = build_valid_event("TRANSFER", session_id="S-fs", seq=2)
    null_fs["counterparty"]["first_seen"] = None
    assert client.post("/decide", json=null_fs).status_code == 200

    # 3. Value is valid YYYY-MM-DD -> 200 valid
    date_fs = build_valid_event("TRANSFER", session_id="S-fs", seq=3)
    date_fs["counterparty"]["first_seen"] = "2024-02-29"  # 2024 leap year
    assert client.post("/decide", json=date_fs).status_code == 200

    # 4. Invalid calendar date / format -> 400 INVALID_FIELD
    for bad_date in ["2025-02-29", "2026-13-01", "10-12-2026", "2026/12/10", 20261210, True]:
        bad_fs = build_valid_event("TRANSFER", session_id="S-fs", seq=4)
        bad_fs["counterparty"]["first_seen"] = bad_date
        r_bad = client.post("/decide", json=bad_fs)
        assert r_bad.status_code == 400
        assert r_bad.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize("event_type", ["TRANSFER", "MFS_CASHOUT"])
def test_memo_optional_nullable_empty_and_bangla_valid_non_string_invalid(
    client: TestClient,
    event_type: str,
) -> None:
    session_id = f"S-memo-{event_type}"
    client.post("/decide", json=make_session_start(session_id))

    # 1. Omitted completely
    ev1 = build_valid_event(event_type, session_id=session_id, seq=2)
    del ev1["memo"]
    assert client.post("/decide", json=ev1).status_code == 200

    # 2. Explicit null
    ev2 = build_valid_event(event_type, session_id=session_id, seq=3)
    ev2["memo"] = None
    assert client.post("/decide", json=ev2).status_code == 200

    # 3. Empty string "" and Bangla Unicode
    ev3 = build_valid_event(event_type, session_id=session_id, seq=4)
    ev3["memo"] = ""
    assert client.post("/decide", json=ev3).status_code == 200

    ev4 = build_valid_event(event_type, session_id=session_id, seq=5)
    ev4["memo"] = "জরুরি বিকাশ ক্যাশআউট urgent"
    assert client.post("/decide", json=ev4).status_code == 200

    # 4. Non-string -> 400 INVALID_FIELD
    for bad_memo in [123, True, ["memo"], {"text": "hi"}]:
        ev_bad = build_valid_event(event_type, session_id=session_id, seq=6)
        ev_bad["memo"] = bad_memo
        r_bad = client.post("/decide", json=ev_bad)
        assert r_bad.status_code == 400
        assert r_bad.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize(
    ("mutator"),
    [
        # Python bool-is-int traps
        lambda p: p.__setitem__("seq", True),
        lambda p: p.__setitem__("amount", True),
        lambda p: p.__setitem__("amount", False),
        lambda p: p["customer"].__setitem__("account_age_days", True),
        lambda p: p["customer"].__setitem__("last_active_days", False),
        lambda p: p["customer"].__setitem__("avg_monthly_out", True),
        # Float / string for integer
        lambda p: p.__setitem__("amount", 15000.0),
        lambda p: p.__setitem__("amount", "15000"),
        lambda p: p.__setitem__("seq", 2.0),
        # Non-positive amount or seq
        lambda p: p.__setitem__("amount", 0),
        lambda p: p.__setitem__("amount", -500),
        lambda p: p.__setitem__("seq", 0),
        lambda p: p.__setitem__("seq", -2),
        # Negative customer stats
        lambda p: p["customer"].__setitem__("account_age_days", -1),
        lambda p: p["customer"].__setitem__("last_active_days", -1),
        lambda p: p["customer"].__setitem__("avg_monthly_out", -1),
        # Bad enums
        lambda p: p.__setitem__("rail", "SWIFT"),
        lambda p: p["customer"].__setitem__("segment", "VIP"),
        lambda p: p["customer"].__setitem__("age_band", "60-70"),
        # Malformed timestamps (wrong timezone, Z, fractional seconds, impossible date)
        lambda p: p.__setitem__("ts", "2026-12-10T22:40:00Z"),
        lambda p: p.__setitem__("ts", "2026-12-10T22:40:00+00:00"),
        lambda p: p.__setitem__("ts", "2026-12-10T22:40:00.500+06:00"),
        lambda p: p.__setitem__("received_at", "2026-02-30T22:40:00+06:00"),
        # Wrong nested container types
        lambda p: p.__setitem__("customer", ["C-113"]),
        lambda p: p.__setitem__("counterparty", "X-771"),
    ],
)
def test_strict_type_and_domain_errors_return_400_invalid_field(
    client: TestClient,
    mutator: Any,
) -> None:
    payload = build_valid_event("TRANSFER", session_id="S-inv", seq=2)
    mutator(payload)
    resp = client.post("/decide", json=payload)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


def test_boolean_fields_reject_integers_and_session_start_requires_seq_1(
    client: TestClient,
) -> None:
    # LOGIN.success = 1 -> INVALID_FIELD
    login = build_valid_event("LOGIN", seq=2)
    login["success"] = 1
    r_login = client.post("/decide", json=login)
    assert r_login.status_code == 400
    assert r_login.json() == {"error": "INVALID_FIELD"}

    # SESSION_START with seq=2 -> INVALID_FIELD
    bad_start = make_session_start("S-badseq")
    bad_start["seq"] = 2
    r_start = client.post("/decide", json=bad_start)
    assert r_start.status_code == 400
    assert r_start.json() == {"error": "INVALID_FIELD"}

    # ANALYST_VERDICT with ref_seq=0 -> INVALID_FIELD
    bad_verdict = build_valid_event("ANALYST_VERDICT", seq=2)
    bad_verdict["ref_seq"] = 0
    r_verdict = client.post("/decide", json=bad_verdict)
    assert r_verdict.status_code == 400
    assert r_verdict.json() == {"error": "INVALID_FIELD"}


def test_zero_avg_monthly_out_and_64bit_exceeding_integers_are_valid(
    client: TestClient,
) -> None:
    huge_balance = 10**22  # Exceeds 64-bit signed integer
    start = make_session_start("S-huge", balance=huge_balance)
    assert client.post("/decide", json=start).status_code == 200

    transfer = build_valid_event("TRANSFER", session_id="S-huge", seq=2)
    transfer["customer"]["avg_monthly_out"] = 0
    transfer["amount"] = 10**20
    resp = client.post("/decide", json=transfer)
    assert resp.status_code == 200
    assert resp.json()["balance_after"] == huge_balance - 10**20


def test_extra_unlisted_fields_ignored_and_stripped_from_canonical_payload(
    client: TestClient,
) -> None:
    start = make_session_start("S-extra")
    start["unexpected_root_field"] = {"nested": [1, 2, 3]}
    start["config"]["extra_config_flag"] = True
    assert client.post("/decide", json=start).status_code == 200

    card = build_valid_event("CARD_TXN", session_id="S-extra", seq=2)
    clean_event = validate_event_dict(copy.deepcopy(card))

    card["geo"] = "InjectedUnlistedGeo"
    card["customer"]["vip_tier"] = "PLATINUM"
    card["merchant"]["mcc"] = "5411"
    extra_event = validate_event_dict(card)

    assert "geo" not in extra_event.canonical_dict()
    assert extra_event.canonical_fingerprint() == clean_event.canonical_fingerprint()

    resp = client.post("/decide", json=card)
    assert resp.status_code == 200


def test_unknown_session_and_unknown_account_validation(client: TestClient) -> None:
    # 1. Event before SESSION_START -> 400 UNKNOWN_SESSION
    orphan_login = build_valid_event("LOGIN", session_id="S-missing", seq=2)
    r_orphan = client.post("/decide", json=orphan_login)
    assert r_orphan.status_code == 400
    assert r_orphan.json() == {"error": "UNKNOWN_SESSION"}

    # Start session with A-113 and A-200
    assert client.post("/decide", json=make_session_start("S-acc")).status_code == 200

    # 2. Money event with unknown source account_id -> 400 UNKNOWN_ACCOUNT
    for money_type in [
        "SALARY_CREDIT",
        "REMITTANCE_IN",
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
    ]:
        bad_acc = build_valid_event(money_type, session_id="S-acc", seq=2)
        bad_acc["account_id"] = "A-999"
        r_acc = client.post("/decide", json=bad_acc)
        assert r_acc.status_code == 400
        assert r_acc.json() == {"error": "UNKNOWN_ACCOUNT"}

    # 3. INTERNAL transfer with unknown counterparty.account_id -> 400 UNKNOWN_ACCOUNT
    bad_internal = build_valid_event("TRANSFER", session_id="S-acc", seq=2)
    bad_internal["rail"] = "INTERNAL"
    bad_internal["counterparty"]["account_id"] = "X-771"
    r_int_bad = client.post("/decide", json=bad_internal)
    assert r_int_bad.status_code == 400
    assert r_int_bad.json() == {"error": "UNKNOWN_ACCOUNT"}

    # 4. INTERNAL transfer to known A-200 -> 200 valid
    good_internal = build_valid_event("TRANSFER", session_id="S-acc", seq=2)
    good_internal["rail"] = "INTERNAL"
    good_internal["counterparty"]["account_id"] = "A-200"
    assert client.post("/decide", json=good_internal).status_code == 200

    # 5. External rail (NPSB) transfer to X-771 -> 200 valid
    good_external = build_valid_event("TRANSFER", session_id="S-acc", seq=3)
    good_external["rail"] = "NPSB"
    good_external["counterparty"]["account_id"] = "X-771"
    assert client.post("/decide", json=good_external).status_code == 200
