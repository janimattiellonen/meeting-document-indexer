-- migrate:up

-- Minutes uploaded from the web app, checked in a preview before they are filed (docs/PLAN.md §12).
-- The id is also the name of the batch's holding folder under UPLOADS_ROOT.
CREATE TABLE upload_batches (
    id           uuid PRIMARY KEY,
    created_at   timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz                -- null while in preview
);

-- A file of a batch, staged as UPLOADS_ROOT/<batch>/<id>.pdf. Removing it from the batch deletes the row.
CREATE TABLE upload_files (
    id               bigserial PRIMARY KEY,
    batch_id         uuid NOT NULL REFERENCES upload_batches ON DELETE CASCADE,
    original_name    text NOT NULL,         -- for display only, never part of a path
    sha256           text NOT NULL,
    page_count       int,
    kind             text CHECK (kind IN ('board', 'board_extraordinary', 'spring_general',
                                          'autumn_general', 'extraordinary')),
    organizing       boolean NOT NULL DEFAULT false,
    meeting_number   text,                  -- "4/2026", regular board meetings only
    number_suggested boolean NOT NULL DEFAULT false,  -- the number is the proposed next one, not typed or read
    meeting_date     date,
    detected         jsonb NOT NULL         -- what detection read, to mark the fields that came from the file
);

CREATE INDEX upload_files_batch_idx ON upload_files (batch_id);
CREATE INDEX upload_files_sha256_idx ON upload_files (sha256);

-- The values confirmed in the preview, keyed by the file's content. Filled by the confirmation; the
-- duplicate checks and the number suggestion already read it, because a filed document is pending, with
-- no hash and no meeting, until it is indexed.
CREATE TABLE confirmed_meetings (
    sha256         text PRIMARY KEY,
    title          text NOT NULL,
    meeting_type   text NOT NULL,
    meeting_number text,                    -- "4/2026", as in meetings
    term_year      int NOT NULL,
    meeting_date   date NOT NULL,
    confirmed_at   timestamptz NOT NULL
);

-- migrate:down

DROP TABLE confirmed_meetings;
DROP TABLE upload_files;
DROP TABLE upload_batches;
