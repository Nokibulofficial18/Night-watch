"""Historical feature calculation engine and unified fact/feature interface for Phase 5."""

from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from app.domain.facts import (
    ALL_BUILTIN_FACT_NAMES,
    ALL_EVENT_FIELD_SET,
    BUILTIN_FACT_SPECS,
    BuiltinFactValue,
    EventFieldValue,
    compute_builtin_fact,
    read_event_field,
)
from app.domain.feature_catalog import (
    ALL_FEATURE_NAMES,
    ALL_FEATURE_NAME_SET,
    FEATURE_CATALOG,
    AggregationKind,
    EventFilterKind,
    FeatureSpec,
)
from app.domain.history import (
    IndexedHistoryEntry,
    SessionHistory,
    event_ts_to_epoch_seconds,
    extract_entity_key,
)
from app.schemas.events import AnyEvent

if TYPE_CHECKING:
    from app.storage.base import SessionState

FeatureValue = int | str | None
FactOrFeatureValue = int | bool | str | None

GRADABLE_RESPONSE_FACT_NAMES: frozenset[str] = (
    frozenset(ALL_BUILTIN_FACT_NAMES) | ALL_FEATURE_NAME_SET
)


@runtime_checkable
class CompiledRulesetFactProtocol(Protocol):
    """Protocol implemented by a compiled ruleset exposing identifiers read by enabled rules."""

    def get_enabled_required_facts(self) -> Iterable[str]:
        """Return identifiers referenced anywhere in enabled rules of this compiled ruleset."""


def _matches_event_filter(event: AnyEvent, filter_kind: EventFilterKind) -> bool:
    """Evaluate the extra per-event predicate specified by a FeatureSpec (Rule Language §2)."""
    if filter_kind == EventFilterKind.NONE:
        return True

    if filter_kind == EventFilterKind.LOGIN_FAILED:
        success = getattr(event, "success", None)
        return type(success) is bool and success is False

    if filter_kind == EventFilterKind.LOGIN_SUCCEEDED:
        success = getattr(event, "success", None)
        return type(success) is bool and success is True

    if filter_kind == EventFilterKind.AMOUNT_GTE_10000:
        amount = getattr(event, "amount", None)
        return type(amount) is int and amount >= 10000

    if filter_kind == EventFilterKind.AMOUNT_LTE_100:
        amount = getattr(event, "amount", None)
        return type(amount) is int and amount <= 100

    if filter_kind == EventFilterKind.COUNTERPARTY_FIRST_SEEN_MISSING:
        counterparty = getattr(event, "counterparty", None)
        if counterparty is None:
            return True
        return getattr(counterparty, "first_seen", None) is None

    raise ValueError(f"Unsupported EventFilterKind: {filter_kind!r}")


def _extract_target_field(event: AnyEvent, target_field: str | None) -> FactOrFeatureValue:
    """
    Extract a target scalar field from a qualifying historical event.
    Normalizes StrEnum to strict str; preserves empty string "" as present (not None).
    """
    if target_field is None:
        return None

    if target_field == "customer.id":
        customer = getattr(event, "customer", None)
        if customer is None:
            return None
        val = getattr(customer, "id", None)
    else:
        val = getattr(event, target_field, None)

    if val is None:
        return None
    if isinstance(val, StrEnum):
        return str(val.value)
    if type(val) in (int, bool, str):
        return val
    raise TypeError(f"Unexpected target field '{target_field}' type: {type(val).__name__}")


def _iter_qualifying_window_events(
    spec: FeatureSpec,
    history: SessionHistory | Sequence[Any],
    current_event: AnyEvent,
    join_key_value: str,
    curr_ts_sec: int,
) -> list[AnyEvent]:
    """
    Collect all qualifying events inside the inclusive interval [t - W*60, t]
    using SessionHistory entity indexes and early window-bound termination when timestamps
    are non-decreasing.
    """
    assert spec.window_minutes is not None
    window_start_sec = curr_ts_sec - (spec.window_minutes * 60)
    matched: list[AnyEvent] = []

    if isinstance(history, SessionHistory):
        bucket = history.get_entries_by_entity(spec.entity_key, join_key_value)
        non_decreasing = history.is_ts_non_decreasing

        for entry in reversed(bucket):
            if entry.seq >= current_event.seq:
                continue
            if non_decreasing and entry.ts_epoch_sec < window_start_sec:
                break
            if not (window_start_sec <= entry.ts_epoch_sec <= curr_ts_sec):
                continue
            if entry.event_type not in spec.event_types:
                continue
            if not _matches_event_filter(entry.event, spec.filter_kind):
                continue
            matched.append(entry.event)
    else:
        for past in history:
            if past.seq >= current_event.seq:
                continue
            if extract_entity_key(past, spec.entity_key) != join_key_value:
                continue
            past_sec = event_ts_to_epoch_seconds(past.ts)
            if not (window_start_sec <= past_sec <= curr_ts_sec):
                continue
            if past.type not in spec.event_types:
                continue
            if not _matches_event_filter(past, spec.filter_kind):
                continue
            matched.append(past)

    if spec.include_current:
        if (
            current_event.type in spec.event_types
            and _matches_event_filter(current_event, spec.filter_kind)
        ):
            matched.append(current_event)

    return matched


def _find_latest_earlier_qualifying_entry(
    spec: FeatureSpec,
    history: SessionHistory | Sequence[Any],
    current_event: AnyEvent,
    join_key_value: str,
) -> IndexedHistoryEntry | None:
    """
    Find the latest earlier processed event (seq < current_event.seq) matching
    spec.entity_key, spec.event_types, and spec.filter_kind.
    """
    if isinstance(history, SessionHistory):
        bucket = history.get_entries_by_entity(spec.entity_key, join_key_value)
        if history.is_ts_non_decreasing:
            for entry in reversed(bucket):
                if entry.seq >= current_event.seq:
                    continue
                if entry.event_type not in spec.event_types:
                    continue
                if not _matches_event_filter(entry.event, spec.filter_kind):
                    continue
                return entry
            return None

        best: IndexedHistoryEntry | None = None
        for entry in bucket:
            if entry.seq >= current_event.seq:
                continue
            if entry.event_type not in spec.event_types:
                continue
            if not _matches_event_filter(entry.event, spec.filter_kind):
                continue
            if best is None or (entry.ts_epoch_sec, entry.seq) > (best.ts_epoch_sec, best.seq):
                best = entry
        return best

    best_fallback: IndexedHistoryEntry | None = None
    for past in history:
        if past.seq >= current_event.seq:
            continue
        if extract_entity_key(past, spec.entity_key) != join_key_value:
            continue
        if past.type not in spec.event_types:
            continue
        if not _matches_event_filter(past, spec.filter_kind):
            continue
        candidate = IndexedHistoryEntry.from_event(past)
        if best_fallback is None or (candidate.ts_epoch_sec, candidate.seq) > (
            best_fallback.ts_epoch_sec,
            best_fallback.seq,
        ):
            best_fallback = candidate
    return best_fallback


def compute_feature(
    feature_name: str,
    session: "SessionState",
    event: AnyEvent,
) -> FeatureValue:
    """
    Compute one of the 49 official f.* historical features for event against session.history.
    Returns strict Python int or str when defined, or None when missing (JSON null).
    Raises KeyError if feature_name is not in the official 49-feature catalog.
    """
    spec = FEATURE_CATALOG.get(feature_name)
    if spec is None:
        raise KeyError(f"Unknown historical feature: {feature_name!r}")

    # Rule Language §1.6 item 3: if current event has no value at the feature's join key,
    # the feature is immediately missing (None), never 0.
    join_key_value = extract_entity_key(event, spec.entity_key)
    if join_key_value is None:
        return None

    curr_ts_sec = event_ts_to_epoch_seconds(event.ts)
    history = session.history

    # Full-night latest-event features (LATEST_VALUE and MINS_SINCE_LATEST)
    if spec.window_minutes is None:
        latest_entry = _find_latest_earlier_qualifying_entry(
            spec=spec,
            history=history,
            current_event=event,
            join_key_value=join_key_value,
        )
        if latest_entry is None:
            return None

        if spec.aggregation == AggregationKind.LATEST_VALUE:
            val = _extract_target_field(latest_entry.event, spec.target_field)
            if val is None:
                return None
            assert type(val) is str
            return val

        if spec.aggregation == AggregationKind.MINS_SINCE_LATEST:
            mins = (curr_ts_sec - latest_entry.ts_epoch_sec) // 60
            assert type(mins) is int
            return mins

        raise ValueError(f"Unexpected full-night aggregation: {spec.aggregation!r}")

    # Windowed features ([t - W*60, t], both ends included)
    qualifying_events = _iter_qualifying_window_events(
        spec=spec,
        history=history,
        current_event=event,
        join_key_value=join_key_value,
        curr_ts_sec=curr_ts_sec,
    )

    if spec.aggregation == AggregationKind.COUNT:
        count = len(qualifying_events)
        if count == 0 and not spec.empty_is_zero:
            return None
        return count

    if spec.aggregation == AggregationKind.DISTINCT_COUNT:
        # Rule Language §2: "events without <target_field> are skipped; values of different types differ"
        distinct_typed_values: set[tuple[type, Any]] = set()
        for ev in qualifying_events:
            val = _extract_target_field(ev, spec.target_field)
            if val is not None:
                distinct_typed_values.add((type(val), val))
        distinct_count = len(distinct_typed_values)
        if distinct_count == 0 and not spec.empty_is_zero:
            return None
        return distinct_count

    if spec.aggregation == AggregationKind.SUM_AMOUNT:
        # Rule Language §2: "events without event.amount are skipped"
        total_amount = 0
        has_any_amount = False
        for ev in qualifying_events:
            amt = _extract_target_field(ev, "amount")
            if type(amt) is int:
                total_amount += amt
                has_any_amount = True
        if not has_any_amount and not spec.empty_is_zero:
            return None
        return total_amount

    if spec.aggregation == AggregationKind.MAX_AMOUNT:
        max_amount: int | None = None
        for ev in qualifying_events:
            amt = _extract_target_field(ev, "amount")
            if type(amt) is int:
                if max_amount is None or amt > max_amount:
                    max_amount = amt
        if max_amount is None:
            return 0 if spec.empty_is_zero else None
        return max_amount

    raise ValueError(f"Unsupported AggregationKind: {spec.aggregation!r}")


def extract_all_active_ruleset_identifiers(compiled_ruleset: Any) -> tuple[str, ...]:
    """
    Extract all unique fact/feature/event-field identifiers referenced by enabled rules
    in compiled_ruleset in deterministic first-seen order.
    """
    if compiled_ruleset is None:
        return ()

    raw_identifiers: list[str] = []
    if isinstance(compiled_ruleset, CompiledRulesetFactProtocol):
        raw_identifiers.extend(compiled_ruleset.get_enabled_required_facts())
    elif hasattr(compiled_ruleset, "rules"):
        for rule in getattr(compiled_ruleset, "rules", ()):
            if getattr(rule, "enabled", False) is True:
                refs = getattr(rule, "referenced_facts", None)
                if refs is not None:
                    raw_identifiers.extend(refs)

    seen: set[str] = set()
    ordered: list[str] = []
    for name in raw_identifiers:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return tuple(ordered)


def extract_active_ruleset_gradable_facts(compiled_ruleset: Any) -> tuple[str, ...]:
    """
    Extract the set of official built-in facts and f.* features read by enabled rules
    of compiled_ruleset (Problem Statement §8.2: excludes event.* fields, disabled rules,
    and non-table undefined concepts), preserving first-seen order.
    """
    return tuple(
        name
        for name in extract_all_active_ruleset_identifiers(compiled_ruleset)
        if name in GRADABLE_RESPONSE_FACT_NAMES
    )


class FactFeatureEngine:
    """
    Clean domain interface exposing built-in facts, historical f.* features, event.* fields,
    and active-ruleset fact discovery for Phase 5's RuleEvaluator (independent of HTTP routing).
    """

    def get_builtin_fact(
        self,
        fact_name: str,
        session: "SessionState",
        event: AnyEvent,
    ) -> BuiltinFactValue:
        """Compute one of the 8 official built-in facts (raises KeyError on unknown name)."""
        return compute_builtin_fact(fact_name, session, event)

    def get_feature(
        self,
        feature_name: str,
        session: "SessionState",
        event: AnyEvent,
    ) -> FeatureValue:
        """Compute one of the 49 official f.* features (raises KeyError on unknown name)."""
        return compute_feature(feature_name, session, event)

    def get_event_field(
        self,
        field_name: str,
        event: AnyEvent,
    ) -> EventFieldValue:
        """Read one of the 36 official event.<path> keywords (raises KeyError on unknown name)."""
        return read_event_field(field_name, event)

    def resolve_identifier(
        self,
        identifier: str,
        session: "SessionState",
        event: AnyEvent,
    ) -> FactOrFeatureValue:
        """
        Resolve any rule AST identifier (built-in fact, f.* feature, event.<path>, or
        intentionally undefined concept/window). Unknown identifiers return None (missing)
        in accordance with Rule Language §1.3 and §1.6 item 5.
        """
        if identifier in BUILTIN_FACT_SPECS:
            return compute_builtin_fact(identifier, session, event)
        if identifier in FEATURE_CATALOG:
            return compute_feature(identifier, session, event)
        if identifier in ALL_EVENT_FIELD_SET:
            return read_event_field(identifier, event)
        return None

    def compute_required_values(
        self,
        identifiers: Iterable[str],
        session: "SessionState",
        event: AnyEvent,
    ) -> dict[str, FactOrFeatureValue]:
        """Compute all requested identifiers (built-in facts, f.* features, event.*, or undefined)."""
        seen: set[str] = set()
        result: dict[str, FactOrFeatureValue] = {}
        for name in identifiers:
            if name not in seen:
                seen.add(name)
                result[name] = self.resolve_identifier(name, session, event)
        return result

    def compute_response_facts(
        self,
        identifiers: Iterable[str],
        session: "SessionState",
        event: AnyEvent,
    ) -> dict[str, FactOrFeatureValue]:
        """
        Compute the Problem Statement §8.2 response.facts map from a collection of rule
        identifiers: includes only the 8 official built-in facts and 49 official f.* features,
        excluding event.* fields and undefined non-table names. Missing values map to None (null).
        """
        seen: set[str] = set()
        facts_out: dict[str, FactOrFeatureValue] = {}
        for name in identifiers:
            if name in GRADABLE_RESPONSE_FACT_NAMES and name not in seen:
                seen.add(name)
                if name in BUILTIN_FACT_SPECS:
                    facts_out[name] = compute_builtin_fact(name, session, event)
                else:
                    facts_out[name] = compute_feature(name, session, event)
        return facts_out

    def get_active_ruleset_required_facts(
        self,
        session: "SessionState",
    ) -> tuple[str, ...]:
        """Return the official built-in facts and f.* features read by enabled active rules."""
        return extract_active_ruleset_gradable_facts(session.compiled_ruleset)

    def compute_active_ruleset_response_facts(
        self,
        session: "SessionState",
        event: AnyEvent,
    ) -> dict[str, FactOrFeatureValue]:
        """Compute all response.facts required by the session's active compiled ruleset."""
        required = self.get_active_ruleset_required_facts(session)
        return self.compute_response_facts(required, session, event)

    def compute_all_builtin_facts(
        self,
        session: "SessionState",
        event: AnyEvent,
    ) -> dict[str, BuiltinFactValue]:
        """Compute all 8 official built-in facts for event."""
        return {name: compute_builtin_fact(name, session, event) for name in ALL_BUILTIN_FACT_NAMES}

    def compute_all_features(
        self,
        session: "SessionState",
        event: AnyEvent,
    ) -> dict[str, FeatureValue]:
        """Compute all 49 official f.* historical features for event."""
        return {name: compute_feature(name, session, event) for name in ALL_FEATURE_NAMES}


__all__ = [
    "CompiledRulesetFactProtocol",
    "FactFeatureEngine",
    "FactOrFeatureValue",
    "FeatureValue",
    "GRADABLE_RESPONSE_FACT_NAMES",
    "compute_feature",
    "extract_active_ruleset_gradable_facts",
    "extract_all_active_ruleset_identifiers",
]
