"""Phase 6 (REQ-P6-01): Full Night 0 (P-03 / S-014) wave-accurate integration test suite."""

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import httpx

from app.domain.ledger_models import HoldStatus
from app.domain.sequencer import ManualMonotonicClock
from app.main import create_app
from app.rules.models import CompiledRuleset
from app.schemas.events import AnyEvent
from app.storage.base import SessionState
from app.storage.memory import InMemorySessionStore

NIGHT_0_PATH = Path(__file__).resolve().parents[1] / "Problem Set" / "Night_Watch_Night_0.json"


def load_night_0_fixture() -> dict[str, Any]:
    return json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))


def assert_matches_official_delivery(
    actual_status: int,
    actual_body: dict[str, Any],
    expected_delivery: dict[str, Any],
) -> None:
    """Compare HTTP status and every graded JSON field against Night_Watch_Night_0.json."""
    assert actual_status == expected_delivery["status"]
    exp_body: dict[str, Any] = expected_delivery["body"]

    if exp_body["decision"] == "ACK":
        # Problem Statement §8.2: exact 4-key canonical ACK object
        assert actual_body == exp_body
        assert set(actual_body.keys()) == {"decision", "reason_codes", "matched_rules", "actions"}
    else:
        # Money-out response reaching Step 4 (Problem Statement §8.1, §8.2)
        for graded_key in (
            "decision",
            "reason_codes",
            "matched_rules",
            "actions",
            "balance_after",
            "facts",
        ):
            assert actual_body[graded_key] == exp_body[graded_key], f"Mismatch on {graded_key}"
            if graded_key == "facts":
                assert set(actual_body["facts"].keys()) == set(exp_body["facts"].keys())
                for fk, fv in exp_body["facts"].items():
                    assert type(actual_body["facts"][fk]) is type(fv)

        # Problem Statement §8.2: explanation is a required non-empty string (not scored)
        assert isinstance(actual_body.get("explanation"), str)
        assert len(actual_body["explanation"].strip()) > 0


def test_night0_wave_accurate_full_lifecycle_state_facts_ledger_and_idempotency() -> None:
    """
    Reproduces Night 0 (P-03, session S-014) using the exact wave specification in
    Night_Watch_Night_0.json (`waves: [{"kind": "ooo", "order": [4, 3]}]`) and deterministic
    synchronization, verifying:
    1. Exact HTTP status codes and response JSON for all 7 deliveries.
    2. Exact arrival order [1, 2, 4, 3, 5, 6, 7] vs processing order [1, 2, 3, 4, 5, 6, 7].
    3. Sequencer buffering of seq=4 behind missing slot 3 with 1500ms deadline.
    4. Ruleset R-1 activation at seq=1 and atomic replacement by R-2 at seq=5.
    5. Exact historical facts on seq=6 (retroactively counting seq=2 & OOO seq=3).
    6. Exact ledger balances, open hold reservation, hourly hold capacity, and non-frozen state.
    7. Idempotent duplicate replay across all 7 sequences (even with extra §7.2 fields) and
       409 PAYLOAD_MISMATCH on mutated payloads without state mutation.
    8. Final session state and Problem Statement §11.1 Taka-saved alignment (-22500.0).
    """
    fixture = load_night_0_fixture()
    assert fixture["night"] == "P-03"
    assert fixture["waves"] == [{"kind": "ooo", "order": [4, 3]}]

    deliveries: list[dict[str, Any]] = fixture["deliveries"]
    by_seq: dict[int, dict[str, Any]] = {d["event"]["seq"]: d for d in deliveries}
    assert sorted(by_seq.keys()) == [1, 2, 3, 4, 5, 6, 7]

    clock = ManualMonotonicClock(initial=100.0)
    store = InMemorySessionStore()
    executed_order: list[tuple[int, str]] = []

    def _record_exec(_session: SessionState, ev: AnyEvent) -> None:
        executed_order.append((ev.seq, ev.type.value))

    application = create_app(
        session_store=store,
        clock=clock,
        before_execute_hook=_record_exec,
    )

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # --- Delivery 1 (seq=1, SESSION_START, wave="seq", sent alone & awaited per §6) ---
            d1 = by_seq[1]
            r1 = await ac.post("/decide", json=d1["event"])
            assert_matches_official_delivery(r1.status_code, r1.json(), d1)

            session = await store.get_session("S-014")
            assert session is not None
            assert session.is_initialized is True
            assert session.ended is False
            assert session.next_expected_seq == 2
            assert isinstance(session.compiled_ruleset, CompiledRuleset)
            assert session.compiled_ruleset.version == "R-1"
            assert [r.id for r in session.compiled_ruleset.sorted_enabled_rules] == ["R-ATO-02"]
            assert session.ledger.get_available_balance("A-113") == 80_000
            assert session.ledger.get_posted_balance("A-113") == 80_000
            assert session.ledger.get_reserved_amount("A-113") == 0

            # --- Delivery 2 (seq=2, LOGIN, wave="seq") ---
            d2 = by_seq[2]
            r2 = await ac.post("/decide", json=d2["event"])
            assert_matches_official_delivery(r2.status_code, r2.json(), d2)
            assert session.next_expected_seq == 3
            assert [e.seq for e in session.history] == [2]

            # --- Wave block 0 (kind="ooo", order=[4, 3]) ---
            ooo_order = fixture["waves"][0]["order"]
            assert ooo_order == [4, 3]

            # Dispatch seq=4 (SIM_SWAP) first while next_expected_seq == 3
            task4 = asyncio.create_task(ac.post("/decide", json=by_seq[4]["event"]))
            while 4 not in session.sequencer.buffered_seqs:
                await asyncio.sleep(0)

            # Verify seq=4 is buffered, not yet executed, and slot 3 has a 1500ms deadline
            assert not task4.done()
            assert session.sequencer.buffered_seqs == [4]
            assert session.sequencer.missing_deadlines == {3: 101.5}
            assert [s for s, _ in executed_order] == [1, 2]
            assert [e.seq for e in session.history] == [2]

            # Advance virtual clock by 60ms (within <=100ms wave stagger per §6.2), then send seq=3
            clock.advance(0.060)
            assert not task4.done()

            r3 = await ac.post("/decide", json=by_seq[3]["event"])
            r4 = await task4

            assert_matches_official_delivery(r3.status_code, r3.json(), by_seq[3])
            assert_matches_official_delivery(r4.status_code, r4.json(), by_seq[4])
            assert session.sequencer.buffered_seqs == []
            assert session.sequencer.missing_deadlines == {}
            assert session.next_expected_seq == 5
            assert [s for s, _ in executed_order] == [1, 2, 3, 4]
            assert [e.seq for e in session.history] == [2, 3, 4]

            # --- Delivery 5 (seq=5, RULES_UPDATE -> R-2) ---
            r5 = await ac.post("/decide", json=by_seq[5]["event"])
            assert_matches_official_delivery(r5.status_code, r5.json(), by_seq[5])
            assert isinstance(session.compiled_ruleset, CompiledRuleset)
            assert session.compiled_ruleset.version == "R-2"
            assert [r.id for r in session.compiled_ruleset.sorted_enabled_rules] == [
                "R-ATO-02",
                "R-ATO-03",
            ]
            assert set(session.compiled_ruleset.enabled_gradable_facts) == {
                "f.mins_since_sim_swap",
                "counterparty.is_new",
                "f.out_count_10m",
                "f.failed_logins_45m",
            }
            # RULES_UPDATE must not enter transaction/telemetry history
            assert [e.seq for e in session.history] == [2, 3, 4]

            # --- Delivery 6 (seq=6, TRANSFER -> HOLD by R-ATO-03) ---
            r6 = await ac.post("/decide", json=by_seq[6]["event"])
            assert_matches_official_delivery(r6.status_code, r6.json(), by_seq[6])

            # Verify ledger invariants after seq=6 HOLD of 15,000 Taka
            assert session.ledger.get_opening_balance("A-113") if hasattr(
                session.ledger, "get_opening_balance"
            ) else session.accounts["A-113"].opening_balance == 80_000
            assert session.ledger.get_posted_balance("A-113") == 80_000
            assert session.ledger.get_reserved_amount("A-113") == 15_000
            assert session.ledger.get_available_balance("A-113") == 65_000
            assert session.ledger.is_frozen("A-113") is False
            assert session.ledger.get_hourly_holds_used("2026-12-10T23") == 1
            assert 6 in session.ledger.held_transactions
            assert session.ledger.held_transactions[6].status == HoldStatus.OPEN

            # Verify Night 0 Taka-saved reference formula (Problem Statement §11.1):
            # 15,000 Taka legitimate transfer held (no FRAUD verdict in Night 0) -> 0 - 1.5 * 15000 == -22500.0
            held_legit_taka = session.ledger.held_transactions[6].amount
            computed_saved = 0.0 - 1.5 * held_legit_taka
            assert computed_saved == fixture["saved_reference"] == fixture["saved_if_answered"] == -22500.0

            # --- Delivery 7 (seq=7, SESSION_END) ---
            r7 = await ac.post("/decide", json=by_seq[7]["event"])
            assert_matches_official_delivery(r7.status_code, r7.json(), by_seq[7])

            # Verify final session state
            assert session.ended is True
            assert session.next_expected_seq == 8
            assert [s for s, _ in executed_order] == [1, 2, 3, 4, 5, 6, 7]
            assert [e.seq for e in session.history] == [2, 3, 4, 6]
            session.ledger.verify_all_invariants()

            # --- Idempotent Duplicate Replay & Conflict Checks Across All 7 Deliveries ---
            exec_count_before_replays = len(executed_order)
            for seq in (1, 2, 3, 4, 5, 6, 7):
                dup_payload = copy.deepcopy(by_seq[seq]["event"])
                # Problem Statement §7.2: unlisted extra fields are ignored
                dup_payload["extra_network_trace_id"] = f"retry-{seq}"
                r_dup = await ac.post("/decide", json=dup_payload)
                assert_matches_official_delivery(r_dup.status_code, r_dup.json(), by_seq[seq])

            # Mutated payload for already-processed seq=6 returns 409 PAYLOAD_MISMATCH
            mutated_6 = copy.deepcopy(by_seq[6]["event"])
            mutated_6["amount"] = 15_001
            r_mismatch = await ac.post("/decide", json=mutated_6)
            assert r_mismatch.status_code == 409
            assert r_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}

            # Zero re-execution, zero duplicate history, zero balance/capacity drift!
            assert len(executed_order) == exec_count_before_replays
            assert [e.seq for e in session.history] == [2, 3, 4, 6]
            assert session.ledger.get_available_balance("A-113") == 65_000
            assert session.ledger.get_reserved_amount("A-113") == 15_000
            assert session.ledger.get_hourly_holds_used("2026-12-10T23") == 1
            session.ledger.verify_all_invariants()

    asyncio.run(_run())


def test_night0_dropped_seq3_gap_timeout_and_analyst_verdict_continuations() -> None:
    """
    Tests two specification-mandated continuations derived directly from Night 0 (S-014):
    Branch A (Dropped seq=3): If seq=3 (2nd failed login) is lost on the network, seq=4 waits
      exactly 1500ms, gives up slot 3, late seq=3 at +4000ms receives 409 STALE_SEQ, and seq=6
      sees f.failed_logins_45m == 1 (instead of 2), so neither R-ATO-02 nor R-ATO-03 matches ->
      default APPROVE (balance_after = 65000 posted debit, 0 reserved).
    Branch B (Analyst Verdict on Night 0's seq=6 HOLD): Following Night 0's seq=6 HOLD (15,000)
      with an ANALYST_VERDICT(ref_seq=6, verdict="FRAUD") releases the 15,000 reservation back
      to available_balance=80,000 (without restoring hourly hold capacity) and tags X-771 as
      counterparty.confirmed_fraud=True.
    """
    fixture = load_night_0_fixture()
    by_seq = {d["event"]["seq"]: d for d in fixture["deliveries"]}

    # --- Branch A: seq=3 dropped -> 1500ms gap expiration -> late seq=3 gets 409 STALE_SEQ ---
    clock_a = ManualMonotonicClock(initial=0.0)
    store_a = InMemorySessionStore()
    app_a = create_app(session_store=store_a, clock=clock_a)

    async def _run_branch_a() -> None:
        transport = httpx.ASGITransport(app=app_a)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            await ac.post("/decide", json=by_seq[1]["event"])
            await ac.post("/decide", json=by_seq[2]["event"])

            session = await store_a.get_session("S-014")
            assert session is not None

            task4 = asyncio.create_task(ac.post("/decide", json=by_seq[4]["event"]))
            while 4 not in session.sequencer.buffered_seqs:
                await asyncio.sleep(0)

            # At 1499ms slot 3 has NOT expired yet
            clock_a.advance(1.499)
            await asyncio.sleep(0)
            assert not task4.done()

            # At 1500ms exact, slot 3 expires and seq=4 processes
            clock_a.advance(0.001)
            r4 = await task4
            assert r4.status_code == 200

            # Late copy of seq=3 arriving >= 4s later (§6.2) gets 409 STALE_SEQ
            clock_a.advance(4.0)
            r3_late = await ac.post("/decide", json=by_seq[3]["event"])
            assert r3_late.status_code == 409
            assert r3_late.json() == {"error": "STALE_SEQ"}

            await ac.post("/decide", json=by_seq[5]["event"])
            r6 = await ac.post("/decide", json=by_seq[6]["event"])
            body6 = r6.json()
            assert body6["facts"] == {
                "f.mins_since_sim_swap": 15,
                "counterparty.is_new": True,
                "f.out_count_10m": 0,
                "f.failed_logins_45m": 1,  # Only seq=2 counted; dropped seq=3 excluded!
            }
            assert body6["decision"] == "APPROVE"
            assert body6["matched_rules"] == []
            assert body6["reason_codes"] == ["NONE"]
            assert body6["balance_after"] == 65_000
            assert session.ledger.get_reserved_amount("A-113") == 0

    asyncio.run(_run_branch_a())

    # --- Branch B: Night 0 seq=1..6 followed by FRAUD verdict on ref_seq=6 ---
    store_b = InMemorySessionStore()
    app_b = create_app(session_store=store_b)

    async def _run_branch_b() -> None:
        transport = httpx.ASGITransport(app=app_b)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            for seq in (1, 2, 3, 4, 5, 6):
                resp = await ac.post("/decide", json=by_seq[seq]["event"])
                assert resp.status_code == 200

            verdict_ev = {
                "session_id": "S-014",
                "seq": 7,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T23:25:00+06:00",
                "received_at": "2026-12-10T23:25:00+06:00",
                "ref_seq": 6,
                "verdict": "FRAUD",
            }
            rv = await ac.post("/decide", json=verdict_ev)
            assert rv.status_code == 200
            assert rv.json() == {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            }

            session = await store_b.get_session("S-014")
            assert session is not None
            assert session.ledger.get_available_balance("A-113") == 80_000
            assert session.ledger.get_reserved_amount("A-113") == 0
            assert session.ledger.held_transactions[6].status == HoldStatus.RELEASED
            # Problem Statement §10.3: resolved holds NEVER restore hourly hold capacity
            assert session.ledger.get_hourly_holds_used("2026-12-10T23") == 1
            # Problem Statement §10.4: FRAUD verdict on TRANSFER marks X-771 confirmed_fraud
            assert session.ledger.is_confirmed_fraud_counterparty("X-771") is True
            session.ledger.verify_all_invariants()

    asyncio.run(_run_branch_b())
