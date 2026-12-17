"""The docs-claims checker: every file and test the documentation names has to exist."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_docs as c


def test_every_reference_in_the_repository_documents_resolves() -> None:
    assert c.check() == []


def test_a_missing_file_is_a_failure(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(c, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "real.py").write_text("x = 1\n")
    (tmp_path / "docs" / "a.md").write_text("see `real.py` and `gone.py` and `services/api/nope.py`\n")
    problems = c.check(["docs/a.md"], files=[Path("real.py")])
    assert len(problems) == 2
    assert "`gone.py` is not in the tree" in problems[0]
    assert "`services/api/nope.py` is not in the tree" in problems[1]


def test_a_test_name_that_is_not_in_the_file_is_a_failure(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(c, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "tests.py").write_text("def test_present() -> None:\n    pass\n")
    (tmp_path / "docs" / "a.md").write_text("`tests.py::test_present` and `tests.py::test_gone`\n")
    problems = c.check(["docs/a.md"], files=[Path("tests.py")])
    assert problems == ["docs/a.md: `tests.py::test_gone` names a test that is not in tests.py"]


def test_a_path_is_matched_by_its_tail_and_a_bare_name_by_its_filename(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(c, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "services" / "api" / "tests").mkdir(parents=True)
    (tmp_path / "services" / "api" / "tests" / "test_stats.py").write_text("def test_counts() -> None:\n    pass\n")
    (tmp_path / "docs" / "a.md").write_text("`api/tests/test_stats.py::test_counts` and `test_stats.py`\n")
    files = [Path("services/api/tests/test_stats.py")]
    assert c.check(["docs/a.md"], files=files) == []


def test_every_document_in_the_repository_is_checked() -> None:
    documents = c.all_documents()
    assert "README.md" in documents and "docs/SECURITY-EVIDENCE.md" in documents
    assert all(doc.endswith(".md") for doc in documents)
    assert not any("node_modules" in doc or ".venv" in doc for doc in documents)


def test_the_checker_reports_every_problem_in_one_run(tmp_path: Path, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(c, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("`one.py` `two.py` `three.py`\n")
    assert c.main(["docs/a.md"]) == 1
    printed = capsys.readouterr().out
    assert printed.count("is not in the tree") == 3


def test_a_document_that_does_not_exist_is_reported(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(c, "ROOT", tmp_path)
    assert c.check(["docs/missing.md"], files=[]) == ["docs/missing.md: the document itself is missing"]
