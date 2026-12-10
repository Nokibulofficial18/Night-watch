"""Phase 1 tests: SessionStore interface, strict session isolation, and 400 non-mutation."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.storage.base import SessionStore
from app.storage.memory import InMemorySessionStore
from tests.conftest import build_valid_event, make_ruleset, make_session_start


def test_in_memory_store_implements_storage_interface() -> None:
    store = InMemorySessionStore()
    assert isinstance(store, SessionStore)


def test_400_invalid_events_never_mutate_state_or_consume_seq(
    client: TestClient,
    session_store: InMemorySessionStore,
) -> None:
    # Invalid SESSION_START (missing config) does not create session
    bad_start = make_session_start("S-clean")
    del bad_start["config"]
    assert client.post("/decide", json=bad_start).status_code == 400

    # Session still unknown
    login = build_valid_event("LOGIN", session_id="S-clean", seq=2)
    r_unknown = client.post("/decide", json=login)
    assert r_unknown.status_code == 400
    assert r_unknown.json() == {"error": "UNKNOWN_SESSION"}

    # Valid SESSION_START now succeeds
    assert client.post("/decide", json=make_session_start("S-clean")).status_code == 200

    # Invalid seq=2 (UNKNOWN_ACCOUNT and INVALID_FIELD) must NOT consume seq=2!
    bad_seq2_acc = build_valid_event("BILL_PAY", session_id="S-clean", seq=2)
    bad_seq2_acc["account_id"] = "A-NOT-HERE"
    assert client.post("/decide", json=bad_seq2_acc).status_code == 400

    bad_seq2_amt = build_valid_event("BILL_PAY", session_id="S-clean", seq=2)
    bad_seq2_amt["amount"] = -10
    assert client.post("/decide", json=bad_seq2_amt).status_code == 400

    # Valid seq=2 now succeeds with 200 (not 409 PAYLOAD_MISMATCH or STALE_SEQ)
    valid_seq2 = build_valid_event("LOGIN", session_id="S-clean", seq=2)
    r_valid = client.post("/decide", json=valid_seq2)
    assert r_valid.status_code == 200


def test_parallel_sessions_with_identical_accounts_are_strictly_isolated() -> None:
    async def _run_concurrent_sessions() -> None:
        store = InMemorySessionStore()
        application = create_app(session_store=store)
        transport = httpx.ASGITransport(app=application)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # Start 4 concurrent sessions all using account A-113 with different balances & rulesets
            sessions = [
                ("S-iso-1", 10_000, "R-v1"),
                ("S-iso-2", 250_000, "R-v2"),
                ("S-iso-3", 900_000, "R-v3"),
                ("S-iso-4", 5_000, "R-v4"),
            ]

            async def _exercise_session(sid: str, opening: int, rule_ver: str) -> None:
                start = make_session_start(sid, balance=opening)
                start["config"]["rules"] = make_ruleset(rule_ver)
                r1 = await ac.post("/decide", json=start)
                assert r1.status_code == 200

                r2 = await ac.post(
                    "/decide",
                    json=build_valid_event("LOGIN", session_id=sid, seq=2),
                )
                assert r2.status_code == 200

                r3 = await ac.post(
                    "/decide",
                    json=build_valid_event("BILL_PAY", session_id=sid, seq=3),
                )
                assert r3.status_code == 200
                assert r3.json()["balance_after"] == opening

            await asyncio.gather(*(_exercise_session(s, b, v) for s, b, v in sessions))

            assert set(await store.list_session_ids()) == {
                "S-iso-1",
                "S-iso-2",
                "S-iso-3",
                "S-iso-4",
            }
            for sid, opening, rule_ver in sessions:
                state = await store.get_session(sid)
                assert state is not None
                assert state.accounts["A-113"].available_balance == opening
                assert state.active_raw_ruleset is not None
                assert state.active_raw_ruleset.version == rule_ver
                assert state.next_expected_seq == 4

            # Deleting one session leaves all other sessions untouched
            await store.delete_session("S-iso-2")
            assert await store.get_session("S-iso-2") is None
            assert await store.get_session("S-iso-1") is not None

    asyncio.run(_run_concurrent_sessions())
