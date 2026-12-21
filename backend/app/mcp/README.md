# MCP OAuth 서버

웹 서비스의 기존 이메일·비밀번호 로그인과 JWT는 유지하고 MCP 연결은 OAuth Authorization Code + PKCE(S256)로 인증한다.
개인 토큰(PAT) 인증과 발급 API는 제거했다. OAuth 승인 화면은 기존 `app.auth.service.authenticate()`로 계정을 확인하며 웹 refresh 세션을 변경하지 않는다.

## 실행 설정

로컬 MCP 주소는 `http://127.0.0.1:8000/mcp/protocol/`이다. 배포 시 아래 공개 HTTPS origin을 `.env`에 설정한다.

```dotenv
MCP_PUBLIC_BASE_URL=https://api.example.com
MCP_OAUTH_ACCESS_SECONDS=3600
MCP_OAUTH_REFRESH_DAYS=30
MCP_OAUTH_REDIRECT_HOSTS=["chatgpt.com","chat.openai.com","claude.ai","localhost","127.0.0.1","::1"]
MCP_ATTACHMENT_DOWNLOAD_HOSTS=["*.oaiusercontent.com"]
MCP_ATTACHMENT_DOWNLOAD_TIMEOUT_SECONDS=90
```

`MCP_PUBLIC_BASE_URL`은 경로·쿼리·fragment·자격 증명이 없는 HTTPS origin이다. HTTP는 loopback 개발만 허용한다.
issuer는 `{origin}/mcp/oauth`, resource는 `{origin}/mcp/protocol/`로 고정한다. 클라이언트의 Host로 인증 주소를 생성하지 않는다.
기존 SDK Host/Origin 보호도 유지한다. `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS`는 서버 프로세스 환경변수로 설정한다.
Docker Compose의 `env_file`은 `.env`를 프로세스 환경에 전달한다. 로컬 uvicorn 실행 시 이 두 설정은 별도로 환경변수에 넣는다.
클라우드 AI 서비스에서 접속하려면 공개 HTTPS 주소가 필요하다.
Redis 7 이상이 필요하다(배포 Compose는 Redis 7.4 사용).

## 경로와 구성

| 메서드 | 경로 | 역할 |
| --- | --- | --- |
| GET | `/.well-known/oauth-protected-resource/mcp/protocol` | 공개 MCP resource discovery |
| GET | `/.well-known/oauth-authorization-server/mcp/oauth` | 공개 OAuth issuer discovery |
| POST | `/mcp/oauth/register` | DCR 클라이언트 등록 |
| GET | `/mcp/oauth/authorize` | 요청 검증 후 React 승인 화면으로 이동 |
| GET | `/mcp/oauth/consent` | 브라우저 쿠키·CSRF 검증 후 앱 이름·권한 조회 |
| POST | `/mcp/oauth/consent` | React 화면의 승인·취소 처리 및 콜백 URL 반환 |
| POST | `/mcp/oauth/authorize` | 연결 승인·거절 |
| POST | `/mcp/oauth/token` | PKCE 코드 교환·refresh 토큰 갱신 |
| POST | `/mcp/oauth/revoke` | OAuth 클라이언트가 연결 폐기 |
| GET | `/api/v1/mcp-auth` | 웹 JWT로 본인 연결 목록 조회 |
| DELETE | `/api/v1/mcp-auth/{token_id}` | 웹 JWT로 본인 연결 전체 폐기 |
| POST 등 | `/mcp/protocol/` | OAuth access token으로 MCP 통신 |

표준 discovery는 루트 `/.well-known` 경로의 별칭도 제공한다. 나머지 MCP HTTP API는 `mcp/router.py`가 `/mcp` 아래에서 등록한다.
`mcp/routers/oauth.py`는 OAuth HTTP 경계, `mcp_auth/`는 모델·DB 접근·인증/교환 로직을 담당한다.
`mcp/tools/documents.py`의 `upload_document`는 채팅 첨부파일을 검사·저장하고 기존 문서 분석 워커를 시작한다.
`mcp/tools/projects.py`의 `list_my_projects`는 `mcp:connect` 권한으로 로그인 사용자의 소속 프로젝트를 조회한다.
별도 인자나 업로드 권한은 필요하지 않으며 같은 회사의 현재 멤버인 프로젝트만 반환한다.
승인권자는 `documents:read` 권한으로 `list_pending_approval_requests`와 `get_document_version_detail`을 사용한다.
목록의 `project_id`를 생략하면 소속 프로젝트 전체에서 본인에게 지정된 승인 대기 건을 조회한다.
반환된 DB `version_id`로 저장된 상세·요약·변경 내용을 조회하며, 임시 분석 ID와 구분한다.
조회 도구는 기존 웹 문서 서비스와 열람 권한·HEAD 열람 감사 로그를 재사용하고 승인·반려나 알림 읽음 상태를 변경하지 않는다.
사용자가 승인·반려를 지시하면 `documents:approve` 권한으로 `approve_document(approval_id)` 또는
`reject_document(approval_id, reject_reason)`을 호출한다. 승인 대기 목록의 `approval_id`를 사용하고 상세·변경점·덮어쓰기 경고를 먼저 확인한다.
웹의 지정 승인권자·현재 역할·소속 검사, 상태 변경, 파일 처리와 알림을 재사용하며 감사 로그는 MCP 채널로 기록한다.
반려 사유는 사용자에게 받으며 공백은 허용하지 않는다. 이미 처리된 요청은 409 오류다.
기존 연결은 `documents:approve`를 포함해 OAuth 재연결이 필요하며, 등록 시 scope를 명시한 클라이언트는 허용 scope에도 해당 권한을 추가해야 한다.
분석 인자가 없으면 같은 `upload_id`로 `analyze_uploaded_document`에서 재개한다. `get_document_analysis`로
변경 분석·영향 팀 판정·3줄 요약 결과와 실패 사유를 조회한다. 승인 요청은 생성하지 않는다.
사용자가 승인 요청을 지시하면 `documents:submit` 권한으로 `request_document_approval(analysis_id, teams)`을
호출한다. 기존 웹 제출 서비스를 재사용해 지정 승인권자 알림과 MCP 감사 로그를 남긴다.
자기 승인·승인 생략·경미한 변경은 기존 정책에 따라 즉시 반영된다. 자세한 인자는 [파일 전송 가이드](FILE_TRANSFERS.md)를 참고한다.
`mcp/attachments.py`는 첨부파일 원본을 안전하게 수신하고 `mcp/routers/files.py`는 다운로드만 제공한다.
token/revoke 요청은 `application/x-www-form-urlencoded`를 사용한다. `POST /api/v1/mcp-tokens`는 제공하지 않는다.

## HEAD 문서 질의응답

본인이 제출한 문서의 승인 여부·진행 상태·반려 사유는
`list_my_approval_requests(project_id?, document_name?, status?, limit=20)`를 우선 사용한다.
`documents:read` 권한으로 기존 `assistant.tools.queries.list_my_submissions`를 재사용하며
LLM·RAG를 호출하지 않는다. 프로젝트 생략 시 현재 소속 프로젝트 전체의 본인 요청을 조회한다.
`status`는 `APPROVED`/`PENDING`/`REJECTED`/`CANCELED`, 문서명은 부분 일치 필터다.
응답은 요청별 승인 상태·한글 상태명·승인권자·반려 사유·요청/결정 시각을 포함한다.
최신 요청부터 최대 `limit`건(1~100)을 반환하고 `count`는 반환 건수, `has_more`는 추가 결과 존재 여부다.
승인 여부는 요청한 제출본에 대한 상태이며 현재 HEAD 여부와는 구분한다.

`ask_head_documents(project_id, question)`은 `search:read`와 `documents:read` 권한으로
열람 가능한 현재 HEAD 문서를 검색하고 답변의 인용·수치·ID·의미를 검증한다.
웹 챗봇의 기존 `graph` 인스턴스를 그대로 호출하며 의도 분류·DB 조회 분기도 동일하게 사용한다.
문서 내용 질문의 검증 실패 시 관련 원문(`excerpts`), 근거 부족 시
`insufficient_evidence`를 반환한다. `text`와 `[n]` 인용은 그대로 표시하고
`sources`는 기존 graph의 문서·버전·구간·선택적 문서 ID를 유지하고 인용 번호와 선택적 검증 근거를 제공한다.
DB 도구의 규칙 답은 `reference`, 인사·범위 밖 안내는 `out_of_scope`로 구분한다.
실행 전후 OAuth와 문서 권한·HEAD를 재확인하며 문서나 알림을 변경하지 않는다.
전체 색인·검색·검증 구조와 응답 예시는 [RAG 검색 가이드](RAG_SEARCH.md)에 정리했다.

## OAuth 연결 흐름

1. 인증되지 않은 MCP 요청에는 401과 resource metadata URL을 포함한 `WWW-Authenticate`를 반환한다.
2. AI 클라이언트가 discovery에서 issuer·authorize·token·register 주소를 확인한다.
3. DCR로 정확한 redirect URI와 인증 방식을 등록한다. `none`, `client_secret_post`, `client_secret_basic`을 지원한다.
   client secret은 발급 응답에서만 원문을 제공하고 DB에는 해시를 저장한다.
4. `/authorize`에 `response_type=code`, `client_id`, 등록된 `redirect_uri`, `resource`, `scope`,
   PKCE `code_challenge`와 `code_challenge_method=S256`를 전달한다.
5. 서버는 요청을 검증하고 Redis에 10분 승인 기록을 만든다. 브라우저의 HttpOnly SameSite 쿠키와 CSRF 토큰에 묶는다.
   React `/oauth/mcp` 화면으로 이동하여 앱 이름·콜백 호스트·요청 권한을 보여주고 기존 헤디 계정으로 로그인·승인받는다.
6. 승인 시 Redis에 2분·1회용 인증 코드를 저장하고 등록된 콜백으로 `code`, 원래 `state`, `iss`를 반환한다.
   거절 시에는 `error=access_denied`를 반환한다. 비밀번호와 원문 토큰은 Redis에 저장하지 않는다.
7. `/token`에서 client·redirect·resource·PKCE verifier를 검증한 뒤 코드를 원자적으로 소비한다.
   기본 1시간 access token과 최대 30일 refresh token을 발급한다. code 전용 클라이언트에는 refresh token을 발급하지 않는다.
8. MCP 요청에는 `Authorization: Bearer <access_token>`을 사용한다. 웹 JWT·refresh token·기존 PAT로 MCP에 접속할 수 없다.

콜백은 `MCP_OAUTH_REDIRECT_HOSTS`의 정확한 호스트만 허용하고 HTTPS를 사용한다(loopback 개발 예외).
새 클라이언트는 콜백 호스트를 설정에 추가해야 한다. 현재 DCR를 제공하며 CIMD·JWT client assertion·외부 IdP는 구현하지 않았다.

## 검증·갱신·폐기

- 매 MCP 요청에서 access token의 SHA-256 해시로 `mcp_auth`를 조회한다. resource, 만료·폐기·회전 상태,
  현재 DB 사용자·회사·활성 상태·서버 접근 정책·scope를 확인한다. 인증 결과를 캐시하지 않는다.
- 마지막 사용 시각 갱신의 commit이 성공한 뒤 하위 MCP 앱을 실행한다.
- refresh token은 client와 resource에 묶는다. access가 만료되어도 refresh 유효기간 안에서는 갱신할 수 있다.
- 갱신 시 조건부 UPDATE로 이전 토큰을 회전 처리하고 같은 `grant_id`로 새 access/refresh 토큰을 생성한다.
  최초 연결의 갱신 만료 시각은 연장하지 않는다. 이전 access token도 회전 시 사용할 수 없게 된다.
- 이미 사용한 refresh token이 재사용되면 해당 grant의 전체 토큰을 폐기한다.
- OAuth `/revoke` 또는 웹 DELETE API도 연결 전체를 폐기한다. 웹 로그아웃과 MCP 연결 해제는 별개다.
- 웹 연결 관리 API는 본인의 현재 회사 연결만 조회·폐기하고 원문·해시를 응답하지 않는다.
- scope: `mcp:connect`(필수), `documents:read`, `documents:upload`, `documents:submit`, `documents:approve`, `search:read`, `offline_access`.
  기존 프로젝트·문서 권한 검사도 그대로 실행한다. 지원 scope가 아직 구현하지 않은 도구를 생성하지는 않는다.
- 공개 token/register/revoke/discovery에만 credential 없는 CORS를 제공한다. 승인 화면은 대상이 아니다.
  본문은 16KB로 제한하고 중복 매개변수를 거절한다. 등록·승인 로그인에 IP별 요청 제한을 적용한다.
  배포 시 신뢰할 프록시의 실제 클라이언트 IP 전달을 설정한다.

## DB 전환

`mcp_oauth_client`는 client ID·이름·redirect URI·허용 grant·인증 방식·client secret 해시·scope를 저장한다.
`mcp_auth`는 사용자·회사·client·resource·scope·access/refresh 해시·만료/폐기/회전/사용 시각을 저장한다.
갱신마다 새 행이 생기며 `grant_id`가 하나의 OAuth 연결을 식별한다. 토큰 원문은 보관하지 않는다.

- 신규 DB: `docker/postgres/init/02_schema.sql`에서 두 테이블 생성.
- 기존 DB: `dev.py`(또는 `docker compose run --rm migrate`)가 `docker/postgres/migrations/00_sync_schema.sql`의 7번 단계로 자동 전환.
- 기존 `mcp_personal_token`은 `mcp_auth`로 변경하고 개인 토큰 행은 감사 기록을 보존하며 폐기한다.
- 두 테이블 이름이 모두 존재하면 임의 병합하지 않고 중단한다. 마이그레이션은 재실행 가능하게 작성했다.
- 옛 `02_mcp_personal_tokens.sql`·`03_mcp_oauth.sql`은 `00_sync_schema.sql`로 합쳐 삭제했다. 스키마를 바꾸면 그 파일 맨 아래에 덧붙인다.
- 배포 Compose의 migrate 작업도 migrations 폴더 전체(00, 01)를 실행한다.

## 파일 전송과 검증

[파일 전송 가이드](FILE_TRANSFERS.md)에 채팅 첨부 → 도구 호출 → 원본 수신·검증·저장 → 완료 응답 흐름을 설명한다.
ChatGPT의 `openai/fileParams`로 `file` 참조를 받고, 사용자에게 추가 업로드 URL을 안내하지 않는다.
기존 업로드 페이지·전송권 발급·상태 조회 도구는 제거했다. 다운로드 링크 방식은 유지한다.
첨부파일을 받기 전과 받은 후에 OAuth·사용자·프로젝트 권한을 확인한다.
파일 입력 계약을 지원하지 않는 클라이언트는 직접 첨부 업로드를 사용할 수 없다.

```powershell
.\.venv\Scripts\python.exe -B -m pytest app/mcp/tests -q -p no:cacheprovider -o asyncio_default_fixture_loop_scope=function
.\.venv\Scripts\ruff.exe check --no-cache app/mcp app/mcp_auth app/main.py app/api.py
.\.venv\Scripts\python.exe -B tools/check_mcp_oauth_schema.py
```

단위/통합 테스트는 실제 MCP SDK·FastAPI·SQLite·가짜 Redis·임시 local/S3 모의 저장소를 사용한다.
스키마 검사 스크립트는 로컬 pgvector 이미지로 네트워크·포트·영구 볼륨 없는 임시 DB를 만들고 제거한다.
실제 사용자 DB 적용·배포·Claude/ChatGPT 계정 연결 확인은 별도로 수행한다.

- [MCP Authorization 명세](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)
- [OpenAI OAuth 안내](https://developers.openai.com/plugins/build/auth)

## React 인증 화면 연결

- 화면은 `frontend/src/pages/McpAuthorizePage.tsx`의 `/oauth/mcp` 공개 경로에서 관리한다.
- `/mcp/oauth/authorize`는 요청을 검증하고 브라우저 쿠키를 설정한 뒤 같은 공개 origin의 `/oauth/mcp`로 보낸다.
- 화면은 `/mcp/oauth/consent` GET으로 앱 이름·요청 권한을 조회하고 POST로 로그인·승인 또는 취소를 제출한다.
  성공 시 반환한 콜백 URL로 브라우저가 이동한다. 계정 정보는 웹 로그인 세션에 저장하지 않는다.
- `MCP_PUBLIC_BASE_URL`은 React와 `/mcp`, `/.well-known` 프록시를 함께 제공하는 공개 주소로 설정한다.
  로컬 ngrok은 백엔드 8000 대신 Vite 5173(배포에서는 프론트 Nginx)으로 연결해야 한다.
  Vite의 `VITE_API_PROXY_TARGET`은 백엔드 주소를 가리킨다. 백엔드만 공개하면 React 인증 화면은 열리지 않는다.
- Nginx는 인증 UI 경로에 no-store/no-referrer 헤더를 적용하고 접근 로그를 끈다.
