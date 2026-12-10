"""Official constants and enumerations from Night Watch Problem Statement & Rule Language."""

from enum import StrEnum


class EventType(StrEnum):
    """All 15 official event types defined in Problem Statement §7.3 (pages 8-9)."""

    # Control / Lifecycle events (3)
    SESSION_START = "SESSION_START"
    RULES_UPDATE = "RULES_UPDATE"
    SESSION_END = "SESSION_END"

    # Customer telemetry / history ACK events (5)
    LOGIN = "LOGIN"
    SIM_SWAP = "SIM_SWAP"
    DEVICE_CHANGE = "DEVICE_CHANGE"
    PASSWORD_RESET = "PASSWORD_RESET"
    BENEFICIARY_ADD = "BENEFICIARY_ADD"

    # Analyst resolution ACK event (1)
    ANALYST_VERDICT = "ANALYST_VERDICT"

    # Money-in events (2)
    SALARY_CREDIT = "SALARY_CREDIT"
    REMITTANCE_IN = "REMITTANCE_IN"

    # Money-out events (4)
    TRANSFER = "TRANSFER"
    MFS_CASHOUT = "MFS_CASHOUT"
    CARD_TXN = "CARD_TXN"
    BILL_PAY = "BILL_PAY"


ALL_EVENT_TYPES: frozenset[str] = frozenset(e.value for e in EventType)

MONEY_IN_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.SALARY_CREDIT,
        EventType.REMITTANCE_IN,
    }
)

MONEY_OUT_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.TRANSFER,
        EventType.MFS_CASHOUT,
        EventType.CARD_TXN,
        EventType.BILL_PAY,
    }
)

MONEY_EVENT_TYPES: frozenset[EventType] = MONEY_IN_EVENT_TYPES | MONEY_OUT_EVENT_TYPES

NON_MONEY_EVENT_TYPES: frozenset[EventType] = frozenset(
    e for e in EventType if e not in MONEY_EVENT_TYPES
)

COMPILABLE_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.SESSION_START,
        EventType.RULES_UPDATE,
    }
)


class Rail(StrEnum):
    """Transfer rails (Problem Statement §7.4)."""

    NPSB = "NPSB"
    BEFTN = "BEFTN"
    RTGS = "RTGS"
    INTERNAL = "INTERNAL"


class EntryMode(StrEnum):
    """Card payment entry modes (Problem Statement §7.4)."""

    ONLINE = "ONLINE"
    POS = "POS"


class Verdict(StrEnum):
    """Analyst verdicts (Problem Statement §7.4)."""

    FRAUD = "FRAUD"
    LEGIT = "LEGIT"


class CustomerSegment(StrEnum):
    """Customer segments (Problem Statement §7.5)."""

    STUDENT = "STUDENT"
    SALARIED = "SALARIED"
    BUSINESS = "BUSINESS"
    ELDERLY = "ELDERLY"
    EXPAT_FAMILY = "EXPAT_FAMILY"
    GENERAL = "GENERAL"


class AgeBand(StrEnum):
    """Customer age bands (Problem Statement §7.5)."""

    AGE_18_25 = "18-25"
    AGE_26_35 = "26-35"
    AGE_36_45 = "36-45"
    AGE_46_59 = "46-59"
    AGE_60_PLUS = "60+"


class Decision(StrEnum):
    """Response decision values (Problem Statement §8.1, §8.2)."""

    APPROVE = "APPROVE"
    HOLD = "HOLD"
    DECLINE = "DECLINE"
    ACK = "ACK"


class RuleDecision(StrEnum):
    """Decisions permitted inside a ruleset default or compiled rule (Rule Language §1.2)."""

    APPROVE = "APPROVE"
    HOLD = "HOLD"
    DECLINE = "DECLINE"


class FraudFamilyReason(StrEnum):
    """Reason codes permitted in rulesets and rule outcomes (Problem Statement §8.3, Rule Language §1.2)."""

    ACCOUNT_TAKEOVER = "ACCOUNT_TAKEOVER"
    MULE_ACTIVITY = "MULE_ACTIVITY"
    SOCIAL_ENGINEERING_SCAM = "SOCIAL_ENGINEERING_SCAM"
    CARD_TESTING = "CARD_TESTING"
    DORMANT_REACTIVATION = "DORMANT_REACTIVATION"
    NONE = "NONE"


class SystemReasonCode(StrEnum):
    """System reason codes set exclusively by the decision pipeline (Problem Statement §8.3)."""

    ACCOUNT_FROZEN = "ACCOUNT_FROZEN"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
    HOLD_CAPACITY_EXCEEDED = "HOLD_CAPACITY_EXCEEDED"


class ErrorCode(StrEnum):
    """Official HTTP error codes (Problem Statement §8.4)."""

    # HTTP 400
    MALFORMED_JSON = "MALFORMED_JSON"
    MISSING_FIELD = "MISSING_FIELD"
    INVALID_FIELD = "INVALID_FIELD"
    UNKNOWN_TYPE = "UNKNOWN_TYPE"
    UNKNOWN_SESSION = "UNKNOWN_SESSION"
    UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"

    # HTTP 409
    PAYLOAD_MISMATCH = "PAYLOAD_MISMATCH"
    STALE_SEQ = "STALE_SEQ"

    # HTTP 422
    COMPILATION_FAILED = "COMPILATION_FAILED"


CANONICAL_ACK_RESPONSE: dict[str, object] = {
    "decision": Decision.ACK.value,
    "reason_codes": [FraudFamilyReason.NONE.value],
    "matched_rules": [],
    "actions": [],
}
