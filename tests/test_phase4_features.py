"""Phase 4 comprehensive automated tests: 8 built-in facts, 49 f.* features, entity history, and windows."""

import ast
import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from app.domain.constants import EventType, FraudFamilyReason, RuleDecision
from app.domain.facts import (
    ALL_BUILTIN_FACT_NAMES,
    ALL_EVENT_FIELD_NAMES,
    BUILTIN_FACT_SPECS,
    compute_builtin_fact,
    read_event_field,
)
from app.domain.feature_catalog import (
    ALL_FEATURE_NAMES,
    FEATURE_CATALOG,
    AggregationKind,
)
from app.domain.features import (
    GRADABLE_RESPONSE_FACT_NAMES,
    FactFeatureEngine,
    compute_feature,
)
from app.domain.history import (
    EntityKey,
    HISTORICAL_EVENT_TYPES,
    LIFECYCLE_CONTROL_EVENT_TYPES,
    SessionHistory,
)
from app.domain.ledger_models import RuleEvaluationResult
from app.main import create_app
from app.schemas.events import RuleDefaultBlock, RulesetBlock, SessionConfigBlock
from app.storage.base import SessionState
from app.storage.memory import InMemorySessionStore
from app.validation.validator import validate_event_dict
from tests.conftest import build_valid_event, make_customer, make_ruleset, make_session_start

# ---------------------------------------------------------------------------
# Helpers & Pre-Compiled Ruleset Stubs (No Phase 5 NL Compiler Needed)
# ---------------------------------------------------------------------------

EXPECTED_8_BUILTIN_FACTS: tuple[str, ...] = (
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

EXPECTED_49_FEATURES: frozenset[str] = frozenset(
    {
        "f.agents_90m",
        "f.bills_20m",
        "f.card_30m",
        "f.card_cnt_5m",
        "f.card_count_10m",
        "f.card_max_120m",
        "f.card_max_30m",
        "f.card_txn_15m",
        "f.cash_count_60m",
        "f.cash_max_45m",
        "f.cashouts_10m",
        "f.cp_senders_30m",
        "f.cust_amt_60m",
        "f.dev_big_60m",
        "f.dev_fail_30m",
        "f.dev_people_60m",
        "f.devices_60m",
        "f.failed_25m",
        "f.failed_logins_20m",
        "f.failed_logins_30m",
        "f.failed_logins_45m",
        "f.failed_logins_60m",
        "f.last_memo",
        "f.last_out_memo",
        "f.last_reset_method",
        "f.mins_since_device_change",
        "f.mins_since_fail",
        "f.mins_since_login",
        "f.mins_since_out",
        "f.mins_since_reset",
        "f.mins_since_sim_swap",
        "f.new_device",
        "f.out_cnt_60m",
        "f.out_count_10m",
        "f.out_count_15m",
        "f.out_count_20m",
        "f.out_count_25m",
        "f.out_count_30m",
        "f.out_new_sum_90m",
        "f.out_sum_30m_inc",
        "f.out_sum_15m",
        "f.out_sum_30m",
        "f.out_sum_60m",
        "f.out_sum_90m",
        "f.payers_60m",
        "f.senders_15m",
        "f.senders_to_cp_60m",
        "f.small_card_10m",
        "f.tr_max_60m",
    }
)


@dataclass(frozen=True)
class StubCompiledRule:
    id: str
    priority: int
    enabled: bool
    referenced_facts: tuple[str, ...]


@dataclass(frozen=True)
class StubCompiledRuleset:
    version: str
    default: RuleDefaultBlock
    rules: tuple[StubCompiledRule, ...]


class PreMappedRuleCompiler:
    """
    Deterministic test compiler mapping rule IDs to explicit referenced_facts tuples
    so Phase 4 tests verify HTTP response.facts integration without implementing Phase 5 NL parsing.
    """

    def __init__(self, facts_by_rule_id: dict[str, tuple[str, ...]]) -> None:
        self._facts_by_rule_id = facts_by_rule_id

    def compile_ruleset(self, ruleset: RulesetBlock) -> StubCompiledRuleset:
        compiled_rules = tuple(
            StubCompiledRule(
                id=r.id,
                priority=r.priority,
                enabled=r.enabled,
                referenced_facts=self._facts_by_rule_id.get(r.id, ()),
            )
            for r in ruleset.rules
        )
        return StubCompiledRuleset(
            version=ruleset.version,
            default=ruleset.default,
            rules=compiled_rules,
        )


def make_test_session(
    *,
    session_id: str = "S-P4",
    accounts: list[dict[str, Any]] | None = None,
) -> SessionState:
    start_payload = make_session_start(
        session_id=session_id,
        accounts=accounts
        or [
            {"account_id": "A-113", "customer_id": "C-113", "balance": 100000},
            {"account_id": "A-114", "customer_id": "C-113", "balance": 50000},
            {"account_id": "A-200", "customer_id": "C-200", "balance": 75000},
            {"account_id": "A-300", "customer_id": "C-300", "balance": 60000},
        ],
    )
    config = SessionConfigBlock.model_validate(start_payload["config"])
    return SessionState.from_session_start(
        session_id=session_id,
        config=config,
        active_raw_ruleset=config.rules,
        compiled_ruleset=config.rules,
    )


def parse_ev(event_type: str, **overrides: Any) -> Any:
    seq = overrides.pop("seq", 2)
    session_id = overrides.pop("session_id", "S-P4")
    ts = overrides.pop("ts", "2026-12-10T23:00:00+06:00")
    received_at = overrides.pop("received_at", ts)
    payload = build_valid_event(
        event_type,
        session_id=session_id,
        seq=seq,
        ts=ts,
        received_at=received_at,
    )
    payload.update(overrides)
    return validate_event_dict(payload)


# ---------------------------------------------------------------------------
# 1. Catalog Completeness & No-Template Verification
# ---------------------------------------------------------------------------


def test_builtin_fact_catalog_has_exact_8_official_entries() -> None:
    assert len(ALL_BUILTIN_FACT_NAMES) == 8
    assert ALL_BUILTIN_FACT_NAMES == EXPECTED_8_BUILTIN_FACTS
    assert set(BUILTIN_FACT_SPECS.keys()) == set(EXPECTED_8_BUILTIN_FACTS)
    for spec in BUILTIN_FACT_SPECS.values():
        assert spec.value_type in ("int", "bool")
        assert spec.source_fields
        assert spec.source_pdf_ref
        assert spec.description


def test_feature_catalog_has_exact_49_official_entries_with_no_missing_duplicate_or_extra() -> None:
    assert len(EXPECTED_49_FEATURES) == 49
    assert len(ALL_FEATURE_NAMES) == 49
    assert len(set(ALL_FEATURE_NAMES)) == 49
    assert set(ALL_FEATURE_NAMES) == EXPECTED_49_FEATURES
    assert set(FEATURE_CATALOG.keys()) == EXPECTED_49_FEATURES
    assert len(GRADABLE_RESPONSE_FACT_NAMES) == 8 + 49

    # Undocumented lookalike window names must NEVER exist in the catalog (Rule Language §1.6 item 5)
    for undocumented in (
        "f.failed_logins_15m",
        "f.failed_logins_25m",
        "f.failed_30m",
        "f.out_count_45m",
        "f.out_count_60m",
        "f.out_cnt_30m",
        "f.card_count_5m",
        "f.card_count_15m",
        "f.card_count_30m",
        "f.out_sum_45m",
        "f.out_sum_60m_inc",
        "f.senders_30m",
        "f.payers_30m",
    ):
        assert undocumented not in FEATURE_CATALOG


def test_feature_catalog_source_declares_all_49_names_literally_without_templates() -> None:
    catalog_path = Path(__file__).resolve().parents[1] / "app" / "domain" / "feature_catalog.py"
    tree = ast.parse(catalog_path.read_text(encoding="utf-8"))

    # Verify zero f-strings (JoinedStr) exist anywhere in feature_catalog.py
    joined_strings = [node for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)]
    assert joined_strings == []

    # Verify every single one of the 49 feature names appears as a literal string constant
    literal_strings = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    missing_literals = EXPECTED_49_FEATURES - literal_strings
    assert missing_literals == set()


# ---------------------------------------------------------------------------
# 2. All 8 Built-in Facts & All 36 event.<path> Readers
# ---------------------------------------------------------------------------


def test_builtin_facts_account_balance_txn_hour_geo_and_pct_monthly_avg() -> None:
    session = make_test_session()
    engine = FactFeatureEngine()

    # Reserve 20,000 via a HOLD on A-113 (opening 100,000 -> available 80,000)
    hold_tx = parse_ev("BILL_PAY", seq=2, account_id="A-113", amount=20000)
    session.ledger.apply_held_money_out(hold_tx)
    session.history.append(hold_tx)

    # Evaluate on TRANSFER at Dhaka 23:45:00+06:00 (even with received_at crossing into 00:05!)
    cust = make_customer("C-113")
    cust["avg_monthly_out"] = 30000
    cust["home_geo"] = "Rajshahi"
    tr = parse_ev(
        "TRANSFER",
        seq=3,
        ts="2026-12-10T23:45:00+06:00",
        received_at="2026-12-11T00:05:00+06:00",
        customer=cust,
        account_id="A-113",
        amount=10000,
        geo="Rajshahi",
    )

    bal = engine.get_builtin_fact("account.balance", session, tr)
    hour = engine.get_builtin_fact("txn.hour", session, tr)
    geo_home = engine.get_builtin_fact("txn.geo_is_home", session, tr)
    pct = engine.get_builtin_fact("txn.amount_pct_of_monthly_avg", session, tr)

    assert bal == 80000 and type(bal) is int
    assert hour == 23 and type(hour) is int  # event.ts hour (23), NOT received_at hour (0)!
    assert geo_home is True and type(geo_home) is bool
    assert pct == 33 and type(pct) is int  # floor(10000 * 100 / 30000) == 33

    # Case-sensitive geo check on MFS_CASHOUT ("rajshahi" != "Rajshahi")
    cash = parse_ev(
        "MFS_CASHOUT",
        seq=4,
        ts="2026-12-11T00:00:00+06:00",
        customer={**cust, "avg_monthly_out": 0},
        account_id="A-113",
        amount=450,
        geo="rajshahi",
    )
    assert engine.get_builtin_fact("txn.hour", session, cash) == 0
    assert engine.get_builtin_fact("txn.geo_is_home", session, cash) is False
    # avg_monthly_out == 0 uses max(1, 0) == 1 -> 450 * 100 // 1 == 45000
    assert engine.get_builtin_fact("txn.amount_pct_of_monthly_avg", session, cash) == 45000

    # CARD_TXN and BILL_PAY do NOT carry geo -> txn.geo_is_home is None, other 3 money-out facts present
    for idx, ev_type in enumerate(("CARD_TXN", "BILL_PAY"), start=5):
        ev = parse_ev(ev_type, seq=idx, ts="2026-12-11T03:15:00+06:00", account_id="A-113", amount=600)
        assert engine.get_builtin_fact("account.balance", session, ev) == 80000
        assert engine.get_builtin_fact("txn.hour", session, ev) == 3
        assert engine.get_builtin_fact("txn.geo_is_home", session, ev) is None
        assert engine.get_builtin_fact("txn.amount_pct_of_monthly_avg", session, ev) == 2

    # Non-money-out events (including SALARY_CREDIT, REMITTANCE_IN, and LOGIN with geo!) -> ALL 8 built-in facts None
    for idx, ev_type in enumerate(
        (
            "SALARY_CREDIT",
            "REMITTANCE_IN",
            "LOGIN",
            "SIM_SWAP",
            "DEVICE_CHANGE",
            "PASSWORD_RESET",
            "BENEFICIARY_ADD",
            "ANALYST_VERDICT",
            "RULES_UPDATE",
            "SESSION_END",
        ),
        start=10,
    ):
        ev = parse_ev(ev_type, seq=idx, ts="2026-12-11T01:00:00+06:00")
        all_builtin = engine.compute_all_builtin_facts(session, ev)
        assert all_builtin == {name: None for name in EXPECTED_8_BUILTIN_FACTS}


def test_builtin_facts_counterparty_new_first_seen_days_fraud_and_beneficiary_mins() -> None:
    session = make_test_session()
    engine = FactFeatureEngine()

    # 1. Beneficiary added by DIFFERENT customer (C-200) for X-771 -> does not match C-113
    ben_other_cust = parse_ev(
        "BENEFICIARY_ADD",
        seq=2,
        ts="2026-12-10T22:35:00+06:00",
        customer=make_customer("C-200"),
        beneficiary={"account_id": "X-771", "bank": "EBL", "name": "Rakib"},
    )
    session.history.append(ben_other_cust)

    # 2. Beneficiary added by C-113 for DIFFERENT payee (X-999) -> does not match X-771
    ben_other_payee = parse_ev(
        "BENEFICIARY_ADD",
        seq=3,
        ts="2026-12-10T22:36:00+06:00",
        customer=make_customer("C-113"),
        beneficiary={"account_id": "X-999", "bank": "EBL", "name": "Other"},
    )
    session.history.append(ben_other_payee)

    # Transfer to new payee X-771 before C-113 adds X-771
    tr1 = parse_ev(
        "TRANSFER",
        seq=4,
        ts="2026-12-10T22:40:00+06:00",
        counterparty={
            "account_id": "X-771",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": None,
        },
    )
    assert compute_builtin_fact("counterparty.is_new", session, tr1) is True
    assert compute_builtin_fact("counterparty.first_seen_days", session, tr1) is None
    assert compute_builtin_fact("counterparty.confirmed_fraud", session, tr1) is False
    assert compute_builtin_fact("counterparty.mins_since_beneficiary_add", session, tr1) is None

    # Record tr1 as declined in ledger, then apply FRAUD analyst verdict -> X-771 becomes confirmed_fraud
    session.ledger.apply_declined_money_out(tr1)
    session.history.append(tr1)
    verdict = parse_ev("ANALYST_VERDICT", seq=5, ts="2026-12-10T22:45:00+06:00", ref_seq=4, verdict="FRAUD")
    session.ledger.apply_analyst_verdict(verdict)
    session.history.append(verdict)

    # C-113 adds X-771 twice; latest add (seq=7 at 23:58:01+06:00) must be used!
    session.history.append(
        parse_ev(
            "BENEFICIARY_ADD",
            seq=6,
            ts="2026-12-10T23:00:00+06:00",
            customer=make_customer("C-113"),
            beneficiary={"account_id": "X-771", "bank": "EBL", "name": "Rakib"},
        )
    )
    session.history.append(
        parse_ev(
            "BENEFICIARY_ADD",
            seq=7,
            ts="2026-12-10T23:58:01+06:00",
            customer=make_customer("C-113"),
            beneficiary={"account_id": "X-771", "bank": "EBL", "name": "Rakib"},
        )
    )

    # Transfer at 23:59:59+06:00 on 2026-12-10 (118s -> floor 1m; Dhaka date 2026-12-10 -> 0 days since 2026-12-10)
    tr_before_midnight = parse_ev(
        "TRANSFER",
        seq=8,
        ts="2026-12-10T23:59:59+06:00",
        counterparty={
            "account_id": "X-771",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": "2026-12-10",
        },
    )
    assert engine.get_builtin_fact("counterparty.is_new", session, tr_before_midnight) is False
    assert engine.get_builtin_fact("counterparty.first_seen_days", session, tr_before_midnight) == 0
    assert engine.get_builtin_fact("counterparty.confirmed_fraud", session, tr_before_midnight) is True
    assert engine.get_builtin_fact("counterparty.mins_since_beneficiary_add", session, tr_before_midnight) == 1

    # Transfer 2 seconds later at 00:00:01+06:00 on 2026-12-11 (still 2026-12-10 18:00:01 in UTC!)
    # Dhaka calendar date is now 2026-12-11 -> first_seen_days == 1; elapsed 120s -> 2 minutes
    tr_after_dhaka_midnight = parse_ev(
        "TRANSFER",
        seq=9,
        ts="2026-12-11T00:00:01+06:00",
        counterparty={
            "account_id": "X-771",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": "2026-12-10",
        },
    )
    assert engine.get_builtin_fact("counterparty.first_seen_days", session, tr_after_dhaka_midnight) == 1
    assert engine.get_builtin_fact("counterparty.mins_since_beneficiary_add", session, tr_after_dhaka_midnight) == 2

    # All 4 counterparty.* built-in facts are None on MFS_CASHOUT, CARD_TXN, and BILL_PAY
    for idx, ev_type in enumerate(("MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), start=10):
        ev = parse_ev(ev_type, seq=idx)
        for cp_fact in (
            "counterparty.is_new",
            "counterparty.first_seen_days",
            "counterparty.confirmed_fraud",
            "counterparty.mins_since_beneficiary_add",
        ):
            assert engine.get_builtin_fact(cp_fact, session, ev) is None


def test_all_36_event_field_readers_preserve_strict_types_and_empty_string() -> None:
    assert len(ALL_EVENT_FIELD_NAMES) == 36
    tr_empty_memo = parse_ev("TRANSFER", seq=2, memo="")
    tr_null_memo = parse_ev("TRANSFER", seq=3, memo=None)
    card_ev = parse_ev("CARD_TXN", seq=4)
    login_ev = parse_ev("LOGIN", seq=5, success=False)
    dev_ev = parse_ev("DEVICE_CHANGE", seq=6)
    reset_ev = parse_ev("PASSWORD_RESET", seq=7)
    ben_ev = parse_ev("BENEFICIARY_ADD", seq=8)
    verdict_ev = parse_ev("ANALYST_VERDICT", seq=9, ref_seq=2, verdict="LEGIT")
    salary_ev = parse_ev("SALARY_CREDIT", seq=10)
    remit_ev = parse_ev("REMITTANCE_IN", seq=11)
    cash_ev = parse_ev("MFS_CASHOUT", seq=12)
    bill_ev = parse_ev("BILL_PAY", seq=13)

    assert read_event_field("event.type", tr_empty_memo) == "TRANSFER"
    assert type(read_event_field("event.type", tr_empty_memo)) is str
    assert read_event_field("event.rail", tr_empty_memo) == "NPSB"
    assert type(read_event_field("event.rail", tr_empty_memo)) is str
    assert read_event_field("event.customer.segment", tr_empty_memo) == "SALARIED"
    assert type(read_event_field("event.customer.segment", tr_empty_memo)) is str
    assert read_event_field("event.memo", tr_empty_memo) == ""  # Empty string is present, NOT None!
    assert read_event_field("event.memo", tr_null_memo) is None
    assert read_event_field("event.memo", card_ev) is None
    assert read_event_field("event.card_id", card_ev) == "CARD-55"
    assert read_event_field("event.merchant.country", card_ev) == "BD"
    assert read_event_field("event.entry_mode", card_ev) == "POS"
    assert read_event_field("event.success", login_ev) is False
    assert type(read_event_field("event.success", login_ev)) is bool
    assert read_event_field("event.old_device_id", dev_ev) == "D-old1"
    assert read_event_field("event.new_device_id", dev_ev) == "D-new2"
    assert read_event_field("event.method", reset_ev) == "SMS_OTP"
    assert read_event_field("event.beneficiary.account_id", ben_ev) == "X-771"
    assert read_event_field("event.ref_seq", verdict_ev) == 2
    assert read_event_field("event.verdict", verdict_ev) == "LEGIT"
    assert read_event_field("event.source", salary_ev) == "ByteCorp Ltd"
    assert read_event_field("event.source_country", remit_ev) == "MY"
    assert read_event_field("event.agent_id", cash_ev) == "AG-901"
    assert read_event_field("event.biller_category", bill_ev) == "ELECTRICITY"


# ---------------------------------------------------------------------------
# 3. Parameterized Invariant Test Across Every One of the 49 Features
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("feature_name", ALL_FEATURE_NAMES)
def test_every_feature_empty_history_and_missing_join_key_behavior(feature_name: str) -> None:
    spec = FEATURE_CATALOG[feature_name]
    session = make_test_session()
    engine = FactFeatureEngine()

    # 1. Event lacking the feature's join key MUST evaluate to None (Rule Language §1.6 item 3)
    if spec.entity_key == EntityKey.CARD_ID:
        event_without_key = parse_ev("TRANSFER", seq=2)
    elif spec.entity_key == EntityKey.COUNTERPARTY_ACCOUNT_ID:
        event_without_key = parse_ev("CARD_TXN", seq=2)
    elif spec.entity_key == EntityKey.DEVICE_ID:
        event_without_key = parse_ev("MFS_CASHOUT", seq=2)
    elif spec.entity_key == EntityKey.ACCOUNT_ID:
        event_without_key = parse_ev("LOGIN", seq=2)
    else:
        assert spec.entity_key == EntityKey.CUSTOMER_ID
        event_without_key = parse_ev("ANALYST_VERDICT", seq=2)

    assert engine.get_feature(feature_name, session, event_without_key) is None

    # 2. Event WITH the join key on empty history:
    # Choose an event carrying the join key; verify include_current vs empty_is_zero semantics
    if spec.entity_key == EntityKey.CARD_ID:
        probe_event = parse_ev("CARD_TXN", seq=3, amount=500)
    elif spec.entity_key == EntityKey.COUNTERPARTY_ACCOUNT_ID:
        probe_event = parse_ev("TRANSFER", seq=3, amount=500)
    elif spec.entity_key == EntityKey.DEVICE_ID:
        probe_event = parse_ev("TRANSFER", seq=3, amount=500)
    else:
        probe_event = parse_ev("BILL_PAY", seq=3, amount=500)

    val = engine.get_feature(feature_name, session, probe_event)
    if spec.include_current and probe_event.type in spec.event_types:
        if spec.aggregation == AggregationKind.MAX_AMOUNT:
            assert val == 500 and type(val) is int
        elif spec.aggregation == AggregationKind.SUM_AMOUNT:
            assert val == 500 and type(val) is int
        elif spec.aggregation == AggregationKind.DISTINCT_COUNT:
            assert val == 1 and type(val) is int
    else:
        if spec.empty_is_zero:
            assert val == 0 and type(val) is int
        else:
            assert val is None


# ---------------------------------------------------------------------------
# 4. Individual Feature Group Verifications (All 49 Features Tested Explicitly)
# ---------------------------------------------------------------------------


def test_all_8_card_features_scopes_windows_filters_and_current_inclusion() -> None:
    """Covers: f.card_cnt_5m, f.card_count_10m, f.card_txn_15m, f.card_30m,
    f.small_card_10m, f.card_max_30m, f.card_max_120m (7 card-keyed features)."""
    session = make_test_session()
    engine = FactFeatureEngine()

    # Current evaluation timestamp: 2026-12-11T01:00:00+06:00
    history_events = [
        # 120m boundary exact (23:00:00 -> 120m before 01:00:00): included in 120m
        parse_ev("CARD_TXN", seq=2, ts="2026-12-10T23:00:00+06:00", card_id="CARD-55", amount=9000),
        # 120m + 1s ago (22:59:59): excluded even from 120m
        parse_ev("CARD_TXN", seq=1, ts="2026-12-10T22:59:59+06:00", card_id="CARD-55", amount=99999),
        # 30m + 1s ago (00:29:59): excluded from 30m, included in 120m
        parse_ev("CARD_TXN", seq=3, ts="2026-12-11T00:29:59+06:00", card_id="CARD-55", amount=7000),
        # 30m exact boundary (00:30:00): included in 30m
        parse_ev("CARD_TXN", seq=4, ts="2026-12-11T00:30:00+06:00", card_id="CARD-55", amount=4500),
        # 15m exact boundary (00:45:00): included in 15m, 30m
        parse_ev("CARD_TXN", seq=5, ts="2026-12-11T00:45:00+06:00", card_id="CARD-55", amount=300),
        # 10m exact boundary (00:50:00): amount == 100 -> qualifies for small_card_10m!
        parse_ev("CARD_TXN", seq=6, ts="2026-12-11T00:50:00+06:00", card_id="CARD-55", amount=100),
        # 8m ago (00:52:00): amount == 101 -> does NOT qualify for small_card_10m!
        parse_ev("CARD_TXN", seq=7, ts="2026-12-11T00:52:00+06:00", card_id="CARD-55", amount=101),
        # 5m exact boundary (00:55:00): amount == 50 -> qualifies for 5m, 10m, small_card_10m
        parse_ev("CARD_TXN", seq=8, ts="2026-12-11T00:55:00+06:00", card_id="CARD-55", amount=50),
        # Different card_id on the SAME account A-113 -> must NOT count for CARD-55!
        parse_ev("CARD_TXN", seq=9, ts="2026-12-11T00:58:00+06:00", card_id="CARD-OTHER", amount=25),
        # Non-card event on same account A-113 -> must NOT count
        parse_ev("TRANSFER", seq=10, ts="2026-12-11T00:59:00+06:00", account_id="A-113", amount=20),
    ]
    for ev in sorted(history_events, key=lambda e: e.seq):
        session.history.append(ev)

    curr = parse_ev(
        "CARD_TXN",
        seq=11,
        ts="2026-12-11T01:00:00+06:00",
        card_id="CARD-55",
        amount=12000,
    )

    assert engine.get_feature("f.card_cnt_5m", session, curr) == 1  # seq 8 (curr excluded)
    assert engine.get_feature("f.card_count_10m", session, curr) == 3  # seq 6, 7, 8
    assert engine.get_feature("f.card_txn_15m", session, curr) == 4  # seq 5, 6, 7, 8
    assert engine.get_feature("f.card_30m", session, curr) == 5  # seq 4, 5, 6, 7, 8
    assert engine.get_feature("f.small_card_10m", session, curr) == 2  # seq 6 (100), seq 8 (50)
    assert engine.get_feature("f.card_max_30m", session, curr) == 4500  # curr (12000) excluded!
    assert engine.get_feature("f.card_max_120m", session, curr) == 12000  # curr (12000) INCLUDED!

    # Also verify card_max_120m when historical 9000 > current 500
    curr_smaller = parse_ev(
        "CARD_TXN",
        seq=11,
        ts="2026-12-11T01:00:00+06:00",
        card_id="CARD-55",
        amount=500,
    )
    assert engine.get_feature("f.card_max_120m", session, curr_smaller) == 9000  # seq 2 (at exact 120m), seq 1 excluded


def test_mfs_and_bill_features_and_account_vs_customer_scope() -> None:
    """Covers: f.agents_90m, f.bills_20m, f.cash_count_60m, f.cash_max_45m, f.cashouts_10m."""
    session = make_test_session()
    engine = FactFeatureEngine()

    # C-113 owns BOTH A-113 and A-114!
    events = [
        # 90m exact (22:30:00 for 00:00:00): MFS_CASHOUT on A-113 via AG-1
        parse_ev("MFS_CASHOUT", seq=2, ts="2026-12-10T22:30:00+06:00", account_id="A-113", agent_id="AG-1", amount=8000),
        # 50m ago (23:10:00): MFS_CASHOUT on A-114 (same customer C-113, different account!) via AG-2
        parse_ev("MFS_CASHOUT", seq=3, ts="2026-12-10T23:10:00+06:00", account_id="A-114", agent_id="AG-2", amount=9500),
        # 45m exact (23:15:00): MFS_CASHOUT on A-113 via AG-1 (duplicate agent AG-1)
        parse_ev("MFS_CASHOUT", seq=4, ts="2026-12-10T23:15:00+06:00", account_id="A-113", agent_id="AG-1", amount=6200),
        # 20m + 1s ago (23:39:59): BILL_PAY on A-113 -> outside 20m
        parse_ev("BILL_PAY", seq=5, ts="2026-12-10T23:39:59+06:00", account_id="A-113", amount=1000),
        # 20m exact (23:40:00): BILL_PAY on A-113 -> inside 20m
        parse_ev("BILL_PAY", seq=6, ts="2026-12-10T23:40:00+06:00", account_id="A-113", amount=1500),
        # 10m exact (23:50:00): MFS_CASHOUT on A-113 via AG-3
        parse_ev("MFS_CASHOUT", seq=7, ts="2026-12-10T23:50:00+06:00", account_id="A-113", agent_id="AG-3", amount=3100),
        # 5m ago (23:55:00): BILL_PAY on A-114 (different account) -> excluded from A-113 bills_20m
        parse_ev("BILL_PAY", seq=8, ts="2026-12-10T23:55:00+06:00", account_id="A-114", amount=2000),
    ]
    for ev in events:
        session.history.append(ev)
    assert session.history.is_ts_non_decreasing is True

    curr_mfs = parse_ev(
        "MFS_CASHOUT",
        seq=9,
        ts="2026-12-11T00:00:00+06:00",
        account_id="A-113",
        agent_id="AG-4",
        amount=9900,
    )
    # f.agents_90m counts A-113 MFS_CASHOUTs in [22:30, 00:00] INCLUDING curr_mfs -> {AG-1, AG-3, AG-4} == 3 (AG-2 was A-114)
    assert engine.get_feature("f.agents_90m", session, curr_mfs) == 3
    # f.cash_count_60m is keyed by customer.id (C-113), excludes curr_mfs -> includes seq 3 (A-114!), seq 4, seq 5 == 3
    assert engine.get_feature("f.cash_count_60m", session, curr_mfs) == 3
    # f.cashouts_10m is keyed by account_id (A-113), excludes curr_mfs -> seq 5 only == 1
    assert engine.get_feature("f.cashouts_10m", session, curr_mfs) == 1
    # f.cash_max_45m is keyed by account_id (A-113), excludes curr_mfs -> max(seq 4=6200, seq 5=3100) == 6200 (seq 3 A-114 excluded)
    assert engine.get_feature("f.cash_max_45m", session, curr_mfs) == 6200
    # f.bills_20m on A-113 -> seq 7 only == 1
    assert engine.get_feature("f.bills_20m", session, curr_mfs) == 1


def test_all_15_outgoing_count_sum_and_max_features() -> None:
    """Covers: f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m,
    f.out_count_30m, f.out_cnt_60m, f.out_sum_15m, f.out_sum_30m, f.out_sum_30m_inc,
    f.out_sum_60m, f.out_sum_90m, f.out_new_sum_90m, f.tr_max_60m."""
    session = make_test_session()
    engine = FactFeatureEngine()

    # Current timestamp: 2026-12-11T01:30:00+06:00
    events = [
        # 90m + 1s ago across Dhaka midnight (2026-12-10T23:59:59+06:00): excluded from 90m!
        parse_ev(
            "TRANSFER",
            seq=2,
            ts="2026-12-10T23:59:59+06:00",
            account_id="A-113",
            amount=50000,
            counterparty={"account_id": "X-0", "bank": "B", "name": "N", "first_seen": None},
        ),
        # 90m exact (00:00:00): TRANSFER to NEW payee (first_seen=None), amount=4000
        parse_ev(
            "TRANSFER",
            seq=3,
            ts="2026-12-11T00:00:00+06:00",
            account_id="A-113",
            amount=4000,
            counterparty={"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
        ),
        # 60m exact (00:30:00): TRANSFER to KNOWN payee (first_seen="2025-05-01"), amount=7500
        parse_ev(
            "TRANSFER",
            seq=4,
            ts="2026-12-11T00:30:00+06:00",
            account_id="A-113",
            amount=7500,
            counterparty={"account_id": "X-2", "bank": "B", "name": "N", "first_seen": "2025-05-01"},
        ),
        # 30m exact (01:00:00): MFS_CASHOUT, amount=2000
        parse_ev("MFS_CASHOUT", seq=5, ts="2026-12-11T01:00:00+06:00", account_id="A-113", amount=2000),
        # 25m exact (01:05:00): CARD_TXN, amount=1500
        parse_ev("CARD_TXN", seq=6, ts="2026-12-11T01:05:00+06:00", account_id="A-113", amount=1500),
        # 20m exact (01:10:00): BILL_PAY, amount=1000
        parse_ev("BILL_PAY", seq=7, ts="2026-12-11T01:10:00+06:00", account_id="A-113", amount=1000),
        # 15m exact (01:15:00): TRANSFER to NEW payee, amount=3000
        parse_ev(
            "TRANSFER",
            seq=8,
            ts="2026-12-11T01:15:00+06:00",
            account_id="A-113",
            amount=3000,
            counterparty={"account_id": "X-3", "bank": "B", "name": "N", "first_seen": None},
        ),
        # 10m exact (01:20:00): MFS_CASHOUT, amount=9000 (larger than any TRANSFER in 60m -> tests tr_max_60m ignores MFS!)
        parse_ev("MFS_CASHOUT", seq=9, ts="2026-12-11T01:20:00+06:00", account_id="A-113", amount=9000),
        # Incoming money & telemetry in the middle of the 10m window MUST NOT pollute OUT_4 counts or sums!
        parse_ev("SALARY_CREDIT", seq=10, ts="2026-12-11T01:25:00+06:00", account_id="A-113", amount=80000),
        parse_ev("REMITTANCE_IN", seq=11, ts="2026-12-11T01:26:00+06:00", account_id="A-113", amount=40000),
        parse_ev("LOGIN", seq=12, ts="2026-12-11T01:27:00+06:00"),
    ]
    for ev in events:
        session.history.append(ev)
    assert session.history.is_ts_non_decreasing is True

    curr = parse_ev(
        "TRANSFER",
        seq=13,
        ts="2026-12-11T01:30:00+06:00",
        account_id="A-113",
        amount=5500,
        counterparty={"account_id": "X-4", "bank": "B", "name": "N", "first_seen": None},
    )

    assert engine.get_feature("f.out_count_10m", session, curr) == 1  # seq 9
    assert engine.get_feature("f.out_count_15m", session, curr) == 2  # seq 8, 9
    assert engine.get_feature("f.out_count_20m", session, curr) == 3  # seq 7, 8, 9
    assert engine.get_feature("f.out_count_25m", session, curr) == 4  # seq 6, 7, 8, 9
    assert engine.get_feature("f.out_count_30m", session, curr) == 5  # seq 5, 6, 7, 8, 9
    assert engine.get_feature("f.out_cnt_60m", session, curr) == 6  # seq 4, 5, 6, 7, 8, 9

    assert engine.get_feature("f.out_sum_15m", session, curr) == 12000  # 3000 + 9000
    assert engine.get_feature("f.out_sum_30m", session, curr) == 16500  # 2000 + 1500 + 1000 + 3000 + 9000
    assert engine.get_feature("f.out_sum_30m_inc", session, curr) == 22000  # 16500 + curr(5500)
    assert engine.get_feature("f.out_sum_60m", session, curr) == 24000  # 16500 + 7500
    assert engine.get_feature("f.out_sum_90m", session, curr) == 28000  # 24000 + 4000

    # f.out_new_sum_90m sums ONLY earlier TRANSFERs with first_seen is None in 90m: seq 2 (4000) + seq 8 (3000) == 7000
    # (excludes seq 4 known payee 7500, excludes MFS_CASHOUT 9000, excludes curr 5500!)
    assert engine.get_feature("f.out_new_sum_90m", session, curr) == 7000
    # f.tr_max_60m: max TRANSFER in 60m excluding curr -> max(seq 4=7500, seq 8=3000) == 7500 (ignores MFS 9000!)
    assert engine.get_feature("f.tr_max_60m", session, curr) == 7500


def test_all_4_counterparty_distinct_sender_features_and_inclusion_asymmetry() -> None:
    """Covers: f.senders_15m (inc), f.cp_senders_30m (inc), f.senders_to_cp_60m (inc), f.payers_60m (exc)."""
    session = make_test_session()
    engine = FactFeatureEngine()
    cp = {"account_id": "X-MULE", "bank": "EBL", "name": "Mule", "first_seen": None}

    events = [
        # 60m exact (22:30:00): A-200 sends to X-MULE
        parse_ev("TRANSFER", seq=2, ts="2026-12-10T22:30:00+06:00", account_id="A-200", customer=make_customer("C-200"), counterparty=cp),
        # 30m exact (23:00:00): A-300 sends to X-MULE
        parse_ev("TRANSFER", seq=3, ts="2026-12-10T23:00:00+06:00", account_id="A-300", customer=make_customer("C-300"), counterparty=cp),
        # 15m exact (23:15:00): A-300 sends AGAIN to X-MULE (duplicate account_id A-300)
        parse_ev("TRANSFER", seq=4, ts="2026-12-10T23:15:00+06:00", account_id="A-300", customer=make_customer("C-300"), counterparty=cp),
        # 10m ago (23:20:00): A-114 sends to DIFFERENT counterparty X-OTHER -> excluded
        parse_ev(
            "TRANSFER",
            seq=5,
            ts="2026-12-10T23:20:00+06:00",
            account_id="A-114",
            counterparty={"account_id": "X-OTHER", "bank": "EBL", "name": "Other", "first_seen": None},
        ),
    ]
    for ev in events:
        session.history.append(ev)
    assert session.history.is_ts_non_decreasing is True

    # Current TRANSFER at 23:30:00 from A-113 (a 3rd distinct sender!) to X-MULE
    curr = parse_ev("TRANSFER", seq=6, ts="2026-12-10T23:30:00+06:00", account_id="A-113", counterparty=cp)

    # 15m (include_current=True): {A-300, A-113} -> 2
    assert engine.get_feature("f.senders_15m", session, curr) == 2
    # 30m (include_current=True): {A-300, A-113} -> 2
    assert engine.get_feature("f.cp_senders_30m", session, curr) == 2
    # 60m WITH current (f.senders_to_cp_60m, include_current=True): {A-200, A-300, A-113} -> 3
    assert engine.get_feature("f.senders_to_cp_60m", session, curr) == 3
    # 60m WITHOUT current (f.payers_60m, include_current=False): {A-200, A-300} -> 2!
    assert engine.get_feature("f.payers_60m", session, curr) == 2


def test_all_10_customer_and_device_login_and_activity_features() -> None:
    """Covers: f.cust_amt_60m, f.dev_big_60m, f.dev_fail_30m, f.dev_people_60m,
    f.devices_60m, f.failed_25m, f.failed_logins_20m, f.failed_logins_30m,
    f.failed_logins_45m, f.failed_logins_60m."""
    session = make_test_session()
    engine = FactFeatureEngine()

    # Current time: 2026-12-11T00:00:00+06:00
    events = [
        # 60m exact (23:00:00): failed login C-113 on D-1
        parse_ev("LOGIN", seq=2, ts="2026-12-10T23:00:00+06:00", customer=make_customer("C-113"), device_id="D-1", success=False),
        # 45m exact (23:15:00): failed login C-113 on D-2
        parse_ev("LOGIN", seq=3, ts="2026-12-10T23:15:00+06:00", customer=make_customer("C-113"), device_id="D-2", success=False),
        # 30m exact (23:30:00): failed login C-113 on D-1
        parse_ev("LOGIN", seq=4, ts="2026-12-10T23:30:00+06:00", customer=make_customer("C-113"), device_id="D-1", success=False),
        # 28m ago (23:32:00): FAILED login by DIFFERENT customer C-200 on D-1 -> counts in dev_fail_30m & dev_people_60m, NOT C-113 failed_logins!
        parse_ev("LOGIN", seq=5, ts="2026-12-10T23:32:00+06:00", customer=make_customer("C-200"), device_id="D-1", success=False),
        # 25m exact (23:35:00): failed login C-113 on D-3
        parse_ev("LOGIN", seq=6, ts="2026-12-10T23:35:00+06:00", customer=make_customer("C-113"), device_id="D-3", success=False),
        # 20m exact (23:40:00): failed login C-113 on D-1
        parse_ev("LOGIN", seq=7, ts="2026-12-10T23:40:00+06:00", customer=make_customer("C-113"), device_id="D-1", success=False),
        # 15m ago (23:45:00): SUCCESSFUL login C-113 on D-4 -> counts in devices_60m, NOT failed_*!
        parse_ev("LOGIN", seq=8, ts="2026-12-10T23:45:00+06:00", customer=make_customer("C-113"), device_id="D-4", success=True),
        # 12m ago (23:48:00): TRANSFER by C-113 on D-5 (amount=9999 < 10000) -> counts in cust_amt_60m, NOT devices_60m (LOGIN only!), NOT dev_big_60m!
        parse_ev("TRANSFER", seq=9, ts="2026-12-10T23:48:00+06:00", customer=make_customer("C-113"), account_id="A-113", device_id="D-5", amount=9999),
        # 10m ago (23:50:00): TRANSFER by C-113 on D-1 (amount=10000 >= 10000) -> counts in cust_amt_60m & dev_big_60m!
        parse_ev("TRANSFER", seq=10, ts="2026-12-10T23:50:00+06:00", customer=make_customer("C-113"), account_id="A-113", device_id="D-1", amount=10000),
        # 8m ago (23:52:00): TRANSFER by C-300 on D-1 (amount=25000 >= 10000) -> counts in dev_big_60m & dev_people_60m for D-1!
        parse_ev("TRANSFER", seq=11, ts="2026-12-10T23:52:00+06:00", customer=make_customer("C-300"), account_id="A-300", device_id="D-1", amount=25000),
        # 6m ago (23:54:00): TRANSFER on D-1 with amount=9999 -> < 10000, excluded from dev_big_60m
        parse_ev("TRANSFER", seq=12, ts="2026-12-10T23:54:00+06:00", customer=make_customer("C-200"), account_id="A-200", device_id="D-1", amount=9999),
        # 5m ago (23:55:00): MFS_CASHOUT by C-113 (amount=6000) -> NOT in cust_amt_60m ({TRANSFER, LOGIN} only!)
        parse_ev("MFS_CASHOUT", seq=13, ts="2026-12-10T23:55:00+06:00", customer=make_customer("C-113"), account_id="A-113", amount=6000),
        # 4m ago (23:56:00): PASSWORD_RESET by C-999 on D-1 -> NOT in dev_people_60m ({LOGIN, TRANSFER} only!)
        parse_ev("PASSWORD_RESET", seq=14, ts="2026-12-10T23:56:00+06:00", customer=make_customer("C-999"), device_id="D-1"),
    ]
    for ev in events:
        session.history.append(ev)
    assert session.history.is_ts_non_decreasing is True

    curr = parse_ev(
        "TRANSFER",
        seq=15,
        ts="2026-12-11T00:00:00+06:00",
        customer=make_customer("C-113"),
        account_id="A-113",
        device_id="D-1",
        amount=20000,
    )

    assert engine.get_feature("f.cust_amt_60m", session, curr) == 19999  # seq 9 (9999) + seq 10 (10000); LOGIN skipped, MFS & curr excluded
    assert engine.get_feature("f.dev_big_60m", session, curr) == 2  # seq 10 (10000) + seq 11 (25000); seq 12 (9999) & curr excluded
    assert engine.get_feature("f.dev_fail_30m", session, curr) == 3  # seq 4 (C-113), seq 5 (C-200), seq 7 (C-113) on D-1
    assert engine.get_feature("f.dev_people_60m", session, curr) == 3  # {C-113, C-200, C-300} on D-1 (C-999 PASSWORD_RESET excluded)
    assert engine.get_feature("f.devices_60m", session, curr) == 4  # {D-1, D-2, D-3, D-4} across LOGINs of C-113 (D-5 TRANSFER excluded)

    assert engine.get_feature("f.failed_logins_20m", session, curr) == 1  # seq 7
    assert engine.get_feature("f.failed_25m", session, curr) == 2  # seq 6, 7
    assert engine.get_feature("f.failed_logins_30m", session, curr) == 3  # seq 4, 6, 7
    assert engine.get_feature("f.failed_logins_45m", session, curr) == 4  # seq 3, 4, 6, 7
    assert engine.get_feature("f.failed_logins_60m", session, curr) == 5  # seq 2, 3, 4, 6, 7


def test_all_10_full_night_latest_and_mins_since_features_and_memo_edge_cases() -> None:
    """Covers: f.last_memo, f.last_out_memo, f.last_reset_method, f.new_device,
    f.mins_since_device_change, f.mins_since_fail, f.mins_since_login,
    f.mins_since_out, f.mins_since_reset, f.mins_since_sim_swap."""
    session = make_test_session()
    engine = FactFeatureEngine()

    events = [
        parse_ev("SIM_SWAP", seq=2, ts="2026-12-10T22:30:10+06:00"),
        parse_ev("DEVICE_CHANGE", seq=3, ts="2026-12-10T22:40:00+06:00", old_device_id="D-0", new_device_id="D-1"),
        parse_ev("DEVICE_CHANGE", seq=4, ts="2026-12-10T22:50:30+06:00", old_device_id="D-1", new_device_id="D-2"),
        parse_ev("PASSWORD_RESET", seq=5, ts="2026-12-10T22:51:00+06:00", method="SMS_OTP"),
        parse_ev("PASSWORD_RESET", seq=6, ts="2026-12-10T22:55:45+06:00", method="CALL_CENTER"),
        parse_ev("LOGIN", seq=7, ts="2026-12-10T22:56:00+06:00", success=False),
        parse_ev("LOGIN", seq=8, ts="2026-12-10T22:57:01+06:00", success=True),
        parse_ev("TRANSFER", seq=9, ts="2026-12-10T22:58:00+06:00", account_id="A-113", memo="জরুরি টাকা"),
        parse_ev("MFS_CASHOUT", seq=10, ts="2026-12-10T22:59:01+06:00", account_id="A-113", memo="agent cash"),
        # SALARY_CREDIT at 22:59:50 must NOT affect f.mins_since_out (OUT_4 only!)
        parse_ev("SALARY_CREDIT", seq=11, ts="2026-12-10T22:59:50+06:00", account_id="A-113", amount=50000),
    ]
    for ev in events:
        session.history.append(ev)
    assert session.history.is_ts_non_decreasing is True

    # Evaluate at 2026-12-10T23:00:00+06:00
    curr1 = parse_ev("TRANSFER", seq=12, ts="2026-12-10T23:00:00+06:00", account_id="A-113", memo="current")
    assert engine.get_feature("f.last_memo", session, curr1) == "জরুরি টাকা"  # latest TRANSFER (seq 9)
    assert engine.get_feature("f.last_out_memo", session, curr1) == "agent cash"  # latest {TRANSFER, MFS_CASHOUT} (seq 10)
    assert engine.get_feature("f.last_reset_method", session, curr1) == "CALL_CENTER"
    assert engine.get_feature("f.new_device", session, curr1) == "D-2"
    assert engine.get_feature("f.mins_since_sim_swap", session, curr1) == 29  # 29m 50s -> floor 29
    assert engine.get_feature("f.mins_since_device_change", session, curr1) == 9  # 9m 30s -> floor 9
    assert engine.get_feature("f.mins_since_reset", session, curr1) == 4  # 4m 15s -> floor 4
    assert engine.get_feature("f.mins_since_fail", session, curr1) == 4  # 4m 00s -> 4
    assert engine.get_feature("f.mins_since_login", session, curr1) == 2  # 2m 59s -> floor 2
    assert engine.get_feature("f.mins_since_out", session, curr1) == 0  # 59s since seq 10 -> floor 0!

    # Critical Rule Language §1.3 & §2 subtlety:
    # 1. Empty string memo "" is PRESENT (returns "", NOT None)
    tr_empty_memo = parse_ev("TRANSFER", seq=12, ts="2026-12-10T23:00:00+06:00", account_id="A-113", memo="")
    session.history.append(tr_empty_memo)
    curr2 = parse_ev("CARD_TXN", seq=13, ts="2026-12-10T23:01:00+06:00", account_id="A-113")
    assert engine.get_feature("f.last_memo", session, curr2) == ""
    assert engine.get_feature("f.last_out_memo", session, curr2) == ""

    # 2. If the LATEST qualifying TRANSFER has memo=None (or omitted), f.last_memo MUST return None
    # ("Missing if there is none, or if that event has no event.memo") — never falling back to seq 9!
    tr_no_memo = parse_ev("TRANSFER", seq=14, ts="2026-12-10T23:02:00+06:00", account_id="A-113", memo=None)
    session.history.append(tr_no_memo)
    curr3 = parse_ev("BILL_PAY", seq=15, ts="2026-12-10T23:03:00+06:00", account_id="A-113")
    assert engine.get_feature("f.last_memo", session, curr3) is None
    assert engine.get_feature("f.last_out_memo", session, curr3) is None


# ---------------------------------------------------------------------------
# 5. Identical Timestamps, Non-Duplication & Lifecycle Isolation
# ---------------------------------------------------------------------------


def test_identical_timestamps_and_no_duplicate_or_lifecycle_history_pollution() -> None:
    session = make_test_session()
    engine = FactFeatureEngine()
    same_ts = "2026-12-10T23:10:00+06:00"

    # Attempt to append lifecycle control events directly -> SessionHistory must reject them
    for ctrl_idx, ctrl_type in enumerate(("SESSION_START", "RULES_UPDATE", "SESSION_END"), start=1):
        ctrl_seq = 1 if ctrl_type == "SESSION_START" else 100 + ctrl_idx
        ctrl_ev = parse_ev(ctrl_type, seq=ctrl_seq, ts=same_ts)
        assert ctrl_ev.type in LIFECYCLE_CONTROL_EVENT_TYPES
        assert session.history.append(ctrl_ev) is False
    assert len(session.history) == 0
    assert len(HISTORICAL_EVENT_TYPES) == 12

    # Append 3 events with the EXACT SAME timestamp in seq order
    tr_a = parse_ev("TRANSFER", seq=2, ts=same_ts, account_id="A-113", amount=1000, memo="first")
    tr_b = parse_ev("TRANSFER", seq=3, ts=same_ts, account_id="A-113", amount=2500, memo="second")
    assert session.history.append(tr_a) is True
    # Re-appending seq=2 duplicate must be ignored and never double-counted
    assert session.history.append(tr_a) is False
    assert session.history.append(tr_b) is True
    assert len(session.history) == 2

    curr_same_ts = parse_ev("TRANSFER", seq=4, ts=same_ts, account_id="A-113", amount=4000, memo="third")
    assert compute_feature("f.out_count_10m", session, curr_same_ts) == 2
    assert compute_feature("f.out_sum_15m", session, curr_same_ts) == 3500
    assert compute_feature("f.out_sum_30m_inc", session, curr_same_ts) == 7500
    assert compute_feature("f.mins_since_out", session, curr_same_ts) == 0
    # Latest earlier TRANSFER at identical timestamp is deterministic highest seq (seq=3 -> "second")
    assert compute_feature("f.last_memo", session, curr_same_ts) == "second"


# ---------------------------------------------------------------------------
# 6. End-to-End FastAPI Integration: OOO, RULES_UPDATE, Duplicates & Isolation
# ---------------------------------------------------------------------------


def test_http_end_to_end_night_0_ooo_and_retroactive_rules_update_facts() -> None:
    """
    Replays Night 0's exact out-of-order [1, 2, 4, 3, 5, 6, 7] event stream through POST /decide
    using PreMappedRuleCompiler to verify:
    - OOO seq=4 (SIM_SWAP) waits for seq=3 (LOGIN) and enters history strictly in seq order.
    - RULES_UPDATE at seq=5 introduces R-ATO-03 reading f.failed_logins_45m across earlier seq=2 & seq=3,
      while RULES_UPDATE itself never enters transaction history.
    - Disabled rules, event.* fields, and undefined non-table concepts are excluded from response.facts.
    - seq=6 response.facts matches Night 0's exact 4 fact values.
    """
    compiler = PreMappedRuleCompiler(
        {
            "R-ATO-02": (
                "f.mins_since_sim_swap",
                "event.type",
                "counterparty.is_new",
                "event.amount",
                "f.out_count_10m",
                "undefined.custom_risk_score",
            ),
            "R-ATO-03": (
                "f.failed_logins_45m",
                "f.mins_since_sim_swap",
            ),
            "R-DISABLED-99": (
                "f.card_30m",
                "account.balance",
            ),
        }
    )
    store = InMemorySessionStore()
    application = create_app(session_store=store, rule_compiler=compiler)

    start = make_session_start(
        session_id="S-014",
        accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
    )
    start["config"]["rules"]["rules"] = [
        {"id": "R-ATO-02", "priority": 10, "enabled": True, "text": "rule 2"},
    ]

    seq2_login = build_valid_event(
        "LOGIN",
        session_id="S-014",
        seq=2,
        ts="2026-12-10T22:40:00+06:00",
        received_at="2026-12-10T22:40:02+06:00",
    )
    seq3_login = build_valid_event(
        "LOGIN",
        session_id="S-014",
        seq=3,
        ts="2026-12-10T23:03:00+06:00",
        received_at="2026-12-10T23:06:10+06:00",
    )
    seq4_sim_swap = build_valid_event(
        "SIM_SWAP",
        session_id="S-014",
        seq=4,
        ts="2026-12-10T23:05:00+06:00",
        received_at="2026-12-10T23:05:04+06:00",
    )
    seq5_rules_update = build_valid_event(
        "RULES_UPDATE",
        session_id="S-014",
        seq=5,
        ts="2026-12-10T23:10:00+06:00",
        received_at="2026-12-10T23:10:00+06:00",
    )
    seq5_rules_update["rules"] = {
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-ATO-02", "priority": 10, "enabled": True, "text": "rule 2"},
            {"id": "R-ATO-03", "priority": 20, "enabled": True, "text": "rule 3"},
            {"id": "R-DISABLED-99", "priority": 30, "enabled": False, "text": "disabled rule"},
        ],
    }
    seq6_transfer = build_valid_event(
        "TRANSFER",
        session_id="S-014",
        seq=6,
        ts="2026-12-10T23:20:00+06:00",
        received_at="2026-12-10T23:20:03+06:00",
    )
    seq7_end = build_valid_event(
        "SESSION_END",
        session_id="S-014",
        seq=7,
        ts="2026-12-10T23:30:00+06:00",
        received_at="2026-12-10T23:30:00+06:00",
    )

    async def run_flow() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            r1 = await ac.post("/decide", json=start)
            assert r1.status_code == 200

            r2 = await ac.post("/decide", json=seq2_login)
            assert r2.status_code == 200
            # Duplicate retry of seq=2 login must NOT insert a second failed login into history!
            r2_dup = await ac.post("/decide", json=seq2_login)
            assert r2_dup.status_code == 200

            # Out-of-order wave [4, 3]: send seq=4 first, then seq=3
            task4 = asyncio.create_task(ac.post("/decide", json=seq4_sim_swap))
            await asyncio.sleep(0.02)
            assert not task4.done()

            r3 = await ac.post("/decide", json=seq3_login)
            r4 = await task4
            assert r3.status_code == 200
            assert r4.status_code == 200

            r5 = await ac.post("/decide", json=seq5_rules_update)
            assert r5.status_code == 200

            r6 = await ac.post("/decide", json=seq6_transfer)
            assert r6.status_code == 200
            body6 = r6.json()
            assert body6["facts"] == {
                "f.mins_since_sim_swap": 15,
                "counterparty.is_new": True,
                "f.out_count_10m": 0,
                "f.failed_logins_45m": 2,
            }

            r7 = await ac.post("/decide", json=seq7_end)
            assert r7.status_code == 200

            session = await store.get_session("S-014")
            assert session is not None
            # Only domain events [2, 3, 4, 6] are in history; lifecycle [1, 5, 7] excluded!
            assert [ev.seq for ev in session.history] == [2, 3, 4, 6]

    asyncio.run(run_flow())


def test_http_buffered_future_event_does_not_leak_into_earlier_feature_calculation() -> None:
    """
    When seq=4 (TRANSFER) is buffered waiting for missing seq=2 (LOGIN) and seq=3 (TRANSFER),
    evaluating seq=3 must NOT see buffered seq=4 in f.out_count_10m or f.last_memo,
    whereas seq=4 (processed right after seq=3) MUST see seq=3!
    """
    compiler = PreMappedRuleCompiler(
        {
            "R-FEAT": ("f.out_count_10m", "f.last_memo", "f.card_30m", "account.balance"),
        }
    )
    store = InMemorySessionStore()
    application = create_app(session_store=store, rule_compiler=compiler)

    start = make_session_start(session_id="S-OOO-FEAT")
    start["config"]["rules"]["rules"] = [
        {"id": "R-FEAT", "priority": 10, "enabled": True, "text": "probe"},
    ]

    ev2 = build_valid_event("LOGIN", session_id="S-OOO-FEAT", seq=2, ts="2026-12-10T22:35:00+06:00")
    ev3 = build_valid_event("TRANSFER", session_id="S-OOO-FEAT", seq=3, ts="2026-12-10T22:36:00+06:00")
    ev3["amount"] = 10000
    ev3["memo"] = "from-seq-3"
    ev4 = build_valid_event("TRANSFER", session_id="S-OOO-FEAT", seq=4, ts="2026-12-10T22:37:00+06:00")
    ev4["amount"] = 5000
    ev4["memo"] = "from-seq-4"

    async def run_flow() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            assert (await ac.post("/decide", json=start)).status_code == 200

            # Buffer seq=4 and seq=3 out-of-order before seq=2 arrives
            t4 = asyncio.create_task(ac.post("/decide", json=ev4))
            t3 = asyncio.create_task(ac.post("/decide", json=ev3))
            await asyncio.sleep(0.02)

            assert (await ac.post("/decide", json=ev2)).status_code == 200
            r3 = await t3
            r4 = await t4

            # seq=3 saw empty outgoing history (NOT buffered seq=4!) and missing card_id -> null
            assert r3.json()["facts"] == {
                "f.out_count_10m": 0,
                "f.last_memo": None,
                "f.card_30m": None,
                "account.balance": 80000,
            }
            # seq=4 saw processed seq=3 (debit 10,000 -> available 70,000, out_count_10m=1, last_memo="from-seq-3")
            assert r4.json()["facts"] == {
                "f.out_count_10m": 1,
                "f.last_memo": "from-seq-3",
                "f.card_30m": None,
                "account.balance": 70000,
            }

    asyncio.run(run_flow())


def test_http_cross_session_feature_and_history_isolation() -> None:
    """Two concurrent sessions sharing identical account_id, customer.id, device_id, and payee never bleed features."""
    compiler = PreMappedRuleCompiler(
        {
            "R-ISO": (
                "f.failed_logins_60m",
                "f.out_count_30m",
                "f.dev_fail_30m",
                "f.cp_senders_30m",
                "counterparty.mins_since_beneficiary_add",
            )
        }
    )
    client = TestClient(create_app(rule_compiler=compiler))

    for sid in ("S-ALPHA", "S-BETA"):
        start = make_session_start(session_id=sid)
        start["config"]["rules"]["rules"] = [
            {"id": "R-ISO", "priority": 10, "enabled": True, "text": "iso"},
        ]
        assert client.post("/decide", json=start).status_code == 200

    # Flood S-ALPHA with failed logins, beneficiary add, and an outgoing transfer
    assert client.post("/decide", json=build_valid_event("LOGIN", session_id="S-ALPHA", seq=2, ts="2026-12-10T22:35:00+06:00")).status_code == 200
    assert client.post("/decide", json=build_valid_event("LOGIN", session_id="S-ALPHA", seq=3, ts="2026-12-10T22:36:00+06:00")).status_code == 200
    assert client.post("/decide", json=build_valid_event("BENEFICIARY_ADD", session_id="S-ALPHA", seq=4, ts="2026-12-10T22:37:00+06:00")).status_code == 200
    assert client.post("/decide", json=build_valid_event("TRANSFER", session_id="S-ALPHA", seq=5, ts="2026-12-10T22:38:00+06:00")).status_code == 200

    # Evaluate TRANSFER on S-BETA (seq=2) -> must have completely clean history!
    r_beta = client.post(
        "/decide",
        json=build_valid_event("TRANSFER", session_id="S-BETA", seq=2, ts="2026-12-10T22:40:00+06:00"),
    )
    assert r_beta.status_code == 200
    assert r_beta.json()["facts"] == {
        "f.failed_logins_60m": 0,
        "f.out_count_30m": 0,
        "f.dev_fail_30m": 0,
        "f.cp_senders_30m": 1,  # counts S-BETA's own current transfer only
        "counterparty.mins_since_beneficiary_add": None,
    }

    # Evaluate second TRANSFER on S-ALPHA (seq=6) -> sees only S-ALPHA's history
    r_alpha = client.post(
        "/decide",
        json=build_valid_event("TRANSFER", session_id="S-ALPHA", seq=6, ts="2026-12-10T22:40:00+06:00"),
    )
    assert r_alpha.status_code == 200
    assert r_alpha.json()["facts"] == {
        "f.failed_logins_60m": 2,
        "f.out_count_30m": 1,
        "f.dev_fail_30m": 2,
        "f.cp_senders_30m": 1,  # same sender A-113 twice -> 1 distinct sender
        "counterparty.mins_since_beneficiary_add": 3,
    }


def test_phase5_interface_resolve_identifier_and_protocol_ruleset() -> None:
    """Verifies FactFeatureEngine's Phase 5 contract for built-in facts, features, event.*, and undefined concepts."""
    session = make_test_session()
    engine = FactFeatureEngine()

    class ProtocolRuleset:
        def get_enabled_required_facts(self) -> list[str]:
            return [
                "event.amount",
                "account.balance",
                "f.out_count_10m",
                "undefined.failed_logins_15m",
                "account.balance",  # duplicate preserved once
            ]

    session.compiled_ruleset = ProtocolRuleset()
    ev = parse_ev("TRANSFER", seq=2, amount=15000)

    # Active ruleset gradable facts exclude event.* and undefined.*, deduplicating in first-seen order
    assert engine.get_active_ruleset_required_facts(session) == (
        "account.balance",
        "f.out_count_10m",
    )
    assert engine.compute_active_ruleset_response_facts(session, ev) == {
        "account.balance": 100000,
        "f.out_count_10m": 0,
    }

    # Direct identifier resolution for Phase 5 AST evaluator handles all 4 namespaces
    resolved = engine.compute_required_values(
        ("event.amount", "account.balance", "f.out_count_10m", "undefined.failed_logins_15m"),
        session,
        ev,
    )
    assert resolved == {
        "event.amount": 15000,
        "account.balance": 100000,
        "f.out_count_10m": 0,
        "undefined.failed_logins_15m": None,
    }

    # Explicit getters raise KeyError on unknown names to catch typos early
    with pytest.raises(KeyError):
        engine.get_builtin_fact("account.unknown", session, ev)
    with pytest.raises(KeyError):
        engine.get_feature("f.failed_logins_15m", session, ev)
    with pytest.raises(KeyError):
        engine.get_event_field("event.nonexistent", ev)


def test_http_declined_and_held_transactions_count_in_history_and_64bit_integer_precision() -> None:
    """
    Verifies:
    1. Processed money-out events that were HOLD or DECLINE (including Step 3 INSUFFICIENT_FUNDS)
       still enter session.history and count toward subsequent historical features, whereas
       400 invalid events never enter history.
    2. >64-bit integer amounts compute exact sums, maximums, and percentages without float drift.
    """
    huge_balance = 10**21
    huge_amt_1 = (10**20) + 7
    huge_amt_2 = (2 * (10**20)) + 13

    compiler = PreMappedRuleCompiler(
        {
            "R-BIG": (
                "account.balance",
                "txn.amount_pct_of_monthly_avg",
                "f.out_count_30m",
                "f.out_sum_30m",
                "f.tr_max_60m",
            )
        }
    )
    client = TestClient(create_app(rule_compiler=compiler))

    start = make_session_start(
        session_id="S-HUGE",
        accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": huge_balance}],
    )
    start["config"]["rules"]["rules"] = [
        {"id": "R-BIG", "priority": 10, "enabled": True, "text": "big"},
    ]
    assert client.post("/decide", json=start).status_code == 200

    # 1. Invalid 400 request (missing amount) must NOT enter history
    bad = build_valid_event("TRANSFER", session_id="S-HUGE", seq=2, ts="2026-12-10T22:31:00+06:00")
    del bad["amount"]
    assert client.post("/decide", json=bad).status_code == 400

    # 2. Valid seq=2 with amount > huge_balance -> Step 3 DECLINE (INSUFFICIENT_FUNDS), enters history!
    too_large = build_valid_event("TRANSFER", session_id="S-HUGE", seq=2, ts="2026-12-10T22:32:00+06:00")
    too_large["amount"] = huge_balance + 1
    r2 = client.post("/decide", json=too_large)
    assert r2.status_code == 200
    assert r2.json()["decision"] == "DECLINE"
    assert r2.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert "facts" not in r2.json()  # Step 3 stops before Step 4 rules

    # 3. Valid seq=3 >64-bit approved TRANSFER
    tr3 = build_valid_event("TRANSFER", session_id="S-HUGE", seq=3, ts="2026-12-10T22:35:00+06:00")
    tr3["amount"] = huge_amt_1
    tr3["customer"]["avg_monthly_out"] = 3
    r3 = client.post("/decide", json=tr3)
    assert r3.status_code == 200
    assert r3.json()["facts"] == {
        "account.balance": huge_balance,
        "txn.amount_pct_of_monthly_avg": (huge_amt_1 * 100) // 3,
        "f.out_count_30m": 1,  # seq=2 (DECLINE) counted!
        "f.out_sum_30m": huge_balance + 1,
        "f.tr_max_60m": huge_balance + 1,
    }

    # 4. Valid seq=4 >64-bit approved TRANSFER sees both seq=2 and seq=3 with exact integer precision
    tr4 = build_valid_event("TRANSFER", session_id="S-HUGE", seq=4, ts="2026-12-10T22:36:00+06:00")
    tr4["amount"] = huge_amt_2
    tr4["customer"]["avg_monthly_out"] = 7
    r4 = client.post("/decide", json=tr4)
    assert r4.status_code == 200
    assert r4.json()["facts"] == {
        "account.balance": huge_balance - huge_amt_1,
        "txn.amount_pct_of_monthly_avg": (huge_amt_2 * 100) // 7,
        "f.out_count_30m": 2,
        "f.out_sum_30m": (huge_balance + 1) + huge_amt_1,
        "f.tr_max_60m": huge_balance + 1,
    }

