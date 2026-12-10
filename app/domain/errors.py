"""Exact HTTP 400, 409, and 422 error contract (Problem Statement §5.1, §8.4, Rule Language §1.8)."""

from app.domain.constants import COMPILABLE_EVENT_TYPES, ErrorCode, EventType

ERROR_STATUS_MAP: dict[ErrorCode, int] = {
    ErrorCode.MALFORMED_JSON: 400,
    ErrorCode.MISSING_FIELD: 400,
    ErrorCode.INVALID_FIELD: 400,
    ErrorCode.UNKNOWN_TYPE: 400,
    ErrorCode.UNKNOWN_SESSION: 400,
    ErrorCode.UNKNOWN_ACCOUNT: 400,
    ErrorCode.PAYLOAD_MISMATCH: 409,
    ErrorCode.STALE_SEQ: 409,
    ErrorCode.COMPILATION_FAILED: 422,
}


class NightWatchError(Exception):
    """Domain exception serialized directly to {"error": "<CODE>"} with its mandated HTTP status."""

    def __init__(
        self,
        error_code: ErrorCode,
        detail: str | None = None,
        *,
        event_type: EventType | str | None = None,
    ) -> None:
        if error_code == ErrorCode.COMPILATION_FAILED and event_type is not None:
            resolved_type = (
                event_type if isinstance(event_type, EventType) else EventType(event_type)
            )
            if resolved_type not in COMPILABLE_EVENT_TYPES:
                raise ValueError(
                    f"HTTP 422 COMPILATION_FAILED is forbidden on event type {resolved_type.value}"
                )
        self.error_code: ErrorCode = error_code
        self.status_code: int = ERROR_STATUS_MAP[error_code]
        self.detail: str | None = detail
        super().__init__(detail or error_code.value)

    def to_body(self) -> dict[str, str]:
        """Return the exact wire error body mandated by Problem Statement §8.4."""
        return {"error": self.error_code.value}


class CompilationFailedError(Exception):
    """Raised by the rule compiler when a ruleset text has genuinely invalid grammar."""
