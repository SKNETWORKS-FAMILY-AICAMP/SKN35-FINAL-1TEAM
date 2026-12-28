# MCP 기능·무결성 테스트

## 감사 트랜잭션 수정 및 재검토

첫 번째 감사 로그 장애 문제는 제출·승인·반려 경로에 수정했다. 업무 서비스가 DB를 커밋하기 전에 웹/MCP에서 전달한 `before_commit` 감사 기록 콜백을 실행한다. 감사 기록과 업무 데이터 중 하나라도 실패하면 같은 트랜잭션을 롤백하며, 원본 삭제·알림 발송·임베딩 등록은 성공한 커밋 이후에 실행한다.

| 수정 파일 | 내용 |
| --- | --- |
| `backend/app/documents/submission_service.py` | 제출 감사 기록을 커밋 전에 실행. 감사 기록 실패 시 Redis 제출 표시도 남기지 않도록 저장 순서 조정. 이미 성공한 자기 승인 재요청의 임베딩 중복 등록 방지 |
| `backend/app/documents/approval_service.py` | 승인·반려의 감사 기록을 업무 데이터와 함께 커밋 |
| `backend/app/mcp/tools/documents.py` | 제출·승인·반려의 MCP 감사 기록을 서비스 콜백으로 전달 |
| `backend/app/documents/router.py` | 같은 세 가지 웹 API도 서비스 콜백 사용. 기존 사후 감사 데코레이터 중복 제거 |
| `backend/app/audit/documents.py` | 감사 기록 연결 방식 문서 갱신 |

기존 감사 장애 재현 6개는 모두 통과했다. 별도 `test_audit_transactions.py`에 웹/MCP × local/가짜 S3 × 감사 기록 중간 실패/DB 커밋 실패 조합을 추가해 정상 제출·자기 승인·승인·반려·재시도를 검증했다. 신규 32개와 기존 웹 감사 로그 32개를 포함한 **64개 테스트 모두 통과**했다.

검토에서는 감사 행을 실제로 flush한 뒤 예외를 발생시켜 일부 저장된 감사 로그까지 롤백되는지 확인했다. 실패 후 DB 행 수·승인 상태·HEAD·원본 바이트·알림 전송·임베딩 큐를 확인하고, 이후 같은 요청의 정상 재시도도 검증했다. WEB/MCP 감사 채널 구분과 성공 재요청의 중복 방지도 확인했다.

최종 회귀 테스트는 **1,103개 통과, 1개 건너뜀, 1개 선택 제외**로 종료했다(241.94초, 종료 코드 0). MCP 전 도구, 웹 감사 로그, 승인권자 변경, 제출·승인 정책, 저장소, 문서·영향 판정·정리 워커를 포함했다. 건너뛴 1개는 Windows 심볼릭 링크 권한 조건이며, 선택 제외한 1개는 이번 수정 범위 밖인 중복 파싱 재현 테스트다. 제외 조건을 사용했으며 해당 문제를 수정했다고 주장하지 않는다.

수정 후 전체 회귀 명령(`backend`에서 실행):

```powershell
.\.venv\Scripts\python.exe tools/run_mcp_tests.py --report-name mcp-audit-fix-regression -k "not concurrent_cache_misses_parse_same_original_only_once" --show-capture=no --durations=10 tests/unit/test_worker_documents.py tests/unit/test_worker_maintenance.py tests/unit/test_worker_impact.py tests/unit/test_storage_s3.py tests/unit/test_storage_local.py tests/unit/test_submission_approval.py tests/unit/test_document_approval_policy.py tests/unit/test_audit_log.py tests/unit/test_approval_request_changes.py
```

두 번째 중복 파싱 문제의 코드는 변경하지 않았다. 담당자 전달용 요약은 대화에서 텍스트로 제공했다. 아래는 최초 진단 당시 결과이며, 수정 이후 결과는 이 절과 최신 회귀 테스트 XML을 기준으로 확인한다.

검증 자료: [감사 트랜잭션 64개 결과](../output/test-results/mcp-audit-transactions-final.xml), [수정 후 전체 회귀 결과](../output/test-results/mcp-audit-fix-regression.xml), [수정 후 케이스 목록](../output/test-results/mcp-audit-fix-cases.csv), [수정 후 요약](../output/test-results/mcp-audit-fix-summary.json).

## 실행 범위

현재 등록된 17개 도구를 실제 MCP SDK의 JSON-RPC 요청으로 호출한다. 인증과 업무 데이터는 임시 SQLite DB, 진행 상태는 FakeRedis, 원본 저장은 임시 로컬 저장소와 FakeS3Client로 검증한다. 모델·LLM·외부 첨부 서버·실시간 알림 전송은 테스트용 응답으로 대체한다. 실제 운영 계정이나 문서는 변경하지 않는다.

기존 MCP 테스트는 테스트 스키마 보완 후 536개 모두 통과했다. 신규 무결성 테스트 126개와 관련 회귀 테스트 354개를 포함해 총 1,016개 고유 케이스를 검증했다.

## 최초 진단 결과 — 수정 전 (2026-12-27)

| 범위 | 통과 | 실패 | 건너뜀 | 합계 |
| --- | ---: | ---: | ---: | ---: |
| 기존 MCP 기능·인증·전송 테스트 | 536 | 0 | 0 | 536 |
| 추가 MCP 입력·권한·무결성 테스트 | 119 | 7 | 0 | 126 |
| 워커·정리·저장소·승인 정책 회귀 테스트 | 353 | 0 | 1 | 354 |
| 합계 | **1,008** | **7** | **1** | **1,016** |

넓은 범위 실행은 1,014개 케이스, 292.01초였다. 이때 신규 테스트의 잘못된 업로드 ID 입력 2건을 발견해 유효한 32자리 ID로 수정했다. 마지막에 추가한 제출 감사 장애 케이스 2개까지 포함한 무결성 테스트 126개를 다시 실행한 결과는 119개 통과, 7개 실패(9.88초)다. 최종 집계는 두 실행에서 동일한 테스트 이름의 최신 결과를 취한 값이며 중복 실행을 합산하지 않았다.

건너뛴 1개는 `test_symlink_escape_rejected`다. Windows 실행 계정에 심볼릭 링크 생성 권한이 없어 해당 플랫폼 조건으로 건너뛰었다. 기능 결함을 `skip`이나 `xfail`로 숨기지 않았으며, 발견한 결함을 재현하는 7개 테스트는 실패 상태로 유지했다.

- [최신 결과 요약 JSON](../output/test-results/mcp-summary.json)
- [전체 1,016개 케이스 목록 CSV](../output/test-results/mcp-test-cases.csv)
- [최신 결과 통합 JUnit XML](../output/test-results/mcp-final.xml)
- [넓은 범위 실행 JUnit 원본](../output/test-results/mcp-results.xml)
- [최종 무결성 재실행 JUnit 원본](../output/test-results/mcp-integrity-final.xml)

## 발견한 문제

### 1. 감사 로그 장애 시 MCP 실패 응답과 실제 업무 상태 불일치 — 우선순위 높음

영향 도구: `request_document_approval`, `approve_document`, `reject_document`.

감사 기록 함수(`record_upload`, `record_approve`, `record_reject`)에 저장 장애를 주입했다. MCP는 503과 `isError=true`를 반환하고 내부 오류 문자열은 노출하지 않았지만, 실제 업무 데이터는 이미 커밋된 상태였다.

| 작업 | 기대 | 관찰 |
| --- | --- | --- |
| 승인 요청 | 실패 응답이면 새 제출본이 남지 않음 | 문서 버전 수가 1개에서 2개로 증가한 채 유지 |
| 승인 | 실패 응답이면 기존 승인 대기 상태 유지 | `APPROVED` 유지 |
| 반려 | 실패 응답이면 기존 승인 대기 상태 유지 | `REJECTED` 유지 |

각 작업을 local과 가짜 S3에서 재현해 총 6개 테스트가 실패했다. 일반 성공 경로와 완료된 결정에 대한 재시도 거부는 통과했다. 이 문제는 감사 기록 장애 조건에서 발생하며, 평상시 모든 승인 요청이 실패한다는 의미는 아니다.

원인은 업무 서비스 내부의 `db.commit()` 이후 MCP 도구가 감사 로그를 기록하는 순서다. 뒤에서 `_document_context`가 rollback해도 앞에서 확정한 업무 변경은 복구되지 않는다. 승인·반려는 파일 정리와 알림도 감사 기록보다 앞에서 수행한다. 사용자는 실패로 인식하고 재시도하지만 실제 요청은 이미 처리되어 있을 수 있다.

확인 위치: `app/mcp/tools/documents.py`의 제출·승인·반려 도구, `app/documents/submission_service.py`, `app/documents/approval_service.py`. 최초 진단에서는 재현 테스트와 보고서를 추가했으며, 이후 트랜잭션 수정 내용은 문서 상단의 수정 및 재검토 절에 기록했다.

### 2. 같은 원본의 동시 캐시 미스에서 중복 파싱 — 우선순위 중간

사전 파싱이 캐시를 저장하기 전에 본 분석도 같은 원본의 캐시를 요청하도록 실행 순서를 맞췄다. 결과 데이터는 일치했지만 파서 호출 횟수가 기대한 1회가 아니라 **2회**였다. 해당 재현 테스트 1개가 실패했다.

`app/worker/parsed_cache.py`의 캐시 확인 → 파싱 → 저장 전체 구간에 파일별 중복 실행 제어가 없다. PDF 변환기 잠금은 캐시 저장까지 보호하지 않으므로 비싼 파싱을 차례로 반복할 수 있다. 관찰한 문제는 불필요한 처리 시간·자원 사용이며, 이 테스트에서 원본 손상은 관찰하지 않았다.

수정 방향은 동일 회사·파일 해시·파서 서명별 동시 실행을 묶고, 대기 후 캐시를 다시 확인하는 것이다. 이 재현은 임시 텍스트 원본과 제어된 파서로 캐시 경합을 검증했으며, 실제 대형 PDF 처리 시간을 측정한 테스트는 아니다.

## 도구별 테스트 케이스

| 도구 | 정상 동작 | 오류·권한·무결성 검증 |
| --- | --- | --- |
| `whoami` | 현재 OAuth 사용자 확인 | 사용자 간 인증 분리, 토큰·비밀번호·이메일 미노출, 만료·폐기·탈퇴 계정 거부 |
| `list_my_projects` | 소속 프로젝트 ID·상태·역할 조회 | 다른 회사·비소속·삭제된 멤버 제외, 별도 업로드 권한 없이 조회 |
| `list_upload_projects` | 업로드 대상 프로젝트 탐색 | 업로드 scope 누락 거부, 현재 소속 확인 |
| `get_document_upload_options` | 실제 팀·승인 후보·문서 선택지 조회 | 다른 프로젝트 거부, 열람 권한 없는 문서 제외, 잘못된 ID 거부 |
| `list_documents` | 열람 가능한 문서 목록 조회 | 회사·팀 공개 범위 반영, 조회 scope 검사, 다운로드 흐름과 연결 |
| `list_pending_approval_requests` | 지정 승인권자의 대기 요청 조회 | 다른 사용자의 요청 제외, 현재 역할·소속·지정 승인자 변경 반영 |
| `list_my_approval_requests` | 본인 제출 상태·반려 사유 조회 | 상태·문서명·프로젝트 필터, 페이지 제한·has_more, 타인·타회사 요청 제외 |
| `get_document_version_detail` | 저장된 요약·변경점·영향·승인 상태 조회 | 원본/임시 분석 만료 후 스냅샷 조회, 권한 재확인, 감사 기록 |
| `upload_document` | 첨부 원본 바이트 저장, 업로드 ID 반환 | 파일 크기·형식 검사, 외부 첨부 다운로드 실패, 저장 실패 시 작업 미등록, local/S3 동일 동작 |
| `upload_document_from_claude` | Base64 원본 바이트 보존 | 잘못된 인코딩·크기 초과·권한 없는 프로젝트 거부 |
| `analyze_uploaded_document` | 신규/기존 문서 분석, 누락 입력 후 재개 | 같은 업로드·인자 재시도 시 분석 ID 재사용, 다른 조건 충돌, 오래된 HEAD·없는 원본 거부 |
| `get_document_analysis` | 대기·분석·요약·영향 단계와 결과 조회 | 부분 실패 보존, 반복 조회 무변경, 만료·소유권·권한 재확인, 조회 대기 도중 연결 폐기 반영 |
| `request_document_approval` | 분석 결과로 제출, 승인권자 알림 생성 | 같은 요청 재시도 시 버전·알림·감사 로그 중복 방지, 미완료 분석·잘못된 팀 거부, 자기 승인 정책 |
| `approve_document` | 지정 승인자가 승인, HEAD 반영 | scope·역할·담당자 검사, 중복/반대 결정 거부, 감사 기록 장애 시 응답과 실제 상태 비교 |
| `reject_document` | 반려 사유 저장, 기존 HEAD 유지 | 공백 사유 거부, 중복/반대 결정 거부, 감사 기록 장애 시 응답과 실제 상태 비교 |
| `download_document` | 기한 있는 링크로 정확한 원본 반환 | 링크 만료·토큰 폐기·권한 변경 시 거부, 다른 팀 문서 보호 |
| `ask_head_documents` | 웹과 같은 그래프로 HEAD 근거 답변·인용 반환 | 검색/읽기 scope 동시 검사, 근거 부족·잘못된 인용·수치·의미 검증 실패 시 대체 응답, 처리 도중 권한/HEAD 변경 반영 |

## 추가 무결성 시나리오

- 업무 도구 15개에 유효한 입력을 전달하되 scope를 제거하고, 네트워크 호출·파일 저장·분석 기록 생성이 없는지 확인한다.
- ID 입력이 있는 도구에 0·음수·숫자가 아닌 문자열을 전달하고 업무 데이터가 변하지 않는지 확인한다.
- 진행 중/완료된 분석을 반복 조회해 작업 큐·원본 바이트·결과 기록이 유지되는지 확인한다.
- 만료된 분석 조회가 작업을 재등록하거나 원본을 삭제하지 않는지 확인한다.
- 같은 분석 작업이 재전달되어도 요약·영향 판정이 중복 등록되지 않는지 확인한다.
- 업로드 후 원본을 바꿔 저장된 해시와 불일치하게 만들고, 요약·승인 요청 없이 분석이 실패하는지 확인한다.
- 사전 파싱과 본 분석이 같은 캐시를 동시에 요청하는 순서를 재현해 중복 파싱 여부를 확인한다.
- 승인/반려가 완료된 요청을 재처리하거나 반대 결정으로 바꿔도 HEAD·알림·감사 로그가 유지되는지 확인한다.
- 감사 기록에 장애를 주입해 실패 응답 이후 승인 상태·HEAD·알림의 일관성을 확인한다.

## 테스트 환경 보완

- 공통 문서 fixture에 `version_team_impact`, `notification`, `audit_log` 테이블을 추가했다. 운영 기능에서 새로 참조하는 테이블이 빠져 생긴 테스트 오류를 해소했다.
- 앱 lifespan과 SDK는 실행하되 모델 사전 로딩과 실제 Redis 알림 구독은 격리했다.
- 감사 조회 중복 방지 Redis와 변화량 임베딩도 테스트 환경으로 분리했다.
- 별도 실행 스크립트가 운영 접속 환경변수 대신 테스트 값을 사용하며 XML과 로그를 저장한다.

## 재실행

`backend` 디렉터리에서 실행한다.

```powershell
.\.venv\Scripts\python.exe tools/run_mcp_tests.py
```

관련 회귀 테스트까지 포함한 명령:

```powershell
.\.venv\Scripts\python.exe tools/run_mcp_tests.py --show-capture=no --durations=10 tests/unit/test_worker_documents.py tests/unit/test_worker_maintenance.py tests/unit/test_worker_impact.py tests/unit/test_storage_s3.py tests/unit/test_storage_local.py tests/unit/test_submission_approval.py tests/unit/test_document_approval_policy.py
```

결과는 `output/test-results/mcp-results.xml`과 `mcp-results.log`에 기록된다. Windows의 제한된 실행 환경에서는 LocalStorage의 하드링크 생성이 차단될 수 있으므로 해당 권한이 있는 환경에서 실행해야 한다.

## 검증의 한계

이 테스트는 실제 PostgreSQL의 행 잠금·동시 트랜잭션, 실제 S3/IAM/KMS, ngrok/Nginx 배포 경로, 외부 AI 클라이언트의 첨부 지원, 실제 PDF 모델의 처리 시간과 LLM 품질을 보증하지 않는다. Celery 워커는 브로커 없이 작업 본문을 실행하므로 실제 프로세스 종료·브로커 재전달도 별도 환경 검증이 필요하다. 운영 환경에서 에러가 없다는 결론은 이 결과만으로 내리지 않는다.
