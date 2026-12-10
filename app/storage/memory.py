"""Single-process in-memory implementation of SessionStore with strict per-session isolation."""

import asyncio

from app.storage.base import SessionState, SessionStore


class InMemorySessionStore(SessionStore):
    """
    In-memory session registry backed by per-session asyncio locks.
    Different session_ids never contend after lock lookup.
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
            return self._sessions.get(session_id)

    async def save_session(self, session: SessionState) -> None:
        async with self._registry_lock:
            self._sessions[session.session_id] = session
            if session.session_id not in self._session_locks:
                self._session_locks[session.session_id] = asyncio.Lock()

    async def delete_session(self, session_id: str) -> None:
        async with self._registry_lock:
            self._sessions.pop(session_id, None)
            self._session_locks.pop(session_id, None)

    async def list_session_ids(self) -> list[str]:
        async with self._registry_lock:
            return list(self._sessions.keys())

    async def clear(self) -> None:
        async with self._registry_lock:
            self._sessions.clear()
            self._session_locks.clear()
