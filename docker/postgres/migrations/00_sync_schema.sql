-- 기존 DB를 init/02_schema.sql(현재 기준)에 맞추는 유일한 '따라잡기' 파일. migrate(dev.py가 매번 실행)가 01보다 먼저 실행한다.
-- init SQL은 볼륨을 처음 만들 때만 돌기 때문에, 그 뒤 02_schema.sql에 생긴 변경을 여기서 기존 데이터를 유지한 채 넣는다.
-- 여러 번 돌려도 결과가 같아야 한다 (IF NOT EXISTS, 있는지 확인 후 변경). 새 볼륨에서는 아무것도 바꾸지 않는다.
--
-- 규칙: 02_schema.sql을 바꾸면 같은 변경을 이 파일 맨 아래에 날짜와 함께 덧붙인다. 새 마이그레이션 파일은 만들지 않는다.
--       (임베딩 표 document_chunk는 01_document_embeddings.sql이 따로 맡는다)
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
    IF to_regtype('audit_action') IS NULL THEN
        CREATE TYPE audit_action AS ENUM ('VIEW', 'DOWNLOAD', 'UPLOAD', 'APPROVE', 'REJECT', 'DELETE');
    END IF;
    IF to_regtype('audit_channel') IS NULL THEN
        CREATE TYPE audit_channel AS ENUM ('WEB', 'MCP');
    END IF;
    IF to_regtype('impact_confidence') IS NULL THEN
        CREATE TYPE impact_confidence AS ENUM ('높음', '보통', '낮음');
    END IF;
    IF to_regtype('impact_source') IS NULL THEN
        CREATE TYPE impact_source AS ENUM ('llm', 'fallback', 'truncated');
    END IF;
END $$;

ALTER TYPE approval_status ADD VALUE IF NOT EXISTS 'CANCELED';
ALTER TYPE approval_mode   ADD VALUE IF NOT EXISTS 'MINOR';
ALTER TYPE audit_action    ADD VALUE IF NOT EXISTS 'DELETE';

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
ALTER TABLE document ADD COLUMN IF NOT EXISTS deleted_at timestamptz;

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

-- 7. MCP 연결 토큰 — 12/14 개인 토큰(mcp_personal_token) → 12/15 OAuth(mcp_oauth_client, mcp_auth)
--    개인 토큰 표가 있던 DB는 mcp_auth로 이름을 바꾸고, 기존 토큰은 감사 기록만 남기고 모두 폐기한다.
CREATE TABLE IF NOT EXISTS mcp_oauth_client (
    client_id      varchar(100) PRIMARY KEY,
    name           varchar(100) NOT NULL,
    redirect_uris  jsonb NOT NULL,
    auth_method    varchar(30) NOT NULL,
    grant_types    jsonb NOT NULL,
    secret_hash    varchar(64),
    scopes         jsonb NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

DO $$
BEGIN
    IF to_regclass('mcp_personal_token') IS NOT NULL THEN
        IF to_regclass('mcp_auth') IS NOT NULL THEN
            RAISE EXCEPTION 'mcp_personal_token과 mcp_auth가 모두 있습니다. 데이터 상태를 확인하세요.';
        END IF;
        ALTER TABLE mcp_personal_token RENAME TO mcp_auth;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS mcp_auth (
    token_id      integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    grant_id      varchar(32) NOT NULL,
    user_id       integer NOT NULL REFERENCES "user" (user_id) ON DELETE CASCADE,
    company_id    integer NOT NULL REFERENCES company (company_id) ON DELETE CASCADE,
    client_id     varchar(100) NOT NULL REFERENCES mcp_oauth_client (client_id),
    name          varchar(100) NOT NULL,
    resource      varchar(500) NOT NULL,
    token_hash    varchar(64) NOT NULL,
    refresh_token_hash varchar(64),
    scopes        jsonb NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at    timestamptz NOT NULL,
    refresh_expires_at timestamptz NOT NULL,
    revoked_at    timestamptz,
    rotated_at    timestamptz,
    last_used_at  timestamptz,
    CONSTRAINT uq_mcp_auth_token_hash UNIQUE (token_hash),
    CONSTRAINT uq_mcp_auth_refresh_hash UNIQUE (refresh_token_hash),
    CONSTRAINT ck_mcp_auth_hash_length CHECK (length(token_hash) = 64),
    CONSTRAINT ck_mcp_auth_name CHECK (length(name) > 0),
    CONSTRAINT ck_mcp_auth_expiry CHECK (expires_at > created_at)
);

-- 이름만 바뀐 옛 개인 토큰 표: OAuth 칸 추가, 기존 토큰 폐기, 옛 칸 삭제
ALTER TABLE mcp_auth
    ADD COLUMN IF NOT EXISTS grant_id varchar(32),
    ADD COLUMN IF NOT EXISTS client_id varchar(100),
    ADD COLUMN IF NOT EXISTS resource varchar(500),
    ADD COLUMN IF NOT EXISTS refresh_token_hash varchar(64),
    ADD COLUMN IF NOT EXISTS refresh_expires_at timestamptz,
    ADD COLUMN IF NOT EXISTS rotated_at timestamptz;

-- 폐기된 개인 토큰을 표시하는 클라이언트. OAuth 등록 API는 이 client_id를 발급하지 않는다.
INSERT INTO mcp_oauth_client (client_id, name, redirect_uris, auth_method, grant_types, scopes)
SELECT '__legacy_pat__', '폐기된 개인 토큰', '[]'::jsonb, 'none', '[]'::jsonb, '[]'::jsonb
WHERE EXISTS (SELECT 1 FROM mcp_auth WHERE client_id IS NULL)
ON CONFLICT (client_id) DO NOTHING;

UPDATE mcp_auth SET
    grant_id = md5('legacy:' || token_id::text),
    client_id = '__legacy_pat__', resource = '', refresh_expires_at = expires_at,
    revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP)
WHERE client_id IS NULL;

ALTER TABLE mcp_auth
    ALTER COLUMN grant_id SET NOT NULL,
    ALTER COLUMN client_id SET NOT NULL,
    ALTER COLUMN resource SET NOT NULL,
    ALTER COLUMN refresh_expires_at SET NOT NULL,
    DROP COLUMN IF EXISTS token_prefix;

-- 제약 이름을 새 볼륨과 같게 맞추고, 없는 제약은 추가한다
DO $$
DECLARE item record;
BEGIN
    FOR item IN SELECT * FROM (VALUES
        ('mcp_personal_token_pkey', 'mcp_auth_pkey'),
        ('mcp_personal_token_user_id_fkey', 'mcp_auth_user_id_fkey'),
        ('mcp_personal_token_company_id_fkey', 'mcp_auth_company_id_fkey'),
        ('fk_mcp_auth_client', 'mcp_auth_client_id_fkey'),  -- 03_mcp_oauth.sql(삭제됨)이 붙였던 이름
        ('uq_mcp_personal_token_hash', 'uq_mcp_auth_token_hash'),
        ('ck_mcp_personal_token_hash_length', 'ck_mcp_auth_hash_length'),
        ('ck_mcp_personal_token_name', 'ck_mcp_auth_name'),
        ('ck_mcp_personal_token_expiry', 'ck_mcp_auth_expiry')
    ) AS names(old_name, new_name)
    LOOP
        IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'mcp_auth'::regclass AND conname = item.old_name)
           AND NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'mcp_auth'::regclass AND conname = item.new_name) THEN
            EXECUTE format('ALTER TABLE mcp_auth RENAME CONSTRAINT %I TO %I', item.old_name, item.new_name);
        END IF;
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'mcp_auth'::regclass AND conname = 'uq_mcp_auth_refresh_hash') THEN
        ALTER TABLE mcp_auth ADD CONSTRAINT uq_mcp_auth_refresh_hash UNIQUE (refresh_token_hash);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'mcp_auth'::regclass AND contype = 'f' AND confrelid = 'mcp_oauth_client'::regclass
    ) THEN
        ALTER TABLE mcp_auth ADD CONSTRAINT mcp_auth_client_id_fkey FOREIGN KEY (client_id) REFERENCES mcp_oauth_client (client_id);
    END IF;
END $$;

DROP INDEX IF EXISTS ix_mcp_personal_token_owner;
CREATE INDEX IF NOT EXISTS ix_mcp_auth_owner ON mcp_auth (user_id, company_id);
CREATE INDEX IF NOT EXISTS ix_mcp_auth_grant ON mcp_auth (grant_id);

-- 8. 감사 로그 — 12/15 (FK 없음: 원본이 지워져도 기록은 남고, 이름은 기록 시점 값을 저장)
CREATE TABLE IF NOT EXISTS audit_log (
    audit_log_id   bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    company_id     bigint NOT NULL,
    project_id     bigint NOT NULL,
    actor_user_id  bigint NOT NULL,
    actor_name     varchar(50) NOT NULL,
    actor_role     project_member_role NOT NULL,
    action         audit_action NOT NULL,
    channel        audit_channel NOT NULL DEFAULT 'WEB',
    document_id    bigint,
    version_id     bigint,
    target_name    varchar(255) NOT NULL,
    detail         jsonb NOT NULL DEFAULT '{}',
    created_at     timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_audit_log_project  ON audit_log (project_id, audit_log_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_document ON audit_log (document_id);

-- 9. 영향 판정 기록 — 12/15 init에 추가, 12/17 따라잡기 추가 (버전 × 팀, AI 판정과 사람 확정. 판정 재료 '과거 기록')
CREATE TABLE IF NOT EXISTS version_team_impact (
    impact_id          integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    version_id         integer NOT NULL REFERENCES document_version (version_id),
    project_team_id    integer NOT NULL REFERENCES project_team (project_team_id),
    ai_affected        yn NOT NULL,
    ai_confidence      impact_confidence NOT NULL,
    ai_reason          text,
    ai_evidence        jsonb NOT NULL DEFAULT '{}'::jsonb,
    ai_source          impact_source NOT NULL DEFAULT 'llm',
    ai_model           varchar(100) NOT NULL,
    ai_prompt_version  varchar(50) NOT NULL,
    ai_prompt_hash     varchar(8) NOT NULL,
    ai_judged_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    final_affected     yn,
    decided_by         integer REFERENCES project_member (project_member_id),
    decided_at         timestamptz,
    exclude_reason     text,
    CONSTRAINT ck_impact_decided CHECK (
        (final_affected IS NULL) = (decided_by IS NULL)
        AND (final_affected IS NULL) = (decided_at IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS ix_version_team_impact_latest ON version_team_impact (version_id, project_team_id, ai_judged_at);
CREATE INDEX IF NOT EXISTS ix_version_team_impact_team   ON version_team_impact (project_team_id);

COMMIT;
