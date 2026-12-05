"""Uploading minutes and checking them in the preview (docs/PLAN.md §12), against the test database.

All names and content are invented.
"""

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from helpers import MODEL, PAGE_2, FakeAnalyzer, fake_meeting, write_pdf

from meeting_indexer import batches, db
from meeting_indexer.api import create_app
from meeting_indexer.background import IndexWorker
from meeting_indexer.batches import meeting_key
from meeting_indexer.config import Settings
from meeting_indexer.indexer import Analysis, index_file, try_run_lock

APP_HEADER = {"X-Meeting-Indexer": "1"}
BOARD_4 = "Esimerkkiseura ry PÖYTÄKIRJA 4/2026\nHallituksen kokous\nAika: 12.5.2026 klo 18.00"


@pytest.fixture
def docs_root(tmp_path: Path) -> Path:
    return tmp_path / "documents"


@pytest.fixture
def uploads_root(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def settings(database_url: str, docs_root: Path, uploads_root: Path, tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=database_url,
        docs_root=docs_root,
        uploads_root=uploads_root,
        logs_root=tmp_path / "logs",
    )


@pytest.fixture
def analyzer() -> FakeAnalyzer:
    return FakeAnalyzer()


@pytest.fixture
def worker(settings: Settings, analyzer: FakeAnalyzer) -> IndexWorker:
    """A fake model, and Ollama and Voikko available. Not started: a test runs what's queued with run_next."""
    return IndexWorker(settings, analyzer, lambda: True, lambda: True, lock_retry_seconds=0.05)


@pytest.fixture
def client(conn: psycopg.Connection, settings: Settings, worker: IndexWorker) -> Iterator[TestClient]:
    """conn empties the tables after each test."""
    with TestClient(create_app(settings, worker), headers=APP_HEADER) as test_client:
        yield test_client


@pytest.fixture
def pdf(tmp_path: Path):
    """The bytes of a PDF with these pages. Different text gives different bytes: another export."""

    def make(*pages: str) -> bytes:
        return write_pdf(tmp_path / "made" / f"{uuid4()}.pdf", list(pages)).read_bytes()

    return make


def upload(client: TestClient, *files: bytes) -> dict:
    response = client.post(
        "/api/uploads",
        files=[
            ("files", (f"tiedosto{n}.pdf", content, "application/pdf")) for n, content in enumerate(files)
        ],
    )
    assert response.status_code == 201, response.text
    return response.json()


def change(client: TestClient, batch: dict, file: dict, **changes: object) -> dict:
    response = client.patch(f"/api/uploads/{batch['id']}/files/{file['id']}", json=changes)
    assert response.status_code == 200, response.text
    return response.json()


def index_board_meeting(
    conn: psycopg.Connection, docs_root: Path, number: str, day: date
) -> tuple[int, bytes]:
    """Index a board meeting through the real pipeline; returns its meeting id and the file's bytes."""
    first_page = f"Hallituksen kokous {number}\nAika: {day.day}.{day.month}.{day.year}"
    path = write_pdf(docs_root / "2026" / f"hallitus-{number.replace('/', '-')}.pdf", [first_page, PAGE_2])
    meeting = fake_meeting(title=f"Hallituksen kokous {number}", date=day.isoformat())
    index_file(conn, path, docs_root, FakeAnalyzer(meeting), MODEL)
    row = conn.execute("SELECT id FROM meetings WHERE meeting_number = %s", (number,)).fetchone()
    assert row is not None
    return row[0], path.read_bytes()


def codes(file: dict) -> list[str]:
    return [w["code"] for w in file["warnings"]]


def confirm(client: TestClient, batch: dict) -> dict:
    response = client.post(f"/api/uploads/{batch['id']}/confirm")
    assert response.status_code == 200, response.text
    return response.json()


def reload(client: TestClient, batch: dict) -> dict:
    response = client.get(f"/api/uploads/{batch['id']}")
    assert response.status_code == 200, response.text
    return response.json()


def statuses(batch: dict) -> list[str | None]:
    """How far each file's indexing has got; None for a file left out."""
    return [f["indexing"] and f["indexing"]["status"] for f in batch["files"]]


def wait_for(condition: Callable[[], bool], seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def files_under(root: Path) -> list[str]:
    return (
        sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        if root.exists()
        else []
    )


def test_an_upload_is_staged_with_its_proposed_title_and_path(
    client: TestClient, pdf, docs_root: Path
) -> None:
    content = pdf(BOARD_4, "2. Seuran verkkosivut")

    batch = upload(client, content)

    [file] = batch["files"]
    assert file["fields"] == {
        "kind": "board",
        "meeting_date": "2026-05-12",
        "number": "4/2026",
        "organizing": False,
    }
    assert file["detected"] == file["fields"]
    assert file["number_suggested"] is False
    assert (file["title"], file["rel_path"]) == (
        "Hallituksen kokous 4/2026",
        "2026/4-2026/4_2026 Pöytäkirja.pdf",
    )
    assert (file["original_name"], file["page_count"]) == ("tiedosto0.pdf", 2)
    assert (file["problems"], file["warnings"], file["ready"]) == ([], [], True)
    assert batch["confirmed_at"] is None
    # Staged for the preview; nothing is written to the documents folder before confirmation.
    staged = client.get(f"/api/uploads/{batch['id']}/files/{file['id']}/pdf")
    assert (staged.headers["content-type"], staged.content) == ("application/pdf", content)
    assert staged.headers["content-disposition"].startswith("inline")
    assert not docs_root.exists()
    assert [(b["id"], b["file_count"]) for b in client.get("/api/uploads").json()] == [(batch["id"], 1)]


def test_changes_need_the_app_header(client: TestClient, pdf) -> None:
    files = [("files", ("a.pdf", pdf(BOARD_4), "application/pdf"))]
    assert client.post("/api/uploads", files=files, headers={"X-Meeting-Indexer": ""}).status_code == 403
    assert client.get("/api/uploads").json() == []

    batch = upload(client, pdf(BOARD_4))
    assert client.delete(f"/api/uploads/{batch['id']}", headers={"X-Meeting-Indexer": "0"}).status_code == 403
    assert client.get(f"/api/uploads/{batch['id']}", headers={"X-Meeting-Indexer": ""}).status_code == 200


def test_a_file_that_is_not_a_pdf_refuses_the_whole_upload(
    client: TestClient, pdf, uploads_root: Path
) -> None:
    files = [
        ("files", ("a.pdf", pdf(BOARD_4), "application/pdf")),
        ("files", ("muistio.txt", b"Muistio", "text/plain")),
    ]

    response = client.post("/api/uploads", files=files)

    assert (response.status_code, response.json()["detail"]) == (
        400,
        {"reason": "not_pdf", "file": "muistio.txt"},
    )
    assert client.get("/api/uploads").json() == []
    assert list(uploads_root.iterdir()) == []


def test_a_file_over_the_size_limit_is_refused(
    client: TestClient, pdf, uploads_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batches, "MAX_FILE_BYTES", 100)

    response = client.post("/api/uploads", files=[("files", ("iso.pdf", pdf(BOARD_4), "application/pdf"))])

    assert (response.status_code, response.json()["detail"]) == (
        413,
        {"reason": "too_large", "file": "iso.pdf"},
    )
    assert list(uploads_root.iterdir()) == []


def test_e_signed_minutes_are_read_from_the_page_after_the_cover_page(client: TestClient, pdf) -> None:
    cover = "Signers:\nName\nThis document package contains:\n- Front page (this page)\nMethod\nDate"
    minutes = "ESIMERKKISEURA RY\nPöytäkirja\nYhdistyksen syyskokous\nAika: 14.11.2025 klo 13:00"

    [file] = upload(client, pdf(cover, minutes, "Allekirjoitukset"))["files"]

    assert file["fields"] == {
        "kind": "autumn_general",
        "meeting_date": "2025-11-14",
        "number": None,
        "organizing": False,
    }
    assert file["page_count"] == 3


def test_nothing_is_proposed_for_a_scan_or_an_unreadable_file(client: TestClient, pdf) -> None:
    batch = upload(client, pdf("", ""), b"%PDF-1.7 not really a PDF")

    for file in batch["files"]:
        assert file["fields"] == {"kind": None, "meeting_date": None, "number": None, "organizing": False}
        assert (file["problems"], file["title"], file["ready"]) == (
            ["kind_missing", "date_missing"],
            None,
            False,
        )
    assert [f["page_count"] for f in batch["files"]] == [2, None]


def test_the_fields_can_be_filled_in_and_cleared(client: TestClient, pdf) -> None:
    batch = upload(client, pdf("", ""))
    [file] = batch["files"]

    file = change(client, batch, file, kind="spring_general", meeting_date="2026-04-25")
    assert (file["title"], file["rel_path"], file["ready"]) == (
        "Yhdistyksen kevätkokous 2026",
        "2026/Kevätkokous 2026/Kevätkokouksen 2026 pöytäkirja.pdf",
        True,
    )
    assert file["detected"]["kind"] is None

    file = change(client, batch, file, meeting_date=None)
    assert (file["problems"], file["fields"]["kind"]) == (["date_missing"], "spring_general")


@pytest.mark.parametrize(
    "changes", [{"kind": "other"}, {"meeting_date": "25.4.2026"}, {"organizing": None}, {"title": "x"}]
)
def test_invalid_changes_are_refused(client: TestClient, pdf, changes: dict) -> None:
    batch = upload(client, pdf(BOARD_4))
    file_id = batch["files"][0]["id"]
    assert client.patch(f"/api/uploads/{batch['id']}/files/{file_id}", json=changes).status_code == 422


def test_a_board_meeting_without_a_number_gets_the_next_free_one(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path
) -> None:
    index_board_meeting(conn, docs_root, "3/2026", date(2026, 4, 2))
    # Filed by an earlier upload and waiting to be indexed: taken too.
    conn.execute(
        "INSERT INTO confirmed_meetings VALUES ('abc', 'Hallituksen kokous 4/2026', 'board', '4/2026', 2026,"
        " '2026-05-12', now())"
    )

    batch = upload(
        client,
        pdf("Hallituksen kokous\nAika: 10.9.2026"),
        pdf("Hallituksen kokous\nAika: 1.10.2026"),
    )

    assert [f["fields"]["number"] for f in batch["files"]] == ["5/2026", "6/2026"]
    assert [f["number_suggested"] for f in batch["files"]] == [True, True]
    assert [f["detected"]["number"] for f in batch["files"]] == [None, None]
    assert [f["ready"] for f in batch["files"]] == [True, True]


def test_a_suggested_number_follows_the_fields_until_one_is_typed(client: TestClient, pdf) -> None:
    batch = upload(client, pdf("Hallituksen kokous\nAika: 10.11.2026"))
    [file] = batch["files"]
    assert (file["fields"]["number"], file["number_suggested"]) == ("1/2026", True)

    # Held in the autumn, the organizing meeting is the next year's board.
    file = change(client, batch, file, organizing=True)
    assert (file["fields"]["number"], file["number_suggested"]) == ("1/2027", True)
    assert file["rel_path"] == "2027/1-2027 (järjestäytymiskokous)/1_2027 Järjestäytymiskokous pöytäkirja.pdf"

    file = change(client, batch, file, organizing=False, number="7/2026")
    assert (file["fields"]["number"], file["number_suggested"]) == ("7/2026", False)
    file = change(client, batch, file, meeting_date="2026-11-03", organizing=True)
    assert (file["fields"]["number"], file["problems"]) == ("7/2026", ["organizing_number"])


def test_marking_the_meeting_organizing_keeps_a_number_read_from_the_file(client: TestClient, pdf) -> None:
    batch = upload(client, pdf(BOARD_4))

    file = change(client, batch, batch["files"][0], organizing=True)

    assert (file["fields"]["number"], file["problems"], file["ready"]) == (
        "4/2026",
        ["organizing_number"],
        False,
    )


def test_duplicates_are_left_out_with_a_warning(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path
) -> None:
    meeting_id, indexed = index_board_meeting(conn, docs_root, "3/2026", date(2026, 4, 2))
    new = pdf("Hallituksen kokous 5/2026\nAika: 4.6.2026")

    batch = upload(
        client,
        indexed,  # the same file as the indexed meeting
        pdf("Esimerkkiseura ry\nHallituksen kokous 3/2026\nAika: 2.4.2026"),  # another export of it
        new,
        new,
        pdf("Esimerkkiseura ry\nHallituksen kokous 05/2026\nAika: 4.6.2026"),  # another export of the third
    )

    files = batch["files"]
    assert [codes(f) for f in files] == [
        ["same_file"],
        ["same_meeting"],
        [],
        ["same_file_in_batch"],
        ["same_meeting_in_batch"],
    ]
    assert [w["meeting_id"] for f in files[:2] for w in f["warnings"]] == [meeting_id, meeting_id]
    assert [w["file_id"] for f in files[3:] for w in f["warnings"]] == [files[2]["id"], files[2]["id"]]
    assert [f["ready"] for f in files] == [False, False, True, False, False]
    # Correcting a misread number clears the warning.
    assert change(client, batch, files[4], number="6/2026")["ready"] is True


def test_a_meeting_waiting_to_be_indexed_is_a_duplicate_too(
    client: TestClient, conn: psycopg.Connection, pdf
) -> None:
    filed = pdf("Hallituksen kokous 2/2026\nAika: 3.3.2026")
    conn.execute(
        "INSERT INTO confirmed_meetings VALUES (%s, 'Hallituksen kokous 2/2026', 'board', '2/2026', 2026,"
        " '2026-03-03', now()), ('def', 'Yhdistyksen kevätkokous 2026', 'spring_general', NULL, 2026,"
        " '2026-04-20', now())",
        (hashlib.sha256(filed).hexdigest(),),
    )

    # The spring meeting is matched by its year: the association holds one a year.
    batch = upload(client, filed, pdf("Yhdistyksen kevätkokous 2026\nAika: 25.4.2026"))

    assert [(codes(f), f["warnings"][0]["meeting_id"]) for f in batch["files"]] == [
        (["same_file"], None),
        (["same_meeting"], None),
    ]


def test_a_file_already_at_the_target_path_is_left_out(client: TestClient, pdf, docs_root: Path) -> None:
    write_pdf(docs_root / "2026" / "Syyskokous 2026" / "Syyskokouksen 2026 pöytäkirja.pdf", ["Syyskokous"])

    batch = upload(client, pdf("Syyskokouksen pöytäkirja 7.11.2026"))

    assert (codes(batch["files"][0]), batch["files"][0]["ready"]) == (["path_exists"], False)


def test_a_file_in_another_batch_in_preview_is_flagged_but_not_left_out(client: TestClient, pdf) -> None:
    content = pdf(BOARD_4)
    first = upload(client, content)

    second = upload(client, content)

    [file] = second["files"]
    assert file["warnings"] == [
        {
            "code": "in_other_batch",
            "skips": False,
            "meeting_id": None,
            "file_id": None,
            "batch_id": first["id"],
        }
    ]
    assert file["ready"] is True
    assert codes(client.get(f"/api/uploads/{first['id']}").json()["files"][0]) == ["in_other_batch"]
    assert client.delete(f"/api/uploads/{first['id']}").status_code == 204
    assert client.get(f"/api/uploads/{second['id']}").json()["files"][0]["warnings"] == []


def test_files_can_be_removed_and_a_batch_discarded(client: TestClient, pdf, uploads_root: Path) -> None:
    batch = upload(client, pdf(BOARD_4), pdf("Syyskokouksen pöytäkirja 7.11.2026"))
    removed, kept = batch["files"]
    url = f"/api/uploads/{batch['id']}"

    assert client.delete(f"{url}/files/{removed['id']}").status_code == 204

    assert [f["id"] for f in client.get(url).json()["files"]] == [kept["id"]]
    assert client.get(f"{url}/files/{removed['id']}/pdf").status_code == 404
    assert client.delete(f"{url}/files/{removed['id']}").status_code == 404

    assert client.delete(url).status_code == 204

    assert client.get(url).status_code == 404
    assert not (uploads_root / batch["id"]).exists()
    assert client.delete(url).status_code == 404


def test_batches_left_in_preview_for_over_7_days_are_deleted_when_the_api_starts(
    client: TestClient,
    conn: psycopg.Connection,
    pdf,
    settings: Settings,
    worker: IndexWorker,
    uploads_root: Path,
) -> None:
    old = upload(client, pdf("Syyskokouksen pöytäkirja 7.11.2026"))
    recent = upload(client, pdf("Kevätkokouksen pöytäkirja 21.4.2026"))
    saved = confirm(client, upload(client, pdf(BOARD_4, PAGE_2)))
    for batch, age in ((old, "8 days"), (recent, "6 days"), (saved, "8 days")):
        conn.execute(
            "UPDATE upload_batches SET created_at = now() - %s::interval WHERE id = %s",
            (age, UUID(batch["id"])),
        )

    with TestClient(create_app(settings, worker), headers=APP_HEADER) as restarted:
        assert restarted.get(f"/api/uploads/{old['id']}").status_code == 404
        assert [b["id"] for b in restarted.get("/api/uploads").json()] == [recent["id"], saved["id"]]
        assert reload(restarted, saved)["files"][0]["rel_path"] == "2026/4-2026/4_2026 Pöytäkirja.pdf"

    assert not (uploads_root / old["id"]).exists()
    assert (uploads_root / recent["id"]).is_dir()


def test_the_api_starts_while_the_database_is_down(
    settings: Settings, worker: IndexWorker, caplog: pytest.LogCaptureFixture
) -> None:
    down = settings.model_copy(update={"database_url": "postgresql://nobody@127.0.0.1:1/none"})

    with caplog.at_level(logging.WARNING), TestClient(create_app(down, worker)) as started:
        assert started.get("/api/health").json() == {"ok": True}

    assert "old unconfirmed uploads were not deleted" in caplog.text


def test_a_confirmed_batch_can_no_longer_be_changed(
    client: TestClient, conn: psycopg.Connection, pdf
) -> None:
    batch = upload(client, pdf(BOARD_4))
    file_url = f"/api/uploads/{batch['id']}/files/{batch['files'][0]['id']}"
    conn.execute("UPDATE upload_batches SET confirmed_at = now()")

    assert client.patch(file_url, json={"number": "5/2026"}).status_code == 409
    assert client.delete(file_url).status_code == 409
    assert client.delete(f"/api/uploads/{batch['id']}").status_code == 409


def test_confirming_files_the_ready_documents_and_leaves_out_the_duplicates(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path, uploads_root: Path
) -> None:
    meeting_id, _ = index_board_meeting(conn, docs_root, "3/2026", date(2026, 4, 2))
    new = pdf(BOARD_4, PAGE_2)
    batch = upload(client, new, pdf("Esimerkkiseura ry\nHallituksen kokous 3/2026\nAika: 2.4.2026"))

    confirmed = confirm(client, batch)

    assert confirmed["confirmed_at"] is not None
    filed, skipped = confirmed["files"]
    assert (filed["ready"], filed["title"], filed["rel_path"], filed["warnings"]) == (
        True,
        "Hallituksen kokous 4/2026",
        "2026/4-2026/4_2026 Pöytäkirja.pdf",
        [],
    )
    assert (skipped["ready"], skipped["rel_path"], codes(skipped), skipped["warnings"][0]["meeting_id"]) == (
        False,
        None,
        ["same_meeting"],
        meeting_id,
    )
    assert files_under(docs_root) == ["2026/4-2026/4_2026 Pöytäkirja.pdf", "2026/hallitus-3-2026.pdf"]
    assert (docs_root / filed["rel_path"]).read_bytes() == new
    assert db.confirmed_meeting(conn, hashlib.sha256(new).hexdigest()) == db.ConfirmedMeeting(
        "Hallituksen kokous 4/2026", "board", "4/2026", 2026, date(2026, 5, 12)
    )
    # Queued for indexing, and listed in `mi status` until it's indexed.
    assert db.stored_states(conn)[filed["rel_path"]] == (None, "pending")
    assert (confirmed["indexing"], filed["indexing"]["status"], skipped["indexing"]) == (
        {"state": "queued", "reason": None},
        "waiting",
        None,
    )
    assert not (uploads_root / batch["id"]).exists()
    # The page shows the filed copy; the file left out is gone.
    url = f"/api/uploads/{batch['id']}/files"
    assert client.get(f"{url}/{filed['id']}/pdf").content == new
    assert client.get(f"{url}/{skipped['id']}/pdf").status_code == 404
    assert client.get(f"/api/uploads/{batch['id']}").json() == confirmed
    assert client.post(f"/api/uploads/{batch['id']}/confirm").status_code == 409


def test_a_batch_with_a_file_to_fix_is_not_confirmed(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path
) -> None:
    batch = upload(client, pdf(BOARD_4), pdf("", ""))

    response = client.post(f"/api/uploads/{batch['id']}/confirm")

    assert (response.status_code, response.json()["detail"]) == (
        422,
        {"reason": "not_ready", "file_ids": [batch["files"][1]["id"]]},
    )
    assert files_under(docs_root) == []
    assert client.get(f"/api/uploads/{batch['id']}").json()["confirmed_at"] is None
    assert conn.execute("SELECT count(*) FROM confirmed_meetings").fetchone() == (0,)
    # Removed from the batch, the scan no longer holds the others back.
    client.delete(f"/api/uploads/{batch['id']}/files/{batch['files'][1]['id']}")
    assert [f["ready"] for f in confirm(client, batch)["files"]] == [True]


def test_a_file_filed_from_another_batch_meanwhile_is_left_out(
    client: TestClient, pdf, docs_root: Path
) -> None:
    content = pdf(BOARD_4)
    first, second = upload(client, content), upload(client, content)

    confirm(client, first)
    [file] = confirm(client, second)["files"]

    assert (file["ready"], codes(file), file["warnings"][0]["meeting_id"]) == (False, ["same_file"], None)
    assert files_under(docs_root) == ["2026/4-2026/4_2026 Pöytäkirja.pdf"]


def test_a_file_that_appears_at_the_target_path_is_never_replaced(
    client: TestClient, pdf, docs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = upload(client, pdf("Syyskokouksen pöytäkirja 7.11.2026"))
    target = docs_root / batch["files"][0]["rel_path"]
    check = batches._check
    written: list[bytes] = []

    def appears_after_the_check(*args: object) -> list[batches.BatchFile]:
        checked = check(*args)  # pyright: ignore[reportArgumentType]
        written.append(write_pdf(target, ["Toinen tiedosto"]).read_bytes())
        return checked

    monkeypatch.setattr(batches, "_check", appears_after_the_check)

    [file] = confirm(client, batch)["files"]

    assert (file["ready"], codes(file)) == (False, ["path_exists"])
    assert target.read_bytes() == written[0]


def test_a_failed_confirmation_leaves_nothing_filed(
    client: TestClient,
    conn: psycopg.Connection,
    pdf,
    docs_root: Path,
    uploads_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch = upload(client, pdf(BOARD_4), pdf("Syyskokouksen pöytäkirja 7.11.2026"))
    record = batches._record
    calls = []

    def fails_on_the_second(*args: object) -> None:
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("the database went away")
        record(*args)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(batches, "_record", fails_on_the_second)

    with pytest.raises(RuntimeError):
        client.post(f"/api/uploads/{batch['id']}/confirm")

    # `mi index` would index a file left behind without its confirmed values.
    assert files_under(docs_root / "2026") == []
    assert conn.execute("SELECT count(*) FROM confirmed_meetings").fetchone() == (0,)
    assert client.get(f"/api/uploads/{batch['id']}").json()["confirmed_at"] is None
    assert len(list((uploads_root / batch["id"]).iterdir())) == 2


def test_a_batch_with_a_missing_staged_file_is_not_confirmed(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path, uploads_root: Path
) -> None:
    batch = upload(client, pdf(BOARD_4), pdf("Syyskokouksen pöytäkirja 7.11.2026"))
    lost = batch["files"][1]
    (uploads_root / batch["id"] / f"{lost['id']}.pdf").unlink()

    response = client.post(f"/api/uploads/{batch['id']}/confirm")

    assert (response.status_code, response.json()["detail"]) == (
        409,
        {"reason": "staged_file_missing", "file_ids": [lost["id"]]},
    )
    assert files_under(docs_root) == []
    assert conn.execute("SELECT count(*) FROM confirmed_meetings").fetchone() == (0,)
    assert client.get(f"/api/uploads/{batch['id']}").json()["confirmed_at"] is None
    # Removing the broken file lets the rest be confirmed.
    client.delete(f"/api/uploads/{batch['id']}/files/{lost['id']}")
    assert len(confirm(client, batch)["files"]) == 1


@pytest.mark.parametrize("read", [None, "ei päivämäärää"])
def test_a_date_the_model_did_not_read_is_not_a_different_date(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path, read: str | None
) -> None:
    batch = upload(client, pdf(BOARD_4, PAGE_2))
    path = docs_root / confirm(client, batch)["files"][0]["rel_path"]

    result = index_file(conn, path, docs_root, FakeAnalyzer(fake_meeting(date=read)), MODEL)

    assert result.status == "indexed"
    assert not [w for w in result.warnings if "the model read the date" in w]


def test_indexing_uses_the_values_confirmed_at_upload(
    client: TestClient, conn: psycopg.Connection, pdf, docs_root: Path
) -> None:
    batch = upload(client, pdf(BOARD_4, PAGE_2))
    change(client, batch, batch["files"][0], number="5/2026")  # the number was misprinted
    path = docs_root / confirm(client, batch)["files"][0]["rel_path"]
    analyzer = FakeAnalyzer(fake_meeting(title="Hallituksen kokous 4/2026", date="2026-05-13"))

    result = index_file(conn, path, docs_root, analyzer, MODEL)

    meeting = db.load_meeting(conn, "2026/5-2026/5_2026 Pöytäkirja.pdf")
    assert meeting is not None
    confirmed = (
        meeting.title,
        meeting.meeting_type,
        meeting.meeting_number,
        meeting.term_year,
        meeting.meeting_date,
    )
    assert confirmed == ("Hallituksen kokous 5/2026", "board", "5/2026", 2026, date(2026, 5, 12))
    assert "the model read the date as '2026-05-13'; confirmed at upload: 2026-05-12" in result.warnings
    # Re-extraction keeps them, and `mi refresh` doesn't reclassify the meeting from its text.
    index_file(conn, path, docs_root, analyzer, MODEL, force=True)
    meeting = db.load_meeting(conn, "2026/5-2026/5_2026 Pöytäkirja.pdf")
    assert meeting is not None and meeting.meeting_number == "5/2026"
    assert db.stored_meetings(conn) == []


def test_unknown_batches_and_files_are_404(client: TestClient, pdf) -> None:
    batch = upload(client, pdf(BOARD_4))
    other = upload(client, pdf(BOARD_4))

    assert client.get(f"/api/uploads/{uuid4()}").status_code == 404
    assert client.post(f"/api/uploads/{uuid4()}/confirm").status_code == 404
    assert client.post(f"/api/uploads/{uuid4()}/index").status_code == 404
    assert client.get("/api/uploads/not-a-batch").status_code == 422
    # A file is only reachable through its own batch.
    assert client.get(f"/api/uploads/{other['id']}/files/{batch['files'][0]['id']}/pdf").status_code == 404
    assert (
        client.patch(f"/api/uploads/{other['id']}/files/{batch['files'][0]['id']}", json={}).status_code
        == 404
    )


AUTUMN = "Syyskokouksen pöytäkirja 7.11.2026"


def test_saving_queues_the_filed_documents_and_the_worker_indexes_them(
    client: TestClient, conn: psycopg.Connection, worker: IndexWorker, pdf, settings: Settings
) -> None:
    # The last one is the same meeting as the first, so it's left out.
    batch = upload(client, pdf(BOARD_4, PAGE_2), pdf(AUTUMN, PAGE_2), pdf(BOARD_4))

    confirmed = confirm(client, batch)

    assert confirmed["indexing"] == {"state": "queued", "reason": None}
    assert statuses(confirmed) == ["waiting", "waiting", None]

    assert worker.run_next()

    done = reload(client, batch)
    assert done["indexing"] == {"state": "done", "reason": None}
    assert statuses(done) == ["indexed", "indexed", None]
    board = done["files"][0]["indexing"]
    assert (board["error"], board["seconds"] is not None) == (None, True)
    title = conn.execute("SELECT title FROM meetings WHERE id = %s", (board["meeting_id"],)).fetchone()
    assert title == ("Hallituksen kokous 4/2026",)  # the confirmed title, not the model's
    [run_log] = settings.logs_root.glob("index-*.log")
    logged = run_log.read_text(encoding="utf-8")
    assert f"run started: upload {batch['id']}, 2 files" in logged
    assert "[1/2] indexed 2026/4-2026/4_2026 Pöytäkirja.pdf" in logged
    assert not worker.run_next()  # nothing else was queued


def test_the_page_shows_the_file_being_indexed_and_those_waiting(
    client: TestClient, conn: psycopg.Connection, worker: IndexWorker, pdf
) -> None:
    batch = upload(client, pdf(BOARD_4, PAGE_2), pdf(AUTUMN, PAGE_2))
    confirm(client, batch)
    seen: list[tuple[dict, bool]] = []

    def watching(path: Path) -> Analysis:
        seen.append((reload(client, batch), try_run_lock(conn)))
        return FakeAnalyzer()(path)

    worker.analyze = watching

    worker.run_next()

    (first, other_run_could_start), (second, _) = seen
    assert first["indexing"]["state"] == "running"
    assert statuses(first) == ["indexing", "waiting"]
    assert first["files"][0]["indexing"]["seconds"] >= 0
    assert statuses(second) == ["indexed", "indexing"]
    assert other_run_could_start is False  # `mi index` refuses to start meanwhile


def test_a_batch_waits_while_another_indexing_run_holds_the_lock(
    client: TestClient, database_url: str, worker: IndexWorker, pdf
) -> None:
    batch = upload(client, pdf(BOARD_4, PAGE_2))
    confirm(client, batch)

    with psycopg.connect(database_url, autocommit=True) as other_run:
        assert try_run_lock(other_run)  # `mi index` is running
        running = threading.Thread(target=worker.run_next)
        running.start()
        assert wait_for(lambda: reload(client, batch)["indexing"]["state"] == "blocked")
        assert statuses(reload(client, batch)) == ["waiting"]
    # The other run ends, and its connection closes with the lock.
    running.join(timeout=10)

    assert reload(client, batch)["indexing"]["state"] == "done"


def test_a_run_that_finishes_while_the_batch_is_loaded_is_not_shown_as_interrupted(
    client: TestClient, worker: IndexWorker, pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = upload(client, pdf(BOARD_4, PAGE_2))
    confirm(client, batch)
    load_batch = batches.load_batch

    def loaded_as_the_run_finishes(*args, **kwargs):
        loaded = load_batch(*args, **kwargs)  # the files are still pending in it
        worker.run_next()  # and then the run finishes, and the worker forgets it
        return loaded

    monkeypatch.setattr(batches, "load_batch", loaded_as_the_run_finishes)

    shown = client.get(f"/api/uploads/{batch['id']}").json()

    assert shown["indexing"]["state"] != "interrupted"  # polling goes on, and the next read says done
    monkeypatch.undo()
    assert reload(client, batch)["indexing"]["state"] == "done"


def test_batches_run_back_to_back_each_write_their_own_log(
    client: TestClient, worker: IndexWorker, pdf, settings: Settings
) -> None:
    first = upload(client, pdf(BOARD_4, PAGE_2))
    confirm(client, first)
    second = upload(client, pdf(AUTUMN, PAGE_2))
    confirm(client, second)

    worker.run_next()
    worker.run_next()

    assert len(list(settings.logs_root.glob("index-*.log"))) == 2


@pytest.mark.parametrize("missing", ["ollama", "voikko"])
def test_a_batch_is_not_started_without_ollama_or_voikko_and_can_be_queued_again(
    client: TestClient, worker: IndexWorker, analyzer: FakeAnalyzer, pdf, missing: str
) -> None:
    available = False
    setattr(worker, f"{missing}_available", lambda: available)
    batch = upload(client, pdf(BOARD_4, PAGE_2))
    confirm(client, batch)

    worker.run_next()

    stopped = reload(client, batch)
    assert (stopped["indexing"], statuses(stopped)) == ({"state": "stopped", "reason": missing}, ["pending"])
    assert analyzer.calls == 0
    # Once it's running, the page queues the batch again.
    available = True
    assert client.post(f"/api/uploads/{batch['id']}/index").json()["indexing"]["state"] == "queued"
    worker.run_next()
    assert statuses(reload(client, batch)) == ["indexed"]


def test_queuing_a_batch_stopped_by_failures_again_retries_the_failed_files(
    client: TestClient, worker: IndexWorker, analyzer: FakeAnalyzer, pdf
) -> None:
    worker.settings = worker.settings.model_copy(update={"max_consecutive_failures": 1})
    analyzer.error = RuntimeError("the model returned nonsense")
    batch = upload(client, pdf(BOARD_4, PAGE_2), pdf(AUTUMN, PAGE_2))
    confirm(client, batch)

    worker.run_next()

    stopped = reload(client, batch)
    assert stopped["indexing"] == {"state": "stopped", "reason": "failures"}
    failed = stopped["files"][0]["indexing"]
    assert (failed["status"], failed["error"]) == ("failed", "RuntimeError: the model returned nonsense")
    assert statuses(stopped) == ["failed", "pending"]  # the run never reached the second
    analyzer.error = None
    queued = client.post(f"/api/uploads/{batch['id']}/index").json()
    assert statuses(queued) == ["waiting", "waiting"]
    worker.run_next()
    assert statuses(reload(client, batch)) == ["indexed", "indexed"]


def test_a_batch_left_pending_by_a_restart_is_interrupted_until_it_is_indexed(
    client: TestClient,
    conn: psycopg.Connection,
    settings: Settings,
    analyzer: FakeAnalyzer,
    pdf,
    docs_root: Path,
) -> None:
    batch = upload(client, pdf(BOARD_4, PAGE_2))
    rel_path = confirm(client, batch)["files"][0]["rel_path"]
    # The queue is lost when `mi serve` stops; so is a batch saved before indexing from the app existed.
    restarted = IndexWorker(settings, analyzer, lambda: True, lambda: True)

    with TestClient(create_app(settings, restarted), headers=APP_HEADER) as after_restart:
        interrupted = reload(after_restart, batch)
        assert (interrupted["indexing"], statuses(interrupted)) == (
            {"state": "interrupted", "reason": None},
            ["pending"],
        )
        index_file(conn, docs_root / rel_path, docs_root, analyzer, MODEL)  # `mi index` finishes it
        assert reload(after_restart, batch)["indexing"]["state"] == "done"
        # Nothing is left to index, so nothing is queued.
        after_restart.post(f"/api/uploads/{batch['id']}/index")
        assert not restarted.run_next()


def test_a_batch_with_nothing_filed_has_nothing_to_index(
    client: TestClient, conn: psycopg.Connection, worker: IndexWorker, pdf, docs_root: Path
) -> None:
    index_board_meeting(conn, docs_root, "4/2026", date(2026, 5, 12))
    batch = upload(client, pdf(BOARD_4))

    confirmed = confirm(client, batch)

    assert (confirmed["indexing"], statuses(confirmed)) == (None, [None])
    assert not worker.run_next()


def test_a_batch_in_preview_cannot_be_queued(client: TestClient, worker: IndexWorker, pdf) -> None:
    batch = upload(client, pdf(BOARD_4))

    response = client.post(f"/api/uploads/{batch['id']}/index")

    assert (response.status_code, response.json()["detail"]) == (409, {"reason": "not_confirmed"})
    assert not worker.run_next()


def test_the_worker_thread_indexes_saved_batches_in_the_background(
    client: TestClient, worker: IndexWorker, pdf
) -> None:
    worker.start()
    try:
        batch = upload(client, pdf(BOARD_4, PAGE_2))
        confirm(client, batch)
        assert wait_for(lambda: reload(client, batch)["indexing"]["state"] == "done")
    finally:
        worker.stop()
    assert statuses(reload(client, batch)) == ["indexed"]


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        (("board", "4/2026", date(2026, 5, 12)), ("board", "04/2026", date(2026, 5, 19)), True),
        (("board", "4/2026", date(2026, 5, 12)), ("board", "4/2027", date(2026, 5, 12)), False),
        # An extraordinary board meeting has no number: its date tells it apart.
        (("board", None, date(2026, 6, 8)), ("board", None, date(2026, 6, 8)), True),
        (("board", None, date(2026, 6, 8)), ("board", None, date(2026, 6, 9)), False),
        (("spring_general", None, date(2026, 4, 20)), ("spring_general", None, date(2026, 4, 25)), True),
        (("spring_general", None, date(2026, 4, 20)), ("autumn_general", None, date(2026, 4, 20)), False),
        (("extraordinary", None, date(2026, 9, 20)), ("extraordinary", None, date(2026, 9, 21)), False),
    ],
)
def test_meeting_key_tells_meetings_apart(a: tuple, b: tuple, same: bool) -> None:
    assert (meeting_key(*a) == meeting_key(*b)) is same


@pytest.mark.parametrize(
    "meeting",
    [("other", None, date(2026, 5, 12)), ("spring_general", None, None), ("board", "3-2/2014", None)],
)
def test_a_meeting_that_cannot_be_told_apart_has_no_key(meeting: tuple) -> None:
    assert meeting_key(*meeting) is None
