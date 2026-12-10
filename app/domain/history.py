"""Per-session entity-indexed historical event storage (Rule Language §1.6)."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import overload

from app.domain.constants import EventType
from app.schemas.events import AnyEvent, parse_dhaka_timestamp

EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ONE_SECOND = timedelta(seconds=1)

LIFECYCLE_CONTROL_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.SESSION_START,
        EventType.RULES_UPDATE,
        EventType.SESSION_END,
    }
)

HISTORICAL_EVENT_TYPES: frozenset[EventType] = frozenset(
    event_type for event_type in EventType if event_type not in LIFECYCLE_CONTROL_EVENT_TYPES
)


class EntityKey(StrEnum):
    """Official entity join keys used by the 49 historical features (Rule Language §1.6, §2)."""

    ACCOUNT_ID = "account_id"
    CUSTOMER_ID = "customer.id"
    CARD_ID = "card_id"
    DEVICE_ID = "device_id"
    COUNTERPARTY_ACCOUNT_ID = "counterparty.account_id"


def event_ts_to_epoch_seconds(ts: str) -> int:
    """
    Convert an official Dhaka ISO-8601 event timestamp ('YYYY-MM-DDTHH:MM:SS+06:00')
    into exact integer Unix epoch seconds using pure integer timedelta division.
    Never uses wall-clock time or received_at (Problem Statement §7.2).
    """
    dt = parse_dhaka_timestamp(ts)
    return (dt - EPOCH_UTC) // _ONE_SECOND


def extract_entity_key(event: AnyEvent, entity_key: EntityKey) -> str | None:
    """
    Extract the join-key value from an event for a historical feature (§1.6 item 3).
    Returns None when the event type does not carry that field or its value is null.
    """
    if entity_key == EntityKey.ACCOUNT_ID:
        val = getattr(event, "account_id", None)
        return val if type(val) is str else None

    if entity_key == EntityKey.CUSTOMER_ID:
        customer = getattr(event, "customer", None)
        if customer is None:
            return None
        val = getattr(customer, "id", None)
        return val if type(val) is str else None

    if entity_key == EntityKey.CARD_ID:
        val = getattr(event, "card_id", None)
        return val if type(val) is str else None

    if entity_key == EntityKey.DEVICE_ID:
        val = getattr(event, "device_id", None)
        return val if type(val) is str else None

    if entity_key == EntityKey.COUNTERPARTY_ACCOUNT_ID:
        counterparty = getattr(event, "counterparty", None)
        if counterparty is None:
            return None
        val = getattr(counterparty, "account_id", None)
        return val if type(val) is str else None

    raise ValueError(f"Unsupported EntityKey: {entity_key!r}")


@dataclass(frozen=True, slots=True)
class IndexedHistoryEntry:
    """Immutable pre-parsed historical event record stored inside SessionHistory indexes."""

    seq: int
    event: AnyEvent
    event_type: EventType
    ts: str
    ts_epoch_sec: int
    account_id: str | None
    customer_id: str | None
    card_id: str | None
    device_id: str | None
    counterparty_account_id: str | None
    beneficiary_account_id: str | None

    @classmethod
    def from_event(cls, event: AnyEvent) -> "IndexedHistoryEntry":
        beneficiary = getattr(event, "beneficiary", None)
        beneficiary_acc_id = (
            beneficiary.account_id
            if beneficiary is not None and type(getattr(beneficiary, "account_id", None)) is str
            else None
        )
        return cls(
            seq=event.seq,
            event=event,
            event_type=event.type,
            ts=event.ts,
            ts_epoch_sec=event_ts_to_epoch_seconds(event.ts),
            account_id=extract_entity_key(event, EntityKey.ACCOUNT_ID),
            customer_id=extract_entity_key(event, EntityKey.CUSTOMER_ID),
            card_id=extract_entity_key(event, EntityKey.CARD_ID),
            device_id=extract_entity_key(event, EntityKey.DEVICE_ID),
            counterparty_account_id=extract_entity_key(event, EntityKey.COUNTERPARTY_ACCOUNT_ID),
            beneficiary_account_id=beneficiary_acc_id,
        )


_EMPTY_ENTRIES: tuple[IndexedHistoryEntry, ...] = ()


class SessionHistory:
    """
    Isolated per-session historical event store indexed by all 5 official entity keys:
    - account_id
    - customer.id
    - card_id
    - device_id
    - counterparty.account_id
    plus a composite (customer.id, beneficiary.account_id) index for BENEFICIARY_ADD lookups.

    Invariants:
    1. Lifecycle events (SESSION_START, RULES_UPDATE, SESSION_END) never enter history.
    2. Each processed seq is recorded at most once (idempotent against duplicate insertion).
    3. Buffered out-of-order events only enter history when processed in seq order by dispatcher.
    4. All timestamps use event.ts (never request-arrival wall-clock time or received_at).
    """

    def __init__(self, session_id: str = "") -> None:
        self.session_id = session_id
        self._events: list[AnyEvent] = []
        self._entries: list[IndexedHistoryEntry] = []
        self._recorded_seqs: set[int] = set()
        self._is_ts_non_decreasing: bool = True

        self._by_account: dict[str, list[IndexedHistoryEntry]] = {}
        self._by_customer: dict[str, list[IndexedHistoryEntry]] = {}
        self._by_card: dict[str, list[IndexedHistoryEntry]] = {}
        self._by_device: dict[str, list[IndexedHistoryEntry]] = {}
        self._by_counterparty: dict[str, list[IndexedHistoryEntry]] = {}
        self._beneficiary_adds: dict[tuple[str, str], list[IndexedHistoryEntry]] = {}

    @property
    def events(self) -> tuple[AnyEvent, ...]:
        """Immutable snapshot of processed historical events in sequence order."""
        return tuple(self._events)

    @property
    def entries(self) -> Sequence[IndexedHistoryEntry]:
        """Read-only sequence of indexed historical entries in sequence order."""
        return self._entries

    @property
    def recorded_seqs(self) -> frozenset[int]:
        """Set of sequence numbers currently recorded in history."""
        return frozenset(self._recorded_seqs)

    @property
    def is_ts_non_decreasing(self) -> bool:
        """True when all appended entries have non-decreasing event.ts timestamps."""
        return self._is_ts_non_decreasing

    def append(self, event: AnyEvent) -> bool:
        """
        Index and store a processed domain event in sequence order.
        Returns True if inserted, or False if skipped (lifecycle event or duplicate seq).
        """
        if event.type in LIFECYCLE_CONTROL_EVENT_TYPES:
            return False

        if event.seq in self._recorded_seqs:
            return False

        entry = IndexedHistoryEntry.from_event(event)

        if self._entries and entry.ts_epoch_sec < self._entries[-1].ts_epoch_sec:
            self._is_ts_non_decreasing = False

        self._recorded_seqs.add(entry.seq)
        self._events.append(event)
        self._entries.append(entry)

        if entry.account_id is not None:
            self._by_account.setdefault(entry.account_id, []).append(entry)
        if entry.customer_id is not None:
            self._by_customer.setdefault(entry.customer_id, []).append(entry)
        if entry.card_id is not None:
            self._by_card.setdefault(entry.card_id, []).append(entry)
        if entry.device_id is not None:
            self._by_device.setdefault(entry.device_id, []).append(entry)
        if entry.counterparty_account_id is not None:
            self._by_counterparty.setdefault(entry.counterparty_account_id, []).append(entry)

        if (
            entry.event_type == EventType.BENEFICIARY_ADD
            and entry.customer_id is not None
            and entry.beneficiary_account_id is not None
        ):
            key = (entry.customer_id, entry.beneficiary_account_id)
            self._beneficiary_adds.setdefault(key, []).append(entry)

        return True

    def get_entries_by_entity(
        self,
        entity_key: EntityKey,
        key_value: str,
    ) -> Sequence[IndexedHistoryEntry]:
        """Return all indexed entries matching (entity_key == key_value) in processing order."""
        if entity_key == EntityKey.ACCOUNT_ID:
            return self._by_account.get(key_value, _EMPTY_ENTRIES)
        if entity_key == EntityKey.CUSTOMER_ID:
            return self._by_customer.get(key_value, _EMPTY_ENTRIES)
        if entity_key == EntityKey.CARD_ID:
            return self._by_card.get(key_value, _EMPTY_ENTRIES)
        if entity_key == EntityKey.DEVICE_ID:
            return self._by_device.get(key_value, _EMPTY_ENTRIES)
        if entity_key == EntityKey.COUNTERPARTY_ACCOUNT_ID:
            return self._by_counterparty.get(key_value, _EMPTY_ENTRIES)
        raise ValueError(f"Unsupported EntityKey: {entity_key!r}")

    def get_latest_beneficiary_add(
        self,
        customer_id: str,
        beneficiary_account_id: str,
        *,
        before_seq: int | None = None,
    ) -> IndexedHistoryEntry | None:
        """
        Return the latest earlier processed BENEFICIARY_ADD where customer.id == customer_id
        and beneficiary.account_id == beneficiary_account_id.
        """
        bucket = self._beneficiary_adds.get((customer_id, beneficiary_account_id))
        if not bucket:
            return None

        if self._is_ts_non_decreasing:
            for entry in reversed(bucket):
                if before_seq is None or entry.seq < before_seq:
                    return entry
            return None

        best: IndexedHistoryEntry | None = None
        for entry in bucket:
            if before_seq is not None and entry.seq >= before_seq:
                continue
            if best is None or (entry.ts_epoch_sec, entry.seq) > (best.ts_epoch_sec, best.seq):
                best = entry
        return best

    def __len__(self) -> int:
        return len(self._events)

    def __bool__(self) -> bool:
        return bool(self._events)

    def __iter__(self) -> Iterator[AnyEvent]:
        return iter(self._events)

    @overload
    def __getitem__(self, index: int) -> AnyEvent: ...

    @overload
    def __getitem__(self, index: slice) -> list[AnyEvent]: ...

    def __getitem__(self, index: int | slice) -> AnyEvent | list[AnyEvent]:
        return self._events[index]


__all__ = [
    "EPOCH_UTC",
    "EntityKey",
    "HISTORICAL_EVENT_TYPES",
    "IndexedHistoryEntry",
    "LIFECYCLE_CONTROL_EVENT_TYPES",
    "SessionHistory",
    "event_ts_to_epoch_seconds",
    "extract_entity_key",
]
