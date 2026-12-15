-- 기존 DB에 자동 적용(migrate): 경미한 변경 자동 반영 모드(approval_mode = 'MINOR') 추가.
-- 신규 DB 볼륨은 init/02_schema.sql에서 같은 값으로 생성한다.
-- ADD VALUE로 만든 값은 같은 트랜잭션에서 쓸 수 없어 제약 교체를 다음 트랜잭션으로 나눈다.
\set ON_ERROR_STOP on

ALTER TYPE approval_mode ADD VALUE IF NOT EXISTS 'MINOR';

BEGIN;
ALTER TABLE document_approval DROP CONSTRAINT IF EXISTS ck_approval_mode;
ALTER TABLE document_approval
    ADD CONSTRAINT ck_approval_mode CHECK (approval_mode IN ('NORMAL', 'SELF', 'SKIP', 'MINOR'));
COMMIT;
