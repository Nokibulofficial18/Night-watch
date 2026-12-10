"""Built-in facts (8 entries) and event.<path> readers (36 entries) from Rule Language §1.5 & §2."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from app.domain.constants import MONEY_OUT_EVENT_TYPES, EventType
from app.domain.history import SessionHistory, event_ts_to_epoch_seconds
from app.domain.ledger_models import DHAKA_TZ
from app.schemas.events import (
    AnyEvent,
    BeneficiaryAddEvent,
    MfsCashoutEvent,
    TransferEvent,
    parse_dhaka_timestamp,
    parse_iso_date,
)

if TYPE_CHECKING:
    from app.storage.base import SessionState

BuiltinFactValue = int | bool | None
EventFieldValue = int | bool | str | None


@dataclass(frozen=True, slots=True)
class BuiltinFactSpec:
    """Authoritative metadata and traceability for an official built-in fact (Rule Language §2 p. 11)."""

    name: str
    value_type: str  # "int" | "bool"
    applicable_event_types: frozenset[EventType]
    source_fields: tuple[str, ...]
    source_pdf_ref: str
    description: str


_GEO_MONEY_OUT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.TRANSFER,
        EventType.MFS_CASHOUT,
    }
)
_TRANSFER_ONLY_TYPES: frozenset[EventType] = frozenset({EventType.TRANSFER})

_BUILTIN_FACT_SPEC_LIST: tuple[BuiltinFactSpec, ...] = (
    BuiltinFactSpec(
        name="account.balance",
        value_type="int",
        applicable_event_types=MONEY_OUT_EVENT_TYPES,
        source_fields=("event.account_id", "session.ledger.available_balance"),
        source_pdf_ref="Problem Statement §10.1 (p. 12); Rule Language §1.5 (p. 5), §2 (p. 11)",
        description=(
            "What the customer could still spend from account_id just before this event "
            "(available balance = posted balance minus open holds). Money-out events only."
        ),
    ),
    BuiltinFactSpec(
        name="txn.hour",
        value_type="int",
        applicable_event_types=MONEY_OUT_EVENT_TYPES,
        source_fields=("event.ts",),
        source_pdf_ref="Problem Statement §7.2 (p. 8); Rule Language §1.5 (p. 5), §2 (p. 11)",
        description=(
            "The hour a clock in Dhaka (UTC+06:00) showed when the event happened, 0-23. "
            "Money-out events only."
        ),
    ),
    BuiltinFactSpec(
        name="txn.geo_is_home",
        value_type="bool",
        applicable_event_types=_GEO_MONEY_OUT_TYPES,
        source_fields=("event.geo", "event.customer.home_geo"),
        source_pdf_ref="Rule Language §1.4 (p. 4), §1.5 (p. 5), §2 (p. 11)",
        description=(
            "Whether event.geo is exactly customer.home_geo (case-sensitive). "
            "Money-out events that carry a geo (TRANSFER, MFS_CASHOUT); missing on the others."
        ),
    ),
    BuiltinFactSpec(
        name="txn.amount_pct_of_monthly_avg",
        value_type="int",
        applicable_event_types=MONEY_OUT_EVENT_TYPES,
        source_fields=("event.amount", "event.customer.avg_monthly_out"),
        source_pdf_ref="Problem Statement §7.5 (p. 9); Rule Language §1.5 (p. 5), §2 (p. 11)",
        description=(
            "floor(amount * 100 / max(1, customer.avg_monthly_out)). Money-out events only."
        ),
    ),
    BuiltinFactSpec(
        name="counterparty.is_new",
        value_type="bool",
        applicable_event_types=_TRANSFER_ONLY_TYPES,
        source_fields=("event.counterparty.first_seen",),
        source_pdf_ref="Problem Statement §7.6 (p. 9); Rule Language §1.5 (p. 5), §2 (p. 11)",
        description=(
            "Whether this is a transfer to a payee this customer has never paid before "
            "(counterparty.first_seen is null). Transfers only; missing on every other event."
        ),
    ),
    BuiltinFactSpec(
        name="counterparty.first_seen_days",
        value_type="int",
        applicable_event_types=_TRANSFER_ONLY_TYPES,
        source_fields=("event.ts", "event.counterparty.first_seen"),
        source_pdf_ref="Problem Statement §7.6 (p. 9); Rule Language §1.5 (p. 5), §2 (p. 11)",
        description=(
            "How many days ago, counted on a calendar in Dhaka, the customer first paid this "
            "payee. Missing if first_seen is null. Transfers only."
        ),
    ),
    BuiltinFactSpec(
        name="counterparty.confirmed_fraud",
        value_type="bool",
        applicable_event_types=_TRANSFER_ONLY_TYPES,
        source_fields=(
            "event.counterparty.account_id",
            "session.ledger.confirmed_fraud_counterparties",
        ),
        source_pdf_ref="Problem Statement §10.4 (p. 14); Rule Language §1.5 (p. 5), §2 (p. 11)",
        description=(
            "Whether the bank's analysts have confirmed this payee as a fraudster "
            "(a FRAUD verdict on an earlier transfer to it). Transfers only."
        ),
    ),
    BuiltinFactSpec(
        name="counterparty.mins_since_beneficiary_add",
        value_type="int",
        applicable_event_types=_TRANSFER_ONLY_TYPES,
        source_fields=(
            "event.ts",
            "event.customer.id",
            "event.counterparty.account_id",
            "session.history[BENEFICIARY_ADD]",
        ),
        source_pdf_ref="Rule Language §1.5 (p. 5), §1.6 (p. 6), §2 (p. 11)",
        description=(
            "Full minutes (rounded down) that had passed, when this event happened, since this "
            "customer last added this payee as a beneficiary (beneficiary.account_id == "
            "counterparty.account_id). Missing if never. Transfers only."
        ),
    ),
)

if len({spec.name for spec in _BUILTIN_FACT_SPEC_LIST}) != 8:
    raise AssertionError("Expected exactly 8 unique official built-in facts")

ALL_BUILTIN_FACT_NAMES: tuple[str, ...] = tuple(spec.name for spec in _BUILTIN_FACT_SPEC_LIST)
BUILTIN_FACT_SPECS: dict[str, BuiltinFactSpec] = {
    spec.name: spec for spec in _BUILTIN_FACT_SPEC_LIST
}


def compute_builtin_fact(
    fact_name: str,
    session: "SessionState",
    event: AnyEvent,
) -> BuiltinFactValue:
    """
    Compute one of the 8 official built-in facts against pre-event session state.
    Returns strict Python int or bool when defined, or None when missing (JSON null).
    Raises KeyError if fact_name is not one of the 8 official built-in facts.
    """
    if fact_name not in BUILTIN_FACT_SPECS:
        raise KeyError(f"Unknown built-in fact: {fact_name!r}")

    if fact_name == "account.balance":
        if event.type not in MONEY_OUT_EVENT_TYPES:
            return None
        account_id: str = getattr(event, "account_id")
        if account_id not in session.ledger.accounts:
            return None
        balance = session.ledger.get_available_balance(account_id)
        assert type(balance) is int
        return balance

    if fact_name == "txn.hour":
        if event.type not in MONEY_OUT_EVENT_TYPES:
            return None
        dt = parse_dhaka_timestamp(event.ts).astimezone(DHAKA_TZ)
        hour = dt.hour
        assert type(hour) is int and 0 <= hour <= 23
        return hour

    if fact_name == "txn.geo_is_home":
        if not isinstance(event, (TransferEvent, MfsCashoutEvent)):
            return None
        result = event.geo == event.customer.home_geo
        assert type(result) is bool
        return result

    if fact_name == "txn.amount_pct_of_monthly_avg":
        if event.type not in MONEY_OUT_EVENT_TYPES:
            return None
        amount: int = getattr(event, "amount")
        avg_monthly_out: int = getattr(event, "customer").avg_monthly_out
        denom = avg_monthly_out if avg_monthly_out > 1 else 1
        pct = (amount * 100) // denom
        assert type(pct) is int
        return pct

    if fact_name == "counterparty.is_new":
        if not isinstance(event, TransferEvent):
            return None
        is_new = event.counterparty.first_seen is None
        assert type(is_new) is bool
        return is_new

    if fact_name == "counterparty.first_seen_days":
        if not isinstance(event, TransferEvent):
            return None
        if event.counterparty.first_seen is None:
            return None
        dhaka_date = parse_dhaka_timestamp(event.ts).astimezone(DHAKA_TZ).date()
        first_seen_date = parse_iso_date(event.counterparty.first_seen)
        days = (dhaka_date - first_seen_date).days
        assert type(days) is int
        return days

    if fact_name == "counterparty.confirmed_fraud":
        if not isinstance(event, TransferEvent):
            return None
        is_fraud = session.ledger.is_confirmed_fraud_counterparty(event.counterparty.account_id)
        assert type(is_fraud) is bool
        return is_fraud

    if fact_name == "counterparty.mins_since_beneficiary_add":
        if not isinstance(event, TransferEvent):
            return None
        return _compute_mins_since_beneficiary_add(session, event)

    raise KeyError(f"Unhandled built-in fact: {fact_name!r}")


def _compute_mins_since_beneficiary_add(
    session: "SessionState",
    event: TransferEvent,
) -> int | None:
    history = session.history
    customer_id = event.customer.id
    payee_account_id = event.counterparty.account_id

    if isinstance(history, SessionHistory):
        latest = history.get_latest_beneficiary_add(
            customer_id=customer_id,
            beneficiary_account_id=payee_account_id,
            before_seq=event.seq,
        )
        if latest is None:
            return None
        curr_sec = event_ts_to_epoch_seconds(event.ts)
        mins = (curr_sec - latest.ts_epoch_sec) // 60
        assert type(mins) is int
        return mins

    # Fallback if a synthetic test replaced session.history with a plain sequence of events
    best_ts_sec: int | None = None
    best_seq: int = -1
    for past in history:
        if past.seq >= event.seq:
            continue
        if isinstance(past, BeneficiaryAddEvent):
            if (
                past.customer.id == customer_id
                and past.beneficiary.account_id == payee_account_id
            ):
                past_sec = event_ts_to_epoch_seconds(past.ts)
                if best_ts_sec is None or (past_sec, past.seq) > (best_ts_sec, best_seq):
                    best_ts_sec = past_sec
                    best_seq = past.seq

    if best_ts_sec is None:
        return None
    curr_sec = event_ts_to_epoch_seconds(event.ts)
    return (curr_sec - best_ts_sec) // 60


def compute_builtin_facts(
    fact_names: Iterable[str],
    session: "SessionState",
    event: AnyEvent,
) -> dict[str, BuiltinFactValue]:
    """Compute multiple built-in facts in requested order."""
    return {name: compute_builtin_fact(name, session, event) for name in fact_names}


# ---------------------------------------------------------------------------
# All 36 Official Event Fields (Rule Language §2 Sub-Table B, Pages 10-11)
# ---------------------------------------------------------------------------

ALL_EVENT_FIELD_NAMES: tuple[str, ...] = (
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
)

if len(set(ALL_EVENT_FIELD_NAMES)) != 36:
    raise AssertionError("Expected exactly 36 unique official event.<path> keywords")

ALL_EVENT_FIELD_SET: frozenset[str] = frozenset(ALL_EVENT_FIELD_NAMES)


def _normalize_scalar(value: Any) -> EventFieldValue:
    """Normalize Pydantic / StrEnum field values to strict JSON scalar types (int, bool, str, None)."""
    if value is None:
        return None
    if isinstance(value, StrEnum):
        return str(value.value)
    if type(value) in (int, bool, str):
        return value
    raise TypeError(f"Unexpected event field value type: {type(value).__name__}")


def read_event_field(field_name: str, event: AnyEvent) -> EventFieldValue:
    """
    Read one of the 36 official event.<path> keywords from a validated event.
    Returns None when the path is absent on this event type or its JSON value is null
    (an empty string "" is present, not missing — Rule Language §1.3).
    Raises KeyError if field_name is not one of the 36 official event.<path> keywords.
    """
    if field_name not in ALL_EVENT_FIELD_SET:
        raise KeyError(f"Unknown event field keyword: {field_name!r}")

    # Strip leading "event." and traverse attribute path (at most 2 hops: e.g. customer.segment)
    subpath = field_name[6:]
    parts = subpath.split(".")
    curr: Any = event
    for part in parts:
        if curr is None or not hasattr(curr, part):
            return None
        curr = getattr(curr, part)
    return _normalize_scalar(curr)


__all__ = [
    "ALL_BUILTIN_FACT_NAMES",
    "ALL_EVENT_FIELD_NAMES",
    "ALL_EVENT_FIELD_SET",
    "BUILTIN_FACT_SPECS",
    "BuiltinFactSpec",
    "BuiltinFactValue",
    "EventFieldValue",
    "compute_builtin_fact",
    "compute_builtin_facts",
    "read_event_field",
]
