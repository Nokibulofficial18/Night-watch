"""Abstract storage interface and isolated per-session state models."""

from abc import ABC, abstractmethod
import asyncio
import copy
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.schemas.events import RuleDefaultBlock, RulesetBlock, SessionConfigBlock


class RuleCompilerProtocol(Protocol):
    """Interface for compiling natural-language rulesets (implemented in Phase 5)."""

    def compile_ruleset(self, ruleset: RulesetBlock) -> Any:
        """Compile a RulesetBlock or raise CompilationFailedError on invalid grammar."""


class PassthroughRuleCompiler:
    """Phase 1 placeholder compiler before Phase 5 deterministic AST compiler is attached."""

    def compile_ruleset(self, ruleset: RulesetBlock) -> RulesetBlock:
        return ruleset


@dataclass
class AccountState:
    """Per-session isolated state for a single Byte City Bank account (A-...)."""

    account_id: str
    customer_id: str
    opening_balance: int
    available_balance: int
    is_frozen: bool = False


@dataclass(frozen=True)
class StoredOutcome:
    """Immutable record of an already-processed seq for idempotent duplicate replay."""

    seq: int
    canonical_fingerprint: str
    status_code: int
    body: dict[str, Any]


@dataclass
class SessionState:
    """
    Isolated runtime state for a single simulated night (session_id).
    Nothing is shared across SessionState instances.
    """

    session_id: str
    config: SessionConfigBlock
    accounts: dict[str, AccountState]
    fallback_default: RuleDefaultBlock
    active_raw_ruleset: RulesetBlock | None
    compiled_ruleset: Any | None = None
    next_expected_seq: int = 2
    ended: bool = False
    stored_outcomes: dict[int, StoredOutcome] = field(default_factory=dict)
    history: list[Any] = field(default_factory=list)

    @property
    def account_ids(self) -> frozenset[str]:
        return frozenset(self.accounts.keys())

    def record_outcome(
        self,
        seq: int,
        canonical_fingerprint: str,
        status_code: int,
        body: dict[str, Any],
    ) -> StoredOutcome:
        """Store an immutable deep copy of a seq response."""
        outcome = StoredOutcome(
            seq=seq,
            canonical_fingerprint=canonical_fingerprint,
            status_code=status_code,
            body=copy.deepcopy(body),
        )
        self.stored_outcomes[seq] = outcome
        if seq >= self.next_expected_seq:
            self.next_expected_seq = seq + 1
        return outcome

    @classmethod
    def from_session_start(
        cls,
        session_id: str,
        config: SessionConfigBlock,
        *,
        active_raw_ruleset: RulesetBlock | None,
        compiled_ruleset: Any | None,
    ) -> "SessionState":
        accounts = {
            item.account_id: AccountState(
                account_id=item.account_id,
                customer_id=item.customer_id,
                opening_balance=item.balance,
                available_balance=item.balance,
                is_frozen=False,
            )
            for item in config.accounts
        }
        return cls(
            session_id=session_id,
            config=config,
            accounts=accounts,
            fallback_default=config.rules.default,
            active_raw_ruleset=active_raw_ruleset,
            compiled_ruleset=compiled_ruleset,
        )


class SessionStore(ABC):
    """Storage interface hiding persistence details from API and engine layers."""

    @abstractmethod
    async def get_session_lock(self, session_id: str) -> asyncio.Lock:
        """Return an isolated asyncio.Lock scoped strictly to session_id."""

    @abstractmethod
    async def get_session(self, session_id: str) -> SessionState | None:
        """Fetch existing SessionState for session_id, or None if not started."""

    @abstractmethod
    async def save_session(self, session: SessionState) -> None:
        """Persist or update isolated SessionState."""

    @abstractmethod
    async def delete_session(self, session_id: str) -> None:
        """Remove a session and its synchronization state."""

    @abstractmethod
    async def list_session_ids(self) -> list[str]:
        """List active session IDs currently stored."""

    @abstractmethod
    async def clear(self) -> None:
        """Reset all stored sessions (primarily for testing)."""
