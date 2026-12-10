"""Abstract storage interface and isolated per-session state models."""

from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.domain.history import SessionHistory
from app.domain.idempotency import StoredOutcome
from app.domain.ledger import SessionLedger
from app.domain.ledger_models import AccountState
from app.domain.sequencer import ClockProtocol, RealMonotonicClock, SessionSequencer
from app.schemas.events import RuleDefaultBlock, RulesetBlock, SessionConfigBlock


class RuleCompilerProtocol(Protocol):
    """Interface for compiling natural-language rulesets (implemented in Phase 5)."""

    def compile_ruleset(self, ruleset: RulesetBlock) -> Any:
        """Compile a RulesetBlock or raise CompilationFailedError on invalid grammar."""


class PassthroughRuleCompiler:
    """Phase 1-3 placeholder compiler before Phase 5 deterministic AST compiler is attached."""

    def compile_ruleset(self, ruleset: RulesetBlock) -> RulesetBlock:
        return ruleset


@dataclass
class SessionState:
    """
    Isolated runtime state for a single simulated night (session_id).
    Nothing is shared across SessionState instances.
    """

    session_id: str
    config: SessionConfigBlock
    ledger: SessionLedger
    fallback_default: RuleDefaultBlock
    active_raw_ruleset: RulesetBlock | None
    compiled_ruleset: Any | None = None
    sequencer: SessionSequencer = field(default_factory=lambda: SessionSequencer(session_id=""))
    ended: bool = False
    is_initialized: bool = True
    history: SessionHistory = field(default_factory=SessionHistory)

    @property
    def accounts(self) -> dict[str, AccountState]:
        """Direct view of the session ledger's per-account states."""
        return self.ledger.accounts

    @property
    def account_ids(self) -> frozenset[str]:
        return frozenset(self.ledger.accounts.keys())

    @property
    def next_expected_seq(self) -> int:
        return self.sequencer.next_expected_seq

    @next_expected_seq.setter
    def next_expected_seq(self, value: int) -> None:
        self.sequencer.next_expected_seq = value

    @property
    def stored_outcomes(self) -> dict[int, StoredOutcome]:
        return self.sequencer.idempotency.completed

    def record_outcome(
        self,
        seq: int,
        canonical_fingerprint: str,
        status_code: int,
        body: dict[str, Any],
    ) -> StoredOutcome:
        """Store an immutable deep copy of a seq response and advance next_expected_seq."""
        outcome = self.sequencer.idempotency.record(
            seq=seq,
            canonical_fingerprint=canonical_fingerprint,
            status_code=status_code,
            body=body,
        )
        if seq >= self.sequencer.next_expected_seq:
            self.sequencer.next_expected_seq = seq + 1
        return outcome

    @classmethod
    def from_session_start(
        cls,
        session_id: str,
        config: SessionConfigBlock,
        *,
        active_raw_ruleset: RulesetBlock | None,
        compiled_ruleset: Any | None,
        clock: ClockProtocol | None = None,
        initial_next_seq: int = 2,
        is_initialized: bool = True,
    ) -> "SessionState":
        ledger = SessionLedger.from_account_configs(
            session_id=session_id,
            hold_capacity_per_hour=config.hold_capacity_per_hour,
            account_items=config.accounts,
        )
        resolved_clock = clock if clock is not None else RealMonotonicClock()
        sequencer = SessionSequencer(
            session_id=session_id,
            gap_timeout_ms=config.gap_timeout_ms,
            clock=resolved_clock,
            next_expected_seq=initial_next_seq,
        )
        return cls(
            session_id=session_id,
            config=config,
            ledger=ledger,
            fallback_default=config.rules.default,
            active_raw_ruleset=active_raw_ruleset,
            compiled_ruleset=compiled_ruleset,
            sequencer=sequencer,
            is_initialized=is_initialized,
            history=SessionHistory(session_id=session_id),
        )


class SessionStore(ABC):
    """Storage interface hiding persistence details from API and engine layers."""

    @abstractmethod
    async def get_session_lock(self, session_id: str) -> asyncio.Lock:
        """Return an isolated asyncio.Lock scoped strictly to session_id."""

    @abstractmethod
    async def get_session(self, session_id: str) -> SessionState | None:
        """Fetch existing initialized SessionState for session_id, or None if not started."""

    @abstractmethod
    async def get_or_create_bootstrap_session(
        self,
        session_id: str,
        config: SessionConfigBlock,
        *,
        clock: ClockProtocol,
    ) -> SessionState:
        """
        Atomically return an existing session (initialized or currently bootstrapping seq=1)
        or register a new bootstrapping SessionState at next_expected_seq=1.
        """

    @abstractmethod
    async def discard_uninitialized_session(
        self,
        session_id: str,
        session: SessionState,
    ) -> None:
        """Clean up a bootstrapping session if seq=1 failed unexpectedly or was cancelled."""

    @abstractmethod
    async def save_session(self, session: SessionState) -> None:
        """Persist or update isolated SessionState."""

    @abstractmethod
    async def delete_session(self, session_id: str) -> None:
        """Remove a session and its synchronization state."""

    @abstractmethod
    async def list_session_ids(self) -> list[str]:
        """List active initialized session IDs currently stored."""

    @abstractmethod
    async def clear(self) -> None:
        """Reset all stored sessions (primarily for testing)."""


__all__ = [
    "AccountState",
    "PassthroughRuleCompiler",
    "RuleCompilerProtocol",
    "SessionHistory",
    "SessionState",
    "SessionStore",
    "StoredOutcome",
]
