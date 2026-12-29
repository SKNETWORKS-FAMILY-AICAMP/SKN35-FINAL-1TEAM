<h1 align="center">
  <img src="frontend/public/favicon.svg" alt="" width="72"><br>
  헤디 (Heady)
</h1>

<p align="center">확정된 변경을, <b>영향받는 팀에만, 확인까지</b> 전하는 팀 공용 문서 서비스</p>

## 목차

<table align="center">
  <tr>
    <th align="left">서비스 소개</th>
    <th align="left">기술 구현</th>
    <th align="left">개발 · 운영</th>
    <th align="left">참고</th>
  </tr>
  <tr>
    <td>1. <a href="#1-프로젝트-소개">프로젝트 소개</a></td>
    <td>6. <a href="#6-시스템-구성-및-db">시스템 구성 및 DB</a></td>
    <td>10. <a href="#10-프로젝트-구조">프로젝트 구조</a></td>
    <td>13. <a href="#13-참고-문서">참고 문서</a></td>
  </tr>
  <tr>
    <td>2. <a href="#2-문제-정의">문제 정의</a></td>
    <td>7. <a href="#7-데이터">데이터</a></td>
    <td>11. <a href="#11-설치-및-실행">설치 및 실행</a></td>
    <td>14. <a href="#14-팀원">팀원</a></td>
  </tr>
  <tr>
    <td>3. <a href="#3-기대-효과">기대 효과</a></td>
    <td>8. <a href="#8-평가-결과">평가 결과</a></td>
    <td>12. <a href="#12-배포">배포</a></td>
    <td></td>
  </tr>
  <tr>
    <td>4. <a href="#4-주요-기능">주요 기능</a></td>
    <td>9. <a href="#9-기술-스택">기술 스택</a></td>
    <td></td>
    <td></td>
  </tr>
  <tr>
    <td>5. <a href="#5-서비스-화면">서비스 화면</a></td>
    <td></td>
    <td></td>
    <td></td>
  </tr>
</table>

---

## 1. 프로젝트 소개

헤디는 SI·에이전시 프로젝트의 산출물이 바뀔 때 **승인된 최신본**(HEAD)을 기준으로 변경을 찾아 주고, **영향받는 팀에 알린 뒤 확인 응답까지 추적**하는 서비스입니다. 제출 → 분석 → 승인 → 알림 → 확인까지 한 흐름으로 이어집니다.

편집은 쓰던 Office·한글에서 그대로 하고, 확정할 때 한 번만 헤디에 올리면 됩니다.

- **변경 분석**: 새 파일을 HEAD와 문단·표 행 단위로 비교하고 3줄로 요약합니다.
- **영향 팀 추천**: AI가 모든 팀을 판정해 제안하고, 제출자와 승인권자가 확정합니다.
- **알림과 확인**: 영향 팀에만 알리고 "작업 필요 / 작업 불필요" 응답을 모읍니다.
- **챗봇·MCP**: HEAD 문서만 근거로 출처와 함께 답하고, 외부 AI 도구에서도 쓸 수 있습니다.

<p align="center">
  <img src="frontend/src/assets/images/screens/summary.webp" alt="변경 전후 비교와 3줄 요약을 보여 주는 헤디 화면" width="900">
</p>

## 2. 문제 정의

### 2.1 어느 문서가 최신본인지 알기 어렵습니다

같은 산출물이 메일·메신저·공유 폴더에 여러 버전으로 흩어져, 검토 중인 초안과 확정된 문서를 구분하기 어렵습니다.

### 2.2 변경이 누구에게 영향을 주는지 놓칩니다

고객이 무료배송 기준을 5만 원에서 7만 원으로 바꿔도, 기획자가 기억나는 몇 명에게만 알리면 개발·QA는 여전히 5만 원 기준으로 일합니다. 목표를 못 이룬 프로젝트의 **47%가 요구사항 관리 부실**을 주원인으로 꼽았습니다(출처: [PMI, _Requirements Management_, 2014](https://www.pmi.org/learning/thought-leadership/pulse/core-competency-project-program-success)).

### 2.3 알렸어도 확인했는지 알 수 없습니다

메신저 공지는 읽음 표시뿐이라, 납품 직전에야 "이거 바뀐 거 아셨어요?"를 듣게 됩니다. 납품 후에 문제를 고치는 비용은 요구사항·설계 단계의 100배에 이르는 경우가 많고, 작은 시스템도 약 5배입니다(출처: [Boehm & Basili, _IEEE Computer_, 2001](https://condor.depaul.edu/dmumaugh/readings/handouts/SE425/J81.pdf)).

### 2.4 그래서 헤디가 푸는 문제

| 문제 | 헤디의 해결 방식 |
|---|---|
| 어느 문서가 최신본인지 모른다 (2.1) | 승인된 버전만 **HEAD**로 삼고, 기준 버전이 HEAD와 다르면 제출을 막습니다. 챗봇·MCP도 HEAD만 근거로 답합니다. |
| 누가 영향받는지 모른다 (2.2) | AI가 바뀐 내용을 읽고 **모든 팀을 판정**해 제안하면, 제출자와 승인권자가 팀을 더하거나 뺍니다. |
| 확인했는지 모른다 (2.3) | 영향 팀의 **응답을 팀별로 집계**하고, 48시간 동안 응답이 없으면 다시 알립니다. |

## 3. 기대 효과

| 해결한 문제 | 기대 효과 |
|---|---|
| 어느 문서가 최신본인지 모른다 (2.1) | **모든 팀이 같은 기준으로 작업.** 최신본을 찾거나 물어보는 시간이 줄고, 옛 버전을 보고 만드는 실수를 막습니다. |
| 누가 영향받는지 모른다 (2.2) | **전파 누락과 불필요한 알림을 함께 감소.** 최종 평가에서 알려야 할 팀의 97.2%를 찾았고, 전체 발송보다 과잉 알림을 55.1% 줄였습니다. |
| 확인했는지 모른다 (2.3) | **납품 전 불일치 조기 발견.** 아직 확인하지 않은 팀이 바로 보여, 늦게 발견해 생기는 재작업을 줄입니다. |

## 4. 주요 기능

> 실제 화면은 [5. 서비스 화면](#5-서비스-화면)에서 볼 수 있습니다.

### 4.1 문서 제출 · 변경 분석

- **해결하려는 문제**: 파일을 열어 눈으로 비교하면 무엇이 바뀌었는지 놓치기 쉽습니다.
- **실제 구현한 기능**: PDF·DOCX·PPTX·XLSX·HWP·HWPX·MD·TXT 파일(최대 50MB)을 올리면 HEAD와 비교해 바뀐 문단과 3줄 요약을 보여 줍니다.
- **기술적으로 중요한 특징**: 형식마다 다른 파서의 결과를 같은 구조로 맞춰 문단·표 행 단위로 비교합니다. 파일 구조와 바이러스를 검사하고, 개인정보는 마스킹한 뒤 LLM에 보냅니다.

### 4.2 영향 팀 판정

- **해결하려는 문제**: 변경이 어느 팀의 작업에 영향을 주는지 한 사람이 모두 알기 어렵습니다.
- **실제 구현한 기능**: 팀마다 영향 여부·확신도·이유를 제안하고, 제출자와 승인권자가 확정합니다.
- **기술적으로 중요한 특징**: 팀 설명·키워드, 팀 문서, 산출물 ID 참조, 관련 문단, 과거 확정 기록을 함께 근거로 씁니다. 판정에 실패하면 "영향 있음"으로 채우지 않고 실패로 표시해, 다시 시도하거나 사람이 직접 고르게 합니다.

### 4.3 승인 · HEAD 관리

- **해결하려는 문제**: 확정되지 않은 내용이 퍼지거나, 다른 사람의 변경이 모르는 사이 사라질 수 있습니다.
- **실제 구현한 기능**: PM 또는 우리 팀 PL이 변경 내용과 영향 팀을 보고 승인·반려합니다. PM·PL의 자기 승인과 문서별 승인 생략도 지원합니다.
- **기술적으로 중요한 특징**: 제출과 승인 시점에 기준 버전이 현재 HEAD인지 다시 확인합니다. 경미한 변경은 AI가 아니라 **규칙**으로 가려 자동 반영하고, 애매하면 일반 승인으로 보냅니다.

### 4.4 알림 · 확인 추적

- **해결하려는 문제**: 공지를 보낸 뒤 누가 확인했고 누가 작업해야 하는지 남지 않습니다.
- **실제 구현한 기능**: 영향 팀에 실시간으로 알리고, 응답을 모아 팀별 확인 현황을 보여 줍니다.
- **기술적으로 중요한 특징**: 웹소켓으로 바로 전달하고, 예약 작업이 48시간 미응답 알림을 찾아 리마인드합니다. 열람·다운로드·제출·승인 같은 행위는 감사 로그로 남깁니다.

### 4.5 챗봇

- **해결하려는 문제**: 문서가 많아지면 필요한 기준과 변경 이력을 찾는 데 시간이 걸립니다.
- **실제 구현한 기능**: HEAD 문서 내용, 변경 이력, 영향 팀 응답 현황, 내 할 일을 대화로 묻고 출처와 함께 답을 받습니다.
- **기술적으로 중요한 특징**: 질문 의도에 따라 문서 검색과 DB 조회 도구를 나눠 씁니다. 답변의 인용·수치·ID·의미를 검증하고, 근거가 없으면 답하지 않습니다. 권한 조건은 검색 쿼리에서 바로 적용합니다.

### 4.6 MCP 연동

- **해결하려는 문제**: 문서를 확인하거나 제출하려고 쓰던 AI 도구를 벗어나야 합니다.
- **실제 구현한 기능**: Claude·ChatGPT 같은 MCP 클라이언트에서 문서 질문, 업로드·분석, 승인 요청, 승인·반려를 할 수 있습니다. 도구는 모두 17개입니다.
- **기술적으로 중요한 특징**: OAuth(Authorization Code + PKCE)로 연결하고, 웹과 **같은 서비스·권한 검사·챗봇 그래프**를 씁니다. 첨부파일을 바로 올릴 수 있는지는 클라이언트마다 다릅니다.

<details>
<summary><b>MCP 도구 17개 보기</b></summary>

<br>

| 구분 | 도구 |
| --- | --- |
| 사용자·프로젝트 | `whoami` · `list_my_projects` · `list_upload_projects` |
| 문서 조회 | `list_documents` · `get_document_version_detail` · `download_document` · `ask_head_documents` |
| 제출·분석 | `get_document_upload_options` · `upload_document` · `upload_document_from_claude` · `analyze_uploaded_document` · `get_document_analysis` |
| 승인 | `request_document_approval` · `list_my_approval_requests` · `list_pending_approval_requests` · `approve_document` · `reject_document` |

</details>

## 5. 서비스 화면

<table>
  <tr>
    <td width="50%" align="center"><img src="frontend/src/assets/images/screens/head.webp" alt="기준 문서 목록 화면"><br><b>기준 문서</b><br><sub>승인된 HEAD 버전과 공개 범위를 한눈에 확인</sub></td>
    <td width="50%" align="center"><img src="frontend/src/assets/images/screens/tracking.webp" alt="보낸 변경의 팀별 확인 현황 화면"><br><b>변경 알림</b><br><sub>보낸 변경을 영향 팀이 확인했는지 추적</sub></td>
  </tr>
</table>

## 6. 시스템 구성 및 DB

**AI는 제안, 확정은 사람.** 순서가 정해진 일은 워크플로우로 처리하고, 판단이 필요한 일에만 LLM을 씁니다. 승인 흐름과 권한은 모델에 맡기지 않고 서버 코드와 DB 조건으로 정합니다.

### 6.1 시스템 구성

```mermaid
flowchart TB
    WEB[웹 · React] --> NGINX[Nginx]
    MCPC[MCP 클라이언트] --> NGROK[ngrok HTTPS] --> NGINX
    NGINX --> API[FastAPI<br/>REST · WebSocket · MCP]
    API --> CHAT[LangGraph 챗봇]
    API --> PG[(PostgreSQL<br/>pgvector · pg_search)]
    API --> RD[(Redis<br/>작업 큐 · 분석 임시 상태)]
    API --> ST[(파일 저장소<br/>로컬 또는 S3)]
    API --> AV[ClamAV]
    BEAT[Celery Beat] --> RD
    RD --> W1[파싱 워커<br/>analyze · parse]
    RD --> W2[LLM 워커<br/>default]
    RD --> W3[임베딩 워커<br/>embedding]
    W1 & W2 & W3 --> PG
    W1 & W2 & W3 --> ST
    W2 --> LLM[[OpenAI API]]
    CHAT --> LLM
    CHAT --> PG
```

| 구성 요소 | 맡은 일 | 위치 |
|---|---|---|
| React 화면 | 제출·승인·알림·챗봇·관리 화면 | `frontend/src/` |
| API | 인증·권한 확인, 문서·승인 상태 관리, 웹소켓, MCP | `backend/app/` |
| 파싱 워커 | 파일 파싱, 마스킹, HEAD와 비교 | `backend/app/worker/`, `backend/app/pipeline/` |
| LLM 워커 | 3줄 요약, 영향 팀 판정, 예약된 정리·리마인드 | `backend/app/worker/`, `backend/app/intelligence/` |
| 임베딩 워커 | 승인된 문서를 청크로 나눠 벡터로 저장 | `backend/app/worker/tasks/embedding.py` |
| 챗봇 | 의도 분류, 검색, 답변과 검증 | `backend/app/assistant/` |

### 6.2 문서 처리 흐름

```mermaid
flowchart LR
    A[파일 제출] --> B[파일·바이러스 검사<br/>파싱 · 개인정보 마스킹]
    B --> C[HEAD와 문단 비교]
    C --> M{경미한 변경?}
    M -- 예 --> N[HEAD 자동 반영<br/>승인·알림 없음]
    M -- 아니오 --> D[AI: 3줄 요약<br/>모든 팀 영향 판정]
    D --> E[제출자 확인<br/>영향 팀 추가·제외]
    E --> F{승인권자 검토<br/>PM 또는 우리 팀 PL}
    F -- 반려 --> A
    F -- 승인 --> G[새 HEAD 반영]
    G --> H[영향 팀에 알림]
    H --> I{팀원 응답}
    I -- 48시간 미응답 --> J[리마인드]
    J --> I
    I -- 작업 필요 / 작업 불필요 --> K[팀별 확인 현황]
    G -.-> L[청킹·임베딩<br/>챗봇 · MCP가 새 HEAD로 답변]
```

### 6.3 챗봇 흐름

```mermaid
flowchart LR
    Q[질문] --> R{의도 분류}
    R -- 문서 내용 --> S[검색어 재작성 → 검색<br/>벡터 + BM25 → 재랭킹]
    R -- 이력·영향·할 일 등 --> T[DB 조회 도구]
    R -- 인사·범위 밖 --> X[안내 문구]
    T -. 문서 내용도 필요하면 .-> S
    S --> G{근거 충분?}
    G -- 아니오, 1회 --> S
    G -- 그래도 없음 --> X
    G -- 예 --> W[답변 작성]
    T --> W
    W --> V{답변 검증<br/>인용·수치·ID·의미}
    V -- 실패, 1회 --> W
    V -- 계속 실패 --> U[규칙 기반 답변]
    V -- 통과 --> Z[출처와 함께 답변]
```

검색은 EmbeddingGemma 벡터와 BM25 결과를 RRF로 합친 뒤 KURE 재랭커로 정렬합니다. 웹과 MCP의 `ask_head_documents`가 같은 [그래프](backend/app/assistant/graph.py)를 씁니다.

### 6.4 권한

| 구분 | 값 |
|---|---|
| 회사 권한 | `ADMIN`(회사·직원 관리, 프로젝트 생성) · `MANAGER`(프로젝트 생성) · `LIMITED`(일반) |
| 프로젝트 역할 | `PM`(모든 제출 승인) · `PL`(우리 팀 제출 승인) · `MEMBER`(우리 팀 문서 제출, 알림 응답) |
| 문서 공개 범위 | 사내 공개 · **프로젝트 내부(기본)** · 팀 내부 · 외부 공유 |

문서는 프로젝트 멤버만 볼 수 있고, **팀 내부** 문서는 같은 팀만 볼 수 있습니다. 사내 공개·외부 공유는 현재 값만 저장하며 열람 범위를 넓히지는 않습니다.

### 6.5 데이터베이스

PostgreSQL 16 하나에 업무 데이터와 벡터를 함께 둡니다. 별도 벡터 DB 없이 **pgvector**와 **pg_search**로 검색해, 권한 조건과 검색을 한 쿼리에서 처리합니다. 테이블은 모두 16개입니다.

| 구분 | 테이블 | 용도 |
|---|---|---|
| 조직 | `company`, `department`, `user` | 회사·부서·직원 |
| 프로젝트 | `project`, `project_team`, `project_member`, `project_invitation` | 팀 구성, 역할, 초대 |
| 문서 | `document`, `document_version`, `document_chunk` | HEAD, 버전·변경 내용, 검색용 벡터 |
| 승인·영향 | `document_approval`, `version_team_impact` | 승인 상태, AI 판정과 사람의 최종 결정 |
| 알림·기록 | `notification`, `audit_log` | 응답·리마인드, 사용자 행위 기록 |
| MCP | `mcp_oauth_client`, `mcp_auth` | OAuth 클라이언트와 연결 |

<details>
<summary><b>ERD 보기</b> (주요 컬럼만 표시)</summary>

<br>

```mermaid
erDiagram
    company ||--o{ department : has
    company ||--o{ user : employs
    company ||--o{ project : owns
    department ||--o{ user : includes
    project ||--o{ project_team : has
    project ||--o{ project_member : has
    project ||--o{ project_invitation : has
    project_team ||--o{ project_member : groups
    user ||--o{ project_member : joins
    project ||--o{ document : contains
    document ||--o{ document_version : versions
    project_team ||--o{ document_version : owns
    project_member ||--o{ document_version : uploads
    document_version ||--o| document_approval : requests
    document_version ||--o{ version_team_impact : judged
    project_team ||--o{ version_team_impact : affected
    document_version ||--o{ document_chunk : embeds
    document_approval ||--o{ notification : sends
    user ||--o{ mcp_auth : connects
    mcp_oauth_client ||--o{ mcp_auth : issues

    user {
        int user_id PK
        string email
        enum user_type
    }
    project_team {
        int project_team_id PK
        string name
        text description
        array keywords
    }
    project_member {
        int project_member_id PK
        int project_team_id FK
        enum role
    }
    document {
        int document_id PK
        int head_version_id FK
        enum need_approval
    }
    document_version {
        int version_id PK
        int base_version_id FK
        int version_number
        enum document_grade
        json analysis_changes
        json summary
    }
    document_approval {
        int approval_id PK
        int to_user_id FK
        enum approval_mode
        enum status
    }
    version_team_impact {
        int impact_id PK
        enum ai_affected
        text ai_reason
        enum final_affected
    }
    document_chunk {
        int chunk_id PK
        text text
        vector embedding
    }
    notification {
        int notification_id PK
        enum type
        string response
        datetime reminded_at
    }
```

`audit_log`는 원본이 지워져도 기록이 남도록 외래 키 없이 저장해 그림에서 뺐습니다.

</details>

전체 정의는 [`02_schema.sql`](docker/postgres/init/02_schema.sql)과 [`migrations/`](docker/postgres/migrations/)에 있습니다.

## 7. 데이터

실제 회사 문서 대신 가상 SI 프로젝트의 산출물과 변경 이력, 정답을 직접 만들었습니다.

| 데이터 | 규모 | 쓰이는 곳 |
|---|---|---|
| A · 온라인 쇼핑몰 구축 | 문서 14종, 변경 이력 10건, 변경 시나리오 84건, 질문 100개 | 개발·조정 |
| B · 구매·발주 시스템 | 문서 14종, 변경 이력 27건, 변경 시나리오 76건, 질문 70개 | 개발·조정, 파일 형식 다양성 확인 |
| diff 경계 케이스 | 25쌍 | 변경 비교 검증 |
| 영향 판정 경계 사례 | 189건 | 라벨 기준 정리 |
| D · 경비정산·법인카드 시스템 | 문서 24종, 제출 194건, 평가 945쌍 | 영향 팀 판정 **최종 평가 전용** |

**문서 전처리**: 파일·바이러스 검사 → 형식별 파싱 → 정규화·개인정보 마스킹 → HEAD와 비교 → (승인 후) 청킹·임베딩

D의 정답은 두 사람이 따로 판정한 뒤(kappa 0.671) 엇갈린 쌍을 조정하고 동결했습니다.

## 8. 평가 결과

### 8.1 영향 팀 판정

동결한 D 테스트셋으로 5회 측정한 최종 결과입니다(2026-12-28).

| 지표 | 기준 | 결과 [95% 구간] | 판정 |
|---|---|---|---|
| 재현율 | 0.9 이상 | **0.972** [0.957, 0.985] | 통과 |
| 과잉 알림 감소율 (전체 발송 대비) | 40% 이상 | **55.1%** [52.8, 57.6] | 통과 |
| 정밀도 | 0.5 이상 | **0.510** [0.466, 0.553] | 조건부 통과 |

- 정밀도는 구간 아래쪽이 기준보다 낮아 조건부 통과로 봅니다. 앞선 C 테스트셋에서는 약 0.30으로 기준에 못 미쳤고, 판정기를 개선한 뒤 D로 평가했습니다.
- 측정 설정은 `gpt-6-luna`, 추론 `medium`입니다. 코드 기본값(`gpt-6.1-terra`, `low`)과 다르므로, 같은 조건으로 쓰려면 `.env`에 `LLM_FLAGSHIP_MODEL`과 `LLM_JUDGE_REASONING_EFFORT`를 지정합니다.

### 8.2 챗봇

질문 152개를 질문자 본인 권한으로 실행하고 LLM으로 채점한 결과입니다(2026-12-23).

| 맞음 | 맞음 + 부분 정답 | 틀림 | 거절 | 의도 분류 | 권한 누출 | 응답 시간 중앙값 |
|---:|---:|---:|---:|---:|---:|---:|
| **87%** | **98%** | 1% | 1% | 98.6% | **0건** | 7.0초 |

개발·조정에 쓴 A·B 데이터로 잰 값이라, 처음 보는 프로젝트에서의 성능과는 다를 수 있습니다.

## 9. 기술 스택

<table width="100%">
  <tr>
    <td width="20%"><b>Frontend</b></td>
    <td>
      <img alt="React" src="https://img.shields.io/badge/React-19-61DAFB?style=flat-square&logo=react&logoColor=black" />
      <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-6-3178C6?style=flat-square&logo=typescript&logoColor=white" />
      <img alt="Vite" src="https://img.shields.io/badge/Vite-8-646CFF?style=flat-square&logo=vite&logoColor=white" />
      <img alt="Tailwind CSS" src="https://img.shields.io/badge/Tailwind_CSS-4-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" />
      <img alt="React Router" src="https://img.shields.io/badge/React_Router-8-CA4245?style=flat-square&logo=reactrouter&logoColor=white" />
      <img alt="TanStack Query" src="https://img.shields.io/badge/TanStack_Query-5-FF4154?style=flat-square&logo=reactquery&logoColor=white" />
      <img alt="MSW" src="https://img.shields.io/badge/MSW-3-FF6A33?style=flat-square&logo=mockserviceworker&logoColor=white" />
    </td>
  </tr>
  <tr>
    <td width="20%"><b>Backend</b></td>
    <td>
      <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" />
      <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" />
      <img alt="SQLAlchemy" src="https://img.shields.io/badge/SQLAlchemy-2-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white" />
      <img alt="Pydantic" src="https://img.shields.io/badge/Pydantic-2-E92063?style=flat-square&logo=pydantic&logoColor=white" />
      <img alt="Celery" src="https://img.shields.io/badge/Celery-5-37814A?style=flat-square&logo=celery&logoColor=white" />
      <img alt="uv" src="https://img.shields.io/badge/uv-DE5FE9?style=flat-square&logo=uv&logoColor=white" />
    </td>
  </tr>
  <tr>
    <td width="20%"><b>AI</b></td>
    <td>
      <img alt="OpenAI" src="https://img.shields.io/badge/OpenAI-412991?style=flat-square" />
      <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-1C3C3C?style=flat-square&logo=langgraph&logoColor=white" />
      <img alt="LangSmith" src="https://img.shields.io/badge/LangSmith-1C3C3C?style=flat-square" />
      <img alt="EmbeddingGemma" src="https://img.shields.io/badge/EmbeddingGemma-768d-4285F4?style=flat-square&logo=google&logoColor=white" />
      <img alt="KURE Reranker" src="https://img.shields.io/badge/KURE_Reranker-nano-FFD21E?style=flat-square&logo=huggingface&logoColor=black" />
      <img alt="MCP" src="https://img.shields.io/badge/MCP-000000?style=flat-square&logo=modelcontextprotocol&logoColor=white" />
    </td>
  </tr>
  <tr>
    <td width="20%"><b>Document</b></td>
    <td>
      <img alt="Docling" src="https://img.shields.io/badge/Docling-052FAD?style=flat-square" />
      <img alt="kordoc" src="https://img.shields.io/badge/kordoc-HWP·HWPX-339933?style=flat-square&logo=nodedotjs&logoColor=white" />
      <img alt="openpyxl" src="https://img.shields.io/badge/openpyxl-217346?style=flat-square" />
      <img alt="python-docx" src="https://img.shields.io/badge/python--docx-2B579A?style=flat-square" />
      <img alt="python-pptx" src="https://img.shields.io/badge/python--pptx-B7472A?style=flat-square" />
    </td>
  </tr>
  <tr>
    <td width="20%"><b>Database</b></td>
    <td>
      <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-16-4169E1?style=flat-square&logo=postgresql&logoColor=white" />
      <img alt="pgvector" src="https://img.shields.io/badge/pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white" />
      <img alt="pg__search" src="https://img.shields.io/badge/pg__search-BM25-4169E1?style=flat-square&logo=postgresql&logoColor=white" />
      <img alt="Redis" src="https://img.shields.io/badge/Redis-7.4-FF4438?style=flat-square&logo=redis&logoColor=white" />
    </td>
  </tr>
  <tr>
    <td width="20%"><b>Infra</b></td>
    <td>
      <img alt="Docker Compose" src="https://img.shields.io/badge/Docker_Compose-2496ED?style=flat-square&logo=docker&logoColor=white" />
      <img alt="Nginx" src="https://img.shields.io/badge/Nginx-009639?style=flat-square&logo=nginx&logoColor=white" />
      <img alt="AWS EC2" src="https://img.shields.io/badge/AWS_EC2-FF9900?style=flat-square" />
      <img alt="GitHub Actions" src="https://img.shields.io/badge/GitHub_Actions-2088FF?style=flat-square&logo=githubactions&logoColor=white" />
      <img alt="ClamAV" src="https://img.shields.io/badge/ClamAV-C8102E?style=flat-square" />
    </td>
  </tr>
  <tr>
    <td width="20%"><b>Test</b></td>
    <td>
      <img alt="pytest" src="https://img.shields.io/badge/pytest-0A9EDC?style=flat-square&logo=pytest&logoColor=white" />
      <img alt="Ruff" src="https://img.shields.io/badge/Ruff-D7FF64?style=flat-square&logo=ruff&logoColor=black" />
      <img alt="ESLint" src="https://img.shields.io/badge/ESLint-4B32C3?style=flat-square&logo=eslint&logoColor=white" />
    </td>
  </tr>
</table>

## 10. 프로젝트 구조

```text
├─ backend/
│  ├─ dev.py                  # 로컬 개발 서버 한 번에 실행
│  ├─ app/
│  │  ├─ auth/ organizations/ projects/   # 인증, 회사·직원, 프로젝트·팀·초대
│  │  ├─ documents/           # 제출·분석·승인·버전
│  │  ├─ notifications/       # 알림·응답·웹소켓
│  │  ├─ audit/               # 감사 로그
│  │  ├─ assistant/           # 챗봇 (LangGraph)
│  │  ├─ mcp/ mcp_auth/       # MCP 서버·도구, OAuth
│  │  ├─ pipeline/            # 파싱·정규화·청킹·엔티티·비교
│  │  ├─ intelligence/        # 영향 판정·요약·임베딩·검색
│  │  ├─ safety/              # 파일 검사·개인정보·프롬프트 인젝션
│  │  ├─ storage/             # 로컬·S3 저장소
│  │  ├─ worker/              # Celery 작업·예약 작업
│  │  └─ core/ db/            # 설정·보안·공통, DB 세션
│  ├─ tests/                  # 단위 테스트, 챗봇·검색 평가
│  └─ tools/                  # 판정 평가 도구, kordoc 빌드
├─ frontend/                  # React 웹
├─ docker/postgres/           # DB 이미지·초기 스키마·시드·마이그레이션
├─ data/                      # 가상 프로젝트 데이터셋, D 테스트셋
├─ 영향팀판정_테스트결과/     # 영향 판정·챗봇 평가 보고서
├─ experiments/               # 영향 판정 실험 기록
├─ docs/                      # MCP·배포 문서
├─ docker-compose.yml         # 로컬용
└─ docker-compose.prod.yml    # 배포용
```

## 11. 설치 및 실행

**준비물**: Python 3.12 + [uv](https://docs.astral.sh/uv/), Node.js 24, Docker Desktop, OpenAI API 키, Hugging Face 토큰([EmbeddingGemma](https://huggingface.co/google/embeddinggemma-300m) 약관 동의 필요). HWP·HWPX를 다루려면 [kordoc 수정판](backend/tools/kordoc/README.md)도 빌드합니다.

<details>
<summary><b>처음 실행할 때</b> — 환경 설정 → 백엔드 → 프론트엔드 → 로그인</summary>

<br>

**1. 환경 설정**

프로젝트 루트에 `.env`를 만들고 아래 내용을 붙여 넣은 뒤 `<...>` 값을 채웁니다.

```dotenv
POSTGRES_USER=heady
POSTGRES_PASSWORD=<DB 비밀번호>
POSTGRES_DB=heady
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
REDIS_URL=redis://localhost:6379/0

JWT_SECRET_KEY=<임의의 긴 문자열>
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30

PII_MASK_KEY=<임의의 긴 문자열>
OPENAI_API_KEY=<OpenAI API 키>
HF_TOKEN=<Hugging Face 읽기 토큰>

STORAGE_BACKEND=local
MAIL_ENABLED=false
CLAMAV_ENABLED=false
KORDOC_CLI=

VITE_API_MOCKING=partial
VITE_API_PROXY_TARGET=http://localhost:8000
```

- 임의의 긴 문자열은 `openssl rand -hex 32`로 만들 수 있습니다.
- `MAIL_ENABLED=false`면 인증번호와 초대 링크를 서버 콘솔에 출력합니다.
- 전체 항목은 [`.env.example`](.env.example)에 있습니다. **그대로 복사하면 비어 있는 숫자·참거짓·목록 값 때문에 서버가 시작되지 않으니**, 쓰지 않는 항목은 줄째 지웁니다.

**2. 백엔드**

Docker Desktop을 켠 뒤 실행합니다. DB·Redis·ClamAV, 마이그레이션, API, 워커를 한 번에 처리합니다.

```bash
cd backend
uv sync
uv run python dev.py
```

**3. 프론트엔드**

새 터미널을 열어 저장소 루트에서 실행합니다.

```bash
cd frontend
npm install
npm run dev
```

**4. 로그인**

화면은 http://localhost:5173, API 문서는 http://localhost:8000/docs 에서 열립니다. DB를 처음 만들 때 아래 로컬 테스트 계정이 들어갑니다(비밀번호는 모두 `brain2026!`).

| 이메일 | 역할 |
| --- | --- |
| `admin@hedy.co.kr` | 회사 관리자 |
| `minjun.kim@hedy.co.kr` | PM |
| `yujin.choi@hedy.co.kr` | PL · 기획팀 |
| `doyun.lee@hedy.co.kr` | PL · 주문·결제 개발 |
| `gildong.hong@hedy.co.kr` | 멤버 · 기획팀 |
| `seoyeon.park@hedy.co.kr` | 멤버 · 주문·결제 개발 |

</details>

<details>
<summary><b>이미 설정을 마친 뒤 실행할 때</b> — 백엔드 → 프론트엔드</summary>

<br>

```bash
cd backend
uv run python dev.py
```

```bash
cd frontend
npm run dev
```

- 포트를 바꾸려면 `uv run python dev.py --port 8001`로 실행하고 `VITE_API_PROXY_TARGET`도 바꿉니다.
- `--no-embedding`을 붙이면 임베딩 워커 없이 실행합니다. 새로 승인한 문서는 검색되지 않습니다.
- 워커는 코드가 바뀌어도 자동으로 다시 뜨지 않으므로 `dev.py`를 다시 실행합니다.
- 종료는 `Ctrl+C`, DB 등 컨테이너는 루트에서 `docker compose stop`으로 끕니다.

</details>

<details>
<summary><b>테스트와 코드 검사</b></summary>

<br>

```bash
cd backend
uv run python -m pytest tests/unit app/mcp/tests
```

```bash
cd frontend
npm run lint
npm run build
```

`CLAMAV_ENABLED=true`인데 ClamAV가 꺼져 있으면 업로드 관련 테스트가 실패합니다.

</details>

## 12. 배포

`main`에 병합하면 [GitHub Actions](.github/workflows/deploy.yml)가 AWS EC2에서 [`docker-compose.prod.yml`](docker-compose.prod.yml)로 다시 빌드·실행합니다. 외부에는 Nginx의 HTTP 80 포트만 열고, MCP 연결에는 ngrok HTTPS 주소를 씁니다. 자세한 절차는 [배포 가이드](docs/deployment-http.md)를 따릅니다.

## 13. 참고 문서

| 구분 | 문서 | 내용 |
|---|---|---|
| MCP | [MCP OAuth](docs/MCP_OAuth.md) | 인증 흐름, 권한 범위, 도구 동작 |
| MCP | [파일 전송 가이드](docs/FILE_TRANSFERS.md) | 파일 업로드·다운로드와 클라이언트 지원 범위 |
| 평가 | [영향 팀 판정 최종 평가](영향팀판정_테스트결과/7단계_D최종평가_결과.md) | D 테스트셋 결과와 분석 |
| 평가 | [영향 팀 판정 C 평가](영향팀판정_테스트결과/6단계_C평가_결과.md) | 개선 전 평가 결과 |
| 평가 | [챗봇 검증 결과](영향팀판정_테스트결과/챗봇_검증결과.md) | 의도 분류·검색·답변·권한 평가 |
| 데이터 | [A·B 데이터셋](data/docset/README.md) | 문서, 질문, 변경 시나리오 구성 |
| 데이터 | [D 테스트셋](data/테스트셋D/README.md) | 최종 평가 데이터 구성 |
| 개발 | [프론트엔드 안내](frontend/README.md) | 목업 모드, 폴더 구조 |
| 개발 | [kordoc 수정판](backend/tools/kordoc/README.md) | HWP·HWPX 파서 빌드 |
| 배포 | [배포 가이드](docs/deployment-http.md) | HTTP + ngrok 배포 |

## 14. 팀원

<table>
  <tr>
    <td rowspan="6" align="center" width="220">
      <img src="frontend/public/favicon.svg" alt="찐최종" width="96"><br>
      <b>찐최종</b><br>
      <sub>SK Networks AI Family Camp<br>35기 1조</sub>
    </td>
    <th align="left">이름</th>
    <th align="left">담당 역할</th>
    <th align="left">GitHub</th>
  </tr>
  <tr>
    <td>박수휘</td>
    <td>프론트엔드, 문서 분석·승인 흐름, 변경 비교, Celery 워커, 3줄 요약</td>
    <td><a href="https://github.com/soohwi"><img alt="soohwi" src="https://img.shields.io/badge/soohwi-181717?style=flat-square&logo=github&logoColor=white" /></a></td>
  </tr>
  <tr>
    <td>정은미</td>
    <td>문서 파싱, 청킹·임베딩·검색(RAG), 파일 검사·개인정보 마스킹, RAG 평가</td>
    <td><a href="https://github.com/eunmiii"><img alt="eunmiii" src="https://img.shields.io/badge/eunmiii-181717?style=flat-square&logo=github&logoColor=white" /></a></td>
  </tr>
  <tr>
    <td>박찬룡</td>
    <td>챗봇, 인증·조직·프로젝트 API, 감사 로그, 관리자·설정 화면, EC2 배포 구성</td>
    <td><a href="https://github.com/chan3623"><img alt="chan3623" src="https://img.shields.io/badge/chan3623-181717?style=flat-square&logo=github&logoColor=white" /></a></td>
  </tr>
  <tr>
    <td>최우석</td>
    <td>MCP 서버·OAuth, 문서·알림 API, S3 저장소, MCP 외부 연결(ngrok)</td>
    <td><a href="https://github.com/wsc9150"><img alt="wsc9150" src="https://img.shields.io/badge/wsc9150-181717?style=flat-square&logo=github&logoColor=white" /></a></td>
  </tr>
  <tr>
    <td>차윤정</td>
    <td>영향 팀 판정, 평가 데이터셋, 판정 실험·최종 평가</td>
    <td><a href="https://github.com/YOONJUNGCHA"><img alt="YOONJUNGCHA" src="https://img.shields.io/badge/YOONJUNGCHA-181717?style=flat-square&logo=github&logoColor=white" /></a></td>
  </tr>
</table>

<details>
<summary><b>협업 방식</b></summary>

<br>

- 브랜치: 팀원별 브랜치 → `dev` → `main`, PR로 병합
- 커밋: `feat` · `fix` · `refactor` · `docs` · `test` · `chore` 등 접두어 + 내용

</details>
