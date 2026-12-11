-- 기존 PostgreSQL DB에 API 배포 전에 적용한다.
-- 문서 승인 이력은 삭제하지 않고 취소 상태로 보존한다.
ALTER TYPE approval_status ADD VALUE IF NOT EXISTS 'CANCELED';
