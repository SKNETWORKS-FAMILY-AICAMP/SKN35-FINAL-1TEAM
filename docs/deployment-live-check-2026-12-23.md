# HTTPS 배포 서버 외부 점검

- 대상: https://15.164.142.164
- 시각: 2026-12-23 00:26–00:28 UTC
- 방법: 외부 curl 요청, 기본 인증서 검증 사용(-k 미사용), 저장소 라우팅 설정 대조.
- 범위: 비로그인 연결·프록시·입력 검증. 서버 설정과 운영 데이터는 변경하지 않음.

| 요청 | 실제 결과 | 판정 |
|---|---|---|
| HTTPS / | 200, 프런트엔드 HTML | 접속 및 클라이언트 TLS 검증 통과 |
| HTTP / | 308, Location: https://15.164.142.164/ | 전환 정상 |
| GET /docs, /redoc | 200, HEADY SPA HTML | API 문서 제공 실패 |
| GET /openapi.json | 200, text/html, HEADY SPA HTML | 스키마 제공 실패 |
| GET /api/docs, /api/openapi.json | 404 JSON | 대체 경로도 문서 미제공 |
| GET /api/v1/users/me, /projects, /companies, /notifications, /documents, /mcp-auth | 각각 401 JSON | 비로그인 인증 요구 및 프록시 도달 확인 |
| POST /api/v1/assistant/ask, 빈 객체 | 401 JSON | 인증 요구 확인, AI 응답은 미검증 |
| POST /api/v1/auth/login, 빈 객체 | 422, email/password 필수 | 입력 검증 정상 |
| POST /api/v1/auth/refresh, 쿠키 없음 | 401 | 비로그인 처리 정상 |
| OPTIONS /api/v1/auth/login, 동일 출처 | 200, 허용 Origin 일치 | CORS 정상 |
| GET /.well-known/oauth-authorization-server 및 /mcp/oauth 접미 경로 | 200 JSON | issuer 및 관련 URL 모두 운영 HTTPS 주소 |
| GET /.well-known/oauth-protected-resource/mcp/protocol, 끝 / 포함 경로 | 200 JSON | resource=https://15.164.142.164/mcp/protocol/ |
| GET /mcp/protocol/ | 401, WWW-Authenticate에 HTTPS discovery URL | MCP 인증 경계 도달 |
| POST /mcp/protocol, initialize 요청 시도 | 리다이렉트 없이 401 | 끝 / 없는 경로도 인증 경계 도달, 초기화 성공 여부는 미검증 |
| GET /mcp/oauth/authorize, 매개변수 없음 | 400 invalid_client | OAuth 오류 응답 정상 |
| POST /mcp/oauth/token, 클라이언트 인증 없음 | 401 invalid_client | OAuth 오류 응답 정상 |
| OPTIONS /mcp/oauth/token, Origin https://chatgpt.com | 204, Allow-Origin * | 공개 OAuth CORS 정상 |
| OPTIONS /mcp/protocol/, Origin https://chatgpt.com | 400 Disallowed CORS origin | 해당 Origin 브라우저 직접 호출 제한 |
| GET /oauth/mcp | 200 SPA, no-store/no-referrer/CSP | 승인 화면 진입 경로 및 헤더 확인 |
| /api/v1/notifications/ws HTTPS Upgrade | 101 Switching Protocols | WebSocket 프록시 전환 정상. 인증 메시지 없이 5초 후 테스트 종료(timeout). 알림 수신 미검증 |

## 확인된 문제와 권장 수정

Swagger/OpenAPI 경로가 프런트엔드 SPA fallback으로 들어간다. 로컬 `backend/app/main.py`는 FastAPI 기본 문서 경로를 사용하지만 `frontend/nginx.locations.conf`에는 `/docs`, `/redoc`, `/openapi.json`의 백엔드 전달 설정이 없다. 관측 결과와 일치하므로 해당 경로의 명시적 프록시 추가가 필요하다. Swagger의 `/docs/oauth2-redirect`도 함께 고려한다. 이번 점검에서는 코드를 수정하거나 배포하지 않았다.

MCP protocol의 chatgpt.com CORS 거절은 서버 간 연결 실패의 증거가 아니다. 실제 사용 클라이언트가 브라우저에서 직접 요청하는지, 어떤 Origin을 보내는지 확인한 뒤 필요한 Origin만 CORS 및 MCP 허용 설정에 추가한다.

## 테스트 계정 제공 후 추가 검증

제공받은 테스트 계정으로 `tests/deployment/live-auth.mjs`를 실행했다. 비밀번호 및 토큰은 파일이나 출력에 저장하지 않았다.

- 로그인 200, refresh 쿠키 Secure/HttpOnly/SameSite=lax 확인.
- 사용자·회사·알림·MCP 연결 목록 200.
- 프로젝트 목록 200(1개), 프로젝트 상세 200, 문서 목록 200(6개), 감사 로그 200.
- 웹 refresh 200, 인증된 WSS에서 `connected` 수신.
- 테스트 OAuth 클라이언트 등록 201, PKCE 승인 303, 승인 컨텍스트/승인/토큰 교환 200. 콜백 state/issuer 일치.
- MCP initialize, tools/list(16개), whoami, list_my_projects 모두 200, 도구 오류 없음.
- OAuth refresh 200. 테스트 토큰 폐기 200 후 MCP 접근 401 확인. 웹 로그아웃 204.
- 테스트 권한은 mcp:connect/documents:read로 제한했다. 테스트용 OAuth 클라이언트 등록 레코드와 폐기된 연결 기록은 서버에 남는다.

이번 추가 검증에서 업로드·분석·AI 질의·다운로드·승인/반려는 실행하지 않았다. 실제 외부 MCP 앱 UI와의 연동, 알림 이벤트 전달은 별도 검증 대상이다.

## Swagger 수정

`frontend/nginx.locations.conf`(운영 HTTPS)와 `frontend/nginx.conf`(로컬 HTTP)에 `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json` 백엔드 프록시를 추가했다. 기존 HTTPS 통합 테스트에 네 경로의 백엔드 도달 및 HTTPS 전달 헤더 검증을 추가했다. 로컬 Docker 엔진이 실행 중이지 않아 통합 테스트는 실행하지 못했다. `git diff --check`와 Node 테스트 스크립트 구문 검증은 통과했다.

운영 서버 적용은 미완료다. 기존 SSH 키를 사용한 엄격한 호스트 검증 접속은 신뢰된 서버 호스트 키가 없어 실패했다. 호스트 검증을 끄거나 임의로 키를 신뢰하지 않았다. 검증된 SSH 접속이 준비되거나 통상 배포 절차로 변경을 전달한 후 frontend를 재빌드·재시작하고 nginx -t 및 공개 문서 URL을 재확인해야 한다.

## 최초 점검 당시 제한

테스트 계정 또는 MCP OAuth 인증 정보가 없어 로그인 성공, refresh 쿠키 Secure 속성, 인증된 API 데이터 조회, OAuth 승인·토큰 발급, MCP initialize/tools/list/조회 도구 호출은 확인하지 못했다. 문서 업로드·다운로드·분석 스트리밍 및 실제 WebSocket 알림 수신도 미검증이다. 현재 결과만으로 DB·Redis·AI 서비스와 전체 MCP 연동이 정상이라고 판단할 수 없다.

## Codex 플러그인의 OAuth 자동 검색 오류 추가 조사

사용자 오류: OAuth 설정을 찾지 못했습니다. 서버 URL을 확인하거나 설정을 직접 입력하세요.

2026-12-23 추가 실측에서 아래 자동 검색 전체가 끝 슬래시 유무 양쪽 모두 통과했다.

1. MCP URL에 비로그인 initialize POST → 401, WWW-Authenticate resource_metadata URL 제공.
2. 해당 resource metadata GET → 200 JSON, authorization_servers=https://15.164.142.164/mcp/oauth.
3. issuer로부터 구성한 /.well-known/oauth-authorization-server/mcp/oauth GET → 200 JSON.
4. issuer 정확한 일치, S256 제공, 승인·토큰·등록 엔드포인트가 해당 issuer 아래인지 확인.

/.well-known/oauth-authorization-server/mcp/protocol 은 404지만 위 discovery에서 요구되는 경로는 /mcp/oauth 접미 경로다. 이 404 자체를 원인으로 확정할 수 없다.

설치된 Codex 26.1215.9514.0 UI 코드의 동일 오류 문구는 플러그인 생성 화면에서 발생한다. 이 화면은 OAuth discovery를 로컬에서 직접 수행하지 않고 OpenAI API POST /aip/connectors/mcp/oauth_config 에 요청하며, 응답의 oauth_config가 없거나 요청이 실패하면 자동 검색 실패 상태를 표시한다. 따라서 로컬에서 성공한 테스트만으로 OpenAI 측 조회 성공을 보장할 수 없다. 이 API의 실제 실패 응답 또는 운영 서버 접근 로그가 없어 정확한 원인은 미확정이다. IP 주소 차단·인증서 호환성·특정 경로 조회 실패는 확인된 사실이 아니다.

고급 OAuth 설정 수동 입력 시 사용할 검증된 값:

| 항목 | 값 |
|---|---|
| MCP URL / Resource | https://15.164.142.164/mcp/protocol/ |
| Authorization server base / Issuer | https://15.164.142.164/mcp/oauth |
| Auth URL | https://15.164.142.164/mcp/oauth/authorize |
| Token URL | https://15.164.142.164/mcp/oauth/token |
| Registration URL | https://15.164.142.164/mcp/oauth/register |
| Client mode | DCR |
| PKCE | S256 |
| 최소 연결·조회 테스트 scope | mcp:connect documents:read |

수동 입력 후의 실제 Codex 플러그인 생성/연결은 아직 확인하지 않았다. 자동 검색에 대한 추측만으로 issuer를 바꾸거나 CORS를 확장하지 않았다.

## Codex DCR 등록 실패 추가 조사

사용자가 DCR을 선택했지만 OAuth 클라이언트 등록 실패 오류를 확인했다. 실제 서버의 `/mcp/oauth/register`에 ChatGPT stable callback `https://chatgpt.com/connector_platform_oauth_redirect`, scope `mcp:connect documents:read`, authorization_code/refresh_token grant, code response를 지정하고 인증 방식 세 가지를 각각 확인했다.

| 인증 방식 | 응답 | 반환 필드 확인 |
|---|---|---|
| none | 201 | client_id 있음, secret 없음 |
| client_secret_post | 201 | client_id 및 secret 있음 |
| client_secret_basic | 201 | client_id 및 secret 있음 |

비밀값은 출력하거나 저장하지 않았다. 진단용 OAuth 클라이언트 등록 레코드 3개가 추가되었으며 사용자 로그인·권한 승인·토큰 발급은 하지 않았다. 이 결과는 DCR 지원 및 세 방식의 기본 등록 성공을 입증하지만 OpenAI 측에서 보낸 실제 요청과 응답을 입증하지 않는다.

현재 서버는 private_key_jwt 및 OIDC를 제공하지 않는다. 지원하지 않는 token_endpoint_auth_method, 허용 목록 밖의 callback host, mcp:connect 누락 또는 미지원 scope는 등록을 거절한다. 이들이 실제 실패 원인인지 확인하려면 Codex 고급 설정 전체 또는 실패한 등록 요청의 오류 응답이 필요하다. DCR 미지원이나 포트 오류로 단정할 수 없다.

## 설정 스크린샷 및 실제 Codex 로그 확인

사용자가 제공한 1–4.png에서 MCP URL, Auth/Token/Registration URL, authorization server base, resource, PKCE S256, OIDC 비활성 설정은 서버 구성과 일치한다. Scope 입력란은 비어 있다. 같은 callback과 client_secret_post 방식으로 scope를 생략한 요청 및 빈 문자열 요청을 각각 시험했고 모두 201로 등록됐다. 진단용 클라이언트 레코드 2개가 추가되었으며 사용자 권한 토큰은 발급하지 않았다. 따라서 scope 공란을 등록 실패 원인으로 확정할 수 없다.

Codex 로컬 로그에서 2026-12-23T00:42:38.351Z에 POST /aip/connectors/mcp/oauth_config 요청이 status=500, detail=Request timeout으로 실패한 기록을 확인했다. 앞선 OAuth 자동 검색 오류에는 실제 시간 초과 증거가 있다. 이후의 DCR 등록 오류에 대한 상세 실패 기록은 발견하지 못했다. 이 로그만으로 EC2 방화벽, IP 주소 정책, 인증서 문제 중 하나를 확정하거나 DCR 오류까지 동일 원인이라고 단정할 수 없다.

## 등록 요청이 백엔드 로그에 없는 경우의 진단 설정

사용자는 Codex 등록 시 backend에 /mcp/oauth/register 호출 기록이 없다고 확인했다. 기존 Nginx OAuth 경로는 access_log off이므로 backend 로그만으로 Nginx 도달 여부를 판단할 수 없다. 16k 요청 제한처럼 Nginx가 직접 거절하는 경우도 구분해야 한다.

로컬 Nginx 설정에 등록 경로 전용 JSON 접근 로그를 추가했다. method, 쿼리를 제외한 path, status, upstream_status, 요청/백엔드 처리 시간과 타임스탬프만 기록하며 자격 증명·본문·쿼리는 기록하지 않는다. 다른 OAuth 경로의 접근 로그 비활성 설정은 유지한다. 운영 반영은 아직 하지 않았다.

실제 Nginx로 HTTP 설정 문법 검사를 통과했고, 격리 Docker HTTPS 통합 테스트 17개도 통과했다. 정상 backend 전달과 Nginx 413 차단이 로그에서 구분되는지, 쿼리의 테스트 비밀값이 JSON 접근 로그에 포함되지 않는지를 확인했다. 테스트 전용 컨테이너와 볼륨은 종료 시 정리했다.

변경된 frontend 설정을 운영 서버에 반영한 후:

```bash
docker compose -f docker-compose.prod.yml up -d --build --no-deps frontend
docker compose -f docker-compose.prod.yml exec -T frontend nginx -t
docker compose -f docker-compose.prod.yml logs -f --tail 0 frontend | grep --line-buffered mcp_registration
```

별도 터미널에서 아래 요청으로 로그가 보이는지 먼저 확인한다. GET은 등록 작업이나 토큰 발급을 하지 않으며 FastAPI에서 405를 반환해야 한다.

```bash
curl -i https://15.164.142.164/mcp/oauth/register
```

그 다음 Codex 플러그인을 재시도한다. 기본 확인 요청은 보이는데 Codex 요청은 전혀 보이지 않으면, Codex/OpenAI 측의 요청 시작 여부부터 TLS/외부 네트워크 구간을 확인한다. status=413 및 upstream_status 공란은 Nginx 차단, 502/504는 upstream 통신 오류, upstream_status=400/429/503은 backend 응답, upstream_status=201은 등록 성공 후 클라이언트 처리 문제를 조사할 근거다. 그 자체로 IP 주소 정책을 확정하지 않는다.
