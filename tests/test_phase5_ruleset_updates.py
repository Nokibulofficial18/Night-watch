"""Phase 5 dynamic RULES_UPDATE, SESSION_START compilation, OOO ordering, and live Night 0 HTTP tests."""

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx

from app.main import create_app
from app.storage.memory import InMemorySessionStore
from tests.conftest import build_valid_event, make_session_start


# ---------------------------------------------------------------------------
# 1. Complete Unmocked Night 0 Replay (Night_Watch_Night_0.json)
# ---------------------------------------------------------------------------


def test_full_night_0_json_end_to_end_with_real_deterministic_compiler_and_evaluator() -> None:
    """
    Replays all 7 deliveries of Problem Set/Night_Watch_Night_0.json in their exact wave order
    [1, 2, 4, 3, 5, 6, 7] against create_app() with zero mocks, verifying exact status codes
    and every graded response field (decision, reason_codes, matched_rules, actions, balance_after, facts).
    """
    night0_path = Path(__file__).resolve().parents[1] / "Problem Set" / "Night_Watch_Night_0.json"
    night0 = json.loads(night0_path.read_text(encoding="utf-8"))
    by_seq: dict[int, dict[str, Any]] = {d["event"]["seq"]: d for d in night0["deliveries"]}

    application = create_app()

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # Wave 1: seq=1 SESSION_START, seq=2 LOGIN
            for seq in (1, 2):
                resp = await ac.post("/decide", json=by_seq[seq]["event"])
                assert resp.status_code == by_seq[seq]["status"]
                assert resp.json() == by_seq[seq]["body"]

            # Wave 2: OOO [4, 3]
            task4 = asyncio.create_task(ac.post("/decide", json=by_seq[4]["event"]))
            await asyncio.sleep(0.02)
            assert not task4.done()

            resp3 = await ac.post("/decide", json=by_seq[3]["event"])
            resp4 = await task4
            assert resp3.status_code == by_seq[3]["status"]
            assert resp3.json() == by_seq[3]["body"]
            assert resp4.status_code == by_seq[4]["status"]
            assert resp4.json() == by_seq[4]["body"]

            # Wave 3: seq=5 RULES_UPDATE, seq=6 TRANSFER, seq=7 SESSION_END
            resp5 = await ac.post("/decide", json=by_seq[5]["event"])
            assert resp5.status_code == by_seq[5]["status"]
            assert resp5.json() == by_seq[5]["body"]

            resp6 = await ac.post("/decide", json=by_seq[6]["event"])
            assert resp6.status_code == by_seq[6]["status"]
            body6 = resp6.json()
            exp6 = by_seq[6]["body"]
            assert body6["decision"] == exp6["decision"]
            assert body6["reason_codes"] == exp6["reason_codes"]
            assert body6["matched_rules"] == exp6["matched_rules"]
            assert body6["actions"] == exp6["actions"]
            assert body6["balance_after"] == exp6["balance_after"]
            assert body6["facts"] == exp6["facts"]
            assert isinstance(body6["explanation"], str) and body6["explanation"]

            resp7 = await ac.post("/decide", json=by_seq[7]["event"])
            assert resp7.status_code == by_seq[7]["status"]
            assert resp7.json() == by_seq[7]["body"]

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. SESSION_START Compilation Failure (422) vs Schema Failure (400)
# ---------------------------------------------------------------------------


def test_session_start_422_compilation_failure_contract_and_fallback_default() -> None:
    store = InMemorySessionStore()
    client = TestClient(create_app(session_store=store))

    # 1. Schema-invalid 400 SESSION_START leaves NO partial session behind
    bad_400 = make_session_start("S-400-CLEAN")
    del bad_400["config"]["hold_capacity_per_hour"]
    r_400 = client.post("/decide", json=bad_400)
    assert r_400.status_code == 400
    assert r_400.json() == {"error": "MISSING_FIELD"}
    assert asyncio.run(store.get_session("S-400-CLEAN")) is None

    # 2. Schema-valid SESSION_START with invalid rule grammar -> 422 COMPILATION_FAILED (Rule Language §1.8)
    bad_422 = make_session_start("S-422-INIT", balance=60_000)
    bad_422["config"]["rules"] = {
        "version": "R-BAD-INIT",
        "default": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION"},
        "rules": [
            {
                "id": "R-BROKEN",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is over 50000 Taka, block it as an account takeover.",
            }
        ],
    }
    r1 = client.post("/decide", json=bad_422)
    assert r1.status_code == 422
    assert r1.json() == {"error": "COMPILATION_FAILED"}

    # Duplicate of seq=1 gets the exact same 422
    r1_dup = client.post("/decide", json=bad_422)
    assert r1_dup.status_code == 422
    assert r1_dup.json() == {"error": "COMPILATION_FAILED"}

    # Conflicting payload at seq=1 gets 409 PAYLOAD_MISMATCH (proving seq=1 took its turn!)
    conflict_1 = make_session_start("S-422-INIT", balance=99_999)
    assert client.post("/decide", json=conflict_1).status_code == 409

    # Rule Language §1.8: "After a failed SESSION_START the night exists with its config and
    # accounts but no rules: every event that reaches the rule engine gets the ruleset's default."
    tr2 = build_valid_event("TRANSFER", session_id="S-422-INIT", seq=2)
    tr2["amount"] = 10_000
    r2 = client.post("/decide", json=tr2)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["decision"] == "HOLD"
    assert body2["reason_codes"] == ["DORMANT_REACTIVATION"]
    assert body2["matched_rules"] == []
    assert body2["facts"] == {}
    assert body2["balance_after"] == 50_000


# ---------------------------------------------------------------------------
# 3. Dynamic RULES_UPDATE Success, Atomicity on 422 Failure & Replay
# ---------------------------------------------------------------------------


def test_dynamic_rules_update_success_and_atomic_preservation_on_422_failure() -> None:
    client = TestClient(create_app())

    start = make_session_start("S-UPD", balance=100_000)
    start["config"]["rules"] = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-INIT-HOLD",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 30000 Taka, hold it for the analysts as an account takeover, and keep checking the rest.",
            }
        ],
    }
    assert client.post("/decide", json=start).status_code == 200

    # seq=2: failed LOGIN recorded in history before any rule reads failed logins
    assert client.post("/decide", json=build_valid_event("LOGIN", session_id="S-UPD", seq=2, ts="2026-12-10T22:40:00+06:00")).status_code == 200

    # seq=3: 35,000 TRANSFER -> held by R-INIT-HOLD (balance_after = 65,000)
    tr3 = build_valid_event("TRANSFER", session_id="S-UPD", seq=3, ts="2026-12-10T22:42:00+06:00")
    tr3["amount"] = 35_000
    r3 = client.post("/decide", json=tr3)
    assert r3.status_code == 200
    assert r3.json()["decision"] == "HOLD"
    assert r3.json()["matched_rules"] == ["R-INIT-HOLD"]
    assert r3.json()["balance_after"] == 65_000

    # seq=4: RULES_UPDATE where Rule 1 is valid, Rule 2 is INVALID -> atomic 422 failure!
    bad_upd = build_valid_event("RULES_UPDATE", session_id="S-UPD", seq=4, ts="2026-12-10T22:45:00+06:00")
    bad_upd["rules"] = {
        "version": "R-2-BROKEN",
        "default": {"decision": "DECLINE", "reason": "MULE_ACTIVITY"},
        "rules": [
            {
                "id": "R-VALID-PART",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is at least 1 Taka, decline it as mule activity, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-INVALID-PART",
                "priority": 2,
                "enabled": True,
                "text": "If event.amount >= 100, block it!",
            },
        ],
    }
    r4 = client.post("/decide", json=bad_upd)
    assert r4.status_code == 422
    assert r4.json() == {"error": "COMPILATION_FAILED"}
    # Idempotent replay of seq=4 returns 422
    assert client.post("/decide", json=bad_upd).status_code == 422

    # seq=5: 10,000 TRANSFER -> proves R-1 stayed in force (NOT R-2-BROKEN's R-VALID-PART or default DECLINE!)
    tr5 = build_valid_event("TRANSFER", session_id="S-UPD", seq=5, ts="2026-12-10T22:46:00+06:00")
    tr5["amount"] = 10_000
    r5 = client.post("/decide", json=tr5)
    assert r5.status_code == 200
    assert r5.json()["decision"] == "APPROVE"
    assert r5.json()["matched_rules"] == []
    assert r5.json()["balance_after"] == 55_000

    # seq=6: Valid RULES_UPDATE activating R-3 reading retroactive f.failed_logins_30m (seeing seq=2!)
    good_upd = build_valid_event("RULES_UPDATE", session_id="S-UPD", seq=6, ts="2026-12-10T22:50:00+06:00")
    good_upd["rules"] = {
        "version": "R-3-LIVE",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-RETRO-LOGIN",
                "priority": 10,
                "enabled": True,
                "text": "If the customer has failed to log in 1 or more times in the 30 minutes before this event, decline it as an account takeover, and don't check any further rules.",
            }
        ],
    }
    assert client.post("/decide", json=good_upd).status_code == 200

    # seq=7: 5,000 TRANSFER at 22:55 -> declined by R-RETRO-LOGIN (f.failed_logins_30m == 1 from seq=2!)
    tr7 = build_valid_event("TRANSFER", session_id="S-UPD", seq=7, ts="2026-12-10T22:55:00+06:00")
    tr7["amount"] = 5_000
    r7 = client.post("/decide", json=tr7)
    assert r7.status_code == 200
    assert r7.json()["decision"] == "DECLINE"
    assert r7.json()["matched_rules"] == ["R-RETRO-LOGIN"]
    assert r7.json()["facts"] == {"f.failed_logins_30m": 1}
    assert r7.json()["balance_after"] == 55_000

    # Replaying earlier seq=3 & seq=5 after R-3-LIVE STILL replays their original stored responses!
    assert client.post("/decide", json=tr3).json() == r3.json()
    assert client.post("/decide", json=tr5).json() == r5.json()


# ---------------------------------------------------------------------------
# 4. Out-of-Order Buffering Across RULES_UPDATE & Multi-Session Isolation
# ---------------------------------------------------------------------------


def test_ooo_buffered_transaction_uses_updated_ruleset_and_concurrent_sessions_stay_isolated() -> None:
    application = create_app()

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # Start two concurrent sessions with completely different live rulesets
            s_allow = make_session_start("S-CONC-ALLOW", balance=50_000)
            s_allow["config"]["rules"] = {
                "version": "R-ALLOW",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            }

            s_freeze = make_session_start("S-CONC-FREEZE", balance=50_000)
            s_freeze["config"]["rules"] = {
                "version": "R-APPROVE-FIRST",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            }

            await asyncio.gather(
                ac.post("/decide", json=s_allow),
                ac.post("/decide", json=s_freeze),
            )

            # On S-CONC-FREEZE: send seq=3 TRANSFER (amount 12,000) BEFORE seq=2 RULES_UPDATE!
            ev3_tr = build_valid_event("TRANSFER", session_id="S-CONC-FREEZE", seq=3, ts="2026-12-10T22:45:00+06:00")
            ev3_tr["amount"] = 12_000
            task3 = asyncio.create_task(ac.post("/decide", json=ev3_tr))
            await asyncio.sleep(0.02)
            assert not task3.done()

            # While S-CONC-FREEZE is waiting on seq=2, S-CONC-ALLOW processes normally with APPROVE
            ev2_allow = build_valid_event("TRANSFER", session_id="S-CONC-ALLOW", seq=2, ts="2026-12-10T22:45:00+06:00")
            ev2_allow["amount"] = 12_000
            r_allow = await ac.post("/decide", json=ev2_allow)
            assert r_allow.json()["decision"] == "APPROVE"
            assert r_allow.json()["balance_after"] == 38_000

            # Deliver seq=2 RULES_UPDATE on S-CONC-FREEZE installing a DECLINE + FREEZE rule
            ev2_upd = build_valid_event("RULES_UPDATE", session_id="S-CONC-FREEZE", seq=2, ts="2026-12-10T22:44:00+06:00")
            ev2_upd["rules"] = {
                "version": "R-FREEZE-NOW",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-FRZ-10K",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is at least 10000 Taka, decline it as an account takeover, freeze the account, and don't check any further rules.",
                    }
                ],
            }
            r_upd = await ac.post("/decide", json=ev2_upd)
            assert r_upd.status_code == 200

            # Buffered seq=3 must evaluate under seq=2's newly installed R-FREEZE-NOW ruleset!
            r3 = await task3
            assert r3.status_code == 200
            assert r3.json()["decision"] == "DECLINE"
            assert r3.json()["matched_rules"] == ["R-FRZ-10K"]
            assert r3.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]
            assert r3.json()["balance_after"] == 50_000

            # Meanwhile S-CONC-ALLOW's A-113 is still completely unfrozen and independent!
            ev3_allow = build_valid_event("TRANSFER", session_id="S-CONC-ALLOW", seq=3, ts="2026-12-10T22:46:00+06:00")
            ev3_allow["amount"] = 8_000
            r3_allow = await ac.post("/decide", json=ev3_allow)
            assert r3_allow.json()["decision"] == "APPROVE"
            assert r3_allow.json()["balance_after"] == 30_000

    asyncio.run(_run())
