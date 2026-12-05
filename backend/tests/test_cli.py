"""The command line, without the LLM. Only the run lock test needs the database."""

from pathlib import Path

import psycopg
import pytest
import typer
from helpers import PAGE_1, write_pdf
from typer.testing import CliRunner

from meeting_indexer import cli, db
from meeting_indexer.cli import changed_files, resolve_targets
from meeting_indexer.config import Settings
from meeting_indexer.extract import sha256
from meeting_indexer.indexer import try_run_lock
from meeting_indexer.search import lemmas


@pytest.fixture
def root(tmp_path: Path) -> Path:
    docs = tmp_path / "documents"
    (docs / "2019").mkdir(parents=True)
    (docs / "2019" / "hallitus-3-2019.pdf").write_bytes(b"%PDF")
    (docs / "2019" / "muistiinpanot.txt").write_text("ei pöytäkirja", encoding="utf-8")
    return docs.resolve()


def test_no_paths_means_every_document_under_the_root(root: Path) -> None:
    assert resolve_targets(None, root) == [root / "2019" / "hallitus-3-2019.pdf"]


def test_a_directory_expands_to_its_documents(root: Path) -> None:
    assert resolve_targets([root / "2019"], root) == [root / "2019" / "hallitus-3-2019.pdf"]


def test_a_path_relative_to_the_root_is_accepted(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # not the root, so the path only makes sense relative to DOCS_ROOT
    assert resolve_targets([Path("2019/hallitus-3-2019.pdf")], root) == [
        root / "2019" / "hallitus-3-2019.pdf"
    ]


def test_a_missing_file_is_rejected(root: Path) -> None:
    with pytest.raises(typer.BadParameter, match="does not exist"):
        resolve_targets([root / "2019" / "hallitus-4-2019.pdf"], root)


def test_an_unsupported_file_is_rejected(root: Path) -> None:
    with pytest.raises(typer.BadParameter, match="not a supported document"):
        resolve_targets([root / "2019" / "muistiinpanot.txt"], root)


def test_a_path_outside_the_root_is_rejected(root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "muu.pdf"
    outside.write_bytes(b"%PDF")
    with pytest.raises(typer.BadParameter, match="not under DOCS_ROOT"):
        resolve_targets([outside], root)


@pytest.mark.parametrize("state", ["indexed", "no_text", "failed", "timed_out"])
def test_a_changed_file_is_listed_whatever_its_last_outcome(root: Path, state: db.DocumentStatus) -> None:
    path = root / "2019" / "hallitus-3-2019.pdf"
    stored: dict[str, tuple[str | None, db.DocumentStatus]] = {
        "2019/hallitus-3-2019.pdf": (sha256(path), state)
    }
    assert changed_files(stored, {"2019/hallitus-3-2019.pdf": path}) == ([], [])

    path.write_bytes(b"%PDF korjattu")
    assert changed_files(stored, {"2019/hallitus-3-2019.pdf": path}) == (["2019/hallitus-3-2019.pdf"], [])


def test_pending_and_missing_files_are_not_listed_as_changed(root: Path) -> None:
    path = root / "2019" / "hallitus-3-2019.pdf"
    stored = {"2019/hallitus-3-2019.pdf": (None, "pending"), "2019/poistettu.pdf": ("x", "indexed")}
    assert changed_files(stored, {"2019/hallitus-3-2019.pdf": path}) == ([], [])


def test_an_unreadable_file_is_listed_instead_of_stopping_the_comparison(root: Path) -> None:
    locked, readable = root / "2019" / "hallitus-3-2019.pdf", root / "2019" / "hallitus-4-2019.pdf"
    readable.write_bytes(b"%PDF")
    stored: dict[str, tuple[str | None, db.DocumentStatus]] = {
        "2019/hallitus-3-2019.pdf": (sha256(locked), "failed"),
        "2019/hallitus-4-2019.pdf": ("vanha", "indexed"),
    }
    locked.chmod(0)
    try:
        changed, unreadable = changed_files(
            stored, {"2019/hallitus-3-2019.pdf": locked, "2019/hallitus-4-2019.pdf": readable}
        )
    finally:
        locked.chmod(0o644)

    assert changed == ["2019/hallitus-4-2019.pdf"]
    [line] = unreadable
    assert line.startswith("2019/hallitus-3-2019.pdf: PermissionError")


@pytest.mark.parametrize("command", [["index"], ["reindex", "2019"]])
def test_indexing_refuses_to_start_without_voikko(
    command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without Voikko every document would go through the slow extraction and then fail on its base forms.
    def unavailable(word: str) -> list[dict[str, str]]:
        raise lemmas.VoikkoUnavailable("Voikko is not available. Install it with `brew install libvoikko`.")

    def no_analyzer(*args: object) -> None:
        raise AssertionError("the analyzer must not start")

    monkeypatch.setattr(lemmas, "_analyze", unavailable)
    monkeypatch.setattr(cli, "TimeLimitedAnalyzer", no_analyzer)

    result = CliRunner().invoke(cli.app, command)

    assert result.exit_code == 1
    assert "brew install libvoikko" in result.output


def test_indexing_refuses_to_start_while_another_run_holds_the_lock(
    conn: psycopg.Connection, database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=database_url,
        docs_root=tmp_path / "documents",
        logs_root=tmp_path / "logs",
    )
    write_pdf(settings.docs_root / "2019" / "hallitus-3-2019.pdf", [PAGE_1])

    def no_analyzer(*args: object) -> None:
        raise AssertionError("the analyzer must not start")

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(db, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "require_voikko", lambda: None)
    monkeypatch.setattr(cli, "TimeLimitedAnalyzer", no_analyzer)
    assert try_run_lock(conn)  # the web app is indexing a batch

    result = CliRunner().invoke(cli.app, ["index"])

    assert result.exit_code == 1
    assert "Another indexing run is in progress" in result.output
    assert db.stored_states(conn) == {}  # nothing registered, no run log
    assert not settings.logs_root.exists()
