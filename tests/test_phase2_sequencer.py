"""Phase 2 tests: Per-session event sequencer, OOO buffering, gap deadlines, idempotency, and coalescing."""

import asyncio
import copy
import json
from typing import Any

import httpx
import pytest

from app.domain.constants import CANONICAL_ACK_RESPONSE, ErrorCode
from app.domain.errors import CompilationFailedError, NightWatchError
from app.domain.sequencer import ManualMonotonicClock, RealMonotonicClock, SessionSequencer
from app.main import create_app
from app.schemas.events import AnyEvent, RulesetBlock
from app.storage.base import SessionState
from app.storage.memory import InMemorySessionStore
from app.validation.validator import validate_event_dict
from tests.conftest import build_valid_event, make_ruleset, make_session_start


async def _yield_loop(ticks: int = 5) -> None:
    """Yield control to the asyncio event loop deterministically without real wall-clock sleeps."""
    for _ in range(ticks):
        await asyncio.sleep(0)


class SelectiveFailingCompiler:
    """Fails compilation when ruleset.version starts with 'FAIL'."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def compile_ruleset(self, ruleset: RulesetBlock) -> RulesetBlock:
        self.calls.append(ruleset.version)
        if ruleset.version.startswith("FAIL"):
            raise CompilationFailedError(f"Cannot compile {ruleset.version}")
        return ruleset


# ---------------------------------------------------------------------------
# 1. Normal sequential processing
# ---------------------------------------------------------------------------


def test_01_normal_sequential_processing() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=100.0)
        store = InMemorySessionStore()
        executed_seqs: list[int] = []

        def _hook(_session: SessionState, ev: AnyEvent) -> None:
            executed_seqs.append(ev.seq)

        app = create_app(session_store=store, clock=clock, before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            assert (await ac.post("/decide", json=make_session_start("S-seq"))).status_code == 200
            for seq, ev_type in [
                (2, "LOGIN"),
                (3, "SIM_SWAP"),
                (4, "TRANSFER"),
                (5, "RULES_UPDATE"),
                (6, "SESSION_END"),
            ]:
                ts = f"2026-12-10T22:{30 + seq:02d}:00+06:00"
                resp = await ac.post(
                    "/decide",
                    json=build_valid_event(
                        ev_type,
                        session_id="S-seq",
                        seq=seq,
                        ts=ts,
                        received_at=ts,
                    ),
                )
                assert resp.status_code == 200

            session = await store.get_session("S-seq")
            assert session is not None
            assert executed_seqs == [1, 2, 3, 4, 5, 6]
            assert [e.seq for e in session.history] == [2, 3, 4]
            assert session.next_expected_seq == 7
            assert session.ended is True
            assert session.sequencer.buffered_seqs == []
            assert session.sequencer.missing_deadlines == {}

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 2. One out-of-order event (Night 0 [4, 3] wave pattern)
# ---------------------------------------------------------------------------


def test_02_one_out_of_order_event() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=10.0)
        store = InMemorySessionStore()
        executed_order: list[tuple[int, str]] = []

        def _hook(_session: SessionState, ev: AnyEvent) -> None:
            executed_order.append((ev.seq, ev.type.value))

        app = create_app(session_store=store, clock=clock, before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-ooo1"))
            await ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-ooo1", seq=2))

            # Send seq=4 before seq=3
            ev4 = build_valid_event(
                "SIM_SWAP",
                session_id="S-ooo1",
                seq=4,
                ts="2026-12-10T23:05:00+06:00",
                received_at="2026-12-10T23:05:04+06:00",
            )
            task4 = asyncio.create_task(ac.post("/decide", json=ev4))
            await _yield_loop()

            session = await store.get_session("S-ooo1")
            assert session is not None
            assert not task4.done()
            assert session.sequencer.buffered_seqs == [4]
            assert session.sequencer.missing_deadlines == {3: 11.5}
            assert executed_order == [(1, "SESSION_START"), (2, "LOGIN")]

            # Now send missing seq=3
            ev3 = build_valid_event(
                "LOGIN",
                session_id="S-ooo1",
                seq=3,
                ts="2026-12-10T23:03:00+06:00",
                received_at="2026-12-10T23:06:10+06:00",
            )
            r3 = await ac.post("/decide", json=ev3)
            r4 = await task4

            assert r3.status_code == 200
            assert r3.json() == CANONICAL_ACK_RESPONSE
            assert r4.status_code == 200
            assert r4.json() == CANONICAL_ACK_RESPONSE
            assert executed_order == [
                (1, "SESSION_START"),
                (2, "LOGIN"),
                (3, "LOGIN"),
                (4, "SIM_SWAP"),
            ]
            assert [e.seq for e in session.history] == [2, 3, 4]
            assert session.next_expected_seq == 5
            assert session.sequencer.missing_deadlines == {}

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 3. Multiple out-of-order events (including out-of-order SESSION_END)
# ---------------------------------------------------------------------------


def test_03_multiple_out_of_order_events() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        executed_seqs: list[int] = []
        ended_seen_during_exec: dict[int, bool] = {}

        def _hook(session: SessionState, ev: AnyEvent) -> None:
            executed_seqs.append(ev.seq)
            ended_seen_during_exec[ev.seq] = session.ended

        app = create_app(session_store=store, clock=clock, before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-ooo-multi"))

            # Arrival order: 7 (SESSION_END), 4, 6, 3, 5 while seq=2 is still missing
            specs = [
                (7, "SESSION_END"),
                (4, "SIM_SWAP"),
                (6, "BILL_PAY"),
                (3, "PASSWORD_RESET"),
                (5, "TRANSFER"),
            ]
            tasks: dict[int, asyncio.Task[httpx.Response]] = {}
            for seq, ev_type in specs:
                ts = f"2026-12-10T22:{30 + seq:02d}:00+06:00"
                payload = build_valid_event(
                    ev_type,
                    session_id="S-ooo-multi",
                    seq=seq,
                    ts=ts,
                    received_at=ts,
                )
                tasks[seq] = asyncio.create_task(ac.post("/decide", json=payload))
                await _yield_loop(2)

            session = await store.get_session("S-ooo-multi")
            assert session is not None
            assert all(not t.done() for t in tasks.values())
            assert session.sequencer.buffered_seqs == [3, 4, 5, 6, 7]
            assert executed_seqs == [1]
            assert session.ended is False

            # Send seq=2 -> unlocks 2, 3, 4, 5, 6, 7 in strict sequence order
            r2 = await ac.post(
                "/decide",
                json=build_valid_event(
                    "LOGIN",
                    session_id="S-ooo-multi",
                    seq=2,
                    ts="2026-12-10T22:32:00+06:00",
                    received_at="2026-12-10T22:32:00+06:00",
                ),
            )
            assert r2.status_code == 200
            responses = await asyncio.gather(*(tasks[s] for s in [3, 4, 5, 6, 7]))
            assert all(r.status_code == 200 for r in responses)

            assert executed_seqs == [1, 2, 3, 4, 5, 6, 7]
            assert [e.seq for e in session.history] == [2, 3, 4, 5, 6]
            # Verify SESSION_END did not mark session ended before seq 2..6 ran
            for s in [2, 3, 4, 5, 6]:
                assert ended_seen_during_exec[s] is False
            assert session.ended is True
            assert session.next_expected_seq == 8

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 4. Missing sequence arriving right before timeout (1499 ms < 1500 ms)
# ---------------------------------------------------------------------------


def test_04_missing_sequence_arriving_just_before_timeout() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=50.0)
        store = InMemorySessionStore()
        executed_seqs: list[int] = []

        app = create_app(
            session_store=store,
            clock=clock,
            before_execute_hook=lambda _s, ev: executed_seqs.append(ev.seq),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-before-to"))

            task3 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("TRANSFER", session_id="S-before-to", seq=3))
            )
            await _yield_loop()

            # Advance 1499 ms (1 ms shy of 1500 ms deadline)
            clock.advance(1.499)
            await _yield_loop()
            assert not task3.done()
            assert executed_seqs == [1]

            # Missing seq=2 arrives at T + 1499 ms
            r2 = await ac.post(
                "/decide",
                json=build_valid_event("LOGIN", session_id="S-before-to", seq=2),
            )
            r3 = await task3
            assert r2.status_code == 200
            assert r3.status_code == 200
            assert executed_seqs == [1, 2, 3]

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 5. Gap expiration at exact 1500 ms boundary
# ---------------------------------------------------------------------------


def test_05_gap_expiration_at_exact_1500ms_deadline() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        executed_seqs: list[int] = []

        app = create_app(
            session_store=store,
            clock=clock,
            before_execute_hook=lambda _s, ev: executed_seqs.append(ev.seq),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-expire"))

            task3 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("SIM_SWAP", session_id="S-expire", seq=3))
            )
            await _yield_loop()

            clock.advance(1.499)
            await _yield_loop()
            assert not task3.done()

            # Reach exact 1.500s deadline -> slot 2 is given up and seq=3 runs
            clock.advance(0.001)
            r3 = await task3
            assert r3.status_code == 200
            assert r3.json() == CANONICAL_ACK_RESPONSE

            session = await store.get_session("S-expire")
            assert session is not None
            assert executed_seqs == [1, 3]
            assert [e.seq for e in session.history] == [3]
            assert 2 not in session.stored_outcomes
            assert session.next_expected_seq == 4

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 6. Multiple missing slots and independent deadlines (simultaneous & staggered)
# ---------------------------------------------------------------------------


def test_06a_multiple_simultaneous_missing_slots_do_not_wait_serially() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        executed_seqs: list[int] = []

        app = create_app(
            session_store=store,
            clock=clock,
            before_execute_hook=lambda _s, ev: executed_seqs.append(ev.seq),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-multigap"))

            # Drop 7 consecutive events (seq 2..8); send seq=9 at T=0.0s
            task9 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-multigap", seq=9))
            )
            await _yield_loop()

            session = await store.get_session("S-multigap")
            assert session is not None
            assert session.sequencer.missing_deadlines == {s: 1.5 for s in range(2, 9)}

            # Advancing just 1.5s (NOT 7 * 1.5s = 10.5s!) expires all 7 slots and runs seq=9
            clock.advance(1.5)
            r9 = await task9
            assert r9.status_code == 200
            assert executed_seqs == [1, 9]
            assert session.next_expected_seq == 10

    asyncio.run(_scenario())


def test_06b_staggered_newly_created_gaps_maintain_independent_deadlines() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        executed_seqs: list[int] = []

        app = create_app(
            session_store=store,
            clock=clock,
            before_execute_hook=lambda _s, ev: executed_seqs.append(ev.seq),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-stagger"))

            # T=0.0s: seq=3 arrives -> missing slot 2 gets deadline 1.5s
            task3 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-stagger", seq=3))
            )
            await _yield_loop()

            # T=0.6s: seq=5 arrives -> newly observed missing slot 4 gets deadline 0.6 + 1.5 = 2.1s
            clock.advance(0.6)
            task5 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("SIM_SWAP", session_id="S-stagger", seq=5))
            )
            await _yield_loop()

            session = await store.get_session("S-stagger")
            assert session is not None
            deadlines = session.sequencer.missing_deadlines
            assert deadlines[2] == pytest.approx(1.5)
            assert deadlines[4] == pytest.approx(2.1)

            # Advance to T=1.5s: slot 2 expires and seq=3 finishes, while seq=5 MUST keep waiting for slot 4!
            clock.advance(0.9)  # T = 1.5s
            r3 = await task3
            assert r3.status_code == 200
            await _yield_loop()
            assert not task5.done()
            assert executed_seqs == [1, 3]
            assert session.next_expected_seq == 4

            # Advance to T=2.09s: slot 4 still has 10ms left
            clock.advance(0.59)  # T = 2.09s
            await _yield_loop()
            assert not task5.done()

            # Advance to T=2.10s: slot 4 expires and seq=5 finishes
            clock.advance(0.01)  # T = 2.10s
            r5 = await task5
            assert r5.status_code == 200
            assert executed_seqs == [1, 3, 5]

            # Later at T=5.0s: newly created gap at slot 6 when seq=7 arrives -> deadline 6.5s
            clock.set_time(5.0)
            task7 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-stagger", seq=7))
            )
            await _yield_loop()
            assert session.sequencer.missing_deadlines[6] == pytest.approx(6.5)
            clock.advance(1.5)
            assert (await task7).status_code == 200
            assert executed_seqs == [1, 3, 5, 7]

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 7. Configured timeout behavior (custom ms + real monotonic clock check)
# ---------------------------------------------------------------------------


def test_07_configured_gap_timeout_ms_and_real_clock_integration() -> None:
    async def _scenario() -> None:
        # Part A: Custom 3200 ms timeout on ManualMonotonicClock
        clock = ManualMonotonicClock(initial=0.0)
        app = create_app(clock=clock)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            start_3200 = make_session_start("S-cfg-3200")
            start_3200["config"]["gap_timeout_ms"] = 3200
            await ac.post("/decide", json=start_3200)

            t3 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-cfg-3200", seq=3))
            )
            await _yield_loop()
            clock.advance(1.5)  # Default 1500ms has passed, but configured is 3200ms!
            await _yield_loop()
            assert not t3.done()

            clock.advance(1.7)  # Total 3.2s
            assert (await t3).status_code == 200

        # Part B: RealMonotonicClock end-to-end HTTP test with short 35 ms gap_timeout_ms
        real_app = create_app(clock=RealMonotonicClock())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=real_app),
            base_url="http://test",
        ) as ac:
            start_real = make_session_start("S-cfg-real")
            start_real["config"]["gap_timeout_ms"] = 35
            await ac.post("/decide", json=start_real)

            r3 = await ac.post(
                "/decide",
                json=build_valid_event("LOGIN", session_id="S-cfg-real", seq=3),
            )
            assert r3.status_code == 200

            r2_stale = await ac.post(
                "/decide",
                json=build_valid_event("LOGIN", session_id="S-cfg-real", seq=2),
            )
            assert r2_stale.status_code == 409
            assert r2_stale.json() == {"error": "STALE_SEQ"}

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 8. Identical duplicate request replay (including reordered keys & extra fields)
# ---------------------------------------------------------------------------


def test_08_identical_duplicate_request_replay() -> None:
    async def _scenario() -> None:
        exec_count = 0

        def _hook(_s: SessionState, ev: AnyEvent) -> None:
            nonlocal exec_count
            if ev.seq == 2:
                exec_count += 1

        app = create_app(before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-dup"))

            orig = build_valid_event("TRANSFER", session_id="S-dup", seq=2)
            r_first = await ac.post("/decide", json=orig)
            assert r_first.status_code == 200

            # Reversed key order + unlisted extra fields must still match canonical fingerprint
            reversed_with_extra = dict(reversed(list(orig.items())))
            reversed_with_extra["unlisted_network_hop"] = "edge-proxy-2"
            reversed_with_extra["customer"] = {
                **dict(reversed(list(orig["customer"].items()))),
                "unlisted_customer_tag": 99,
            }

            r_dup = await ac.post(
                "/decide",
                content=json.dumps(reversed_with_extra).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert r_dup.status_code == 200
            assert r_dup.json() == r_first.json()
            assert exec_count == 1

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 9. Same sequence with different payload (committed & buffered conflicts)
# ---------------------------------------------------------------------------


def test_09_same_sequence_with_different_payload_returns_409_payload_mismatch() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        app = create_app(clock=clock)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-mismatch"))

            # 9a: Different event type sent for seq=1 (already committed SESSION_START)
            seq1_login = build_valid_event("LOGIN", session_id="S-mismatch", seq=1)
            r_seq1_conflict = await ac.post("/decide", json=seq1_login)
            assert r_seq1_conflict.status_code == 409
            assert r_seq1_conflict.json() == {"error": "PAYLOAD_MISMATCH"}

            # 9b: Committed seq=2 TRANSFER vs mutated amount / memo omitted vs null
            ev2 = build_valid_event("TRANSFER", session_id="S-mismatch", seq=2)
            assert (await ac.post("/decide", json=ev2)).status_code == 200

            for mutator in [
                lambda p: p.__setitem__("amount", 15001),
                lambda p: p.__setitem__("memo", None),
                lambda p: p.pop("memo"),
                lambda p: p["counterparty"].__setitem__("name", "Different Name"),
            ]:
                conflict = copy.deepcopy(ev2)
                mutator(conflict)
                r_conf = await ac.post("/decide", json=conflict)
                assert r_conf.status_code == 409
                assert r_conf.json() == {"error": "PAYLOAD_MISMATCH"}

            # 9c: Conflict against a buffered out-of-order seq=4 (waiting for missing seq=3)
            ev4 = build_valid_event("BILL_PAY", session_id="S-mismatch", seq=4)
            task4 = asyncio.create_task(ac.post("/decide", json=ev4))
            await _yield_loop()
            assert not task4.done()

            ev4_conflict = copy.deepcopy(ev4)
            ev4_conflict["amount"] = 9999
            r4_conf = await ac.post("/decide", json=ev4_conflict)
            assert r4_conf.status_code == 409
            assert r4_conf.json() == {"error": "PAYLOAD_MISMATCH"}

            # Original buffered seq=4 still succeeds cleanly once seq=3 arrives
            await ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-mismatch", seq=3))
            assert (await task4).status_code == 200

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 10. Stale sequence rejection (409 STALE_SEQ)
# ---------------------------------------------------------------------------


def test_10_stale_sequence_rejection_after_gap_timeout() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        app = create_app(session_store=store, clock=clock)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-stale"))

            # Drop seq 2 and 3; send seq=4
            task4 = asyncio.create_task(
                ac.post("/decide", json=build_valid_event("SIM_SWAP", session_id="S-stale", seq=4))
            )
            await _yield_loop()
            clock.advance(1.5)
            assert (await task4).status_code == 200

            # Late copies arrive >= 4s after slot was given up (Problem Statement §6.2)
            clock.advance(4.5)
            for late_seq in (2, 3):
                r_late = await ac.post(
                    "/decide",
                    json=build_valid_event("LOGIN", session_id="S-stale", seq=late_seq),
                )
                assert r_late.status_code == 409
                assert r_late.json() == {"error": "STALE_SEQ"}

            # Meanwhile, committed seq=4 still replays 200 (not STALE_SEQ!)
            r4_dup = await ac.post(
                "/decide",
                json=build_valid_event("SIM_SWAP", session_id="S-stale", seq=4),
            )
            assert r4_dup.status_code == 200

            session = await store.get_session("S-stale")
            assert session is not None
            assert [e.seq for e in session.history] == [4]

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 11. Concurrent identical requests (both SESSION_START seq=1 and buffered/active seq)
# ---------------------------------------------------------------------------


def test_11_concurrent_identical_requests_coalesce_to_single_execution() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        exec_counts: dict[int, int] = {}

        async def _hook(_s: SessionState, ev: AnyEvent) -> None:
            exec_counts[ev.seq] = exec_counts.get(ev.seq, 0) + 1
            await _yield_loop(2)

        app = create_app(clock=clock, before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            # 11a: 6 concurrent identical SESSION_START (seq=1) requests
            start_payload = make_session_start("S-conc-dup")
            start_resps = await asyncio.gather(
                *(ac.post("/decide", json=copy.deepcopy(start_payload)) for _ in range(6))
            )
            assert all(r.status_code == 200 for r in start_resps)
            assert all(r.json() == CANONICAL_ACK_RESPONSE for r in start_resps)
            assert exec_counts[1] == 1

            # 11b: 8 concurrent identical seq=3 requests arriving while seq=2 is missing
            ev3 = build_valid_event("TRANSFER", session_id="S-conc-dup", seq=3)
            seq3_tasks = [
                asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev3)))
                for _ in range(8)
            ]
            await _yield_loop()
            assert all(not t.done() for t in seq3_tasks)

            # Send seq=2 to unblock all 8 coalesced seq=3 requests
            await ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-conc-dup", seq=2))
            seq3_resps = await asyncio.gather(*seq3_tasks)
            assert all(r.status_code == 200 for r in seq3_resps)
            first_body = seq3_resps[0].json()
            assert all(r.json() == first_body for r in seq3_resps)
            assert exec_counts[3] == 1

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 12. Concurrent conflicting requests
# ---------------------------------------------------------------------------


def test_12_concurrent_conflicting_requests_handled_deterministically() -> None:
    async def _scenario() -> None:
        exec_amounts: list[int] = []

        async def _hook(_s: SessionState, ev: AnyEvent) -> None:
            if ev.seq == 2:
                exec_amounts.append(getattr(ev, "amount"))
            await _yield_loop(3)

        app = create_app(before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-conc-conf"))

            p_a = build_valid_event("BILL_PAY", session_id="S-conc-conf", seq=2)
            p_a["amount"] = 1111
            p_b = build_valid_event("BILL_PAY", session_id="S-conc-conf", seq=2)
            p_b["amount"] = 2222

            r_a, r_b = await asyncio.gather(
                ac.post("/decide", json=p_a),
                ac.post("/decide", json=p_b),
            )
            statuses = sorted([r_a.status_code, r_b.status_code])
            assert statuses == [200, 409]
            assert len(exec_amounts) == 1

            winner_payload = p_a if r_a.status_code == 200 else p_b
            loser_payload = p_b if r_a.status_code == 200 else p_a
            loser_resp = r_b if r_a.status_code == 200 else r_a
            assert loser_resp.json() == {"error": "PAYLOAD_MISMATCH"}

            # Subsequent replay matches only the winning committed payload
            assert (await ac.post("/decide", json=winner_payload)).status_code == 200
            assert (await ac.post("/decide", json=loser_payload)).status_code == 409

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 13. Duplicate (and conflict) arriving while original request is mid-processing
# ---------------------------------------------------------------------------


def test_13_duplicate_arriving_while_original_request_is_still_processing() -> None:
    async def _scenario() -> None:
        seq2_entered = asyncio.Event()
        release_seq2 = asyncio.Event()
        seq2_executions = 0

        async def _hook(_s: SessionState, ev: AnyEvent) -> None:
            nonlocal seq2_executions
            if ev.seq == 2:
                seq2_executions += 1
                seq2_entered.set()
                await release_seq2.wait()

        app = create_app(before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-inflight"))

            ev2 = build_valid_event("TRANSFER", session_id="S-inflight", seq=2)
            task_orig = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev2)))
            await seq2_entered.wait()
            assert not task_orig.done()

            # Launch identical duplicate while original is paused inside processor
            task_dup = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev2)))
            await _yield_loop()
            assert not task_dup.done()

            # Launch conflicting seq=2 while original is paused -> immediate 409 PAYLOAD_MISMATCH
            ev2_bad = copy.deepcopy(ev2)
            ev2_bad["amount"] = 77777
            r_conflict = await ac.post("/decide", json=ev2_bad)
            assert r_conflict.status_code == 409
            assert r_conflict.json() == {"error": "PAYLOAD_MISMATCH"}

            # Release processor -> both original and duplicate complete from single execution
            release_seq2.set()
            r_orig, r_dup = await asyncio.gather(task_orig, task_dup)
            assert r_orig.status_code == 200
            assert r_dup.status_code == 200
            assert r_orig.json() == r_dup.json()
            assert seq2_executions == 1

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 14. Correct behavior across RULES_UPDATE (replay preservation & OOO ordering)
# ---------------------------------------------------------------------------


def test_14_idempotency_and_ordering_across_rules_update() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        ruleset_seen_at_seq: dict[int, str] = {}
        exec_counts: dict[int, int] = {}

        def _hook(session: SessionState, ev: AnyEvent) -> None:
            exec_counts[ev.seq] = exec_counts.get(ev.seq, 0) + 1
            if session.active_raw_ruleset is not None:
                ruleset_seen_at_seq[ev.seq] = session.active_raw_ruleset.version

        app = create_app(session_store=store, clock=clock, before_execute_hook=_hook)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-ru"))

            # seq=2 processed under R-1
            ev2 = build_valid_event("TRANSFER", session_id="S-ru", seq=2)
            r2_initial = await ac.post("/decide", json=ev2)
            assert r2_initial.status_code == 200
            assert ruleset_seen_at_seq[2] == "R-1"

            # Out-of-order: seq=4 (TRANSFER) arrives BEFORE seq=3 (RULES_UPDATE -> R-2)
            ev4 = build_valid_event("TRANSFER", session_id="S-ru", seq=4)
            task4 = asyncio.create_task(ac.post("/decide", json=ev4))
            await _yield_loop()
            assert not task4.done()

            ev3_update = build_valid_event("RULES_UPDATE", session_id="S-ru", seq=3)
            ev3_update["rules"] = make_ruleset("R-2")
            r3 = await ac.post("/decide", json=ev3_update)
            r4 = await task4
            assert r3.status_code == 200
            assert r4.status_code == 200
            # seq=4 MUST see R-2 because seq=3 preceded it in sequence order!
            assert ruleset_seen_at_seq[4] == "R-2"

            # Re-sending seq=2 AFTER RULES_UPDATE must replay stored outcome without re-executing
            r2_after_update = await ac.post("/decide", json=ev2)
            assert r2_after_update.status_code == 200
            assert r2_after_update.json() == r2_initial.json()
            assert exec_counts[2] == 1

            # Conflicting seq=2 AFTER RULES_UPDATE still raises 409 PAYLOAD_MISMATCH
            ev2_mutated = copy.deepcopy(ev2)
            ev2_mutated["amount"] = 1234
            r2_mismatch = await ac.post("/decide", json=ev2_mutated)
            assert r2_mismatch.status_code == 409
            assert r2_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 15. Session isolation under concurrent traffic and stalled peer gaps
# ---------------------------------------------------------------------------


def test_15_session_isolation_under_concurrent_traffic_and_stalled_gaps() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        app = create_app(session_store=store, clock=clock)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            # Start 2 stalled sessions (seq=2 missing, seq=3 waiting)
            stalled_tasks: list[asyncio.Task[httpx.Response]] = []
            for stalled_id in ("S-stall-A", "S-stall-B"):
                await ac.post("/decide", json=make_session_start(stalled_id))
                t = asyncio.create_task(
                    ac.post("/decide", json=build_valid_event("LOGIN", session_id=stalled_id, seq=3))
                )
                stalled_tasks.append(t)
            await _yield_loop()
            assert all(not t.done() for t in stalled_tasks)

            # Simultaneously run 5 active sessions with out-of-order waves [4, 3, 2] without advancing clock!
            async def _run_active_session(sid: str, opening_balance: int) -> None:
                await ac.post("/decide", json=make_session_start(sid, balance=opening_balance))
                transfer_ev = build_valid_event("TRANSFER", session_id=sid, seq=4)
                t4 = asyncio.create_task(ac.post("/decide", json=transfer_ev))
                t3 = asyncio.create_task(
                    ac.post("/decide", json=build_valid_event("SIM_SWAP", session_id=sid, seq=3))
                )
                await _yield_loop(2)
                r2 = await ac.post("/decide", json=build_valid_event("LOGIN", session_id=sid, seq=2))
                r3, r4 = await asyncio.gather(t3, t4)
                assert (r2.status_code, r3.status_code, r4.status_code) == (200, 200, 200)
                expected_after = (
                    opening_balance
                    if opening_balance < transfer_ev["amount"]
                    else opening_balance - transfer_ev["amount"]
                )
                assert r4.json()["balance_after"] == expected_after

            await asyncio.gather(
                *(_run_active_session(f"S-active-{i}", 10_000 * (i + 1)) for i in range(5))
            )

            # Stalled sessions are STILL buffered (clock never advanced!)
            assert all(not t.done() for t in stalled_tasks)

            # Now advance clock 1.5s so stalled sessions finish cleanly too
            clock.advance(1.5)
            stalled_resps = await asyncio.gather(*stalled_tasks)
            assert all(r.status_code == 200 for r in stalled_resps)

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 16. No duplicate state mutation across all duplicate modes
# ---------------------------------------------------------------------------


def test_16_no_duplicate_state_mutation() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        app = create_app(session_store=store, clock=clock)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-nomut"))

            # Buffer 3 identical copies of seq=3 while seq=2 is missing
            ev3 = build_valid_event("LOGIN", session_id="S-nomut", seq=3)
            buffered_dups = [
                asyncio.create_task(ac.post("/decide", json=copy.deepcopy(ev3)))
                for _ in range(3)
            ]
            await _yield_loop()

            # Send 2 concurrent copies of seq=2
            ev2 = build_valid_event("SIM_SWAP", session_id="S-nomut", seq=2)
            await asyncio.gather(
                ac.post("/decide", json=copy.deepcopy(ev2)),
                ac.post("/decide", json=copy.deepcopy(ev2)),
            )
            await asyncio.gather(*buffered_dups)

            # Send post-commit duplicates of seq=2 and seq=3
            await ac.post("/decide", json=ev2)
            await ac.post("/decide", json=ev3)

            session = await store.get_session("S-nomut")
            assert session is not None
            # Strictly one history record for seq=2 and one for seq=3
            assert [e.seq for e in session.history] == [2, 3]
            assert sorted(session.stored_outcomes.keys()) == [1, 2, 3]

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 17. Correct replay of previously recorded responses (including 422 & deep copy safety)
# ---------------------------------------------------------------------------


def test_17_replay_preserves_422_errors_and_protects_stored_responses_from_mutation() -> None:
    async def _scenario() -> None:
        compiler = SelectiveFailingCompiler()
        clock = ManualMonotonicClock(initial=0.0)
        app = create_app(rule_compiler=compiler, clock=clock)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-replay422"))

            # Out-of-order failing RULES_UPDATE at seq=3 buffered behind seq=2
            fail_update = build_valid_event("RULES_UPDATE", session_id="S-replay422", seq=3)
            fail_update["rules"] = make_ruleset("FAIL-R2")

            t3_a = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(fail_update)))
            t3_b = asyncio.create_task(ac.post("/decide", json=copy.deepcopy(fail_update)))
            await _yield_loop()

            await ac.post("/decide", json=build_valid_event("LOGIN", session_id="S-replay422", seq=2))
            r3_a, r3_b = await asyncio.gather(t3_a, t3_b)
            assert r3_a.status_code == 422
            assert r3_a.json() == {"error": "COMPILATION_FAILED"}
            assert r3_b.status_code == 422
            assert r3_b.json() == {"error": "COMPILATION_FAILED"}
            # Compiler ran only once for FAIL-R2
            assert compiler.calls == ["R-1", "FAIL-R2"]

            # Post-commit duplicate replay also returns 422 without re-invoking compiler
            r3_replay = await ac.post("/decide", json=fail_update)
            assert r3_replay.status_code == 422
            assert r3_replay.json() == {"error": "COMPILATION_FAILED"}
            assert compiler.calls == ["R-1", "FAIL-R2"]

        # Direct unit check: mutating returned dict from SessionSequencer.submit cannot corrupt stored replay
        seq = SessionSequencer(session_id="S-unit", next_expected_seq=2)
        ev2 = validate_event_dict(build_valid_event("LOGIN", session_id="S-unit", seq=2))
        _, first_body = await seq.submit(ev2, lambda _e: (200, {"decision": "ACK", "nested": ["a"]}))
        first_body["decision"] = "CORRUPTED"
        first_body["nested"].append("MUTATED")

        _, replay_body = await seq.submit(ev2, lambda _e: (200, {"decision": "WRONG"}))
        assert replay_body == {"decision": "ACK", "nested": ["a"]}

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 18. Exception and cancellation cleanup for in-flight requests
# ---------------------------------------------------------------------------


def test_18a_single_and_shared_buffered_cancellation_cleanup() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        seq = SessionSequencer(session_id="S-cancel", gap_timeout_ms=1500, clock=clock, next_expected_seq=2)

        ev3 = validate_event_dict(build_valid_event("LOGIN", session_id="S-cancel", seq=3))
        ev2 = validate_event_dict(build_valid_event("SIM_SWAP", session_id="S-cancel", seq=2))

        # Case A: Single waiter buffered at seq=3 cancels -> buffer & orphan deadlines cleaned up
        solo_task = asyncio.create_task(seq.submit(ev3, lambda _e: (200, dict(CANONICAL_ACK_RESPONSE))))
        await _yield_loop()
        assert seq.buffered_seqs == [3]
        assert 2 in seq.missing_deadlines

        solo_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await solo_task
        await _yield_loop()
        assert seq.buffered_seqs == []
        assert seq.missing_deadlines == {}

        # Case B: Two coalesced waiters at seq=3; waiter 1 cancels -> waiter 2 still succeeds when seq=2 arrives!
        exec_count_3 = 0

        def _proc3(_e: AnyEvent) -> tuple[int, dict[str, Any]]:
            nonlocal exec_count_3
            exec_count_3 += 1
            return 200, dict(CANONICAL_ACK_RESPONSE)

        w1 = asyncio.create_task(seq.submit(ev3, _proc3))
        w2 = asyncio.create_task(seq.submit(ev3, _proc3))
        await _yield_loop()

        w1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await w1
        assert not w2.done()
        assert seq.buffered_seqs == [3]

        r2_status, _ = await seq.submit(ev2, lambda _e: (200, dict(CANONICAL_ACK_RESPONSE)))
        r3_status, r3_body = await w2
        assert r2_status == 200
        assert r3_status == 200
        assert r3_body == CANONICAL_ACK_RESPONSE
        assert exec_count_3 == 1
        await seq.aclose()

    asyncio.run(_scenario())


def test_18b_processor_exception_propagates_to_all_waiters_without_deadlocking_followers() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        seq = SessionSequencer(session_id="S-exc", gap_timeout_ms=1500, clock=clock, next_expected_seq=2)

        ev2 = validate_event_dict(build_valid_event("LOGIN", session_id="S-exc", seq=2))
        ev3 = validate_event_dict(build_valid_event("SIM_SWAP", session_id="S-exc", seq=3))

        gate = asyncio.Event()
        entered = asyncio.Event()

        async def _crashing_proc(_e: AnyEvent) -> tuple[int, dict[str, Any]]:
            entered.set()
            await gate.wait()
            raise RuntimeError("simulated processor failure")

        t2_a = asyncio.create_task(seq.submit(ev2, _crashing_proc))
        await entered.wait()
        # Coalesced duplicate on seq=2 and buffered follower on seq=3
        t2_b = asyncio.create_task(seq.submit(ev2, _crashing_proc))
        t3 = asyncio.create_task(seq.submit(ev3, lambda _e: (200, dict(CANONICAL_ACK_RESPONSE))))
        await _yield_loop()

        gate.set()
        with pytest.raises(RuntimeError, match="simulated processor failure"):
            await t2_a
        with pytest.raises(RuntimeError, match="simulated processor failure"):
            await t2_b

        # Failed seq=2 was NOT committed; buffered seq=3 does not deadlock forever once gap expires
        assert 2 not in seq.idempotency.completed
        assert not t3.done()
        clock.advance(1.5)
        r3_status, r3_body = await t3
        assert r3_status == 200
        assert r3_body == CANONICAL_ACK_RESPONSE
        assert seq.buffered_seqs == []
        await seq.aclose()

    asyncio.run(_scenario())


def test_18c_invalid_400_out_of_order_request_does_not_start_gap_deadline() -> None:
    async def _scenario() -> None:
        clock = ManualMonotonicClock(initial=0.0)
        store = InMemorySessionStore()
        app = create_app(session_store=store, clock=clock)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            await ac.post("/decide", json=make_session_start("S-400-ooo"))

            # Out-of-order seq=5 with UNKNOWN_ACCOUNT fails immediately in Stage 2 without buffering
            bad_seq5 = build_valid_event("BILL_PAY", session_id="S-400-ooo", seq=5)
            bad_seq5["account_id"] = "A-DOES-NOT-EXIST"
            r_bad = await ac.post("/decide", json=bad_seq5)
            assert r_bad.status_code == 400
            assert r_bad.json() == {"error": "UNKNOWN_ACCOUNT"}

            session = await store.get_session("S-400-ooo")
            assert session is not None
            assert session.sequencer.buffered_seqs == []
            assert session.sequencer.missing_deadlines == {}
            assert session.next_expected_seq == 2

    asyncio.run(_scenario())
