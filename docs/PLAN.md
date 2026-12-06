# Meeting Indexer – Implementation Plan

Searchable index of Puskasoturit ry meeting minutes (PDF / Word). Everything runs on the local
machine; no document content ever leaves it.

**Status:**
- **Phases 0–4, 6 and 9 are merged.**
- **Phase 3 (search API):**
  - built: full-text search with Voikko base forms (§8), the meeting list and details, and the original documents;
  - the board endpoint came with Phase 6.
- **Phase 4 (frontend):** search, a meeting list, and a meeting page with the PDF.
- **Phase 5 (semantic search):** specified in §8 "Semantic search", not built yet.
- **Phase 6 (people and boards):** the boards still need checking against a couple of known years.
  What it does and what it found in the full run:
  - **Meeting types come from the text.** The model gave nearly half of the 126 documents the wrong
    type (most board meetings as `autumn_general`). The header states the type ("HALLITUKSEN
    KOKOUS", "Yhdistyksen syyskokous"), so `normalize.classify_meeting` reads it, together with the
    meeting number and term year. The model's type is only a fallback.
  - **The corpus is mostly general meetings:** 88 board meetings, 38 general and other meetings.
  - **Term year:** from the meeting number, except that an organizing meeting (järjestäytymiskokous)
    held from September on is the next year's board.
  - **Names:** spellings with the same key (word order, case, commas, hyphens and nicknames ignored)
    are one person. Initials and first names alone are only suggested (`mi people suggest`) and
    merged by hand (`mi people merge`). The name shown is the most common full spelling, first name
    first (Voikko knows Finnish first names), unless set with `mi people rename`.
  - **The board of a year** is the people at that term's board meetings, minus those the minutes
    mark as outsiders. Roles are counted per meeting, since some boards rotate the meeting
    secretary. The same minutes stored twice (.doc and .pdf) count once.
  - `mi refresh` recomputes all of this for stored documents without the LLM; `mi status` asks for it.
  - **Not done:** reading the elected board from the general meetings' election items, which would be
    more authoritative than attendance; the `person` search filter.
- **Phase 8 (hardening):** backups are built (`scripts/backup.sh` and `scripts/restore.sh`, §14). OCR
  and the `app` compose profile are not.
- **Phase 9 (uploading minutes):** built as specified in §12.

**Running it locally:**

```bash
brew install libvoikko                 # once: Finnish base forms for search
docker compose up -d                   # database
cd backend && uv run mi serve          # API on 127.0.0.1:8000
cd frontend && pnpm dev                # app on http://127.0.0.1:5180
```

`mi status` reports text indexed without base forms, for example after upgrading to lemma search.
`mi relemmatize` fills them in from the stored text, without the LLM.

After an API change, `pnpm gen:api` in `frontend/` regenerates the TypeScript types.

### Known facts about the corpus

| | |
|---|---|
| Size | ~100–200 documents |
| Years | 2006–2026 |
| Formats | `.pdf` and legacy Word `.doc` (possibly some `.docx`) |
| Location | `data/documents/` in this project (`DOCS_ROOT`) – gitignored, never committed |
| Meeting types | Board meetings only for now; general meetings (kevät-/syyskokous) may be added later |
| Repository | <https://github.com/janimattiellonen/meeting-document-indexer> – **public** |

What this means for the plan:

- **Indexing time:** ~200 × 80 s ≈ 4.5 h for a full run with the 27B model. That's fine
  overnight, and later runs only process new or changed files.
- **`.doc` is a primary format.** `textutil` extraction from legacy Word must be tested in
  Phase 2 with real old files, not just assumed to work.
- **Older PDFs (2006–) may be scans.** Phase 2 reports how many documents have no text layer.
  If there are many, OCR moves from Phase 8 forward to right after Phase 2.
- **Board membership** comes from board meeting attendance and roles until general meeting
  minutes are added. The schema already supports general meetings, so adding them later
  needs no migration.
- **The repository is public.** Real document content must never enter git – see §14.

---

## 1. Goals

- Extract per document: meeting title/type, date, time, location, people present and absent
  (with roles), topics (agenda items) with short descriptions and decisions, overall summary.
- Answer questions like:
  - *When did the idea of renewing the club web site first come up?* → earliest matching topics.
  - *When did the board choose the t-shirt manufacturer?* → decision search.
  - *Who were the board members in 2019?* → structured query over attendance and roles.
- Always show the originating document; the document is the source of truth, extracted data
  is only a way to find it.

### Non-goals (for now)

- Multi-user access, authentication, hosting anywhere other than this machine.
- Editing documents.
- Perfect extraction. Extracted data can be wrong; the UI always links to the source.

### Hard constraints

- **Local only.** LLM, embeddings and reranker run locally. Ports are bound to `127.0.0.1`.
  No cloud APIs, no telemetry.
- **Originals are never changed.** The system never modifies, moves or deletes a file in the documents
  directory. Uploading (§12) is the one thing that writes there: it adds new files and never
  overwrites one.

---

## 2. Architecture

```
                       ┌──────────────────────────── macOS host ───────────────────────────┐
                       │                                                                    │
  documents dir      ──┼──► Indexer CLI (Python) ──┐                                        │
                       │                           │  structured extraction, embeddings    │
                       │                           ├──────────────► Ollama (native, Metal)  │
                       │   FastAPI (Python) ───────┤                 qwen3.8:27b-mlx         │
                       │     ▲   shares code with  │                 bge-m3 (embeddings)     │
                       │     │   the indexer       │                                        │
                       │     │                     └──► PostgreSQL 17 + pgvector (Docker)   │
                       │     │ /api (JSON)               127.0.0.1:5434                      │
                       │     │                                                              │
                       │   React Router 8 SPA (TypeScript) ◄── browser                      │
                       └────────────────────────────────────────────────────────────────────┘
```

- **Indexer and API are one Python package.** They share models, DB access, embedding and text
  normalisation, so a query is always embedded exactly like the indexed content.
- **Ollama runs natively**, because Docker on macOS has no GPU access (MLX would fall back to CPU).
  Containers reach it through `host.docker.internal:11434`.
- **The frontend is a static SPA** (React Router 8, `ssr: false`) that talks only to the API.

---

## 3. Tech stack

| Area | Choice | Notes |
|---|---|---|
| LLM | `qwen3.8:27b-mlx` via Ollama | Structured output via JSON schema, `think=false`, temperature 0 |
| Embeddings | `bge-m3` via Ollama (1024 dims) | Multilingual, good Finnish support |
| Reranker | `BAAI/bge-reranker-v2-m3` via `sentence-transformers` (MPS) | Phase 5; Ollama can't run cross-encoders |
| Database | PostgreSQL 17 + `pgvector` + `pg_trgm` | Docker image `pgvector/pgvector:pg17` |
| Full-text search | Postgres `finnish` config + Voikko base forms (`libvoikko`) | See §8 |
| Migrations | `dbmate`, plain SQL files | Language-agnostic, runs as a compose service |
| Backend | Python 3.13, `uv`, FastAPI, `psycopg` 3, Pydantic v2 | Hand-written SQL; search queries are too specific for an ORM |
| Document text | PyMuPDF, python-docx, macOS `textutil` (.doc/.rtf/.odt) | OCR later with `ocrmypdf` |
| CLI | `typer` | `mi index`, `mi status`, … |
| Frontend | React Router 8 (SPA mode), TypeScript strict, Vite, Tailwind, shadcn/ui | Finnish UI |
| API types | `openapi-typescript` + `openapi-fetch` | Types generated from FastAPI's OpenAPI schema |
| Quality | ruff, pyright, pytest · ESLint, Prettier, Vitest, Testing Library | |

Correction to the earlier discussion: **don't use `unaccent`** on Finnish text – it would turn
`ä`/`ö` into `a`/`o` and merge distinct words (e.g. *sää* / *saa*).

---

## 4. Repository layout

```
meeting-indexer/
├── docker-compose.yaml
├── .env.example                 # committed; .env is gitignored
├── db/
│   └── migrations/              # dbmate; the first one also creates the vector and pg_trgm extensions
├── backend/
│   ├── pyproject.toml
│   ├── src/meeting_indexer/
│   │   ├── config.py            # settings from env (pydantic-settings)
│   │   ├── extract/             # file discovery, hashing, text extraction per page
│   │   ├── llm/                 # prompts, schemas (Meeting, Topic, Person), Ollama client
│   │   ├── embed.py             # the ONE embedding function used by indexer and API
│   │   ├── people.py            # name normalisation and alias matching
│   │   ├── db/                  # connection pool, repositories (SQL)
│   │   ├── search/              # full-text, vector, hybrid (RRF), rerank
│   │   ├── indexer.py           # pipeline orchestration
│   │   ├── cli.py               # typer app: `mi …`
│   │   └── api/                 # FastAPI app and routers
│   └── tests/
├── frontend/                    # React Router 8 SPA
│   └── app/
│       ├── routes/
│       ├── api/                 # generated schema.d.ts + openapi-fetch client
│       └── components/
├── scripts/backup.sh            # pg_dump to data/backups/
├── scripts/restore.sh           # replaces the database with a dump
├── data/                        # GITIGNORED – real content lives only here
│   ├── documents/               # DOCS_ROOT: the meeting minutes
│   ├── eval/                    # golden set: hand-checked expected output
│   ├── uploads/                 # uploads not yet confirmed, one folder per batch (§12)
│   └── backups/
└── docs/PLAN.md
```

---

## 5. Docker Compose

| Service | Image / build | Ports | Notes |
|---|---|---|---|
| `db` | `pgvector/pgvector:pg17` | `127.0.0.1:5434:5432` | Named volume `pgdata`, healthcheck `pg_isready` |
| `migrate` | `ghcr.io/amacneil/dbmate` | – | Runs `dbmate up`, `depends_on: db (healthy)` |
| `api` | `backend/Dockerfile` | `127.0.0.1:8000:8000` | Profile `app`; docs dir mounted at `/docs`, read-write for uploads; `UPLOADS_ROOT` mounted at `/uploads` (§12) |
| `web` | `frontend/Dockerfile` (static build served by nginx or by FastAPI) | `127.0.0.1:5180:80` | Profile `app` |

- **Development:** only `db` and `migrate` run in Docker. API, indexer and frontend run natively
  (`uv run …`, `pnpm dev`) for a fast feedback loop. Vite (port 5180, since 5173 is used by other projects here) proxies `/api` to `localhost:8000`,
  so there's no CORS setup.
- **"Appliance" mode:** `docker compose --profile app up` runs everything except Ollama. The API
  image needs libvoikko and its Finnish dictionary (Debian: `libvoikko1`, `voikko-fi`). Inside
  compose, the API reaches the database as host `db`, so the local-host check in `config.py`
  must also accept the compose service name then.
- Ports 5432 and 5433 are already used by other containers on this machine, hence 5434.
- `.env`: `POSTGRES_*`, `DATABASE_URL`, `DOCS_ROOT` (default `./data/documents`), `UPLOADS_ROOT` (default
  `./data/uploads`, the holding folder of §12), `OLLAMA_HOST`,
  `LLM_MODEL`, `EMBED_MODEL`.

---

## 6. Data model

All document paths are stored **relative to `DOCS_ROOT`**, so they work the same on the host
and inside containers, and survive moving the folder.

```sql
documents (
  id            bigserial primary key,
  rel_path      text unique not null,
  sha256        text not null,            -- skip unchanged files
  file_type     text not null,            -- pdf, docx, doc, …
  page_count    int,
  status        text not null,            -- pending | indexed | no_text | failed
  error         text,
  extractor_version text,                 -- prompt + schema version; bump → re-extract
  llm_model     text,
  indexed_at    timestamptz
)

document_pages (
  document_id   bigint references documents on delete cascade,
  page_no       int,
  text          text,
  primary key (document_id, page_no)
)

meetings (
  id            bigserial primary key,
  document_id   bigint unique references documents on delete cascade,
  title         text not null,            -- "Hallituksen kokous 4/2026"
  meeting_type  text not null,            -- board | spring_general | autumn_general | extraordinary | other
  meeting_date  date,
  start_time    time,
  end_time      time,
  location      text,
  summary       text,
  raw_extraction jsonb not null,          -- full LLM output, for debugging and re-processing
  search_tsv    tsvector generated always as
                (to_tsvector('finnish', coalesce(title,'') || ' ' || coalesce(summary,''))) stored
)

people (
  id            bigserial primary key,
  canonical_name text unique not null
)
person_aliases (
  alias         text primary key,         -- every spelling seen, e.g. "M. Meikäläinen"
  person_id     bigint references people
)

attendance (
  meeting_id    bigint references meetings on delete cascade,
  person_id     bigint references people,
  status        text not null,            -- present | absent
  role          text,                     -- puheenjohtaja, sihteeri, …
  name_as_written text not null,
  primary key (meeting_id, person_id)
)

topics (
  id            bigserial primary key,
  meeting_id    bigint references meetings on delete cascade,
  ordinal       int not null,             -- order in the document
  item_number   text,                     -- "5", "5a" as written
  title         text not null,
  summary       text,
  decisions     text,                     -- what was decided, if anything
  page_no       int,                      -- for deep links: file.pdf#page=N
  search_tsv    tsvector generated always as (
                  setweight(to_tsvector('finnish', title), 'A') ||
                  setweight(to_tsvector('finnish', coalesce(decisions,'')), 'B') ||
                  setweight(to_tsvector('finnish', coalesce(summary,'')), 'C')) stored,
  embedding     vector(1024)
)

chunks (                                  -- raw text, so search doesn't rely only on LLM summaries
  id            bigserial primary key,
  document_id   bigint references documents on delete cascade,
  page_no       int,
  text          text not null,
  search_tsv    tsvector generated always as (to_tsvector('finnish', text)) stored,
  embedding     vector(1024)
)
```

Indexes: GIN on every `search_tsv`, HNSW (`vector_cosine_ops`) on every `embedding`,
GIN `gin_trgm_ops` on `topics.title` and `person_aliases.alias`, B-tree on `meetings.meeting_date`.

**Board members for a year** come from `attendance` of `board` meetings in that year, with roles.
"That year" means the board's term, taken from the meeting number ("1/2026"), not the meeting date:
a new board can hold its first meeting before the year starts (meeting 1/20XX can be held in
December of the previous year).
Later, general meetings (syyskokous) can also be extracted for *elected* officials, which is
more authoritative than attendance.

---

## 7. Indexing pipeline

`mi index` (default `DOCS_ROOT`) runs these steps for each file:

1. **Discover** supported files and skip Office lock files (`~$…`).
2. **Hash** the file. Skip it if `sha256`, `extractor_version` and the model are unchanged
   (`--force` overrides). Failed and timed-out documents are *not* retried automatically; see
   "Limits and failures" below.
3. **Extract text per page.** Pages are kept separate so topics can be linked to a page. If
   there's no text layer, set `status = no_text` (OCR comes in Phase 8).
4. **LLM extraction** with the Pydantic schema as `format`. Page markers (`[sivu 2]`) are
   included in the prompt text. The model reads from where the minutes start (§12 "Detection"), so
   the signers on an e-signing cover page aren't taken for attendees. Every page is still stored. The context window grows with the document (8k–64k tokens).
   A longer document fails with a clear error instead of being cut off silently; splitting it
   into sections is only worth building if that ever happens.
   - **Output is capped at 8,192 tokens, with a 15-minute timeout.** In Phase 2 the model once
     emitted filler endlessly (a failure mode of format-constrained output). With the cap, that
     fails one document instead of hanging the run.
   - **The model is asked for as little structure as possible.** A separate item-number field is
     what triggered the endless filler. The model copies titles as written ("5. Otsikko"), and
     code splits off the number and strips the association letterhead from the meeting title.
5. **Validate and repair.** Parse the date, and fall back to the first date on the page where the
   minutes start when the model gives none or something implausible. Minutes uploaded from the web
   app use the values confirmed there instead (§12 "Confirmed values win"). Check that topic titles actually appear in the
   text (fuzzy match), and assign `page_no` by that match instead of trusting the model.
6. **People.** Match each name to `person_aliases`: exactly first (ignoring case), then by name key
   (word order, case, punctuation, hyphens and nicknames ignored), then with trigram similarity
   ≥ 0.8. The key step is for names of two or more words: a single word (a first name alone) is
   never matched by key. Unmatched names create a new person.
   - The threshold is deliberately conservative. A one-letter typo (*Meikäläinen* /
     *Meikälainen*) scores 0.70, but two different people (*Mikko* / *Mika Virtanen*) score 0.71,
     so no threshold separates them.
   - Wrongly merging two people is worse than one person having two spellings, which
     `mi people merge` fixes by hand (Phase 6).
7. **Embed** topics (title, decisions and summary) and chunks with `embed.py` (Phase 5), before the
   write transaction. If it fails, the document is stored without vectors for `mi embed` to fill in
   (§8 "Semantic search").
8. **Write** everything for the document in one transaction: delete the old rows, insert the new ones.
   Connections use autocommit, so each document's transaction commits on its own. Otherwise
   psycopg's implicit transaction would hold every document until the run ends.

- Progress is shown with the elapsed time per document and an estimated time remaining.
  At ~90 s/document, a few hundred documents is an overnight job.

### Limits and failures

One document must never hold up a run, and nothing a run skips may go unrecorded.

- **Hard time limit per document: 10 minutes by default** (`DOC_TIME_LIMIT_SECONDS`, or
  `mi index --time-limit N`). Reading the file and the LLM extraction run in a worker process
  (`limits.py`), which is killed when the limit is reached. That holds whichever step hangs,
  including C code such as PyMuPDF. When the worker is killed, Ollama cancels the request too
  ("Request terminated … context canceled" in its log), so nothing keeps generating in the
  background. 10 minutes is ~6× a normal document and covers the longest legitimate generation
  (the 8,192-token output cap at ~21 tokens/s ≈ 7 min).
- **A document that fails or times out is recorded and the run continues.** Its row gets status
  `failed` or `timed_out`, the error, the attempt count, the time of the last attempt and how
  long it took. Any earlier extraction of the document is kept.
- **No automatic retries.** Retrying would spend the full limit on the same file on every run.
  Failed and timed-out documents are retried when the file changes, with
  `mi index --retry-failed`, or with `mi reindex <path>`.
- **The run stops only for problems that aren't about one file:**
  - Ollama doesn't respond after a failure, or
  - 3 documents in a row fail (`MAX_CONSECUTIVE_FAILURES`), which points at the system.

  Without this, a hung Ollama would cost the full limit for every remaining document.
- **One run at a time.** `mi index`, `mi reindex` and the web app's indexing (§12) hold a Postgres
  advisory lock for the whole run. `mi index` refuses to start while another run holds it.
- **The gaps are always visible:**
  - Every file is registered as `pending` before processing starts, so files a stopped or
    crashed run never reached stay listed.
  - `mi status` lists pending, timed-out, failed and scanned documents. It also compares the
    disk with the database: files not registered yet, files changed since indexing, and files
    that are gone from disk.
- **Every run writes a log file** to `data/logs/index-<time>.log` (`LOGS_ROOT`, gitignored; the
  time is to the microsecond, so every run has its own file). It records each document's outcome,
  full error tracebacks (including those from the worker process), and the names of documents not
  reached if the run stopped.
- Other commands: `mi status` (counts per status, lists failed and scanned documents),
  `mi reindex <path>`, `mi show <path>` (prints one document's extraction), and
  `mi people list|suggest|merge|rename`, `mi board <year>` and `mi refresh` (Phase 6).

---

## 8. Search

- **Full-text (built, `search/`):**
  - Each query word (letters, digits and inner hyphens, at least two characters) matches in any
    of three ways:
    - by its **Voikko base form**, against the base forms and compound parts stored in `lemma_tsv`
      (see the next point);
    - as a prefix **stemmed** by Postgres (`to_tsquery('finnish', 'word:*')`);
    - as a prefix **as typed** (`simple`). The stemmer turns *verkko* into *verko*, which is not a
      prefix of *verkkosivut*. This also covers names Voikko doesn't know (*Kvarnbäck* → *Kvarnbäckin*).
  - All words must match. Finnish stopwords (*ja*, *on*) are dropped, because the index leaves
    them out.
  - There are no search operators: `OR`, quotes and a leading `-` are read as ordinary words.
    `websearch_to_tsquery` would interpret them, but it can't match prefixes.
  - Searches `topics` (title, summary, decisions) and `chunks` (the raw text), ranked with
    `ts_rank_cd`; a match in the raw text counts half. `meetings.search_tsv` (meeting title and
    summary) is not queried yet.
- **Voikko base forms (`search/lemmas.py`):**
  - **Why:** the Snowball `finnish` stemmer, found in Phase 1, handles regular endings
    (*verkkosivut* = *verkkosivuilla*) but misses stem changes and consonant gradation:
    *hallitus* ≠ *hallituksen*, *kokous* ≠ *kokouksessa*, *kisa* ≠ *kisoille*,
    *paita* ≠ *paitoja*. Voikko (`libvoikko`, a local Finnish morphological analyser) gives the
    base form of each word.
  - **Documents** are indexed with base forms *and* compound parts:
    *seuramestaruuskisoille* → *seuramestaruuskisa*, *seura*, *mestaruus*, *kisa*;
    *kotisivu-uudistus* → also *kotisivu*, *uudistus*, *koti*, *sivu*.
    Derived words are not split (*luettava* doesn't give *lukea*).
  - **Queries** use base forms only, so *kotisivut* finds *kotisivu* but not every *koti*.
  - **Storage:** `topics.lemma_tsv` and `chunks.lemma_tsv` (`simple` config, the same weights as
    `search_tsv`), filled by the indexer, and by `mi relemmatize` for text stored earlier.
    Searches run against `search_tsv || lemma_tsv`, with a GIN index on that expression.
  - **Without Voikko** the API keeps working: search logs a warning, leaves out the base-form
    alternative and matches by the two prefix ways only. Indexing (`mi index`, `mi reindex`) and
    `mi relemmatize` refuse to start instead, since they would store text without base forms.
  - **Highlighting** is done in Python (`search/highlight.py`) with the same rules, because
    `ts_headline` only knows Postgres' stemming and wouldn't mark *hallituksen* for *hallitus*.
  - **Tested on the 4 real documents:** *hallitus*, *kokous* and *kisa* each went from 0 to 4
    matching meetings.
  - **Still missed:** synonyms and related wording (*nettisivut* ↔ *kotisivu-uudistus*), which
    embeddings (Phase 5) cover.
- **Semantic, hybrid and reranking (Phase 5):** see "Semantic search" below.
- **Filters:** date range / year, meeting type, person (attended), has-decision.
- **Sort:** relevance (default) or **date ascending**, which answers "when did this first come up".
- Each hit returns the meeting, the matching topic with a highlighted snippet, the page number and
  a document link.

### Semantic search (Phase 5)

Full-text search finds the query's words in any inflected form, but not other wording for the same
thing: *nettisivut* doesn't find *kotisivu-uudistus*. Semantic search compares meanings instead.
`bge-m3` turns the query and every agenda item and text chunk into a vector (an embedding), and the
nearest ones match.

**Measured** with `bge-m3` in Ollama, on the 1,559 agenda items and 393 text chunks indexed now:

- **Speed:** embedding all of them takes 37 s. A query takes 30–120 ms with the model loaded, and
  1.4 s if Ollama has to load it first. The vectors are normalized, so cosine similarity is their
  dot product.
- **Unrelated queries score low:** *qwertyuiop*, *avaruusraketin laukaisu* and *pizzan resepti*
  score at most 0.40 against any item. Queries about real subjects score 0.49–0.71 for their best
  item.
- **The number of close items varies a lot by query:** *jäsenmaksun korotus* has 192 items at 0.50
  or more, *nettisivut* 20, and *t-paidat* none (its best is 0.49; full-text search finds it). So a
  fixed similarity threshold only screens out unrelated queries. The number of results is bounded
  separately, and judging relevance is the reranker's job.

**Principles:**

- **Meaning adds to word matches and never hides one.** Every meeting that full-text search finds
  stays in the results. Matches found only by meaning are added if they pass the cutoffs below.
- **Search keeps working without Ollama.** If the query can't be embedded within 10 s, search uses
  full-text only and logs a warning, as it does without Voikko. The response says so
  (`semantic: false`), and the search page tells the user.
- **One embedding function**, `embed.py`, for indexing and for queries (§2).
- **Each stored vector records its model** (`embedding_model`), since vectors from different models
  can't be compared. Search uses only vectors from `EMBED_MODEL`, and `mi status` reports the rest.

**Embedding (pipeline step 7):**

- An agenda item is embedded as its title, decision and description, one per line. A chunk is
  embedded as stored: at most 3,000 characters, about 900 tokens, well within bge-m3's 8,192.
- It runs in the indexing process after the analysis and before the write transaction, so no
  transaction waits on it. It takes under a second per document.
- **If embedding fails, the document is stored without vectors** and the run continues, with a
  warning in the log and in the document's result. A 90-second LLM extraction isn't thrown away
  for a step that `mi embed` redoes in seconds.
- `mi embed` embeds the agenda items and chunks that have no vector from `EMBED_MODEL`, without the
  LLM. `--all` re-embeds everything. The whole corpus takes under a minute.
- `mi status` reports items and chunks without a vector from `EMBED_MODEL` and says to run
  `mi embed`, as it does for missing base forms.
- The columns hold 1,024 dimensions. A model with a different size is refused with a clear error;
  switching to one needs a migration.

**Hybrid search:**

- **Four ranked lists,** each with the search filters applied:
  1. agenda items that match the words, ranked by `ts_rank_cd` (as now);
  2. text chunks that match the words;
  3. the 50 agenda items nearest the query;
  4. the 20 text chunks nearest the query.
- **Cutoffs for lists 3 and 4:** an item's similarity must be at least 0.45, and within 0.05 of the
  query's best item. A cutoff relative to the best item follows how each query's scores spread.
  These are starting values, tuned with the regression queries (§13).
- **Reciprocal Rank Fusion by meeting:** in each list, a meeting ranks by its best item. Its score
  is the sum of weight / (60 + rank) over the four lists. The chunk lists weigh half, as text
  matches do now.
- Up to 50 meetings, as now. Sorting by date sorts the same meetings.
- Nearest-neighbour queries with filters use pgvector's iterative index scan
  (`hnsw.iterative_scan`), so a filter can't leave a list short.
- **Each agenda item and text snippet says how it matched:** `match: "words"`, highlighted as now,
  or `match: "meaning"`, with no highlights and the start of the text as the snippet. An item found
  both ways is `words`.
- A meeting shows its agenda items that match the words or the meaning, in document order. Text
  snippets are shown only when no agenda item is, as now.

**Reranker:**

- `BAAI/bge-reranker-v2-m3`, a cross-encoder run with `sentence-transformers` on the GPU (MPS),
  reads the query together with each candidate item and scores how well the item matches it.
- **The candidates are the 50 items with the best fusion scores.** An item's score is computed like
  a meeting's, from its own ranks in the lists it is in.
- **Relevance order** follows each meeting's best reranker score. Meetings found by words with no
  item among the candidates follow, in fusion order.
- **Items found only by meaning are dropped** if they score below a cutoff or aren't among the
  candidates. Word matches are reordered but never dropped.
- The API loads the model on the first search. If it can't be loaded, search uses the hybrid order
  and logs a warning.
- **It needs a download:** the model (about 2.3 GB from Hugging Face), `torch` and
  `sentence-transformers`. After the first download, `HF_HUB_OFFLINE=1` (§14) keeps it from
  contacting Hugging Face again.
- **It stays only if it helps.** The step reports the regression queries with and without it.
  Setting `RERANK_MODEL` empty turns it off.

**Search page:**

- An agenda item found by meaning shows the label "aiheeltaan lähellä" in place of highlights, so
  it's clear why it's listed when none of the search words appear in it.
- With `semantic: false`, a line above the results says: "Merkityshaku ei ole nyt käytössä, joten
  tulokset löytyivät vain hakusanoilla."
- The introduction adds that search also finds other wording: *nettisivut* also finds
  *kotisivu-uudistus*.

**Order of work.** Each step is usable on its own:

1. Embeddings: `embed.py`, pipeline step 7, the `embedding_model` columns, `mi embed` and
   `mi status`. Search doesn't change yet.
2. Hybrid search: the four lists and the fusion, `match` and `semantic` in the API, the search page,
   the regression queries and `mi eval-search` (§13), which compares word and hybrid search.
3. The reranker, measured against step 2 with the regression queries. The download is approved
   before this step starts.

---

## 9. API (FastAPI)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/search?q=&year_from=&year_to=&type=&person=&sort=` | Hybrid search, grouped by meeting |
| GET | `/api/meetings?year=&type=` | Meeting list (timeline) |
| GET | `/api/meetings/{id}` | Full meeting: attendance, topics, summary |
| GET | `/api/documents/{id}/file` | Streams the original file (`inline`; path must resolve inside `DOCS_ROOT`) |
| GET | `/api/people?q=` | People with attendance counts |
| GET | `/api/people/{id}` | Person: roles by year, meetings attended |
| GET | `/api/boards` | The years with board meetings |
| GET | `/api/boards/{year}` | Board members and roles for a year |
| POST | `/api/ask` | Question → answer with cited topics (Phase 7) |
| POST, GET, PATCH, DELETE | `/api/uploads…` | Upload minutes, check them in a preview, file and index them (Phase 9, §12) |

- Built so far: `/api/search` with `q` (1–200 characters), `year_from`/`year_to` (1900–2999),
  `type` and `sort` (`relevance`, `oldest`, `newest`), full-text only; `/api/meetings` without
  filters; `/api/meetings/{id}`; `/api/documents/{id}/file`; `/api/people`, `/api/people/{id}`,
  `/api/boards` and `/api/boards/{year}`; and `/api/uploads` except the confirmation (§12). The
  `person` search filter isn't built.
- Phase 5 adds `semantic` to the search response and `match` to each agenda item and text snippet
  (§8 "Semantic search").
- The API binds to `127.0.0.1` only.
- The OpenAPI schema is exported to `frontend/app/api/schema.d.ts` with a `pnpm gen:api` script.

---

## 10. Frontend (React Router 8 SPA)

| Route | Content |
|---|---|
| `/` | Search box and filters. Results are grouped by meeting (date, title, matching topics with highlights, "Avaa pöytäkirja" link). All state lives in the URL, with Finnish parameter names (`?q=…&alkaen=…&asti=…&jarjestys=…`) |
| `/kokoukset` | Timeline of meetings by year |
| `/kokoukset/:id` | Meeting details, with the PDF shown next to them (iframe `#page=N`) |
| `/henkilot`, `/henkilot/:id` | People, and each person's roles and attendance over time |
| `/hallitus/:vuosi` | The board for a given year |
| `/lisaa`, `/lisaa/:batchId` | Uploading minutes: the upload, the preview and the indexing progress of a batch (Phase 9, §12) |
| `/kysy` | Q&A: the answer, plus cards linking to the source documents (Phase 7) |

- Data comes through `clientLoader` with the typed `openapi-fetch` client, so there's no extra
  state library.
- The UI is in Finnish. Clicking any topic opens the original document at the right page.

---

## 11. Q&A (Phase 7)

1. Hybrid search with reranking returns the top ~10 topics and chunks.
2. Qwen gets the question and the numbered sources, and must answer **only** from them and
   cite source numbers. If the sources don't answer the question, it says so.
3. The API checks that every citation refers to a provided source and drops anything that doesn't.
4. The UI shows the answer with citation links. Sources are always listed, so the document stays
   the source of truth.

---

## 12. Uploading minutes (Phase 9)

New minutes are added from the web app, instead of by copying files into `data/documents/` and
running `mi index`. The app reads each file and proposes a title and a place in the folder. It
shows the proposals next to the PDF for checking, and after confirmation it files the documents and
indexes them in the background.

**Scope:** PDFs only, one or more per upload. Uploading only adds documents. It doesn't replace or
update a file, and it doesn't rename existing files or change existing titles.

### Flow

1. **Upload.** "Lisää pöytäkirjoja" (`/lisaa`) takes one or more PDFs. They go to a holding folder,
   `UPLOADS_ROOT/<batch>/` (default `data/uploads/`), never straight into `DOCS_ROOT`, because `mi index` picks up everything
   there.
2. **Detect.** For each file, the server reads the text and proposes the kind, number and date from
   page 1 (see "Detection" below). Reading runs in the time-limited worker of `limits.py`, 30 s per
   file. There is no LLM in this step, so it takes about a second per file and the preview is ready
   right after the upload.
3. **Preview.** The files are listed with the PDF of the selected one next to them, like the meeting
   page. You can change the kind, number and date, mark a board meeting as the organizing meeting,
   or remove a file. Every change goes to the server, which recomputes the title, the path and the
   warnings. The naming rules exist only in Python.
   - **A field is saved as it changes:** a choice or checkbox at once, a typed date or number on
     leaving the field or pressing Enter. The page then reloads the whole batch, because one file's
     change can clear another's warning or move its suggested number.
   - **Each field shows where its value came from:** "tunnistettu" while it still has the value read
     from the file, "ehdotus" for a proposed number.
   - **Each file is marked Valmis, Ohitetaan or Korjattavaa.** Ohitetaan wins over Korjattavaa,
     because a skipped file is left out whatever its fields say.
4. **Confirm.** "Tallenna ja indeksoi" files every ready document under its path, stores the
   confirmed values and queues the batch for indexing. Duplicates are left out.
5. **Index in the background.** The API indexes the filed documents one at a time with the normal
   pipeline (§7). The batch's page (`/lisaa/:batchId`) shows each file's progress. You can leave it
   and come back. If indexing stops, the page says why and can queue the batch again.

### Detection

Measured on the 126 indexed documents, using page 1 alone and no LLM:

| | |
|---|---|
| The type is stated in the header | 126/126 |
| A date is found on page 1 | 126/126, the same as the LLM's date in 120 |
| Board meetings with a number (`4/2026`) | 83/88 |
| The computed year is the year folder the file was filed under by hand | 119/122 |

So about 1 file in 20 needs a correction, which is what the preview is for.

- **The page read is where the minutes start:** the first of the first three pages whose header names
  a meeting, or page 1 if none does. E-signed minutes start with the signing service's cover page,
  which lists the signers and their signing times and has the document's title below them, outside the
  header. Every indexed document names its meeting in page 1's header, so for them it is page 1.
  `mi index` and `mi refresh` read the type, number and date from the same page, and the model
  reads the minutes from it on (§7).
- **Kind:** `normalize.meeting_type_in` on the header. A board meeting whose header says
  *ylimääräinen* is an extraordinary board meeting.
- **Organizing meeting:** the header says *järjestäytymiskokous*, or it is meeting 1 held from
  September on, before its term starts. The second rule is needed because the organizing meetings of
  2024–2026 never use the word; only their folder names do. The new board's first meeting is by
  definition its organizing meeting.
- **Date:** `normalize.first_date_in_text` on that page.
- **Number,** regular board meetings only: `normalize.MEETING_NUMBER` in the header, as `4/2026`.
  The year in it is the board's term, which must be the date's year or the next one. Without a
  number, the next free one in the term is proposed and marked as a suggestion. That is the highest
  number taken in the term plus one. A number is taken when it is in `meetings`, in
  `confirmed_meetings` (a filed file that is still `pending` has no row in `meetings` yet) or on a
  file earlier in the batch. The term of a file without a number is the year of its date. A file marked
  organizing gets `1/<term>`, where the term is the year after the date's from September on (as in the
  rule above) and the date's year otherwise.
- **Only meeting 1 can be the organizing meeting.** The mark is valid for a board meeting numbered
  `1/<term>`, and any other number with it is an error that blocks the confirmation. Marking a file
  organizing doesn't change a number read from the file or typed in; it only fills in `1/<term>` when
  the number is empty or a suggestion.
- **A suggested number follows the fields** until a number is typed in. Changing the date or the
  organizing mark, or making a file without a number a regular board meeting, proposes the next free
  number again, so a corrected date doesn't leave a number from the wrong term behind.
- **No text layer** (a scan): nothing is detected, and you fill in the fields. The document is filed
  and recorded as `no_text`, as today. Its confirmed values are stored for when OCR exists.
- **A file can be saved** once it has a kind and a date, and a regular board meeting also needs a
  number. Files still missing a field block the confirmation until they are fixed or removed.
  Skipped files don't block it.

### Titles and paths

New documents follow one convention. Existing titles and file names stay as they are.

| Kind | Title | Path under `DOCS_ROOT` |
|---|---|---|
| Board meeting | Hallituksen kokous 4/2026 | `2026/4-2026/4_2026 Pöytäkirja.pdf` |
| Board meeting, organizing | Hallituksen kokous 1/2026 | `2026/1-2026 (järjestäytymiskokous)/1_2026 Järjestäytymiskokous pöytäkirja.pdf` |
| Extraordinary board meeting | Ylimääräinen hallituksen kokous | `2026/Ylimääräinen hallituksen kokous 15.3.2026/Pöytäkirja.pdf` |
| Spring general meeting | Yhdistyksen kevätkokous 2026 | `2026/Kevätkokous 2026/Kevätkokouksen 2026 pöytäkirja.pdf` |
| Autumn general meeting | Yhdistyksen syyskokous 2026 | `2026/Syyskokous 2026/Syyskokouksen 2026 pöytäkirja.pdf` |
| Extraordinary general meeting | Ylimääräinen yhdistyksen kokous | `2026/Ylimääräinen yhdistyksen kokous 20.9.2026/Pöytäkirja.pdf` |

- **The year** is the board's term for numbered board meetings (`1/2026` can be held in December
  2025), and the year of the date for the rest.
- **Extraordinary meetings have no number.** The date in the folder name keeps them apart, written
  `d.m.yyyy` without leading zeros.
- **Stored types:** both board kinds are stored as `board`, so the board pages count them. The others
  are `spring_general`, `autumn_general` and `extraordinary`. Kind `other` can't be uploaded.
- **The title isn't typed;** it follows from the kind, number and date. The code builds it rather
  than the LLM, whose titles don't follow the convention for general meetings: it calls the spring
  meeting "Kevätkokouksen pöytäkirja" every year since 2019.
- **Paths are built only from these fields,** never from the uploaded file name. That name is kept
  for display only.

### Duplicates are skipped with a warning

A file is left out, with a warning in the preview, when:

- **the same file has been uploaded or indexed before:** its sha256 is in `documents`, or in
  `confirmed_meetings`, or appears earlier in the batch. `confirmed_meetings` catches a file filed
  by an earlier upload that is still waiting to be indexed, since a pending document has no hash in
  `documents` yet;
- **the same meeting is already indexed.** That means a board meeting with the same number, a spring
  or autumn meeting of the same year, or an extraordinary meeting of the same kind on the same date.
  An extraordinary board meeting is stored as type `board` with no number, so it matches on type
  `board`, no number and the same date. The meeting can be in `meetings` or only in
  `confirmed_meetings`, when it was filed by an earlier upload and is still `pending`. This is the
  same idea as `db.SAME_MINUTES` (type, date, number), with one intended difference: a spring or
  autumn meeting is matched by year, not date, because the association holds each once a year and a
  misread date shouldn't let a second copy through.
  The warning links to that meeting. Different exports of the same minutes have different bytes
  (3 of the 4 loose 2026 files at the top of `data/documents/`), so the hash alone doesn't catch
  them;
- another file in the batch resolves to the same meeting;
- a file already exists at the target path.

The checks run with the upload itself, so the warnings are there when the preview opens. They run
again on every change, so correcting a misread number can clear a warning, and once more at
confirmation.

A file that is also in another batch still in preview gets a warning with a link to that batch, but
isn't skipped. Whichever batch is confirmed first files it, and the other skips it at confirmation.

### Confirmed values win

The values confirmed in the preview go into `confirmed_meetings`, keyed by the file's sha256 so they
follow the content even if the file is later moved. They replace what the pipeline would compute:

- **Indexing** (`indexer.store`) uses the confirmed title, type, number, term year and date instead of
  the LLM's and `classify_meeting`'s. If the LLM read a different date, that is logged as a warning.
- **`mi reindex` and an `EXTRACTOR_VERSION` bump** keep them, because they index through the same
  code. **`mi refresh`** leaves confirmed meetings out when it reclassifies meetings from their text.

### Filing

- **The checks run once more first,** so a file indexed, or filed by another batch, since the preview
  loaded is left out. A file that isn't left out but still needs fixing refuses the whole confirmation.
- **One confirmation at a time.** A Postgres advisory lock serializes them, so two batches with the
  same file or meeting can't both file it: the second sees the first's `confirmed_meetings` and skips.
- **Existing files are never overwritten, moved or deleted.** Each file is written with an exclusive
  create. If the target already exists, that file is skipped with a warning; it never replaces the
  existing one.
- **All or nothing.** The files are copied inside the transaction that records them. If anything
  fails, the files already copied are deleted, so `mi index` never finds a file without its
  confirmed values.
- **Each filed document is registered as `pending`,** so `mi status` lists it until it is indexed.
- **Staged files are deleted** once the batch is confirmed, those left out included.
- **Ollama and Voikko aren't checked.** Copying files needs neither. The check belongs to background
  indexing, before the worker starts a batch.

### Background indexing

- **One worker thread in the API** (`background.IndexWorker`) indexes confirmed batches one at a
  time, in the order they were saved. It uses `indexer.index_paths`, with the per-document time limit
  and the failure rules of §7, and writes a run log to `data/logs/` like `mi index`. A batch
  stopped by the Voikko or Ollama pre-check writes none.
- **Before starting a batch,** the worker checks that Voikko is installed and Ollama responds. If
  either doesn't, the batch isn't started, and its page says which.
- **Only one indexing run at a time on the machine.** The worker, `mi index` and `mi reindex` take a
  session-level Postgres advisory lock (`indexer.RUN_LOCK`) for the whole run. A batch waits while
  the CLI holds it, trying again every 5 s, and its page says so. `mi index` refuses to start while
  the web app holds it. Without the lock, two runs could process the same file and load the model
  twice.
- **What the worker is doing is kept in memory:** the batches it has queued, is running or has
  stopped, and the file being indexed. Everything else comes from `documents`.
- **Stop reasons:** Ollama not responding (before the batch, or after a failure during it), Voikko
  missing, `MAX_CONSECUTIVE_FAILURES` documents in a row failing, or an unexpected error, which
  `mi serve` prints.
- **If `mi serve` stops mid-run,** the files are already filed and registered as `pending`. Runs
  aren't resumed automatically. A confirmed batch counts as interrupted when it still has pending
  documents that the worker is neither running nor has queued. A batch saved before indexing from the
  app existed counts the same.
- **Queuing a batch again** ("Jatka indeksointia") indexes its pending files and retries those that
  failed or timed out. It's offered for a batch that stopped or was interrupted, and, as "Yritä
  uudelleen", for a finished batch with failed files. `mi index` also finishes a batch's files.

### Batch page

Once confirmed, `/lisaa/:batchId` shows each file as saved, with its path and the filed PDF, or as
left out, with the warnings that left it out, as they were at confirmation. The fields can't be
changed any more.

Each filed file also shows how far its indexing has got: waiting, indexing (with the elapsed time),
indexed (with how long it took and a link to the meeting), no text, failed (with the error) or timed
out. The header says how the batch is going: queued, waiting for `mi index`, running (with the files
done and the time left), stopped (with the reason), interrupted, or done. The time left is estimated
from the average time of the batch's files indexed so far, or at 90 s per document before the first.
The page reloads the batch every 5 s while the worker has it.

`/lisaa` lists recent batches, so an earlier one can be opened again. An unconfirmed batch can be
discarded ("Hylkää lisäys") on its page, after a confirmation on the page itself. Unconfirmed batches
uploaded more than 7 days ago are deleted with their staged files when the API starts
(`batches.delete_old_unconfirmed`). If the database isn't running then, the API starts anyway and
deletes them at the next start.

### API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/uploads` | Upload PDFs (multipart). Returns the batch with the proposals |
| GET | `/api/uploads` | Recent batches |
| GET | `/api/uploads/{batch}` | The files with their fields, titles, paths and warnings; after confirmation, the indexing status |
| GET | `/api/uploads/{batch}/files/{file}/pdf` | The staged PDF in preview, the filed one once confirmed |
| PATCH | `/api/uploads/{batch}/files/{file}` | Change the kind, number, organizing mark or date. Returns the recomputed file |
| DELETE | `/api/uploads/{batch}/files/{file}` | Remove a file from the batch |
| POST | `/api/uploads/{batch}/confirm` | File the ready documents, register them as pending and queue them for indexing |
| POST | `/api/uploads/{batch}/index` | Queue a confirmed batch again: its pending files, and those that failed or timed out |
| DELETE | `/api/uploads/{batch}` | Discard an unconfirmed batch |

- **An upload must start with `%PDF-`** and be at most 50 MB. FastAPI needs the `python-multipart`
  package to accept uploads.
- **A PATCH sends only the fields that changed.** A field left out keeps its value, and `null` clears
  it. Sending `number` marks it as typed in, so it stops following the date as a suggestion. No field
  of `FileChanges` has a default in the schema: a default makes the generated TypeScript type require
  the field, and resending a value the app read earlier can undo a change it made a moment ago.
- **The confirmation answers 409** if the batch has already been confirmed, and **422** with the ids
  of the files that need fixing; nothing is filed then.
  It also answers 409, with the ids, if a file to be filed has lost its staged copy; removing that file
  lets the rest be confirmed.
- **Queuing a batch again answers 409** for a batch in preview. It changes nothing for a batch that is
  queued or running, or that has nothing left to index.
- **Requests that change something need a custom header** (`X-Meeting-Indexer: 1`), which the app
  always sends. Without it, any web page open in the same browser could post to `127.0.0.1:8000`.
  With it, the browser has to ask the API's permission first, and the API never gives it. The app is
  local and has no login, and this is its only protection.

### Data model

```sql
upload_batches (
  id             uuid primary key,          -- also the name of the holding folder
  created_at     timestamptz not null,
  confirmed_at   timestamptz                -- null while in preview
)

upload_files (                              -- removing a file from a batch deletes its row
  id             bigserial primary key,
  batch_id       uuid references upload_batches on delete cascade,
  original_name  text not null,             -- for display only, never part of a path
  sha256         text not null,
  page_count     int,
  kind           text,                      -- board | board_extraordinary | spring_general | autumn_general | extraordinary
  organizing     boolean not null default false,
  meeting_number text,                      -- "4/2026", regular board meetings only
  number_suggested boolean not null default false,  -- the number is the proposed next one, not read or typed
  meeting_date   date,
  detected       jsonb not null,            -- what detection found, to mark fields as detected or suggested
  rel_path       text,                      -- where it was filed, set at confirmation
  skipped        jsonb                      -- the warnings that left it out, at confirmation
)

confirmed_meetings (
  sha256         text primary key,
  title          text not null,
  meeting_type   text not null,
  meeting_number text,                      -- "4/2026", as in meetings
  term_year      int not null,
  meeting_date   date not null,
  confirmed_at   timestamptz not null
)
```

### Order of work

Each step is usable on its own:

1. Detection and the naming rules, as pure functions, with tests for every kind. ✅
2. Upload and preview: the tables, the API and the `/lisaa` pages. Nothing is written to `DOCS_ROOT`
   yet. Until step 3, the batch page says that saving and indexing aren't available yet. ✅
3. Confirmation: filing, and `confirmed_meetings` used by indexing and `mi refresh`. Indexing and
   `mi refresh` also read from where the minutes start, as detection does (§12 "Detection"), so
   e-signed minutes are read from the page after the cover page. Afterwards the page says to run
   `mi index`. ✅
4. Background indexing, the lock and the batch page's progress. ✅
5. Deleting old unconfirmed batches. ✅

---

## 13. Quality and testing

- **Golden set:** hand-check the output for 8–10 representative documents (spread across
  2006–2026, both `.pdf` and `.doc`). The golden files contain real names and content, so they
  live in `data/eval/` and are never committed. `mi eval` reports per-field accuracy:
  date, location, attendees (precision and recall), topic count, topic titles. Run it whenever
  prompts, schemas or models change. It is also how we compare speed against accuracy for a
  smaller model. `mi eval --init <document>` writes a draft from the current extraction, to be
  corrected by hand against the document.
- **Backend:** pytest unit tests for text extraction, date and name normalisation, and RRF
  merging. Integration tests against a throwaway Postgres (a compose test profile) for
  migrations, repositories and search ranking on a small fixture set. The LLM is mocked except
  in the eval.
- **Frontend:** Vitest + Testing Library for components and loaders, with a mocked API.
- **Search relevance:** a small list of queries with expected meetings (e.g. *nettisivut*,
  *t-paidat*, *hallitus 2019*), checked as a regression test (Phase 5):
  - **The queries are real content,** so they live in `data/eval/search.toml`, gitignored like the
    golden set. Each query lists the documents that must be among its first results (10 by default)
    and why it is there: other wording, a compound word, an inflected form or a name. Documents are
    named by their path under `DOCS_ROOT`, which survives reindexing, unlike meeting ids. A query
    can instead expect no results, like *qwertyuiop*.
  - `mi eval-search` runs every query with words only, hybrid, and reranked once the reranker
    exists. It prints the rank of each expected document in each, so a change shows what it gains
    and what it loses.
  - Synthetic versions of the cases go into pytest, with a fake embedding function in place of
    Ollama.

---

## 14. Privacy and security checklist

- Every published port uses the `127.0.0.1:` prefix, including Postgres, the API and the web app.
- `OLLAMA_HOST` must point to localhost. The config refuses to start if it doesn't.
- `HF_HUB_OFFLINE=1` is set after the reranker model has been downloaded once.
- The documents directory is mounted `:ro`, except for the API, which adds uploaded files to it (§12).
  The file endpoints reject paths outside `DOCS_ROOT` and `UPLOADS_ROOT` (resolves
  symlinks, blocks `..`).
- **The GitHub repository is public**, so nothing derived from real documents may be committed.
  `.gitignore` covers `data/`, all document file types, `.env`, database dumps and
  `index.html`/`scrap.txt` (earlier experiments containing real content). Test fixtures under
  `**/tests/fixtures/` are allowed but must be **synthetic** documents with invented names.
- A pre-commit hook adds a second safety net. It rejects staged document files outside
  `tests/fixtures/`, anything under `data/`, and files containing names from a local
  (gitignored) list of known members.
- Code, prompts and docs must not contain real member names or meeting details. Examples in
  prompts and docs use invented names.
- Some minutes carry confidential attachments (e.g. removed members). They are indexed like any
  other text but stay in the local database. An exclude list in the config can skip files.
- `scripts/backup.sh` dumps the database with `pg_dump` (run in the `db` container) to
  `data/backups/`, and `scripts/restore.sh` replaces the database with a dump. Dumps hold real
  content, and `.gitignore` covers both `data/` and `*.dump`. Most of the database can be rebuilt
  from the documents, but people merges and renames (§7) and the values confirmed in the upload
  preview (§12) exist only in the database, so backups are needed.

---

## 15. Phases

Each phase ends with something usable and a clear check that it works.

| # | Phase | Deliverable | Done when |
|---|---|---|---|
| 0 | Proof of concept ✅ | `poc.py` prints extracted data | Example document extracted correctly |
| 1 | Foundation ✅ | Repo restructure, pre-commit guard, compose (`db`, `migrate`), first migration, config, `mi --help` | `docker compose up` gives a migrated DB on 5434; `mi status` connects; committing a file from `data/` is blocked |
| 2 | Persisted indexing ✅ | Pipeline steps 1–6 and 8 (no embeddings yet), `mi index/status/reindex`, golden-set eval | A full real folder indexes, including old `.doc` files; re-running skips unchanged files; eval report produced; count of scanned documents known |
| 3 | Search API ✅ | Full-text search, filters, sort by date, meetings, documents and board endpoints | A search for a word from a known document returns that meeting with a working page link |
| 4 | Frontend MVP ✅ | Search page, meeting page with PDF, meeting timeline | Finding and opening a document by search works end to end in the browser |
| 5 | Semantic search | Embeddings (step 7), hybrid RRF, reranker | Relevance regression queries pass, including synonym / compound cases |
| 6 | People and boards ✅ | Alias matching, `mi people merge`, person and board pages | "Who was on the board in year X" is correct for a couple of checked years |
| 7 | Q&A | `/api/ask` with citations, `/kysy` page | Answers cite real sources; says "not found" when appropriate |
| 8 | Hardening | OCR (`ocrmypdf`), `app` compose profile, backups ✅ | Scanned PDFs are searchable; `docker compose --profile app up` runs the full system |
| 9 | Uploading minutes ✅ | Upload from the web app with a preview, filing under the naming convention, background indexing with a progress page (§12) | New minutes uploaded in the app are filed under the convention, show the titles and dates confirmed in the preview, and keep them after `mi reindex` and `mi refresh`; a duplicate is skipped with a warning and nothing existing is overwritten |

---

## 16. Risks and open questions

**Risks**

- **Varied document formats over the years.** Older minutes may use different layouts, or have
  no numbered items. *Mitigation:* the golden set covers the variety, and `raw_extraction` is
  kept so documents can be re-processed.
- **Speed.** At ~80 s per document with the 27B model, a full re-extract after a prompt change
  takes hours. *Mitigation:* `extractor_version` re-extracts only what's needed, and the eval
  tells us whether a smaller or faster model is good enough.
- **Memory.** This machine has 64 GB. The 27B model (~18 GB) plus bge-m3 and the reranker fit
  comfortably, but indexing and heavy API use at the same time will contend for the GPU.
- **Inconsistent names.** Nicknames, typos and initials. *Mitigation:* the alias table,
  trigram matching and manual merge.
- **Scanned documents** don't work until OCR is added (Phase 8, or earlier if Phase 2 shows
  many scans).
- **Legacy `.doc` from the mid-2000s.** `textutil` may lose structure or fail on some files.
  *Fallback:* LibreOffice headless (`soffice --convert-to txt`), which runs locally too.
- **Accidental leak through the public repository.** *Mitigation:* `.gitignore`, the
  pre-commit guard, synthetic-only fixtures (§14).

**Open questions**

1. Should the UI be Finnish only?
2. Should the GitHub repository stay public? A private repository removes the leak risk
   entirely. The safeguards in §14 apply either way.
