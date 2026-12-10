"""Per-session event sequencer, out-of-order buffer, gap deadlines, and in-flight coalescing."""

import asyncio
import copy
from dataclasses import dataclass, field
import inspect
import time
from typing import Any, Awaitable, Callable, Protocol

from app.domain.constants import ErrorCode
from app.domain.errors import NightWatchError
from app.domain.idempotency import IdempotencyStore
from app.schemas.events import AnyEvent

DEFAULT_GAP_TIMEOUT_MS: int = 1500

EventProcessor = Callable[[AnyEvent], tuple[int, dict[str, Any]] | Awaitable[tuple[int, dict[str, Any]]]]


class ClockProtocol(Protocol):
    """Injectable monotonic clock and async deadline waiter for deterministic timeout control."""

    def now(self) -> float:
        """Return current monotonic timestamp in seconds."""

    async def wait_for_wakeup_or_deadline(
        self,
        wake_event: asyncio.Event,
        deadline: float,
    ) -> None:
        """Block until wake_event is set or clock.now() reaches deadline."""


class RealMonotonicClock:
    """Production clock backed by time.monotonic() and asyncio.wait_for()."""

    def now(self) -> float:
        return time.monotonic()

    async def wait_for_wakeup_or_deadline(
        self,
        wake_event: asyncio.Event,
        deadline: float,
    ) -> None:
        if wake_event.is_set():
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return
        try:
            await asyncio.wait_for(wake_event.wait(), timeout=remaining)
        except TimeoutError:
            return


@dataclass
class _ManualClockWaiter:
    deadline: float
    event: asyncio.Event


class ManualMonotonicClock:
    """
    Deterministic controlled monotonic clock for automated testing.
    Stores elapsed time in integer nanoseconds internally so decimal test steps
    (e.g., 1.5 + 0.59 + 0.01 == 2.1) never suffer IEEE-754 float drift.
    """

    def __init__(self, initial: float = 0.0) -> None:
        self._now_ns: int = round(initial * 1_000_000_000)
        self._waiters: list[_ManualClockWaiter] = []

    def now(self) -> float:
        return self._now_ns / 1_000_000_000

    def advance(self, delta_seconds: float) -> float:
        if delta_seconds < 0:
            raise ValueError("Monotonic clock cannot move backwards")
        self._now_ns += round(delta_seconds * 1_000_000_000)
        self._trigger_expired_waiters()
        return self.now()

    def set_time(self, new_time: float) -> float:
        target_ns = round(new_time * 1_000_000_000)
        if target_ns < self._now_ns:
            raise ValueError("Monotonic clock cannot move backwards")
        self._now_ns = target_ns
        self._trigger_expired_waiters()
        return self.now()

    def _trigger_expired_waiters(self) -> None:
        current = self.now()
        still_pending: list[_ManualClockWaiter] = []
        for waiter in self._waiters:
            if current >= waiter.deadline:
                waiter.event.set()
            else:
                still_pending.append(waiter)
        self._waiters = still_pending

    async def wait_for_wakeup_or_deadline(
        self,
        wake_event: asyncio.Event,
        deadline: float,
    ) -> None:
        if wake_event.is_set() or self.now() >= deadline:
            return
        timer_event = asyncio.Event()
        waiter = _ManualClockWaiter(deadline=deadline, event=timer_event)
        self._waiters.append(waiter)

        wake_task = asyncio.create_task(wake_event.wait())
        timer_task = asyncio.create_task(timer_event.wait())
        try:
            await asyncio.wait(
                {wake_task, timer_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (wake_task, timer_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(wake_task, timer_task, return_exceptions=True)
            if waiter in self._waiters:
                self._waiters.remove(waiter)


@dataclass
class _InFlightEntry:
    """Represents a buffered or actively executing sequence number in a session."""

    seq: int
    canonical_fingerprint: str
    event: AnyEvent
    processor: EventProcessor
    future: asyncio.Future[tuple[int, dict[str, Any]]]
    executing: bool = False
    waiters: int = 1


@dataclass
class SessionSequencer:
    """
    Coordinates per-session event ordering, out-of-order buffering, per-slot gap deadlines,
    idempotent replay, and in-flight duplicate coalescing.

    Concurrency guarantees:
    - Independent per session: never acquires a global lock.
    - At most one event executes at a time per session, strictly in ascending seq order.
    - Identical concurrent requests for the same seq coalesce onto one execution and Future.
    - Conflicting requests for an already-committed or in-flight seq raise 409 PAYLOAD_MISMATCH.
    - Sequences below next_expected_seq that were skipped after gap expiration raise 409 STALE_SEQ.
    """

    session_id: str
    gap_timeout_ms: int = DEFAULT_GAP_TIMEOUT_MS
    clock: ClockProtocol = field(default_factory=RealMonotonicClock)
    next_expected_seq: int = 1
    idempotency: IdempotencyStore = field(default_factory=IdempotencyStore)

    _in_flight: dict[int, _InFlightEntry] = field(default_factory=dict, init=False, repr=False)
    _missing_deadlines: dict[int, float] = field(default_factory=dict, init=False, repr=False)
    _state_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _wake_event: asyncio.Event = field(default_factory=asyncio.Event, init=False, repr=False)
    _drain_task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    @property
    def buffered_seqs(self) -> list[int]:
        """Return sorted sequence numbers currently buffered/in-flight (diagnostic/testing helper)."""
        return sorted(self._in_flight.keys())

    @property
    def missing_deadlines(self) -> dict[int, float]:
        """Return a snapshot of active per-slot monotonic gap deadlines."""
        return dict(self._missing_deadlines)

    async def submit(
        self,
        event: AnyEvent,
        processor: EventProcessor,
    ) -> tuple[int, dict[str, Any]]:
        """
        Submit a validated event for ordered execution within this session.
        Returns (http_status_code, response_body_copy) or raises NightWatchError (409 / etc.).
        """
        seq = event.seq
        fingerprint = event.canonical_fingerprint()

        async with self._state_lock:
            if self._closed:
                raise RuntimeError(f"Sequencer for session '{self.session_id}' is closed")

            # 1. Check already-committed outcomes (replays 200 or 422, or raises 409 PAYLOAD_MISMATCH)
            committed = self.idempotency.match_or_raise_conflict(seq, fingerprint)
            if committed is not None:
                return committed.clone_response()

            # 2. Check currently buffered or actively executing requests for this seq
            existing_in_flight = self._in_flight.get(seq)
            if existing_in_flight is not None:
                if existing_in_flight.canonical_fingerprint != fingerprint:
                    raise NightWatchError(
                        ErrorCode.PAYLOAD_MISMATCH,
                        f"seq={seq} is already in flight with a different payload",
                    )
                existing_in_flight.waiters += 1
                entry = existing_in_flight
            else:
                # 3. Reject stale sequence numbers whose slot was already skipped
                if seq < self.next_expected_seq:
                    raise NightWatchError(
                        ErrorCode.STALE_SEQ,
                        f"Night already moved past seq={seq} (next_expected_seq={self.next_expected_seq})",
                    )

                # 4. Register new sequence (in-order or out-of-order)
                now = self.clock.now()
                timeout_sec = self.gap_timeout_ms / 1000.0

                # Clear deadline for seq itself if it was previously marked missing
                self._missing_deadlines.pop(seq, None)

                # Start independent deadlines for any newly observed missing slots below seq
                for missing_seq in range(self.next_expected_seq, seq):
                    if (
                        missing_seq not in self.idempotency.completed
                        and missing_seq not in self._in_flight
                        and missing_seq not in self._missing_deadlines
                    ):
                        self._missing_deadlines[missing_seq] = round(now + timeout_sec, 9)

                loop = asyncio.get_running_loop()
                entry = _InFlightEntry(
                    seq=seq,
                    canonical_fingerprint=fingerprint,
                    event=event,
                    processor=processor,
                    future=loop.create_future(),
                    executing=False,
                    waiters=1,
                )
                self._in_flight[seq] = entry
                self._ensure_drain_task_locked()
                self._wake_event.set()

        # Await the single shared Future outside _state_lock; shield so one follower's
        # cancellation does not abort sibling duplicate waiters or active execution.
        cancelled = False
        try:
            status_code, body = await asyncio.shield(entry.future)
            return status_code, copy.deepcopy(body)
        except asyncio.CancelledError:
            cancelled = True
            await self._handle_waiter_cancelled(entry)
            raise
        finally:
            if not cancelled:
                async with self._state_lock:
                    if entry.waiters > 0:
                        entry.waiters -= 1

    async def _handle_waiter_cancelled(self, entry: _InFlightEntry) -> None:
        async with self._state_lock:
            if entry.waiters > 0:
                entry.waiters -= 1
            if entry.waiters <= 0:
                if entry.future.done() and not entry.future.cancelled():
                    # Mark any already-set exception as retrieved if the last waiter cancelled
                    _ = entry.future.exception()
                elif not entry.executing and not entry.future.done():
                    self._in_flight.pop(entry.seq, None)
                    entry.future.cancel()
                    self._prune_orphan_deadlines_locked()
                    self._wake_event.set()

    def _prune_orphan_deadlines_locked(self) -> None:
        """Remove gap deadlines that no longer have any buffered higher-seq event waiting behind them."""
        if not self._in_flight:
            self._missing_deadlines.clear()
            return
        highest_waiting = max(self._in_flight.keys())
        for slot in [s for s in self._missing_deadlines if s >= highest_waiting]:
            self._missing_deadlines.pop(slot, None)

    def _ensure_drain_task_locked(self) -> None:
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = asyncio.create_task(self._drain_loop())

    async def _drain_loop(self) -> None:
        while True:
            entry_to_run: _InFlightEntry | None = None
            next_deadline: float | None = None

            async with self._state_lock:
                if self._closed:
                    self._drain_task = None
                    return

                now = self.clock.now()

                # 1. Advance past any already-committed slots
                while self.next_expected_seq in self.idempotency.completed:
                    self._missing_deadlines.pop(self.next_expected_seq, None)
                    self.next_expected_seq += 1

                # 2. Expire all contiguous missing head slots whose gap deadlines have elapsed
                while (
                    self._in_flight
                    and self.next_expected_seq not in self._in_flight
                    and self.next_expected_seq not in self.idempotency.completed
                ):
                    deadline = self._missing_deadlines.get(self.next_expected_seq)
                    if deadline is not None and now >= deadline:
                        self._missing_deadlines.pop(self.next_expected_seq, None)
                        self.next_expected_seq += 1
                        # Also skip any committed slots immediately following an expired gap
                        while self.next_expected_seq in self.idempotency.completed:
                            self._missing_deadlines.pop(self.next_expected_seq, None)
                            self.next_expected_seq += 1
                    else:
                        if deadline is None:
                            deadline = now + (self.gap_timeout_ms / 1000.0)
                            self._missing_deadlines[self.next_expected_seq] = deadline
                        next_deadline = deadline
                        break

                # 3. Check if next_expected_seq is buffered and ready to execute
                ready = self._in_flight.get(self.next_expected_seq)
                if ready is not None:
                    ready.executing = True
                    self._missing_deadlines.pop(ready.seq, None)
                    entry_to_run = ready
                elif not self._in_flight:
                    self._missing_deadlines.clear()
                    self._drain_task = None
                    return
                else:
                    self._wake_event.clear()

            if entry_to_run is not None:
                await self._execute_entry(entry_to_run)
            else:
                assert next_deadline is not None
                await self.clock.wait_for_wakeup_or_deadline(self._wake_event, next_deadline)

    async def _execute_entry(self, entry: _InFlightEntry) -> None:
        try:
            raw_result = entry.processor(entry.event)
            if inspect.isawaitable(raw_result):
                status_code, body = await raw_result
            else:
                status_code, body = raw_result
        except NightWatchError as exc:
            if exc.error_code == ErrorCode.COMPILATION_FAILED:
                # Rule Language §1.8: 422 COMPILATION_FAILED consumes seq and replays on duplicate.
                await self._commit_entry(entry, exc.status_code, exc.to_body())
                return
            await self._fail_entry(entry, exc)
            return
        except BaseException as exc:
            await self._fail_entry(entry, exc)
            return

        await self._commit_entry(entry, status_code, body)

    async def _commit_entry(
        self,
        entry: _InFlightEntry,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        async with self._state_lock:
            outcome = self.idempotency.record(
                seq=entry.seq,
                canonical_fingerprint=entry.canonical_fingerprint,
                status_code=status_code,
                body=body,
            )
            self._in_flight.pop(entry.seq, None)
            self._missing_deadlines.pop(entry.seq, None)
            if entry.seq >= self.next_expected_seq:
                self.next_expected_seq = entry.seq + 1
            if not entry.future.done():
                entry.future.set_result((outcome.status_code, outcome.body))
            self._prune_orphan_deadlines_locked()

    async def _fail_entry(self, entry: _InFlightEntry, exc: BaseException) -> None:
        async with self._state_lock:
            self._in_flight.pop(entry.seq, None)
            if self._in_flight and entry.seq == self.next_expected_seq:
                # Start a gap deadline for this failed head slot so buffered followers never deadlock
                self._missing_deadlines.setdefault(
                    entry.seq,
                    self.clock.now() + (self.gap_timeout_ms / 1000.0),
                )
            else:
                self._prune_orphan_deadlines_locked()

            if not entry.future.done():
                if isinstance(exc, asyncio.CancelledError):
                    entry.future.cancel()
                else:
                    entry.future.set_exception(exc)
                    if entry.waiters <= 0:
                        # Prevent "Future exception was never retrieved" when all waiters cancelled
                        _ = entry.future.exception()
            self._wake_event.set()

    async def aclose(self) -> None:
        """Cancel any active drain task and pending futures when a session is deleted/cleared."""
        task_to_await: asyncio.Task[None] | None = None
        async with self._state_lock:
            self._closed = True
            for entry in self._in_flight.values():
                if not entry.future.done():
                    entry.future.cancel()
            self._in_flight.clear()
            self._missing_deadlines.clear()
            self._wake_event.set()
            task_to_await = self._drain_task
            self._drain_task = None

        if task_to_await is not None and not task_to_await.done():
            task_to_await.cancel()
            await asyncio.gather(task_to_await, return_exceptions=True)
