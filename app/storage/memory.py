"""Single-process in-memory implementation of SessionStore with strict per-session isolation."""

import asyncio

from app.domain.sequencer import ClockProtocol
from app.schemas.events import SessionConfigBlock
from app.storage.base import SessionState, SessionStore


class InMemorySessionStore(SessionStore):
    """
    In-memory session registry backed by per-session sequencers and locks.
    Different session_ids never contend after O(1) dictionary lookup.
    """

    def __init__(self) -> None:
        self._registry_lock = asyncio.Lock()
        self._sessions: dict[str, SessionState] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}

    async def get_session_lock(self, session_id: str) -> asyncio.Lock:
        async with self._registry_lock:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = asyncio.Lock()
                self._session_locks[session_id] = lock
            return lock

    async def get_session(self, session_id: str) -> SessionState | None:
        async with self._registry_lock:
            session = self._sessions.get(session_id)
            if session is None or not session.is_initialized:
                return None
            return session

    async def get_or_create_bootstrap_session(
        self,
        session_id: str,
        config: SessionConfigBlock,
        *,
        clock: ClockProtocol,
    ) -> SessionState:
        async with self._registry_lock:
            existing = self._sessions.get(session_id)
            if existing is not None:
                return existing
            bootstrap = SessionState.from_session_start(
                session_id=session_id,
                config=config,
                active_raw_ruleset=None,
                compiled_ruleset=None,
                clock=clock,
                initial_next_seq=1,
                is_initialized=False,
            )
            self._sessions[session_id] = bootstrap
            if session_id not in self._session_locks:
                self._session_locks[session_id] = asyncio.Lock()
            return bootstrap

    async def discard_uninitialized_session(
        self,
        session_id: str,
        session: SessionState,
    ) -> None:
        to_close: SessionState | None = None
        async with self._registry_lock:
            current = self._sessions.get(session_id)
            if (
                current is session
                and not current.is_initialized
                and not current.sequencer.buffered_seqs
                and 1 not in current.stored_outcomes
            ):
                self._sessions.pop(session_id, None)
                self._session_locks.pop(session_id, None)
                to_close = current
        if to_close is not None:
            await to_close.sequencer.aclose()

    async def save_session(self, session: SessionState) -> None:
        async with self._registry_lock:
            self._sessions[session.session_id] = session
            if session.session_id not in self._session_locks:
                self._session_locks[session.session_id] = asyncio.Lock()

    async def delete_session(self, session_id: str) -> None:
        removed: SessionState | None = None
        async with self._registry_lock:
            removed = self._sessions.pop(session_id, None)
            self._session_locks.pop(session_id, None)
        if removed is not None:
            await removed.sequencer.aclose()

    async def list_session_ids(self) -> list[str]:
        async with self._registry_lock:
            return [sid for sid, state in self._sessions.items() if state.is_initialized]

    async def clear(self) -> None:
        sessions_to_close: list[SessionState] = []
        async with self._registry_lock:
            sessions_to_close = list(self._sessions.values())
            self._sessions.clear()
            self._session_locks.clear()
        for session in sessions_to_close:
            await session.sequencer.aclose()
