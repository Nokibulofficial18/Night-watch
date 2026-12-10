"""Atomic per-session integer banking ledger (Problem Statement §10.1 - §10.5)."""

from contextlib import contextmanager
import copy
from dataclasses import dataclass, field
from typing import Iterator

from app.domain.constants import Decision, EventType, Rail, Verdict
from app.domain.ledger_models import (
    AccountState,
    HeldTransaction,
    HoldStatus,
    ProcessedTransactionRecord,
    VerdictRecord,
    dhaka_hour_bucket,
    require_strict_int_money,
)
from app.schemas.events import (
    AccountConfigItem,
    AnalystVerdictEvent,
    BillPayEvent,
    CardTxnEvent,
    MfsCashoutEvent,
    RemittanceInEvent,
    SalaryCreditEvent,
    TransferEvent,
)

MoneyInEvent = SalaryCreditEvent | RemittanceInEvent
MoneyOutEvent = TransferEvent | MfsCashoutEvent | CardTxnEvent | BillPayEvent


@dataclass
class _LedgerSnapshot:
    accounts: dict[str, AccountState]
    held_transactions: dict[int, HeldTransaction]
    processed_transactions: dict[int, ProcessedTransactionRecord]
    frozen_accounts: set[str]
    confirmed_fraud_counterparties: set[str]
    hourly_holds_used: dict[str, int]
    verdict_records: dict[int, VerdictRecord]


@dataclass
class SessionLedger:
    """
    Isolated per-session banking ledger maintaining accounts, available/posted/reserved
    balances, open/resolved holds, permanent freezes, confirmed-fraud counterparties,
    and Dhaka clock-hour analyst hold capacity.
    """

    session_id: str
    hold_capacity_per_hour: int
    accounts: dict[str, AccountState] = field(default_factory=dict)
    held_transactions: dict[int, HeldTransaction] = field(default_factory=dict)
    processed_transactions: dict[int, ProcessedTransactionRecord] = field(default_factory=dict)
    frozen_accounts: set[str] = field(default_factory=set)
    confirmed_fraud_counterparties: set[str] = field(default_factory=set)
    hourly_holds_used: dict[str, int] = field(default_factory=dict)
    verdict_records: dict[int, VerdictRecord] = field(default_factory=dict)

    def __post_init__(self) -> None:
        require_strict_int_money(self.hold_capacity_per_hour, "hold_capacity_per_hour")
        if self.hold_capacity_per_hour < 0:
            raise ValueError("hold_capacity_per_hour must be >= 0")
        for acc_id, acc in self.accounts.items():
            if acc.is_frozen:
                self.frozen_accounts.add(acc_id)
        self.verify_all_invariants()

    @classmethod
    def from_account_configs(
        cls,
        session_id: str,
        hold_capacity_per_hour: int,
        account_items: list[AccountConfigItem],
    ) -> "SessionLedger":
        accounts = {
            item.account_id: AccountState(
                account_id=item.account_id,
                customer_id=item.customer_id,
                opening_balance=item.balance,
                available_balance=item.balance,
                is_frozen=False,
            )
            for item in account_items
        }
        return cls(
            session_id=session_id,
            hold_capacity_per_hour=hold_capacity_per_hour,
            accounts=accounts,
        )

    # ------------------------------------------------------------------
    # Transactional Atomicity & Invariant Verification
    # ------------------------------------------------------------------

    def take_snapshot(self) -> _LedgerSnapshot:
        """Capture a complete rollback image of all mutable ledger state."""
        return _LedgerSnapshot(
            accounts=copy.deepcopy(self.accounts),
            held_transactions=copy.deepcopy(self.held_transactions),
            processed_transactions=dict(self.processed_transactions),
            frozen_accounts=set(self.frozen_accounts),
            confirmed_fraud_counterparties=set(self.confirmed_fraud_counterparties),
            hourly_holds_used=dict(self.hourly_holds_used),
            verdict_records=dict(self.verdict_records),
        )

    def restore_snapshot(self, snapshot: _LedgerSnapshot) -> None:
        """Restore ledger state in-place (preserving self.accounts dictionary identity)."""
        self.accounts.clear()
        self.accounts.update(snapshot.accounts)
        self.held_transactions.clear()
        self.held_transactions.update(snapshot.held_transactions)
        self.processed_transactions.clear()
        self.processed_transactions.update(snapshot.processed_transactions)
        self.frozen_accounts.clear()
        self.frozen_accounts.update(snapshot.frozen_accounts)
        self.confirmed_fraud_counterparties.clear()
        self.confirmed_fraud_counterparties.update(snapshot.confirmed_fraud_counterparties)
        self.hourly_holds_used.clear()
        self.hourly_holds_used.update(snapshot.hourly_holds_used)
        self.verdict_records.clear()
        self.verdict_records.update(snapshot.verdict_records)

    @contextmanager
    def atomic_operation(self) -> Iterator[None]:
        """
        Execute a ledger operation atomically: if any exception occurs mid-operation,
        all account balances, holds, freezes, capacities, and fraud tags roll back cleanly.
        """
        snapshot = self.take_snapshot()
        try:
            yield
            self.verify_all_invariants()
        except BaseException:
            self.restore_snapshot(snapshot)
            raise

    def verify_all_invariants(self) -> None:
        """Verify per-account balance equations and cross-table hold consistency."""
        open_reserved_by_account: dict[str, int] = {acc_id: 0 for acc_id in self.accounts}
        for hold in self.held_transactions.values():
            if hold.status == HoldStatus.OPEN:
                open_reserved_by_account[hold.account_id] = (
                    open_reserved_by_account.get(hold.account_id, 0) + hold.amount
                )

        for acc_id, account in self.accounts.items():
            account.verify_invariants()
            expected_reserved = open_reserved_by_account.get(acc_id, 0)
            if account.reserved_amount != expected_reserved:
                raise AssertionError(
                    f"Account {acc_id} reserved_amount={account.reserved_amount} "
                    f"!= open holds sum {expected_reserved}"
                )
            if account.is_frozen != (acc_id in self.frozen_accounts):
                raise AssertionError(f"Freeze state mismatch on account {acc_id}")

    # ------------------------------------------------------------------
    # Read Queries (Used by Pipeline Steps 2-6 and Phase 4 Built-in Facts)
    # ------------------------------------------------------------------

    def get_account(self, account_id: str) -> AccountState:
        if account_id not in self.accounts:
            raise KeyError(f"Unknown account_id in ledger: {account_id}")
        return self.accounts[account_id]

    def get_available_balance(self, account_id: str) -> int:
        return self.get_account(account_id).available_balance

    def get_posted_balance(self, account_id: str) -> int:
        posted = self.get_account(account_id).posted_balance
        assert posted is not None
        return posted

    def get_reserved_amount(self, account_id: str) -> int:
        return self.get_account(account_id).reserved_amount

    def is_frozen(self, account_id: str) -> bool:
        return self.get_account(account_id).is_frozen

    def is_confirmed_fraud_counterparty(self, counterparty_account_id: str) -> bool:
        return counterparty_account_id in self.confirmed_fraud_counterparties

    def get_hourly_holds_used(self, dhaka_hour_key: str) -> int:
        return self.hourly_holds_used.get(dhaka_hour_key, 0)

    def has_hold_capacity_for_ts(self, ts: str) -> bool:
        hour_key = dhaka_hour_bucket(ts)
        return self.get_hourly_holds_used(hour_key) < self.hold_capacity_per_hour

    # ------------------------------------------------------------------
    # Atomic Ledger Mutations
    # ------------------------------------------------------------------

    def apply_incoming_credit(self, event: MoneyInEvent) -> int:
        """
        Step 1: Credit incoming SALARY_CREDIT or REMITTANCE_IN.
        Money coming in is always credited, even into a frozen account (§10.1, §10.5).
        """
        amount = require_strict_int_money(event.amount, "event.amount")
        if amount < 1:
            raise ValueError("Credit amount must be >= 1")

        with self.atomic_operation():
            if event.seq in self.processed_transactions:
                raise ValueError(f"Duplicate ledger execution prevented for seq={event.seq}")

            account = self.get_account(event.account_id)
            self._credit_account_raw(account, amount)
            self.processed_transactions[event.seq] = ProcessedTransactionRecord(
                seq=event.seq,
                event_type=event.type,
                account_id=event.account_id,
                amount=amount,
                final_decision=Decision.APPROVE,
            )
            return account.available_balance

    def apply_approved_money_out(self, event: MoneyOutEvent) -> int:
        """
        Step 7 (APPROVE): Atomically debit sender and, on an INTERNAL transfer,
        immediately credit the receiving A- account (even if receiver is frozen).
        """
        amount = require_strict_int_money(event.amount, "event.amount")
        if amount < 1:
            raise ValueError("Debit amount must be >= 1")

        with self.atomic_operation():
            if event.seq in self.processed_transactions:
                raise ValueError(f"Duplicate ledger execution prevented for seq={event.seq}")

            sender = self.get_account(event.account_id)
            if sender.is_frozen:
                raise ValueError(f"Cannot approve debit from frozen account {sender.account_id}")
            if sender.available_balance < amount:
                raise ValueError(
                    f"Insufficient available balance on {sender.account_id}: "
                    f"{sender.available_balance} < {amount}"
                )

            receiver: AccountState | None = None
            rail: Rail | None = None
            cp_account_id: str | None = None
            if isinstance(event, TransferEvent):
                rail = event.rail
                cp_account_id = event.counterparty.account_id
                if event.rail == Rail.INTERNAL:
                    receiver = self.get_account(cp_account_id)

            self._debit_account_raw(sender, amount)
            if receiver is not None:
                self._credit_account_raw(receiver, amount)

            self.processed_transactions[event.seq] = ProcessedTransactionRecord(
                seq=event.seq,
                event_type=event.type,
                account_id=event.account_id,
                amount=amount,
                final_decision=Decision.APPROVE,
                rail=rail,
                counterparty_account_id=cp_account_id,
            )
            return sender.available_balance

    def apply_held_money_out(self, event: MoneyOutEvent) -> int:
        """
        Step 7 (HOLD): Atomically consume 1 unit of Dhaka clock-hour hold capacity,
        reserve amount on sender (lowering available_balance), and record open hold.
        INTERNAL transfer receiver is NOT credited while held (§10.1).
        """
        amount = require_strict_int_money(event.amount, "event.amount")
        if amount < 1:
            raise ValueError("Hold amount must be >= 1")

        hour_key = dhaka_hour_bucket(event.ts)

        with self.atomic_operation():
            if event.seq in self.processed_transactions or event.seq in self.held_transactions:
                raise ValueError(f"Duplicate hold reservation prevented for seq={event.seq}")

            sender = self.get_account(event.account_id)
            if sender.is_frozen:
                raise ValueError(f"Cannot hold funds from frozen account {sender.account_id}")
            if sender.available_balance < amount:
                raise ValueError(
                    f"Insufficient available balance on {sender.account_id}: "
                    f"{sender.available_balance} < {amount}"
                )

            used = self.hourly_holds_used.get(hour_key, 0)
            if used >= self.hold_capacity_per_hour:
                raise ValueError(f"Hold capacity already exhausted for Dhaka hour {hour_key}")

            rail: Rail | None = None
            cp_account_id: str | None = None
            if isinstance(event, TransferEvent):
                rail = event.rail
                cp_account_id = event.counterparty.account_id
                if event.rail == Rail.INTERNAL:
                    # Validate receiver exists prior to mutating sender
                    _ = self.get_account(cp_account_id)

            self.hourly_holds_used[hour_key] = used + 1
            sender.reserved_amount += amount
            sender.available_balance -= amount

            self.held_transactions[event.seq] = HeldTransaction(
                seq=event.seq,
                event_type=event.type,
                account_id=event.account_id,
                amount=amount,
                ts=event.ts,
                dhaka_hour_key=hour_key,
                rail=rail,
                counterparty_account_id=cp_account_id,
                status=HoldStatus.OPEN,
            )
            self.processed_transactions[event.seq] = ProcessedTransactionRecord(
                seq=event.seq,
                event_type=event.type,
                account_id=event.account_id,
                amount=amount,
                final_decision=Decision.HOLD,
                rail=rail,
                counterparty_account_id=cp_account_id,
            )
            return sender.available_balance

    def apply_declined_money_out(
        self,
        event: MoneyOutEvent,
        *,
        freeze_account: bool = False,
    ) -> int:
        """
        Steps 2, 3, or 7 (DECLINE): Do not debit or reserve money.
        Optionally freeze sender permanently for the rest of the night (Step 6/7, §10.5).
        Records transaction so a later FRAUD verdict on a declined TRANSFER still marks
        its counterparty as confirmed_fraud (§10.4).
        """
        amount = require_strict_int_money(event.amount, "event.amount")

        with self.atomic_operation():
            if event.seq in self.processed_transactions:
                raise ValueError(f"Duplicate ledger execution prevented for seq={event.seq}")

            sender = self.get_account(event.account_id)
            if freeze_account:
                self._freeze_account_raw(sender)

            rail: Rail | None = None
            cp_account_id: str | None = None
            if isinstance(event, TransferEvent):
                rail = event.rail
                cp_account_id = event.counterparty.account_id

            self.processed_transactions[event.seq] = ProcessedTransactionRecord(
                seq=event.seq,
                event_type=event.type,
                account_id=event.account_id,
                amount=amount,
                final_decision=Decision.DECLINE,
                rail=rail,
                counterparty_account_id=cp_account_id,
            )
            return sender.available_balance

    def freeze_account(self, account_id: str) -> None:
        """Permanently freeze account_id for the remainder of the session (§10.5)."""
        with self.atomic_operation():
            account = self.get_account(account_id)
            self._freeze_account_raw(account)

    def apply_analyst_verdict(self, event: AnalystVerdictEvent) -> VerdictRecord | None:
        """
        Apply official ANALYST_VERDICT effects (Problem Statement §10.4):
        1. If ref_seq is an open HOLD:
           - FRAUD releases reserved funds back to sender's available_balance.
           - LEGIT captures reserved funds into final approved debit, and on an INTERNAL
             transfer credits the receiving account.
           (Hourly hold capacity is NEVER restored — §10.3.)
        2. In all other cases (not a HOLD, already resolved, never processed, given up,
           in the future, or not a money event): no money effect.
        3. A FRAUD verdict on a processed TRANSFER marks counterparty.account_id as a
           confirmed fraudster regardless of the original decision on that transfer.
        4. A repeated verdict on an already-resolved ref_seq changes nothing more.
        """
        ref_seq = event.ref_seq
        ref_tx = self.processed_transactions.get(ref_seq)
        if ref_tx is None:
            # Event was never processed, dropped, is still in the future, or was not a money event.
            return None

        if ref_seq in self.verdict_records:
            # Repeated verdict on an already-verdicted transaction changes nothing more (§10.4).
            return None

        with self.atomic_operation():
            money_effect = "NONE"
            held = self.held_transactions.get(ref_seq)

            if held is not None and held.status == HoldStatus.OPEN:
                sender = self.get_account(held.account_id)
                if event.verdict == Verdict.FRAUD:
                    sender.reserved_amount -= held.amount
                    sender.available_balance += held.amount
                    held.status = HoldStatus.RELEASED
                    held.resolved_by_seq = event.seq
                    money_effect = "RELEASED"
                else:
                    # Verdict.LEGIT: turn reservation into final debit (available_balance unchanged)
                    receiver: AccountState | None = None
                    if (
                        held.event_type == EventType.TRANSFER
                        and held.rail == Rail.INTERNAL
                        and held.counterparty_account_id is not None
                    ):
                        receiver = self.get_account(held.counterparty_account_id)

                    sender.reserved_amount -= held.amount
                    sender.total_approved_debits += held.amount
                    assert sender.posted_balance is not None
                    sender.posted_balance -= held.amount
                    if receiver is not None:
                        self._credit_account_raw(receiver, held.amount)

                    held.status = HoldStatus.CAPTURED
                    held.resolved_by_seq = event.seq
                    money_effect = "CAPTURED"

            confirmed_cp: str | None = None
            if (
                event.verdict == Verdict.FRAUD
                and ref_tx.event_type == EventType.TRANSFER
                and ref_tx.counterparty_account_id is not None
            ):
                self.confirmed_fraud_counterparties.add(ref_tx.counterparty_account_id)
                confirmed_cp = ref_tx.counterparty_account_id

            record = VerdictRecord(
                verdict_seq=event.seq,
                ref_seq=ref_seq,
                verdict=event.verdict,
                money_effect=money_effect,
                confirmed_fraud_account_id=confirmed_cp,
            )
            self.verdict_records[ref_seq] = record
            return record

    # ------------------------------------------------------------------
    # Low-level Primitives (Invoked exclusively inside atomic_operation)
    # ------------------------------------------------------------------

    @staticmethod
    def _credit_account_raw(account: AccountState, amount: int) -> None:
        assert account.posted_balance is not None
        account.total_credits += amount
        account.posted_balance += amount
        account.available_balance += amount

    @staticmethod
    def _debit_account_raw(account: AccountState, amount: int) -> None:
        assert account.posted_balance is not None
        account.total_approved_debits += amount
        account.posted_balance -= amount
        account.available_balance -= amount

    def _freeze_account_raw(self, account: AccountState) -> None:
        account.is_frozen = True
        self.frozen_accounts.add(account.account_id)
