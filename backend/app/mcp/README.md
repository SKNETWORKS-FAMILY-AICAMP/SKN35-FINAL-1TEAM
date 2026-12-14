# 인증된 MCP 서버

이 폴더는 MCP 서버와 사용자 인증 로직, ASGI 미들웨어를 제공한다.
토큰 관리 API는 기존 웹 로그인 JWT와 사용자 테이블을 재사용한다.
MCP 요청은 웹 JWT 대신 별도로 발급한 개인 토큰(PAT)으로 인증한다.
공식 Python MCP SDK 2.x의 `MCPServer`를 사용하고, 기존 `app/main.py`에
Streamable HTTP 방식으로 연결되어 있다. OAuth 서버는 구현하지 않았다.

## 서버 실행 및 접속

backend 디렉터리에서 기존 API 서버를 실행하면 MCP도 함께 시작한다.

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- MCP 주소: `http://127.0.0.1:8000/mcp/protocol/` (끝의 `/` 포함)
- 전송 방식: Streamable HTTP, stateless, JSON 응답
- 클라이언트 요청 헤더: `Authorization: Bearer <MCP 개인 토큰>`
- 제공 도구: `whoami`, `list_documents`, `prepare_document_upload`,
  `get_document_upload_status`, `download_document`
- `whoami` 결과: `user_id`, `company_id`, `user_type`

토큰은 헤더 설정이 가능한 MCP 클라이언트에 등록한다. `whoami`는 요청의 인증
사용자만 반환하며 토큰·비밀번호·이메일을 응답하지 않는다. 문서 도구는 기존 문서 서비스를
재사용한다. 검색 도구는 아직 등록하지 않았다. MCP 엔드포인트는 Swagger의 REST API
목록과 별개다. 파일 전송과 Claude/ChatGPT 연결 조건은 [파일 전송 가이드](FILE_TRANSFERS.md)를 참고한다.

## 개인 토큰 관리 API

웹 설정 화면의 토큰 관리 REST API는 독립 도메인 `app/mcp_tokens/` 아래의
router → service → repository → model 구조를 사용한다.
기존 도메인 API처럼 `app/api.py`에 토큰 라우터를 직접 등록한다.

```text
app/api.py                    /api/v1
└─ mcp_tokens/router.py       /mcp-tokens

app/main.py                   /mcp/protocol/ (AI 도구용 MCP 프로토콜)
└─ mcp/server.py
   └─ mcp/tools/__init__.py   도구 등록부
      ├─ identity.py         whoami
      └─ documents.py        문서 목록·업로드 준비/상태·다운로드

app/main.py
└─ mcp/router.py              /mcp (MCP용 HTTP API 등록부)
   └─ routers/
      └─ files.py            /files (5분 전송권 검증 → 기존 문서 서비스)
```

웹 화면용 API는 `app/api.py`에 직접 등록하고, AI 도구용 기능은 `mcp/tools/`에서
그룹별로 구현해 `mcp/tools/__init__.py`의 `register_tools()`에서 등록한다.
`server.py`는 등록부를 한 번 호출하고 모든 도구를 같은 `/mcp/protocol/`로 제공한다.
예를 들어 검색·업로드 도구가 추가되어도 `app/api.py`에는 등록하지 않는다.
MCP용 HTTP 라우터는 `mcp/router.py`에서 `/mcp` 아래로 모으고 `main.py`에 연결한다.
파일 라우터의 접두어는 `/files`이며, 최종 경로는 `/mcp/files/`다.
새 MCP용 HTTP API는 `mcp/routers/`에 작성하고 `mcp/router.py`에 등록하면 된다.
각 기능은 `/mcp/whoami` 같은 REST 하위 경로 대신 `tools/call`의 도구 이름으로 호출한다.
토큰 관리 REST 주소 `/api/v1/mcp-tokens`와 MCP 프로토콜 주소 `/mcp/protocol/`는 별개다.
세 API 모두 **기존 웹 로그인
access JWT**가 필요하며, MCP 개인 토큰으로 관리 API를 호출할 수 없다.

| 메서드 | 경로 | 동작 |
| --- | --- | --- |
| POST | `/api/v1/mcp-tokens` | 본인 토큰 발급. 원문은 이 응답에서 한 번만 제공 |
| GET | `/api/v1/mcp-tokens?limit=20&offset=0` | 본인의 현재 회사 토큰 목록. 원문·해시 제외 |
| DELETE | `/api/v1/mcp-tokens/{token_id}` | 본인 토큰 폐기. 재폐기도 204, 타인/없는 토큰은 404 |

Swagger의 기존 로그인 API에서 access JWT를 받은 뒤 Authorize에 등록하고 발급 API를
호출한다. 반환된 `token` 값을 외부 AI 도구의 Bearer 헤더에 등록한다.

발급 요청 예시:

```json
{
  "name": "Cursor 개발용",
  "scopes": ["mcp:connect", "documents:read"],
  "expires_in_days": 30
}
```

- 이름: 공백 제거 후 1~100자.
- 만료: 기본 30일, 1~365일. 무기한 토큰은 발급하지 않는다.
- 권한: `mcp:connect` 필수. `documents:read`, `documents:upload`,
  `documents:submit`, `search:read`를 추가 지정할 수 있다. 중복은 제거한다.
- 문서 목록·다운로드는 `documents:read`, 업로드 준비·상태 조회는
  `documents:upload`가 필요하다. `documents:submit`, `search:read` 도구는 아직 없다.
- 목록은 폐기·만료된 항목도 포함하고 생성일·ID 내림차순으로 정렬한다.
- `last_used_at`은 마지막 MCP 인증 성공 시각이다. 인증 트랜잭션을 확정한 뒤
  하위 MCP 앱을 실행한다. DB 조회·갱신·commit 실패는 503으로 차단한다.
- 웹 로그아웃과 개인 토큰 폐기는 별개다. 로그아웃으로 PAT를 자동 폐기하지 않는다.
  폐기 API의 commit이 끝나면 이후 인증부터 해당 PAT를 사용할 수 없다.

## 인증 흐름

1. MCP SDK로 전달되는 프로토콜 요청(`/mcp/protocol/`)에서 `Authorization: Bearer <mcp_token>`을 받는다.
2. `heady_mcp_`로 시작하는 형식과 토큰 해시를 검사한다. 웹 JWT는 거절한다.
3. `mcp_personal_token`에서 SHA-256 해시로 찾아 만료·폐기 상태를 확인한다.
4. 토큰 소유자를 현재 DB에서 조회한다. 삭제된 계정과 회사가 바뀐 토큰은 401,
   초대 상태/미활성 계정은 403으로 거절한다.
5. 허용 사용자/회사 정책과 `mcp:connect` scope를 검사한다.
6. 폐기·만료 여부를 다시 확인하며 사용 시각을 갱신하고 commit한다.
7. 요청 state에 `mcp_user`와 검증된 `mcp_identity`를 저장한다.

기본값은 유효한 개인 토큰을 가진, 삭제되지 않은 ACTIVE 계정을 허용한다. `LIMITED`는 일반 사용자이며
게스트로 취급하지 않는다. 현재 모델에는 별도 게스트 역할이 없으므로 게스트 차단을
임의로 다른 역할에 대응시키지 않는다. 프로젝트·팀·문서별 권한은 기존 서비스에서
매번 별도로 검사해야 한다. MCP에 연결됐다는 이유로 문서 접근 권한이 생기지 않는다.

## 접근 정책

```python
from app.mcp.auth import MCPAccessPolicy

# 사용자 ID 10, 20 중 회사 ID가 1인 사용자만 허용한다.
policy = MCPAccessPolicy(
    allowed_user_ids=frozenset({10, 20}),
    allowed_company_ids=frozenset({1}),
)
```

각 조건의 `None`은 제한 없음, `frozenset()`은 모두 차단이다.
두 조건이 있으면 모두 만족해야 한다. 정책은 서버 설정이며 클라이언트가 정하지 않는다.
계정 상태와 소속 회사는 요청마다 DB에서 확인한다.

## 현재 서버 연결 구조

`server.py`에서 `tools/`의 도구들을 등록한 SDK HTTP 앱을 만들고 `MCPAuthMiddleware`로 감싼다.
`main.py`는 인증된 앱만 `/mcp/protocol`에 마운트하고 부모 lifespan에서 SDK session manager를
실행한다. 종료 시 MCP 작업을 정리한 뒤 기존 Redis 클라이언트를 닫는다.

```python
from app.mcp.server import mcp_app, mcp_server

# 부모 FastAPI lifespan 안에서 실행한다.
async with mcp_server.session_manager.run():
    yield

# FastAPI 경로 연결
from app.mcp.router import router as mcp_http_router

app.include_router(mcp_http_router)
app.mount("/mcp/protocol", mcp_app)
```

MCP용 HTTP API는 `/mcp/files/` 등의 개별 경로로 FastAPI 라우터가 처리한다.
`/mcp/protocol/` 요청은 인증된 MCP SDK 앱으로 전달하므로 두 경로가 겹치지 않는다.

SDK 내부 경로는 `/`이므로 최종 경로는 `/mcp/protocol/`이다.
`/mcp/protocol`은 FastAPI가 `/mcp/protocol/`로 리다이렉트하므로 클라이언트에는 최종 주소를 등록한다.
기존 MCP 접속 주소 `/mcp/`는 더 이상 프로토콜 엔드포인트가 아니다. 클라이언트 설정을 변경해야 한다.
`initialize`, `tools/list`, `tools/call` 모두 HTTP 인증을 먼저 거친다.
Stateless 모드이므로 요청마다 토큰과 현재 DB 사용자를 확인하며 MCP 세션 ID에 사용자를
의존하지 않는다. `whoami`는 SDK의 현재 HTTP 요청에서 인증된 사용자를 가져온다.
브라우저의 CORS preflight는 바깥쪽 CORS 미들웨어가 처리하게 하고, MCP에 도달하는
실제 HTTP 요청은 메서드와 관계없이 인증한다. WebSocket은 지원하지 않고 차단한다.

도구에서 SDK가 제공하는 현재 HTTP 요청을 얻은 뒤 다음처럼 사용한다.

```python
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp_tokens.schemas import MCPScope

require_mcp_scopes(request, MCPScope.DOCUMENTS_READ)
current_user = get_mcp_user(request)
# 별도 도구 DB 세션으로 기존 서비스에 current_user를 전달한다.
```

인증 세션은 하위 MCP 앱 호출 전에 닫는다. 원본 토큰은 state에 저장하거나 로그에
남기지 않는다. 오류는 401/403/503과 일반화된 안내만 반환한다. 토큰을 쿼리 문자열,
쿠키 또는 도구 인자로 전달하는 방식은 지원하지 않는다.

`/mcp/files/`는 PAT가 아닌 서버 발급 전송권만 받는다. 전송권에 저장한 원래 PAT ID로
현재 토큰·사용자·scope·접근 정책을 재검증하고, 실제 전송 시 문서 서비스의 권한 검사도
다시 실행한다. PAT 원문과 저장소 키는 URL에 넣지 않는다. 전송권 URL을 가진 사람은
유효기간 동안 지정된 파일 작업을 수행할 수 있으므로 공유하지 않는다.

## 테이블과 DB 적용

신규 테이블은 `mcp_personal_token` 하나다.

| 컬럼 | 용도 |
| --- | --- |
| token_id | 토큰 관리용 ID |
| user_id / company_id | 발급 소유자와 발급 당시 회사. FK·삭제 CASCADE |
| name / token_prefix | 표시 이름과 원문 일부(18자) |
| token_hash | SHA-256 해시. UNIQUE. 원문 저장 컬럼 없음 |
| scopes | 허용 scope 목록(JSONB) |
| created_at / expires_at | UTC 생성·만료 시각 |
| revoked_at | 폐기 시각. 물리 삭제 대신 기록 유지 |
| last_used_at | 마지막 인증 성공 시각 |

원문은 `secrets.token_urlsafe(32)`의 256비트 난수에 `heady_mcp_` 접두어를 붙인다.
DB와 목록 API에는 원문을 보관하지 않는다. 발급 응답 모델의 repr에서도 숨긴다.
사용자·회사 조건을 함께 검사하므로 다른 사용자나 관리자가 임의로 타인 토큰을
관리할 수 없다. 발급 당시 회사에서 사용자가 이동한 경우 기존 PAT를 사용할 수 없다.

- 모델: `app/mcp_tokens/models.py`, 전체 모델 등록: `app/db/models.py`.
- 신규 DB 볼륨: `docker/postgres/init/02_schema.sql`에 테이블 정의를 추가했다.
- 기존 DB: `docker/postgres/migrations/02_mcp_personal_tokens.sql`을 수동 적용해야 한다.
  기존 볼륨에는 init SQL 수정만으로 테이블이 생기지 않는다.
- **이 작업에서는 실제 PostgreSQL에 SQL을 실행하지 않았다.** 기존 DB에서 토큰 API를
  사용하기 전에 위 마이그레이션을 적용해야 한다. 앱 시작 시 자동 생성하지 않는다.
- 기존 사용자·문서 테이블의 컬럼과 의존성 파일은 변경하지 않는다.

## Host / Origin 허용 목록

기본값은 localhost·127.0.0.1·IPv6 loopback의 개발용 포트만 허용한다.
Origin은 로컬 개발 주소와 기존 `CORS_ORIGINS`를 허용한다. Origin이 없는 네이티브
개발 도구의 요청도 가능하다. SDK의 DNS rebinding 보호는 활성화되어 있다.

외부 주소에 배포할 때는 **서버 프로세스 환경변수**로 실제 Host와 Origin을 지정한다.
쉼표로 여러 값을 구분할 수 있다. 아래 예시는 파일을 수정하지 않는 PowerShell 설정이다.

```powershell
$env:MCP_ALLOWED_HOSTS = 'api.example.com,api.example.com:443'
$env:MCP_ALLOWED_ORIGINS = 'https://app.example.com'
```

변수 미설정은 기본값, 빈 문자열은 해당 목록 전체 차단이다. 값은 앱 시작 시 읽는다.
이 두 변수는 `os.environ`에서 읽으므로 루트 `.env` 파일에 적는 것만으로는 적용되지
않는다. 브라우저 클라이언트는 기존 API의 CORS 허용 목록도 만족해야 한다.
허용하지 않은 Host는 421, Origin은 403으로 거절한다. HTTPS·프록시·배포 설정은
이번 변경에 포함하지 않는다.

## 범위와 후속 변경

- 웹 JWT는 토큰 관리 API에만 사용하고 MCP 접속에는 PAT만 허용한다.
- PAT는 refresh 토큰을 발급하지 않는다. 만료 전에 새 PAT를 발급해 연결 설정을
  교체하고 기존 PAT를 폐기한다. 관리 화면 UI는 이번 구현에 포함하지 않는다.
- OAuth discovery·브라우저 연결 승인·토큰 교환은 구현하지 않았다.
  OAuth 연결을 추가하려면 별도 인증 서버 흐름이 필요하다.
- HTTPS와 호출 제한은 배포 단계에서 별도로 설정해야 한다.

## 검증

테스트는 이 폴더 안에 두고, 외부 DB 대신 인메모리 SQLite에 관련 테이블을 만들어
실제 모델·SQL을 검증한다. 영구 DB와 파일 DB는 만들거나 변경하지 않는다.
`test_server.py`는 실제 부모 FastAPI lifespan과 MCP SDK를 실행한 ASGI HTTP 요청으로
연결·도구 조회·개인 토큰 인증을 검증한다. `test_tokens.py`는 웹 JWT 인증을 포함한
발급·목록·폐기 API와 발급→MCP 호출→폐기→차단 흐름을 검증한다.
PostgreSQL DDL 컴파일도 검사하지만 운영 PostgreSQL 마이그레이션 실행을 대신하지는 않는다.
Redis 종료 호출만 대체하며 실제 Redis 서버도 필요하지 않다.
`test_documents.py`는 가짜 Redis와 임시 로컬/S3 모의 저장소를 사용해 MCP 호출부터
브라우저 업로드, 완료 상태 조회, 원본 다운로드, 링크·토큰·권한 변경까지 검증한다.
PowerShell에서 backend를 작업 디렉터리로 실행한다.

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -B -m pytest app/mcp/tests -q -p no:cacheprovider -o asyncio_default_fixture_loop_scope=function
.\.venv\Scripts\ruff.exe check --no-cache app/api.py app/db/models.py app/mcp app/mcp_tokens
```
