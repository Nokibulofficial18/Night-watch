"""Explicit catalog of all 49 official f.* features from Rule Language §2 (pages 11-15).

IMPORTANT:
- Every single feature name is declared literally from the official Keyword Table.
- Never generate irregular feature names from string templates.
"""

from dataclasses import dataclass
from enum import StrEnum

from app.domain.constants import EventType
from app.domain.history import EntityKey


class AggregationKind(StrEnum):
    """Official aggregation methods across the 49 historical features."""

    COUNT = "COUNT"
    DISTINCT_COUNT = "DISTINCT_COUNT"
    SUM_AMOUNT = "SUM_AMOUNT"
    MAX_AMOUNT = "MAX_AMOUNT"
    LATEST_VALUE = "LATEST_VALUE"
    MINS_SINCE_LATEST = "MINS_SINCE_LATEST"


class EventFilterKind(StrEnum):
    """Extra event-level filtering predicates defined in Rule Language §2."""

    NONE = "NONE"
    LOGIN_FAILED = "LOGIN_FAILED"  # event.success is False
    LOGIN_SUCCEEDED = "LOGIN_SUCCEEDED"  # event.success is True
    AMOUNT_GTE_10000 = "AMOUNT_GTE_10000"  # event.amount >= 10000
    AMOUNT_LTE_100 = "AMOUNT_LTE_100"  # event.amount <= 100
    COUNTERPARTY_FIRST_SEEN_MISSING = "COUNTERPARTY_FIRST_SEEN_MISSING"  # first_seen is None


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    """Complete declarative specification and traceability record for one official f.* feature."""

    name: str
    table_row: int
    pdf_page: int
    aggregation: AggregationKind
    entity_key: EntityKey
    event_types: frozenset[EventType]
    window_minutes: int | None  # None = full night up to current event
    include_current: bool
    empty_is_zero: bool  # True -> 0 when none qualify; False -> None (missing)
    value_type: str  # "int" | "str"
    target_field: str | None = None
    filter_kind: EventFilterKind = EventFilterKind.NONE
    description: str = ""


OUT_4_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.TRANSFER,
        EventType.MFS_CASHOUT,
        EventType.CARD_TXN,
        EventType.BILL_PAY,
    }
)

_MFS_ONLY: frozenset[EventType] = frozenset({EventType.MFS_CASHOUT})
_BILL_ONLY: frozenset[EventType] = frozenset({EventType.BILL_PAY})
_CARD_ONLY: frozenset[EventType] = frozenset({EventType.CARD_TXN})
_TRANSFER_ONLY: frozenset[EventType] = frozenset({EventType.TRANSFER})
_LOGIN_ONLY: frozenset[EventType] = frozenset({EventType.LOGIN})
_PASSWORD_RESET_ONLY: frozenset[EventType] = frozenset({EventType.PASSWORD_RESET})
_DEVICE_CHANGE_ONLY: frozenset[EventType] = frozenset({EventType.DEVICE_CHANGE})
_SIM_SWAP_ONLY: frozenset[EventType] = frozenset({EventType.SIM_SWAP})
_TRANSFER_AND_LOGIN: frozenset[EventType] = frozenset({EventType.TRANSFER, EventType.LOGIN})
_TRANSFER_AND_MFS: frozenset[EventType] = frozenset({EventType.TRANSFER, EventType.MFS_CASHOUT})

# ---------------------------------------------------------------------------
# Explicit 49-Entry Official Feature List (39 Keyword Table Rows Expanded)
# ---------------------------------------------------------------------------

_EXPLICIT_FEATURE_SPECS: tuple[FeatureSpec, ...] = (
    # Row 1 (Page 11)
    FeatureSpec(
        name="f.agents_90m",
        table_row=1,
        pdf_page=11,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_MFS_ONLY,
        window_minutes=90,
        include_current=True,
        empty_is_zero=True,
        value_type="int",
        target_field="agent_id",
        description=(
            "How many distinct event.agent_id values appear across MFS_CASHOUT of the same "
            "account_id in [t-90m, t]. Counts this event too if it qualifies. 0 if none qualify."
        ),
    ),
    # Row 2 (Page 12)
    FeatureSpec(
        name="f.bills_20m",
        table_row=2,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_BILL_ONLY,
        window_minutes=20,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many BILL_PAY events appear for the same account_id in [t-20m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 3 (Page 12)
    FeatureSpec(
        name="f.card_30m",
        table_row=3,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=30,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many CARD_TXN events appear for the same card_id in [t-30m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 4 (Page 12)
    FeatureSpec(
        name="f.card_cnt_5m",
        table_row=4,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=5,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many CARD_TXN events appear for the same card_id in [t-5m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 5 (Page 12)
    FeatureSpec(
        name="f.card_count_10m",
        table_row=5,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=10,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many CARD_TXN events appear for the same card_id in [t-10m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 6 (Page 12)
    FeatureSpec(
        name="f.card_max_120m",
        table_row=6,
        pdf_page=12,
        aggregation=AggregationKind.MAX_AMOUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=120,
        include_current=True,
        empty_is_zero=False,
        value_type="int",
        target_field="amount",
        description=(
            "Largest event.amount across CARD_TXN of the same card_id in [t-120m, t]. "
            "Counts this event too if it qualifies. Missing if none qualify."
        ),
    ),
    # Row 7 (Page 12)
    FeatureSpec(
        name="f.card_max_30m",
        table_row=7,
        pdf_page=12,
        aggregation=AggregationKind.MAX_AMOUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=30,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        target_field="amount",
        description=(
            "Largest event.amount across CARD_TXN of the same card_id in [t-30m, t]. "
            "Does not count this event. Missing if none qualify."
        ),
    ),
    # Row 8 (Page 12)
    FeatureSpec(
        name="f.card_txn_15m",
        table_row=8,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=15,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many CARD_TXN events appear for the same card_id in [t-15m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 9 (Page 12)
    FeatureSpec(
        name="f.cash_count_60m",
        table_row=9,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_MFS_ONLY,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many MFS_CASHOUT events appear for the same customer.id in [t-60m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 10 (Page 12)
    FeatureSpec(
        name="f.cash_max_45m",
        table_row=10,
        pdf_page=12,
        aggregation=AggregationKind.MAX_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_MFS_ONLY,
        window_minutes=45,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        target_field="amount",
        description=(
            "Largest event.amount across MFS_CASHOUT of the same account_id in [t-45m, t]. "
            "Does not count this event. Missing if none qualify."
        ),
    ),
    # Row 11 (Page 12)
    FeatureSpec(
        name="f.cashouts_10m",
        table_row=11,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_MFS_ONLY,
        window_minutes=10,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many MFS_CASHOUT events appear for the same account_id in [t-10m, t]. "
            "Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 12 (Page 12)
    FeatureSpec(
        name="f.cp_senders_30m",
        table_row=12,
        pdf_page=12,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.COUNTERPARTY_ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=30,
        include_current=True,
        empty_is_zero=True,
        value_type="int",
        target_field="account_id",
        description=(
            "How many distinct event.account_id values appear across TRANSFER to the same "
            "counterparty.account_id in [t-30m, t]. Counts this event too if it qualifies. "
            "0 if none qualify."
        ),
    ),
    # Row 13 (Page 12)
    FeatureSpec(
        name="f.cust_amt_60m",
        table_row=13,
        pdf_page=12,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_TRANSFER_AND_LOGIN,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        description=(
            "Sum of event.amount (events without event.amount are skipped) across TRANSFER and "
            "LOGIN of the same customer.id in [t-60m, t]. Does not count this event. "
            "0 if none qualify."
        ),
    ),
    # Row 14 (Page 12)
    FeatureSpec(
        name="f.dev_big_60m",
        table_row=14,
        pdf_page=12,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.DEVICE_ID,
        event_types=_TRANSFER_AND_MFS,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.AMOUNT_GTE_10000,
        description=(
            "How many events appear across TRANSFER and MFS_CASHOUT with event.amount >= 10000 "
            "of the same device_id in [t-60m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 15 (Page 13)
    FeatureSpec(
        name="f.dev_fail_30m",
        table_row=15,
        pdf_page=13,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.DEVICE_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=30,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "How many LOGIN events with event.success == false appear for the same device_id in "
            "[t-30m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 16 (Page 13)
    FeatureSpec(
        name="f.dev_people_60m",
        table_row=16,
        pdf_page=13,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.DEVICE_ID,
        event_types=_TRANSFER_AND_LOGIN,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="customer.id",
        description=(
            "How many distinct event.customer.id values appear across LOGIN and TRANSFER of the "
            "same device_id in [t-60m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 17 (Page 13)
    FeatureSpec(
        name="f.devices_60m",
        table_row=17,
        pdf_page=13,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="device_id",
        description=(
            "How many distinct event.device_id values appear across LOGIN of the same "
            "customer.id in [t-60m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 18 (Page 13)
    FeatureSpec(
        name="f.failed_25m",
        table_row=18,
        pdf_page=13,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=25,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "How many LOGIN events with event.success == false appear for the same customer.id "
            "in [t-25m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 19 (Page 13) — N in {20, 30, 45, 60} explicitly expanded
    FeatureSpec(
        name="f.failed_logins_20m",
        table_row=19,
        pdf_page=13,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=20,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "How many LOGIN events with event.success == false appear for the same customer.id "
            "in [t-20m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.failed_logins_30m",
        table_row=19,
        pdf_page=13,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=30,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "How many LOGIN events with event.success == false appear for the same customer.id "
            "in [t-30m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.failed_logins_45m",
        table_row=19,
        pdf_page=13,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=45,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "How many LOGIN events with event.success == false appear for the same customer.id "
            "in [t-45m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.failed_logins_60m",
        table_row=19,
        pdf_page=13,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "How many LOGIN events with event.success == false appear for the same customer.id "
            "in [t-60m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 20 (Page 13)
    FeatureSpec(
        name="f.last_memo",
        table_row=20,
        pdf_page=13,
        aggregation=AggregationKind.LATEST_VALUE,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="str",
        target_field="memo",
        description=(
            "The event.memo of the latest earlier TRANSFER of the same account_id. "
            "Missing if there is none, or if that event has no event.memo (or null)."
        ),
    ),
    # Row 21 (Page 13)
    FeatureSpec(
        name="f.last_out_memo",
        table_row=21,
        pdf_page=13,
        aggregation=AggregationKind.LATEST_VALUE,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_TRANSFER_AND_MFS,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="str",
        target_field="memo",
        description=(
            "The event.memo of the latest earlier event among TRANSFER and MFS_CASHOUT of the "
            "same account_id. Missing if there is none, or if that event has no event.memo."
        ),
    ),
    # Row 22 (Page 13)
    FeatureSpec(
        name="f.last_reset_method",
        table_row=22,
        pdf_page=13,
        aggregation=AggregationKind.LATEST_VALUE,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_PASSWORD_RESET_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="str",
        target_field="method",
        description=(
            "The event.method of the latest earlier PASSWORD_RESET of the same customer.id. "
            "Missing if there is none, or if that event has no event.method."
        ),
    ),
    # Row 23 (Page 13)
    FeatureSpec(
        name="f.mins_since_device_change",
        table_row=23,
        pdf_page=13,
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_DEVICE_CHANGE_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        description=(
            "Whole minutes, rounded down, since the latest earlier DEVICE_CHANGE of the same "
            "customer.id. Missing if there is none."
        ),
    ),
    # Row 24 (Page 13)
    FeatureSpec(
        name="f.mins_since_fail",
        table_row=24,
        pdf_page=13,
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_FAILED,
        description=(
            "Whole minutes, rounded down, since the latest earlier LOGIN with event.success == "
            "false of the same customer.id. Missing if there is none."
        ),
    ),
    # Row 25 (Page 14)
    FeatureSpec(
        name="f.mins_since_login",
        table_row=25,
        pdf_page=14,
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_LOGIN_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        filter_kind=EventFilterKind.LOGIN_SUCCEEDED,
        description=(
            "Whole minutes, rounded down, since the latest earlier LOGIN with event.success == "
            "true of the same customer.id. Missing if there is none."
        ),
    ),
    # Row 26 (Page 14)
    FeatureSpec(
        name="f.mins_since_out",
        table_row=26,
        pdf_page=14,
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        description=(
            "Whole minutes, rounded down, since the latest earlier outgoing payment (TRANSFER, "
            "MFS_CASHOUT, CARD_TXN, BILL_PAY) of the same account_id. Missing if there is none."
        ),
    ),
    # Row 27 (Page 14)
    FeatureSpec(
        name="f.mins_since_reset",
        table_row=27,
        pdf_page=14,
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_PASSWORD_RESET_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        description=(
            "Whole minutes, rounded down, since the latest earlier PASSWORD_RESET of the same "
            "customer.id. Missing if there is none."
        ),
    ),
    # Row 28 (Page 14)
    FeatureSpec(
        name="f.mins_since_sim_swap",
        table_row=28,
        pdf_page=14,
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_SIM_SWAP_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        description=(
            "Whole minutes, rounded down, since the latest earlier SIM_SWAP of the same "
            "customer.id. Missing if there is none."
        ),
    ),
    # Row 29 (Page 14)
    FeatureSpec(
        name="f.new_device",
        table_row=29,
        pdf_page=14,
        aggregation=AggregationKind.LATEST_VALUE,
        entity_key=EntityKey.CUSTOMER_ID,
        event_types=_DEVICE_CHANGE_ONLY,
        window_minutes=None,
        include_current=False,
        empty_is_zero=False,
        value_type="str",
        target_field="new_device_id",
        description=(
            "The event.new_device_id of the latest earlier DEVICE_CHANGE of the same "
            "customer.id. Missing if there is none, or if that event has no event.new_device_id."
        ),
    ),
    # Row 30 (Page 14)
    FeatureSpec(
        name="f.out_cnt_60m",
        table_row=30,
        pdf_page=14,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) appear for the "
            "same account_id in [t-60m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 31 (Page 14) — N in {10, 15, 20, 25, 30} explicitly expanded
    FeatureSpec(
        name="f.out_count_10m",
        table_row=31,
        pdf_page=14,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=10,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) appear for the "
            "same account_id in [t-10m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_count_15m",
        table_row=31,
        pdf_page=14,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=15,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) appear for the "
            "same account_id in [t-15m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_count_20m",
        table_row=31,
        pdf_page=14,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=20,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) appear for the "
            "same account_id in [t-20m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_count_25m",
        table_row=31,
        pdf_page=14,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=25,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) appear for the "
            "same account_id in [t-25m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_count_30m",
        table_row=31,
        pdf_page=14,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=30,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        description=(
            "How many outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) appear for the "
            "same account_id in [t-30m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 32 (Page 14)
    FeatureSpec(
        name="f.out_new_sum_90m",
        table_row=32,
        pdf_page=14,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=90,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        filter_kind=EventFilterKind.COUNTERPARTY_FIRST_SEEN_MISSING,
        description=(
            "Sum of event.amount across TRANSFER with counterparty.first_seen missing or null of "
            "the same account_id in [t-90m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 33 (Page 14)
    FeatureSpec(
        name="f.out_sum_30m_inc",
        table_row=33,
        pdf_page=14,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=30,
        include_current=True,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        description=(
            "Sum of event.amount across outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, "
            "BILL_PAY) of the same account_id in [t-30m, t]. Counts this event too if it "
            "qualifies. 0 if none qualify."
        ),
    ),
    # Row 34 (Page 14) — N in {15, 30, 60, 90} explicitly expanded
    FeatureSpec(
        name="f.out_sum_15m",
        table_row=34,
        pdf_page=14,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=15,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        description=(
            "Sum of event.amount across outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, "
            "BILL_PAY) of the same account_id in [t-15m, t]. Does not count this event. "
            "0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_sum_30m",
        table_row=34,
        pdf_page=14,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=30,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        description=(
            "Sum of event.amount across outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, "
            "BILL_PAY) of the same account_id in [t-30m, t]. Does not count this event. "
            "0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_sum_60m",
        table_row=34,
        pdf_page=14,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        description=(
            "Sum of event.amount across outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, "
            "BILL_PAY) of the same account_id in [t-60m, t]. Does not count this event. "
            "0 if none qualify."
        ),
    ),
    FeatureSpec(
        name="f.out_sum_90m",
        table_row=34,
        pdf_page=14,
        aggregation=AggregationKind.SUM_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=OUT_4_EVENT_TYPES,
        window_minutes=90,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="amount",
        description=(
            "Sum of event.amount across outgoing events (TRANSFER, MFS_CASHOUT, CARD_TXN, "
            "BILL_PAY) of the same account_id in [t-90m, t]. Does not count this event. "
            "0 if none qualify."
        ),
    ),
    # Row 35 (Page 14)
    FeatureSpec(
        name="f.payers_60m",
        table_row=35,
        pdf_page=14,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.COUNTERPARTY_ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=60,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        target_field="account_id",
        description=(
            "How many distinct event.account_id values appear across TRANSFER to the same "
            "counterparty.account_id in [t-60m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 36 (Page 14)
    FeatureSpec(
        name="f.senders_15m",
        table_row=36,
        pdf_page=14,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.COUNTERPARTY_ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=15,
        include_current=True,
        empty_is_zero=True,
        value_type="int",
        target_field="account_id",
        description=(
            "How many distinct event.account_id values appear across TRANSFER to the same "
            "counterparty.account_id in [t-15m, t]. Counts this event too if it qualifies. "
            "0 if none qualify."
        ),
    ),
    # Row 37 (Page 15)
    FeatureSpec(
        name="f.senders_to_cp_60m",
        table_row=37,
        pdf_page=15,
        aggregation=AggregationKind.DISTINCT_COUNT,
        entity_key=EntityKey.COUNTERPARTY_ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=60,
        include_current=True,
        empty_is_zero=True,
        value_type="int",
        target_field="account_id",
        description=(
            "How many distinct event.account_id values appear across TRANSFER to the same "
            "counterparty.account_id in [t-60m, t]. Counts this event too if it qualifies. "
            "0 if none qualify."
        ),
    ),
    # Row 38 (Page 15)
    FeatureSpec(
        name="f.small_card_10m",
        table_row=38,
        pdf_page=15,
        aggregation=AggregationKind.COUNT,
        entity_key=EntityKey.CARD_ID,
        event_types=_CARD_ONLY,
        window_minutes=10,
        include_current=False,
        empty_is_zero=True,
        value_type="int",
        filter_kind=EventFilterKind.AMOUNT_LTE_100,
        description=(
            "How many CARD_TXN events with event.amount <= 100 appear for the same card_id in "
            "[t-10m, t]. Does not count this event. 0 if none qualify."
        ),
    ),
    # Row 39 (Page 15)
    FeatureSpec(
        name="f.tr_max_60m",
        table_row=39,
        pdf_page=15,
        aggregation=AggregationKind.MAX_AMOUNT,
        entity_key=EntityKey.ACCOUNT_ID,
        event_types=_TRANSFER_ONLY,
        window_minutes=60,
        include_current=False,
        empty_is_zero=False,
        value_type="int",
        target_field="amount",
        description=(
            "Largest event.amount across TRANSFER of the same account_id in [t-60m, t]. "
            "Does not count this event. Missing if none qualify."
        ),
    ),
)

if len(_EXPLICIT_FEATURE_SPECS) != 49:
    raise AssertionError(
        "Expected 49 explicit features in catalog, found " + str(len(_EXPLICIT_FEATURE_SPECS))
    )

if len({spec.name for spec in _EXPLICIT_FEATURE_SPECS}) != 49:
    raise AssertionError("Duplicate feature name detected in _EXPLICIT_FEATURE_SPECS")

ALL_FEATURE_NAMES: tuple[str, ...] = tuple(spec.name for spec in _EXPLICIT_FEATURE_SPECS)
ALL_FEATURE_NAME_SET: frozenset[str] = frozenset(ALL_FEATURE_NAMES)
FEATURE_CATALOG: dict[str, FeatureSpec] = {spec.name: spec for spec in _EXPLICIT_FEATURE_SPECS}


__all__ = [
    "ALL_FEATURE_NAMES",
    "ALL_FEATURE_NAME_SET",
    "AggregationKind",
    "EventFilterKind",
    "FEATURE_CATALOG",
    "FeatureSpec",
    "OUT_4_EVENT_TYPES",
]
