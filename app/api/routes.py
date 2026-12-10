"""GET /health and POST /decide endpoints (Problem Statement §5)."""

import copy
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.domain.constants import (
    CANONICAL_ACK_RESPONSE,
    MONEY_IN_EVENT_TYPES,
    MONEY_OUT_EVENT_TYPES,
    Decision,
    ErrorCode,
    EventType,
)
from app.domain.errors import CompilationFailedError, NightWatchError
from app.schemas.events import (
    MoneyDecisionResponseModel,
    RulesUpdateEvent,
    SessionEndEvent,
    SessionStartEvent,
)
from app.storage.base import RuleCompilerProtocol, SessionState, SessionStore
from app.validation.validator import parse_and_validate_raw_event, validate_known_accounts

router = APIRouter()


@router.get("/health")
async def health_check() -> dict[str, str]:
    """Readiness probe (Problem Statement §5): HTTP 200 {"status": "ok"}."""
    return {"status": "ok"}


@router.post("/decide")
async def decide_event(request: Request) -> JSONResponse:
    """
    Process a single banking night event synchronously (Problem Statement §5, §7, §8).
    Raw bytes are parsed explicitly so FastAPI never leaks a built-in 422 validation error.
    """
    raw_body = await request.body()
    event = parse_and_validate_raw_event(raw_body)
    fingerprint = event.canonical_fingerprint()

    store: SessionStore = request.app.state.session_store
    compiler: RuleCompilerProtocol = request.app.state.rule_compiler

    session_lock = await store.get_session_lock(event.session_id)
    async with session_lock:
        existing_session = await store.get_session(event.session_id)

        if isinstance(event, SessionStartEvent):
            if existing_session is not None and 1 in existing_session.stored_outcomes:
                stored = existing_session.stored_outcomes[1]
                if stored.canonical_fingerprint == fingerprint:
                    return JSONResponse(
                        status_code=stored.status_code,
                        content=copy.deepcopy(stored.body),
                    )
                raise NightWatchError(
                    ErrorCode.PAYLOAD_MISMATCH,
                    "SESSION_START seq=1 already exists with a different payload",
                )

            try:
                compiled_rules = compiler.compile_ruleset(event.config.rules)
            except CompilationFailedError as exc:
                # Rule Language §1.8: failed SESSION_START creates night with config & accounts,
                # no rules (fallback default applies), takes seq=1's turn, and returns 422.
                failed_error = NightWatchError(
                    ErrorCode.COMPILATION_FAILED,
                    str(exc),
                    event_type=EventType.SESSION_START,
                )
                session = SessionState.from_session_start(
                    session_id=event.session_id,
                    config=event.config,
                    active_raw_ruleset=None,
                    compiled_ruleset=None,
                )
                session.record_outcome(
                    seq=1,
                    canonical_fingerprint=fingerprint,
                    status_code=failed_error.status_code,
                    body=failed_error.to_body(),
                )
                await store.save_session(session)
                return JSONResponse(
                    status_code=failed_error.status_code,
                    content=failed_error.to_body(),
                )

            session = SessionState.from_session_start(
                session_id=event.session_id,
                config=event.config,
                active_raw_ruleset=event.config.rules,
                compiled_ruleset=compiled_rules,
            )
            ack_body = copy.deepcopy(CANONICAL_ACK_RESPONSE)
            session.record_outcome(
                seq=1,
                canonical_fingerprint=fingerprint,
                status_code=200,
                body=ack_body,
            )
            await store.save_session(session)
            return JSONResponse(status_code=200, content=ack_body)

        # All non-SESSION_START events require an initialized session (Problem Statement §8.4).
        if existing_session is None:
            raise NightWatchError(
                ErrorCode.UNKNOWN_SESSION,
                f"Session '{event.session_id}' has not had SESSION_START",
            )

        # Stage 2 account existence checks run before seq storage/consumption (§8.4).
        validate_known_accounts(event, existing_session.account_ids)

        # Baseline duplicate / conflict / stale checks (expanded with OOO buffer in Phase 2).
        if event.seq in existing_session.stored_outcomes:
            stored = existing_session.stored_outcomes[event.seq]
            if stored.canonical_fingerprint == fingerprint:
                return JSONResponse(
                    status_code=stored.status_code,
                    content=copy.deepcopy(stored.body),
                )
            raise NightWatchError(
                ErrorCode.PAYLOAD_MISMATCH,
                f"seq={event.seq} already processed with a different payload",
            )

        if event.seq < existing_session.next_expected_seq:
            raise NightWatchError(
                ErrorCode.STALE_SEQ,
                f"Night already moved past seq={event.seq}",
            )

        if isinstance(event, RulesUpdateEvent):
            try:
                compiled_rules = compiler.compile_ruleset(event.rules)
            except CompilationFailedError as exc:
                # Rule Language §1.8: previous ruleset stays in force; event takes seq's turn.
                failed_error = NightWatchError(
                    ErrorCode.COMPILATION_FAILED,
                    str(exc),
                    event_type=EventType.RULES_UPDATE,
                )
                existing_session.record_outcome(
                    seq=event.seq,
                    canonical_fingerprint=fingerprint,
                    status_code=failed_error.status_code,
                    body=failed_error.to_body(),
                )
                return JSONResponse(
                    status_code=failed_error.status_code,
                    content=failed_error.to_body(),
                )

            existing_session.active_raw_ruleset = event.rules
            existing_session.compiled_ruleset = compiled_rules
            ack_body = copy.deepcopy(CANONICAL_ACK_RESPONSE)
            existing_session.record_outcome(
                seq=event.seq,
                canonical_fingerprint=fingerprint,
                status_code=200,
                body=ack_body,
            )
            return JSONResponse(status_code=200, content=ack_body)

        if isinstance(event, SessionEndEvent):
            existing_session.ended = True
            ack_body = copy.deepcopy(CANONICAL_ACK_RESPONSE)
            existing_session.record_outcome(
                seq=event.seq,
                canonical_fingerprint=fingerprint,
                status_code=200,
                body=ack_body,
            )
            return JSONResponse(status_code=200, content=ack_body)

        # Phase 1 money-event structural response hook (full 7-step ledger & rule engine added in Phases 3-5).
        if event.type in MONEY_IN_EVENT_TYPES or event.type in MONEY_OUT_EVENT_TYPES:
            account_id = getattr(event, "account_id")
            account = existing_session.accounts[account_id]
            response_body = _build_phase1_money_placeholder(event, account.available_balance)
            existing_session.history.append(event)
            existing_session.record_outcome(
                seq=event.seq,
                canonical_fingerprint=fingerprint,
                status_code=200,
                body=response_body,
            )
            return JSONResponse(status_code=200, content=response_body)

        # Remaining 6 non-money ACK event types (LOGIN, SIM_SWAP, DEVICE_CHANGE,
        # PASSWORD_RESET, BENEFICIARY_ADD, ANALYST_VERDICT).
        existing_session.history.append(event)
        ack_body = copy.deepcopy(CANONICAL_ACK_RESPONSE)
        existing_session.record_outcome(
            seq=event.seq,
            canonical_fingerprint=fingerprint,
            status_code=200,
            body=ack_body,
        )
        return JSONResponse(status_code=200, content=ack_body)


def _build_phase1_money_placeholder(event: Any, current_balance: int) -> dict[str, Any]:
    """
    Phase 1 wire-valid money response placeholder prior to Phase 3 ledger & Phase 5 rule engine.
    Does not mutate ledger balances yet (Phase 3 implements atomic ledger mechanics).
    """
    is_money_in = event.type in MONEY_IN_EVENT_TYPES
    model = MoneyDecisionResponseModel(
        decision=Decision.APPROVE,
        reason_codes=["NONE"],
        matched_rules=[],
        actions=[],
        balance_after=current_balance,
        facts=None if is_money_in else {},
        explanation=f"Phase 1 schema-validated placeholder for {event.type.value}.",
    )
    return model.to_wire_dict()
