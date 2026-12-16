"""The event log's own behaviour on both stores: appending, sealing, restarting, and reading an older run.

`test_eventlog.py` proves the log on a directory, which is where it was written. The per-batch layout is the first
change to the log's physical shape, so the properties that shape depends on are pinned here on a bucket as well:
one object per append, sealing that keeps the segment boundary, a restart that resumes where the crash left off, and a
run written before the change that stays readable.
"""

import uuid
from compression import zstd

import pytest

from conftest import MakeStore
from runlog.eventlog import EventLogReader, EventLogWriter, LogCorrupt, load_index
from runlog.store import ObjectStore


def items(n: int, start: int = 0):  # type: ignore[no-untyped-def]
    return [("obs", start + i, {"i": start + i}) for i in range(n)]


def clock() -> str:  # type: ignore[no-untyped-def]
    counter = iter(range(1, 100_000))
    return lambda: f"2026-12-16T00:00:{next(counter) % 60:02d}.000Z"


def test_append_writes_one_object_per_batch_and_seals_at_the_boundary(make_store: MakeStore) -> None:
    store: ObjectStore = make_store()
    run_id = str(uuid.uuid4())
    w = EventLogWriter(store, run_id, clock=clock(), segment_size=3)
    w.append(items(2))
    assert sorted(store.list(f"runs/{run_id}/events/000001")) == [f"runs/{run_id}/events/000001/000000.jsonl"]
    w.append(items(2, 2))                                    # crosses the boundary: one batch here, the rest after
    assert [s["count"] for s in load_index(store, run_id)["segments"]] == [3]
    assert sorted(store.list(f"runs/{run_id}/events/000002")) == [f"runs/{run_id}/events/000002/000000.jsonl"]
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3, 4]


def test_a_restart_resumes_the_sequence_from_the_batches(make_store: MakeStore) -> None:
    store = make_store()
    run_id = str(uuid.uuid4())
    EventLogWriter(store, run_id, clock=clock(), segment_size=1000).append(items(3))
    resumed = EventLogWriter(store, run_id, clock=clock(), segment_size=1000)
    assert resumed.next_seq == 4
    resumed.append(items(1, 3))
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3, 4]


def test_closing_seals_the_tail_and_the_sealed_segment_reads_back(make_store: MakeStore) -> None:
    store = make_store()
    run_id = str(uuid.uuid4())
    w = EventLogWriter(store, run_id, clock=clock(), segment_size=1000)
    w.append(items(5))
    w.close()
    index = load_index(store, run_id)
    assert index["closed"] and [s["count"] for s in index["segments"]] == [5]
    assert store.list(f"runs/{run_id}/events/000001") == []            # the batches are gone once sealed
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3, 4, 5]


def test_a_run_written_before_the_per_batch_layout_still_reads(make_store: MakeStore) -> None:
    store = make_store()
    run_id = str(uuid.uuid4())
    w = EventLogWriter(store, run_id, clock=clock(), segment_size=1000)
    w.append(items(3))
    legacy = store.get(f"runs/{run_id}/events/000001/000000.jsonl")
    store.delete(f"runs/{run_id}/events/000001/000000.jsonl")
    store.put(f"runs/{run_id}/events/000001.jsonl", legacy)
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3]
    resumed = EventLogWriter(store, run_id, clock=clock(), segment_size=1000)
    assert resumed.next_seq == 4 and store.exists(f"runs/{run_id}/events/000001/000000.jsonl")
    assert not store.exists(f"runs/{run_id}/events/000001.jsonl")


def test_a_sealed_segment_still_carries_its_checksum(make_store: MakeStore) -> None:
    store = make_store()
    run_id = str(uuid.uuid4())
    w = EventLogWriter(store, run_id, clock=clock(), segment_size=3)
    w.append(items(3))
    sealed = f"runs/{run_id}/events/000001.jsonl.zst"
    forged = zstd.compress(zstd.decompress(store.get(sealed)).replace(b'"i":0', b'"i":9'))
    store.put(sealed, forged, overwrite=True)
    with pytest.raises(LogCorrupt, match="checksum"):
        list(EventLogReader(store, run_id).iter_events())
