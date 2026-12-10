"""Data models for the per-session integer banking ledger (Problem Statement §10)."""

from dataclasses import dataclass, field
from datetime import timedelta, timezone
from enum import StrEnum
from typing import Any

from app.domain.constants import Decision, EventType, Rail, RuleDecision, Verdict
from app.schemas.events import parse_dhaka_timestamp

DHAKA_TZ = timezone(timedelta(hours=6))


def require_strict_int_money(value: Any, name: str = "amount") -> int:
    """Guarantee strict arbitrary-precision integer monetary values (never float or bool)."""
    if type(value) is not int:
        raise TypeError(f"Monetary field '{name}' must be strict int, got {type(value).__name__}")
    return value


def dhaka_hour_bucket(ts: str) -> str:
    """
    Return the Dhaka clock-hour key 'YYYY-MM-DDTHH' (UTC+06:00) in which the event happened
    (Problem Statement §10.3).
    """
    dt = parse_dhaka_timestamp(ts).astimezone(DHAKA_TZ)
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}"


class HoldStatus(StrEnum):
    """Lifecycle states of a held money-out transaction (Problem Statement §10.1, §10.4)."""

    OPEN = "OPEN"
    CAPTURED = "CAPTURED"
    RELEASED = "RELEASED"


@dataclass
class AccountState:
    """
    Per-session isolated ledger state for a single Byte City Bank account (A-...).

    Official invariants (Problem Statement §10.1):
    - All monetary fields are strict Python integers (never floats).
    - posted_balance == opening_balance + total_credits - total_approved_debits
    - available_balance == posted_balance - reserved_amount
    - reserved_amount >= 0 and available_balance >= 0
    """

    account_id: str
    customer_id: str
    opening_balance: int
    available_balance: int
    is_frozen: bool = False
    posted_balance: int | None = None
    reserved_amount: int = 0
    total_credits: int = 0
    total_approved_debits: int = 0

    def __post_init__(self) -> None:
        require_strict_int_money(self.opening_balance, "opening_balance")
        require_strict_int_money(self.available_balance, "available_balance")
        require_strict_int_money(self.reserved_amount, "reserved_amount")
        require_strict_int_money(self.total_credits, "total_credits")
        require_strict_int_money(self.total_approved_debits, "total_approved_debits")
        if self.posted_balance is None:
            self.posted_balance = self.available_balance + self.reserved_amount
        else:
            require_strict_int_money(self.posted_balance, "posted_balance")
        self.verify_invariants()

    def verify_invariants(self) -> None:
        """Assert exact integer accounting invariants."""
        for name, val in (
            ("opening_balance", self.opening_balance),
            ("posted_balance", self.posted_balance),
            ("available_balance", self.available_balance),
            ("reserved_amount", self.reserved_amount),
            ("total_credits", self.total_credits),
            ("total_approved_debits", self.total_approved_debits),
        ):
            require_strict_int_money(val, name)

        assert self.posted_balance is not None
        expected_posted = self.opening_balance + self.total_credits - self.total_approved_debits
        if self.posted_balance != expected_posted:
            raise AssertionError(
                f"Account {self.account_id} posted_balance={self.posted_balance} != {expected_posted}"
            )
        expected_available = self.posted_balance - self.reserved_amount
        if self.available_balance != expected_available:
            raise AssertionError(
                f"Account {self.account_id} available_balance={self.available_balance} != {expected_available}"
            )
        if self.reserved_amount < 0:
            raise AssertionError(
                f"Account {self.account_id} negative reserved_amount={self.reserved_amount}"
            )
        if self.available_balance < 0:
            raise AssertionError(
                f"Account {self.account_id} negative available_balance={self.available_balance}"
            )


@dataclass
class HeldTransaction:
    """Record of a money-out transaction whose final decision was HOLD (§10.1, §10.3, §10.4)."""

    seq: int
    event_type: EventType
    account_id: str
    amount: int
    ts: str
    dhaka_hour_key: str
    rail: Rail | None = None
    counterparty_account_id: str | None = None
    status: HoldStatus = HoldStatus.OPEN
    resolved_by_seq: int | None = None

    def __post_init__(self) -> None:
        require_strict_int_money(self.amount, "held.amount")
        if self.amount < 1:
            raise ValueError("Held transaction amount must be >= 1")


@dataclass(frozen=True)
class ProcessedTransactionRecord:
    """
    Immutable summary of every processed money event in a session, enabling ANALYST_VERDICT
    to inspect earlier transfers regardless of their original decision (§10.4).
    """

    seq: int
    event_type: EventType
    account_id: str
    amount: int
    final_decision: Decision
    rail: Rail | None = None
    counterparty_account_id: str | None = None


@dataclass(frozen=True)
class VerdictRecord:
    """Audit record of a processed ANALYST_VERDICT against an earlier transaction."""

    verdict_seq: int
    ref_seq: int
    verdict: Verdict
    money_effect: str  # "NONE" | "RELEASED" | "CAPTURED"
    confirmed_fraud_account_id: str | None = None


@dataclass(frozen=True)
class RuleEvaluationResult:
    """
    Clean boundary result produced by Step 4 (Rule Engine) for Steps 5-7 of the pipeline.
    Phase 3 uses a deterministic default/stub evaluator; Phase 4 & 5 plug in feature extraction
    and AST rule evaluation without changing ledger or transaction processor internals.
    """

    decision: RuleDecision
    reason_codes: list[str]
    matched_rules: list[str] = field(default_factory=list)
    any_matched_decline_freeze: bool = False
    facts: dict[str, Any] = field(default_factory=dict)
