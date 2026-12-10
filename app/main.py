"""FastAPI application factory and global exception contract for Night Watch."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import os
import sys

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

APP_VERSION = "1.0.0"

logger = logging.getLogger("night_watch")
_configured_level = os.getenv("LOG_LEVEL", "INFO").upper()
logger.setLevel(getattr(logging, _configured_level, logging.INFO))
if not logger.handlers:
    _stream_handler = logging.StreamHandler(sys.stdout)
    _stream_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    )
    logger.addHandler(_stream_handler)
logger.propagate = False


@asynccontextmanager
async def _lifespan(_application: FastAPI) -> AsyncIterator[None]:
    """Emit non-sensitive startup and shutdown lifecycle markers to stdout logs."""
    bound_port = os.getenv("PORT", "local")
    logger.info(
        "Night Watch v%s starting (storage=in-memory, workers=1, port=%s)",
        APP_VERSION,
        bound_port,
    )
    yield
    logger.info("Night Watch v%s shutting down", APP_VERSION)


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
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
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
        if exc.status_code == 422:
            logger.warning("Rule compilation failed (422 COMPILATION_FAILED): %s", exc.detail)
        else:
            logger.debug("Request rejected (%s %s)", exc.status_code, exc.error_code.value)
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @application.exception_handler(RequestValidationError)
    async def handle_fastapi_validation_error(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        # Safety net: never allow FastAPI's built-in HTTP 422 validation error to escape.
        fallback = NightWatchError(ErrorCode.INVALID_FIELD)
        return JSONResponse(status_code=fallback.status_code, content=fallback.to_body())

    @application.exception_handler(Exception)
    async def handle_unexpected_server_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        # Guarantee JSON body even on unexpected runtime errors (Problem Statement §5.1).
        # Never log request bodies, headers, credentials, or sensitive banking fields.
        logger.exception(
            "Unhandled exception on %s %s (%s)",
            request.method,
            request.url.path,
            type(exc).__name__,
        )
        return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})

    application.include_router(router)
    return application


app = create_app()
