# MCP 문서 파일 전송

문서 목록·업로드 준비·업로드 상태 조회·다운로드 링크 발급은 MCP 도구로 제공한다.
파일 본문은 HTTP로 전송하며 기존 `app/documents/service.py`의 업로드·다운로드
서비스를 호출한다. 파일을 Base64로 변환해 모델 입력/출력에 싣지 않는다.

## 도구와 HTTP 경로

모든 MCP 도구는 `/mcp/protocol/`의 `tools/call`로 호출한다.

| 도구 | 인자 | 추가 PAT scope | 결과 |
| --- | --- | --- | --- |
| `list_documents` | `project_id` | `documents:read` | 열람 가능한 HEAD 문서 목록, `headVersionId` |
| `prepare_document_upload` | `project_id` | `documents:upload` | 업로드 URL, 업로드 페이지 URL, `transfer_id` |
| `get_document_upload_status` | `transfer_id` | `documents:upload` | 업로드 상태와 완료 시 `upload_id` |
| `download_document` | `version_id` | `documents:read` | 다운로드 URL과 MCP `resource_link` |

공통으로 `mcp:connect` scope가 필요하다. `whoami`도 계속 사용할 수 있다.

| 메서드 | 경로 | 동작 |
| --- | --- | --- |
| GET | `/mcp/files/uploads/{ticket}` | 파일 선택용 HTML 페이지 |
| POST | `/mcp/files/uploads/{ticket}` | multipart의 `file` 한 개를 기존 업로드 서비스로 저장 |
| GET | `/mcp/files/downloads/{ticket}` | 기존 다운로드 서비스의 `FileResponse` 반환 |

`mcp/router.py`가 파일 전송 등 MCP용 HTTP API를 `/mcp` 아래에 모아 등록한다.
파일 전송 라우터는 `mcp/routers/files.py`에 정의한다.
`main.py`는 이 HTTP 라우터와 `/mcp/protocol` SDK 마운트를 연결한다. `/mcp/files/`는
파일 전송권으로 인증하고, MCP 프로토콜 엔드포인트 `/mcp/protocol/`는 PAT로 인증한다.

HTTP 전송 URL에는 PAT 헤더를 추가하지 않는다. URL의 무작위 전송권이 해당 파일 작업의
권한이 된다. URL은 발급 후 5분 동안 유효하며, 원래 PAT가 폐기·만료되면 사용할 수 없다.
업로드는 POST를 시작할 때 Redis `GETDEL`로 전송권을 한 번만 소비한다. 페이지 GET은
소비하지 않는다. 업로드 도중 실패하면 새 링크를 발급받아 다시 전송한다.
다운로드 링크는 5분 동안 재사용 가능하며 Range 요청도 기존 `FileResponse`가 처리한다.

## Claude / ChatGPT에서 사용하는 방식

현재 구현은 채팅 첨부파일이 자동으로 MCP 서버에 전달된다고 가정하지 않는다.
파일 전송을 직접 수행하는 클라이언트는 `upload_url`에 파일을 POST하면 된다.
그 기능이 없는 환경에서는 AI가 `upload_page_url`을 사용자에게 제공하고, 사용자가
브라우저에서 파일을 선택한 뒤 AI가 `get_document_upload_status`로 완료를 확인한다.
채팅에 이미 첨부한 파일이라도 업로드 페이지에서 다시 선택해야 할 수 있다.

- Claude: 공식 커스텀 커넥터 설정에서 API key → Authorization: Bearer를 사용할 수 있다.
  여기에 기존 `/api/v1/mcp-tokens`에서 발급한 PAT를 등록한다. 조직 커넥터의 고정 자격
  증명은 공유될 수 있으므로 실제 배포에서 사용자별 연결 정책을 확인한다.
- ChatGPT 웹: 공식 커스텀 MCP 인증 선택지는 OAuth, No authentication, 혼합 인증이다.
  현재 서버는 PAT 필수이므로 **현재 상태로 ChatGPT 웹에 직접 연결할 수 없다.**
  이번 작업은 파일 기능만 구현하며 OAuth discovery·로그인·코드 교환은 후속 작업이다.
  인증 어댑터가 준비되면 동일한 도구와 업로드 페이지/다운로드 링크 흐름을 사용한다.
- 실제 Claude/ChatGPT 계정에 커넥터를 등록하는 검증은 수행하지 않았다.

공식 근거:

- [Claude 커스텀 커넥터와 파일 전송 지원](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
- [ChatGPT 커스텀 MCP 연결과 인증 방식](https://developers.openai.com/api/docs/guides/custom-mcp-server)
- [MCP 도구 결과와 resource_link](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

## 업로드 처리 순서

1. 사용자가 AI에게 프로젝트의 파일 업로드를 요청한다.
2. AI가 `prepare_document_upload(project_id)`를 호출한다.
3. 기존 MCP 인증 미들웨어가 PAT 해시·만료·폐기·계정·회사·`mcp:connect`를 검사한다.
4. 도구가 `documents:upload`를 검사하고, 별도 DB 세션으로 기존 문서 서비스의
   `validate_document_upload()`를 호출해 같은 회사 프로젝트의 현재 멤버인지 확인한다.
5. 서버가 무작위 256비트 전송권을 생성한다. Redis에는 전송권 해시를 키로 사용해
   원래 PAT ID·사용자·회사·프로젝트·미리 생성한 upload ID·만료 시각을 기록한다.
   전송권은 5분, 사용자 확인용 상태 기록은 24시간 보관한다. SQL 테이블은 추가하지 않는다.
6. 도구는 `status: awaiting_upload`, `upload_page_url`, `upload_url`, `transfer_id`,
   `expires_at`, 최대 파일 크기를 반환한다. **이 시점에는 파일이 저장되지 않았다.**
7. 사용자가 페이지에서 파일을 선택하거나, 클라이언트가 `upload_url`에 파일을 POST한다.
   `project_id`, `user_id`, 저장 경로를 POST로 받지 않고 서버의 전송권 기록을 사용한다.
8. HTTP 경계가 원래 PAT와 사용자·scope·현재 접근 정책을 다시 검사한다.
   인증 갱신 commit을 확인하고 전송권을 원자적으로 소비한 뒤 프로젝트 멤버 권한을 다시 검사한다.
9. `upload_document_file()`이 기존 방식으로 파일명·50MB 제한·허용 확장자·내용과
   설정된 바이러스 스캐너를 검사한다. 임시 OS 파일에서 해시를 계산하고,
   선택한 저장소(local 또는 S3)의 `company_{id}/temp/` 아래 원본을 저장한다.
10. 기존 `documents:upload:{upload_id}` Redis 기록에 소유자·프로젝트·파일명·크기·해시·
    저장소 키를 24시간 기록하고, 기존 사전 파싱 작업 등록 로직을 실행한다.
    JSON 클라이언트는 HTTP 201과 업로드 메타데이터를 받고, 브라우저는 완료 페이지를 본다.
11. 사용자가 채팅으로 돌아오면 AI가 `get_document_upload_status(transfer_id)`를 호출한다.
    도구는 현재 PAT scope와 상태 기록의 사용자·회사 소유권 및 프로젝트 권한을 확인한다.
    기존 업로드 Redis 기록이 실제로 존재하고 소유 정보가 일치할 때만 `status: uploaded`와
    `upload_id`, 원본 파일명, 크기를 반환한다. 저장소 키와 PAT 정보는 반환하지 않는다.
12. AI가 실제 업로드 완료를 안내한다. 링크 발급이나 사용자 진술만으로 성공을 판정하지 않는다.

완료 상태 예시:

```json
{
  "status": "uploaded",
  "project_id": 10,
  "upload_id": "32자리 UUID hex",
  "original_filename": "요구사항.pdf",
  "file_size": 204800,
  "message": "파일을 임시 저장했습니다. 문서 분석·제출은 별도입니다."
}
```

업로드되지 않은 경우 `awaiting_upload`, 소비했지만 완료 기록이 없는 경우
`not_completed`, 전송 만료 시각이 지난 경우 `expired`를 반환한다.
업로드 완료 기록이 있으면 전송 URL의 5분 만료 이후에도 24시간 상태 조회가 가능하다.

**업로드 완료는 문서 등록·분석·승인 요청 완료가 아니다.** 기존 웹과 마찬가지로
`upload_id`를 이후 분석/제출 단계에 전달해야 한다. 이번에는 분석·승인 요청용 MCP 도구를
추가하지 않았다. 기존 REST 분석 API를 사용할 때는 기존 웹 로그인 JWT가 필요하다.

## 다운로드 처리 순서

1. 사용자가 AI에게 프로젝트 문서 다운로드를 요청한다.
2. AI가 `list_documents(project_id)`를 호출한다. 토큰의 `documents:read`와 기존
   프로젝트·문서 공개 범위를 검사하고, 다운로드 가능한 버전 선택에 필요한
   `headVersionId` 등을 반환한다.
3. AI가 선택한 버전 ID로 `download_document(version_id)`를 호출한다.
   문서 ID와 버전 ID는 다르므로 `documentId` 대신 `headVersionId`를 사용한다.
4. `resolve_document_download()`가 기존 `_readable_version()`을 통해 현재 회사·
   프로젝트 멤버·문서 삭제 상태·문서 공개 범위·제출/승인 참여 관계를 검사한다.
5. 서버가 이 버전과 원래 PAT에 한정된 5분 전송권을 Redis에 기록한다.
6. MCP 결과의 `structuredContent`에는 파일명·버전 ID·URL·만료 시각을,
   `content`에는 JSON 텍스트와 `resource_link`를 함께 반환한다.
7. AI가 사용자에게 다운로드 링크를 제공한다. 링크/파일 카드 등 실제 표시 형태는
   클라이언트 지원에 따른다. 링크 발급만으로 사용자의 PC에 파일이 저장되지는 않는다.
8. 사용자가 링크를 클릭하거나 클라이언트가 GET하면 원래 PAT의 현재 상태와 scope,
   사용자·회사·접근 정책을 재검증하고 인증 갱신 commit을 확인한다.
9. 기존 `download_document()`가 **현재 문서 권한을 다시 검사**하고 저장소를 연다.
   링크 발급 이후 멤버 삭제·문서 삭제·공개 범위 변경으로 권한을 잃으면 거절한다.
10. 기존 `FileResponse`로 원본 바이트와 다운로드 파일명을 전송한다. local/S3 저장소의
    `open()` 수명과 응답 종료 후 정리는 기존 서비스의 background 작업을 재사용한다.

## 응답·운영 조건

- MCP 인증 경계의 오류는 HTTP 401/403/503이다. 인증 후 도구 실행 오류는
  MCP `isError: true`와 `status_code`, `message`로 반환한다. 예상하지 못한 내부 오류는
  일반화된 503 안내로 반환하고 DB/파일 경로 상세를 클라이언트에 노출하지 않는다.
- 파일 전송 URL은 해당 작업을 허용하는 임시 자격 증명이다. PAT 원문과 내부 저장소 경로는
  URL/응답에 넣지 않지만, 전송 URL 자체도 공유하지 않고 접근 로그에서 마스킹해야 한다.
- 전송 응답은 `Cache-Control: no-store`, `Referrer-Policy: no-referrer`를 사용한다.
  업로드 HTML은 외부 스크립트 없이 브라우저 기본 폼을 사용한다.
- PostgreSQL(PAT·사용자·문서), Redis(전송권·업로드 정보), 기존 파일 저장소가 필요하다.
  기존 DB에는 앞서 작성된 `02_mcp_personal_tokens.sql`을 적용해야 한다.
- 원격 Claude 연결에는 공개 HTTPS 주소가 필요하다. 로컬 `127.0.0.1` 주소는
  Claude 클라우드에서 접근할 수 없다. `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS`,
  프록시의 외부 Host/HTTPS 전달 설정을 맞춰야 반환 URL도 외부에서 접근 가능하다.
  Nginx는 `/mcp/files/`에 파일 전송 설정을 적용하고, `/mcp/protocol/`을 포함한
  `/mcp/` 경로는 공통 백엔드 프록시로 전달한다.
  Vite의 `/mcp` 프록시는 MCP 프로토콜과 파일 전송 경로를 모두 전달한다.
  Nginx의 파일 전송 경로는 접근 로그를 끈다. 백엔드/앞단 프록시의 URL 마스킹은 배포 시
  별도로 설정한다. 현재 Nginx는 HTTP를 수신하므로 외부 TLS 종료 설정은 여전히 필요하다.
- Redis의 원자적 `GETDEL` 명령을 사용한다(Redis 6.2 이상).
- 단위/통합 테스트는 실제 MCP SDK·FastAPI·SQLite SQL·가짜 Redis·임시 로컬/S3 모의
  저장소를 사용한다. 실제 PostgreSQL/S3/Claude/ChatGPT에 접속하거나 배포하지 않았다.
