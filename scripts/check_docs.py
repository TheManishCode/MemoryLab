"""Every file and test the documentation points at has to exist.

`docs/SECURITY-EVIDENCE.md` maps each control to the test that proves it, `ARCHITECTURE.md`, `LAUNCH.md` and `HANDOFF.md`
point at paths, and `README.md` sends a reader to commands and files. Those references are the difference between a
reviewer checking a claim and a reviewer trusting a sentence, and nothing was stopping them from rotting: rename a test
and the index quietly points at nothing. This walks the backticked references in those documents and fails when one
names a file that is not in the tree, or a `file::test` whose test is not in the file.
"""

import re
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def all_documents() -> list[str]:
    """Every markdown file in the repository except the dependency trees: the root files and all of `docs/`."""
    out: list[str] = []
    for path in sorted(ROOT.glob("*.md")):
        out.append(path.name)
    for path in sorted((ROOT / "docs").rglob("*.md")):
        out.append(str(path.relative_to(ROOT)))
    return out


SKIP_DIRS = {".git", ".venv", "node_modules", "build", "__pycache__", ".next", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
FILE_SUFFIXES = r"py|md|yml|yaml|toml|ts|tsx|mjs|json|sh"
# Names that are not repository files, each with the reason it is quoted. Everything else has to resolve: an entry here
# is a claim that the document is describing something other than this tree.
NOT_IN_THE_TREE = {
    "memory/final.json": "a file inside an exported bundle",
    "memory/history.jsonl": "a file inside an exported bundle",
    "segments.json": "an object inside a run's event log",
    "manifest.json": "a file inside an exported bundle",
    "score.json": "a file inside an exported bundle",
    "global.md": "the default memory path inside a run, quoted as a configuration value",
    "src/apps/gb-studio-cli/gb-studio-cli.ts": "a path in the upstream GB Studio source, quoted as such",
    "src/lib/compiler/buildMakeScript.ts": "a path in the upstream GB Studio source, quoted as such",
    "buildManifest.ts": "a file in the upstream GB Studio source, quoted as such",
    "generateGBVMData.ts": "a file in the upstream GB Studio source, quoted as such",
}
# A backticked token that looks like a file, optionally naming a test inside it with `::`.
REFERENCE = re.compile(rf"`(?P<path>[A-Za-z0-9_./-]+\.(?:{FILE_SUFFIXES}))(?:#L\d+)?(?:::(?P<test>[A-Za-z0-9_]+))?`")


def _files() -> list[Path]:
    out: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        out.append(path.relative_to(ROOT))
    return out


def _resolve(token: str, files: list[Path], by_name: dict[str, list[Path]]) -> list[Path]:
    """A reference with a directory in it is a path from the repository root, or the tail of one: the documents say
    `orchestrator/main.py` for `services/orchestrator/src/orchestrator/main.py`. A bare name matches by filename."""
    if token in NOT_IN_THE_TREE:
        return [Path(token)]
    if "/" in token:
        candidate = Path(token)
        if (ROOT / candidate).is_file():
            return [candidate]
        return [path for path in files if str(path).endswith("/" + token)]
    return by_name.get(token, [])


def check(documents: Iterable[str] | None = None, files: list[Path] | None = None) -> list[str]:
    """Returns one line per broken reference; an empty list means every reference resolves."""
    documents = all_documents() if documents is None else documents
    files = files if files is not None else _files()
    by_name: dict[str, list[Path]] = {}
    for path in files:
        by_name.setdefault(path.name, []).append(path)
    problems: list[str] = []
    for name in documents:
        document = ROOT / name
        if not document.is_file():
            problems.append(f"{name}: the document itself is missing")
            continue
        text = document.read_text(encoding="utf-8")
        for match in REFERENCE.finditer(text):
            token, test = match.group("path"), match.group("test")
            resolved = _resolve(token, files, by_name)
            if not resolved:
                problems.append(f"{name}: `{token}` is not in the tree")
                continue
            if test is None:
                continue
            hits = [path for path in resolved if test in (ROOT / path).read_text(encoding="utf-8", errors="ignore")]
            if not hits:
                problems.append(f"{name}: `{token}::{test}` names a test that is not in {', '.join(map(str, resolved))}")
    return problems


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    problems = check(arguments or None)
    if problems:
        print(f"docs-check: {len(problems)} broken reference(s)")
        for line in problems:
            print(f"  {line}")
        return 1
    print(f"docs-check: every reference in {len(arguments or all_documents())} document(s) resolves")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
