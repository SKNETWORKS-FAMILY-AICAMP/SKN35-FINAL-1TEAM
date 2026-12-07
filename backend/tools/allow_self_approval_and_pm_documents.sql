-- Apply to existing PostgreSQL databases before deploying the updated backend.
-- Prerequisite: add_document_need_approval.sql has already been applied.
-- No approval history or existing team ownership is deleted.
-- Runtime analysis also requires a fixed PII_MASK_KEY in the server environment.
BEGIN;

ALTER TABLE document_approval DROP CONSTRAINT IF EXISTS ck_approval_not_self;
ALTER TABLE document_approval ADD COLUMN is_self_approval BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE document_approval ADD COLUMN approval_mode VARCHAR(10) NOT NULL DEFAULT 'NORMAL';
UPDATE document_approval
SET is_self_approval = (to_user_id = from_user_id),
    approval_mode = CASE WHEN to_user_id = from_user_id THEN 'SELF' ELSE 'NORMAL' END;
ALTER TABLE document_approval ADD CONSTRAINT ck_approval_self_flag
    CHECK (is_self_approval = (to_user_id = from_user_id));
ALTER TABLE document_approval ADD CONSTRAINT ck_approval_mode
    CHECK (approval_mode IN ('NORMAL', 'SELF', 'SKIP'));

ALTER TABLE document_version ALTER COLUMN project_team_id DROP NOT NULL;
ALTER TABLE document_version ADD COLUMN analysis_id BIGINT UNIQUE;

COMMIT;
