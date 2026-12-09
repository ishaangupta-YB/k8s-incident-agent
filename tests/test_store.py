"""Store: SQLite WAL event log with transactional snapshots, leases, locks and blobs."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.contracts.common import RunStatus
from app.contracts.events import EventType
from app.contracts.tools import BlobStore
from app.fold import fold_all
from app.store import DuplicateEvent, RunNotFound, Store
from tests.fakes.clock import FakeClock, TickingClock
from tests.fakes.event_gen import created_payload

RUN = "run_S1"


@pytest.fixture
async def store(tmp_path: Path):  # type: ignore[no-untyped-def]
    s = Store(str(tmp_path / "agent.db"), clock=TickingClock())
    await s.create_run(RUN, created_payload())
    yield s
    await s.close()


def approval_requested(ap: str = "ap_1") -> dict:
    target = {"kind": "deployment", "namespace": "demo", "name": "api"}
    return {
        "approval_id": ap,
        "tool_call_id": "tc_x",
        "action": {"tool": "rollout_undo", "args": {"ns": "demo", "name": "api"}},
        "target": target,
        "tier": "mutate_reversible",
        "dry_run": {"diff": "d", "blast_radius": "1", "targets": [target]},
        "verify_criterion": {"kind": "pods_ready"},
        "rationale": "r",
        "expires_at": "2026-12-09T10:10:00.000Z",
    }


async def test_create_run_writes_run_created_and_snapshot(store: Store) -> None:
    events = await store.events_since(RUN, 0)
    assert [(e.seq, e.type) for e in events] == [(1, EventType.RUN_CREATED)]
    state = await store.load(RUN)
    assert (state.run_id, state.seq, state.status) == (RUN, 1, RunStatus.RUNNING)
    with pytest.raises(DuplicateEvent):
        await store.create_run(RUN, created_payload())
    with pytest.raises(RunNotFound):
        await store.load("run_missing")


async def test_append_assigns_contiguous_seqs_and_updates_snapshot(store: Store) -> None:
    for i in range(3):
        e = await store.append(
            RUN, "operator.message", "operator:bob", {"text": f"m{i}", "operator": "bob"}
        )
        assert e.seq == i + 2 and e.ts.endswith("Z")
    state = await store.load(RUN)
    assert state.seq == 4 and [q.text for q in state.queued_messages] == ["m0", "m1", "m2"]
    assert [e.seq for e in await store.events_since(RUN, 2)] == [3, 4]


async def test_append_validates_payload_and_writes_nothing_on_error(store: Store) -> None:
    with pytest.raises(ValidationError):
        await store.append(RUN, "operator.message", "operator:bob", {"text": ""})
    with pytest.raises(ValidationError):
        await store.append(RUN, "operator.message", "bob", {"text": "x", "operator": "bob"})
    assert len(await store.events_since(RUN, 0)) == 1


async def test_duplicate_approval_409(store: Store) -> None:
    """E3: a double-clicked approval is rejected by the unique index (API maps it to 409)."""
    await store.append(RUN, "approval.requested", "agent", approval_requested(), idem_key="ap_1")
    decided = {
        "approval_id": "ap_1",
        "tool_call_id": "tc_x",
        "decision": "approve",
        "operator": "alice",
    }
    await store.append(RUN, "approval.decided", "operator:alice", decided, idem_key="ap_1")
    before = await store.load(RUN)
    with pytest.raises(DuplicateEvent) as exc:
        await store.append(
            RUN,
            "approval.decided",
            "operator:bob",
            {**decided, "decision": "reject", "operator": "bob"},
            idem_key="ap_1",
        )
    assert exc.value.idem_key == "ap_1" and exc.value.type == "approval.decided"
    assert await store.load(RUN) == before
    assert len(await store.events_since(RUN, 0)) == 3


async def test_append_and_snapshot_share_one_transaction(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = await store.load(RUN)

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("crash between event insert and snapshot update")

    monkeypatch.setattr(store, "_update_run_row", boom)
    with pytest.raises(RuntimeError):
        await store.append(RUN, "operator.message", "operator:bob", {"text": "x", "operator": "b"})
    monkeypatch.undo()
    assert len(await store.events_since(RUN, 0)) == 1  # the event insert rolled back too
    assert await store.load(RUN) == before
    e = await store.append(RUN, "operator.message", "operator:bob", {"text": "y", "operator": "b"})
    assert e.seq == 2


async def test_load_folds_events_newer_than_the_snapshot(store: Store, tmp_path: Path) -> None:
    await store.append(RUN, "operator.message", "operator:bob", {"text": "a", "operator": "bob"})
    conn = sqlite3.connect(tmp_path / "agent.db")
    conn.execute(
        "INSERT INTO events (run_id, seq, type, actor, payload, ts) VALUES (?, 3, "
        '\'operator.message\', \'operator:bob\', \'{"text":"late","operator":"bob"}\', '
        "'2026-12-09T11:00:00.000Z')",
        (RUN,),
    )
    conn.commit()
    conn.close()
    fresh = Store(str(tmp_path / "agent.db"))
    state = await fresh.load(RUN)
    assert state.seq == 3 and state.queued_messages[-1].text == "late"
    assert state == fold_all(await fresh.events_since(RUN, 0))
    await fresh.close()


async def test_sqlite_runs_in_wal_mode_with_busy_timeout(store: Store) -> None:
    assert await store.pragma("journal_mode") == "wal"
    assert await store.pragma("busy_timeout") == 5000


async def test_concurrent_appends(tmp_path: Path) -> None:
    """E37: two connections writing the same run keep seqs contiguous and the snapshot exact."""
    path = str(tmp_path / "agent.db")
    a, b = Store(path), Store(path)
    await a.create_run(RUN, created_payload())

    async def writer(s: Store, name: str) -> None:
        for i in range(25):
            await s.append(
                RUN,
                "operator.message",
                f"operator:{name}",
                {"text": f"{name}{i}", "operator": name},
            )

    await asyncio.gather(writer(a, "a1"), writer(b, "b1"), writer(a, "a2"), writer(b, "b2"))
    events = await a.events_since(RUN, 0)
    assert [e.seq for e in events] == list(range(1, 102))
    assert await Store(path).load(RUN) == fold_all(events) == await b.load(RUN)
    await a.close()
    await b.close()


async def test_leases_acquire_heartbeat_release_and_expire(tmp_path: Path) -> None:
    clock = FakeClock()
    s = Store(str(tmp_path / "agent.db"), clock=clock)
    await s.create_run(RUN, created_payload())
    assert await s.acquire_lease(RUN, "w1", ttl_s=30)
    assert await s.acquire_lease(RUN, "w1", ttl_s=30)  # re-entrant for the owner
    assert not await s.acquire_lease(RUN, "w2", ttl_s=30)
    clock.advance(20)
    assert await s.heartbeat(RUN, "w1", ttl_s=30)
    assert not await s.heartbeat(RUN, "w2", ttl_s=30)
    clock.advance(20)
    assert not await s.acquire_lease(RUN, "w2", ttl_s=30)  # heartbeat extended it
    assert await s.recoverable_runs() == []
    clock.advance(31)
    assert await s.recoverable_runs() == [RUN]
    assert await s.acquire_lease(RUN, "w2", ttl_s=30)  # expired: taken over
    assert not await s.heartbeat(RUN, "w1", ttl_s=30)
    await s.release_lease(RUN, "w1")  # not the owner: no effect
    assert (await s.lease_info(RUN))[0] == "w2"
    await s.release_lease(RUN, "w2")
    assert (await s.lease_info(RUN))[0] is None
    assert await s.recoverable_runs() == [RUN]
    await s.close()


async def test_resource_locks(store: Store) -> None:
    await store.create_run("run_S2", created_payload())
    key = "deployment:demo/api"
    assert await store.acquire_lock(key, RUN) is None
    assert await store.acquire_lock(key, RUN) is None  # already ours
    assert await store.acquire_lock(key, "run_S2") == RUN
    await store.release_locks(RUN)
    assert await store.acquire_lock(key, "run_S2") is None
    assert await store.lock_holder(key) == "run_S2"


async def test_blobs_are_run_scoped(store: Store) -> None:
    assert isinstance(store, BlobStore)
    blob_id = await store.put_blob(RUN, "line\n" * 500)
    assert blob_id.startswith("blob_") and len(blob_id) == 31
    assert await store.get_blob(RUN, blob_id) == "line\n" * 500
    assert await store.get_blob("run_other", blob_id) is None
    assert await store.get_blob(RUN, "blob_missing") is None


async def test_control_is_derived_from_control_events(store: Store) -> None:
    ctl = await store.control(RUN)
    assert (ctl.pause_requested, ctl.cancel_requested) == (False, False)
    await store.set_control(RUN, "pause", operator="alice", reason="lunch")
    assert (await store.control(RUN)).pause_requested
    await store.set_control(RUN, "resume", operator="alice")
    assert not (await store.control(RUN)).pause_requested
    await store.set_control(RUN, "cancel", operator="alice")
    assert (await store.control(RUN)).cancel_requested
    types = [e.type for e in await store.events_since(RUN, 0)]
    assert types.count(EventType.RUN_CONTROL_REQUESTED) == 3


async def test_list_runs_and_fingerprint_lookup(store: Store) -> None:
    assert [s.run_id for s in await store.list_runs()] == [RUN]
    assert await store.active_run_for_fingerprint("fp_test") == RUN
    await store.append(RUN, "run.finished", "agent", {"outcome": "inconclusive"})
    assert await store.active_run_for_fingerprint("fp_test") is None
    assert await store.recoverable_runs() == []  # terminal runs are never re-driven


async def test_last_finished_for_fingerprint(store: Store) -> None:
    """E7 cooldown: the latest ``finished_at`` among terminal runs of a fingerprint."""
    assert await store.last_finished_for_fingerprint("fp_test") is None  # still active
    fin = await store.append(RUN, "run.finished", "agent", {"outcome": "inconclusive"})
    assert await store.last_finished_for_fingerprint("fp_test") == fin.ts
    assert await store.last_finished_for_fingerprint("fp_other") is None


async def test_listeners_see_every_committed_event_in_order(store: Store) -> None:
    """P2: the SSE tail is fed by the store's append listeners, after commit only."""
    seen: list[tuple[str, int, str]] = []
    store.add_listener(lambda e: seen.append((e.run_id, e.seq, e.type.value)))
    await store.create_run("run_L", created_payload())
    await store.set_control("run_L", "pause", operator="alice")
    with pytest.raises(ValidationError):
        await store.append("run_L", EventType.RUN_STATUS_CHANGED, "system", {"bogus": 1})
    assert seen == [
        ("run_L", 1, "run.created"),
        ("run_L", 2, "run.control_requested"),
    ]


async def test_a_failing_listener_does_not_break_appends(store: Store) -> None:
    def boom(_e: object) -> None:
        raise RuntimeError("listener bug")

    store.add_listener(boom)
    await store.create_run("run_M", created_payload())
    assert (await store.load("run_M")).seq == 1
