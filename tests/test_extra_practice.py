"""Reusable automated pytest harness for Night_Watch_Extra_Tests.json (59 nights, 503 deliveries)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.domain.sequencer import RealMonotonicClock
from app.main import create_app
from app.storage.memory import InMemorySessionStore

_ACK_REQUIRED_KEYS: frozenset[str] = frozenset(
    {"decision", "reason_codes", "matched_rules", "actions"}
)
_MONEY_REQUIRED_NO_FACTS_KEYS: frozenset[str] = frozenset(
    {"decision", "reason_codes", "matched_rules", "actions", "balance_after", "explanation"}
)
_MONEY_ALLOWED_KEYS: frozenset[str] = _MONEY_REQUIRED_NO_FACTS_KEYS | {"facts"}
_STEP_2_3_SYSTEM_REASONS: frozenset[str] = frozenset({"ACCOUNT_FROZEN", "INSUFFICIENT_FUNDS"})
_MONEY_IN_TYPES: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})


def resolve_extra_tests_path() -> Path:
    """Locate Night_Watch_Extra_Tests.json from env override or stable repository test-data paths."""
    env_override = os.getenv("NIGHT_WATCH_EXTRA_TESTS_PATH")
    if env_override:
        candidate = Path(env_override)
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(
            f"NIGHT_WATCH_EXTRA_TESTS_PATH does not point to a file: {candidate}"
        )

    tests_dir = Path(__file__).resolve().parent
    repo_root = tests_dir.parent
    candidates = (
        tests_dir / "data" / "Night_Watch_Extra_Tests.json",
        tests_dir / "test file" / "Night_Watch_Extra_Tests.json",
        repo_root / "Problem Set" / "Night_Watch_Extra_Tests.json",
    )
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        "Could not locate Night_Watch_Extra_Tests.json in tests/data/, tests/test file/, or Problem Set/."
    )


def load_extra_practice_suite(path: Path | None = None) -> dict[str, Any]:
    """Load and parse Night_Watch_Extra_Tests.json."""
    target = path if path is not None else resolve_extra_tests_path()
    return json.loads(target.read_text(encoding="utf-8"))


EXTRA_PRACTICE_PATH: Path = resolve_extra_tests_path()
EXTRA_PRACTICE_SUITE: dict[str, Any] = load_extra_practice_suite(EXTRA_PRACTICE_PATH)


def strict_json_equal(actual: Any, expected: Any) -> bool:
    """
    Compare two JSON-decoded structures with strict Python runtime type equality.
    Critically prevents Python's `True == 1` and `False == 0` equivalences from passing.
    """
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(strict_json_equal(actual[k], expected[k]) for k in expected)
    if isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(strict_json_equal(a, e) for a, e in zip(actual, expected))
    return actual == expected


@dataclass(frozen=True)
class DeliveryOutcome:
    """Detailed evaluation outcome for a single delivery in a practice night."""

    night: str
    delivery_id: str
    check: str
    group: str | None
    replay_of: str | None
    expected_status: int
    expected_body: dict[str, Any]
    actual_status: int
    actual_body: Any
    status_mismatch: bool
    body_mismatch: bool
    replay_mismatch: bool
    reasons: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not (self.status_mismatch or self.body_mismatch or self.replay_mismatch)

    @property
    def is_concurrency_failure(self) -> bool:
        return (not self.passed) and (self.group is not None)

    def format_debug_report(self) -> str:
        meta_parts = [f"Night: {self.night}", f"Delivery ID: {self.delivery_id}"]
        if self.group is not None:
            meta_parts.append(f"Group: {self.group}")
        if self.replay_of is not None:
            meta_parts.append(f"Replay Of: {self.replay_of}")
        lines = [
            " | ".join(meta_parts),
            f"  Check           : {self.check}",
            f"  Expected Status : {self.expected_status}",
            f"  Actual Status   : {self.actual_status}",
            f"  Expected Body   : {json.dumps(self.expected_body, ensure_ascii=False, sort_keys=True)}",
            f"  Actual Body     : {json.dumps(self.actual_body, ensure_ascii=False, sort_keys=True)}",
            "  Mismatch Details:",
        ]
        for reason in self.reasons:
            lines.append(f"    - {reason}")
        return "\n".join(lines)


@dataclass
class NightRunResult:
    """Aggregated result for one isolated practice night."""

    night: str
    outcomes: list[DeliveryOutcome] = field(default_factory=list)

    @property
    def total_deliveries(self) -> int:
        return len(self.outcomes)

    @property
    def failed_outcomes(self) -> list[DeliveryOutcome]:
        return [o for o in self.outcomes if not o.passed]

    @property
    def passed(self) -> bool:
        return len(self.failed_outcomes) == 0


@dataclass
class SuiteSummaryReport:
    """Structured multi-night execution report covering all Section 6 metrics."""

    night_results: dict[str, NightRunResult] = field(default_factory=dict)

    def record_night(self, result: NightRunResult) -> None:
        self.night_results[result.night] = result

    @property
    def total_nights(self) -> int:
        return len(self.night_results)

    @property
    def all_outcomes(self) -> list[DeliveryOutcome]:
        return [o for nr in self.night_results.values() for o in nr.outcomes]

    @property
    def total_deliveries(self) -> int:
        return len(self.all_outcomes)

    @property
    def passed_deliveries(self) -> int:
        return sum(1 for o in self.all_outcomes if o.passed)

    @property
    def failed_deliveries(self) -> int:
        return sum(1 for o in self.all_outcomes if not o.passed)

    @property
    def http_status_mismatches(self) -> int:
        return sum(1 for o in self.all_outcomes if o.status_mismatch)

    @property
    def response_body_mismatches(self) -> int:
        return sum(1 for o in self.all_outcomes if o.body_mismatch)

    @property
    def concurrency_failures(self) -> int:
        return sum(1 for o in self.all_outcomes if o.is_concurrency_failure)

    @property
    def replay_failures(self) -> int:
        return sum(1 for o in self.all_outcomes if o.replay_mismatch)

    @property
    def failed_ids_by_night(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for night_name, nr in self.night_results.items():
            failed_ids = [o.delivery_id for o in nr.failed_outcomes]
            if failed_ids:
                grouped[night_name] = failed_ids
        return grouped

    def format_summary(self) -> str:
        lines = [
            "======================================================================",
            "Night Watch Extra Practice Suite — Execution Summary",
            "======================================================================",
            f"Total nights             : {self.total_nights}",
            f"Total deliveries         : {self.total_deliveries}",
            f"Passed deliveries        : {self.passed_deliveries}",
            f"Failed deliveries        : {self.failed_deliveries}",
            f"HTTP status mismatches   : {self.http_status_mismatches}",
            f"Response body mismatches : {self.response_body_mismatches}",
            f"Concurrency failures     : {self.concurrency_failures}",
            f"Replay failures          : {self.replay_failures}",
        ]
        failed_map = self.failed_ids_by_night
        if not failed_map:
            lines.append("Failed delivery IDs      : None (0 failures)")
        else:
            lines.append("Failed delivery IDs grouped by night:")
            for night_name, ids in failed_map.items():
                lines.append(f"  - {night_name}: {', '.join(ids)}")
            lines.append("----------------------------------------------------------------------")
            lines.append("Failure Diagnostics:")
            for nr in self.night_results.values():
                for outcome in nr.failed_outcomes:
                    lines.append(outcome.format_debug_report())
        lines.append("======================================================================")
        return "\n".join(lines)


def evaluate_delivery_response(
    *,
    night_name: str,
    delivery: dict[str, Any],
    actual_status: int,
    actual_body: Any,
    recorded_responses: dict[str, tuple[int, Any]],
) -> DeliveryOutcome:
    """Validate one delivery's HTTP status, response schema/types, facts, and replay_of contract."""
    delivery_id: str = delivery["id"]
    check_desc: str = delivery.get("check", "")
    group: str | None = delivery.get("group")
    replay_of: str | None = delivery.get("replay_of")
    expected_status: int = delivery["status"]
    expected_body: dict[str, Any] = delivery["body"]

    status_mismatch = False
    body_mismatch = False
    replay_mismatch = False
    reasons: list[str] = []

    if actual_status != expected_status:
        status_mismatch = True
        reasons.append(f"HTTP status {actual_status} != expected {expected_status}")

    if type(actual_body) is not dict:
        body_mismatch = True
        reasons.append(f"Response body is not a JSON object: {actual_body!r}")
    else:
        # 1. Error responses: exact {"error": "<CODE>"}
        if "error" in expected_body:
            if not strict_json_equal(actual_body, expected_body):
                body_mismatch = True
                reasons.append(
                    f"Error body mismatch: got {actual_body!r}, expected {expected_body!r}"
                )

        # 2. Non-money ACK responses: exact 4-field ACK object
        elif expected_body.get("decision") == "ACK":
            if set(actual_body.keys()) != _ACK_REQUIRED_KEYS or not strict_json_equal(
                actual_body, expected_body
            ):
                body_mismatch = True
                reasons.append(
                    f"ACK body mismatch: got {actual_body!r}, expected {expected_body!r}"
                )

        # 3. Money responses (APPROVE / HOLD / DECLINE)
        else:
            unknown_keys = set(actual_body.keys()) - _MONEY_ALLOWED_KEYS
            if unknown_keys:
                body_mismatch = True
                reasons.append(f"Unexpected response keys: {sorted(unknown_keys)}")

            missing_required = _MONEY_REQUIRED_NO_FACTS_KEYS - set(actual_body.keys())
            if missing_required:
                body_mismatch = True
                reasons.append(f"Missing required money response keys: {sorted(missing_required)}")

            # Verify graded scalar & array fields with strict JSON type checking
            for graded_field in (
                "decision",
                "reason_codes",
                "matched_rules",
                "actions",
                "balance_after",
            ):
                if graded_field in expected_body and graded_field in actual_body:
                    if not strict_json_equal(actual_body[graded_field], expected_body[graded_field]):
                        body_mismatch = True
                        reasons.append(
                            f"Field '{graded_field}' mismatch: actual={actual_body[graded_field]!r} "
                            f"({type(actual_body[graded_field]).__name__}) != "
                            f"expected={expected_body[graded_field]!r} "
                            f"({type(expected_body[graded_field]).__name__})"
                        )

            # Verify illustrative explanation exists and is a non-empty string (not exact-matched)
            expl = actual_body.get("explanation")
            if type(expl) is not str or not expl.strip():
                body_mismatch = True
                reasons.append(f"Field 'explanation' must be a non-empty string, got {expl!r}")

            # Verify facts dictionary when specified, and guard against spurious facts when omitted
            if "facts" in expected_body:
                if "facts" not in actual_body:
                    body_mismatch = True
                    reasons.append(
                        f"Missing 'facts' dictionary (expected {expected_body['facts']!r})"
                    )
                elif not strict_json_equal(actual_body["facts"], expected_body["facts"]):
                    body_mismatch = True
                    reasons.append(
                        f"Field 'facts' mismatch: actual={actual_body['facts']!r} != "
                        f"expected={expected_body['facts']!r}"
                    )
            else:
                event_obj = delivery.get("event") or {}
                ev_type = event_obj.get("type")
                exp_reasons = expected_body.get("reason_codes") or []
                is_pre_rule_exit = (ev_type in _MONEY_IN_TYPES) or any(
                    r in _STEP_2_3_SYSTEM_REASONS for r in exp_reasons
                )
                if is_pre_rule_exit and "facts" in actual_body:
                    body_mismatch = True
                    reasons.append(
                        f"Pre-rule pipeline response must omit 'facts', got {actual_body['facts']!r}"
                    )
                elif not is_pre_rule_exit and actual_body.get("facts", {}) != {}:
                    body_mismatch = True
                    reasons.append(
                        f"Expected no graded facts, but response returned {actual_body['facts']!r}"
                    )

    # 4. replay_of: require complete reproduction of the referenced original delivery's reply
    #    (including identical HTTP status, identical facts, and identical explanation string!)
    if replay_of is not None:
        if replay_of not in recorded_responses:
            replay_mismatch = True
            reasons.append(
                f"replay_of target '{replay_of}' was not recorded prior to evaluation"
            )
        else:
            orig_status, orig_body = recorded_responses[replay_of]
            if actual_status != orig_status or not strict_json_equal(actual_body, orig_body):
                replay_mismatch = True
                reasons.append(
                    f"replay_of '{replay_of}' did not reproduce exact original response: "
                    f"got ({actual_status}, {actual_body!r}) vs original ({orig_status}, {orig_body!r})"
                )

    return DeliveryOutcome(
        night=night_name,
        delivery_id=delivery_id,
        check=check_desc,
        group=group,
        replay_of=replay_of,
        expected_status=expected_status,
        expected_body=expected_body,
        actual_status=actual_status,
        actual_body=actual_body,
        status_mismatch=status_mismatch,
        body_mismatch=body_mismatch,
        replay_mismatch=replay_mismatch,
        reasons=tuple(reasons),
    )


async def _send_single_delivery(
    client: httpx.AsyncClient,
    delivery: dict[str, Any],
    *,
    apply_delay_ms: bool = True,
) -> tuple[str, int, Any]:
    """Send either `event` (JSON) or `raw_body` (raw UTF-8 bytes) without leaking test metadata."""
    delay_ms = delivery.get("delay_ms") or 0
    if apply_delay_ms and delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000.0)

    if delivery.get("raw_body") is not None:
        resp = await client.post(
            "/decide",
            content=delivery["raw_body"].encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    else:
        resp = await client.post("/decide", json=delivery["event"])

    try:
        parsed_body: Any = resp.json()
    except ValueError:
        parsed_body = resp.text

    return delivery["id"], resp.status_code, parsed_body


async def execute_practice_night(
    night_spec: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> NightRunResult:
    """
    Execute all deliveries of a single practice night in order, submitting any consecutive
    deliveries sharing a `group` concurrently while honoring `pause_before_ms` and `delay_ms`.
    When `client` is None, creates a completely isolated FastAPI app and InMemorySessionStore.
    """
    night_name: str = night_spec["night"]
    deliveries: list[dict[str, Any]] = night_spec["deliveries"]
    result = NightRunResult(night=night_name)
    recorded_responses: dict[str, tuple[int, Any]] = {}

    async def _run_with_client(ac: httpx.AsyncClient) -> None:
        idx = 0
        total = len(deliveries)
        while idx < total:
            current = deliveries[idx]
            pause_ms = current.get("pause_before_ms") or 0
            if pause_ms > 0:
                await asyncio.sleep(pause_ms / 1000.0)

            grp = current.get("group")
            if grp is None:
                d_id, status_code, body = await _send_single_delivery(ac, current)
                recorded_responses[d_id] = (status_code, body)
                result.outcomes.append(
                    evaluate_delivery_response(
                        night_name=night_name,
                        delivery=current,
                        actual_status=status_code,
                        actual_body=body,
                        recorded_responses=recorded_responses,
                    )
                )
                idx += 1
            else:
                batch: list[dict[str, Any]] = []
                while idx < total and deliveries[idx].get("group") == grp:
                    batch.append(deliveries[idx])
                    idx += 1

                # Launch all deliveries in the group concurrently as independent tasks
                tasks = [
                    asyncio.create_task(_send_single_delivery(ac, item, apply_delay_ms=True))
                    for item in batch
                ]
                completed = await asyncio.gather(*tasks)
                by_id: dict[str, tuple[int, Any]] = {
                    d_id: (status_code, body) for d_id, status_code, body in completed
                }

                # Populate recorded_responses for all group members first so in-group replay_of
                # (e.g. RUSH-003 replaying RUSH-002) never depends on response arrival order.
                recorded_responses.update(by_id)

                for item in batch:
                    item_status, item_body = by_id[item["id"]]
                    result.outcomes.append(
                        evaluate_delivery_response(
                            night_name=night_name,
                            delivery=item,
                            actual_status=item_status,
                            actual_body=item_body,
                            recorded_responses=recorded_responses,
                        )
                    )

    if client is not None:
        await _run_with_client(client)
    else:
        isolated_app = create_app(
            session_store=InMemorySessionStore(),
            clock=RealMonotonicClock(),
        )
        transport = httpx.ASGITransport(app=isolated_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            await _run_with_client(ac)

    return result


async def execute_full_extra_suite() -> SuiteSummaryReport:
    """Programmatic runner executing all 59 nights in isolated app stores and returning the report."""
    report = SuiteSummaryReport()
    for night_spec in EXTRA_PRACTICE_SUITE["nights"]:
        night_res = await execute_practice_night(night_spec)
        report.record_night(night_res)
    return report


# ---------------------------------------------------------------------------
# Pytest Fixtures & Parametrized Test Suite
# ---------------------------------------------------------------------------

_SESSION_REPORT = SuiteSummaryReport()


@pytest.fixture(scope="module")
def extra_suite_report() -> SuiteSummaryReport:
    return _SESSION_REPORT


def test_extra_practice_fixture_metadata_integrity() -> None:
    """Verify the loaded Night_Watch_Extra_Tests.json matches expected 59-night / 503-request inventory."""
    assert EXTRA_PRACTICE_SUITE["format_version"] == 1
    nights = EXTRA_PRACTICE_SUITE["nights"]
    assert len(nights) == 59
    total_deliveries = sum(len(n["deliveries"]) for n in nights)
    assert total_deliveries == 503


@pytest.mark.parametrize(
    "night_spec",
    EXTRA_PRACTICE_SUITE["nights"],
    ids=lambda n: n["night"],
)
def test_extra_practice_night(
    night_spec: dict[str, Any],
    extra_suite_report: SuiteSummaryReport,
) -> None:
    """Execute one practice night in a completely isolated FastAPI & SessionStore instance."""
    night_result = asyncio.run(execute_practice_night(night_spec))
    extra_suite_report.record_night(night_result)

    if not night_result.passed:
        debug_blocks = "\n\n".join(
            outcome.format_debug_report() for outcome in night_result.failed_outcomes
        )
        pytest.fail(
            f"Practice night '{night_result.night}' had "
            f"{len(night_result.failed_outcomes)}/{night_result.total_deliveries} "
            f"failed deliveries:\n\n{debug_blocks}"
        )


def test_extra_practice_concurrent_cross_session_isolation() -> None:
    """
    Run multiple stateful nights sharing identical account IDs (A-701, A-702, A-703) concurrently
    against ONE shared FastAPI & InMemorySessionStore instance to prove zero cross-session leakage
    of balances, sequences, historical features, idempotency records, rules, holds, or freezes.
    """
    target_names = {"LEDGER", "ANALYST", "FREEZE", "MEMO", "BUILTINS", "F01", "F17", "F48"}
    selected_nights = [
        n for n in EXTRA_PRACTICE_SUITE["nights"] if n["night"] in target_names
    ]
    assert len(selected_nights) == len(target_names)

    async def _run_concurrent_sessions() -> list[NightRunResult]:
        shared_app = create_app(
            session_store=InMemorySessionStore(),
            clock=RealMonotonicClock(),
        )
        transport = httpx.ASGITransport(app=shared_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as shared_client:
            return list(
                await asyncio.gather(
                    *(
                        execute_practice_night(ns, client=shared_client)
                        for ns in selected_nights
                    )
                )
            )

    results = asyncio.run(_run_concurrent_sessions())
    failures = [o.format_debug_report() for r in results for o in r.failed_outcomes]
    assert not failures, "Cross-session isolation failures:\n\n" + "\n\n".join(failures)


def test_zz_extra_practice_suite_summary(extra_suite_report: SuiteSummaryReport) -> None:
    """Emit and verify the complete 59-night / 503-delivery suite summary after parametrized nights run."""
    summary_text = extra_suite_report.format_summary()
    print("\n" + summary_text)

    if extra_suite_report.total_nights == 59:
        assert extra_suite_report.total_deliveries == 503
        assert extra_suite_report.failed_deliveries == 0, summary_text
        assert extra_suite_report.http_status_mismatches == 0
        assert extra_suite_report.response_body_mismatches == 0
        assert extra_suite_report.concurrency_failures == 0
        assert extra_suite_report.replay_failures == 0


if __name__ == "__main__":
    final_report = asyncio.run(execute_full_extra_suite())
    print(final_report.format_summary())
    raise SystemExit(0 if final_report.failed_deliveries == 0 else 1)
