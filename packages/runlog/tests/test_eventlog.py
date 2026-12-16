import json
import random
import threading
from compression import zstd

import pytest

from runlog.eventlog import EventLogReader, EventLogWriter, LogClosed, LogCorrupt, load_index
from runlog.events import EventRejected, canonical
from runlog.store import LocalObjectStore


def items(n: int, start: int = 0):  # type: ignore[no-untyped-def]
    return [("obs", start + i, {"i": start + i}) for i in range(n)]


def test_append_assigns_gapless_seq_and_server_timestamps(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock, segment_size=100)
    a, _ = w.append(items(3))
    b, _ = w.append(items(2, 3))
    assert [e.seq for e in a + b] == [1, 2, 3, 4, 5] and w.next_seq == 6
    assert all(e.ts.endswith("Z") and e.run_id == run_id for e in a + b)
    assert [e.data["i"] for e in EventLogReader(store, run_id).iter_events()] == [0, 1, 2, 3, 4]


def test_segments_seal_every_n_events_with_checksums(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock, segment_size=3)
    w.append(items(7))
    keys = sorted(k for k in store.list(f"runs/{run_id}/events"))
    assert keys == [f"runs/{run_id}/events/000001.jsonl.zst", f"runs/{run_id}/events/000002.jsonl.zst",
                    f"runs/{run_id}/events/000003/000000.jsonl", f"runs/{run_id}/events/segments.json"]
    idx = load_index(store, run_id)
    assert [(s["first_seq"], s["last_seq"], s["count"]) for s in idx["segments"]] == [(1, 3, 3), (4, 6, 3)]
    assert len(zstd.decompress(store.get(keys[0])).splitlines()) == 3
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == list(range(1, 8))


def test_index_offsets_point_at_the_event_lines(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock, segment_size=100)
    events, index = w.append(items(5))
    raw = store.get(f"runs/{run_id}/events/000001/000000.jsonl")
    for e, ix in zip(events, index, strict=True):
        line = raw[ix.offset:].split(b"\n", 1)[0].decode()
        assert json.loads(line)["seq"] == e.seq == ix.seq and ix.segment == 1 and ix.type == "obs"


def test_close_seals_the_partial_tail_and_refuses_more(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock, segment_size=1000)
    w.append(items(4))
    w.close()
    w.close()
    assert load_index(store, run_id)["closed"] is True and not any(k.endswith(".jsonl") for k in store.list(f"runs/{run_id}/events"))
    with pytest.raises(LogClosed):
        w.append(items(1))
    with pytest.raises(LogClosed):
        EventLogWriter(store, run_id).append(items(1))
    assert len(list(EventLogReader(store, run_id).iter_events())) == 4


def test_invalid_events_are_rejected_before_anything_is_written(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock)
    with pytest.raises(EventRejected):
        w.append([("obs", 0, {}), ("bogus", 0, {})])
    assert w.next_seq == 1 and store.list(f"runs/{run_id}/events") == []


def test_reader_pages(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    EventLogWriter(store, run_id, clock=clock, segment_size=4).append(items(10))
    r = EventLogReader(store, run_id)
    assert [e.seq for e in r.read_page(0, 3)] == [1, 2, 3]
    assert [e.seq for e in r.read_page(3, 5)] == [4, 5, 6, 7, 8]
    assert [e.seq for e in r.read_page(9, 1000)] == [10] and r.read_page(10) == []
    for bad in ((-1, 5), (0, 0), (0, 1001)):
        with pytest.raises(ValueError):
            r.read_page(*bad)


def test_resume_after_a_restart_continues_the_sequence(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    EventLogWriter(store, run_id, clock=clock, segment_size=3).append(items(5))
    w2 = EventLogWriter(store, run_id, clock=clock, segment_size=3)
    assert w2.next_seq == 6
    w2.append(items(3, 5))
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == list(range(1, 9))


def test_a_full_tail_left_by_a_crash_is_sealed_on_resume(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    big = EventLogWriter(store, run_id, clock=clock, segment_size=1000)
    big.append(items(3))                                                          # 3 events, tail never sealed
    tail = store.get(f"runs/{run_id}/events/000001/000000.jsonl")
    store.put(f"runs/{run_id}/events/000001.jsonl.zst", zstd.compress(tail))      # crash after writing the sealed copy
    w = EventLogWriter(store, run_id, clock=clock, segment_size=3)
    assert w.next_seq == 4 and [s["count"] for s in load_index(store, run_id)["segments"]] == [3]
    assert store.list(f"runs/{run_id}/events/000001") == []                       # tail batches removed
    w.append(items(1, 3))
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3, 4]


def test_a_sealed_copy_that_disagrees_with_its_tail_is_corruption(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    big = EventLogWriter(store, run_id, clock=clock, segment_size=1000)
    big.append(items(3))
    store.put(f"runs/{run_id}/events/000001.jsonl.zst", zstd.compress(b"something else\n"))
    with pytest.raises(LogCorrupt, match="differs"):
        EventLogWriter(store, run_id, clock=clock, segment_size=3)


# ---- tamper and corruption detection -------------------------------------------------------------
def build(store, run_id, clock, n=7):  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock, segment_size=3)
    w.append(items(n))
    return w


def test_modified_sealed_segment_fails_its_checksum(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    build(store, run_id, clock)
    key = f"runs/{run_id}/events/000001.jsonl.zst"
    forged = zstd.compress(zstd.decompress(store.get(key)).replace(b'"i":0', b'"i":9'))
    store.put(key, forged, overwrite=True)
    with pytest.raises(LogCorrupt, match="checksum"):
        list(EventLogReader(store, run_id).iter_events())


def test_missing_and_reordered_segments_are_detected(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    build(store, run_id, clock)
    idx_key = f"runs/{run_id}/events/segments.json"
    idx = json.loads(store.get(idx_key))
    idx["segments"].reverse()
    store.put(idx_key, canonical(idx).encode(), overwrite=True)
    with pytest.raises(LogCorrupt):
        list(EventLogReader(store, run_id).iter_events())


def test_dropped_tail_line_makes_a_gap(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    build(store, run_id, clock, n=8)                       # tail holds seq 7,8
    tail = f"runs/{run_id}/events/000003/000000.jsonl"
    lines = store.get(tail).splitlines(keepends=True)
    store.put(tail, lines[1], overwrite=True)               # leaves only seq 8 after seq 6
    with pytest.raises(LogCorrupt, match="gap"):
        list(EventLogReader(store, run_id).iter_events())


def test_another_runs_events_are_refused(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    import uuid
    other = str(uuid.uuid4())
    EventLogWriter(store, other, clock=clock).append(items(2))
    EventLogWriter(store, run_id, clock=clock).append(items(2))
    store.put(f"runs/{run_id}/events/000001/000000.jsonl", store.get(f"runs/{other}/events/000001/000000.jsonl"),
              overwrite=True)
    with pytest.raises(LogCorrupt):
        list(EventLogReader(store, run_id).iter_events())


def test_a_run_written_before_the_per_batch_layout_is_still_readable(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    w = EventLogWriter(store, run_id, clock=clock, segment_size=1000)
    w.append(items(3))
    legacy = store.get(f"runs/{run_id}/events/000001/000000.jsonl")
    store.delete(f"runs/{run_id}/events/000001/000000.jsonl")
    store.put(f"runs/{run_id}/events/000001.jsonl", legacy)                       # the shape an older writer left
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3]
    resumed = EventLogWriter(store, run_id, clock=clock, segment_size=1000)       # adopts it as one batch
    assert resumed.next_seq == 4
    assert store.list(f"runs/{run_id}/events/000001") == [f"runs/{run_id}/events/000001/000000.jsonl"]
    assert not store.exists(f"runs/{run_id}/events/000001.jsonl")
    resumed.append(items(1, 3))
    assert [e.seq for e in EventLogReader(store, run_id).iter_events()] == [1, 2, 3, 4]


def test_garbage_in_the_index_or_tail_is_corruption_not_a_crash(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    store.put(f"runs/{run_id}/events/segments.json", b"not json")
    with pytest.raises(LogCorrupt):
        load_index(store, run_id)
    store.put(f"runs/{run_id}/events/segments.json", b'{"run_id":"x","segments":[]}', overwrite=True)
    with pytest.raises(LogCorrupt):
        load_index(store, run_id)


def test_decompression_bombs_are_refused(store, run_id, clock) -> None:  # type: ignore[no-untyped-def]
    import hashlib

    import runlog.eventlog as el
    build(store, run_id, clock, n=3)
    key = f"runs/{run_id}/events/000001.jsonl.zst"
    bomb = zstd.compress(b"A" * (el.MAX_SEGMENT_BYTES + 1024))
    store.put(key, bomb, overwrite=True)
    idx_key = f"runs/{run_id}/events/segments.json"
    idx = json.loads(store.get(idx_key))
    idx["segments"][0]["sha256"] = hashlib.sha256(bomb).hexdigest()     # even with a matching checksum
    store.put(idx_key, canonical(idx).encode(), overwrite=True)
    with pytest.raises(LogCorrupt):
        list(EventLogReader(store, run_id).iter_events())


def test_bad_run_id_is_refused(store) -> None:  # type: ignore[no-untyped-def]
    for bad in ("", "../x", "not-a-uuid", "A" * 36):
        with pytest.raises(ValueError):
            EventLogWriter(store, bad)


def test_concurrent_appends_keep_the_sequence_gapless(tmp_path, run_id) -> None:  # type: ignore[no-untyped-def]
    s = LocalObjectStore(tmp_path / "o")
    w = EventLogWriter(s, run_id, segment_size=50)

    def worker(n: int) -> None:
        for i in range(40):
            w.append([("obs", i, {"w": n})])

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    seqs = [e.seq for e in EventLogReader(s, run_id).iter_events()]
    assert seqs == list(range(1, 241))


def _random_items(rng: random.Random, n: int) -> list[tuple[str, int, dict]]:  # type: ignore[type-arg]
    types = ["obs", "action", "mem.read", "mem.write", "mem.delete", "detector", "cap.hit", "error", "dream.write"]
    words = ["left", "café", "naïve", "道", "quoted \"x\"", "line\nbreak", ""]
    return [(rng.choice(types), rng.randrange(0, 500),
             {"i": rng.randrange(10**6), "word": rng.choice(words),
              "nested": {"list": [rng.randrange(100), rng.choice(words)], "flag": rng.random() < 0.5},
              **({"none": None} if rng.random() < 0.3 else {})})
            for _ in range(n)]


@pytest.mark.parametrize("seed", [1, 7, 20261213])
def test_a_randomised_log_round_trips_through_sealing_paging_and_a_restart(store, run_id, seed) -> None:  # type: ignore[no-untyped-def]
    """A log that is written in batches, sealed at odd sizes, reopened after a restart and read back in odd pages must
    come back exactly as it went in, with a gapless sequence and index offsets that point at their own lines."""
    rng = random.Random(seed)
    segment_size = rng.choice([1, 2, 3, 7, 50])
    written: list[dict] = []  # type: ignore[type-arg]
    writer = EventLogWriter(store, run_id, segment_size=segment_size)
    for _ in range(rng.randrange(2, 6)):
        batch = _random_items(rng, rng.randrange(0, 9))
        if not batch:
            continue
        events, index = writer.append(batch)
        for e, ix in zip(events, index, strict=True):
            assert ix.seq == e.seq and ix.step == e.step and ix.type == e.type
            segment_bytes = store.get(f"runs/{run_id}/events/{ix.segment:06d}.jsonl") \
                if store.exists(f"runs/{run_id}/events/{ix.segment:06d}.jsonl") else None
            if segment_bytes is not None:                    # still the unsealed tail
                line = segment_bytes[ix.offset:].split(b"\n", 1)[0].decode()
                assert json.loads(line)["seq"] == e.seq, "an index offset must point at its own line"
            written.append(e.to_obj())
        if rng.random() < 0.5:                               # a restart mid-log must continue the sequence
            writer = EventLogWriter(store, run_id, segment_size=segment_size)
    writer.close()

    reader = EventLogReader(store, run_id)
    read = [e.to_obj() for e in reader.iter_events()]
    assert read == written
    assert [e["seq"] for e in read] == list(range(1, len(written) + 1))

    paged: list[dict] = []  # type: ignore[type-arg]
    after, limit = 0, rng.choice([1, 2, 5, 1000])
    while page := reader.read_page(after, limit):
        paged += [e.to_obj() for e in page]
        after = page[-1].seq
    assert paged == written, "paging must not lose or repeat an event"

    cut = rng.randrange(0, len(written) + 1)
    assert [e.seq for e in reader.iter_events(after_seq=cut)] == list(range(cut + 1, len(written) + 1))

    index = load_index(store, run_id)
    assert index["closed"] is True
    sealed_seqs: list[int] = []
    for meta in index["segments"]:
        assert meta["count"] == meta["last_seq"] - meta["first_seq"] + 1, "a segment must cover a contiguous range"
        sealed_seqs.extend(range(meta["first_seq"], meta["last_seq"] + 1))
    assert sealed_seqs == list(range(1, len(written) + 1)), "closing seals every event exactly once"
