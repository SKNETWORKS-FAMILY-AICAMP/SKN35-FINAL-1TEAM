-- 팀 공통 테스트 데이터. 볼륨이 비어 있을 때(처음 띄울 때) 02_schema.sql 다음에 한 번 실행된다
-- 다시 넣으려면: docker compose down -v && docker compose up -d
--
-- 모든 계정 비밀번호: brain2026!  (아래 해시는 backend app.core.security.hash_password 로 만든 argon2 값)
--
--   권한      이메일                     이름    회사 권한(user_type)  쇼핑몰 구축 프로젝트
--   admin    admin@hedy.co.kr           관리자  ADMIN                -
--   PM       minjun.kim@hedy.co.kr      김민준  MANAGER              PM
--   PL       yujin.choi@hedy.co.kr      최유진  LIMITED              PL · 기획팀
--   PL       doyun.lee@hedy.co.kr       이도윤  LIMITED              PL · 주문·결제 개발
--   멤버     gildong.hong@hedy.co.kr    홍길동  LIMITED              MEMBER · 기획팀
--   멤버     seoyeon.park@hedy.co.kr    박서연  LIMITED              MEMBER · 주문·결제 개발
--   게스트   guest@hedy.co.kr           게스트  LIMITED              - (어느 프로젝트에도 속하지 않음)
--
-- ID 는 직접 넣지 않는다 (IDENTITY 시퀀스가 어긋나 이후 INSERT 가 충돌하지 않도록 이름으로 찾는다)

BEGIN;

INSERT INTO company (name, email_domain) VALUES ('헤디', 'hedy.co.kr');

INSERT INTO department (company_id, name, description)
SELECT c.company_id, d.name, d.description
FROM company c
CROSS JOIN (VALUES
    ('경영지원팀', '회사 관리'),
    ('PMO', '프로젝트 관리'),
    ('기획팀', '서비스 기획'),
    ('개발팀', '서비스 개발')
) AS d (name, description)
WHERE c.email_domain = 'hedy.co.kr';

INSERT INTO "user" (company_id, dept_id, name, email, password_hash, user_type)
SELECT c.company_id, d.dept_id, u.name, u.email,
       '$argon2id$v=19$m=65536,t=3,p=4$8R5UOUvHgWREY4BvuRM/1w$yFQgM5MjdEZpFKRy9tlza9eG+0LE64Wri5fRtRMtbGo',
       u.user_type::user_level
FROM company c
CROSS JOIN (VALUES
    ('관리자', 'admin@hedy.co.kr',        '경영지원팀', 'ADMIN'),
    ('김민준', 'minjun.kim@hedy.co.kr',   'PMO',        'MANAGER'),
    ('최유진', 'yujin.choi@hedy.co.kr',   '기획팀',     'LIMITED'),
    ('이도윤', 'doyun.lee@hedy.co.kr',    '개발팀',     'LIMITED'),
    ('홍길동', 'gildong.hong@hedy.co.kr', '기획팀',     'LIMITED'),
    ('박서연', 'seoyeon.park@hedy.co.kr', '개발팀',     'LIMITED'),
    ('게스트', 'guest@hedy.co.kr',        '경영지원팀', 'LIMITED')
) AS u (name, email, dept_name, user_type)
JOIN department d ON d.company_id = c.company_id AND d.name = u.dept_name
WHERE c.email_domain = 'hedy.co.kr';

INSERT INTO project (company_id, name)
SELECT company_id, '쇼핑몰 구축' FROM company WHERE email_domain = 'hedy.co.kr';

INSERT INTO project_team (project_id, name, description)
SELECT p.project_id, t.name, t.description
FROM project p
CROSS JOIN (VALUES
    ('기획팀', '요구사항·화면 기획'),
    ('디자인&퍼블리싱', 'UI 디자인과 퍼블리싱'),
    ('주문·결제 개발', '장바구니·주문·결제 개발'),
    ('회원·상품 개발', '회원·상품·전시 개발'),
    ('공통기술·데이터', '인프라·공통 모듈·데이터'),
    ('QA', '테스트·품질 관리')
) AS t (name, description)
WHERE p.name = '쇼핑몰 구축';

-- PM 은 팀 없이, PL·멤버는 팀에 소속
INSERT INTO project_member (project_id, project_team_id, user_id, role)
SELECT p.project_id, t.project_team_id, u.user_id, m.role::project_member_role
FROM project p
CROSS JOIN (VALUES
    ('minjun.kim@hedy.co.kr',   NULL,            'PM'),
    ('yujin.choi@hedy.co.kr',   '기획팀',         'PL'),
    ('doyun.lee@hedy.co.kr',    '주문·결제 개발', 'PL'),
    ('gildong.hong@hedy.co.kr', '기획팀',         'MEMBER'),
    ('seoyeon.park@hedy.co.kr', '주문·결제 개발', 'MEMBER')
) AS m (email, team_name, role)
JOIN "user" u ON u.email = m.email
LEFT JOIN project_team t ON t.project_id = p.project_id AND t.name = m.team_name
WHERE p.name = '쇼핑몰 구축';

COMMIT;
