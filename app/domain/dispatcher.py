"""Domain event dispatcher bridging validated events, SessionStore, SessionSequencer, and TransactionProcessor."""

import copy
import inspect
from typing import Any, Awaitable, Callable

from app.domain.constants import (
    CANONICAL_ACK_RESPONSE,
    MONEY_IN_EVENT_TYPES,
    MONEY_OUT_EVENT_TYPES,
    ErrorCode,
    EventType,
)
from app.domain.errors import CompilationFailedError, NightWatchError
from app.domain.sequencer import ClockProtocol
from app.domain.transaction_processor import RuleEvaluatorProtocol, TransactionProcessor
from app.schemas.events import (
    AnalystVerdictEvent,
    AnyEvent,
    BillPayEvent,
    CardTxnEvent,
    MfsCashoutEvent,
    RemittanceInEvent,
    RulesUpdateEvent,
    SalaryCreditEvent,
    SessionEndEvent,
    SessionStartEvent,
    TransferEvent,
)
from app.storage.base import RuleCompilerProtocol, SessionState, SessionStore
from app.validation.validator import validate_known_accounts

ExecutionHook = Callable[[SessionState, AnyEvent], Awaitable[None] | None]


class SessionEventDispatcher:
    """
    Coordinates session lookup, Stage 2 account checks, per-session sequencing,
    and single-writer event execution completely separate from FastAPI HTTP objects.
    """

    def __init__(
        self,
        *,
        session_store: SessionStore,
        rule_compiler: RuleCompilerProtocol,
        clock: ClockProtocol,
        transaction_processor: TransactionProcessor | None = None,
        rule_evaluator: RuleEvaluatorProtocol | None = None,
        before_execute_hook: ExecutionHook | None = None,
    ) -> None:
        self._store = session_store
        self._compiler = rule_compiler
        self._clock = clock
        self._tx_processor = (
            transaction_processor
            if transaction_processor is not None
            else TransactionProcessor(rule_evaluator=rule_evaluator)
        )
        self._before_execute_hook = before_execute_hook

    async def handle_event(self, event: AnyEvent) -> tuple[int, dict[str, Any]]:
        """Process a Stage-1-validated event and return (http_status_code, response_body)."""
        if isinstance(event, SessionStartEvent):
            return await self._handle_session_start(event)

        session = await self._store.get_session(event.session_id)
        if session is None:
            raise NightWatchError(
                ErrorCode.UNKNOWN_SESSION,
                f"Session '{event.session_id}' has not had SESSION_START",
            )

        # Stage 2 account checks run before sequencer buffering/consumption (Problem Statement §8.4).
        validate_known_accounts(event, session.account_ids)

        return await session.sequencer.submit(
            event,
            lambda ev: self._execute_session_event(session, ev),
        )

    async def _handle_session_start(
        self,
        event: SessionStartEvent,
    ) -> tuple[int, dict[str, Any]]:
        session = await self._store.get_or_create_bootstrap_session(
            event.session_id,
            event.config,
            clock=self._clock,
        )
        try:
            return await session.sequencer.submit(
                event,
                lambda ev: self._execute_session_start(session, ev),
            )
        except BaseException:
            await self._store.discard_uninitialized_session(event.session_id, session)
            raise

    async def _maybe_run_hook(self, session: SessionState, event: AnyEvent) -> None:
        if self._before_execute_hook is not None:
            res = self._before_execute_hook(session, event)
            if inspect.isawaitable(res):
                await res

    async def _execute_session_start(
        self,
        session: SessionState,
        event: AnyEvent,
    ) -> tuple[int, dict[str, Any]]:
        assert isinstance(event, SessionStartEvent)
        await self._maybe_run_hook(session, event)
        try:
            compiled = self._compiler.compile_ruleset(event.config.rules)
            if inspect.isawaitable(compiled):
                compiled = await compiled
        except CompilationFailedError as exc:
            # Rule Language §1.8: failed SESSION_START creates the session with config & accounts,
            # no active rules (fallback default applies), consumes seq=1, and returns 422.
            session.active_raw_ruleset = None
            session.compiled_ruleset = None
            session.is_initialized = True
            raise NightWatchError(
                ErrorCode.COMPILATION_FAILED,
                str(exc),
                event_type=EventType.SESSION_START,
            ) from exc

        session.active_raw_ruleset = event.config.rules
        session.compiled_ruleset = compiled
        session.is_initialized = True
        return 200, copy.deepcopy(CANONICAL_ACK_RESPONSE)

    async def _execute_session_event(
        self,
        session: SessionState,
        event: AnyEvent,
    ) -> tuple[int, dict[str, Any]]:
        await self._maybe_run_hook(session, event)

        if isinstance(event, RulesUpdateEvent):
            try:
                compiled = self._compiler.compile_ruleset(event.rules)
                if inspect.isawaitable(compiled):
                    compiled = await compiled
            except CompilationFailedError as exc:
                # Rule Language §1.8: previous ruleset stays in force; event consumes seq and returns 422.
                raise NightWatchError(
                    ErrorCode.COMPILATION_FAILED,
                    str(exc),
                    event_type=EventType.RULES_UPDATE,
                ) from exc

            session.active_raw_ruleset = event.rules
            session.compiled_ruleset = compiled
            return 200, copy.deepcopy(CANONICAL_ACK_RESPONSE)

        if isinstance(event, SessionEndEvent):
            session.ended = True
            return 200, copy.deepcopy(CANONICAL_ACK_RESPONSE)

        if isinstance(event, AnalystVerdictEvent):
            return 200, self._tx_processor.process_analyst_verdict(session, event)

        if event.type in MONEY_IN_EVENT_TYPES or event.type in MONEY_OUT_EVENT_TYPES:
            assert isinstance(
                event,
                (
                    SalaryCreditEvent,
                    RemittanceInEvent,
                    TransferEvent,
                    MfsCashoutEvent,
                    CardTxnEvent,
                    BillPayEvent,
                ),
            )
            return 200, self._tx_processor.process_money_event(session, event)

        # Remaining 5 non-money telemetry ACK event types (LOGIN, SIM_SWAP,
        # DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD).
        session.history.append(event)
        return 200, copy.deepcopy(CANONICAL_ACK_RESPONSE)
