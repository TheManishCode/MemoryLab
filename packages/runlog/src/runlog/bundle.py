"""Export bundle: a self-contained zip anyone can re-check.

Contents are fixed names only (no user-controlled file names, so extraction cannot write
outside a target directory), built deterministically (fixed timestamps, sorted entries) so the
same run always yields the same sha256, and scanned for key patterns before it is written.
"""

import hashlib
import io
import json
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any

from labharness.constants import canonical_json

from .eventlog import EventLogReader, load_index
from .events import Event, EventRejected, canonical, parse_line
from .lifecycle import FINAL
from .manifest import load_manifest, manifest_sha256
from .redaction import scan_bytes
from .replay import compute_score, memory_rows, memory_tree_at, verify_detectors, verify_log
from .store import AlreadyExists, ObjectStore

FORMAT = 1
_FRAME = re.compile(r"frames/\d{7}\.png")
_FIXED = frozenset({"bundle.json", "manifest.json", "events.jsonl", "memory/final.json", "memory/history.jsonl", "score.json"})
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_FILE_BYTES = 128 * 1024 * 1024


class ExportRefused(Exception):
    """The bundle would contain something that looks like a credential."""


@dataclass(frozen=True)
class BundleInfo:
    sha256: str
    size: int
    files: dict[str, dict[str, Any]]


@dataclass
class BundleReport:
    ok: bool
    problems: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


def _frames(store: ObjectStore, run_id: str) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    prefix = f"runs/{run_id}/frames/"
    for key in store.list(prefix):
        name = "frames/" + key[len(prefix):]
        if _FRAME.fullmatch(name):
            out[name] = store.get(key)
    return out


def _memory_history_bytes(events: list[Event]) -> bytes:
    return b"".join((canonical(row) + "\n").encode() for row in memory_rows(events))


def build_export(store: ObjectStore, run_id: str) -> BundleInfo:
    """Build runs/{run_id}/bundle.zip for a closed run (idempotent: returns the existing one)."""
    key = f"runs/{run_id}/bundle.zip"
    if store.exists(key):
        data = store.get(key)
        existing = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("bundle.json"))["files"]
        return BundleInfo(hashlib.sha256(data).hexdigest(), len(data), existing)
    if not load_index(store, run_id).get("closed"):
        raise ValueError("the run's event log is not closed yet")
    manifest = load_manifest(store, run_id)
    events: list[Event] = list(EventLogReader(store, run_id).iter_events())
    files: dict[str, bytes] = {
        "manifest.json": canonical_json(manifest),
        "events.jsonl": b"".join((canonical(e.to_obj()) + "\n").encode() for e in events),
        "memory/final.json": canonical_json(memory_tree_at(events)),
        "memory/history.jsonl": _memory_history_bytes(events),
        "score.json": canonical_json(compute_score(events)),
    }
    files.update(_frames(store, run_id))
    listing = {name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)} for name, data in sorted(files.items())}
    files["bundle.json"] = canonical_json({
        "format": FORMAT, "run_id": run_id, "harness_version": manifest["harness_version"],
        "manifest_sha256": manifest_sha256(manifest), "files": listing,
        "verify": "python -m runlog verify bundle.zip [--game <game bundle dir>]",
    })
    for name, data in files.items():  # the redaction scan re-runs at build time
        hits = scan_bytes(data)
        if hits:
            raise ExportRefused(f"{name} contains credential-like text ({', '.join(hits)})")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name])
    blob = buf.getvalue()
    # The whole archive goes to the store as one object, so the store's object cap bounds it (64 MiB by default).
    # Measured on the fixture game, which is representative: 120 bytes per step of compressed log, and a frame is
    # about 1.5 KB at the default policy, so a maximum-length 2000-step run is roughly 1 MiB of bundle, and even one
    # frame per step at 4x scale stays near 20 MiB. A bundle that did exceed the cap raises TooLarge here rather than
    # being truncated, and test_artifacts_contract.py fails if the size per step grows by more than an order of
    # magnitude.
    try:
        store.put(key, blob)
    except AlreadyExists:
        blob = store.get(key)
    return BundleInfo(hashlib.sha256(blob).hexdigest(), len(blob), {k: dict(v) for k, v in listing.items()})


def verify_bundle(blob: bytes) -> BundleReport:
    """Check a bundle without extracting it: names, sizes, checksums, log integrity, detectors."""
    report = BundleReport(True)

    def fail(msg: str) -> BundleReport:
        report.ok = False
        report.problems.append(msg)
        return report

    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        return fail("not a zip file")
    try:
        with archive:
            return _verify_archive(archive, report)
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError, zlib.error):
        return fail("could not read the export archive")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return fail(f"malformed bundle metadata ({type(exc).__name__})")


def _verify_archive(zf: zipfile.ZipFile, report: BundleReport) -> BundleReport:
    def fail(msg: str) -> BundleReport:
        report.ok = False
        report.problems.append(msg)
        return report

    infos = zf.infolist()
    names = [i.filename for i in infos]
    if len(set(names)) != len(names):
        return fail("duplicate entries")
    for info in infos:
        if info.filename not in _FIXED and not _FRAME.fullmatch(info.filename):
            return fail(f"unexpected entry name {info.filename[:40]!r}")
        if info.file_size > MAX_FILE_BYTES:
            return fail(f"{info.filename} is too large")
    if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED_BYTES:
        return fail("bundle expands beyond the size limit")
    if not _FIXED <= set(names):
        return fail("missing required entries")
    meta = json.loads(zf.read("bundle.json"))
    if meta.get("format") != FORMAT:
        return fail("unsupported bundle format")
    for name, listed in meta["files"].items():
        if name not in names:
            report.problems.append(f"{name} listed but missing")
        else:
            data = zf.read(name)
            size = listed.get("bytes")
            if type(size) is not int or size != len(data):
                report.problems.append(f"{name} size does not match the inventory")
            if hashlib.sha256(data).hexdigest() != listed["sha256"]:
                report.problems.append(f"{name} failed its checksum")
    for name in names:
        if name != "bundle.json" and name not in meta["files"]:
            report.problems.append(f"{name} is not listed")
        hits = scan_bytes(zf.read(name))
        if hits:                                                       # the build refuses these; re-check anyway
            report.problems.append(f"{name} contains credential-like text ({', '.join(hits)})")
    try:
        manifest = json.loads(zf.read("manifest.json"))
        if manifest_sha256(manifest) != meta["manifest_sha256"]:
            report.problems.append("manifest hash does not match")
        run_id = meta["run_id"]
        if not isinstance(run_id, str) or not run_id or manifest.get("run_id") != run_id:
            report.problems.append("manifest run ID does not match the bundle")
        if manifest.get("harness_version") != meta["harness_version"]:
            report.problems.append("manifest harness version does not match the bundle")
        events = [parse_line(line) for line in zf.read("events.jsonl").decode().splitlines()]
        if events and events[0].run_id != run_id:
            report.problems.append("event log run ID does not match the bundle")
        report.problems += verify_log(events) + verify_detectors(events)
        score = compute_score(events)
        if score["final_state"] not in FINAL:
            report.problems.append("event log does not end in a terminal run state")
        derived = {
            "score.json": canonical_json(score),
            "memory/final.json": canonical_json(memory_tree_at(events)),
            "memory/history.jsonl": _memory_history_bytes(events),
        }
        for name, expected in derived.items():
            if expected != zf.read(name):
                report.problems.append(f"{name} does not match the events")
        if not report.problems:
            report.summary = {"run_id": run_id, "events": len(events), **score}
    except (EventRejected, KeyError, TypeError, ValueError, AttributeError, UnicodeDecodeError) as exc:
        # An untrusted bundle can carry malformed data: that is a verification failure, not a crash.
        report.problems.append(f"malformed bundle content ({type(exc).__name__})")
    report.ok = not report.problems
    return report
