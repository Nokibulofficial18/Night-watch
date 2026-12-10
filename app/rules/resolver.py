"""Deterministic 93-keyword semantic resolver (36 event.*, 8 built-in facts, 49 f.* features)."""

from dataclasses import dataclass
import re
from typing import Any

from app.domain.constants import (
    AgeBand,
    CustomerSegment,
    EntryMode,
    EventType,
    Rail,
    Verdict,
)
from app.domain.errors import CompilationFailedError
from app.domain.feature_catalog import (
    FEATURE_CATALOG,
    OUT_4_EVENT_TYPES,
    AggregationKind,
    EventFilterKind,
)
from app.domain.history import EntityKey

# ---------------------------------------------------------------------------
# 1. Exact 49-Feature Semantic Signature Index (Zero String Templates!)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FeatureSemanticKey:
    aggregation: AggregationKind
    target_field: str | None
    entity_key: EntityKey
    event_types: frozenset[EventType]
    filter_kind: EventFilterKind
    window_minutes: int | None
    include_current: bool


_CATALOG_BY_SIGNATURE: dict[FeatureSemanticKey, str] = {}
for _feat_name, _spec in FEATURE_CATALOG.items():
    _sig = FeatureSemanticKey(
        aggregation=_spec.aggregation,
        target_field=_spec.target_field,
        entity_key=_spec.entity_key,
        event_types=_spec.event_types,
        filter_kind=_spec.filter_kind,
        window_minutes=_spec.window_minutes,
        include_current=_spec.include_current,
    )
    if _sig in _CATALOG_BY_SIGNATURE:
        raise AssertionError(f"Duplicate feature semantic signature for {_feat_name}")
    _CATALOG_BY_SIGNATURE[_sig] = _feat_name

if len(_CATALOG_BY_SIGNATURE) != 49:
    raise AssertionError("Expected all 49 features to have unique semantic signatures")


def lookup_feature_by_semantics(
    *,
    aggregation: AggregationKind,
    target_field: str | None,
    entity_key: EntityKey,
    event_types: frozenset[EventType],
    filter_kind: EventFilterKind,
    window_minutes: int | None,
    include_current_explicit: bool | None,
    mentioned_earlier_or_already: bool = False,
) -> str:
    """
    Resolve a parsed historical feature description against the official 49-entry catalog.
    If the grammatical feature description specifies a window, entity key, or filter combination
    absent from the Keyword Table (e.g., failed logins in 15 minutes), returns a canonical
    'undefined.feature_*' identifier that evaluates as a missing fact at runtime (§1.6 item 5).
    """
    if include_current_explicit is True:
        sig = FeatureSemanticKey(
            aggregation=aggregation,
            target_field=target_field,
            entity_key=entity_key,
            event_types=event_types,
            filter_kind=filter_kind,
            window_minutes=window_minutes,
            include_current=True,
        )
        return _CATALOG_BY_SIGNATURE.get(sig, _make_undefined_feature_id(sig))

    if include_current_explicit is False or mentioned_earlier_or_already:
        sig = FeatureSemanticKey(
            aggregation=aggregation,
            target_field=target_field,
            entity_key=entity_key,
            event_types=event_types,
            filter_kind=filter_kind,
            window_minutes=window_minutes,
            include_current=False,
        )
        return _CATALOG_BY_SIGNATURE.get(sig, _make_undefined_feature_id(sig))

    # Neither explicit inclusion nor explicit exclusion/earlier was stated:
    sig_exc = FeatureSemanticKey(
        aggregation=aggregation,
        target_field=target_field,
        entity_key=entity_key,
        event_types=event_types,
        filter_kind=filter_kind,
        window_minutes=window_minutes,
        include_current=False,
    )
    sig_inc = FeatureSemanticKey(
        aggregation=aggregation,
        target_field=target_field,
        entity_key=entity_key,
        event_types=event_types,
        filter_kind=filter_kind,
        window_minutes=window_minutes,
        include_current=True,
    )
    in_exc = sig_exc in _CATALOG_BY_SIGNATURE
    in_inc = sig_inc in _CATALOG_BY_SIGNATURE
    if in_exc and not in_inc:
        return _CATALOG_BY_SIGNATURE[sig_exc]
    if in_inc and not in_exc:
        return _CATALOG_BY_SIGNATURE[sig_inc]
    if in_exc and in_inc:
        # Both exist (e.g. 30m out sum, 60m cp senders); default to non-inclusive unless stated
        return _CATALOG_BY_SIGNATURE[sig_exc]
    return _make_undefined_feature_id(sig_exc)


def _make_undefined_feature_id(sig: FeatureSemanticKey) -> str:
    ev_tag = "_".join(sorted(e.value.lower() for e in sig.event_types))
    win_tag = f"{sig.window_minutes}m" if sig.window_minutes is not None else "night"
    inc_tag = "inc" if sig.include_current else "exc"
    return (
        f"undefined.feature_{sig.aggregation.value.lower()}_{ev_tag}_"
        f"{sig.entity_key.name.lower()}_{win_tag}_{inc_tag}"
    )


# ---------------------------------------------------------------------------
# 2. Published Enum & Event-Type Plain-Word Dictionaries (§1.7 & §2)
# ---------------------------------------------------------------------------

EVENT_TYPE_PLAIN_ALIASES: dict[str, str] = {
    "login": EventType.LOGIN.value,
    "log in": EventType.LOGIN.value,
    "login attempt": EventType.LOGIN.value,
    "device change": EventType.DEVICE_CHANGE.value,
    "change of device": EventType.DEVICE_CHANGE.value,
    "sim swap": EventType.SIM_SWAP.value,
    "sim card swap": EventType.SIM_SWAP.value,
    "sim card replacement": EventType.SIM_SWAP.value,
    "sim replacement": EventType.SIM_SWAP.value,
    "password reset": EventType.PASSWORD_RESET.value,
    "reset of password": EventType.PASSWORD_RESET.value,
    "beneficiary add": EventType.BENEFICIARY_ADD.value,
    "beneficiary addition": EventType.BENEFICIARY_ADD.value,
    "adding a beneficiary": EventType.BENEFICIARY_ADD.value,
    "transfer": EventType.TRANSFER.value,
    "bank transfer": EventType.TRANSFER.value,
    "money transfer": EventType.TRANSFER.value,
    "mfs cash-out": EventType.MFS_CASHOUT.value,
    "mfs cash out": EventType.MFS_CASHOUT.value,
    "mfs cashout": EventType.MFS_CASHOUT.value,
    "mobile financial services cash-out": EventType.MFS_CASHOUT.value,
    "card payment": EventType.CARD_TXN.value,
    "card transaction": EventType.CARD_TXN.value,
    "payment with the customer's card": EventType.CARD_TXN.value,
    "bill payment": EventType.BILL_PAY.value,
    "bill pay": EventType.BILL_PAY.value,
    "salary credit": EventType.SALARY_CREDIT.value,
    "incoming remittance": EventType.REMITTANCE_IN.value,
    "remittance": EventType.REMITTANCE_IN.value,
    "remittance in": EventType.REMITTANCE_IN.value,
    "analyst verdict": EventType.ANALYST_VERDICT.value,
    "analysts' verdict": EventType.ANALYST_VERDICT.value,
    "analysts verdict": EventType.ANALYST_VERDICT.value,
}

RAIL_PLAIN_ALIASES: dict[str, str] = {
    "npsb": Rail.NPSB.value,
    "beftn": Rail.BEFTN.value,
    "rtgs": Rail.RTGS.value,
    "internal": Rail.INTERNAL.value,
    "internal rail": Rail.INTERNAL.value,
    "internal transfer": Rail.INTERNAL.value,
    "within the bank": Rail.INTERNAL.value,
    "at this bank": Rail.INTERNAL.value,
}

SEGMENT_PLAIN_ALIASES: dict[str, str] = {
    "student": CustomerSegment.STUDENT.value,
    "students": CustomerSegment.STUDENT.value,
    "student customer": CustomerSegment.STUDENT.value,
    "student customers": CustomerSegment.STUDENT.value,
    "salaried": CustomerSegment.SALARIED.value,
    "salaried customer": CustomerSegment.SALARIED.value,
    "salaried customers": CustomerSegment.SALARIED.value,
    "business": CustomerSegment.BUSINESS.value,
    "business customer": CustomerSegment.BUSINESS.value,
    "business customers": CustomerSegment.BUSINESS.value,
    "elderly": CustomerSegment.ELDERLY.value,
    "elderly customer": CustomerSegment.ELDERLY.value,
    "elderly customers": CustomerSegment.ELDERLY.value,
    "expat family": CustomerSegment.EXPAT_FAMILY.value,
    "expat_family": CustomerSegment.EXPAT_FAMILY.value,
    "expat family customer": CustomerSegment.EXPAT_FAMILY.value,
    "expat family customers": CustomerSegment.EXPAT_FAMILY.value,
    "general": CustomerSegment.GENERAL.value,
    "general customer": CustomerSegment.GENERAL.value,
    "general customers": CustomerSegment.GENERAL.value,
}

AGE_BAND_PLAIN_ALIASES: dict[str, str] = {
    "18-25": AgeBand.AGE_18_25.value,
    "18 to 25": AgeBand.AGE_18_25.value,
    "aged 18-25": AgeBand.AGE_18_25.value,
    "aged 18 to 25": AgeBand.AGE_18_25.value,
    "26-35": AgeBand.AGE_26_35.value,
    "26 to 35": AgeBand.AGE_26_35.value,
    "aged 26-35": AgeBand.AGE_26_35.value,
    "aged 26 to 35": AgeBand.AGE_26_35.value,
    "36-45": AgeBand.AGE_36_45.value,
    "36 to 45": AgeBand.AGE_36_45.value,
    "aged 36-45": AgeBand.AGE_36_45.value,
    "aged 36 to 45": AgeBand.AGE_36_45.value,
    "46-59": AgeBand.AGE_46_59.value,
    "46 to 59": AgeBand.AGE_46_59.value,
    "aged 46-59": AgeBand.AGE_46_59.value,
    "aged 46 to 59": AgeBand.AGE_46_59.value,
    "60+": AgeBand.AGE_60_PLUS.value,
    "60 or more": AgeBand.AGE_60_PLUS.value,
    "60 or older": AgeBand.AGE_60_PLUS.value,
    "at least 60": AgeBand.AGE_60_PLUS.value,
    "aged 60+": AgeBand.AGE_60_PLUS.value,
    "aged 60 or more": AgeBand.AGE_60_PLUS.value,
    "aged 60 or older": AgeBand.AGE_60_PLUS.value,
}

ENTRY_MODE_PLAIN_ALIASES: dict[str, str] = {
    "online": EntryMode.ONLINE.value,
    "pos": EntryMode.POS.value,
    "point of sale": EntryMode.POS.value,
    "at a point of sale": EntryMode.POS.value,
    "at point of sale": EntryMode.POS.value,
}

VERDICT_PLAIN_ALIASES: dict[str, str] = {
    "fraud": Verdict.FRAUD.value,
    "fraudulent": Verdict.FRAUD.value,
    "legit": Verdict.LEGIT.value,
    "legitimate": Verdict.LEGIT.value,
}

ENUM_ALIASES_BY_FACT: dict[str, dict[str, str]] = {
    "event.type": EVENT_TYPE_PLAIN_ALIASES,
    "event.rail": RAIL_PLAIN_ALIASES,
    "event.customer.segment": SEGMENT_PLAIN_ALIASES,
    "event.customer.age_band": AGE_BAND_PLAIN_ALIASES,
    "event.entry_mode": ENTRY_MODE_PLAIN_ALIASES,
    "event.verdict": VERDICT_PLAIN_ALIASES,
}


def try_resolve_plain_enum_value(fact_name: str, raw_phrase: str) -> str | None:
    """Resolve an unquoted plain-word enum phrase for a known enum fact, or return None."""
    table = ENUM_ALIASES_BY_FACT.get(fact_name)
    if table is None:
        return None
    cleaned = re.sub(r"^(?:an?|the)\s+", "", raw_phrase.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return table.get(cleaned)


# ---------------------------------------------------------------------------
# 3. Historical Event-Set & Subject Noun-Phrase Resolution
# ---------------------------------------------------------------------------

_OUT_4_RE = re.compile(
    r"(?:outgoing\s+(?:payments?|transactions?|events?)\s*)?"
    r"\(?\s*(?:an?\s+|the\s+)?"
    r"transfers?\s*,\s*(?:an?\s+)?mfs\s+cash[- ]?outs?\s*,\s*(?:an?\s+)?card\s+(?:payments?|transactions?)\s+"
    r"(?:or|and)\s+(?:an?\s+)?bill\s+(?:payments?|pays?)\s*\)?",
    re.IGNORECASE,
)


def extract_historical_event_set(phrase: str) -> frozenset[EventType] | None:
    """Identify the qualifying EventType set mentioned in a historical feature phrase."""
    low = phrase.lower()
    if _OUT_4_RE.search(low):
        return OUT_4_EVENT_TYPES

    # Two-event combinations in Keyword Table: {TRANSFER, LOGIN} and {TRANSFER, MFS_CASHOUT}
    if re.search(
        r"\b(?:transfers?\s+(?:or|and)\s+logins?|logins?\s+(?:or|and)\s+transfers?)\b",
        low,
    ):
        return frozenset({EventType.TRANSFER, EventType.LOGIN})

    if re.search(
        r"\b(?:transfers?\s+(?:or|and)\s+mfs\s+cash[- ]?outs?|mfs\s+cash[- ]?outs?\s+(?:or|and)\s+transfers?)\b",
        low,
    ):
        return frozenset({EventType.TRANSFER, EventType.MFS_CASHOUT})

    # Single event types
    has_transfer = bool(re.search(r"\btransfers?\b", low))
    has_mfs = bool(re.search(r"\bmfs\s+cash[- ]?outs?\b|\bcash[- ]?outs?\b", low))
    has_card = bool(re.search(r"\bcard\s+(?:payments?|transactions?)\b", low))
    has_bill = bool(re.search(r"\bbill\s+(?:payments?|pays?)\b", low))
    has_login = bool(re.search(r"\blogins?\b|\blog\s+in\b|\blogged\s+in\b|\blogging\s+in\b", low))
    has_sim = bool(
        re.search(
            r"\bsim\s+(?:card\s+)?(?:(?:was|is|had\s+been)\s+(?:last\s+)?)?(?:swaps?|swapped|replacements?|replaced)\b",
            low,
        )
    )
    has_dev_change = bool(
        re.search(
            r"\bdevice\s+changes?\b|\bchanged\s+devices?\b|\bdevice\s+(?:was|is)\s+(?:last\s+)?changed\b",
            low,
        )
    )
    has_pw_reset = bool(
        re.search(r"\bpassword\s+resets?\b|\bpassword\s+was\s+(?:last\s+)?reset\b|\breset\s+(?:their\s+)?password\b", low)
    )

    matched: set[EventType] = set()
    if has_transfer:
        matched.add(EventType.TRANSFER)
    if has_mfs:
        matched.add(EventType.MFS_CASHOUT)
    if has_card:
        matched.add(EventType.CARD_TXN)
    if has_bill:
        matched.add(EventType.BILL_PAY)
    if has_login:
        matched.add(EventType.LOGIN)
    if has_sim:
        matched.add(EventType.SIM_SWAP)
    if has_dev_change:
        matched.add(EventType.DEVICE_CHANGE)
    if has_pw_reset:
        matched.add(EventType.PASSWORD_RESET)

    if len(matched) == 1:
        return frozenset(matched)
    if matched == OUT_4_EVENT_TYPES:
        return OUT_4_EVENT_TYPES
    if matched:
        return frozenset(matched)
    return None


def extract_entity_scope(phrase: str, *, default_for_events: frozenset[EventType] | None = None) -> EntityKey | None:
    """Determine which of the 5 official join keys a historical feature phrase scopes over."""
    low = phrase.lower()

    # Explicit "of/from/for/by/on/to the same <entity>" or "of/from/for/by/on/to this <entity>"
    if re.search(
        r"\b(?:to|of|for)\s+(?:the\s+same|this|that|the)\s+(?:payee(?:\s+account)?|counterparty(?:\s+account)?)\b",
        low,
    ):
        return EntityKey.COUNTERPARTY_ACCOUNT_ID
    if re.search(r"\b(?:of|on|with|for|from)\s+(?:the\s+same|this|the)\s+card\b", low):
        return EntityKey.CARD_ID
    if re.search(r"\b(?:of|on|from|with|for|by|using)\s+(?:the\s+same|this|the)\s+device\b", low):
        return EntityKey.DEVICE_ID
    if re.search(r"\b(?:of|from|for|by|on)\s+(?:the\s+same|this|their|the)\s+account\b", low):
        return EntityKey.ACCOUNT_ID
    if re.search(r"\b(?:of|for|by|from)\s+(?:the\s+same|this|the)\s+customer\b", low):
        return EntityKey.CUSTOMER_ID

    # Subject-led scoping ("this card ...", "this device ...", "this account ...", "the customer ...")
    if re.search(r"^(?:the\s+|this\s+|their\s+)?(?:payee(?:\s+account)?|counterparty(?:\s+account)?)\b", low):
        return EntityKey.COUNTERPARTY_ACCOUNT_ID
    if re.search(r"^(?:the\s+|this\s+|their\s+)?card\b", low):
        return EntityKey.CARD_ID
    if re.search(r"^(?:the\s+|this\s+|their\s+)?device\b", low):
        return EntityKey.DEVICE_ID
    if re.search(r"^(?:the\s+|this\s+|their\s+)?account(?:'s)?\b", low):
        return EntityKey.ACCOUNT_ID
    if re.search(r"^(?:the\s+|this\s+)?(?:customer(?:'s)?|they|their)\b", low):
        return EntityKey.CUSTOMER_ID

    # Secondary check anywhere in phrase when unambiguous
    if re.search(r"\bsame\s+payee\b|\bthis\s+payee\b", low):
        return EntityKey.COUNTERPARTY_ACCOUNT_ID
    if re.search(r"\bsame\s+card\b|\bthis\s+card\b", low):
        return EntityKey.CARD_ID
    if re.search(r"\bsame\s+device\b|\bthis\s+device\b", low):
        return EntityKey.DEVICE_ID
    if re.search(r"\bsame\s+account\b|\bthis\s+account\b", low):
        return EntityKey.ACCOUNT_ID
    if re.search(r"\bsame\s+customer\b|\bthis\s+customer\b|\bcustomer's\b", low):
        return EntityKey.CUSTOMER_ID

    if default_for_events is not None:
        if default_for_events == frozenset({EventType.CARD_TXN}):
            return EntityKey.CARD_ID
        if default_for_events <= frozenset(
            {
                EventType.LOGIN,
                EventType.SIM_SWAP,
                EventType.DEVICE_CHANGE,
                EventType.PASSWORD_RESET,
            }
        ):
            return EntityKey.CUSTOMER_ID
        if default_for_events == OUT_4_EVENT_TYPES or default_for_events == frozenset({EventType.BILL_PAY}):
            return EntityKey.ACCOUNT_ID

    return None


def _detect_include_current(low: str) -> tuple[bool | None, bool]:
    """
    Return (include_current_explicit, mentioned_earlier_or_already).
    Note: In Rule Language §2 (e.g. f.agents_90m p. 11), 'earlier' can appear alongside
    'the current event also counts' — explicit inclusion always wins when present.
    """
    if re.search(
        r"\b(?:including\s+this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction)|"
        r"counting\s+this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction)(?:\s+too|\s+as\s+well)?|"
        r"(?:the\s+)?current\s+(?:event|one|transfer|payment|cash[- ]?out|transaction)\s+also\s+counts|"
        r"this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction)\s+also\s+counts|"
        r"with\s+this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction)\s+included)\b",
        low,
    ):
        return True, False

    if re.search(
        r"\b(?:does\s+not\s+count(?:\s+this\s+(?:event|one))?|"
        r"(?:not|without)\s+counting\s+this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction)|"
        r"excluding\s+this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction))\b",
        low,
    ):
        return False, True

    mentioned_earlier = bool(re.search(r"\b(?:earlier|already|previous|prior)\b", low))
    return None, mentioned_earlier


def _detect_extra_filter(low: str, event_set: frozenset[EventType]) -> EventFilterKind:
    if EventType.LOGIN in event_set and len(event_set) == 1:
        if re.search(
            r"\b(?:failed|unsuccessful|did\s+not\s+(?:work|succeed)|"
            r"success\s+(?:equals|is)\s+false|failed\s+to\s+log\s+in)\b",
            low,
        ):
            return EventFilterKind.LOGIN_FAILED
        if re.search(
            r"\b(?:successful|succeeded|worked|success\s+(?:equals|is)\s+true)\b",
            low,
        ):
            return EventFilterKind.LOGIN_SUCCEEDED

    if re.search(
        r"\b(?:(?:amount|of|for|worth)\s+(?:is\s+)?(?:at\s+least\s+10000|10000(?:\s+taka)?\s+or\s+more)|"
        r"at\s+least\s+10000(?:\s+taka)?|10000(?:\s+taka)?\s+or\s+more)\b",
        low,
    ):
        return EventFilterKind.AMOUNT_GTE_10000

    if re.search(
        r"\b(?:(?:amount|of|for|worth)\s+(?:is\s+)?(?:at\s+most\s+100|no\s+more\s+than\s+100|100(?:\s+taka)?\s+or\s+less)|"
        r"(?:at\s+most|no\s+more\s+than)\s+100(?:\s+taka)?|100(?:\s+taka)?\s+or\s+less)\b",
        low,
    ):
        return EventFilterKind.AMOUNT_LTE_100

    if EventType.TRANSFER in event_set and re.search(
        r"\b(?:new\s+payees?|payees?\s+(?:they\s+have\s+|this\s+customer\s+has\s+|the\s+customer\s+has\s+)?never\s+paid\s+before|"
        r"first[- ]seen(?:\s+date)?\s+is\s+missing\s+or\s+null)\b",
        low,
    ):
        return EventFilterKind.COUNTERPARTY_FIRST_SEEN_MISSING

    return EventFilterKind.NONE


def try_resolve_historical_feature_subject(subject: str) -> str | None:
    """
    Attempt to resolve a noun-phrase subject describing a historical metric (windowed count/sum/
    max/distinct, latest field, or minutes-since) to one of the 49 official f.* features
    (or an 'undefined.feature_*' identifier if it describes an undefined historical window/metric).
    Returns None if `subject` is not a historical feature phrase.
    """
    low = re.sub(r"\s+", " ", subject.strip().lower())

    # --- A. Built-in beneficiary minutes check BEFORE f.mins_since_* ---
    if re.search(r"\badded\b.*\bbeneficiary\b|\bbeneficiary\b.*\badded\b", low) and re.search(
        r"\bminutes?\b", low
    ):
        return "counterparty.mins_since_beneficiary_add"

    # --- B. Full-night latest field features (f.last_memo, f.last_out_memo, f.last_reset_method, f.new_device) ---
    if re.search(r"\b(?:latest|last|most\s+recent|previous)\b", low) and not re.search(
        r"\bminutes?\b|\bin\s+the\s+\d+\s+minutes?\b", low
    ):
        if re.search(r"\bmemo\b", low):
            ev_set = extract_historical_event_set(low)
            if ev_set == frozenset({EventType.TRANSFER, EventType.MFS_CASHOUT}) or re.search(
                r"\boutgoing\b", low
            ):
                return lookup_feature_by_semantics(
                    aggregation=AggregationKind.LATEST_VALUE,
                    target_field="memo",
                    entity_key=EntityKey.ACCOUNT_ID,
                    event_types=frozenset({EventType.TRANSFER, EventType.MFS_CASHOUT}),
                    filter_kind=EventFilterKind.NONE,
                    window_minutes=None,
                    include_current_explicit=False,
                )
            if ev_set == frozenset({EventType.TRANSFER}):
                return lookup_feature_by_semantics(
                    aggregation=AggregationKind.LATEST_VALUE,
                    target_field="memo",
                    entity_key=EntityKey.ACCOUNT_ID,
                    event_types=frozenset({EventType.TRANSFER}),
                    filter_kind=EventFilterKind.NONE,
                    window_minutes=None,
                    include_current_explicit=False,
                )

        if re.search(r"\bpassword\s+resets?\b|\breset\b", low) and re.search(
            r"\bmethod\b|\bhow\b", low
        ):
            return lookup_feature_by_semantics(
                aggregation=AggregationKind.LATEST_VALUE,
                target_field="method",
                entity_key=EntityKey.CUSTOMER_ID,
                event_types=frozenset({EventType.PASSWORD_RESET}),
                filter_kind=EventFilterKind.NONE,
                window_minutes=None,
                include_current_explicit=False,
            )

        if re.search(r"\bdevice\s+changes?\b", low) and re.search(
            r"\bnew\s+device\b|\bdevice\s+after\b", low
        ):
            return lookup_feature_by_semantics(
                aggregation=AggregationKind.LATEST_VALUE,
                target_field="new_device_id",
                entity_key=EntityKey.CUSTOMER_ID,
                event_types=frozenset({EventType.DEVICE_CHANGE}),
                filter_kind=EventFilterKind.NONE,
                window_minutes=None,
                include_current_explicit=False,
            )

    # --- C. Full-night minutes-since features (f.mins_since_*) ---
    if re.search(r"\b(?:whole\s+|full\s+)?minutes?\b", low) and re.search(
        r"\b(?:since|from)\b", low
    ) and not re.search(r"\bin\s+the\s+\d+\s+minutes?\b", low):
        ev_set = extract_historical_event_set(low)
        if ev_set is not None:
            filt = _detect_extra_filter(low, ev_set)
            entity = extract_entity_scope(low, default_for_events=ev_set) or EntityKey.CUSTOMER_ID
            return lookup_feature_by_semantics(
                aggregation=AggregationKind.MINS_SINCE_LATEST,
                target_field=None,
                entity_key=entity,
                event_types=ev_set,
                filter_kind=filt,
                window_minutes=None,
                include_current_explicit=False,
            )

    # --- D. Windowed aggregations ("in the W minutes before this event/one" / "in the last W minutes") ---
    win_match = re.search(
        r"\b(?:in|over|during)\s+the\s+(?:last\s+|past\s+)?(?P<win>\d+)\s+minutes?"
        r"(?:\s+before\s+this\s+(?:event|one|transfer|payment|cash[- ]?out|transaction))?\b",
        low,
    )
    if win_match is None:
        return None

    window_minutes = int(win_match.group("win"))
    inc_explicit, mentioned_earlier = _detect_include_current(low)

    # Strip the window & inclusion clauses before extracting event set, filter, and metric
    core_low = low[: win_match.start()] + " " + low[win_match.end() :]
    ev_set = extract_historical_event_set(core_low)
    if ev_set is None:
        return f"undefined.feature_unknown_events_{window_minutes}m"

    filt = _detect_extra_filter(core_low, ev_set)

    # Strip the filter subphrase before checking metric words so "at least 10000" / "at most 100"
    # doesn't interfere with metric classification
    metric_probe = re.sub(r"\b(?:whose|with)\s+.*$", "", core_low)

    # Determine aggregation & target_field
    agg: AggregationKind
    target_field: str | None = None

    m_dist = re.search(
        r"\b(?:different|distinct)\s+"
        r"(?:(?:mfs(?:\s+cash[- ]?out)?|cash[- ]?out|sending|payer|source|bank|customer|login|user)\s+)*"
        r"(?P<tgt>agents?|customers?|people|users?|devices?|accounts?|senders?|payers?)\b",
        core_low,
    )
    if m_dist is not None or re.search(r"\b(?:different|distinct)\b", core_low):
        agg = AggregationKind.DISTINCT_COUNT
        tgt_word = m_dist.group("tgt") if m_dist is not None else ""
        if tgt_word.startswith("agent"):
            target_field = "agent_id"
        elif tgt_word.startswith(("customer", "people", "user")):
            target_field = "customer.id"
        elif tgt_word.startswith("device"):
            target_field = "device_id"
        elif tgt_word.startswith(("account", "sender", "payer")):
            target_field = "account_id"
        else:
            target_field = "unknown"
    elif re.search(r"\b(?:largest|maximum|max|highest|biggest)\b", metric_probe):
        agg = AggregationKind.MAX_AMOUNT
        target_field = "amount"
    elif re.search(r"\b(?:sum|total)\b", metric_probe):
        agg = AggregationKind.SUM_AMOUNT
        target_field = "amount"
    else:
        agg = AggregationKind.COUNT
        target_field = None

    entity = extract_entity_scope(core_low, default_for_events=ev_set)
    if entity is None:
        # Infer default entity when distinct senders to payee are described as "senders to this payee"
        if target_field == "account_id" and ev_set == frozenset({EventType.TRANSFER}):
            entity = EntityKey.COUNTERPARTY_ACCOUNT_ID
        else:
            return f"undefined.feature_unscoped_{window_minutes}m"

    return lookup_feature_by_semantics(
        aggregation=agg,
        target_field=target_field,
        entity_key=entity,
        event_types=ev_set,
        filter_kind=filt,
        window_minutes=window_minutes,
        include_current_explicit=inc_explicit,
        mentioned_earlier_or_already=mentioned_earlier,
    )


# ---------------------------------------------------------------------------
# 4. Direct Subject Noun-Phrase Resolver (8 Built-in Facts + 36 event.* Fields)
# ---------------------------------------------------------------------------

# Ordered specific-to-general regex patterns mapping subject noun phrases to official keywords
_SUBJECT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pat, re.IGNORECASE), kw)
    for pat, kw in (
        # --- 8 Built-in Facts ---
        (
            r"^(?:what\s+(?:the|this)\s+customer\s+(?:could|can)\s+(?:still\s+)?spend(?:\s+from\s+(?:their|the|this)\s+account)?(?:\s+just\s+before\s+this\s+(?:event|one|payment|transfer))?|"
            r"(?:the\s+|this\s+)?(?:account(?:'s)?\s+)?(?:available\s+)?balance(?:\s+of\s+(?:the|this)\s+account)?(?:\s+just\s+before\s+this\s+(?:event|one|payment|transfer))?)$",
            "account.balance",
        ),
        (
            r"^(?:the\s+|this\s+)?(?:"
            r"hour\s+(?:(?:a|the)\s+clock\s+in\s+dhaka\s+showed|in\s+dhaka|on\s+(?:a|the)\s+dhaka\s+clock)(?:\s+when\s+(?:the|this)\s+(?:event|transaction|payment|transfer)\s+happened)?"
            r"|dhaka\s+(?:clock\s+)?hour(?:\s+of\s+(?:the|this)\s+(?:event|transaction|payment|transfer)|\s+when\s+(?:the|this)\s+(?:event|transaction|payment|transfer)\s+happened)?"
            r"|hour\s+when\s+(?:the|this)\s+(?:event|transaction|payment|transfer)\s+happened(?:\s+in\s+dhaka)?"
            r"|(?:transaction|event|payment|transfer)(?:'s)?\s+hour(?:\s+in\s+dhaka)?"
            r"|hour\s+of\s+(?:the|this)\s+(?:transaction|event|payment|transfer)(?:\s+in\s+dhaka)?"
            r")$",
            "txn.hour",
        ),
        (
            r"^whether\s+(?:"
            r"where\s+(?:this|the)\s+(?:event|payment|transaction|transfer|mfs\s+cash[- ]?out|cash[- ]?out)\s+was\s+made"
            r"|(?:the|this)\s+(?:(?:event|payment|transaction|transfer|mfs\s+cash[- ]?out|cash[- ]?out)(?:'s)?\s+)?(?:place|city(?:\s+or\s+district)?|district|location|geo)"
            r")\s+(?:is(?:\s+equal\s+to)?|matches|equals)\s+(?:exactly\s+)?(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location|geo)$",
            "txn.geo_is_home",
        ),
        (
            r"^(?:(?:the\s+)?(?:amount\s+as\s+a\s+)?percentage\s+of\s+(?:the\s+|this\s+)?(?:customer's\s+)?average\s+monthly\s+outgoing(?:\s+amount)?|"
            r"(?:the\s+)?amount\s+in\s+percent\s+of\s+(?:the\s+|this\s+)?(?:customer's\s+)?average\s+monthly\s+outgoing(?:\s+amount)?)$",
            "txn.amount_pct_of_monthly_avg",
        ),
        (
            r"^whether\s+(?:(?:this|it)\s+is\s+a\s+transfer\s+to\s+a\s+payee\s+(?:this\s+customer|the\s+customer|they)\s+(?:has|have)\s+never\s+paid\s+before|(?:the|this)\s+payee\s+is\s+new)$",
            "counterparty.is_new",
        ),
        (
            r"^(?:how\s+many\s+days\s+ago(?:\s*,\s*counted\s+on\s+a\s+calendar\s+in\s+dhaka\s*,?)?\s+(?:the|this)\s+customer\s+first\s+paid\s+(?:this|the)\s+payee|"
            r"(?:the\s+)?(?:number\s+of\s+)?days(?:\s*,\s*counted\s+on\s+a\s+calendar\s+in\s+dhaka\s*,?)?\s+since\s+(?:the|this)\s+customer\s+first\s+paid\s+(?:this|the)\s+payee)$",
            "counterparty.first_seen_days",
        ),
        (
            r"^whether\s+(?:"
            r"(?:(?:the\s+bank(?:'s\s+analysts)?|(?:the\s+)?analysts)\s+(?:has|have)\s+confirmed\s+(?:this|the)\s+(?:payee|counterparty)\s+as\s+a\s+fraudster)"
            r"|(?:(?:this|the)\s+(?:payee|counterparty)\s+(?:is|has\s+been)\s+confirmed(?:\s+by\s+(?:the\s+bank(?:'s\s+analysts)?|(?:the\s+)?analysts))?\s+as\s+a\s+fraudster)"
            r"|(?:(?:this|the)\s+(?:payee|counterparty)\s+is\s+a\s+confirmed\s+fraudster)"
            r")$",
            "counterparty.confirmed_fraud",
        ),
        (
            r"^(?:the\s+)?(?:number\s+of\s+)?(?:(?:full|whole)\s+)?minutes(?:\s+that\s+had\s+passed(?:\s*,\s*when\s+this\s+event\s+happened\s*,?)?)?\s+since\s+(?:this|the)\s+customer\s+(?:last\s+)?added\s+(?:this|the)\s+payee\s+as\s+a\s+beneficiary$",
            "counterparty.mins_since_beneficiary_add",
        ),
        # --- 36 Official event.<path> Fields ---
        (
            r"^(?:the\s+)?(?:event(?:'s)?\s+type|type\s+of\s+(?:this|the)\s+event)$",
            "event.type",
        ),
        (
            r"^(?:the\s+|this\s+(?:event's|payment's|transfer's|transaction's)\s+)?(?:(?:payment|transfer|transaction|cash[- ]?out|bill)\s+)?amount(?:\s+in\s+(?:whole\s+)?taka)?$",
            "event.amount",
        ),
        (
            r"^(?:(?:the|this)\s+customer's\s+(?:own\s+)?account(?:\s+at\s+the\s+bank)?|"
            r"(?:the|this)\s+(?:source|sending|customer)\s+account|"
            r"(?:the|this)\s+(?:event's\s+)?account(?:\s+id|\s+identifier)?)$",
            "event.account_id",
        ),
        (
            r"^(?:(?:the|this)\s+customer(?:'s\s+(?:id|identifier))?|(?:the\s+)?customer\s+(?:id|identifier))$",
            "event.customer.id",
        ),
        (
            r"^(?:(?:the|this)\s+customer's\s+segment|(?:the\s+)?customer\s+segment)$",
            "event.customer.segment",
        ),
        (
            r"^(?:(?:the|this)\s+customer's\s+age\s+band|(?:the\s+)?(?:customer\s+)?age\s+band)$",
            "event.customer.age_band",
        ),
        (
            r"^(?:(?:the\s+)?(?:number\s+of\s+)?days\s+since\s+(?:the|this)\s+(?:customer's\s+)?account\s+was\s+opened|"
            r"(?:the|this)\s+(?:customer's\s+)?account(?:'s)?\s+age(?:\s+in\s+days)?|"
            r"(?:the\s+)?age\s+of\s+(?:the|this)\s+(?:customer's\s+)?account(?:\s+in\s+days)?|"
            r"how\s+many\s+days\s+ago\s+(?:the|this)\s+(?:customer's\s+)?account\s+was\s+opened)$",
            "event.customer.account_age_days",
        ),
        (
            r"^(?:(?:the\s+)?(?:number\s+of\s+)?days\s+since\s+(?:the|this)\s+customer(?:\s+was\s+last\s+active|'s\s+last\s+activity)(?:\s+before\s+tonight)?|"
            r"(?:the|this)\s+customer's\s+last\s+active\s+days|"
            r"how\s+many\s+days\s+ago\s+(?:the|this)\s+customer\s+was\s+last\s+active(?:\s+before\s+tonight)?)$",
            "event.customer.last_active_days",
        ),
        (
            r"^(?:(?:the|this)\s+customer's\s+average\s+monthly\s+outgoing(?:\s+amount)?(?:\s+in\s+taka)?|"
            r"(?:the\s+)?average\s+monthly\s+outgoing(?:\s+amount)?(?:\s+in\s+taka)?)$",
            "event.customer.avg_monthly_out",
        ),
        (
            r"^(?:(?:the|this)\s+customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location))$",
            "event.customer.home_geo",
        ),
        (
            r"^(?:where\s+(?:this|the)\s+(?:event|transfer|cash[- ]?out|login|payment)\s+was\s+made|"
            r"(?:the\s+)?(?:place|city(?:\s+or\s+district)?|district|location)\s+where\s+(?:this|the)\s+(?:event|transfer|cash[- ]?out|login|payment)\s+was\s+made|"
            r"(?:this|the)\s+(?:event's|transfer's|cash[- ]?out's|login's)\s+(?:place|city(?:\s+or\s+district)?|district|location))$",
            "event.geo",
        ),
        (
            r"^(?:(?:the\s+)?device(?:\s+used|\s+id|\s+identifier)?|(?:this|the)\s+(?:event's|transfer's|login's)\s+device)$",
            "event.device_id",
        ),
        (
            r"^(?:the\s+|this\s+(?:transfer's\s+)?)?(?:transfer\s+)?rail(?:\s+used)?$",
            "event.rail",
        ),
        (
            r"^(?:(?:the|this)\s+(?:(?:event's|transfer's|cash[- ]?out's)\s+)?memo|"
            r"(?:the\s+)?free\s+text\s+(?:the|this)\s+customer\s+wrote|"
            r"what\s+(?:the|this)\s+customer\s+wrote(?:\s+(?:on|in)\s+the\s+memo)?)$",
            "event.memo",
        ),
        (
            r"^(?:(?:the|this)\s+(?:payee's|counterparty's|receiving)\s+account(?:\s+id|\s+identifier)?|"
            r"(?:the|this)\s+payee\s+account)$",
            "event.counterparty.account_id",
        ),
        (
            r"^(?:(?:the|this)\s+(?:payee's|counterparty's)\s+bank|(?:the\s+)?payee\s+bank)$",
            "event.counterparty.bank",
        ),
        (
            r"^(?:(?:the|this)\s+(?:payee's|counterparty's)\s+name|(?:the\s+)?payee\s+name)$",
            "event.counterparty.name",
        ),
        (
            r"^(?:(?:the\s+)?date\s+(?:on\s+which\s+)?(?:this|the)\s+customer\s+first\s+paid\s+(?:this|the)\s+payee|"
            r"(?:the|this)\s+(?:payee's|counterparty's)\s+first[- ]seen\s+date)$",
            "event.counterparty.first_seen",
        ),
        (
            r"^(?:(?:the|this)\s+(?:mfs\s+)?agent(?:\s+who\s+paid\s+the\s+cash[- ]?out|\s+id|\s+identifier)?)$",
            "event.agent_id",
        ),
        (
            r"^(?:(?:the|this)\s+card(?:\s+used|\s+id|\s+identifier)?)$",
            "event.card_id",
        ),
        (
            r"^(?:(?:the|this)\s+merchant(?:'s\s+(?:id|identifier))?|(?:the\s+)?merchant\s+(?:id|identifier))$",
            "event.merchant.id",
        ),
        (
            r"^(?:(?:the|this)\s+merchant's\s+category|(?:the\s+)?merchant\s+category|what\s+(?:the|this)\s+merchant\s+sells)$",
            "event.merchant.category",
        ),
        (
            r"^(?:(?:the|this)\s+merchant's\s+country|(?:the\s+)?merchant\s+country)$",
            "event.merchant.country",
        ),
        (
            r"^(?:how\s+(?:the|this)\s+card\s+was\s+used|(?:the|this)\s+(?:card(?:'s)?\s+)?entry\s+mode)$",
            "event.entry_mode",
        ),
        (
            r"^(?:(?:the|this)\s+biller(?:'s)?\s+category|(?:the\s+)?bill\s+category|what\s+kind\s+of\s+bill(?:\s+it\s+is)?|(?:the\s+)?kind\s+of\s+bill)$",
            "event.biller_category",
        ),
        (
            r"^(?:who\s+paid\s+(?:the|this)\s+salary|(?:the|this)\s+salary(?:'s)?\s+(?:source|payer))$",
            "event.source",
        ),
        (
            r"^(?:where\s+(?:the|this)\s+remittance\s+came\s+from|(?:the|this)\s+(?:remittance(?:'s)?\s+)?source\s+country(?:\s+of\s+the\s+remittance)?)$",
            "event.source_country",
        ),
        (
            r"^(?:whether\s+(?:the|this)\s+login\s+(?:worked|succeeded))$",
            "event.success",
        ),
        (
            r"^(?:(?:the\s+)?device\s+before\s+the\s+change|(?:the|this)\s+(?:old|previous)\s+device(?:\s+id|\s+identifier)?)$",
            "event.old_device_id",
        ),
        (
            r"^(?:(?:the\s+)?device\s+after\s+the\s+change|(?:the|this)\s+new\s+device(?:\s+id|\s+identifier)?)$",
            "event.new_device_id",
        ),
        (
            r"^(?:how\s+(?:the|this)\s+password\s+was\s+reset|(?:the|this)\s+(?:password\s+)?reset\s+method|(?:the\s+)?method\s+of\s+(?:the|this)\s+password\s+reset)$",
            "event.method",
        ),
        (
            r"^(?:(?:the\s+)?account\s+(?:saved|added)\s+as\s+a\s+(?:payee|beneficiary)|"
            r"(?:the|this)\s+(?:saved\s+)?(?:beneficiary's|saved\s+payee's)\s+account(?:\s+id|\s+identifier)?)$",
            "event.beneficiary.account_id",
        ),
        (
            r"^(?:(?:the|this)\s+(?:saved\s+payee's|beneficiary's)\s+bank)$",
            "event.beneficiary.bank",
        ),
        (
            r"^(?:(?:the|this)\s+(?:saved\s+payee's|beneficiary's)\s+name)$",
            "event.beneficiary.name",
        ),
        (
            r"^(?:(?:the\s+)?(?:sequence\s+number\s+of\s+the\s+)?earlier\s+event\s+(?:the\s+verdict\s+is\s+about|referenced\s+by\s+the\s+verdict)|"
            r"(?:the\s+)?referenced\s+(?:event\s+)?sequence(?:\s+number)?)$",
            "event.ref_seq",
        ),
        (
            r"^(?:(?:the|this)\s+(?:bank's\s+)?(?:analysts?'?\s+|analyst\s+)?verdict)$",
            "event.verdict",
        ),
    )
)

# Forbidden words inside an undefined-concept noun phrase (catches malformed/garbled clauses)
_INVALID_UNDEFINED_NOUN_WORDS: frozenset[str] = frozenset(
    {
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "has",
        "have",
        "had",
        "do",
        "does",
        "did",
        "and",
        "or",
        "not",
        "both",
        "either",
        "neither",
        "if",
        "when",
        "whenever",
        "then",
        "than",
        "more",
        "less",
        "least",
        "most",
        "equal",
        "equals",
        "one",
        "none",
        "any",
        "all",
        "missing",
        "null",
        "true",
        "false",
        "contains",
        "ignoring",
        "approve",
        "hold",
        "decline",
        "freeze",
        "stop",
        "block",
        "reject",
        "allow",
        "flag",
        "over",
        "under",
        "above",
        "below",
        "between",
        "within",
        "around",
        "about",
    }
)

_CLEAN_NOUN_PHRASE_RE = re.compile(r"^[A-Za-z][A-Za-z' -]*[A-Za-z]$")


def resolve_subject_identifier(subject: str) -> str:
    """
    Resolve a left-hand-side subject noun phrase to one of:
    1. An official f.* feature (49 entries) or 'undefined.feature_*' for unsupported windows/metrics.
    2. One of the 8 official built-in facts.
    3. One of the 36 official event.<path> fields.
    4. A clean grammatical noun phrase for an intentionally undefined concept ('undefined.concept_*'),
       or raise CompilationFailedError if the subject is malformed/ungrammatical.
    """
    cleaned = re.sub(r"\s+", " ", subject.strip())
    if not cleaned:
        raise CompilationFailedError("Empty subject in comparison condition")

    # 1. Historical feature subject (windowed, latest, or mins_since)
    hist_feat = try_resolve_historical_feature_subject(cleaned)
    if hist_feat is not None:
        return hist_feat

    # 2. Direct built-in fact or event.<path> subject
    for pattern, keyword in _SUBJECT_PATTERNS:
        if pattern.match(cleaned):
            return keyword

    # 3. Validate whether `cleaned` is a well-formed English noun phrase for an intentionally
    # undefined concept (Rule Language §1.1 & §1.6 item 5) vs garbled/invalid syntax (§1.8).
    if "\uFFF0" in cleaned or "\uFFF1" in cleaned:
        raise CompilationFailedError("Unexpected quoted literal inside subject noun phrase")
    if any(ch in cleaned for ch in (":", ";", "(", ")", ",", "?")):
        raise CompilationFailedError(f"Malformed punctuation in subject phrase: {cleaned!r}")
    if re.search(r"\d", cleaned):
        raise CompilationFailedError(f"Unrecognized numeric subject phrase: {cleaned!r}")
    if not _CLEAN_NOUN_PHRASE_RE.match(cleaned):
        raise CompilationFailedError(f"Invalid subject noun phrase: {cleaned!r}")

    words = [w.strip("'") for w in re.split(r"[\s-]+", cleaned.lower()) if w.strip("'")]
    if not (1 <= len(words) <= 8):
        raise CompilationFailedError(f"Subject phrase length out of bounds: {cleaned!r}")
    for w in words:
        if w in _INVALID_UNDEFINED_NOUN_WORDS:
            raise CompilationFailedError(
                f"Malformed grammar in subject phrase (unexpected keyword '{w}'): {cleaned!r}"
            )

    slug = "_".join(words)
    return f"undefined.concept_{slug}"


__all__ = [
    "AGE_BAND_PLAIN_ALIASES",
    "ENTRY_MODE_PLAIN_ALIASES",
    "ENUM_ALIASES_BY_FACT",
    "EVENT_TYPE_PLAIN_ALIASES",
    "FeatureSemanticKey",
    "RAIL_PLAIN_ALIASES",
    "SEGMENT_PLAIN_ALIASES",
    "VERDICT_PLAIN_ALIASES",
    "extract_entity_scope",
    "extract_historical_event_set",
    "lookup_feature_by_semantics",
    "resolve_subject_identifier",
    "try_resolve_historical_feature_subject",
    "try_resolve_plain_enum_value",
]
