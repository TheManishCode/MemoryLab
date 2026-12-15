"""A recorded run's artifacts on either store: the manifest seals once, the export builds, verifies and is stable.

`test_run_artifacts.py` proves these properties against a directory. The export path is where a bucket differs from a
directory in ways the store contract alone does not see: it lists a prefix it builds by concatenation, it writes the
bundle with a conditional put so two exporters cannot both win, and it reads the frames back out of the store to put
them in the archive. Those are the three places this module pins on both implementations.
"""

import hashlib
import io
import threading
import zipfile

import pytest

from conftest import MakeStore
from helpers import produce_run
from runlog.bundle import BundleInfo, build_export, verify_bundle
from runlog.manifest import ManifestSealed, load_manifest, seal_manifest
from runlog.store import ObjectStore

FRAME = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


@pytest.fixture()
def recorded(game_bundle, make_store: MakeStore) -> tuple[ObjectStore, str, dict]:  # type: ignore[type-arg]
    """A closed run on this store, with two frames written the way the worker writes them."""
    store = make_store()
    run_id, _, manifest, _ = produce_run(game_bundle, store)
    for step in (0, 5):
        store.put(f"runs/{run_id}/frames/{step:07d}.png", FRAME + bytes([step]))
    return store, run_id, manifest


def test_the_manifest_seals_loads_and_refuses_a_second_seal(recorded) -> None:  # type: ignore[no-untyped-def]
    store, run_id, manifest = recorded
    assert load_manifest(store, run_id) == manifest
    with pytest.raises(ManifestSealed):
        seal_manifest(store, run_id, manifest)
    assert load_manifest(store, run_id) == manifest           # the refused seal changed nothing


def test_the_export_builds_and_verifies(recorded) -> None:  # type: ignore[no-untyped-def]
    store, run_id, _ = recorded
    info = build_export(store, run_id)
    assert set(info.files) == {"manifest.json", "events.jsonl", "memory/final.json", "memory/history.jsonl",
                               "score.json", "frames/0000000.png", "frames/0000005.png"}
    blob = store.get(f"runs/{run_id}/bundle.zip")
    assert hashlib.sha256(blob).hexdigest() == info.sha256
    assert info.size < 4 * 1024 * 1024                 # measured ~24 KB for 200 steps; a 10x regression must fail
    report = verify_bundle(blob)
    assert report.ok, report.problems
    assert report.summary["run_id"] == run_id
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert archive.read("frames/0000005.png") == FRAME + bytes([5])


def test_a_second_export_is_the_same_bytes_and_writes_nothing(recorded) -> None:  # type: ignore[no-untyped-def]
    store, run_id, _ = recorded
    first = build_export(store, run_id)
    key = f"runs/{run_id}/bundle.zip"
    before = store.get(key)
    second = build_export(store, run_id)
    assert second.sha256 == first.sha256 and second.size == first.size
    assert store.get(key) == before                           # idempotent: the existing bundle is returned


def test_a_frame_that_is_not_in_the_store_is_not_in_the_bundle(recorded) -> None:  # type: ignore[no-untyped-def]
    store, run_id, _ = recorded
    store.delete(f"runs/{run_id}/frames/0000005.png")
    info = build_export(store, run_id)
    assert "frames/0000005.png" not in info.files and "frames/0000000.png" in info.files


def test_a_frame_named_outside_the_frame_pattern_is_left_out(recorded) -> None:  # type: ignore[no-untyped-def]
    store, run_id, _ = recorded
    store.put(f"runs/{run_id}/frames/notes.txt", b"not a frame")
    assert "frames/notes.txt" not in build_export(store, run_id).files


def test_four_exporters_at_once_agree_on_one_bundle(recorded) -> None:  # type: ignore[no-untyped-def]
    """Two workers exporting the same run is a real race: the bundle is written with a conditional put, so one wins
    and the others read back what the winner wrote. All four must hand out the same bytes."""
    store, run_id, _ = recorded
    results: list[BundleInfo] = []
    barrier = threading.Barrier(4)

    def export() -> None:
        barrier.wait()
        results.append(build_export(store, run_id))

    threads = [threading.Thread(target=export) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    shas = {r.sha256 for r in results}
    assert len(shas) == 1 and len(results) == 4
    assert verify_bundle(store.get(f"runs/{run_id}/bundle.zip")).ok
