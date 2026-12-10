"""Strict Pydantic v2 schemas for all 15 Night Watch event types and responses."""

from datetime import date, datetime
import json
import re
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.domain.constants import (
    AgeBand,
    CustomerSegment,
    Decision,
    EntryMode,
    EventType,
    FraudFamilyReason,
    Rail,
    RuleDecision,
    Verdict,
)

DHAKA_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _require_strict_int(value: Any) -> int:
    """Enforce JSON integer strictly (rejecting Python bool, float, str)."""
    if type(value) is not int:
        raise ValueError("Expected strict integer")
    return value


def _require_strict_bool(value: Any) -> bool:
    """Enforce JSON boolean strictly (rejecting 0/1 ints and strings)."""
    if type(value) is not bool:
        raise ValueError("Expected strict boolean")
    return value


def _require_strict_str(value: Any) -> str:
    """Enforce JSON string strictly."""
    if type(value) is not str:
        raise ValueError("Expected strict string")
    return value


def parse_dhaka_timestamp(value: str) -> datetime:
    """Parse and validate YYYY-MM-DDTHH:MM:SS+06:00 timestamp."""
    if not DHAKA_TS_RE.match(value):
        raise ValueError("Timestamp must match YYYY-MM-DDTHH:MM:SS+06:00")
    return datetime.fromisoformat(value)


def _validate_dhaka_timestamp(value: str) -> str:
    parse_dhaka_timestamp(value)
    return value


def parse_iso_date(value: str) -> date:
    """Parse and validate YYYY-MM-DD calendar date."""
    if not ISO_DATE_RE.match(value):
        raise ValueError("Date must match YYYY-MM-DD")
    return date.fromisoformat(value)


def _validate_nullable_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError("first_seen must be YYYY-MM-DD string or null")
    parse_iso_date(value)
    return value


def _require_positive_int(value: int) -> int:
    if value < 1:
        raise ValueError("Value must be >= 1")
    return value


def _require_non_negative_int(value: int) -> int:
    if value < 0:
        raise ValueError("Value must be >= 0")
    return value


StrictWholeInt = Annotated[int, BeforeValidator(_require_strict_int)]
PositiveInt = Annotated[StrictWholeInt, AfterValidator(_require_positive_int)]
NonNegativeInt = Annotated[StrictWholeInt, AfterValidator(_require_non_negative_int)]
StrictBoolean = Annotated[bool, BeforeValidator(_require_strict_bool)]
StrictString = Annotated[str, BeforeValidator(_require_strict_str)]
DhakaTimestamp = Annotated[StrictString, AfterValidator(_validate_dhaka_timestamp)]
NullableIsoDate = Annotated[str | None, BeforeValidator(_validate_nullable_iso_date)]


class NightWatchBaseModel(BaseModel):
    """Base model ignoring undocumented extra fields per Problem Statement §7.2."""

    model_config = ConfigDict(extra="ignore", frozen=True)


# ---------------------------------------------------------------------------
# Nested Entity Blocks (Problem Statement §7.5 - §7.7, Rule Language §1.1)
# ---------------------------------------------------------------------------


class CustomerBlock(NightWatchBaseModel):
    """Customer profile block (Problem Statement §7.5)."""

    id: StrictString
    segment: CustomerSegment
    age_band: AgeBand
    account_age_days: NonNegativeInt
    last_active_days: NonNegativeInt
    avg_monthly_out: NonNegativeInt
    home_geo: StrictString


class CounterpartyBlock(NightWatchBaseModel):
    """Transfer payee block (Problem Statement §7.6). Note: first_seen key is required."""

    account_id: StrictString
    bank: StrictString
    name: StrictString
    first_seen: NullableIsoDate = Field(...)


class BeneficiaryBlock(NightWatchBaseModel):
    """Saved beneficiary block (Problem Statement §7.6)."""

    account_id: StrictString
    bank: StrictString
    name: StrictString


class MerchantBlock(NightWatchBaseModel):
    """Card merchant block (Problem Statement §7.6)."""

    id: StrictString
    category: StrictString
    country: StrictString


class AccountConfigItem(NightWatchBaseModel):
    """Opening account entry in SESSION_START.config.accounts (Problem Statement §7.7)."""

    account_id: StrictString
    customer_id: StrictString
    balance: NonNegativeInt


class RuleDefaultBlock(NightWatchBaseModel):
    """Fallback outcome when no rule matches (Rule Language §1.1, §1.2)."""

    decision: RuleDecision
    reason: FraudFamilyReason


class RawRuleItem(NightWatchBaseModel):
    """Single natural-language rule entry in a ruleset (Rule Language §1.1, §1.2)."""

    id: StrictString
    priority: StrictWholeInt
    enabled: StrictBoolean
    text: StrictString


class RulesetBlock(NightWatchBaseModel):
    """Ruleset payload in SESSION_START.config.rules and RULES_UPDATE.rules."""

    version: StrictString
    default: RuleDefaultBlock
    rules: list[RawRuleItem]


class SessionConfigBlock(NightWatchBaseModel):
    """Session configuration block in SESSION_START (Problem Statement §7.7)."""

    night_start: DhakaTimestamp
    night_end: DhakaTimestamp
    hold_capacity_per_hour: NonNegativeInt
    gap_timeout_ms: NonNegativeInt
    accounts: list[AccountConfigItem]
    rules: RulesetBlock

    @model_validator(mode="after")
    def _validate_night_window_and_accounts(self) -> "SessionConfigBlock":
        if parse_dhaka_timestamp(self.night_end) < parse_dhaka_timestamp(self.night_start):
            raise ValueError("night_end cannot be earlier than night_start")
        seen_accounts: set[str] = set()
        for acc in self.accounts:
            if acc.account_id in seen_accounts:
                raise ValueError(f"Duplicate account_id in config.accounts: {acc.account_id}")
            seen_accounts.add(acc.account_id)
        return self


# ---------------------------------------------------------------------------
# Envelope & All 15 Event Models (Problem Statement §7.2 - §7.4)
# ---------------------------------------------------------------------------


class BaseEvent(NightWatchBaseModel):
    """Common envelope shared by all 15 event types (Problem Statement §7.2)."""

    session_id: StrictString
    seq: PositiveInt
    type: EventType
    ts: DhakaTimestamp
    received_at: DhakaTimestamp

    @model_validator(mode="after")
    def _validate_received_at_not_before_ts(self) -> "BaseEvent":
        """Enforce Problem Statement §7.2: received_at must be >= ts."""
        if parse_dhaka_timestamp(self.received_at) < parse_dhaka_timestamp(self.ts):
            raise ValueError("received_at cannot be earlier than ts")
        return self

    def canonical_dict(self) -> dict[str, Any]:
        """Return documented fields only (ignoring unlisted extra fields per §7.2)."""
        return self.model_dump(mode="json", exclude_unset=True)

    def canonical_fingerprint(self) -> str:
        """
        Return type-safe canonical JSON string (preventing Python True == 1 collisions).

        Per Organizer Clarification 3: two deliveries are duplicates when they share the
        same session_id, seq, and documented payload excluding 'received_at'.
        """
        fingerprint_payload = self.canonical_dict()
        fingerprint_payload.pop("received_at", None)
        return json.dumps(
            fingerprint_payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )


class SessionStartEvent(BaseEvent):
    """1. SESSION_START (seq must equal 1 per Problem Statement §6)."""

    type: Literal[EventType.SESSION_START]
    config: SessionConfigBlock

    @model_validator(mode="after")
    def _validate_seq_is_one(self) -> "SessionStartEvent":
        if self.seq != 1:
            raise ValueError("SESSION_START must have seq == 1")
        return self


class RulesUpdateEvent(BaseEvent):
    """2. RULES_UPDATE."""

    type: Literal[EventType.RULES_UPDATE]
    rules: RulesetBlock


class SessionEndEvent(BaseEvent):
    """3. SESSION_END."""

    type: Literal[EventType.SESSION_END]


class LoginEvent(BaseEvent):
    """4. LOGIN."""

    type: Literal[EventType.LOGIN]
    customer: CustomerBlock
    device_id: StrictString
    geo: StrictString
    success: StrictBoolean


class SimSwapEvent(BaseEvent):
    """5. SIM_SWAP."""

    type: Literal[EventType.SIM_SWAP]
    customer: CustomerBlock


class DeviceChangeEvent(BaseEvent):
    """6. DEVICE_CHANGE."""

    type: Literal[EventType.DEVICE_CHANGE]
    customer: CustomerBlock
    old_device_id: StrictString
    new_device_id: StrictString


class PasswordResetEvent(BaseEvent):
    """7. PASSWORD_RESET."""

    type: Literal[EventType.PASSWORD_RESET]
    customer: CustomerBlock
    device_id: StrictString
    method: StrictString


class BeneficiaryAddEvent(BaseEvent):
    """8. BENEFICIARY_ADD."""

    type: Literal[EventType.BENEFICIARY_ADD]
    customer: CustomerBlock
    beneficiary: BeneficiaryBlock


class AnalystVerdictEvent(BaseEvent):
    """9. ANALYST_VERDICT."""

    type: Literal[EventType.ANALYST_VERDICT]
    ref_seq: PositiveInt
    verdict: Verdict


class SalaryCreditEvent(BaseEvent):
    """10. SALARY_CREDIT (Money-in)."""

    type: Literal[EventType.SALARY_CREDIT]
    customer: CustomerBlock
    account_id: StrictString
    amount: PositiveInt
    source: StrictString


class RemittanceInEvent(BaseEvent):
    """11. REMITTANCE_IN (Money-in)."""

    type: Literal[EventType.REMITTANCE_IN]
    customer: CustomerBlock
    account_id: StrictString
    amount: PositiveInt
    source_country: StrictString


class TransferEvent(BaseEvent):
    """12. TRANSFER (Money-out)."""

    type: Literal[EventType.TRANSFER]
    customer: CustomerBlock
    account_id: StrictString
    amount: PositiveInt
    rail: Rail
    device_id: StrictString
    geo: StrictString
    counterparty: CounterpartyBlock
    memo: StrictString | None = None


class MfsCashoutEvent(BaseEvent):
    """13. MFS_CASHOUT (Money-out)."""

    type: Literal[EventType.MFS_CASHOUT]
    customer: CustomerBlock
    account_id: StrictString
    amount: PositiveInt
    agent_id: StrictString
    geo: StrictString
    memo: StrictString | None = None


class CardTxnEvent(BaseEvent):
    """14. CARD_TXN (Money-out)."""

    type: Literal[EventType.CARD_TXN]
    customer: CustomerBlock
    account_id: StrictString
    amount: PositiveInt
    card_id: StrictString
    merchant: MerchantBlock
    entry_mode: EntryMode


class BillPayEvent(BaseEvent):
    """15. BILL_PAY (Money-out)."""

    type: Literal[EventType.BILL_PAY]
    customer: CustomerBlock
    account_id: StrictString
    amount: PositiveInt
    biller_category: StrictString


AnyEvent = (
    SessionStartEvent
    | RulesUpdateEvent
    | SessionEndEvent
    | LoginEvent
    | SimSwapEvent
    | DeviceChangeEvent
    | PasswordResetEvent
    | BeneficiaryAddEvent
    | AnalystVerdictEvent
    | SalaryCreditEvent
    | RemittanceInEvent
    | TransferEvent
    | MfsCashoutEvent
    | CardTxnEvent
    | BillPayEvent
)

EVENT_MODEL_BY_TYPE: dict[EventType, type[BaseEvent]] = {
    EventType.SESSION_START: SessionStartEvent,
    EventType.RULES_UPDATE: RulesUpdateEvent,
    EventType.SESSION_END: SessionEndEvent,
    EventType.LOGIN: LoginEvent,
    EventType.SIM_SWAP: SimSwapEvent,
    EventType.DEVICE_CHANGE: DeviceChangeEvent,
    EventType.PASSWORD_RESET: PasswordResetEvent,
    EventType.BENEFICIARY_ADD: BeneficiaryAddEvent,
    EventType.ANALYST_VERDICT: AnalystVerdictEvent,
    EventType.SALARY_CREDIT: SalaryCreditEvent,
    EventType.REMITTANCE_IN: RemittanceInEvent,
    EventType.TRANSFER: TransferEvent,
    EventType.MFS_CASHOUT: MfsCashoutEvent,
    EventType.CARD_TXN: CardTxnEvent,
    EventType.BILL_PAY: BillPayEvent,
}


# ---------------------------------------------------------------------------
# Response Models (Problem Statement §8.1 - §8.4)
# ---------------------------------------------------------------------------


class FreezeAction(NightWatchBaseModel):
    """FREEZE action object in response.actions (Problem Statement §8.1, §10.2 Step 6)."""

    type: Literal["FREEZE"] = "FREEZE"
    account_id: StrictString


class AckResponseModel(NightWatchBaseModel):
    """Canonical response for all 9 non-money event types (Problem Statement §8.2)."""

    decision: Literal[Decision.ACK] = Decision.ACK
    reason_codes: list[StrictString] = Field(default_factory=lambda: ["NONE"])
    matched_rules: list[StrictString] = Field(default_factory=list)
    actions: list[FreezeAction] = Field(default_factory=list)


class MoneyDecisionResponseModel(NightWatchBaseModel):
    """Response for money-in and money-out events (Problem Statement §8.1, §8.2)."""

    decision: Literal[Decision.APPROVE, Decision.HOLD, Decision.DECLINE]
    reason_codes: list[StrictString]
    matched_rules: list[StrictString]
    actions: list[FreezeAction]
    balance_after: StrictWholeInt
    facts: dict[str, Any] | None = None
    explanation: StrictString

    def to_wire_dict(self) -> dict[str, Any]:
        """Serialize response omitting facts when rules were not reached (§8.1, §8.2)."""
        payload: dict[str, Any] = {
            "decision": self.decision.value,
            "reason_codes": list(self.reason_codes),
            "matched_rules": list(self.matched_rules),
            "actions": [a.model_dump(mode="json") for a in self.actions],
            "balance_after": self.balance_after,
        }
        if self.facts is not None:
            payload["facts"] = self.facts
        payload["explanation"] = self.explanation
        return payload


class ErrorResponseModel(NightWatchBaseModel):
    """Error response body {"error": "<CODE>"} (Problem Statement §8.4)."""

    error: StrictString
