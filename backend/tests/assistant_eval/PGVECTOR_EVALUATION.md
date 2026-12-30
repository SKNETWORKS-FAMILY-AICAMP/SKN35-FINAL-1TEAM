# pgvector 실제 DB 검증 (2026-12-23)

## 후속 실측 및 Gemma 개선 (2026-12-23)

- 최초 실제 DB 평가 결과: `results/pgvector_20261223_161042_f28a9d/`. 승인 버전 65개, HEAD 33개 및 HEAD 청크 1,355개, 검색 권한/범위 40건 모두 통과. 당시 적은 강제 HNSW ANN Recall@5/10 100%는 캐시된 실행 계획 때문에 HNSW를 쓰지 않은 값이라 무효다. 다시 측정한 값은 51문항 93.7% / 96.5%, 101문항 Recall@5 95.0%다(`results/gemma_upgrade_report_20261223/`). 자연 실행 계획은 HNSW를 쓰지 않는다.
- 동일한 실문서 파싱 결과와 51개 평가 질문을 사용한 오프라인 실모델 재임베딩 결과(`../chunk_eval/results/20261223/gemma_title_ensemble.json`): Gemma 기존 대비 제목 분리 방식의 Hit@1 56.86% → 62.75%, Recall@5(전체 근거) 82.35% → 84.31%, MRR 0.6914 → 0.7362. BGE-M3의 기존 실측 Recall@5 84.31%와 동률이며 MRR 0.6589보다 높지만, Hit@5는 BGE-M3 90.20%, Gemma 88.24%로 낮다. 두 입력 벡터를 합치는 실험은 제목 분리 단독보다 MRR이 낮아 채택하지 않았다. 이 수치는 변경된 DB 적재 결과가 아니다.
- 제목 분리 입력 및 실제 모델 입력 SHA-256 저장을 운영 청킹/워커 코드에 반영했다. 기존 승인 버전은 청킹 코드 fingerprint 변경에 따라 재적재 대상이 된다. 적재 전환 중에는 기존 방식 벡터도 검색될 수 있으므로 완료 후 재평가한다.
- 기존 실측 기록을 유지하면서 동일 평가 DB를 재적재하고 실제 권한 40건, ANN, 모델 비교, 운영 검색을 재검증하는 명령(루트에서 실행):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\backend\tests\assistant_eval\run_pgvector_evaluation.ps1 -GemmaUpgrade
```

결과는 `results/gemma_upgrade_<실행ID>/`에 기록된다. 새 DB 실측이 완료되어야 변경된 운영 검색 지표로 보고할 수 있다. 여러 입력 형식을 이미 같은 질문셋으로 개발/비교했으므로 별도의 독립 질문셋으로 추가 검증하는 것이 바람직하다.

초기 실행 이력: 최초에는 실행 환경의 Docker API 접근 거부, PostgreSQL/Redis 연결 시간 초과 및 OpenAI API DNS 오류가 발생했으나 이후 사용자 터미널에서 최초 실측을 완료했다. 후속 개선은 직접 DB 접속이 확인되어 `results/gemma_upgrade_direct_20261223_192926/`에 실제 재적재/재검증을 시작했으며 완료 여부는 각 결과 로그로 판정한다.

## 실행 전 격리

**자동 실행:** 프로젝트 루트에서 `powershell -NoProfile -ExecutionPolicy Bypass -File .\backend\tests\assistant_eval\run_pgvector_evaluation.ps1` 를 실행한다. 아래 수동 절차 대신 새 평가 DB, 별도 임시 Redis 컨테이너, 실제 Celery 워커, 승인/권한/ANN/모델/검색 시험을 순서대로 처리한다. 결과와 실패 로그는 `results/pgvector_<실행ID>/`에 남기며, 기존 서비스 DB와 Redis는 변경하지 않는다.

기존 서비스 DB·파일·Redis와 분리한다. 아래 명령은 Docker Desktop의 프로젝트 컨테이너가 실행되는 권한 있는 PowerShell에서 수행한다. 새 DB 이름을 사용한다. 기존 DB 삭제나 초기화는 하지 않는다.

루트에서:

```powershell
docker compose up -d --wait postgres redis
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" pgvector_eval_20261223'
docker compose exec -T postgres sh -c 'for f in /docker-entrypoint-initdb.d/01_extensions.sql /docker-entrypoint-initdb.d/02_schema.sql; do psql -U "$POSTGRES_USER" -d pgvector_eval_20261223 -v ON_ERROR_STOP=1 -f "$f" || exit 1; done'
docker compose run --rm -e PGDATABASE=pgvector_eval_20261223 migrate
```

아래 환경 변수는 **워커용 터미널과 평가용 터미널 모두** 동일하게 설정한다. Redis 15번은 다른 프로세스가 쓰지 않는지 먼저 확인하고, 사용 중이면 비어 있는 DB 번호로 바꾼다. 기존 서비스 워커가 평가 큐를 소비하지 않도록 반드시 별도 Redis DB를 사용한다.

```powershell
cd backend
$env:PYTHONPATH = '.'
$env:PYTHONUTF8 = '1'
$env:POSTGRES_DB = 'pgvector_eval_20261223'
$env:POSTGRES_HOST = 'localhost'
$env:STORAGE_BACKEND = 'local'
$env:LOCAL_STORAGE_DIR = (Join-Path (Get-Location) 'storage/pgvector_eval_20261223')
$env:REDIS_URL = 'redis://localhost:6379/15'
$env:CELERY_BROKER_URL = $env:REDIS_URL
$env:KORDOC_CLI = (Join-Path (Get-Location) 'storage/rag_baseline_kordoc/dist/cli.js')
$env:HF_HUB_OFFLINE = '1'  # 모델 캐시를 준비한 경우
```

워커 터미널 (종료하지 않고 유지):

```powershell
.\.venv\Scripts\python.exe -m celery -A app.worker.celery_app worker -Q embedding -P solo -c 1 -l info
```

평가 터미널:

```powershell
.\.venv\Scripts\python.exe tests/assistant_eval/eval_pgvector_approval.py --out tests/assistant_eval/results/pgvector_20261223/approval.jsonl
.\.venv\Scripts\python.exe tests/assistant_eval/eval_pgvector_ann.py --out tests/assistant_eval/results/pgvector_20261223/ann.json --repeats 3
.\.venv\Scripts\python.exe tests/assistant_eval/eval_pgvector_models.py --out tests/assistant_eval/results/pgvector_20261223/models.json --allow-openai
.\.venv\Scripts\python.exe tests/assistant_eval/eval_retrieval.py --out tests/assistant_eval/results/pgvector_20261223/retrieval.json
```

## 검증 범위 및 해석

- 승인 적재: 평가 문서세트의 실제 파일을 버전 순으로 pending 상태에 준비하고, 서비스의 `approve_document`를 호출한다. 임의 HEAD 지정이나 worker mock 없이 실제 승인 상태와 HEAD를 확인하고 실제 Celery 큐를 통해 적재 완료를 기다린다. 승인 전 적재 방지와 승인 후 청크 수를 확인한다. **업로드 API 및 분석/승인요청 API 자체의 E2E 테스트는 아니다.** 구매 B의 v4가 존재하는 문서도 포함하여 현재 질문셋의 최신본과 일치시킨다.
- 권한: 실 PostgreSQL에서 벡터/하이브리드 검색의 같은 팀, 다른 팀, 같은 회사 내 비멤버, 다른 회사, 기본 비 HEAD 제외, 명시적 승인 이력 허용을 검사한다. 팀 내부 상태 변경은 트랜잭션에서 실 DB에 적용한 뒤 롤백한다.
- ANN: 실제 질문 임베딩을 만들고, 운영 `search_chunks`가 실행한 SQL을 캡처하여 동일한 SQL의 Exact / 기본 옵티마이저 / 강제 진단 실행을 비교한다. `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 전체 계획을 저장한다. HNSW 탐색이 실제 발생한 경우에만 ANN Recall 집계에 포함한다. 강제 인덱스 실행 결과는 기본 계획 성능으로 주장하지 않는다. 정확 검색의 경계 거리 동률은 ID 기반 Recall 결과에 영향을 줄 수 있다.
- 임베딩 모델: 승인된 HEAD의 동일한 마스킹 청크와 동일 질문셋을 사용한다. Gemma 실 적재 벡터, 실제 BGE-M3 모델, 실제 OpenAI API 벡터를 정확 코사인 검색으로 평가한다. OpenAI 사용 시 테스트용 마스킹 텍스트만 외부 전송한다. 서버에 연결되지 않으면 실패하며 대체 점수를 만들지 않는다.
- `eval_retrieval.py`는 운영 검색 전체 성능이다. ANN 재현율과 검색 정답 재현율을 구별한다.

완료 판단은 실제 생성된 결과(JSON/JSONL)의 범위, 실패 건수, 실행 계획 및 수치를 검토한 후에 한다. 스크립트 작성 및 문법 검증만으로 통과 처리하지 않는다.
