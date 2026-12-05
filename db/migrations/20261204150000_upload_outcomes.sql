-- migrate:up

-- What became of each file of a batch when it was confirmed (docs/PLAN.md §12). Both stay null in preview.
ALTER TABLE upload_files
    ADD COLUMN rel_path text,               -- where the file was filed, relative to DOCS_ROOT
    ADD COLUMN skipped  jsonb;              -- the warnings that left it out, as the batch page shows them

-- migrate:down

ALTER TABLE upload_files DROP COLUMN skipped, DROP COLUMN rel_path;
