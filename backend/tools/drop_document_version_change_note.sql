-- Apply to existing PostgreSQL databases before deploying the updated backend.
-- Removes the legacy change_note column and any notes stored in it.
BEGIN;

ALTER TABLE document_version DROP COLUMN IF EXISTS change_note;

COMMIT;
