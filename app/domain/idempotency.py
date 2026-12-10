"""Per-session idempotency store and canonical payload replay (Problem Statement §6, §8.4)."""

import copy
from dataclasses import dataclass, field
from typing import Any

from app.domain.constants import ErrorCode
from app.domain.errors import NightWatchError


@dataclass(frozen=True)
class StoredOutcome:
    """Immutable record of a committed sequence outcome (HTTP 200 or HTTP 422)."""

    seq: int
    canonical_fingerprint: str
    status_code: int
    body: dict[str, Any]

    def clone_response(self) -> tuple[int, dict[str, Any]]:
        """Return status code and a deep copy of the body so stored state cannot be mutated."""
        return self.status_code, copy.deepcopy(self.body)


@dataclass
class IdempotencyStore:
    """
    Stores committed responses keyed by seq for a single isolated session.

    Per Problem Statement §6 and Rule Language §1.8:
    - Duplicate deliveries (same seq, same canonical payload) replay the exact original
      response even if rulesets or session state have changed since.
    - Different payload for an already-known seq raises 409 PAYLOAD_MISMATCH.
    - Records are never cleared on RULES_UPDATE.
    """

    completed: dict[int, StoredOutcome] = field(default_factory=dict)

    def match_or_raise_conflict(
        self,
        seq: int,
        canonical_fingerprint: str,
    ) -> StoredOutcome | None:
        """
        Return the committed StoredOutcome if seq was already committed with the same fingerprint.
        Raise 409 PAYLOAD_MISMATCH if seq was committed with a different fingerprint.
        Return None if seq has not been committed yet.
        """
        existing = self.completed.get(seq)
        if existing is None:
            return None
        if existing.canonical_fingerprint != canonical_fingerprint:
            raise NightWatchError(
                ErrorCode.PAYLOAD_MISMATCH,
                f"seq={seq} already committed with a different payload",
            )
        return existing

    def record(
        self,
        seq: int,
        canonical_fingerprint: str,
        status_code: int,
        body: dict[str, Any],
    ) -> StoredOutcome:
        """Commit an immutable deep copy of the outcome for seq."""
        outcome = StoredOutcome(
            seq=seq,
            canonical_fingerprint=canonical_fingerprint,
            status_code=status_code,
            body=copy.deepcopy(body),
        )
        self.completed[seq] = outcome
        return outcome
