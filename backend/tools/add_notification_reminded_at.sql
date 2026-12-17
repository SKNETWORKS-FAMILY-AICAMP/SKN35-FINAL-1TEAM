-- Apply once to existing PostgreSQL databases before deploying the backend.
-- 02_schema.sql is only executed when a new database volume is initialized.
BEGIN;

ALTER TABLE notification ADD COLUMN IF NOT EXISTS reminded_at timestamptz;

CREATE INDEX IF NOT EXISTS ix_notification_reminder_due ON notification (created_at)
    WHERE type = 'DOCUMENT_CHANGE' AND response IS NULL AND reminded_at IS NULL;

COMMIT;
