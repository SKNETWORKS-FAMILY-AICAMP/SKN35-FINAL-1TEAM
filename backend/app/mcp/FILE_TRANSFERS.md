# MCP 채팅 첨부파일 업로드와 다운로드

업로드는 OAuth로 인증한 `upload_document` 도구가 채팅 첨부파일 원본을 받아 기존 문서 서비스로 저장한다.
사용자가 별도 페이지에 방문해 파일을 다시 선택하지 않는다. 다운로드는 기존의 5분 링크 방식이다.

## 클라이언트 지원 범위

- ChatGPT: 도구에 `_meta["openai/fileParams"]: ["file"]`를 선언한다. ChatGPT가 첨부파일의 임시 다운로드 URL과 ID를 도구 인자로 전달한다.
- 다른 MCP 클라이언트: 동일한 파일 참조 객체를 전달할 수 있어야 한다. MCP 연결과 OAuth 인증만으로 첨부파일이 자동 전달되지는 않는다.
- Claude: 공식 안내상 사용자가 직접 추가한 커스텀 커넥터/MCP 서버는 기본 파일 전송을 지원하지 않는다.
  따라서 이 변경으로 Claude 커스텀 커넥터의 직접 첨부 업로드가 가능해졌다고 보장하지 않는다.
- 실제 ChatGPT/Claude 계정 연결은 검증하지 않았다. 배포 후 연결의 도구 목록을 새로고침해 `upload_document`와 파일 입력 메타데이터를 반영해야 한다.

공식 문서:

- [ChatGPT 파일 입력 규격](https://developers.openai.com/plugins/reference#define-file-inputs)
- [Claude 파일 전송 지원 범위](https://support.claude.com/en/articles/18534325-send-files-to-connected-apps-and-save-files-from-them)

## 도구와 경로

모든 도구는 `POST /mcp/protocol/`의 `tools/call`로 호출한다. 공통으로 `mcp:connect`가 필요하다.

| 도구 | 인자 | 추가 OAuth scope | 결과 |
| --- | --- | --- | --- |
| `whoami` | 없음 | 없음 | 현재 사용자 식별 정보 |
| `list_documents` | `project_id` | `documents:read` | 열람 가능한 HEAD 문서 목록 |
| `upload_document` | `project_id`, `file`, 선택 `filename` | `documents:upload` | 실제 저장 결과와 `upload_id` |
| `download_document` | `version_id` | `documents:read` | 다운로드 URL·만료 시각·resource_link |

파일 HTTP 경로는 `GET /mcp/files/downloads/{ticket}`만 제공한다.
기존 `/mcp/files/uploads/{ticket}` GET/POST와 `prepare_document_upload`, `get_document_upload_status` 도구는 제거했다.
웹 화면의 기존 `/api/v1/documents/upload-document`와 문서 서비스 로직은 그대로다.

## 파일 입력 계약

`file`은 모델이 원본 파일을 텍스트로 재작성하는 인자가 아니라 클라이언트가 채우는 첨부파일 객체다.
네 속성을 모두 string으로 스키마에 선언하고 `download_url`, `file_id`만 필수로 둔다.

```json
{
  "project_id": 10,
  "file": {
    "download_url": "https://files.oaiusercontent.com/temporary-file?signature=...",
    "file_id": "file-example",
    "mime_type": "application/pdf",
    "file_name": "요구사항.pdf"
  }
}
```

`file_name`이 생략되면 선택 인자 `filename` 또는 원본 HTTP Content-Disposition의 파일명을 사용한다.
어느 곳에도 올바른 파일명이 없으면 오류를 반환해 원본 파일명을 요청한다. 확장자를 임의로 바꾸지 않는다.
`mime_type`은 힌트이며 기존 문서 서비스의 파일 내용 검증을 대신하지 않는다.
서버 로컬 경로·채팅의 내부 경로·Base64·추출 텍스트를 파일 원본 대신 받지 않는다.

## 사용자 업로드부터 완료까지

1. 사용자가 ChatGPT에서 헤디를 OAuth로 연결한다. 기존 헤디 계정으로 로그인하고
   `mcp:connect`, `documents:upload` 등 요청한 권한을 승인한다. 액세스 토큰은 MCP 요청 헤더에 사용한다.
2. 사용자가 채팅에 PDF·문서 등 파일을 첨부하고 대상 프로젝트에 업로드해 달라고 요청한다.
   첨부파일 원본은 먼저 AI 호스트에 올라간다. 이 단계만으로 헤디 서버에 저장된 것은 아니다.
3. AI가 `upload_document`를 선택한다. 호스트가 fileParams 계약에 따라 첨부파일의
   `download_url`, `file_id`, 제공 가능한 `file_name`, `mime_type`을 채워 MCP 호출을 보낸다.
4. MCP 인증 미들웨어는 액세스 토큰 해시로 `mcp_auth`를 조회해 resource·만료·폐기·회전 상태와
   현재 DB 사용자·회사·접근 정책을 검사한다. 토큰 사용 시각 commit이 성공해야 도구가 실행된다.
5. 도구는 `documents:upload` scope와 같은 회사 프로젝트의 현재 멤버인지 확인한다.
   권한이 없으면 첨부파일 URL에 접속하지 않는다. 최초 DB 세션은 여기서 닫아 외부 파일 수신 동안 연결을 점유하지 않는다.
6. 첨부 어댑터가 원본 파일을 HTTPS로 받아 임시 파일에 스트리밍한다. 임시 다운로드 URL은 서버가 내부에서 사용한다.
   사용자가 열거나 재업로드하는 URL이 아니다. 원본 바이트를 모델 문장으로 변환하지 않는다.
7. 파일 수신 후 새 DB 세션에서 액세스 토큰·scope·사용자·회사·현재 정책을 재검증한다.
   수신 중에 연결이 폐기·만료·회전되거나 scope를 잃었으면 저장을 거절한다.
8. 기존 `documents.service.upload_document_file()`을 호출한다. 프로젝트 멤버 권한을 다시 검사하고
   파일명·50MB 제한·허용 확장자·내용·설정된 바이러스 스캐너를 검증한 뒤 원본의 SHA-256 해시를 계산한다.
9. 회사별 local/S3 임시 영역에 UUID 이름으로 원본을 저장하고, 기존
   `documents:upload:{upload_id}` Redis 키에 소유자·회사·프로젝트·원본명·크기·해시·저장소 키를 24시간 보관한다.
   기존 사전 파싱 작업 등록도 실행한다. 업로드 전송권이나 브라우저 완료 상태 기록은 생성하지 않는다.
10. 같은 MCP 호출의 응답으로 `status: uploaded`, `upload_id`, 원본 파일명·크기·프로젝트 ID를 반환한다.
    AI는 실제 성공 응답을 받은 후 완료를 안내한다. 성공·실패·취소 후 수신용 임시 파일과 소켓을 정리한다.

```json
{
  "status": "uploaded",
  "project_id": 10,
  "upload_id": "32자리 UUID hex",
  "original_filename": "요구사항.pdf",
  "file_size": 204800,
  "message": "첨부파일을 임시 저장했습니다. 문서 분석·제출은 별도입니다."
}
```

성공 데이터는 MCP `structuredContent`와 JSON 텍스트 content에 함께 반환한다.
서명된 다운로드 URL·OAuth 토큰·내부 저장소 키는 응답에 포함하지 않는다.
다시 호출하면 새 업로드가 생성되므로 성공한 요청을 불필요하게 재실행하지 않는다.

**업로드 완료는 기존 웹과 같은 임시 원본 저장 단계다.** document_version을 생성하거나 분석·승인 요청까지 완료하지 않는다.
후속 분석/제출은 기존 `upload_id`를 사용한다. 해당 단계의 MCP 도구는 이번 변경에 포함하지 않는다.

## 첨부파일 수신 정책

```dotenv
MCP_ATTACHMENT_DOWNLOAD_HOSTS=["files.oaiusercontent.com"]
MCP_ATTACHMENT_DOWNLOAD_TIMEOUT_SECONDS=90
```

- 허용 목록은 정확한 DNS 호스트명이다. 다른 AI 호스트가 파일 참조를 제공하면 실제 다운로드 호스트를 관리자가 추가한다.
  사용자 인자로 허용 목록을 바꾸거나 임의의 웹 URL을 가져오지 않는다.
- HTTPS 443만 허용하며 URL 자격 증명·IP 리터럴·fragment·잘못된 포트·제어 문자를 거절한다.
- DNS에서 사설망·loopback·link-local·multicast 주소가 섞이면 거절한다. 확인한 공개 IP에 연결하고 원래 호스트명으로 TLS 인증서/SNI를 검증한다.
- 리다이렉트와 HTTP 압축 응답은 받지 않는다. OAuth·쿠키·환경 프록시/인증 정보를 외부 파일 호스트에 전달하지 않는다.
- Content-Length 사전 검사와 실제 스트림 크기 검사를 함께 수행한다. 최대 50MB이며 시간 제한이 지나면 연결을 중단한다.
- 메모리 임시 버퍼는 2MB이며 이후 OS 임시 파일을 사용한다. 네트워크 수신은 작업 스레드에서 실행한다.
- 만료된 링크·일부만 수신된 파일·다운로드 실패는 성공으로 응답하지 않는다. 클라이언트가 새 첨부파일 참조를 전달해야 한다.

## 다운로드

1. `list_documents(project_id)` 결과의 `headVersionId`를 선택해 `download_document(version_id)`를 호출한다.
2. OAuth·scope·문서 열람 권한을 확인한 뒤 5분 다운로드 전송권을 Redis에 기록한다.
3. AI가 반환된 링크를 안내하고 사용자가 클릭하거나 클라이언트가 GET한다.
4. 원래 OAuth 토큰과 현재 문서 권한을 재검증하고 기존 `FileResponse`로 local/S3 원본을 반환한다.

다운로드 전송권 URL은 임시 자격 증명이다. 별도 OAuth 헤더를 추가하지 않으며 공유하지 않는다.
전송권은 5분 동안 재사용할 수 있고 Range 요청을 지원한다. 토큰 만료·회전·폐기나 문서 권한 변경 시 거절한다.

## 검증과 적용

테스트는 실제 MCP SDK·FastAPI·SQLite·가짜 Redis·HTTP 수신 모의 객체·임시 local/S3 모의 저장소로 검증한다.
OAuth 승인부터 직접 업로드, 파일 입력 스키마, 수신 전/후 권한 검사, 원본 보존, 크기·시간·URL 제한, 실패 정리와 다운로드 회귀를 검사한다.
외부 AI 계정의 실제 첨부파일 전달은 배포 후 확인해야 한다. OAuth 설정과 DB 전환(`00_sync_schema.sql`) 방법은 [OAuth 가이드](README.md)를 참고한다.
