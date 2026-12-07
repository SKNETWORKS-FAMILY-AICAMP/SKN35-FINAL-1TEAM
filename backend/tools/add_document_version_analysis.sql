-- Apply once to existing PostgreSQL databases before deploying this backend.
-- Analysis is frozen when the approval request creates document_version.
-- Team judgments, final team choices, and exclusion reasons are not persisted here.
BEGIN;

ALTER TABLE document_version
    ADD COLUMN analysis_changes JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN change_view JSONB,
    ADD COLUMN summary JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN analysis_metadata JSONB;

-- Existing versions keep analysis_metadata=NULL: no stored snapshot is available.
-- An analyzed new document has [] changes and NULL change_view, but non-NULL metadata.
COMMIT;
