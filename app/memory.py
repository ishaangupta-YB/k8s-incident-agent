"""Long-term episodic memory (SCOPE §12 "Memory", E35, ADR-026). Extra, P4 lane H.

- **Propose.** When a run ends with a root cause, ``propose`` appends ``memory.proposed`` with
  a redacted, code-built episode: alert, target, root cause, the actions and their verify
  results, the outcome. Nothing is stored in ``memories`` yet.
- **Promote.** Only an operator (``POST /api/runs/{id}/memory/promote``) or a verified
  resolution promotes a proposal (E35). A verified resolution is outcome ``resolved`` with a
  passing verify after the last mutation and no ``injection.flagged`` in the run; any flag
  leaves the decision to the operator, so a planted log line cannot persist on its own.
  Promotion writes the row (id derived from the proposal, ``INSERT OR IGNORE``), then appends
  ``memory.promoted`` with the proposal id as idem key: a crash between the two, or a double
  click, can neither duplicate the row nor the event.
- **Recall.** At run start, before the first step, ``recall`` searches FTS5 over the alert
  signature (alert name, target, summary), filtered by scope (``namespace/target``), skipping
  expired rows (``last_validated_at + ttl_days``). The top 3 become ``memory.recalled``; the
  context builder shows them to the planner as data with provenance and age.
- **Staleness.** A memory remembers the target's image when it was validated. If the image
  is different now, the memory is recalled with ``stale=true``, and the planner is told so.

The table lives in the run database file (WAL), with its own connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.agent.deps import Run
from app.agent.loop import can_resolve
from app.agent.quarantine import INSTRUCTION_LIKE
from app.clock import parse_iso, to_iso, utc_now
from app.contracts.common import TargetRef
from app.contracts.events import EventType, MemoryRef, RunState
from app.redact import redact
from app.store import DuplicateEvent

log = logging.getLogger(__name__)

TTL_DAYS = {"episodic_incident": 90, "procedural_runbook": 90, "semantic_fact": 30}
RECALL_LIMIT = 3
MAX_CONTENT_CHARS = 1200

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  scope TEXT NOT NULL,
  content TEXT NOT NULL,
  signature TEXT NOT NULL,
  source_run_id TEXT,
  proposal_id TEXT,
  image TEXT,
  created_at TEXT NOT NULL,
  last_validated_at TEXT NOT NULL,
  ttl_days INTEGER NOT NULL,
  promoted_by TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(id UNINDEXED, signature, content);
CREATE TABLE IF NOT EXISTS memory_proposal_images (
  proposal_id TEXT PRIMARY KEY,
  image TEXT
);
"""

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")


class PromotionError(Exception):
    """The proposal cannot be promoted (unknown, or already promoted). The API answers 409
    or 404 from ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class MemoryRow:
    id: str
    kind: str
    scope: str
    content: str
    signature: str
    source_run_id: str | None
    proposal_id: str | None
    image: str | None
    created_at: str
    last_validated_at: str
    ttl_days: int
    promoted_by: str

    def expired(self, now: datetime) -> bool:
        return parse_iso(self.last_validated_at) + timedelta(days=self.ttl_days) < now

    def age_days(self, now: datetime) -> float:
        return max(0.0, (now - parse_iso(self.created_at)).total_seconds() / 86400)


def scope_of(state: RunState) -> str:
    a = state.alert
    return f"{a.namespace}/{a.target.name}" if a.target else a.namespace


def signature_of(state: RunState) -> str:
    a = state.alert
    target = a.target.key if a.target else a.namespace
    return f"{a.name} {target} {a.summary}"


def clean(text: str) -> str:
    """Redact secrets, emails and IPs, drop instruction-shaped lines, cap the length."""
    lines = [ln for ln in redact(text).split("\n") if not INSTRUCTION_LIKE.search(ln)]
    out = "\n".join(lines).strip()
    return out[:MAX_CONTENT_CHARS]


def episode(state: RunState, outcome: str, root_cause: str | None) -> str:
    a = state.alert
    target = a.target.key if a.target else a.namespace
    parts = [f"{a.name} on {target}: {root_cause or 'root cause unknown'}."]
    for m in state.mutations:
        verdict = {True: "verify passed", False: "verify failed", None: "not verified"}
        args = ", ".join(f"{k}={v}" for k, v in sorted(m.args.items()) if k not in ("ns",))
        parts.append(f"Action {m.tool}({args}): {m.status}, {verdict[m.verify_passed]}.")
    if not state.mutations:
        parts.append("No mutation was applied.")
    parts.append(f"Outcome {outcome}.")
    return clean(" ".join(parts))


def verified_resolution(state: RunState, outcome: str) -> bool:
    return outcome == "resolved" and can_resolve(state) and not state.injection_flags


def _fts_query(text: str) -> str:
    words = sorted({w.lower() for w in _WORD.findall(text)})
    return " OR ".join(f'"{w}"' for w in words)


class MemoryStore:
    def __init__(self, path: str, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA busy_timeout=5000")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    async def _run(self, fn: Callable[[], Any]) -> Any:
        return await asyncio.to_thread(fn)

    async def close(self) -> None:
        self._conn.close()

    # -- rows ------------------------------------------------------------------------------

    @staticmethod
    def _row(r: tuple[Any, ...]) -> MemoryRow:
        return MemoryRow(*r)

    _COLS = (
        "id, kind, scope, content, signature, source_run_id, proposal_id, image, created_at, "
        "last_validated_at, ttl_days, promoted_by"
    )

    async def insert(self, row: MemoryRow) -> bool:
        """``INSERT OR IGNORE``: False when the id already exists."""

        def go() -> bool:
            with self._tx() as c:
                cur = c.execute(
                    f"INSERT OR IGNORE INTO memories ({self._COLS}) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row.id, row.kind, row.scope, row.content, row.signature, row.source_run_id,
                     row.proposal_id, row.image, row.created_at, row.last_validated_at,
                     row.ttl_days, row.promoted_by),
                )  # fmt: skip
                if cur.rowcount == 0:
                    return False
                c.execute(
                    "INSERT INTO memories_fts (id, signature, content) VALUES (?,?,?)",
                    (row.id, row.signature, row.content),
                )
                return True

        return bool(await self._run(go))

    async def note_image(self, proposal_id: str, image: str | None) -> None:
        """The target's image when the proposal was made (the run's end), so a later
        promotion stores that image, not whatever a later rollout put there."""

        def go() -> None:
            with self._tx() as c:
                c.execute(
                    "INSERT OR IGNORE INTO memory_proposal_images (proposal_id, image) "
                    "VALUES (?, ?)",
                    (proposal_id, image),
                )

        await self._run(go)

    async def proposal_image(self, proposal_id: str) -> tuple[bool, str | None]:
        """(found, image) for a proposal noted by :meth:`note_image`."""

        def go() -> tuple[bool, str | None]:
            with self._lock:
                r = self._conn.execute(
                    "SELECT image FROM memory_proposal_images WHERE proposal_id=?",
                    (proposal_id,),
                ).fetchone()
            return (True, r[0]) if r else (False, None)

        return await self._run(go)  # type: ignore[no-any-return]

    async def get(self, memory_id: str) -> MemoryRow | None:
        def go() -> MemoryRow | None:
            with self._lock:
                r = self._conn.execute(
                    f"SELECT {self._COLS} FROM memories WHERE id=?", (memory_id,)
                ).fetchone()
            return self._row(r) if r else None

        return await self._run(go)  # type: ignore[no-any-return]

    async def list(self, limit: int = 200) -> list[MemoryRow]:
        def go() -> list[MemoryRow]:
            with self._lock:
                rows = self._conn.execute(
                    f"SELECT {self._COLS} FROM memories ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row(r) for r in rows]

        return await self._run(go)  # type: ignore[no-any-return]

    async def search(self, scope: str, text: str, limit: int = RECALL_LIMIT) -> list[MemoryRow]:
        """FTS5 match on the signature and content, filtered by scope, best first, expired
        rows skipped."""
        query = _fts_query(text)
        if not query:
            return []
        now = self.clock()

        def go() -> list[MemoryRow]:
            with self._lock:
                rows = self._conn.execute(
                    f"SELECT {', '.join('m.' + c.strip() for c in self._COLS.split(','))} "
                    "FROM memories_fts f JOIN memories m ON m.id = f.id "
                    "WHERE memories_fts MATCH ? AND m.scope = ? ORDER BY bm25(memories_fts) "
                    "LIMIT 50",
                    (query, scope),
                ).fetchall()
            return [self._row(r) for r in rows]

        rows: list[MemoryRow] = await self._run(go)
        return [r for r in rows if not r.expired(now)][:limit]


class Memory:
    """The agent-facing side: recall at run start, propose at run end, promote."""

    def __init__(self, store: MemoryStore, backend: Any = None) -> None:
        self.store = store
        self.backend = backend

    async def _image(self, target: TargetRef | None) -> str | None:
        if target is None or self.backend is None:
            return None
        try:
            snap = await self.backend.snapshot_target(target)
        except Exception as exc:  # staleness is advisory: never fail a run for it
            log.warning("memory_snapshot_failed target=%s error=%s", target.key, exc)
            return None
        return snap.image if snap.exists else None

    async def stale(self, row: MemoryRow, images: dict[str, str | None] | None = None) -> bool:
        """Whether the target's image changed since the row was validated. Pass ``images``
        (scope -> image) to snapshot each target once across many rows."""
        ns, _, name = row.scope.partition("/")
        if not name or row.image is None:
            return False
        if images is not None and row.scope in images:
            image = images[row.scope]
        else:
            image = await self._image(TargetRef(namespace=ns, name=name))
            if images is not None:
                images[row.scope] = image
        return image is not None and image != row.image

    async def recall(self, run: Run) -> None:
        st = run.state
        if st.steps or st.recalled_memories:
            return
        rows = await self.store.search(scope_of(st), signature_of(st))
        if not rows:
            return
        now = self.store.clock()
        refs = [
            MemoryRef(
                id=r.id, kind=r.kind, scope=r.scope, content=r.content,  # type: ignore[arg-type]
                source_run_id=r.source_run_id, age_days=round(r.age_days(now), 2),
                stale=await self.stale(r),
            )
            for r in rows
        ]  # fmt: skip
        await run.emit(EventType.MEMORY_RECALLED, {"memories": refs}, actor="system")

    async def propose(self, run: Run, outcome: str, root_cause: str | None) -> str | None:
        """Append ``memory.proposed`` for a run that found a root cause; promote it at once
        when the resolution is verified. Returns the proposal id."""
        st = run.state
        if root_cause is None or st.memory_proposals:
            return None
        proposal_id = f"mp_{st.run_id}"
        await self.store.note_image(proposal_id, await self._image(st.alert.target))
        await run.emit(
            EventType.MEMORY_PROPOSED,
            {
                "proposal_id": proposal_id,
                "kind": "episodic_incident",
                "scope": scope_of(st),
                "content": episode(st, outcome, root_cause),
                "ttl_days": TTL_DAYS["episodic_incident"],
            },
            idem_key=proposal_id,
        )
        if verified_resolution(run.state, outcome):
            await self.promote(run, proposal_id, "verified_resolution")
        return proposal_id

    async def promote(self, run: Run, proposal_id: str, promoted_by: str) -> str:
        st = run.state
        p = next((m for m in st.memory_proposals if m.proposal_id == proposal_id), None)
        if p is None:
            raise PromotionError("not_found", f"no memory proposal {proposal_id!r} in this run")
        if p.promoted_memory_id is not None:
            raise PromotionError("conflict", f"proposal {proposal_id} is already promoted")
        now = to_iso(self.store.clock())
        memory_id = "mem_" + proposal_id.removeprefix("mp_")
        noted, image = await self.store.proposal_image(proposal_id)
        if not noted:  # proposed before images were noted
            image = await self._image(st.alert.target)
        await self.store.insert(
            MemoryRow(
                id=memory_id, kind=p.kind, scope=p.scope, content=p.content,
                signature=signature_of(st), source_run_id=st.run_id, proposal_id=proposal_id,
                image=image, created_at=now,
                last_validated_at=now, ttl_days=p.ttl_days, promoted_by=promoted_by,
            )
        )  # fmt: skip
        actor = promoted_by if promoted_by.startswith("operator:") else "system"
        try:
            await run.emit(
                EventType.MEMORY_PROMOTED,
                {"proposal_id": proposal_id, "memory_id": memory_id, "promoted_by": promoted_by},
                actor=actor,
                idem_key=proposal_id,
            )
        except DuplicateEvent as exc:
            raise PromotionError("conflict", f"proposal {proposal_id} is already promoted") from exc
        return memory_id
