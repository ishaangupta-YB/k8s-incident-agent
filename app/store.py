"""SQLite event store: append-only events, transactional snapshots, leases, locks, blobs.

Tables are SCOPE section 7. ``events`` is the source of truth (invariant 1); ``runs.snapshot``
is ``fold(all events)`` and is written in the same ``BEGIN IMMEDIATE`` transaction as the
event it reflects, so ``fold(events) == snapshot`` always holds (invariant 2).

Sync or async: the public API is **async**. Every method runs its SQLite work in
``asyncio.to_thread`` on the Store's single connection, serialised by a lock, so the event
loop never blocks on disk I/O. Separate Store instances (or processes) on one file are safe:
SQLite WAL plus ``busy_timeout=5000`` plus ``BEGIN IMMEDIATE`` make appends to one run
serial and seqs contiguous (E37). If the awaiting task is cancelled mid-call, the call still
runs to completion before the cancellation propagates, so a half-observed append cannot
land after the caller has moved on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TypeVar

from app.clock import to_iso, utc_now
from app.contracts.common import TERMINAL_STATUSES
from app.contracts.events import (
    PAYLOAD_MODELS,
    Event,
    EventType,
    Payload,
    RunCreatedPayload,
    RunState,
)
from app.fold import fold
from app.ids import new_blob_id

log = logging.getLogger(__name__)

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  phase TEXT NOT NULL,
  mode TEXT NOT NULL,
  agent_version TEXT NOT NULL,
  alert_fingerprint TEXT NOT NULL,
  snapshot TEXT NOT NULL,
  last_seq INTEGER NOT NULL,
  control TEXT NOT NULL DEFAULT '{}',
  lease_owner TEXT,
  lease_expires_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_runs_fingerprint ON runs(alert_fingerprint);
CREATE TABLE IF NOT EXISTS events (
  run_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  type TEXT NOT NULL,
  actor TEXT NOT NULL,
  payload TEXT NOT NULL,
  ts TEXT NOT NULL,
  idem_key TEXT,
  PRIMARY KEY (run_id, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_events_idem ON events(run_id, type, idem_key)
  WHERE idem_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS resource_locks (
  resource TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  acquired_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blobs (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  content TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

_TERMINAL = tuple(s.value for s in TERMINAL_STATUSES)
_NOT_TERMINAL_SQL = f"status NOT IN ({', '.join('?' for _ in _TERMINAL)})"


class DuplicateEvent(Exception):
    """The unique index ``ux_events_idem`` rejected the append (E3: the API answers 409)."""

    def __init__(self, run_id: str, type: str, idem_key: str | None) -> None:
        super().__init__(f"duplicate {type} for run {run_id} (idem_key={idem_key!r})")
        self.run_id = run_id
        self.type = type
        self.idem_key = idem_key


class RunNotFound(LookupError):
    pass


@dataclass(frozen=True)
class RunControl:
    """The ``runs.control`` column, derived from ``run.control_requested`` in the append
    transaction (never written on its own, so it cannot disagree with the event log)."""

    pause_requested: bool = False
    cancel_requested: bool = False


class Store:
    def __init__(self, path: str, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            path, isolation_level=None, check_same_thread=False, timeout=5.0
        )
        self._conn.execute("PRAGMA busy_timeout=5000")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._cache: dict[str, RunState] = {}
        self._listeners: list[Callable[[Event], None]] = []

    # -- listeners -------------------------------------------------------------------------

    def add_listener(self, fn: Callable[[Event], None]) -> None:
        """Call ``fn(event)`` on the event loop after each committed append (the SSE tail).
        Listeners must not block; an exception in one is logged and never fails the append."""
        self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[Event], None]) -> None:
        with contextlib.suppress(ValueError):
            self._listeners.remove(fn)

    def _notify(self, e: Event) -> Event:
        for fn in list(self._listeners):
            try:
                fn(e)
            except Exception:
                log.exception("store_listener_failed run_id=%s seq=%s", e.run_id, e.seq)
        return e

    # -- plumbing --------------------------------------------------------------------------

    async def _run(self, fn: Callable[..., T], *args: Any) -> T:
        def locked() -> T:
            with self._lock:
                return fn(*args)

        fut = asyncio.ensure_future(asyncio.to_thread(locked))
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            if not fut.done():
                await asyncio.wait([fut])
            raise

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def _now(self) -> str:
        return to_iso(self._clock())

    def _later(self, seconds: float) -> str:
        return to_iso(self._clock() + timedelta(seconds=seconds))

    async def close(self) -> None:
        await self._run(self._conn.close)

    async def pragma(self, name: str) -> Any:
        if not name.isidentifier():
            raise ValueError(name)
        return await self._run(lambda: self._conn.execute(f"PRAGMA {name}").fetchone()[0])

    # -- events and snapshots --------------------------------------------------------------

    @staticmethod
    def _payload(type_: EventType, payload: Payload | dict[str, Any]) -> Payload:
        model = PAYLOAD_MODELS[type_]
        if isinstance(payload, Payload):
            if type(payload) is not model:
                raise TypeError(f"{type_.value} needs {model.__name__}")
            return payload
        return model.model_validate(payload)

    def _insert_event(self, c: sqlite3.Connection, e: Event) -> None:
        try:
            c.execute(
                "INSERT INTO events (run_id, seq, type, actor, payload, ts, idem_key) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    e.run_id,
                    e.seq,
                    e.type.value,
                    e.actor,
                    e.payload.model_dump_json(),
                    e.ts,
                    e.idem_key,
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "idem_key" in str(exc):
                raise DuplicateEvent(e.run_id, e.type.value, e.idem_key) from exc
            raise

    def _update_run_row(self, c: sqlite3.Connection, s: RunState) -> None:
        control = json.dumps(
            {"pause_requested": s.pause_requested, "cancel_requested": s.cancel_requested}
        )
        c.execute(
            "UPDATE runs SET status=?, phase=?, mode=?, snapshot=?, last_seq=?, control=?, "
            "updated_at=? WHERE id=?",
            (
                s.status.value,
                s.phase.value,
                s.mode.value,
                s.model_dump_json(),
                s.seq,
                control,
                s.updated_at,
                s.run_id,
            ),
        )

    def _rows_to_events(self, rows: list[tuple[Any, ...]]) -> list[Event]:
        return [
            Event.model_validate(
                {
                    "run_id": r[0],
                    "seq": r[1],
                    "type": r[2],
                    "actor": r[3],
                    "payload": json.loads(r[4]),
                    "ts": r[5],
                    "idem_key": r[6],
                }
            )
            for r in rows
        ]

    def _events_after(self, run_id: str, seq: int) -> list[Event]:
        rows = self._conn.execute(
            "SELECT run_id, seq, type, actor, payload, ts, idem_key FROM events "
            "WHERE run_id=? AND seq>? ORDER BY seq",
            (run_id, seq),
        ).fetchall()
        return self._rows_to_events(rows)

    def _current_state(self, run_id: str) -> RunState:
        row = self._conn.execute(
            "SELECT last_seq, snapshot FROM runs WHERE id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise RunNotFound(run_id)
        cached = self._cache.get(run_id)
        state = cached if cached is not None and cached.seq == row[0] else None
        if state is None:
            state = RunState.model_validate_json(row[1])
        for e in self._events_after(run_id, state.seq):
            state = fold(state, e)
        self._cache[run_id] = state
        return state

    def _create_run(self, run_id: str, payload: Payload, actor: str) -> Event:
        e = Event(
            run_id=run_id,
            seq=1,
            type=EventType.RUN_CREATED,
            actor=actor,
            payload=payload,
            ts=self._now(),
        )
        s = fold(None, e)
        with self._tx() as c:
            try:
                c.execute(
                    "INSERT INTO runs (id, status, phase, mode, agent_version, "
                    "alert_fingerprint, snapshot, last_seq, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        s.status.value,
                        s.phase.value,
                        s.mode.value,
                        s.agent_version,
                        s.alert_fingerprint,
                        s.model_dump_json(),
                        1,
                        e.ts,
                        e.ts,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateEvent(run_id, e.type.value, None) from exc
            self._insert_event(c, e)
        self._cache[run_id] = s
        return e

    async def create_run(
        self, run_id: str, payload: RunCreatedPayload | dict[str, Any], actor: str = "system"
    ) -> Event:
        """Insert the ``runs`` row and append ``run.created`` in one transaction."""
        p = self._payload(EventType.RUN_CREATED, payload)
        return self._notify(await self._run(self._create_run, run_id, p, actor))

    def _append(
        self, run_id: str, type_: EventType, actor: str, payload: Payload, idem_key: str | None
    ) -> Event:
        try:
            with self._tx() as c:
                state = self._current_state(run_id)
                e = Event(
                    run_id=run_id,
                    seq=state.seq + 1,
                    type=type_,
                    actor=actor,
                    payload=payload,
                    ts=self._now(),
                    idem_key=idem_key,
                )
                new = fold(state, e)
                self._insert_event(c, e)
                self._update_run_row(c, new)
        except BaseException:
            self._cache.pop(run_id, None)
            raise
        self._cache[run_id] = new
        return e

    async def append(
        self,
        run_id: str,
        type: EventType | str,
        actor: str,
        payload: Payload | dict[str, Any],
        idem_key: str | None = None,
    ) -> Event:
        """Validate, assign ``seq = last_seq + 1``, append, and update the snapshot, all in
        one transaction. Raises ``DuplicateEvent`` on the idem-key unique index."""
        type_ = EventType(type)
        p = self._payload(type_, payload)
        return self._notify(await self._run(self._append, run_id, type_, actor, p, idem_key))

    async def load(self, run_id: str) -> RunState:
        """The snapshot plus a fold of any events newer than it (normally none)."""
        return await self._run(self._current_state, run_id)

    async def events_since(self, run_id: str, seq: int) -> list[Event]:
        return await self._run(self._events_after, run_id, seq)

    async def list_runs(self, limit: int = 100) -> list[RunState]:
        def go() -> list[RunState]:
            ids = self._conn.execute(
                "SELECT id FROM runs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._current_state(r[0]) for r in ids]

        return await self._run(go)

    async def active_run_for_fingerprint(self, fingerprint: str) -> str | None:
        def go() -> str | None:
            row = self._conn.execute(
                f"SELECT id FROM runs WHERE alert_fingerprint=? AND {_NOT_TERMINAL_SQL} "
                "ORDER BY created_at DESC LIMIT 1",
                (fingerprint, *_TERMINAL),
            ).fetchone()
            return row[0] if row else None

        return await self._run(go)

    async def last_finished_for_fingerprint(self, fingerprint: str) -> str | None:
        """Latest ``finished_at`` of a terminal run with this fingerprint (E7 cooldown)."""

        def go() -> str | None:
            row = self._conn.execute(
                "SELECT MAX(json_extract(snapshot, '$.finished_at')) FROM runs "
                "WHERE alert_fingerprint=? AND json_extract(snapshot, '$.terminal')",
                (fingerprint,),
            ).fetchone()
            return row[0] if row else None

        return await self._run(go)

    # -- control ---------------------------------------------------------------------------

    async def control(self, run_id: str) -> RunControl:
        def go() -> RunControl:
            row = self._conn.execute("SELECT control FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFound(run_id)
            data = json.loads(row[0] or "{}")
            return RunControl(
                pause_requested=bool(data.get("pause_requested")),
                cancel_requested=bool(data.get("cancel_requested")),
            )

        return await self._run(go)

    async def set_control(
        self, run_id: str, action: str, *, operator: str, reason: str | None = None
    ) -> Event:
        """Record a pause, resume or cancel request (audited as ``run.control_requested``)."""
        return await self.append(
            run_id,
            EventType.RUN_CONTROL_REQUESTED,
            f"operator:{operator}",
            {"action": action, "operator": operator, "reason": reason},
        )

    # -- leases ----------------------------------------------------------------------------

    async def acquire_lease(self, run_id: str, owner: str, ttl_s: float) -> bool:
        def go() -> bool:
            now = self._now()
            cur = self._conn.execute(
                "UPDATE runs SET lease_owner=?, lease_expires_at=? WHERE id=? AND "
                "(lease_owner IS NULL OR lease_owner=? OR lease_expires_at IS NULL "
                "OR lease_expires_at<=?)",
                (owner, self._later(ttl_s), run_id, owner, now),
            )
            return cur.rowcount == 1

        return await self._run(go)

    async def heartbeat(self, run_id: str, owner: str, ttl_s: float) -> bool:
        def go() -> bool:
            cur = self._conn.execute(
                "UPDATE runs SET lease_expires_at=? WHERE id=? AND lease_owner=?",
                (self._later(ttl_s), run_id, owner),
            )
            return cur.rowcount == 1

        return await self._run(go)

    async def release_lease(self, run_id: str, owner: str) -> None:
        def go() -> None:
            self._conn.execute(
                "UPDATE runs SET lease_owner=NULL, lease_expires_at=NULL "
                "WHERE id=? AND lease_owner=?",
                (run_id, owner),
            )

        await self._run(go)

    async def lease_info(self, run_id: str) -> tuple[str | None, str | None]:
        def go() -> tuple[str | None, str | None]:
            row = self._conn.execute(
                "SELECT lease_owner, lease_expires_at FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise RunNotFound(run_id)
            if row[1] is not None and row[1] <= self._now():
                return None, row[1]  # expired: nobody holds it
            return row[0], row[1]

        return await self._run(go)

    async def recoverable_runs(self) -> list[str]:
        """Non-terminal runs whose lease is free or expired (E38). The runtime decides from
        each run's state whether it needs a drive (a pending approval does not)."""

        def go() -> list[str]:
            rows = self._conn.execute(
                f"SELECT id FROM runs WHERE {_NOT_TERMINAL_SQL} AND (lease_owner IS NULL "
                "OR lease_expires_at IS NULL OR lease_expires_at<=?) ORDER BY created_at, id",
                (*_TERMINAL, self._now()),
            ).fetchall()
            return [r[0] for r in rows]

        return await self._run(go)

    # -- resource locks (E8) ---------------------------------------------------------------

    async def acquire_lock(self, resource: str, run_id: str) -> str | None:
        """Take ``resource`` for ``run_id``. Returns ``None`` on success (or if already ours),
        otherwise the id of the run that holds it. Never blocks or queues."""

        def go() -> str | None:
            with self._tx() as c:
                row = c.execute(
                    "SELECT run_id FROM resource_locks WHERE resource=?", (resource,)
                ).fetchone()
                if row is not None:
                    return None if row[0] == run_id else str(row[0])
                c.execute(
                    "INSERT INTO resource_locks (resource, run_id, acquired_at) VALUES (?, ?, ?)",
                    (resource, run_id, self._now()),
                )
                return None

        return await self._run(go)

    async def release_locks(self, run_id: str) -> None:
        await self._run(
            lambda: self._conn.execute("DELETE FROM resource_locks WHERE run_id=?", (run_id,))
        )

    async def lock_holder(self, resource: str) -> str | None:
        def go() -> str | None:
            row = self._conn.execute(
                "SELECT run_id FROM resource_locks WHERE resource=?", (resource,)
            ).fetchone()
            return row[0] if row else None

        return await self._run(go)

    # -- blobs (BlobStore protocol) --------------------------------------------------------

    async def put_blob(self, run_id: str, content: str) -> str:
        blob_id = new_blob_id()

        def go() -> None:
            self._conn.execute(
                "INSERT INTO blobs (id, run_id, content, created_at) VALUES (?, ?, ?, ?)",
                (blob_id, run_id, content, self._now()),
            )

        await self._run(go)
        return blob_id

    async def get_blob(self, run_id: str, blob_id: str) -> str | None:
        def go() -> str | None:
            row = self._conn.execute(
                "SELECT content FROM blobs WHERE id=? AND run_id=?", (blob_id, run_id)
            ).fetchone()
            return row[0] if row else None

        return await self._run(go)
