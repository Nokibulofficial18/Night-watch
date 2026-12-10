"""FastAPI application factory and global exception contract for Night Watch."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.domain.constants import ErrorCode
from app.domain.dispatcher import ExecutionHook, SessionEventDispatcher
from app.domain.errors import NightWatchError
from app.domain.features import FactFeatureEngine
from app.domain.sequencer import ClockProtocol, RealMonotonicClock
from app.domain.transaction_processor import RuleEvaluatorProtocol, TransactionProcessor
from app.rules.compiler import DeterministicRuleCompiler
from app.rules.evaluator import AstRuleEvaluator
from app.storage.base import RuleCompilerProtocol, SessionStore
from app.storage.memory import InMemorySessionStore


def create_app(
    *,
    session_store: SessionStore | None = None,
    rule_compiler: RuleCompilerProtocol | None = None,
    rule_evaluator: RuleEvaluatorProtocol | None = None,
    clock: ClockProtocol | None = None,
    before_execute_hook: ExecutionHook | None = None,
) -> FastAPI:
    """Create a configured Night Watch FastAPI instance with isolated dependencies."""
    application = FastAPI(
        title="Night Watch",
        version="0.5.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    resolved_store = session_store if session_store is not None else InMemorySessionStore()
    resolved_compiler = (
        rule_compiler if rule_compiler is not None else DeterministicRuleCompiler()
    )
    resolved_clock = clock if clock is not None else RealMonotonicClock()
    feature_engine = FactFeatureEngine()
    resolved_evaluator = (
        rule_evaluator
        if rule_evaluator is not None
        else AstRuleEvaluator(feature_engine=feature_engine)
    )
    tx_processor = TransactionProcessor(rule_evaluator=resolved_evaluator)

    application.state.session_store = resolved_store
    application.state.rule_compiler = resolved_compiler
    application.state.rule_evaluator = resolved_evaluator
    application.state.clock = resolved_clock
    application.state.feature_engine = feature_engine
    application.state.transaction_processor = tx_processor
    application.state.dispatcher = SessionEventDispatcher(
        session_store=resolved_store,
        rule_compiler=resolved_compiler,
        clock=resolved_clock,
        transaction_processor=tx_processor,
        before_execute_hook=before_execute_hook,
    )

    @application.exception_handler(NightWatchError)
    async def handle_night_watch_error(
        _request: Request, exc: NightWatchError
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @application.exception_handler(RequestValidationError)
    async def handle_fastapi_validation_error(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        # Safety net: never allow FastAPI's built-in HTTP 422 validation error to escape.
        fallback = NightWatchError(ErrorCode.INVALID_FIELD)
        return JSONResponse(status_code=fallback.status_code, content=fallback.to_body())

    application.include_router(router)
    return application


app = create_app()
