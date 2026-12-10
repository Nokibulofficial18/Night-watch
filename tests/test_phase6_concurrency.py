"""Phase 6 (REQ-P6-03): Deterministic 30-request rush-hour concurrency test suite."""

import asyncio
import random
from typing import Any

import httpx

from app.domain.sequencer import ManualMonotonicClock
from app.main import create_app
from app.schemas.events import AnyEvent
from app.storage.base import SessionState
from app.storage.memory import InMemorySessionStore
from tests.conftest import build_valid_event, make_session_start


def _ts_for_seq(seq: int) -> str:
    """Deterministic strictly increasing Dhaka timestamp for seq >= 1."""
    total_sec = seq * 10
    mm = (total_sec // 60) % 60
    ss = total_sec % 60
    hh = 22 + (total_sec // 3600)
    return f"2026-12-10T{hh:02d}:{mm:02d}:{ss:02d}+06:00"


# ---------------------------------------------------------------------------
# 1. 30 Sequentially Numbered Events Submitted Simultaneously to One Session
# ---------------------------------------------------------------------------


def test_concurrency_01_thirty_simultaneous_sequential_events_preserve_exact_order() -> None:
    store = InMemorySessionStore()
    executed_seqs: list[int] = []

    def _hook(_session: SessionState, ev: AnyEvent) -> None:
        executed_seqs.append(ev.seq)

    application = create_app(session_store=store, before_execute_hook=_hook)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            start = make_session_start("S-RUSH-30", balance=300_000)
            start["config"]["rules"] = {
                "version": "R-COUNT",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-PROBE-CNT",
                        "priority": 10,
                        "enabled": True,
                        "text": (
                            "If the number of earlier outgoing payments (transfers, MFS cash-outs, "
                            "card payments or bill payments) of the same account in the 60 minutes "
                            "before this event is at least 999, hold it as mule activity, and keep "
                            "checking the rest."
                        ),
                    }
                ],
            }
            assert (await ac.post("/decide", json=start)).status_code == 200

            start_gate = asyncio.Event()

            async def _fire(seq: int) -> tuple[int, httpx.Response]:
                ts = _ts_for_seq(seq)
                ev = build_valid_event("BILL_PAY", session_id="S-RUSH-30", seq=seq, ts=ts, received_at=ts)
                ev["amount"] = 1_000
                await start_gate.wait()
                resp = await ac.post("/decide", json=ev)
                return seq, resp

            tasks = [asyncio.create_task(_fire(s)) for s in range(2, 32)]
            await asyncio.sleep(0)
            start_gate.set()
            results = dict(await asyncio.gather(*tasks))

            assert executed_seqs == list(range(1, 32))
            for idx, s in enumerate(range(2, 32)):
                assert results[s].status_code == 200
                body = results[s].json()
                assert body["decision"] == "APPROVE"
                assert body["facts"] == {"f.out_cnt_60m": idx}
                assert body["balance_after"] == 300_000 - ((idx + 1) * 1_000)

            session = await store.get_session("S-RUSH-30")
            assert session is not None
            assert len(session.history) == 30
            assert session.ledger.get_available_balance("A-113") == 270_000
            session.ledger.verify_all_invariants()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. 30 Simultaneous Identical Requests for the Same Sequence Coalesce Once
# ---------------------------------------------------------------------------


def test_concurrency_02_thirty_identical_duplicates_coalesce_to_single_execution() -> None:
    store = InMemorySessionStore()
    seq2_entered = asyncio.Event()
    release_seq2 = asyncio.Event()
    seq2_exec_count = 0

    async def _hook(_session: SessionState, ev: AnyEvent) -> None:
        nonlocal seq2_exec_count
        if ev.seq == 2:
            seq2_exec_count += 1
            seq2_entered.set()
            await release_seq2.wait()

    application = create_app(session_store=store, before_execute_hook=_hook)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            assert (await ac.post("/decide", json=make_session_start("S-DUP-30", balance=80_000))).status_code == 200

            payload = build_valid_event("TRANSFER", session_id="S-DUP-30", seq=2)
            payload["amount"] = 10_000

            tasks = [asyncio.create_task(ac.post("/decide", json=payload)) for _ in range(30)]
            await seq2_entered.wait()
            # Let all 29 sibling requests register on the in-flight entry before releasing execution
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            release_seq2.set()

            responses = await asyncio.gather(*tasks)
            assert seq2_exec_count == 1
            first_json = responses[0].json()
            assert first_json["decision"] == "APPROVE"
            assert first_json["balance_after"] == 70_000
            for resp in responses:
                assert resp.status_code == 200
                assert resp.json() == first_json

            session = await store.get_session("S-DUP-30")
            assert session is not None
            assert len(session.history) == 1
            assert session.ledger.get_available_balance("A-113") == 70_000
            session.ledger.verify_all_invariants()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. 30 Simultaneous Conflicting Requests for the Same Sequence
# ---------------------------------------------------------------------------


def test_concurrency_03_thirty_conflicting_requests_for_same_seq_deterministic_winner() -> None:
    store = InMemorySessionStore()
    seq2_executions: list[int] = []

    def _hook(_session: SessionState, ev: AnyEvent) -> None:
        if ev.seq == 2:
            seq2_executions.append(getattr(ev, "amount"))

    application = create_app(session_store=store, before_execute_hook=_hook)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            assert (await ac.post("/decide", json=make_session_start("S-CONF-30", balance=80_000))).status_code == 200

            # 3 conflicting payload groups of 10 identical requests each = 30 requests for seq=2
            amounts = ([10_000] * 10) + ([20_000] * 10) + ([30_000] * 10)
            rng = random.Random(42)
            rng.shuffle(amounts)

            gate = asyncio.Event()

            async def _send(amt: int) -> tuple[int, httpx.Response]:
                ev = build_valid_event("TRANSFER", session_id="S-CONF-30", seq=2)
                ev["amount"] = amt
                await gate.wait()
                resp = await ac.post("/decide", json=ev)
                return amt, resp

            tasks = [asyncio.create_task(_send(a)) for a in amounts]
            await asyncio.sleep(0)
            gate.set()
            results = await asyncio.gather(*tasks)

            # Exactly ONE execution occurred; its 10 identical copies got 200, and all 20 conflicting got 409!
            assert len(seq2_executions) == 1
            winning_amount = seq2_executions[0]
            ok_count = 0
            conflict_count = 0

            for amt, resp in results:
                if amt == winning_amount:
                    assert resp.status_code == 200
                    assert resp.json()["balance_after"] == 80_000 - winning_amount
                    ok_count += 1
                else:
                    assert resp.status_code == 409
                    assert resp.json() == {"error": "PAYLOAD_MISMATCH"}
                    conflict_count += 1

            assert ok_count == 10
            assert conflict_count == 20
            session = await store.get_session("S-CONF-30")
            assert session is not None
            assert len(session.history) == 1
            assert session.ledger.get_available_balance("A-113") == 80_000 - winning_amount
            session.ledger.verify_all_invariants()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. 30 Mixed Out-of-Order + Duplicate + Gap-Expired Concurrent Requests
# ---------------------------------------------------------------------------


def test_concurrency_04_thirty_mixed_ooo_duplicates_and_dropped_gap_requests() -> None:
    clock = ManualMonotonicClock(initial=0.0)
    store = InMemorySessionStore()
    executed_seqs: list[int] = []

    def _hook(_session: SessionState, ev: AnyEvent) -> None:
        if ev.seq >= 2:
            executed_seqs.append(ev.seq)

    application = create_app(session_store=store, clock=clock, before_execute_hook=_hook)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            assert (await ac.post("/decide", json=make_session_start("S-MIX-30", balance=200_000))).status_code == 200
            session = await store.get_session("S-MIX-30")
            assert session is not None

            # Build 30 concurrent requests:
            # - seq 2..30 EXCEPT seq=10 is dropped (28 unique seqs)
            # - plus 2 duplicate copies of seq=20 (total = 30 concurrent HTTP requests!)
            seq_plan = [s for s in range(2, 31) if s != 10] + [20, 20]
            assert len(seq_plan) == 30
            rng = random.Random(2027)
            rng.shuffle(seq_plan)

            tasks: list[asyncio.Task[tuple[int, httpx.Response]]] = []
            for s in seq_plan:
                ts = _ts_for_seq(s)
                ev = build_valid_event("BILL_PAY", session_id="S-MIX-30", seq=s, ts=ts, received_at=ts)
                ev["amount"] = 1_000

                async def _call(seq_num: int, payload: dict[str, Any]) -> tuple[int, httpx.Response]:
                    return seq_num, await ac.post("/decide", json=payload)

                tasks.append(asyncio.create_task(_call(s, ev)))

            # Wait deterministically until seq 2..9 have processed and slot 10 is waiting on its deadline
            while session.next_expected_seq < 10 or 11 not in session.sequencer.buffered_seqs:
                await asyncio.sleep(0)

            assert executed_seqs == list(range(2, 10))
            assert 10 in session.sequencer.missing_deadlines

            # Advance controlled clock by 1500ms -> slot 10 expires and seq 11..30 drain immediately!
            clock.advance(1.5)
            completed = await asyncio.gather(*tasks)

            expected_executed = [s for s in range(2, 31) if s != 10]
            assert executed_seqs == expected_executed
            assert len(session.history) == 28

            for _, resp in completed:
                assert resp.status_code == 200
                assert resp.json()["decision"] == "APPROVE"

            # Late arrival of dropped seq=10 receives 409 STALE_SEQ
            ts10 = _ts_for_seq(10)
            r_late10 = await ac.post(
                "/decide",
                json=build_valid_event("BILL_PAY", session_id="S-MIX-30", seq=10, ts=ts10, received_at=ts10),
            )
            assert r_late10.status_code == 409
            assert r_late10.json() == {"error": "STALE_SEQ"}
            assert session.ledger.get_available_balance("A-113") == 200_000 - 28_000
            session.ledger.verify_all_invariants()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. 30 Concurrent Requests Across 6 Isolated Sessions Sharing Account IDs
# ---------------------------------------------------------------------------


def test_concurrency_05_thirty_requests_across_six_sessions_with_identical_account_ids() -> None:
    clock = ManualMonotonicClock(initial=0.0)
    store = InMemorySessionStore()
    application = create_app(session_store=store, clock=clock)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            session_ids = [f"S-ISO-{i}" for i in range(1, 7)]
            for idx, sid in enumerate(session_ids, start=1):
                start = make_session_start(sid, balance=50_000)
                if idx == 6:
                    # Session 6 declines and freezes everything >= 1000
                    start["config"]["rules"] = {
                        "version": "R-FRZ",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-FRZ-ALL",
                                "priority": 10,
                                "enabled": True,
                                "text": "If the amount is at least 1000 Taka, decline it as an account takeover, freeze the account, and don't check any further rules.",
                            }
                        ],
                    }
                else:
                    start["config"]["rules"] = {
                        "version": "R-APP",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [],
                    }
                assert (await ac.post("/decide", json=start)).status_code == 200

            # Stall S-ISO-1 on missing seq=2 (sending seq=3..7 = 5 requests), while S-ISO-2..6
            # each process 5 in-order requests (seq=2..6) = 30 total concurrent HTTP requests!
            stalled_tasks: list[asyncio.Task[httpx.Response]] = []
            fast_tasks: list[tuple[str, int, asyncio.Task[httpx.Response]]] = []

            for s in range(3, 8):
                ts = _ts_for_seq(s)
                ev = build_valid_event("BILL_PAY", session_id="S-ISO-1", seq=s, ts=ts, received_at=ts)
                ev["amount"] = 2_000
                stalled_tasks.append(asyncio.create_task(ac.post("/decide", json=ev)))

            for sid in session_ids[1:]:
                for s in range(2, 7):
                    ts = _ts_for_seq(s)
                    ev = build_valid_event("BILL_PAY", session_id=sid, seq=s, ts=ts, received_at=ts)
                    ev["amount"] = 2_000
                    fast_tasks.append((sid, s, asyncio.create_task(ac.post("/decide", json=ev))))

            # All 25 requests across S-ISO-2..6 MUST complete without advancing clock for S-ISO-1!
            for sid, s, t in fast_tasks:
                resp = await t
                assert resp.status_code == 200
                if sid == "S-ISO-6":
                    assert resp.json()["decision"] == "DECLINE"
                    if s == 2:
                        assert resp.json()["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]
                    else:
                        assert resp.json()["reason_codes"] == ["ACCOUNT_FROZEN"]

            # S-ISO-1 is STILL waiting on missing seq=2
            assert all(not t.done() for t in stalled_tasks)

            # Advance clock 1.5s to expire S-ISO-1's gap and finish cleanly
            clock.advance(1.5)
            for t in stalled_tasks:
                assert (await t).status_code == 200

            for sid in ("S-ISO-1", "S-ISO-2", "S-ISO-3", "S-ISO-4", "S-ISO-5"):
                st = await store.get_session(sid)
                assert st is not None
                assert st.ledger.is_frozen("A-113") is False
                assert st.ledger.get_available_balance("A-113") == 40_000
                st.ledger.verify_all_invariants()

            st6 = await store.get_session("S-ISO-6")
            assert st6 is not None
            assert st6.ledger.is_frozen("A-113") is True
            assert st6.ledger.get_available_balance("A-113") == 50_000
            st6.ledger.verify_all_invariants()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. 30 Concurrent Overdraft-Prone Withdrawals + Hold Capacity Exhaustion
# ---------------------------------------------------------------------------


def test_concurrency_06_thirty_same_account_withdrawals_never_overdraft_or_exceed_hold_capacity() -> None:
    store = InMemorySessionStore()
    application = create_app(session_store=store)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # Opening balance 80,000; 30 concurrent withdrawals of 10,000 Taka each; hold_capacity_per_hour = 2.
            # Rule holds when f.out_count_30m >= 5:
            # - seq 2..6 (out_count 0..4): APPROVE (5 * 10,000 = 50,000 debited -> 30,000 available)
            # - seq 7..8 (out_count 5..6): HOLD (2 * 10,000 = 20,000 reserved, 2/2 capacity -> 10,000 available)
            # - seq 9    (out_count 7):    HOLD upgraded at Step 5 -> APPROVE HOLD_CAPACITY_EXCEEDED (10,000 debited -> 0 available)
            # - seq 10..31 (22 txns):      Step 3 DECLINE INSUFFICIENT_FUNDS (balance_after = 0)
            start = make_session_start("S-OVERDRAFT-30", balance=80_000)
            start["config"]["hold_capacity_per_hour"] = 2
            start["config"]["rules"] = {
                "version": "R-VEL",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-VEL-5",
                        "priority": 10,
                        "enabled": True,
                        "text": (
                            "If the number of earlier outgoing payments (transfers, MFS cash-outs, "
                            "card payments or bill payments) of the same account in the 30 minutes "
                            "before this event is at least 5, hold it as an account takeover, and "
                            "keep checking the rest."
                        ),
                    }
                ],
            }
            assert (await ac.post("/decide", json=start)).status_code == 200

            seqs = list(range(2, 32))
            rng = random.Random(99)
            rng.shuffle(seqs)

            tasks: dict[int, asyncio.Task[httpx.Response]] = {}
            for s in seqs:
                ts = f"2026-12-10T22:{30 + (s // 3):02d}:{(s * 7) % 60:02d}+06:00"
                # Ensure strictly monotonic ts per seq while staying inside Dhaka hour 22!
                ts = f"2026-12-10T22:{30 + ((s - 2) // 2):02d}:{((s - 2) % 2) * 30:02d}+06:00"
                ev = build_valid_event("TRANSFER", session_id="S-OVERDRAFT-30", seq=s, ts=ts, received_at=ts)
                ev["amount"] = 10_000
                tasks[s] = asyncio.create_task(ac.post("/decide", json=ev))

            responses = {s: (await tasks[s]).json() for s in range(2, 32)}

            for s in range(2, 7):
                assert responses[s]["decision"] == "APPROVE"
                assert responses[s]["reason_codes"] == ["NONE"]
                assert responses[s]["balance_after"] == 80_000 - (s - 1) * 10_000

            for s in (7, 8):
                assert responses[s]["decision"] == "HOLD"
                assert responses[s]["matched_rules"] == ["R-VEL-5"]
                assert responses[s]["balance_after"] == 80_000 - (s - 1) * 10_000

            assert responses[9]["decision"] == "APPROVE"
            assert responses[9]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert responses[9]["matched_rules"] == ["R-VEL-5"]
            assert responses[9]["balance_after"] == 0

            for s in range(10, 32):
                assert responses[s]["decision"] == "DECLINE"
                assert responses[s]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                assert responses[s]["balance_after"] == 0

            session = await store.get_session("S-OVERDRAFT-30")
            assert session is not None
            assert session.ledger.get_available_balance("A-113") == 0
            assert session.ledger.get_reserved_amount("A-113") == 20_000
            assert session.ledger.get_posted_balance("A-113") == 20_000
            session.ledger.verify_all_invariants()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 7. 30 Concurrent Requests Straddling a Mid-Burst RULES_UPDATE
# ---------------------------------------------------------------------------


def test_concurrency_07_thirty_concurrent_requests_around_mid_burst_rules_update() -> None:
    store = InMemorySessionStore()
    application = create_app(session_store=store)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            start = make_session_start("S-UPD-30", balance=500_000)
            start["config"]["rules"] = {
                "version": "R-1-OPEN",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            }
            assert (await ac.post("/decide", json=start)).status_code == 200

            # seq 2..15: BILL_PAY (14 outgoing payments -> approved under R-1-OPEN)
            # seq 16:    RULES_UPDATE installing R-2-STRICT (declines if f.out_cnt_60m >= 14)
            # seq 17..31: BILL_PAY (15 outgoing payments -> all declined under R-2-STRICT!)
            payloads: dict[int, dict[str, Any]] = {}
            for s in range(2, 32):
                ts = _ts_for_seq(s)
                if s == 16:
                    upd = build_valid_event("RULES_UPDATE", session_id="S-UPD-30", seq=16, ts=ts, received_at=ts)
                    upd["rules"] = {
                        "version": "R-2-STRICT",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-CAP-14",
                                "priority": 10,
                                "enabled": True,
                                "text": (
                                    "If the number of earlier outgoing payments (transfers, MFS cash-outs, "
                                    "card payments or bill payments) of the same account in the 60 minutes "
                                    "before this event is at least 14, decline it as mule activity, and "
                                    "don't check any further rules."
                                ),
                            }
                        ],
                    }
                    payloads[s] = upd
                else:
                    ev = build_valid_event("BILL_PAY", session_id="S-UPD-30", seq=s, ts=ts, received_at=ts)
                    ev["amount"] = 1_000
                    payloads[s] = ev

            shuffled = list(range(2, 32))
            random.Random(12345).shuffle(shuffled)

            tasks = {s: asyncio.create_task(ac.post("/decide", json=payloads[s])) for s in shuffled}
            responses = {s: (await tasks[s]).json() for s in range(2, 32)}

            for s in range(2, 16):
                assert responses[s]["decision"] == "APPROVE"
                assert responses[s]["facts"] == {}

            assert responses[16]["decision"] == "ACK"

            for idx, s in enumerate(range(17, 32), start=14):
                assert responses[s]["decision"] == "DECLINE"
                assert responses[s]["matched_rules"] == ["R-CAP-14"]
                # Earlier declined events also enter SessionHistory (§1.6 item 1), so f.out_cnt_60m climbs 14..28!
                assert responses[s]["facts"] == {"f.out_cnt_60m": idx}
                assert responses[s]["balance_after"] == 500_000 - 14_000

            session = await store.get_session("S-UPD-30")
            assert session is not None
            assert session.ledger.get_available_balance("A-113") == 486_000
            session.ledger.verify_all_invariants()

    asyncio.run(_run())
