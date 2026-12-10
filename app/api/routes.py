"""GET /health and POST /decide endpoints (Problem Statement §5)."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.domain.dispatcher import SessionEventDispatcher
from app.validation.validator import parse_and_validate_raw_event

router = APIRouter()


@router.get("/health")
async def health_check() -> dict[str, str]:
    """Readiness probe (Problem Statement §5): HTTP 200 {"status": "ok"}."""
    return {"status": "ok"}


@router.post("/decide")
async def decide_event(request: Request) -> JSONResponse:
    """
    Process a single banking night event synchronously (Problem Statement §5, §7, §8).
    Raw bytes are parsed explicitly so FastAPI never leaks a built-in 422 validation error;
    all sequencing, buffering, timeout, and idempotency logic lives in the domain layer.
    """
    raw_body = await request.body()
    event = parse_and_validate_raw_event(raw_body)

    dispatcher: SessionEventDispatcher = request.app.state.dispatcher
    status_code, response_body = await dispatcher.handle_event(event)
    return JSONResponse(status_code=status_code, content=response_body)
