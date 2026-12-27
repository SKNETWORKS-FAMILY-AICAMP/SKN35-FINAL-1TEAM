# MCP 채팅 첨부파일 업로드·분석과 다운로드

업로드는 OAuth로 인증한 `upload_document` 도구가 채팅 첨부파일 원본을 받아 기존 문서 서비스로 검사·저장하고
문서 분석·영향 팀 판정·3줄 요약 파이프라인을 시작한다. 사용자가 승인 요청까지 지시하면
`request_document_approval`로 지정 승인권자에게 제출한다.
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
| `list_my_projects` | 없음 | 없음 | 현재 사용자 소속 프로젝트 ID·이름·상태·생성일·역할 |
| `list_upload_projects` | 없음 | `documents:upload` | 현재 사용자가 멤버인 프로젝트 ID·이름·역할 |
| `get_document_upload_options` | `project_id` | `documents:upload` | 업로드 필수 인자·제한과 웹 후속 단계의 팀·승인자·문서 선택지 |
| `list_documents` | `project_id` | `documents:read` | 열람 가능한 HEAD 문서 목록 |
| `list_pending_approval_requests` | 선택 `project_id` | `documents:read` | 본인에게 지정된 승인 대기 문서와 상세 조회용 DB version_id |
| `list_my_approval_requests` | 선택 `project_id`, `document_name`, `status`, `limit` | `documents:read` | 본인이 제출한 요청의 승인·대기·반려·취소 상태, 승인권자·반려 사유 직접 조회 |
| `get_document_version_detail` | `version_id` | `documents:read` | 저장된 제출본 상세·승인 상태·요약·변경 전후·덮어쓰기 경고 |
| `upload_document` | `project_id`, `file`, 선택 `filename`, `analysis` | `documents:upload` | 검사·저장 후 분석 시작 또는 부족한 인자 안내 |
| `analyze_uploaded_document` | `project_id`, `upload_id`, 선택 `analysis` | `documents:upload` | 재업로드 없이 분석 재개·기존 분석 재사용 |
| `get_document_analysis` | `analysis_id`, 선택 `wait_seconds`(0~20, 기본 10) | `documents:upload` | 진행 상태·변경 분석·영향 팀·3줄 요약·실패 사유 |
| `ask_head_documents` | `project_id`, `question` | `search:read` + `documents:read` | HEAD RAG 질의응답·근거 검증·인용 발췌문 ([검색 가이드](RAG_SEARCH.md)) |
| `approve_document` | `approval_id` | `documents:approve` | 지정 승인권자의 승인·HEAD 반영·결과 및 영향 팀 알림 |
| `reject_document` | `approval_id`, `reject_reason` | `documents:approve` | 지정 승인권자의 사유 필수 반려·결과 알림 |
| `request_document_approval` | `analysis_id`, `teams`, 선택 `exclude_reason`, `summary_override` | `documents:submit` | 승인 요청·지정 승인권자 알림 또는 기존 정책에 따른 즉시 반영 |
| `download_document` | `version_id` | `documents:read` | 다운로드 URL·만료 시각·resource_link |

파일 HTTP 경로는 `GET /mcp/files/downloads/{ticket}`만 제공한다.
기존 `/mcp/files/uploads/{ticket}` GET/POST와 `prepare_document_upload`, `get_document_upload_status` 도구는 제거했다.
웹 화면의 기존 `/api/v1/documents/upload-document`와 문서 서비스 로직은 그대로다.

## 승인권자의 승인 대기 목록과 문서 검토

두 도구는 `documents:read` 권한을 사용하며 업로드·승인 요청 권한은 필요하지 않다.

1. “내가 승인할 문서를 보여줘”라는 요청에는 `list_pending_approval_requests()`를 호출한다.
   `project_id`를 생략하면 현재 소속 프로젝트 전체, 지정하면 해당 프로젝트만 조회한다.
   특정 프로젝트 ID를 모르면 기존 `list_my_projects` 결과에서 선택한다.
2. 기존 `documents.service.list_pending_approval_requests()`를 프로젝트별로 호출한다.
   현재 로그인한 사용자가 지정 승인권자이고 지금도 승인 가능한 역할·소속인 `PENDING` 요청만 반환한다.
   결과의 `requests`에는 프로젝트 ID·이름, 문서명, 제출자, 소유 팀, 요청 시각, 승인 요청 ID와
   DB 버전 ID가 포함된다. `total=0`이면 현재 승인 대기 건이 없다.
3. 선택한 요청의 `version_id`로 `get_document_version_detail(version_id)`를 호출한다.
   기존 `documents.service.get_version_analysis()`의 문서 열람 규칙과 저장 결과를 재사용한다.
   승인 대기 목록의 범위는 본인에게 지정된 요청이며, 상세 조회의 범위는 기존 웹과 동일하게 열람 가능한 버전이다.

```json
{"name": "list_pending_approval_requests", "arguments": {"project_id": 10}}
```

```json
{"name": "get_document_version_detail", "arguments": {"version_id": 42}}
```

상세 결과에는 제출자·승인권자, `approval_status`, 요약, `changes`, 변경 보기 `view`,
덮어쓰기 경고 `overwrite`, 파싱 경고, 영향 팀과 파일 메타데이터가 포함된다.
`status=COMPLETED`는 저장 분석 상태다. 승인 여부는 `approval_status`로 안내하며,
`version_number=null`은 확정 번호가 없는 제출본이다. 새 문서는 비교 대상이 없어 변경 목록이 비어 있을 수 있다.

이 도구의 `version_id`는 DB 버전 ID이며 임시 `analysis_id` 및 `approval_id`와 구분한다.
업로드한 본인의 진행 상태는 기존 `get_document_analysis`로 조회한다.
저장된 분석은 Redis 임시 기록·S3 원본을 다시 읽거나 워커를 실행하지 않는다.
예전 버전에 저장 분석이 없으면 404로 안내하며 결과를 만들어내지 않는다.
내부 저장소 경로·원본 본문·판정 추론 로그는 반환하지 않는다.

조회로 승인·반려·알림 읽음 상태를 바꾸거나 알림을 발송하지 않는다.
HEAD 상세 열람은 웹과 같은 감사 로그 규칙(사용자·버전별 10분 중복 방지)을 재사용하고 채널을 `MCP`로 기록한다.
승인 대기 제출본은 기존 규칙대로 HEAD 열람 로그 대상에서 제외한다.
배포 후 ChatGPT에서 HEADY 도구 목록을 새로고침한다. 기존 연결에 문서 조회 권한이 없으면 해당 권한으로 재연결한다.

## 업로드 값 조회와 누락 처리

1. `project_id`를 모르면 `list_upload_projects()`로 실제 소속 프로젝트를 조회한다.
2. 사용자가 지정한 프로젝트를 식별한 뒤 `get_document_upload_options(project_id)`를 호출한다.
   `upload.arguments`의 프로젝트 ID, 클라이언트의 첨부파일 참조, 확인한 `analysis` 선택값을 `upload_document`에 전달한다.
   허용 확장자·최대 크기는 공통 문서 가드레일의 설정을 반환한다.
3. 프로젝트가 여러 개여서 구분할 수 없으면 사용자에게 프로젝트 이름을 묻는다.
   파일이 없으면 첨부를 요청하고, 파일명을 모든 출처에서 찾지 못하면 원본 파일명을 묻는다.
   사용자·회사·권한 정보는 OAuth에서 얻으므로 사용자에게 ID나 비밀번호를 요청하지 않는다.
4. 프로젝트·첨부파일 필수 인자를 빠뜨린 호출은 MCP 입력 스키마가 거절한다. 없는 값이나 ID를 임의로 생성하지 않는다.
   MCP 서버는 조회 결과·검증 오류를 반환하고, 대화와 추가 질문은 GPT가 수행한다.

`web_analysis`는 기존 웹 분석 API에 필요한 선택지이며 `input_schema`에 MCP `analysis` 객체의 스키마를 제공한다.
`upload_document` 또는 `analyze_uploaded_document`의 **`analysis` 객체 안에** 팀·승인 후보·문서 선택값을 넣는다.
승인자의 `to_user_id`는 일반 사용자 ID가 아닌 `project_member_id`이다. 자기 승인 시 현재 멤버 ID를 사용한다.
팀은 기존 `can_upload` 권한으로 필터링한다. 기존 문서는 `documents:read` scope가 있는 경우에만 조회하고,
열람 가능하며 현재 사용자가 새 버전을 제출할 수 있고 승인 대기 중이지 않은 문서의 HEAD ID를 반환한다.
승인 생략 문서는 `self_approval_allowed`를 반환한다. 조회 이후에도 실제 웹 분석·제출 시 권한과 HEAD를 다시 검사한다.
`web_analysis.available_via_mcp`는 `true`다. `approval_submission`에는 승인 요청 도구와 필요한 권한·인자를 반환한다.

## 웹 API 인자와 MCP 분석 흐름

`documents.service.start_document_analysis()`와 `DocumentAnalysisRequest`를 재사용한다.
서비스의 `/documents/upload-document`와 `/documents/document-analysis` REST 경로를 네트워크로 다시 호출하지 않고,
MCP 인증 사용자와 같은 서비스 함수를 사용한다. 웹의 처리 순서는 변경하지 않는다.

| 웹 분석 인자 | MCP 입력/결정 방법 |
| --- | --- |
| `upload_id` | 업로드 결과를 서버가 전달하며, 질문 후 재개할 때 같은 ID를 사용 |
| `project_id` | `list_upload_projects`로 조회 후 사용자 의도에 맞는 프로젝트 선택 |
| `project_team_id` | `analysis.project_team_id`; 생략하면 신규는 본인 소속 팀, 기존은 선택한 HEAD 소유 팀 |
| `to_user_id` | `analysis.to_user_id`; `project_member_id`이며 자기 승인·승인 생략 또는 단일 후보는 서버에서 결정 |
| `document_id`, `base_version_id` | 기존 문서 선택. 기준 버전이 생략되면 조회한 현재 HEAD 사용. 서비스가 다시 HEAD 일치를 검증 |
| `name`, `document_grade` | 선택값. 기본은 원본 파일명과 `PROJECT_PRIVATE` |

`analysis.document_mode`는 MCP에서 신규(`new`)/기존 문서(`existing`) 의도를 확인하는 값이다.
기존 문서 ID가 있으면 `existing`으로 식별하며, 둘 다 없으면 사용자의 선택을 요청한다.
`to_user_id`를 분석 인자로 사용해도 승인 요청·알림 발송은 하지 않는다.
기존 문서의 조회·분석 및 결과 조회에는 추가로 `documents:read` scope가 필요하다.

1. 업로드와 동기 가드레일 검사가 끝나면 기존 `documents.prepare_upload` 작업이 사전 파싱·마스킹·인젝션 검사를 수행한다.
2. 선택값이 준비되면 기존 분석 서비스를 호출한다. 부족하면 `workflow_status: needs_input`과 `missing_fields`의 질문을 사용자에게 전달한다.
   답변 뒤 `analyze_uploaded_document`를 호출하며 파일을 다시 다운로드하지 않는다.
3. 분석 서비스는 `documents.analyze_version`을 등록한다. 워커가 사전 파싱 캐시를 재사용하고 HEAD 변경 분석을 수행한다.
4. 분석 성공 후 기존 워커가 `impact.summarize`, `impact.judge`를 등록한다. 요약과 영향 팀 결과는 서로 따로 준비될 수 있다.
5. `processing` 응답의 `next_action`에 따라 `get_document_analysis`를 조회한다.
   최대 20초까지만 기다리며, 대기 중 DB 연결을 닫고 매 조회에서 토큰·권한·소유권을 다시 검사한다.
6. 완성된 결과 또는 실패 사유를 GPT가 사용자에게 설명한다. 조회만으로는 DB 문서 버전이나 승인 요청을 생성하지 않는다.
7. 사용자가 승인 요청을 지시했다면 아래 제출 도구로 이어간다.

| 상태 | 사용자에게 안내할 내용 |
| --- | --- |
| `uploaded` + `workflow_status: needs_input` | 파일 검사·저장은 완료. `missing_fields`를 질문하고 같은 파일로 분석 재개 |
| `processing` | 분석 또는 영향 팀·요약 처리 중. `next_action`으로 이어서 조회 |
| `completed` | 분석과 후속 작업 완료. `analysis`·`impact`를 설명하고 승인 요청 지시가 있으면 제출 |
| `completed_with_errors` | 완료된 결과와 `issues`의 실패 사유를 함께 설명. 대체 판정은 확정 결과처럼 안내하지 않음 |
| `failed` | `stage`와 `message`의 실제 실패 사유 설명. 분석 인자 오류면 반환된 `upload_id`로 수정·재개 |

같은 업로드·같은 분석 조건은 Redis의 MCP 분석 매핑과 시작 잠금으로 기존 분석을 재사용한다.
이미 시작한 분석의 조건을 바꾸면 409를 반환한다. 결과 조회는 작업을 다시 등록하지 않는다.
실행에는 기존 Celery 분석·파싱·기본 큐 워커와 Redis가 필요하다.
요약·판정 LLM이 설정되지 않거나 실패한 경우 빈 요약/대체 팀 목록을 전체 성공으로 처리하지 않는다.

## 승인권자의 승인·반려

사용자가 승인 또는 반려를 명시적으로 지시하면 목록의 `approval_id`로 아래 도구를 호출한다.
`version_id`나 임시 `analysis_id`와 혼동하지 않는다. 먼저 `get_document_version_detail`로
제출본·변경점·덮어쓰기 경고를 확인하고 반려 사유가 없으면 사용자에게 묻는다.

```json
{"name": "approve_document", "arguments": {"approval_id": 20}}
{"name": "reject_document", "arguments": {"approval_id": 20, "reject_reason": "요구사항 누락을 보완해주세요."}}
```

두 도구는 `documents:approve` 권한이 필요하다. 기존 연결은 이 권한을 포함하여 OAuth로
재연결해야 하며 클라이언트의 등록된 허용 scope에도 포함되어야 한다.
웹 승인·반려 서비스의 지정 승인권자·회사·현재 역할·소속 검사, 잠금, 파일 처리 및 알림을
그대로 사용한다. 승인은 새 HEAD와 버전 번호를 반영하고 반려는 기존 HEAD를 유지한다.
감사 로그는 `APPROVE`/`REJECT`, `channel=MCP`로 기록한다.
공백뿐인 반려 사유는 400, 권한 부족은 403, 없는 요청은 404,
이미 승인·반려·취소된 요청의 재처리는 409를 반환한다. 재시도로 알림과 감사 로그를 중복 생성하지 않는다.

## 지정 승인권자에게 승인 요청

`request_document_approval`은 웹과 같은 `documents.service.request_document_approval()`과
`ApprovalRequest`를 사용한다. 승인권자는 분석할 때 지정한 `analysis.to_user_id`이며,
새 사용자 ID나 저장소 경로를 인자로 받지 않는다. 사용자·회사·분석 소유권과 현재 프로젝트·승인권한,
기준 HEAD·원본 해시를 기존 서비스에서 검사한다. 기존 문서는 `documents:read`도 필요하다.

```json
{
  "analysis_id": 123456,
  "teams": ["개발팀", "QA팀"],
  "exclude_reason": "",
  "summary_override": ""
}
```

- `analysis_id`는 업로드/분석 응답의 임시 ID다. 제출 뒤 반환하는 실제 DB `version_id`와 구분한다.
- `teams`는 프로젝트의 영향 팀 이름 목록이다. 분석 결과의 `approval_submission.arguments`는
  체크된 팀을 제안한다. 사용자의 선택을 반영하며 대상이 없으면 명시적으로 `[]`를 보낸다.
- `exclude_reason`은 선택 입력이다. `summary_override`는 최대 500자로, 비어 있으면 AI 요약을 사용한다.
  요약 생성에 실패했다면 실패 사유를 안내하고 직접 작성한 요약을 전달할 수 있다.
  분석·영향 팀 판정 준비 여부는 웹의 기존 서비스 규칙으로 확인한다.
- 일반 제출은 `status=PENDING`, `approval_mode=NORMAL`을 반환하고 지정 승인권자에게 기존
  `APPROVAL_REQUEST` 알림을 저장·전송한다. 원본은 기존 S3/local `temp` 경로를 유지한다.
- 자기 승인(`SELF`)·승인 생략(`SKIP`)·경미한 변경(`MINOR`)은 기존 웹 정책대로 즉시 HEAD에 반영하며
  `status=APPROVED`를 반환한다. 이 경우 승인 대기 알림을 생성하지 않는다.
- 같은 분석 ID·같은 인자로 재시도하면 기존 응답을 반환한다. 문서 버전·승인 요청·알림·감사 로그를
  중복 생성하지 않는다. 다른 내용으로 재제출하면 409다. 감사 로그의 채널은 `MCP`로 기록한다.

업로드/분석만 요청한 경우 결과 안내에서 멈춘다. 승인 요청까지 지시한 경우에는 불필요한 재확인 없이
결과 확인 후 제출한다. 승인 요청 도구 호출에는 OAuth의 `documents:submit` 권한이 필요하다.
기존 연결에 권한이 없으면 해당 권한을 포함해 OAuth를 다시 연결하고, 배포 후 도구 목록도 새로고침한다.

## 파일 입력 계약

클라이언트에 노출되는 도구 스키마와 서버의 MCP 입력 스키마는 다를 수 있다.
`openai/fileParams`를 처리하는 플러그인 전송 계층은 `file`을 절대 로컬 파일 경로를 받는
문자열 인자로 표시할 수 있다. 이 경우 GPT는 사용자가 첨부한 실제 파일의 경로로 도구를 호출한다.
전송 계층이 원본을 업로드하고 아래의 `download_url`/`file_id` 객체로 변환한다.
이는 원격 Heady 서버가 GPT 실행 환경의 로컬 파일을 직접 여는 방식이 아니다.
경로와 HTTPS 객체의 형식 차이만 보고 호출을 생략하거나 사용자에게 별도 웹 업로드를 요구하지 않는다.
실제 호출에서 전송 계층이 변환하지 않아 오류가 발생한 경우에는 오류를 확인하고 플러그인의
파일 전송 지원을 점검한다. 서버가 클라이언트의 로컬 경로를 읽도록 허용하지 않는다.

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
  },
  "analysis": {"document_mode": "new", "project_team_id": 11, "to_user_id": 81}
}
```

`file_name`이 생략되면 선택 인자 `filename` 또는 원본 HTTP Content-Disposition의 파일명을 사용한다.
어느 곳에도 올바른 파일명이 없으면 오류를 반환해 원본 파일명을 요청한다. 확장자를 임의로 바꾸지 않는다.
`mime_type`은 힌트이며 기존 문서 서비스의 파일 내용 검증을 대신하지 않는다.
서버는 로컬 경로 문자열·Base64·추출 텍스트를 파일 원본 대신 받지 않는다.
클라이언트 전송 계층에 실제 첨부 경로를 넘기는 것은 위의 정상 파일 입력 과정이다.

## S3 temp 저장과 워커 설정

MCP와 웹은 모두 `documents.service.upload_document_file()`을 사용한다.
`STORAGE_BACKEND=s3`이면 `S3Storage.save()`가 원본을
`s3://<S3_BUCKET>/company_<company_id>/temp/<upload_id>.<확장자>`에 저장한다.
저장 후 객체 존재를 확인한 다음 Redis 업로드 기록과 `documents.prepare_upload`를 등록한다.
분석 인자가 준비되면 같은 객체 키를 Redis 분석 기록의 `file_path`에 담아
`documents.analyze_version`을 등록한다. 워커에는 첨부 URL이나 수신용 로컬 임시 경로를 넘기지 않는다.
워커가 `get_storage().open(file_path)`로 원본을 내려받아 파싱한다.

MCP API와 파싱·LLM 워커에 같은 `STORAGE_BACKEND=s3`, `S3_BUCKET`, `AWS_REGION` 및
해당 버킷의 읽기·쓰기 권한을 설정해야 한다. `S3_REQUIRE_VERSIONING=true`이면 버킷 버전 관리도 필요하다.
저장소를 local로 두면 S3 업로드가 발생하지 않는다. local 개발에서는 API와 워커가 같은 저장 폴더를 공유해야 한다.
업로드 후 분석 재개 시 원본이 없으면 오류를 반환하며 새 분석을 등록하지 않는다.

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
   웹과 MCP는 공통 `doc_guard.file_guard.check_filename()`과 `check_file()`을 사용한다.
   첨부 어댑터의 URL·DNS·TLS·전송 시간·스트리밍 크기 검사는 파일을 안전하게 받기 위한 검사로 유지한다.
   파일 본문 가드레일과 바이러스 스캔은 저장 단계에서 한 번 실행한다.
9. 회사별 local/S3 임시 영역에 UUID 이름으로 원본을 저장하고, 기존
   `documents:upload:{upload_id}` Redis 키에 소유자·회사·프로젝트·원본명·크기·해시·저장소 키를 24시간 보관한다.
   기존 사전 파싱 작업 등록도 실행한다. 업로드 전송권이나 브라우저 완료 상태 기록은 생성하지 않는다.
10. 같은 호출에서 분석 인자를 확인해 기존 분석 파이프라인을 시작한다. `upload_id`, `analysis_id`, 진행 상태와
    다음 조회 도구를 반환한다. 입력이 부족하면 파일 저장 결과와 질문을 반환한다. 수신용 임시 파일·소켓은 정리한다.

```json
{
  "status": "processing",
  "stage": "analysis",
  "analysis_id": 123456,
  "project_id": 10,
  "upload_id": "32자리 UUID hex",
  "original_filename": "요구사항.pdf",
  "file_size": 204800,
  "approval_requested": false,
  "next_action": {"tool": "get_document_analysis", "arguments": {"analysis_id": 123456}, "retry_after_seconds": 2}
}
```

성공 데이터는 MCP `structuredContent`와 JSON 텍스트 content에 함께 반환한다.
서명된 다운로드 URL·OAuth 토큰·내부 저장소 키는 응답에 포함하지 않는다.
다시 호출하면 새 업로드가 생성되므로 성공한 요청을 불필요하게 재실행하지 않는다.

파일은 기존 웹과 같은 임시 원본 영역에 보관한다. 분석 결과를 보여줄 때까지 `document_version`이나 승인 요청은 생성하지 않는다.
파싱·개인정보 마스킹·프롬프트 인젝션 검사는 웹과 동일한 사전 파싱/분석 워커에서 처리한다.
`uploaded`나 `processing` 응답은 전체 분석 완료가 아니다. `completed` 또는 실패 상태까지 조회한다.

## 첨부파일 수신 정책

`download_url`의 호스트가 항상 특정 DNS 이름이라고 가정하지 않는다.
`MCP_ATTACHMENT_DOWNLOAD_HOSTS`는 정확한 DNS 이름 또는 `*.domain` 형태를 지원한다.
기본값 `*.oaiusercontent.com`은 `files.oaiusercontent.com`,
`sdmntprcentralus.oaiusercontent.com`, `sdmntprwestcentralus.oaiusercontent.com` 등
지역별로 바뀌는 OpenAI 파일 호스트를 함께 허용한다.
OpenAI의 [네트워크 안내](https://help.openai.com/en/articles/9247338-network-recommendations-for-chatgpt-errors-on-web-and-apps)도 파일 업로드에 `*.oaiusercontent.com` 허용을 안내한다.

와일드카드는 앞의 `*.`만 지원하며 DNS 이름의 점 경계를 검사한다.
`oaiusercontent.com.evil.com`, `eviloaiusercontent.com`, `*.com`, `*`는 허용하지 않는다.
`*.oaiusercontent.com`은 루트 `oaiusercontent.com`을 포함하지 않는다. 루트가 필요하면 별도로 지정한다.
기존 `.env`에 정확한 호스트 목록이 있으면 새 기본값을 덮어쓰므로 아래 설정으로 변경하고
백엔드를 재시작해야 한다. 다른 AI 클라이언트의 호스트는 신뢰할 수 있는 정확한 이름/도메인을 별도로 추가한다.

수신 전 거절은 `stage=attachment`와 다음 `error_code`로 구분한다.

| error_code | 확인할 내용 |
| --- | --- |
| `attachment_host_not_allowed` | `received_host`를 서버의 `MCP_ATTACHMENT_DOWNLOAD_HOSTS`와 대조한다. 신뢰 확인 후 설정하고 서버를 재시작한다. |
| `attachment_https_required` | HTTPS URL 대신 로컬 경로·sandbox 경로·HTTP 링크 등이 전달되었다. 플러그인 파일 전송 계층을 확인한다. |
| `attachment_invalid_url` | URL 파싱 실패·잘못된 포트·공백/제어 문자 등 입력 형식을 확인한다. |
| `attachment_unsafe_url` | IP 주소·사용자 정보·443 외 포트·프래그먼트가 포함되었다. 정상 첨부파일 링크를 다시 발급한다. |

진단 응답과 경고 로그에는 거절 코드와 안전한 형식의 호스트명만 기록한다.
서명 URL의 경로·쿼리·인증 정보는 반환하거나 기록하지 않는다. 이 단계의 거절은 다운로드·S3 저장·워커 등록 전에 발생한다.

```dotenv
MCP_ATTACHMENT_DOWNLOAD_HOSTS=["*.oaiusercontent.com"]
MCP_ATTACHMENT_DOWNLOAD_TIMEOUT_SECONDS=90
```

- 허용 목록은 정확한 DNS 이름 또는 `*.domain`이다. 다른 AI 호스트가 파일 참조를 제공하면 관리자가 추가한다.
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
실제 파싱·변경 분석 워커와 MCP 연결, 누락 인자 재개, 중복 분석 방지, 부분 결과, 실패 사유 및 승인 요청 미생성도 검증한다.
명시적 제출에서는 지정 승인권자 알림·중복 방지·권한 거절·자기 승인과 MCP 감사 로그를 local/S3 모의 저장소에서 검증한다.
승인권자 조회에서는 실제 제출 후 목록→상세 연결, 회사·소속·역할·지정 승인권자·문서 공개 범위 검사,
임시 기록과 원본 없이 저장 분석 조회, 상태 변경 미발생, HEAD 열람의 MCP 감사 로그도 검증한다.
LLM 응답은 테스트 대역으로 검증하며 실제 외부 LLM 호출은 테스트에서 실행하지 않는다.
외부 AI 계정의 실제 첨부파일 전달은 배포 후 확인해야 한다. OAuth 설정과 DB 전환(`00_sync_schema.sql`) 방법은 [OAuth 가이드](README.md)를 참고한다.

## Claude 원본 Base64 업로드 분기

`upload_document_from_claude`는 `openai/fileParams`를 사용하지 않는 별도 도구다.
클라이언트가 실제 파일을 읽고 원본 전체를 도구 인자로 전송할 수 있을 때만 사용한다.
이 도구를 추가해도 Claude 커스텀 커넥터에 파일 전송 기능이 자동으로 생기지는 않는다.
`/mnt/user-data/attachments/...` 경로 문자열만으로는 업로드할 수 없다.
Base64를 모델이 추측하거나 추출 텍스트를 인코딩해서 원본으로 대신해서는 안 된다.

```json
{
  "project_id": 1,
  "file": {
    "content_base64": "<실제 원본 바이트의 표준 Base64>",
    "file_name": "09_테이블정의서.xlsx",
    "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
  },
  "analysis": {
    "document_mode": "new",
    "name": "09_테이블정의서.xlsx",
    "project_team_id": 3,
    "to_user_id": 5
  }
}
```

원본 크기는 최대 2MiB이며 호스트의 도구 인자 크기 제한이 더 작을 수 있다.
`to_user_id`는 사용자 ID가 아닌 프로젝트 멤버 ID로, 업로드 옵션 조회 결과를 사용한다.
기존 도구와 같은 권한 검사·파일 가드레일·원본 저장·분석 흐름을 사용한다.
배포 후 커넥터의 도구 목록을 새로고침해야 한다. 실제 Claude 계정에서의 전송은 별도 검증이 필요하다.
