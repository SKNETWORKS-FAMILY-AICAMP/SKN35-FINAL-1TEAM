# OpenAI 플러그인 연결 실패 진단

## 확인된 재현

2026-12-23 07:46:00 UTC, 로그인된 Chrome의 ChatGPT 플러그인 추가 화면에서 다음 MCP URL을 입력하고 고급 OAuth 설정을 열어 자동 탐지를 실행했다.

`https://15.164.142.164/mcp/protocol/`

Chrome DevTools Network에서 실제 응답을 확인했다.

```text
POST https://chatgpt.com/backend-api/aip/connectors/mcp/oauth_config
HTTP 404 Not Found
X-Oai-Request-Id: 9b334849-2691-4923-a7fc-e7606c6b83bb
Cf-Ray: a6e5bff8af33eaa1-ICN
```

```json
{"detail":"MCP server https://15.164.142.164/mcp/protocol/ does not implement OAuth"}
```

이 응답은 OpenAI의 탐지 단계가 서버를 OAuth 지원 서버로 인식하지 못했다는 증거다. 서버가 실제로 OAuth를 구현하지 않았다는 확정 진단은 아니다. 수동 입력 후의 DCR 등록 오류와도 구분해야 한다. 실제 DCR 실패 요청의 상세 응답은 별도로 확보해야 한다.

## 이전 점검과 함께 해석

- 사용자 MCP Inspector에서 인증 및 MCP 연결이 성공한다.
- 현재 PC에서 resource metadata와 issuer metadata를 따라가는 표준 discovery가 성공했다.
- none/client_secret_post/client_secret_basic DCR 요청은 각각 201로 성공했다.
- TLS 1.2/1.3, IP SAN, 유효기간 및 Root X1까지의 체인 검증이 통과했다.
- 사용자 서버에서 확인용 GET /mcp/oauth/register는 status=405/upstream_status=405로 기록됐다. 사용자의 플러그인 시도에서는 등록 로그가 없었다.
- 기존 Codex 데스크톱 로그에는 00:42:38 UTC OAuth 설정 API의 HTTP 500 / Request timeout이 기록돼 있다. 이번 웹 재현은 HTTP 404 / does not implement OAuth이므로 서로 다른 관측으로 보관한다.

위 사실은 로컬 클라이언트와 OpenAI 서비스의 탐지/접속 동작이 다르다는 것을 보여준다. IP literal URL 처리, OpenAI 측 외부 접속 경로, 내부 metadata 탐지/정규화가 후보지만 상세 내부 로그가 없으므로 하나로 확정하지 않는다. 포트 생략, DCR 미지원, 기본 scope 공란 또는 인증서 만료로 단정할 근거는 없다.

## 다음 검증

수동 엔드포인트와 DCR, PKCE S256, 최소 권한(mcp:connect documents:read)으로 진단용 생성 요청을 준비했다. 생성 시도에는 실제 OAuth 클라이언트나 플러그인 생성 가능성이 있어 UI 확인 정책에 따라 사용자 확인을 요청했다. 사용자 로그인/권한 승인 없이 OpenAI 생성 API의 실패 상태, 응답 본문과 요청 ID를 확인하는 것이 목적이다.

상세 응답도 원인을 숨긴다면 위 요청 ID, UTC 시각, URL과 서버측 미도달 관측을 OpenAI 지원팀에 전달해야 한다. 계정 쿠키, Authorization 헤더, 액세스 토큰 또는 비밀값은 이 문서에 보관하지 않았다.

## DCR 실패 원문 확보

사용자가 준비된 화면에서 실제 생성 버튼을 눌러 실패시킨 요청을 Chrome Network에서 확인했다.

```text
POST https://chatgpt.com/backend-api/aip/connectors/mcp
HTTP 400 Bad Request
Date: Wed, 23 Dec 2026 07:55:13 GMT
X-Oai-Request-Id: f38e1ad4-58c3-4ba4-86c7-2eea548e0b31
Cf-Ray: a6e5cd6eea8deaa1-ICN
```

```json
{"detail":"The server 15.164.142.164 doesn't support RFC 7591 Dynamic Client Registration"}
```

실제 생성 요청 payload의 registration_url은 `https://15.164.142.164/mcp/oauth/register`로 정확했다. authorization/token URL, issuer base, resource도 서버와 일치했고, pkce_methods=[S256], token_endpoint_auth_methods_supported=[none], use_cimd=false, oidc_enabled=false, base_scopes=[mcp:connect,documents:read]였다. 등록 URL 누락이나 CIMD 오선택이 원인은 아니다. OpenAI가 DCR 미지원이라고 판정하는 내부 이유는 응답에 포함되지 않았다.

## 사전 등록 클라이언트 방식으로 생성 성공

동일한 MCP URL, 동일한 OAuth endpoints를 유지하고 클라이언트 등록 방식만 사용자 정의 OAuth 클라이언트로 변경했다. 이 화면에 표시된 콜백 URI로 서버에 공개 클라이언트를 사전 등록했다.

- Callback: `https://chatgpt.com/connector/oauth/Rru_mU42iYQl`
- Auth method: none (client secret 없음)
- Scopes: mcp:connect documents:read
- 서버의 등록 응답: 201
- 공개 client_id: `91QbSj3MR_8SEULbKK6ufyr8mGjoK-kl`
- 사용자 로그인·권한 승인·사용자 액세스 토큰 발급은 수행하지 않음.

이 ID를 사용자 정의 OAuth 클라이언트 설정에 입력하고 생성한 결과:

```text
POST https://chatgpt.com/backend-api/aip/connectors/mcp
HTTP 200 OK
Date: Wed, 23 Dec 2026 08:02:25 GMT
X-Oai-Request-Id: 1b2b1f7f-d959-4f08-bfa7-45c240352bee
```

`heady-connection-diagnostic` 플러그인이 생성됐고 화면에 `heady-connection-diagnostic(으)로 계속` 버튼이 표시됐다.

플러그인 URL: https://chatgpt.com/plugins/plugin_asdk_app_6b2b800de4ec8191bdf4c4f8eaee5931

생성 오류를 피할 수 있는 실제 동작 방법은 확인됐다. 단, 생성 성공은 OpenAI에서 서버로의 인증·도구 호출 성공을 의미하지 않는다. 사용자가 로그인과 연결 승인을 진행한 뒤 MCP 초기화 및 실제 도구 호출까지 별도로 확인해야 한다. 따라서 전체 원인이 IP literal 차단이라고 확정할 수 없으며, 현재 확보된 차이는 OpenAI의 자동 탐지/DCR 경로 실패와 사전 등록 방식의 생성 성공이다.
