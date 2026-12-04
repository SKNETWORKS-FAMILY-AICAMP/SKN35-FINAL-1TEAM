-- Apply to existing PostgreSQL databases before deploying the approval policy API.
-- Existing documents retain REQUIRED behavior (Y).
BEGIN;
ALTER TABLE document ADD COLUMN need_approval yn NOT NULL DEFAULT 'Y';
COMMIT;
