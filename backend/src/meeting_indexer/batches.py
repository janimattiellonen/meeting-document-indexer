"""Upload batches: PDFs uploaded together, held in UPLOADS_ROOT and checked in a preview before they are
filed. See docs/PLAN.md §12.

In preview only the fields are stored. Every read recomputes the title, the path, the problems and the
warnings from them, so a change in the preview shows at once, and so does a meeting indexed meanwhile. A
confirmed batch shows what became of each file: where it was filed, or the warnings that left it out.
"""

import hashlib
import logging
import shutil
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Literal
from uuid import UUID, uuid4

import psycopg
import pymupdf
from psycopg.types.json import Jsonb

from meeting_indexer import db
from meeting_indexer.limits import run_with_time_limit
from meeting_indexer.normalize import OPENING_PAGES, minutes_page
from meeting_indexer.uploads import (
    Filing,
    Problem,
    Proposal,
    UploadKind,
    detect,
    filing,
    parse_number,
    problems,
    suggest_number,
)

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 50 * 1024 * 1024
PDF_SIGNATURE = b"%PDF-"
# A batch left in preview this long is deleted when the API starts (delete_old_unconfirmed).
UNCONFIRMED_KEPT = timedelta(days=7)
# Reading the opening pages takes well under a second, but a malformed PDF can hang PyMuPDF.
READ_SECONDS = 30
# Held while a batch is confirmed, so that two batches with the same file or meeting can't both file it.
CONFIRM_LOCK = "upload confirmation"

WarningCode = Literal[
    "same_file",  # the file has been uploaded or indexed before
    "same_file_in_batch",  # an earlier file of the batch has the same content
    "same_meeting",  # the meeting is indexed, or filed and waiting to be
    "same_meeting_in_batch",  # an earlier file of the batch is the same meeting
    "path_exists",  # a file is already at the target path
    "in_other_batch",  # the file is also in another batch in preview
]

# What tells two minutes apart as meetings; see meeting_key.
MeetingKey = tuple[Any, ...]

# How far a filed file's indexing has got: its document's status, or, while the web app's worker has its
# batch, waiting for its turn or being indexed.
IndexingStatus = db.DocumentStatus | Literal["waiting", "indexing"]

# A confirmed batch's indexing: queued for the worker, blocked while another run (`mi index`) holds the lock,
# running, stopped by the worker (see StopReason), interrupted (files still pending that the worker isn't
# indexing: `mi serve` stopped mid-run, or the batch was saved before indexing from the app existed), or done.
# Done can include files that failed or timed out.
IndexingState = Literal["queued", "blocked", "running", "stopped", "interrupted", "done"]

# Why the worker stopped a batch: Ollama or Voikko not available, several documents in a row failing, or an
# unexpected error (in the API's log).
StopReason = Literal["ollama", "voikko", "failures", "error"]


@dataclass
class UploadWarning:
    code: WarningCode
    # The file is left out at confirmation. A file in another batch isn't: the batch confirmed first files it.
    skips: bool
    meeting_id: int | None = None  # the meeting it repeats; None while that one is waiting to be indexed
    file_id: int | None = None  # the earlier file of the batch
    batch_id: UUID | None = None  # the other batch


# No defaults in these: a field with one is optional in the frontend's generated types.


@dataclass
class FileIndexing:
    status: IndexingStatus
    meeting_id: int | None  # indexed: the meeting's page
    error: str | None  # failed or timed out
    seconds: float | None  # how long indexing took, or while indexing, has taken so far


@dataclass
class BatchIndexing:
    state: IndexingState
    reason: StopReason | None  # stopped: why


@dataclass
class BatchFile:
    id: int
    original_name: str
    page_count: int | None
    fields: Proposal  # as they stand in the preview
    detected: Proposal  # as read from the file
    number_suggested: bool  # fields.number is the proposed next number, not read from the file or typed
    title: str | None  # None while the file has problems
    rel_path: str | None  # in preview, where it would be filed; once confirmed, where it was filed
    problems: list[Problem]
    # Once confirmed, only the warnings that left the file out, as they were at confirmation.
    warnings: list[UploadWarning]
    # In preview: will be filed, with no problems and no warning that skips it. Once confirmed: was filed.
    ready: bool
    indexing: FileIndexing | None  # once filed


@dataclass
class Batch:
    id: UUID
    created_at: datetime
    confirmed_at: datetime | None  # None while in preview
    files: list[BatchFile]
    indexing: BatchIndexing | None  # once confirmed with at least one file filed


@dataclass
class BatchSummary:
    id: UUID
    created_at: datetime
    confirmed_at: datetime | None
    file_count: int


@dataclass
class Incoming:
    name: str  # as uploaded, for display only
    content: BinaryIO


class RejectedFile(ValueError):
    """An upload that isn't a PDF or is too large. Nothing of its batch is kept."""

    def __init__(self, name: str, reason: Literal["not_pdf", "too_large"]) -> None:
        super().__init__(f"{name}: {reason}")
        self.name = name
        self.reason = reason


class BatchConfirmed(Exception):
    """A change to a batch that has already been confirmed."""


class NotReady(Exception):
    """A confirmation while files that aren't left out still need fixing. Nothing is filed then."""

    def __init__(self, file_ids: list[int]) -> None:
        super().__init__(f"files {file_ids} need fixing")
        self.file_ids = file_ids


class StagedFileMissing(Exception):
    """A file to be filed has no staged copy any more. Nothing is filed then."""

    def __init__(self, file_ids: list[int]) -> None:
        super().__init__(f"the staged files of {file_ids} are missing")
        self.file_ids = file_ids


def staged_path(uploads_root: Path, batch_id: UUID, file_id: int) -> Path:
    return uploads_root / str(batch_id) / f"{file_id}.pdf"


def read_opening_pages(path: Path) -> tuple[list[str], int]:
    """The text of the first OPENING_PAGES pages and the number of pages. Module-level, so it can run in the
    time-limited worker."""
    with pymupdf.open(path) as pdf:
        return [str(pdf[n].get_text()) for n in range(min(OPENING_PAGES, pdf.page_count))], pdf.page_count


def create_batch(conn: psycopg.Connection, uploads_root: Path, incoming: list[Incoming], today: date) -> UUID:
    """Stage the files, detect their fields and store them as a new batch in preview.

    Raises RejectedFile, keeping nothing, if a file isn't a PDF or is larger than MAX_FILE_BYTES.
    """
    batch_id = uuid4()
    folder = uploads_root / str(batch_id)
    folder.mkdir(parents=True)
    try:
        staged = [(folder / f"{n}.part", item) for n, item in enumerate(incoming)]
        hashes = [_stage(item, path) for path, item in staged]
        read = [_read(path) for path, _ in staged]
        taken = taken_numbers(conn)
        with conn.transaction():
            conn.execute("INSERT INTO upload_batches (id) VALUES (%s)", (batch_id,))
            for (path, item), digest, (pages, page_count) in zip(staged, hashes, read, strict=True):
                detected = detect(minutes_page(pages), today)
                suggestion = suggest_number(detected, taken)
                fields = replace(detected, number=suggestion) if suggestion else detected
                file_id = _insert_file(conn, batch_id, item.name, digest, page_count, detected, fields)
                path.rename(staged_path(uploads_root, batch_id, file_id))
                if fields.kind == "board" and fields.number:
                    taken.append(fields.number)  # a later file in the batch gets the next one
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return batch_id


def taken_numbers(conn: psycopg.Connection) -> list[str]:
    """Board meeting numbers in use: indexed, or confirmed and waiting to be indexed."""
    rows = conn.execute(
        """
        SELECT meeting_number FROM meetings WHERE meeting_type = 'board' AND meeting_number IS NOT NULL
        UNION ALL
        SELECT meeting_number FROM confirmed_meetings
        WHERE meeting_type = 'board' AND meeting_number IS NOT NULL
        """
    ).fetchall()
    return [number for (number,) in rows]


def load_batch(conn: psycopg.Connection, batch_id: UUID, docs_root: Path, today: date) -> Batch | None:
    row = conn.execute(
        "SELECT created_at, confirmed_at FROM upload_batches WHERE id = %s", (batch_id,)
    ).fetchone()
    if row is None:
        return None
    created_at, confirmed_at = row
    stored = _stored_files(conn, batch_id)
    if confirmed_at is None:
        return Batch(batch_id, created_at, None, _check(conn, batch_id, stored, docs_root, today), None)
    files = _outcomes(conn, stored, today)
    filed = [f.indexing for f in files if f.indexing]
    # From the documents alone; the worker adds what it is doing (background.IndexWorker.apply).
    indexing = None
    if filed:
        indexing = BatchIndexing("interrupted" if any(i.status == "pending" for i in filed) else "done", None)
    return Batch(batch_id, created_at, confirmed_at, files, indexing)


def filed_paths(conn: psycopg.Connection, batch_id: UUID) -> list[str]:
    """Where the files of a confirmed batch were filed, relative to DOCS_ROOT, in upload order."""
    rows = conn.execute(
        "SELECT rel_path FROM upload_files WHERE batch_id = %s AND rel_path IS NOT NULL ORDER BY id",
        (batch_id,),
    ).fetchall()
    return [rel_path for (rel_path,) in rows]


def list_batches(conn: psycopg.Connection, limit: int = 50) -> list[BatchSummary]:
    """The latest batches, newest first."""
    rows = conn.execute(
        """
        SELECT b.id, b.created_at, b.confirmed_at, count(f.id)
        FROM upload_batches b LEFT JOIN upload_files f ON f.batch_id = b.id
        GROUP BY b.id ORDER BY b.created_at DESC LIMIT %s
        """,
        (limit,),
    ).fetchall()
    return [BatchSummary(*row) for row in rows]


def confirm_batch(
    conn: psycopg.Connection, uploads_root: Path, docs_root: Path, batch_id: UUID, today: date
) -> bool:
    """File the batch's ready documents under docs_root and store their confirmed values. False if there's no
    such batch.

    The checks run once more first, so a file indexed or filed by another batch meanwhile is left out. A file
    is written only where nothing is yet, and left out with a warning if something has appeared there. Each
    filed document is registered as pending for `mi index`, and the staged copies are deleted. Raises
    BatchConfirmed, NotReady while a file that isn't left out needs fixing, and StagedFileMissing while a file
    to be filed has lost its staged copy.
    """
    created: list[Path] = []
    try:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (CONFIRM_LOCK,))
            if not _lock_unconfirmed(conn, batch_id):
                return False
            stored = _stored_files(conn, batch_id)
            checked = _check(conn, batch_id, stored, docs_root, today)
            if unfixed := [f.id for f in checked if not f.ready and not any(w.skips for w in f.warnings)]:
                raise NotReady(unfixed)
            if lost := [
                f.id
                for f, result in zip(stored, checked, strict=True)
                if result.ready and not staged_path(uploads_root, batch_id, f.id).is_file()
            ]:
                raise StagedFileMissing(lost)
            for f, result in zip(stored, checked, strict=True):
                skipped = [w for w in result.warnings if w.skips]
                filed = filing(f.fields, today) if result.ready else None
                if filed and not _file(
                    staged_path(uploads_root, batch_id, f.id), docs_root / filed.rel_path, created
                ):
                    filed, skipped = None, [UploadWarning("path_exists", True)]
                if filed:
                    _record(conn, f, filed)
                conn.execute(
                    "UPDATE upload_files SET rel_path = %s, skipped = %s WHERE id = %s",
                    (
                        filed.rel_path if filed else None,
                        Jsonb([_warning_to_json(w) for w in skipped]) if skipped else None,
                        f.id,
                    ),
                )
            conn.execute("UPDATE upload_batches SET confirmed_at = now() WHERE id = %s", (batch_id,))
    except BaseException:
        # Nothing was recorded, so no file may stay: `mi index` would index it without the confirmed values.
        for path in created:
            path.unlink(missing_ok=True)
        raise
    shutil.rmtree(uploads_root / str(batch_id), ignore_errors=True)
    return True


def update_file(conn: psycopg.Connection, batch_id: UUID, file_id: int, changes: dict[str, Any]) -> bool:
    """Change a file's kind, meeting_date, number or organizing mark. False if there's no such file.

    A number typed in, or read from the file, is never replaced. A suggested number follows the other
    fields: changing the date or marking the meeting organizing gives the next free number for them, and so
    does making a file without a number a regular board meeting. Raises BatchConfirmed.
    """
    with conn.transaction():
        if not _lock_unconfirmed(conn, batch_id):
            return False
        row = conn.execute(
            """
            SELECT kind, meeting_date, meeting_number, organizing, number_suggested FROM upload_files
            WHERE id = %s AND batch_id = %s
            """,
            (file_id, batch_id),
        ).fetchone()
        if row is None:
            return False
        *values, suggested = row
        fields = replace(Proposal(*values), **changes)
        if "number" in changes:
            suggested = False
        elif suggested or not (fields.number and fields.number.strip()):
            earlier = conn.execute(
                """
                SELECT meeting_number FROM upload_files
                WHERE batch_id = %s AND id < %s AND kind = 'board' AND meeting_number IS NOT NULL
                """,
                (batch_id, file_id),
            ).fetchall()
            taken = taken_numbers(conn) + [number for (number,) in earlier]
            suggestion = suggest_number(replace(fields, number=None), taken)
            fields, suggested = replace(fields, number=suggestion), suggestion is not None
        conn.execute(
            """
            UPDATE upload_files
            SET kind = %s, meeting_date = %s, meeting_number = %s, organizing = %s, number_suggested = %s
            WHERE id = %s
            """,
            (fields.kind, fields.meeting_date, fields.number, fields.organizing, suggested, file_id),
        )
    return True


def remove_file(conn: psycopg.Connection, uploads_root: Path, batch_id: UUID, file_id: int) -> bool:
    """Remove a file from a batch in preview, and its staged copy. False if there's no such file."""
    with conn.transaction():
        if not _lock_unconfirmed(conn, batch_id):
            return False
        deleted = conn.execute(
            "DELETE FROM upload_files WHERE id = %s AND batch_id = %s", (file_id, batch_id)
        ).rowcount
    if deleted:
        staged_path(uploads_root, batch_id, file_id).unlink(missing_ok=True)
    return deleted == 1


def discard_batch(conn: psycopg.Connection, uploads_root: Path, batch_id: UUID) -> bool:
    """Delete a batch in preview with its staged files. False if there's no such batch."""
    with conn.transaction():
        if not _lock_unconfirmed(conn, batch_id):
            return False
        conn.execute("DELETE FROM upload_batches WHERE id = %s", (batch_id,))
    shutil.rmtree(uploads_root / str(batch_id), ignore_errors=True)
    return True


def delete_old_unconfirmed(conn: psycopg.Connection, uploads_root: Path) -> list[UUID]:
    """Delete the batches still in preview that were uploaded more than UNCONFIRMED_KEPT ago, with their
    staged files. Returns their ids.

    A batch being confirmed meanwhile is kept: the delete waits for the confirmation's lock on the batch,
    and then finds it confirmed."""
    rows = conn.execute(
        "DELETE FROM upload_batches WHERE confirmed_at IS NULL AND created_at < now() - %s RETURNING id",
        (UNCONFIRMED_KEPT,),
    ).fetchall()
    for (batch_id,) in rows:
        shutil.rmtree(uploads_root / str(batch_id), ignore_errors=True)
    return [batch_id for (batch_id,) in rows]


def file_pdf(
    conn: psycopg.Connection, uploads_root: Path, docs_root: Path, batch_id: UUID, file_id: int
) -> tuple[Path, str] | None:
    """The PDF of a file of the batch, with its name as uploaded: the staged copy in preview, the filed one
    once confirmed. None if it's gone, as a file left out at confirmation is."""
    row = conn.execute(
        "SELECT original_name, rel_path FROM upload_files WHERE id = %s AND batch_id = %s",
        (file_id, batch_id),
    ).fetchone()
    if row is None:
        return None
    name, rel_path = row
    root, path = (
        (docs_root, docs_root / rel_path)
        if rel_path
        else (uploads_root, staged_path(uploads_root, batch_id, file_id))
    )
    path = path.resolve()
    return (path, name) if path.is_relative_to(root) and path.is_file() else None


def meeting_key(meeting_type: str, number: str | None, day: date | None) -> MeetingKey | None:
    """What makes two minutes the same meeting; None when nothing does (undated, or type "other").

    The same as db.SAME_MINUTES (type, date, number), except that a spring or autumn meeting is matched by
    year: the association holds each once a year, and a misread date shouldn't let a second copy through. A
    board meeting without a number is an extraordinary one, told apart by its date.
    """
    if meeting_type == "board" and number is not None:
        parsed = parse_number(number)
        return ("board", *parsed) if parsed else None
    if day is None:
        return None
    if meeting_type in ("board", "extraordinary"):
        return (meeting_type, day)
    if meeting_type in ("spring_general", "autumn_general"):
        return (meeting_type, day.year)
    return None


@dataclass
class _Stored:
    id: int
    original_name: str
    sha256: str
    page_count: int | None
    fields: Proposal
    detected: Proposal
    number_suggested: bool
    rel_path: str | None  # where it was filed, once confirmed
    skipped: list[UploadWarning]  # what left it out, once confirmed


def _stored_files(conn: psycopg.Connection, batch_id: UUID) -> list[_Stored]:
    rows = conn.execute(
        """
        SELECT id, original_name, sha256, page_count, kind, meeting_date, meeting_number, organizing,
               number_suggested, detected, rel_path, skipped
        FROM upload_files WHERE batch_id = %s ORDER BY id
        """,
        (batch_id,),
    ).fetchall()
    return [
        _Stored(
            file_id,
            name,
            digest,
            pages,
            Proposal(*fields),
            _from_json(detected),
            suggested,
            rel_path,
            [_warning_from_json(w) for w in skipped or []],
        )
        for file_id, name, digest, pages, *fields, suggested, detected, rel_path, skipped in rows
    ]


def _outcomes(conn: psycopg.Connection, stored: list[_Stored], today: date) -> list[BatchFile]:
    """The files of a confirmed batch: where each was filed and how far its indexing has got, or the warnings
    that left it out."""
    documents = {
        rel_path: FileIndexing(status, meeting_id, error, seconds if status != "pending" else None)
        for rel_path, status, error, seconds, meeting_id in conn.execute(
            """
            SELECT d.rel_path, d.status, d.error, d.duration_seconds, m.id
            FROM documents d LEFT JOIN meetings m ON m.document_id = d.id
            WHERE d.rel_path = ANY(%s)
            """,
            ([f.rel_path for f in stored if f.rel_path],),
        )
    }
    pending = FileIndexing("pending", None, None, None)
    files = []
    for f in stored:
        found = problems(f.fields, today)
        files.append(
            BatchFile(
                id=f.id,
                original_name=f.original_name,
                page_count=f.page_count,
                fields=f.fields,
                detected=f.detected,
                number_suggested=f.number_suggested,
                title=None if found else filing(f.fields, today).title,
                rel_path=f.rel_path,
                problems=found,
                warnings=f.skipped,
                ready=f.rel_path is not None,
                # The confirmation registered it as pending, so its row is missing only if removed by hand.
                indexing=documents.get(f.rel_path, pending) if f.rel_path else None,
            )
        )
    return files


def _file(staged: Path, target: Path, created: list[Path]) -> bool:
    """Copy staged to target and add target to created. False if target exists: a file is never replaced."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        out = target.open("xb")
    except FileExistsError:
        return False
    created.append(target)
    with out, staged.open("rb") as source:
        shutil.copyfileobj(source, out)
    return True


def _record(conn: psycopg.Connection, f: _Stored, filed: Filing) -> None:
    """Store the confirmed values of a filed document and register it as pending."""
    conn.execute(
        """
        INSERT INTO confirmed_meetings (sha256, title, meeting_type, meeting_number, term_year, meeting_date,
                                        confirmed_at)
        VALUES (%s, %s, %s, %s, %s, %s, now())
        """,
        (
            f.sha256,
            filed.title,
            filed.meeting_type,
            filed.meeting_number,
            filed.term_year,
            f.fields.meeting_date,
        ),
    )
    db.register_pending(conn, [(filed.rel_path, "pdf")])


def _check(
    conn: psycopg.Connection, batch_id: UUID, stored: list[_Stored], docs_root: Path, today: date
) -> list[BatchFile]:
    """The title, path, problems and warnings of each file, in upload order."""
    hashes = [f.sha256 for f in stored]
    indexed: dict[str, int | None] = dict(
        conn.execute(
            """
            SELECT d.sha256, m.id FROM documents d LEFT JOIN meetings m ON m.document_id = d.id
            WHERE d.sha256 = ANY(%s)
            """,
            (hashes,),
        ).fetchall()
    )
    confirmed = conn.execute("SELECT sha256 FROM confirmed_meetings WHERE sha256 = ANY(%s)", (hashes,))
    confirmed_hashes = {digest for (digest,) in confirmed}
    elsewhere: dict[str, UUID] = dict(
        conn.execute(
            """
            SELECT DISTINCT ON (f.sha256) f.sha256, f.batch_id
            FROM upload_files f JOIN upload_batches b ON b.id = f.batch_id
            WHERE b.confirmed_at IS NULL AND b.id <> %s AND f.sha256 = ANY(%s)
            ORDER BY f.sha256, b.created_at
            """,
            (batch_id, hashes),
        ).fetchall()
    )
    existing = _existing_meetings(conn)

    first_with_hash: dict[str, int] = {}
    first_of_meeting: dict[MeetingKey, int] = {}
    checked = []
    for f in stored:
        found = problems(f.fields, today)
        filed = None if found else filing(f.fields, today)
        warnings: list[UploadWarning] = []
        if f.sha256 in indexed or f.sha256 in confirmed_hashes:
            warnings.append(UploadWarning("same_file", True, meeting_id=indexed.get(f.sha256)))
        elif f.sha256 in first_with_hash:
            warnings.append(UploadWarning("same_file_in_batch", True, file_id=first_with_hash[f.sha256]))
        elif filed:
            key = meeting_key(filed.meeting_type, filed.meeting_number, f.fields.meeting_date)
            if key in existing:
                warnings.append(UploadWarning("same_meeting", True, meeting_id=existing[key]))
            elif key in first_of_meeting:
                warnings.append(UploadWarning("same_meeting_in_batch", True, file_id=first_of_meeting[key]))
            if (docs_root / filed.rel_path).exists():
                warnings.append(UploadWarning("path_exists", True))
            if key is not None:
                first_of_meeting.setdefault(key, f.id)
        if f.sha256 in elsewhere:
            warnings.append(UploadWarning("in_other_batch", False, batch_id=elsewhere[f.sha256]))
        first_with_hash.setdefault(f.sha256, f.id)

        checked.append(
            BatchFile(
                id=f.id,
                original_name=f.original_name,
                page_count=f.page_count,
                fields=f.fields,
                detected=f.detected,
                number_suggested=f.number_suggested,
                title=filed.title if filed else None,
                rel_path=filed.rel_path if filed else None,
                problems=found,
                warnings=warnings,
                ready=not found and not any(w.skips for w in warnings),
                indexing=None,
            )
        )
    return checked


def _existing_meetings(conn: psycopg.Connection) -> dict[MeetingKey, int | None]:
    """Every indexed or confirmed meeting by its key, with its id; None for one waiting to be indexed."""
    found: dict[MeetingKey, int | None] = {}
    for meeting_type, number, day in conn.execute(
        "SELECT meeting_type, meeting_number, meeting_date FROM confirmed_meetings"
    ):
        if key := meeting_key(meeting_type, number, day):
            found[key] = None
    # After the confirmed ones, so that an indexed meeting, which has a page to link to, wins.
    for meeting_id, meeting_type, number, day in conn.execute(
        "SELECT id, meeting_type, meeting_number, meeting_date FROM meetings"
    ):
        if key := meeting_key(meeting_type, number, day):
            found[key] = meeting_id
    return found


def _lock_unconfirmed(conn: psycopg.Connection, batch_id: UUID) -> bool:
    """Lock the batch for a change. False if there's no such batch; raises BatchConfirmed."""
    row = conn.execute(
        "SELECT confirmed_at FROM upload_batches WHERE id = %s FOR UPDATE", (batch_id,)
    ).fetchone()
    if row is None:
        return False
    if row[0] is not None:
        raise BatchConfirmed(f"batch {batch_id} has been confirmed")
    return True


def _stage(item: Incoming, target: Path) -> str:
    """Copy an upload to target and return its sha256. Raises RejectedFile."""
    head = item.content.read(len(PDF_SIGNATURE))
    if head != PDF_SIGNATURE:
        raise RejectedFile(item.name, "not_pdf")
    digest = hashlib.sha256(head)
    size = len(head)
    with target.open("xb") as out:
        out.write(head)
        while block := item.content.read(1 << 16):
            size += len(block)
            if size > MAX_FILE_BYTES:
                raise RejectedFile(item.name, "too_large")
            digest.update(block)
            out.write(block)
    return digest.hexdigest()


def _read(path: Path) -> tuple[list[str], int | None]:
    """The opening pages' text and the page count. Nothing when the file can't be read: like a scan, it's
    then filled in by hand in the preview."""
    try:
        return run_with_time_limit(read_opening_pages, path, seconds=READ_SECONDS)
    except Exception as e:
        log.warning("could not read %s: %s", path.name, e)
        return [], None


def _insert_file(
    conn: psycopg.Connection,
    batch_id: UUID,
    name: str,
    digest: str,
    page_count: int | None,
    detected: Proposal,
    fields: Proposal,
) -> int:
    row = conn.execute(
        """
        INSERT INTO upload_files (batch_id, original_name, sha256, page_count, kind, organizing,
                                  meeting_number, number_suggested, meeting_date, detected)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
        """,
        (
            batch_id,
            name,
            digest,
            page_count,
            fields.kind,
            fields.organizing,
            fields.number,
            fields.number != detected.number,  # filled in by the suggestion
            fields.meeting_date,
            Jsonb(_to_json(detected)),
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def _to_json(proposal: Proposal) -> dict[str, Any]:
    day = proposal.meeting_date
    return {
        "kind": proposal.kind,
        "meeting_date": day.isoformat() if day else None,
        "number": proposal.number,
        "organizing": proposal.organizing,
    }


def _warning_to_json(warning: UploadWarning) -> dict[str, Any]:
    return {**asdict(warning), "batch_id": str(warning.batch_id) if warning.batch_id else None}


def _warning_from_json(value: dict[str, Any]) -> UploadWarning:
    batch_id = value.get("batch_id")
    return UploadWarning(
        value["code"],
        value["skips"],
        meeting_id=value.get("meeting_id"),
        file_id=value.get("file_id"),
        batch_id=UUID(batch_id) if batch_id else None,
    )


def _from_json(value: dict[str, Any]) -> Proposal:
    day = value.get("meeting_date")
    kind: UploadKind | None = value.get("kind")
    return Proposal(kind, date.fromisoformat(day) if day else None, value.get("number"), value["organizing"])
