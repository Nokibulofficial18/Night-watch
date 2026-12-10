"""Strict RFC-8259 JSON parser and two-stage event/session validator (Problem Statement §7, §8.4)."""

import json
from typing import Any

from pydantic import ValidationError

from app.domain.constants import ALL_EVENT_TYPES, MONEY_EVENT_TYPES, ErrorCode, EventType, Rail
from app.domain.errors import NightWatchError
from app.schemas.events import EVENT_MODEL_BY_TYPE, AnyEvent, TransferEvent

ENVELOPE_REQUIRED_KEYS: tuple[str, ...] = (
    "session_id",
    "seq",
    "type",
    "ts",
    "received_at",
)

CUSTOMER_REQUIRED_KEYS: tuple[str, ...] = (
    "id",
    "segment",
    "age_band",
    "account_age_days",
    "last_active_days",
    "avg_monthly_out",
    "home_geo",
)

COUNTERPARTY_REQUIRED_NON_NULL_KEYS: tuple[str, ...] = (
    "account_id",
    "bank",
    "name",
)

BENEFICIARY_REQUIRED_KEYS: tuple[str, ...] = (
    "account_id",
    "bank",
    "name",
)

MERCHANT_REQUIRED_KEYS: tuple[str, ...] = (
    "id",
    "category",
    "country",
)

CONFIG_REQUIRED_KEYS: tuple[str, ...] = (
    "night_start",
    "night_end",
    "hold_capacity_per_hour",
    "gap_timeout_ms",
    "accounts",
    "rules",
)

ACCOUNT_ITEM_REQUIRED_KEYS: tuple[str, ...] = (
    "account_id",
    "customer_id",
    "balance",
)

RULESET_REQUIRED_KEYS: tuple[str, ...] = (
    "version",
    "default",
    "rules",
)

RULE_DEFAULT_REQUIRED_KEYS: tuple[str, ...] = (
    "decision",
    "reason",
)

RAW_RULE_REQUIRED_KEYS: tuple[str, ...] = (
    "id",
    "priority",
    "enabled",
    "text",
)

TOP_LEVEL_REQUIRED_BY_TYPE: dict[EventType, tuple[str, ...]] = {
    EventType.SESSION_START: ("config",),
    EventType.RULES_UPDATE: ("rules",),
    EventType.SESSION_END: (),
    EventType.LOGIN: ("customer", "device_id", "geo", "success"),
    EventType.SIM_SWAP: ("customer",),
    EventType.DEVICE_CHANGE: ("customer", "old_device_id", "new_device_id"),
    EventType.PASSWORD_RESET: ("customer", "device_id", "method"),
    EventType.BENEFICIARY_ADD: ("customer", "beneficiary"),
    EventType.ANALYST_VERDICT: ("ref_seq", "verdict"),
    EventType.SALARY_CREDIT: ("customer", "account_id", "amount", "source"),
    EventType.REMITTANCE_IN: ("customer", "account_id", "amount", "source_country"),
    EventType.TRANSFER: (
        "customer",
        "account_id",
        "amount",
        "rail",
        "device_id",
        "geo",
        "counterparty",
    ),
    EventType.MFS_CASHOUT: ("customer", "account_id", "amount", "agent_id", "geo"),
    EventType.CARD_TXN: (
        "customer",
        "account_id",
        "amount",
        "card_id",
        "merchant",
        "entry_mode",
    ),
    EventType.BILL_PAY: ("customer", "account_id", "amount", "biller_category"),
}


def _reject_nonstandard_json_constant(constant: str) -> Any:
    """Reject NaN, Infinity, and -Infinity which violate strict RFC 8259 JSON."""
    raise ValueError(f"Non-standard JSON constant is not allowed: {constant}")


def parse_raw_json_object(raw_body: bytes) -> dict[str, Any]:
    """Parse raw HTTP bytes into a top-level JSON dict or raise 400 MALFORMED_JSON."""
    if not raw_body:
        raise NightWatchError(ErrorCode.MALFORMED_JSON, "Empty request body")
    try:
        decoded = raw_body.decode("utf-8")
        parsed = json.loads(decoded, parse_constant=_reject_nonstandard_json_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise NightWatchError(ErrorCode.MALFORMED_JSON, f"Invalid JSON: {exc}") from exc

    if type(parsed) is not dict:
        raise NightWatchError(ErrorCode.MALFORMED_JSON, "Top-level JSON value must be an object")
    return parsed


def _require_non_null_keys(obj: dict[str, Any], keys: tuple[str, ...]) -> None:
    """Ensure every key in keys is present in obj and its value is not None."""
    for key in keys:
        if key not in obj or obj[key] is None:
            raise NightWatchError(ErrorCode.MISSING_FIELD, f"Missing or null field: {key}")


def _require_dict_block(parent: dict[str, Any], key: str) -> dict[str, Any]:
    """Fetch a already-verified non-null nested block and require it to be a dict."""
    block = parent[key]
    if type(block) is not dict:
        raise NightWatchError(ErrorCode.INVALID_FIELD, f"Field '{key}' must be an object")
    return block


def _check_ruleset_presence(ruleset_obj: Any) -> None:
    if type(ruleset_obj) is not dict:
        raise NightWatchError(ErrorCode.INVALID_FIELD, "Ruleset must be an object")
    _require_non_null_keys(ruleset_obj, RULESET_REQUIRED_KEYS)

    default_block = _require_dict_block(ruleset_obj, "default")
    _require_non_null_keys(default_block, RULE_DEFAULT_REQUIRED_KEYS)

    rules_list = ruleset_obj["rules"]
    if type(rules_list) is not list:
        raise NightWatchError(ErrorCode.INVALID_FIELD, "rules.rules must be an array")
    for item in rules_list:
        if type(item) is not dict:
            raise NightWatchError(ErrorCode.INVALID_FIELD, "Each rule item must be an object")
        _require_non_null_keys(item, RAW_RULE_REQUIRED_KEYS)


def _check_nested_presence(event_type: EventType, raw_obj: dict[str, Any]) -> None:
    """Verify nested required fields so absent/null fields always yield 400 MISSING_FIELD."""
    required_top = TOP_LEVEL_REQUIRED_BY_TYPE[event_type]
    _require_non_null_keys(raw_obj, required_top)

    if "customer" in required_top:
        customer = _require_dict_block(raw_obj, "customer")
        _require_non_null_keys(customer, CUSTOMER_REQUIRED_KEYS)

    if event_type == EventType.TRANSFER:
        counterparty = _require_dict_block(raw_obj, "counterparty")
        _require_non_null_keys(counterparty, COUNTERPARTY_REQUIRED_NON_NULL_KEYS)
        # Problem Statement §7.6: first_seen may be null, but the key itself is required.
        if "first_seen" not in counterparty:
            raise NightWatchError(
                ErrorCode.MISSING_FIELD,
                "Missing required key: counterparty.first_seen",
            )

    elif event_type == EventType.BENEFICIARY_ADD:
        beneficiary = _require_dict_block(raw_obj, "beneficiary")
        _require_non_null_keys(beneficiary, BENEFICIARY_REQUIRED_KEYS)

    elif event_type == EventType.CARD_TXN:
        merchant = _require_dict_block(raw_obj, "merchant")
        _require_non_null_keys(merchant, MERCHANT_REQUIRED_KEYS)

    elif event_type == EventType.SESSION_START:
        config = _require_dict_block(raw_obj, "config")
        _require_non_null_keys(config, CONFIG_REQUIRED_KEYS)

        accounts = config["accounts"]
        if type(accounts) is not list:
            raise NightWatchError(ErrorCode.INVALID_FIELD, "config.accounts must be an array")
        for acc in accounts:
            if type(acc) is not dict:
                raise NightWatchError(
                    ErrorCode.INVALID_FIELD,
                    "Each entry in config.accounts must be an object",
                )
            _require_non_null_keys(acc, ACCOUNT_ITEM_REQUIRED_KEYS)

        _check_ruleset_presence(config["rules"])

    elif event_type == EventType.RULES_UPDATE:
        _check_ruleset_presence(raw_obj["rules"])


def validate_event_dict(raw_obj: dict[str, Any]) -> AnyEvent:
    """
    Stage 1 stateless validation:
    Validates envelope, event type, required/nullable fields, and strict field types/domains.
    """
    if "type" not in raw_obj or raw_obj["type"] is None:
        raise NightWatchError(ErrorCode.MISSING_FIELD, "Missing or null envelope field: type")

    raw_type = raw_obj["type"]
    if type(raw_type) is not str:
        raise NightWatchError(ErrorCode.INVALID_FIELD, "Envelope field 'type' must be a string")

    if raw_type not in ALL_EVENT_TYPES:
        raise NightWatchError(ErrorCode.UNKNOWN_TYPE, f"Unknown event type: {raw_type}")

    # Check remaining 4 envelope keys for presence/non-null
    _require_non_null_keys(raw_obj, ENVELOPE_REQUIRED_KEYS)

    event_type = EventType(raw_type)
    _check_nested_presence(event_type, raw_obj)

    model_cls = EVENT_MODEL_BY_TYPE[event_type]
    try:
        validated = model_cls.model_validate(raw_obj)
    except ValidationError as exc:
        for err in exc.errors():
            if err.get("type") == "missing":
                raise NightWatchError(ErrorCode.MISSING_FIELD, str(err)) from exc
        raise NightWatchError(ErrorCode.INVALID_FIELD, str(exc)) from exc

    return validated  # type: ignore[return-value]


def parse_and_validate_raw_event(raw_body: bytes) -> AnyEvent:
    """Parse raw HTTP body bytes and run Stage 1 stateless validation."""
    raw_obj = parse_raw_json_object(raw_body)
    return validate_event_dict(raw_obj)


def validate_known_accounts(event: AnyEvent, known_account_ids: set[str] | frozenset[str]) -> None:
    """
    Stage 2 account validation (Problem Statement §8.4):
    - Every money event's account_id must exist in config.accounts.
    - An INTERNAL TRANSFER's counterparty.account_id must also exist in config.accounts.
    """
    if event.type in MONEY_EVENT_TYPES:
        account_id = getattr(event, "account_id")
        if account_id not in known_account_ids:
            raise NightWatchError(
                ErrorCode.UNKNOWN_ACCOUNT,
                f"Unknown account_id: {account_id}",
            )

    if isinstance(event, TransferEvent) and event.rail == Rail.INTERNAL:
        if event.counterparty.account_id not in known_account_ids:
            raise NightWatchError(
                ErrorCode.UNKNOWN_ACCOUNT,
                f"Unknown INTERNAL counterparty.account_id: {event.counterparty.account_id}",
            )
