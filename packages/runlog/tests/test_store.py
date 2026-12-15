"""Local store behaviour that has no meaning for a bucket: key validation, the temp file beside the target, and a
symlink that tries to lead out of the root. The behaviour both stores share is in test_store_contract.py."""

from pathlib import Path

import pytest

from runlog.store import AlreadyExists, BadKey, LocalObjectStore, check_key

GOOD = ["a", "runs/abc/events/000001.jsonl.zst", "x/y_z/0.json", "a-b_c.d", "m" * 100]
BAD = ["", "/a", "a/", "a//b", "../a", "a/../b", "a/./b", ".hidden", "a/.hidden", "A", "a b", "a\\b", "a\x00b", "é",
       "a" * 301, "/".join(["a"] * 9), "a..b", "x.", "~/a", "a:b", "a?b", "a%2e", None, 5]


@pytest.mark.parametrize("key", GOOD)
def test_good_keys(key: str) -> None:
    assert check_key(key) == key


@pytest.mark.parametrize("key", BAD)
def test_bad_keys(key: object) -> None:
    with pytest.raises(BadKey):
        check_key(key)


def test_no_temp_files_remain_and_listing_hides_them(store: LocalObjectStore) -> None:
    store.put("a/b", b"1")
    with pytest.raises(AlreadyExists):
        store.put("a/b", b"2")
    assert [p.name for p in (store.root / "a").iterdir()] == ["b"]


def test_a_symlink_cannot_lead_outside_the_root(store: LocalObjectStore, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (store.root / "link").symlink_to(outside)
    except OSError:  # Windows refuses symlink creation without privilege/Developer Mode
        pytest.skip("creating a symlink requires privilege on this platform")
    with pytest.raises(BadKey):
        store.put("link/escape.txt", b"x")
    with pytest.raises(BadKey):
        store.get("link/secret")
    assert not (outside / "escape.txt").exists()

