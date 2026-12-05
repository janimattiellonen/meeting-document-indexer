"""HTTP API for the frontend. Binds to 127.0.0.1 only (see cli.serve)."""

import logging
import mimetypes
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from meeting_indexer import batches, boards, db, people, search
from meeting_indexer.background import IndexWorker
from meeting_indexer.config import Settings, get_settings
from meeting_indexer.llm import MeetingType
from meeting_indexer.uploads import UploadKind

log = logging.getLogger(__name__)

# Sent by the app with every request that changes something; see require_app_header.
APP_HEADER = "X-Meeting-Indexer"


def connection(request: Request) -> Iterator[psycopg.Connection]:
    with request.app.state.pool.connection() as conn:
        yield conn


def require_app_header(request: Request) -> None:
    """A request that changes something must carry X-Meeting-Indexer: 1.

    Any web page open in the same browser can post a form to 127.0.0.1:8000. It can't add a custom header
    without the browser first asking the API's permission (a CORS preflight), which the API never gives.
    The app is local and has no login, so this is its only protection.
    """
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(APP_HEADER) != "1":
        raise HTTPException(403, f"the {APP_HEADER} header is missing")


Conn = Annotated[psycopg.Connection, Depends(connection)]
# Bounded so the value always fits the SQL int it is compared as; the frontend accepts the same range.
Year = Annotated[int | None, Query(ge=1900, le=2999)]
router = APIRouter(prefix="/api", dependencies=[Depends(require_app_header)])


@dataclass
class SearchResponse:
    query: str
    results: list[search.MeetingHit]


@router.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@router.get("/search")
def search_meetings(
    conn: Conn,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    year_from: Year = None,
    year_to: Year = None,
    type: MeetingType | None = None,
    sort: search.Sort = "relevance",
) -> SearchResponse:
    """Meetings whose agenda items or text match the query. Snippets mark matches with \\x02…\\x03."""
    results = search.search(conn, q, year_from=year_from, year_to=year_to, meeting_type=type, sort=sort)
    return SearchResponse(query=q, results=results)


@router.get("/meetings")
def meetings(conn: Conn) -> list[db.MeetingSummary]:
    return db.list_meetings(conn)


@router.get("/meetings/{meeting_id}")
def meeting(conn: Conn, meeting_id: int) -> db.MeetingView:
    found = db.load_meeting_by_id(conn, meeting_id)
    if found is None:
        raise HTTPException(404, "meeting not found")
    return found


@dataclass
class PersonSummary(people.PersonRow):
    board_years: list[int]


@dataclass
class PersonResponse(people.PersonDetail):
    board_terms: list[boards.BoardTerm]


@router.get("/people")
def list_people(
    conn: Conn, q: Annotated[str | None, Query(min_length=1, max_length=100)] = None
) -> list[PersonSummary]:
    """People who attended at least one meeting. q matches any spelling of the name."""
    on_board = boards.members_by_year(conn)
    return [PersonSummary(**vars(p), board_years=on_board.get(p.id, [])) for p in people.list_people(conn, q)]


@router.get("/people/{person_id}")
def person(conn: Conn, person_id: int) -> PersonResponse:
    found = people.load_person(conn, person_id)
    if found is None:
        raise HTTPException(404, "person not found")
    return PersonResponse(**vars(found), board_terms=boards.person_terms(conn, person_id))


@router.get("/boards")
def board_years(conn: Conn) -> list[boards.BoardYear]:
    """The years with board meetings, oldest first."""
    return boards.board_years(conn)


@router.get("/boards/{year}")
def board(conn: Conn, year: Annotated[int, PathParam(ge=1900, le=2999)]) -> boards.Board:
    """The board of a year, inferred from the attendance of that term's board meetings."""
    found = boards.board(conn, year)
    if found is None:
        raise HTTPException(404, "no board meetings for that year")
    return found


@router.get("/documents/{document_id}/file", response_class=FileResponse)
def document_file(request: Request, conn: Conn, document_id: int) -> FileResponse:
    """The original document, shown inline by the browser when it can (PDF)."""
    rel_path = db.document_rel_path(conn, document_id)
    if rel_path is None:
        raise HTTPException(404, "document not found")
    docs_root: Path = request.app.state.docs_root
    path = (docs_root / rel_path).resolve()
    # rel_path comes from the database, but never serve anything outside the documents folder.
    if not path.is_relative_to(docs_root) or not path.is_file():
        raise HTTPException(404, "file not found")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=path.name, content_disposition_type="inline")


class FileChanges(BaseModel):
    """The fields to change. A field left out keeps its value; null clears it."""

    model_config = ConfigDict(extra="forbid")

    kind: UploadKind | None = None
    meeting_date: date | None = None
    number: Annotated[str, Field(max_length=20)] | None = None
    # A factory, not `= False`: a default in the schema makes the generated TypeScript type require the field,
    # and an app that must send it with every change can undo one it made a moment earlier.
    organizing: bool = Field(default_factory=lambda: False)


@router.post("/uploads", status_code=201)
def upload(request: Request, conn: Conn, files: Annotated[list[UploadFile], File()]) -> batches.Batch:
    """Stage PDFs as a new batch and propose their fields. Nothing is written under DOCS_ROOT.

    400 if a file isn't a PDF and 413 if one is over 50 MB, with the file's name; nothing is kept then.
    """
    incoming = [batches.Incoming(f.filename or "", f.file) for f in files]
    try:
        batch_id = batches.create_batch(conn, request.app.state.uploads_root, incoming, date.today())
    except batches.RejectedFile as e:
        status = 413 if e.reason == "too_large" else 400
        raise HTTPException(status, {"reason": e.reason, "file": e.name}) from None
    return _batch(request, conn, batch_id)


@router.get("/uploads")
def upload_batches(conn: Conn) -> list[batches.BatchSummary]:
    """The latest batches, newest first."""
    return batches.list_batches(conn)


@router.get("/uploads/{batch_id}")
def upload_batch(request: Request, conn: Conn, batch_id: UUID) -> batches.Batch:
    """The batch's files with their fields, titles, paths, problems and warnings. Once confirmed, where each
    file was filed and how far its indexing has got, or the warnings that left it out."""
    return _batch(request, conn, batch_id)


@router.get("/uploads/{batch_id}/files/{file_id}/pdf", response_class=FileResponse)
def upload_pdf(request: Request, conn: Conn, batch_id: UUID, file_id: int) -> FileResponse:
    """The uploaded PDF: the staged copy in preview, the filed one once confirmed. 404 for a file left out."""
    state = request.app.state
    found = batches.file_pdf(conn, state.uploads_root, state.docs_root, batch_id, file_id)
    if found is None:
        raise HTTPException(404, "file not found")
    path, name = found
    return FileResponse(path, media_type="application/pdf", filename=name, content_disposition_type="inline")


@router.patch("/uploads/{batch_id}/files/{file_id}")
def change_upload_file(
    request: Request, conn: Conn, batch_id: UUID, file_id: int, changes: FileChanges
) -> batches.BatchFile:
    """Change a file's fields. Returns it with its title, path, problems and warnings recomputed."""
    with _unless_confirmed():
        found = batches.update_file(conn, batch_id, file_id, changes.model_dump(exclude_unset=True))
    if not found:
        raise HTTPException(404, "file not found")
    return next(f for f in _batch(request, conn, batch_id).files if f.id == file_id)


@router.delete("/uploads/{batch_id}/files/{file_id}", status_code=204)
def remove_upload_file(request: Request, conn: Conn, batch_id: UUID, file_id: int) -> None:
    with _unless_confirmed():
        found = batches.remove_file(conn, request.app.state.uploads_root, batch_id, file_id)
    if not found:
        raise HTTPException(404, "file not found")


@router.post("/uploads/{batch_id}/confirm")
def confirm_upload_batch(request: Request, conn: Conn, batch_id: UUID) -> batches.Batch:
    """File the ready documents under DOCS_ROOT, store their confirmed values and queue them for indexing.
    Duplicates are left out.

    409 if the batch has been confirmed, and 422 while a file that isn't left out needs fixing, and 409 (with
    the file ids) while a staged copy is missing; nothing is filed then.
    """
    state = request.app.state
    with _unless_confirmed():
        try:
            found = batches.confirm_batch(conn, state.uploads_root, state.docs_root, batch_id, date.today())
        except batches.NotReady as e:
            raise HTTPException(422, {"reason": "not_ready", "file_ids": e.file_ids}) from None
        except batches.StagedFileMissing as e:
            raise HTTPException(409, {"reason": "staged_file_missing", "file_ids": e.file_ids}) from None
    if not found:
        raise HTTPException(404, "batch not found")
    if batches.filed_paths(conn, batch_id):
        state.worker.enqueue(batch_id)
    return _batch(request, conn, batch_id)


@router.post("/uploads/{batch_id}/index")
def index_upload_batch(request: Request, conn: Conn, batch_id: UUID) -> batches.Batch:
    """Queue a confirmed batch for indexing again: its files still pending, and those that failed or timed
    out. For a batch that was interrupted or stopped. Nothing changes for a batch that is queued or running,
    or has nothing left to index. 409 for a batch in preview."""
    found = _batch(request, conn, batch_id)
    if found.confirmed_at is None:
        raise HTTPException(409, {"reason": "not_confirmed"})
    if any(f.indexing and f.indexing.status not in db.COMPLETED for f in found.files):
        request.app.state.worker.enqueue(batch_id)
    return _batch(request, conn, batch_id)


@router.delete("/uploads/{batch_id}", status_code=204)
def discard_upload_batch(request: Request, conn: Conn, batch_id: UUID) -> None:
    """Discard a batch in preview and its files."""
    with _unless_confirmed():
        found = batches.discard_batch(conn, request.app.state.uploads_root, batch_id)
    if not found:
        raise HTTPException(404, "batch not found")


def _batch(request: Request, conn: Conn, batch_id: UUID) -> batches.Batch:
    worker = request.app.state.worker
    run = worker.run_of(batch_id)  # before the batch: see IndexWorker.run_of
    found = batches.load_batch(conn, batch_id, request.app.state.docs_root, date.today())
    if found is None:
        raise HTTPException(404, "batch not found")
    return worker.apply(found, run)


@contextmanager
def _unless_confirmed() -> Iterator[None]:
    try:
        yield
    except batches.BatchConfirmed:
        raise HTTPException(409, "the batch has been confirmed") from None


def _delete_old_uploads(database_url: str, uploads_root: Path) -> None:
    """Delete the batches left in preview for longer than batches.UNCONFIRMED_KEPT. The API still starts if
    this fails, for example while the database isn't running; they are then deleted at the next start."""
    try:
        with db.connect(database_url) as conn:
            deleted = batches.delete_old_unconfirmed(conn, uploads_root)
    except psycopg.Error as e:
        log.warning("old unconfirmed uploads were not deleted: %s", e)
        return
    if deleted:
        days = batches.UNCONFIRMED_KEPT.days
        log.info("deleted %d uploads left unconfirmed for over %d days", len(deleted), days)


def create_app(settings: Settings | None = None, worker: IndexWorker | None = None) -> FastAPI:
    """worker: tests pass one with a fake model and run it themselves; it is started only if it's left out."""
    settings = settings or get_settings()
    pool = ConnectionPool(
        settings.database_url, min_size=1, max_size=4, kwargs={"autocommit": True}, open=False
    )
    background = worker is None
    worker = worker or IndexWorker.for_settings(settings)
    uploads_root = settings.uploads_root.resolve()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        pool.open()
        _delete_old_uploads(settings.database_url, uploads_root)
        if background:
            worker.start()
        yield
        worker.stop()
        pool.close()

    # No /docs or /redoc: their pages load scripts from a CDN, and the browser would contact it.
    app = FastAPI(title="Meeting indexer", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.pool = pool
    app.state.docs_root = settings.docs_root.resolve()
    app.state.uploads_root = uploads_root
    app.state.worker = worker
    app.include_router(router)
    return app
