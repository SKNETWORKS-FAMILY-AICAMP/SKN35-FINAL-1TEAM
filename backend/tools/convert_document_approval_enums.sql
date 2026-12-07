-- For existing databases that applied allow_self_approval_and_pm_documents.sql.
-- Converts the previous BOOLEAN/VARCHAR columns while preserving stored values.
-- New databases created from docker/postgres/init/02_schema.sql need no conversion.
BEGIN;

CREATE TYPE approval_mode AS ENUM ('SKIP', 'SELF', 'NORMAL');

ALTER TABLE document_approval
    DROP CONSTRAINT ck_approval_self_flag,
    DROP CONSTRAINT ck_approval_mode,
    ALTER COLUMN is_self_approval DROP DEFAULT,
    ALTER COLUMN approval_mode DROP DEFAULT;

ALTER TABLE document_approval
    ALTER COLUMN is_self_approval TYPE yn
        USING (CASE WHEN is_self_approval THEN 'Y'::yn ELSE 'N'::yn END),
    ALTER COLUMN approval_mode TYPE approval_mode
        USING approval_mode::text::approval_mode;

ALTER TABLE document_approval
    ALTER COLUMN is_self_approval SET DEFAULT 'N'::yn,
    ALTER COLUMN approval_mode SET DEFAULT 'NORMAL'::approval_mode,
    ADD CONSTRAINT ck_approval_self_flag
        CHECK ((is_self_approval = 'Y') = (to_user_id = from_user_id)),
    ADD CONSTRAINT ck_approval_mode
        CHECK (approval_mode IN ('NORMAL', 'SELF', 'SKIP'));

COMMIT;
