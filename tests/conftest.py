"""Shared pytest fixtures and canonical payload builders for all 15 event types."""

import copy
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.storage.memory import InMemorySessionStore


@pytest.fixture()
def session_store() -> InMemorySessionStore:
    return InMemorySessionStore()


@pytest.fixture()
def client(session_store: InMemorySessionStore) -> TestClient:
    application = create_app(session_store=session_store)
    return TestClient(application)


def make_customer(customer_id: str = "C-113") -> dict[str, Any]:
    return {
        "id": customer_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 1460,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def make_ruleset(version: str = "R-1") -> dict[str, Any]:
    return {
        "version": version,
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-01",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest.",
            }
        ],
    }


def make_session_start(
    session_id: str = "S-014",
    *,
    accounts: list[dict[str, Any]] | None = None,
    balance: int = 80000,
) -> dict[str, Any]:
    if accounts is None:
        accounts = [
            {"account_id": "A-113", "customer_id": "C-113", "balance": balance},
            {"account_id": "A-200", "customer_id": "C-200", "balance": 50000},
        ]
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": copy.deepcopy(accounts),
            "rules": make_ruleset("R-1"),
        },
    }


def build_valid_event(
    event_type: str,
    *,
    session_id: str = "S-014",
    seq: int = 2,
    ts: str = "2026-12-10T22:40:00+06:00",
    received_at: str | None = None,
) -> dict[str, Any]:
    """Construct a schema-valid payload for any of the 15 official event types."""
    if event_type == "SESSION_START":
        payload = make_session_start(session_id=session_id)
        payload["seq"] = seq
        return payload

    resolved_received_at = (
        received_at
        if received_at is not None
        else ("2026-12-10T22:40:02+06:00" if ts == "2026-12-10T22:40:00+06:00" else ts)
    )

    envelope: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "type": event_type,
        "ts": ts,
        "received_at": resolved_received_at,
    }

    if event_type == "RULES_UPDATE":
        return {**envelope, "rules": make_ruleset("R-2")}
    if event_type == "SESSION_END":
        return envelope
    if event_type == "LOGIN":
        return {
            **envelope,
            "customer": make_customer(),
            "device_id": "D-ff02",
            "geo": "Dhaka",
            "success": False,
        }
    if event_type == "SIM_SWAP":
        return {**envelope, "customer": make_customer()}
    if event_type == "DEVICE_CHANGE":
        return {
            **envelope,
            "customer": make_customer(),
            "old_device_id": "D-old1",
            "new_device_id": "D-new2",
        }
    if event_type == "PASSWORD_RESET":
        return {
            **envelope,
            "customer": make_customer(),
            "device_id": "D-ff02",
            "method": "SMS_OTP",
        }
    if event_type == "BENEFICIARY_ADD":
        return {
            **envelope,
            "customer": make_customer(),
            "beneficiary": {
                "account_id": "X-771",
                "bank": "Eastern Bank",
                "name": "Rakib Traders",
            },
        }
    if event_type == "ANALYST_VERDICT":
        return {**envelope, "ref_seq": 2, "verdict": "FRAUD"}
    if event_type == "SALARY_CREDIT":
        return {
            **envelope,
            "customer": make_customer(),
            "account_id": "A-113",
            "amount": 45000,
            "source": "ByteCorp Ltd",
        }
    if event_type == "REMITTANCE_IN":
        return {
            **envelope,
            "customer": make_customer(),
            "account_id": "A-113",
            "amount": 25000,
            "source_country": "MY",
        }
    if event_type == "TRANSFER":
        return {
            **envelope,
            "customer": make_customer(),
            "account_id": "A-113",
            "amount": 15000,
            "rail": "NPSB",
            "device_id": "D-ff02",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "X-771",
                "bank": "Eastern Bank",
                "name": "Rakib Traders",
                "first_seen": None,
            },
            "memo": "invest bonus",
        }
    if event_type == "MFS_CASHOUT":
        return {
            **envelope,
            "customer": make_customer(),
            "account_id": "A-113",
            "amount": 5000,
            "agent_id": "AG-901",
            "geo": "Dhaka",
            "memo": "cash out",
        }
    if event_type == "CARD_TXN":
        return {
            **envelope,
            "customer": make_customer(),
            "account_id": "A-113",
            "amount": 1200,
            "card_id": "CARD-55",
            "merchant": {
                "id": "M-101",
                "category": "GROCERY",
                "country": "BD",
            },
            "entry_mode": "POS",
        }
    if event_type == "BILL_PAY":
        return {
            **envelope,
            "customer": make_customer(),
            "account_id": "A-113",
            "amount": 3200,
            "biller_category": "ELECTRICITY",
        }

    raise ValueError(f"Unsupported event_type in helper: {event_type}")
