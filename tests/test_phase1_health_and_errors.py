"""Phase 1 tests: GET /health, raw JSON handling, and 400 / 409 / 422 error contracts."""

from fastapi.testclient import TestClient
import pytest

from app.domain.constants import COMPILABLE_EVENT_TYPES, ErrorCode, EventType
from app.domain.errors import CompilationFailedError, NightWatchError
from app.main import create_app
from app.schemas.events import RulesetBlock
from tests.conftest import build_valid_event, make_session_start


class AlwaysFailingCompiler:
    """Test double simulating a rule compilation failure."""

    def compile_ruleset(self, _ruleset: RulesetBlock) -> None:
        raise CompilationFailedError("Simulated invalid rule grammar")


def test_health_endpoint_returns_exact_ok(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.parametrize(
    "raw_payload",
    [
        b"",
        b"   ",
        b"{bad json",
        b'{"session_id": "S-1",}',
        b"\xff\xfe\x00",
        b"[]",
        b"[{}]",
        b'"just a string"',
        b"12345",
        b"true",
        b"null",
        b'{"session_id": "S-1", "amount": NaN}',
        b'{"session_id": "S-1", "amount": Infinity}',
        b'{"session_id": "S-1", "amount": -Infinity}',
    ],
)
def test_raw_json_malformed_or_non_object_returns_400_never_422(
    client: TestClient,
    raw_payload: bytes,
) -> None:
    resp = client.post(
        "/decide",
        content=raw_payload,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 400
    assert resp.json() == {"error": "MALFORMED_JSON"}


def test_error_contract_409_payload_mismatch_and_stale_seq(client: TestClient) -> None:
    # Start session at seq=1
    start = make_session_start("S-err")
    assert client.post("/decide", json=start).status_code == 200

    # Mutated seq=1 -> 409 PAYLOAD_MISMATCH
    mutated_start = make_session_start("S-err", balance=99999)
    mismatch_resp = client.post("/decide", json=mutated_start)
    assert mismatch_resp.status_code == 409
    assert mismatch_resp.json() == {"error": "PAYLOAD_MISMATCH"}

    # Advance night to seq=3 so seq=2 becomes stale (in Phase 1 direct call; Phase 2 adds gap wait)
    seq3 = build_valid_event("LOGIN", session_id="S-err", seq=3)
    assert client.post("/decide", json=seq3).status_code == 200

    seq2_late = build_valid_event("LOGIN", session_id="S-err", seq=2)
    stale_resp = client.post("/decide", json=seq2_late)
    assert stale_resp.status_code == 409
    assert stale_resp.json() == {"error": "STALE_SEQ"}


def test_422_compilation_failed_allowed_only_on_session_start_and_rules_update() -> None:
    for event_type in EventType:
        if event_type in COMPILABLE_EVENT_TYPES:
            err = NightWatchError(ErrorCode.COMPILATION_FAILED, event_type=event_type)
            assert err.status_code == 422
            assert err.to_body() == {"error": "COMPILATION_FAILED"}
        else:
            with pytest.raises(ValueError, match="forbidden"):
                NightWatchError(ErrorCode.COMPILATION_FAILED, event_type=event_type)


def test_422_compilation_failed_http_contract_on_session_start_and_rules_update() -> None:
    failing_client = TestClient(create_app(rule_compiler=AlwaysFailingCompiler()))

    # 1. Failed SESSION_START returns 422, takes seq=1's turn, and still creates session!
    start = make_session_start("S-422")
    r1 = failing_client.post("/decide", json=start)
    assert r1.status_code == 422
    assert r1.json() == {"error": "COMPILATION_FAILED"}

    # Duplicate SESSION_START gets the exact same 422
    r1_dup = failing_client.post("/decide", json=start)
    assert r1_dup.status_code == 422
    assert r1_dup.json() == {"error": "COMPILATION_FAILED"}

    # Session exists (not UNKNOWN_SESSION): seq=2 LOGIN succeeds with 200 ACK
    login = build_valid_event("LOGIN", session_id="S-422", seq=2)
    r2 = failing_client.post("/decide", json=login)
    assert r2.status_code == 200
    assert r2.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }

    # 2. Failed RULES_UPDATE returns 422, takes seq=3's turn, and replays 422 on duplicate
    update = build_valid_event("RULES_UPDATE", session_id="S-422", seq=3)
    r3 = failing_client.post("/decide", json=update)
    assert r3.status_code == 422
    assert r3.json() == {"error": "COMPILATION_FAILED"}

    r3_dup = failing_client.post("/decide", json=update)
    assert r3_dup.status_code == 422
    assert r3_dup.json() == {"error": "COMPILATION_FAILED"}
