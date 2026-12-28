# 헤디 RAG 단계별 모델 비교

## 비교 대상

`compare_llm_models.py`는 의도 분류, 질문 분리, 답변 생성, 근거 검증을 독립적으로 평가한다. 각 모델은 동일한 입력·프롬프트로 평가한다. Responses 후보의 추론 강도는 모두 `medium`으로 명시한다. 기존 서비스의 기본 모델/추론 강도는 변경하지 않는다.

| 실행 이름 | API 모델 | API | 추론 강도 |
|---|---|---|---|
| `luna-decisions` | `gpt-6-luna` | Decisions | 해당 없음 |
| `luna-medium` | `gpt-6-luna` | Responses | medium |
| `terra-medium` | `gpt-6.1-terra` | Responses | medium |
| `sol-medium` | `gpt-6.2-sol` | Responses | medium |

Decisions는 선택지·참거짓 판별을 지원하므로 의도 분류의 원시 선택, 질의 분리 필요 여부/단일 질의 범위, 근거 충분 여부를 평가한다. 자유 형식 하위 질문 생성·답변 생성은 지원하지 않아 검색 및 답변 품질을 N/A로 표시한다. 의도 분류의 원시 Decisions 결과에는 Responses fallback을 섞지 않으며, 통합 평가에서만 기존 서비스의 confidence/복합 질문 fallback 정책을 재사용한다.

## 준비 및 실행

PowerShell에서 저장소의 `backend`로 이동한다. `.env`의 키를 변경할 필요는 없으며 OpenAI API 연결과 로컬 평가 DB가 필요하다. 질문 분리의 검색 지표는 실제 평가 전용 HEAD 인덱스를 사용한다. 이미 평가 DB에 문서가 적재되어 있으면 다시 적재하지 않는다. 미준비 상태라면 기존 [재현 절차](results/baseline_report.md)의 설정 및 적재 명령을 먼저 실행한다. `load_eval_org.py` 이후에는 PM의 문서 공개 범위가 바뀔 수 있으므로 검색 결과에는 접근 가능한 관련 청크 수를 함께 기록한다.

```powershell
cd backend
$env:PYTHONPATH = '.'
$env:PYTHONUTF8 = '1'

python tests/assistant_eval/compare_llm_models.py --dry-run --out storage/rag_model_compare

# 연결 확인용 소규모 실행
python tests/assistant_eval/compare_llm_models.py --stage intent --limit 1 --repeats 1 --out storage/rag_model_smoke

# 전체 단계, 모델당 3회, 규칙/원문 기준선 포함
python tests/assistant_eval/compare_llm_models.py --out storage/rag_model_compare --repeats 3
```

`python`이 백엔드 가상환경의 Python을 가리키지 않으면 `uv run python` 또는 `.\.venv\Scripts\python.exe`를 사용한다. 네트워크나 인증이 실패하면 중단한 뒤 동일한 옵션에 `--resume`을 붙여 재개한다. 비용이 발생하는 평가이므로 `--limit`으로 연결과 입력을 먼저 확인한다. 결과는 질문마다 `runs.jsonl`에 기록되며, `--report-only`로 기존 실행 결과의 표를 다시 생성할 수 있다.

개별 단계도 실행 가능하다.

```powershell
python tests/assistant_eval/compare_llm_models.py --stage intent --out storage/rag_intent
python tests/assistant_eval/compare_llm_models.py --stage split --out storage/rag_split
python tests/assistant_eval/compare_llm_models.py --stage answer --out storage/rag_answer
python tests/assistant_eval/compare_llm_models.py --stage grounding --out storage/rag_grounding
```

기존 baseline DB를 재현할 때 `backend`에서 다음 환경 변수를 사용한다(실제로 해당 평가 DB·파일이 존재할 때).

```powershell
$env:POSTGRES_DB = 'rag_baseline_64696e4'
$env:LOCAL_STORAGE_DIR = (Join-Path (Get-Location) 'storage/rag_baseline_64696e4')
$env:KORDOC_CLI = (Join-Path (Get-Location) 'storage/rag_baseline_kordoc/dist/cli.js')
$env:REDIS_URL = 'redis://localhost:6379/15'
```

## 데이터와 지표 정의

| 단계 | 데이터 | 주요 지표 |
|---|---|---|
| 의도 | 기존 165문항 + 인사 3문항 | any-gold/primary accuracy, macro precision/recall/F1, weighted F1, 혼동행렬, 복합 의도 처리 |
| 분리 | 기존 검색 51문항/57 근거 + 복합 6문항. 12문항에 분리·범위 라벨 | Hit/Recall/Precision/nDCG@1·3·5, MRR, 전체 근거 확보율, 후보@20, 과잉/누락 분리, anchor 보존율, 범위 정확도 |
| 생성 | 기존 baseline 52문항의 동일 근거 스냅샷 (게스트 및 접근 거부 제외) | 정답/부분/오답/거절, 근거 충실도, 관련성, 완전성, 인용 유효성/정확성/커버리지, 환각·근거 없는 주장, 적절한 거절 |
| 검증 | 기존 인용 평가 44문항 + 통제 사례 24문항 | accuracy, 오류 precision/recall/F1/F2, 오통과/오거절, 판정 커버리지, 유형별 및 코드+LLM 통합 성능 |

검색 `Recall@K`는 기존 정답의 근거 그룹 기준이다. `all_evidence@K`는 근거 그룹 전체가 발견된 질문의 비율이다. `chunk_recall@K`는 실제 관련 청크 중 검색된 청크의 비율이다. Precision@K 및 nDCG@K는 정답 그룹 문자열 조건에 맞는 청크를 이진 관련 청크로 처리한다. IDCG는 질문별 권한 범위의 실제 HEAD 청크 중 관련 청크 수로 산출한다. 접근 가능한 관련 청크가 없는 질문은 nDCG를 N/A로 두며 개수를 기록한다. 별도의 등급 관련성 평가가 필요한 경우 근거 라벨을 수동으로 보완한다.

분리 라벨의 anchor 보존율은 토큰 문자열 확인에 기반한 의미 보존 대리 지표다. `meaning_preserved`와 `semantic_split_correct`는 같은 12개 사례를 고정 채점 모델로 평가하며, `scope_accuracy`에는 직접 작성한 범위 라벨을 사용한다. Decisions에는 해당 라벨을 이용한 split-needed/단일 scope 정확도만 적용한다. 전체 검색이 불가능해도 라벨이 있는 질의의 직접 분리 비교는 수행할 수 있다.

의도 복합 처리에서 기존 any-gold 기준과 첫 번째 정답 의도 기준을 별도 집계한다. Decisions의 복합 인식 정확도와 Responses의 실제 표현된 의도 정확도는 구분해 해석한다.

### 더 정확한 동일 근거 입력 생성

기존 `baseline_chatbot.json`은 원 평가 코드가 각 근거를 최대 1,200자로 잘라 저장한 파일이다. 동일한 입력이므로 생성 모델을 비교할 수 있지만, 전체 근거로 답변하는 서비스와 입력 길이가 다를 수 있다. 현재 평가 DB의 전체 근거를 고정하려면 기존 스크립트의 `--full-evidence` 옵션으로 새 스냅샷을 한 번 만든 뒤 비교 실행에서 `--baseline`을 지정한다.

```powershell
python tests/assistant_eval/eval_chatbot.py --intent '내용 질의' --full-evidence --out storage/rag_context_snapshot
python tests/assistant_eval/compare_llm_models.py --stage answer --baseline storage/rag_context_snapshot/chatbot_results.json --out storage/rag_answer_full
```

근거 검증은 직접 작성한 통제 사례와 기존 LLM 채점에서 가져온 사례를 `by_source`로 구분한다. 근거 오류가 있는 답을 양성으로 정의하고, 통제 사례를 주 근거로 사용한다. `check_grounding`이 지원 여부를 판정하지 못하면 노 디시전을 기록하며 오류 탐지 성공으로 세지 않는다. 코드 규칙을 적용한 서비스의 fail-closed 통합 결과는 `combined_code_and_llm`에 별도 저장한다. 신규 라벨과 기존 LLM의 채점은 최종 독립 평가 전에 사람의 확인이 필요하다.

## 비용과 결과

각 실제 API 요청의 모델, 엔드포인트, 추론 강도, 요청 소요 시간, usage, 실패를 기록한다. 모델 답변에 대한 자동 채점은 기본적으로 기존 `gpt-6.1-terra`를 사용하며 채점 API 호출 시간/비용은 모델 자체의 사용량과 분리한다. 후보와 동일한 모델이 채점하는 편향을 확인하려면 `--judge-model`을 바꾸거나 질문별 결과를 사람이 가려서 채점한다.

모델 이름 또는 `모델:엔드포인트`를 키로 하고 `input`, `cached_input`, `output` 값을 100만 토큰당 USD 단가로 제공한다. 예를 들어 파일에는 `gpt-6-luna:decisions`, `gpt-6-luna:responses`, `gpt-6.1-terra:responses`, `gpt-6.2-sol:responses`를 별도 키로 둘 수 있다. 평가 시점에 사용하는 실제 가격을 기록하고 `--prices <가격 JSON>` 옵션을 지정한다. 가격을 제공하지 않거나 API에서 사용량이 누락되면 비용을 N/A로 표시한다. reasoning tokens는 output tokens에 포함되므로 비용을 두 번 계산하지 않는다.

결과 파일은 다음과 같다.

- `manifest.json` 모델/프롬프트/데이터 해시/반복 횟수/커밋/실험 조건
- `runs.jsonl` 질문별 원시 실행 결과와 API usage (재개용)
- `results.json` 전체 원시 결과와 계산한 토큰·비용
- `summary.json` 단계별 모델 지표, 혼동행렬, 유형별/회차별 집계, 회차별 표준편차
- `summary.csv` 모델별 비교용 수치
- `report.md` 단계별 Markdown 모델 비교표

## 선정 모델 조합의 통합 평가

개별 단계의 지표를 검토한 뒤 실제 기존 LangGraph 챗봇 전체를 실행하는 `eval_model_composition.py`를 사용한다. 모델을 하나로 고정한 baseline과 선택한 조합을 같은 질문·사용자·DB로 비교한다. 질문 분리와 답변 생성은 생성 가능한 Responses 후보만 선택할 수 있다. Decisions 의도 분류는 기존 조건에 따라 fallback을 이용하고 fallback 모델을 결과에 기록한다.

아래 모델 배치는 실행 예시일 뿐 평가로 채택한 조합은 아니다.

```powershell
python tests/assistant_eval/eval_model_composition.py --route luna-medium --split luna-medium --answer luna-medium --verify luna-medium --out storage/rag_composition_baseline

python tests/assistant_eval/eval_model_composition.py --route luna-decisions --route-fallback luna-medium --split luna-medium --answer terra-medium --verify sol-medium --out storage/rag_composition_candidate
```

결과의 기존 `chatbot_report.md`는 전체 답변 품질, 권한 누출, 출처, 최초 표시 시간과 전체 응답 시간을 비교하는 데 사용하고 `composition.json`에는 단계별 모델과 서비스 호출 토큰/비용을 기록한다. `--intent all`로 원래 170건의 전체 챗봇 질문을 비교할 수도 있다. `rewrite` 및 별도 SQL 생성 등의 보조 호출은 고정 Luna 설정을 사용한다.
