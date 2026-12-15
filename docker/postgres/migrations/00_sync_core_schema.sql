-- 기존 로컬 DB를 init/02_schema.sql(현재 기준)에 맞춘다. migrate가 매번 01·02·03보다 먼저 실행한다.
-- init SQL은 볼륨을 처음 만들 때만 돌기 때문에, 그 뒤 02_schema.sql에 생긴 변경을 여기서 따라잡는다.
-- 여러 번 돌려도 결과가 같아야 한다 (IF NOT EXISTS, 있는지 확인 후 변경). 새 볼륨에서는 아무것도 바꾸지 않는다.
--
-- 앞으로 02_schema.sql을 바꾸면 이 파일(또는 새 번호 파일)에도 같은 변경을 넣는다.
-- 12/3 역할 개편(OWNER/LEADER → PM/PL) 이전 DB는 데이터 변환이 불가능해 볼륨을 새로 만들어야 한다.
\set ON_ERROR_STOP on

-- 0. 너무 옛 DB는 멈추고 안내한다
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid
        WHERE t.typname = 'project_member_role' AND e.enumlabel = 'OWNER'
    ) THEN
        RAISE EXCEPTION '로컬 DB가 12/3 역할 개편 이전 구조입니다. 프로젝트 루트에서 docker compose down -v 후 dev.py를 다시 실행하세요 (로컬 데이터는 시드로 초기화됩니다).';
    END IF;
END $$;

-- 1. ENUM 타입과 값. ADD VALUE로 추가한 값은 같은 트랜잭션에서 못 쓰므로 표 변경 트랜잭션보다 먼저 따로 실행한다
DO $$
BEGIN
    IF to_regtype('user_status') IS NULL THEN
        CREATE TYPE user_status AS ENUM ('INVITED', 'ACTIVE');
    END IF;
    IF to_regtype('approval_mode') IS NULL THEN
        CREATE TYPE approval_mode AS ENUM ('SKIP', 'SELF', 'NORMAL', 'MINOR');
    END IF;
    IF to_regtype('notification_type') IS NULL THEN
        CREATE TYPE notification_type AS ENUM ('APPROVAL_REQUEST', 'APPROVAL_RESULT', 'DOCUMENT_CHANGE');
    END IF;
END $$;

ALTER TYPE approval_status ADD VALUE IF NOT EXISTS 'CANCELED';
ALTER TYPE approval_mode   ADD VALUE IF NOT EXISTS 'MINOR';

BEGIN;
SELECT pg_advisory_xact_lock(47020, 0);

-- 2. user: 엑셀 일괄 등록(초대 상태) — 12/5
ALTER TABLE "user" ADD COLUMN IF NOT EXISTS status user_status NOT NULL DEFAULT 'ACTIVE';
ALTER TABLE "user" ALTER COLUMN password_hash DROP NOT NULL;
ALTER TABLE "user" DROP CONSTRAINT IF EXISTS ck_user_active_password;
ALTER TABLE "user" ADD CONSTRAINT ck_user_active_password CHECK (status = 'INVITED' OR password_hash IS NOT NULL);

-- 3. project_team·project_member 소프트 삭제 — 12/7, 12/9
ALTER TABLE project_team ADD COLUMN IF NOT EXISTS is_deleted yn NOT NULL DEFAULT 'N';
ALTER TABLE project_team DROP CONSTRAINT IF EXISTS uq_project_team_project_name;  -- 옛 UNIQUE 제약 → 삭제 안 된 팀만 보는 부분 인덱스
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_team_project_name ON project_team (project_id, name) WHERE is_deleted = 'N';

ALTER TABLE project_member ADD COLUMN IF NOT EXISTS is_deleted yn NOT NULL DEFAULT 'N';
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM pg_indexes
        WHERE indexname = 'uq_project_member_pm' AND indexdef NOT LIKE '%is_deleted%'
    ) THEN
        DROP INDEX uq_project_member_pm;
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_member_pm ON project_member (project_id) WHERE role = 'PM' AND is_deleted = 'N';

-- 4. document·document_version: 승인 정책, 분석 결과 칸 — 12/4, 12/7
ALTER TABLE document ADD COLUMN IF NOT EXISTS need_approval yn NOT NULL DEFAULT 'Y';

ALTER TABLE document_version ADD COLUMN IF NOT EXISTS analysis_id bigint UNIQUE;
ALTER TABLE document_version ADD COLUMN IF NOT EXISTS analysis_changes jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE document_version ADD COLUMN IF NOT EXISTS change_view jsonb;
ALTER TABLE document_version ADD COLUMN IF NOT EXISTS summary jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE document_version ADD COLUMN IF NOT EXISTS analysis_metadata jsonb;
ALTER TABLE document_version DROP COLUMN IF EXISTS change_note;  -- 12/7에 analysis_changes로 대체, 코드에서 쓰지 않음

-- 5. document_approval: 본인 승인 표시, 승인 방식 — 12/7 (boolean·varchar로 잠깐 있었던 구조도 변환)
ALTER TABLE document_approval DROP CONSTRAINT IF EXISTS ck_approval_not_self;  -- PM/PL 본인 승인 허용
ALTER TABLE document_approval DROP CONSTRAINT IF EXISTS ck_approval_self_flag;
ALTER TABLE document_approval DROP CONSTRAINT IF EXISTS ck_approval_mode;
DO $$
DECLARE
    col_type text;
BEGIN
    SELECT udt_name INTO col_type FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'document_approval' AND column_name = 'is_self_approval';
    IF col_type IS NULL THEN
        ALTER TABLE document_approval ADD COLUMN is_self_approval yn NOT NULL DEFAULT 'N';
        UPDATE document_approval SET is_self_approval = 'Y' WHERE to_user_id = from_user_id;
    ELSIF col_type = 'bool' THEN
        ALTER TABLE document_approval ALTER COLUMN is_self_approval DROP DEFAULT;
        ALTER TABLE document_approval ALTER COLUMN is_self_approval TYPE yn
            USING CASE WHEN is_self_approval THEN 'Y'::yn ELSE 'N'::yn END;
        ALTER TABLE document_approval ALTER COLUMN is_self_approval SET DEFAULT 'N';
    END IF;

    SELECT udt_name INTO col_type FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'document_approval' AND column_name = 'approval_mode';
    IF col_type IS NULL THEN
        ALTER TABLE document_approval ADD COLUMN approval_mode approval_mode NOT NULL DEFAULT 'NORMAL';
        UPDATE document_approval SET approval_mode = 'SELF' WHERE to_user_id = from_user_id;
    ELSIF col_type <> 'approval_mode' THEN
        ALTER TABLE document_approval ALTER COLUMN approval_mode DROP DEFAULT;
        ALTER TABLE document_approval ALTER COLUMN approval_mode TYPE approval_mode
            USING approval_mode::text::approval_mode;
        ALTER TABLE document_approval ALTER COLUMN approval_mode SET DEFAULT 'NORMAL';
    END IF;
END $$;
-- MINOR는 1단계(트랜잭션 밖)에서 이미 커밋돼 여기서 쓸 수 있다
ALTER TABLE document_approval ADD CONSTRAINT ck_approval_self_flag
    CHECK ((is_self_approval = 'Y') = (to_user_id = from_user_id));
ALTER TABLE document_approval ADD CONSTRAINT ck_approval_mode
    CHECK (approval_mode IN ('NORMAL', 'SELF', 'SKIP', 'MINOR'));

-- 6. notification: 종류·응답 — 12/9, 리마인드 — 12/12
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'notification' AND column_name = 'type'
    ) THEN
        ALTER TABLE notification ADD COLUMN type notification_type;
        -- 옛 알림은 종류가 없어 받는 사람으로 추정한다: 승인권자 → 승인 요청, 제출자 → 승인 결과, 그 밖 → 변경 알림
        UPDATE notification n SET type = CASE
                WHEN n.to_user_id = a.to_user_id THEN 'APPROVAL_REQUEST'::notification_type
                WHEN n.to_user_id = a.from_user_id THEN 'APPROVAL_RESULT'::notification_type
                ELSE 'DOCUMENT_CHANGE'::notification_type
            END
        FROM document_approval a
        WHERE a.approval_id = n.approval_id;
        ALTER TABLE notification ALTER COLUMN type SET NOT NULL;
    END IF;
END $$;
ALTER TABLE notification ADD COLUMN IF NOT EXISTS response varchar(9);
ALTER TABLE notification ADD COLUMN IF NOT EXISTS reminded_at timestamptz;
ALTER TABLE notification DROP CONSTRAINT IF EXISTS ck_notification_response;
ALTER TABLE notification ADD CONSTRAINT ck_notification_response CHECK (response IN ('NEED_WORK', 'NOT_NEED'));
CREATE INDEX IF NOT EXISTS ix_notification_reminder_due ON notification (created_at)
    WHERE type = 'DOCUMENT_CHANGE' AND response IS NULL AND reminded_at IS NULL;

COMMIT;
