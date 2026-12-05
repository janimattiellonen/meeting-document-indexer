"""Indexing saved uploads in the background, in the API process. See docs/PLAN.md §12.

One worker thread indexes confirmed batches one at a time with the normal pipeline (§7): the per-document time
limit, the failure rules and a run log. It holds the indexing run lock while it runs a batch, so a batch waits
while `mi index` runs, and `mi index` refuses to start while the worker runs.

What the worker is doing is kept in memory only. Runs aren't resumed after a restart: a batch with files still
pending then counts as interrupted, and the batch page can queue it again.
"""

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from uuid import UUID

from meeting_indexer import batches, db
from meeting_indexer.batches import Batch, BatchFile, BatchIndexing, FileIndexing, StopReason
from meeting_indexer.config import Settings
from meeting_indexer.extract import relative_path
from meeting_indexer.indexer import (
    Analysis,
    AnalyzeFn,
    Result,
    RunStopped,
    TimeLimitedAnalyzer,
    index_paths,
    run_log,
    try_run_lock,
)
from meeting_indexer.llm import ollama_responds
from meeting_indexer.search import lemmas

log = logging.getLogger("meeting_indexer.run")

# How often a batch blocked by another run tries the lock again.
LOCK_RETRY_SECONDS = 5.0

RunState = Literal["queued", "blocked", "running", "stopped"]
ACTIVE: frozenset[RunState] = frozenset({"queued", "blocked", "running"})


@dataclass(frozen=True)
class BatchRun:
    """What the worker is doing with a batch, or why it stopped it. A batch it finished has none."""

    state: RunState
    reason: StopReason | None = None  # stopped: why
    current: str | None = None  # the file being indexed
    current_since: float | None = None  # time.monotonic() when it started
    done: frozenset[str] = frozenset()  # the files this run has processed


class IndexWorker:
    def __init__(
        self,
        settings: Settings,
        analyze: AnalyzeFn,
        ollama_available: Callable[[], bool],
        voikko_available: Callable[[], bool],
        lock_retry_seconds: float = LOCK_RETRY_SECONDS,
    ) -> None:
        self.settings = settings
        self.docs_root = settings.docs_root.resolve()
        self.analyze = analyze
        self.ollama_available = ollama_available
        self.voikko_available = voikko_available
        self.lock_retry_seconds = lock_retry_seconds
        self._queue: queue.SimpleQueue[UUID] = queue.SimpleQueue()
        self._runs: dict[UUID, BatchRun] = {}
        self._guard = threading.Lock()  # for _runs, which request threads read
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    @classmethod
    def for_settings(cls, settings: Settings) -> "IndexWorker":
        limit = settings.doc_time_limit_seconds
        analyzer = TimeLimitedAnalyzer(settings.ollama_host, settings.llm_model, limit)
        return cls(settings, analyzer, lambda: ollama_responds(settings.ollama_host), _voikko_available)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="index-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop taking batches. A document being indexed isn't waited for: it stays pending, and its batch
        counts as interrupted once the API is started again."""
        self._stopping.set()
        if self._thread:
            self._thread.join(timeout=2)

    def enqueue(self, batch_id: UUID) -> None:
        """Queue a batch, unless it is queued or running already."""
        with self._guard:
            run = self._runs.get(batch_id)
            if run is not None and run.state in ACTIVE:
                return
            self._runs[batch_id] = BatchRun("queued")
        self._queue.put(batch_id)

    def run_next(self, timeout: float | None = None) -> bool:
        """Index the next queued batch. False if none was queued, waiting up to timeout seconds for one."""
        try:
            batch_id = self._queue.get(timeout=timeout) if timeout else self._queue.get_nowait()
        except queue.Empty:
            return False
        try:
            self._index(batch_id)
        except Exception:
            log.exception("indexing batch %s failed", batch_id)
            self._update(batch_id, state="stopped", reason="error", current=None, current_since=None)
        return True

    def run_of(self, batch_id: UUID) -> BatchRun | None:
        """What the worker is doing with a batch. Take it before loading the batch and pass it to apply: a run
        that finishes in between is then still shown as running, which the next poll corrects. Read the other
        way round, the batch loaded before its last file was indexed would show as interrupted."""
        with self._guard:
            return self._runs.get(batch_id)

    def apply(self, batch: Batch, run: BatchRun | None) -> Batch:
        """The batch with what the worker is doing with it (run, from run_of): queued, blocked or running,
        with the file being indexed and those waiting for their turn; or why it stopped. A batch the worker
        hasn't had since the API started is shown from its documents alone, as batches.load_batch gives it."""
        if run is None or batch.indexing is None:
            return batch
        if run.state == "stopped":
            filed = [f.indexing for f in batch.files if f.indexing]
            if all(i.status in db.COMPLETED for i in filed):  # indexed since, by `mi index`
                return batch
            return replace(batch, indexing=BatchIndexing("stopped", run.reason))
        now = time.monotonic()
        files = [_with_run(f, run, now) for f in batch.files]
        return replace(batch, files=files, indexing=BatchIndexing(run.state, None))

    def _loop(self) -> None:
        while not self._stopping.is_set():
            self.run_next(timeout=1)

    def _index(self, batch_id: UUID) -> None:
        # Its own connection: the lock belongs to the session, and is released when the connection closes.
        with db.connect(self.settings.database_url) as conn:
            while not try_run_lock(conn):
                self._update(batch_id, state="blocked")
                if self._stopping.wait(self.lock_retry_seconds):
                    return
            self._update(batch_id, state="running")
            # Checked before the first document: without them every document would fail, one time limit each.
            if not self.voikko_available():
                self._update(batch_id, state="stopped", reason="voikko")
                return
            if not self.ollama_available():
                self._update(batch_id, state="stopped", reason="ollama")
                return
            paths = [self.docs_root / rel_path for rel_path in batches.filed_paths(conn, batch_id)]
            with run_log(self.settings.logs_root):
                log.info("run started: upload %s, %d files", batch_id, len(paths))
                try:
                    results = index_paths(
                        conn,
                        paths,
                        self.docs_root,
                        self._watched(batch_id),
                        self.settings.llm_model,
                        # The first run has nothing that failed; a run queued again retries what did.
                        retry_failed=True,
                        max_consecutive_failures=self.settings.max_consecutive_failures,
                        service_available=self.ollama_available,
                        on_result=lambda i, total, result: self._processed(batch_id, i, total, result),
                    )
                except RunStopped as e:
                    not_reached = paths[len(e.results) :]
                    log.error("run stopped: %s; %d documents not reached:", e, len(not_reached))
                    for path in not_reached:
                        log.error("  not reached: %s", relative_path(path, self.docs_root))
                    reason: StopReason = "ollama" if e.cause == "service" else "failures"
                    self._update(batch_id, state="stopped", reason=reason, current=None, current_since=None)
                    return
                log.info("run finished: %d files", len(results))
        with self._guard:
            del self._runs[batch_id]  # the documents' statuses tell the rest

    def _watched(self, batch_id: UUID) -> AnalyzeFn:
        """The analyzer, marking the file it reads as the one being indexed."""

        def analyze(path: Path) -> Analysis:
            rel_path = relative_path(path, self.docs_root)
            self._update(batch_id, current=rel_path, current_since=time.monotonic())
            return self.analyze(path)

        return analyze

    def _processed(self, batch_id: UUID, i: int, total: int, result: Result) -> None:
        error = result.error or ""
        log.info("[%d/%d] %s %s %.0fs %s", i, total, result.status, result.rel_path, result.seconds, error)
        with self._guard:
            run = self._runs[batch_id]
            done = run.done | {result.rel_path}
            self._runs[batch_id] = replace(run, current=None, current_since=None, done=done)

    def _update(self, batch_id: UUID, **changes: object) -> None:
        with self._guard:
            self._runs[batch_id] = replace(self._runs[batch_id], **changes)


def _with_run(file: BatchFile, run: BatchRun, now: float) -> BatchFile:
    """A filed file of a batch the worker has: being indexed, or waiting for its turn unless it's done."""
    indexing = file.indexing
    if indexing is None or file.rel_path is None:
        return file
    if file.rel_path == run.current and run.current_since is not None:
        return replace(file, indexing=FileIndexing("indexing", None, None, now - run.current_since))
    if indexing.status not in db.COMPLETED and file.rel_path not in run.done:
        return replace(file, indexing=FileIndexing("waiting", None, None, None))
    return file


def _voikko_available() -> bool:
    try:
        lemmas.check_available()
        return True
    except lemmas.VoikkoUnavailable:
        return False
