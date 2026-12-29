"""영향 팀 판정 평가 (EXP-01·IMP-02 조정용). data/docset의 변경 시나리오를 운영과 같은 경로로 판정하고 라벨과 비교한다.

    cd backend
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --dry-run          # LLM 없이 입력만 만들어 점검
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --limit 5          # 앞 5건만 실제 판정
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --effort minimal --label minimal
    PYTHONPATH=. uv run python tools/eval_judge.py --project B --repeat 3         # 같은 입력 3번 → 일치율
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --sets 대조셋 --gold-diff   # 5단계: 대조셋만
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --method rule      # 규칙 기준선 (LLM 없음, 0단계 10번)
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --method all       # 전체 발송 기준선
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --signals ref --dry-run   # 참조 거리 신호 확인 (0단계 10번)
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --signals related --label G2   # ablation G2 (5단계)
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --signals related --min-similarity 0.45 --label G2_045
    PYTHONPATH=. uv run python tools/eval_judge.py --project C --sets 실제 "새 문서" --dry-run   # C 테스트셋 (load_c)

무엇을 판정하나 (로더: load_teams·load_scenarios, 테스트계획 0단계 2번)
    기존   라벨 엑셀(3_변경시나리오/…_라벨.xlsx)의 시나리오 TR-                  ┐ 조정용 (기본값)
    보강   영향판정_보완.xlsx '보강' 시트의 드문 유형 SA-·SB- (제출본 파일 있음)  ┘
    대조셋 영향판정_보완.xlsx '대조셋' 시트의 CA-·CB- (제출본 없음 → --gold-diff만, 5단계 측정용)
    변경마다 그룹 ID(같은 사건으로 묶인 변경, 보완 엑셀 '그룹 ID')가 붙는다. 대응표에 없으면 혼자서 한 그룹.
    실제   1_문서세트/<프로젝트>/변경이력_정답.xlsx의 실제 변경 CHG- (승인·반려·승인 대기)        ← 조정용 (기본값)
    읽을 때 시트끼리 맞는지 확인하고, 틀리면 조용히 빼지 않고 DataError로 멈춘다
    (팀 이름·판정 값·중복 라벨·소유 팀·기준 버전=HEAD 버전·제출본 파일·'영향 있음 팀 수'·그룹 ID).
    새 문서 영향판정_보완.xlsx '새 문서 v1 라벨'의 V1-<프로젝트>-<문서> 26건 (--sets 새 문서, 일반 변경과 따로 채점)
           제출본 = v1 파일 전체를 '추가' 행으로. 다른 팀 문서는 그 v1이 올라온 날 '전에' HEAD였던 것만 (0단계 13번)

조각 나누기 (app/intelligence/judge/split.py, 테스트계획 2장 '입력 크기 상한과 분할')
    LLM 판정은 모두 plan_chunks → judge_plan을 거친다. 수정본은 거의 1조각(= judge 한 번), 새 문서는 여러 조각.
    --dry-run이 조각 수·못 보는 행·잘린 칸과 실제 토큰(o200k)을 출력한다

시점 맞추기 (테스트계획 0단계 5번)
    시나리오는 지금 HEAD 위의 가상 제출이라 팀 문서도 지금 HEAD를 쓴다.
    실제 변경은 요청일 시점의 팀 문서를 쓴다: 요청일 '전에' 반영된 버전 중 마지막 것 (v1 날짜 = v1 파일의 개정 이력,
    v2 이후 = 문서이력 '변경 요청'의 처리일). 같은 날 반영된 버전은 못 본 것으로 본다. 그때 v1도 없던 문서는 뺀다.

무엇을 재나 (판정 쌍 = 시나리오 × 소유 팀이 아닌 팀, 라벨 '영향 팀 라벨' 시트)
    재현율(1순위 지표, 놓친 팀이 가장 위험) · 정밀도 · F1 · 정확도
    경계 사례(경계=Y)만의 재현율·정확도, 대체 결과(빠진 팀 규칙 채움) 수, 호출 지연(평균·p95), 토큰
    --repeat N이면 쌍마다 N번 중 판정이 모두 같은 비율 (gpt-5 계열은 temperature로 고정할 수 없다)

어떻게 판정하나 (운영 app/worker/tasks/impact.py와 같은 함수)
    HEAD(문서이력.xlsx 'HEAD 현황') ↔ 시나리오 제출본을 prepare → analyze로 diff → 변경 행
    팀 = 회사_인원풀.xlsx '프로젝트별 팀 구성'(하는 일·키워드), 팀 문서 = 'HEAD 현황'의 소유 팀 문서(바뀐 문서 제외)
    → build_judge_input → judge(추론 정도 --effort)
    --gold-diff: 파이프라인 diff 대신 라벨 파일의 '변경 상세(diff)' 행을 쓴다 (diff 오류와 판정 오류를 나눠 볼 때)

재료 5·6 (--signals, 테스트계획 ablation G1 ref / G2 related / G3 ref related, 만드는 법은 judge_signals.py)
    ref      참조 경로: 보이는 문서들의 엔티티(정의·참조)로 참조 관계를 만들고 바뀐 문서에서 팀 문서까지 가장 짧은 경로.
             바뀐 문서는 기준 버전 + 제출본의 엔티티를 합쳐 쓴다 (새로 생기는 연결과 끊기는 연결 모두. 대조셋은 기준 버전만)
    related  유사 문단: 팀 HEAD를 운영과 같은 청크·임베딩으로 캐시(tools/.embed_cache)하고 바뀐 행으로 검색.
             처음 한 번은 임베딩 모델을 올리고 문서마다 임베딩해서 느리다
    --signals를 주면 LLM 없이 구간별 '영향 있음' 비율(신호 확인, 0단계 10·15번)을 먼저 출력하고 summary.json에도 남긴다

5단계 새 재료 (테스트계획 5단계 ③, 재료마다 옵션 하나. 안 주면 v_base와 같은 문제지·프롬프트)
    --keyword        4-2ⓐ 유사 문단에 키워드(BM25) 섞기 (--signals related 필요)
    --context        4-3 앞뒤 문맥
    --schedule       4-4 다른 문서의 일정
    --assignment     4-5 담당 팀 (화면설계서 '담당 개발팀' 등)
    --alert-history  4-6 알림 이력 (실제 변경만 의미가 있다: 앞선 실제 변경의 라벨을 이력으로 쓴다)

재료 7 과거 기록 (--past-from, 테스트계획 14장 'A·B 확인 실험')
    --past-from <결과 폴더…>  기록 없이 돌린 판정 결과에서 다수결이 라벨과 다른 쌍을 '사람이 고친 기록'으로 만든다
             (놓침 → 추가, 과잉 → 제외). 변경마다 자기보다 앞선 기록만 넣는다:
             실제 변경은 요청일 순(같은 날은 못 본 것으로), 시나리오(기존·보강)는 번호 순(한 칸 = 1일로 계산, 실제 시간 아님).
             고르기는 운영과 같다: 바뀐 행과 기록 문장의 임베딩 유사도 × 시간 가중치, 팀마다 상위 5개 (pick_past_decisions).
             고른 기록은 결과 폴더의 past.jsonl에 남는다

모델 비교 ⑥ Luna Decisions (--decisions, 모델은 gpt-6-luna만)
    같은 프롬프트(developer 메시지)·같은 문제지를 POST /v1/decisions로 보내고, 팀마다 predicate 질문 하나를 묻는다.
    확률 ≥ DECISION_THRESHOLD(0.5)면 영향 있음. 이유 글이 없어서 reason 칸에 확률(p=…)을 남긴다 (기준값을 바꿔 다시 셀 때 쓴다).
    조각 나누기·빠진 팀 재요청·대체 판정은 judge()를 그대로 거친다 (Decisions 답을 판정 양식으로 바꾸는 어댑터)
    --hierarchy      4-7 문서 상하위 관계
    재료를 만드는 규칙은 운영과 같은 함수(app/intelligence/judge/materials.py)다. 운영 스위치는 materials.ENABLED

주의
    A·B는 조정용이다. 여기서 나온 점수는 발표·보고 수치로 쓰지 않는다 (data/docset/README.md, 최종 점수는 C 테스트셋).
    실제 판정은 OpenAI API를 부른다 (A 75건 ≈ 판정 75번). 먼저 --dry-run·--limit으로 확인한다.
    결과: tools/eval_runs/<시각>_<label>/ 에 pairs.jsonl(쌍별 판정)·calls.jsonl(호출별)·summary.json
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import openpyxl
from judge_signals import (
    EmbeddingCache,
    followed_signals,
    reference_signals,
    related_signals,
    signal_report,
)

from app.core.config import settings
from app.core.document_workflow import format_change_text
from app.intelligence.judge import split
from app.intelligence.judge.inputs import (
    PAST_IDS,
    PAST_MIN_SIMILARITY,
    PastDecision,
    Team,
    TeamDocument,
    TeamSignals,
    build_judge_input,
    past_action,
    pick_past_decisions,
)
from app.intelligence.judge.materials import (
    OFF,
    Materials,
    alert_history,
    assigned_items,
    attach_context,
    past_change,
    schedule_paragraphs,
    shared_fields,
)
from app.intelligence.judge.outline import outline
from app.intelligence.judge.schemas import Evidence, JudgeOutput, TeamJudgment
from app.intelligence.judge.split import Plan, judge_plan, plan_chunks
from app.intelligence.prompts.judge import PROMPT_VERSION
from app.pipeline.analyze import (
    AnalysisResult,
    InjectionBlocked,
    ParseError,
    PreparedDocument,
    analyze,
    cache_signature,
    prepare,
    prepare_stored,
)
from app.pipeline.diff.diff import paragraph_refs
from app.pipeline.diff.minor import MinorCheck
from app.pipeline.entities.extract import extract_entities
from app.worker import related_paragraphs
from app.worker.parsed_cache import file_sha256, signature_id
from app.worker.past_decisions import best_similarity, change_ids
from app.worker.related_paragraphs import MIN_SIMILARITY, change_queries
from app.worker.tasks.documents import new_document_rows
from app.worker.tasks.impact import (
    entity_refs,
    model_name,
    reasoning_effort,
    with_reasoning,
)

ROOT = Path(__file__).resolve().parents[2]
DOCSET = ROOT / "data" / "docset"
DOC_DIR = DOCSET / "1_문서세트"
SCENARIO_DIR = DOCSET / "3_변경시나리오"
SUPPLEMENT = SCENARIO_DIR / "영향판정_보완.xlsx"   # 보강·대조셋·그룹 ID (테스트계획 2장 '데이터 보완')
RUNS = Path(__file__).resolve().parent / "eval_runs"
# 승인 원본(HEAD·이전 버전) 파싱 캐시. 키는 운영 parsed_cache와 같다: {파일 sha256}/{서명 ID}.json (마스킹본만, 원문 없음)
PARSE_CACHE = Path(__file__).resolve().parent / ".parse_cache"
PROJECTS = {
    "A": ("26.11.19쇼핑몰A", "26.11.19쇼핑몰A_변경시나리오_라벨.xlsx"),
    "B": ("26.11.20구매B", "26.11.20구매B_변경시나리오_라벨.xlsx"),
}
HEADER_ROW = 3  # 엑셀 시트마다 제목·빈 줄 뒤 3번째 줄이 열 이름
AFFECTED, NOT_AFFECTED = "영향 있음", "영향 없음"
# 판정 제외 팀. 운영은 DB 팀 정보의 판정 제외 표시를 쓰는데, 인원풀 엑셀에는 그 열이 없어 여기서 표시를 채운다 (테스트계획 1장)
JUDGE_EXCLUDED_TEAMS = {"PMO"}

# 변경 묶음. 기존·보강은 조정(1~4단계)에 쓰고, 대조셋은 5단계 측정에만 쓴다 (조정에 쓰면 답에 맞춰 프롬프트를 고치게 된다)
BASE, SUPPLEMENTED, CONTRAST, REAL, NEW = "기존", "보강", "대조셋", "실제", "새 문서"
SETS = (BASE, SUPPLEMENTED, CONTRAST, REAL, NEW)
# 새 문서는 일반 변경과 따로 채점한다 (입력이 전부 '추가'고 양·'영향 있음' 비율이 달라 섞으면 오답 출처를 못 나눈다, 테스트계획 2장)
TUNING_SETS = (BASE, SUPPLEMENTED, REAL)
OWNER_VERDICTS = {"소유 팀", "소유 팀(영향 있음)"}  # 실제 변경 라벨의 소유 팀 행 (판정 대상 아님)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# calls.jsonl의 상태 (테스트계획 12장). 대상 불일치는 로더 오류라 한 건이라도 있으면 실행 전체를 멈춘다 (check_targets)
OK, API_ERROR, INJECTION, PARSE_FAIL, INPUT_FAIL = "성공", "API 오류", "인젝션 차단", "파싱 실패", "입력 실패"
NO_ROWS = "변경 행 0건"   # 실패는 아니고 경고: 판정은 그대로 한다
REFERENCE, RELATED = "ref", "related"   # --signals: 재료 5 참조 경로, 재료 6 유사 문단
# --method: 판정 방식. 모두 '문제지 → 팀별 예측' 같은 모양이라 같은 실행 틀로 잰다 (테스트계획 8장)
LLM, RULE, ALL = "llm", "rule", "all"   # LLM / 규칙 기준선(공유 엔티티·참조 거리) / 전체 발송 기준선
QA_TEAM = "QA"   # QA 문서(TC)는 요구사항 ID를 거의 다 담아 규칙이 쉽게 맞힌다 → QA를 뺀 점수도 따로 본다 (0단계 10번)
RULE_DISTANCES = {"엔티티만": 0, "거리 1": 1, "거리 2": 2, "거리 3": 3, "연결만 있으면": None}   # 참조 거리 기준 후보


class DataError(ValueError):
    """엑셀 데이터끼리 맞지 않는다. 조용히 빼거나 고치지 않고 멈춘다 (테스트계획 0단계 3번)."""


# ───────────── 데이터 모양 ─────────────

@dataclass(frozen=True)
class TeamInfo:
    """인원풀 '프로젝트별 팀 구성' 한 줄 (재료 2)."""
    team_id: int
    name: str
    description: str
    keywords: tuple[str, ...]
    judge_excluded: bool = False


@dataclass(frozen=True)
class HeadDoc:
    """문서이력 'HEAD 현황' 한 줄. 파일을 파싱하면 TeamDocument(재료 3·4)가 된다."""
    name: str
    path: Path
    owner: str
    private: bool          # 공개 범위가 '팀 내부'
    version: str


@dataclass(frozen=True)
class Label:
    affected: bool
    boundary: bool         # 경계 사례 (사람이 하나씩 판정)


@dataclass(frozen=True)
class Scenario:
    """변경 1건과 그 정답. 시나리오는 '지금 HEAD에 이 변경을 올렸다면'이라는 가상 제출, 실제 변경은 그 요청일의 제출이다."""
    id: str
    set: str               # 기존 | 보강 | 대조셋 | 실제
    document: str
    owner_team: str
    kind: str              # 변경 유형 (값 변경·항목 삭제 …). 대조셋 시트에는 유형 열이 없어 "", 실제 변경은 '실제 변경(상태)'
    base_version: str      # 기준 버전. 시나리오는 지금 HEAD 버전, 실제 변경은 요청일 시점의 버전이어야 한다
    file: Path | None      # 제출본 파일. 대조셋은 없다 → 정답 diff(--gold-diff)로만 판정한다
    group: str             # 그룹 ID. 대응표에 없으면 자기 ID (혼자서 한 그룹)
    gold_rows: tuple[dict, ...]       # 정답 diff 행 (build_judge_input이 읽는 열 이름 그대로)
    labels: dict[str, Label]          # 팀 이름 → 정답 (소유 팀은 없다)
    # 판정기에 보여 줄 문서 (문서 이름 → 그때의 버전). None이면 지금 HEAD (시나리오). 실제 변경은 요청일 시점 (0단계 5번)
    docs: dict[str, HeadDoc] | None = None
    as_of: str = ""                   # 실제 변경의 요청일
    # C만: 나눠 보기 칸 (구성가이드 11장). tags = 제출 단위(계기·형식·바뀐 문서 ID 유형), team_tags = 팀 → 팀 문서 ID 유형
    tags: dict[str, str] = field(default_factory=dict)
    team_tags: dict[str, str] = field(default_factory=dict)


@dataclass
class Dataset:
    project: str
    teams: list[TeamInfo]
    heads: dict[str, HeadDoc]         # 문서 이름 → HEAD
    scenarios: list[Scenario]


# ───────────── 데이터 읽기 ─────────────

def _sheet(path: Path, name: str) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb[name].iter_rows(values_only=True))
    header = [str(c).strip() if c is not None else "" for c in rows[HEADER_ROW - 1]]
    out = [dict(zip(header, r, strict=False)) for r in rows[HEADER_ROW:]]
    return [r for r in out if any(v not in (None, "") for v in r.values())]


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def load_dataset(project: str, parsed: Parsed | None = None) -> Dataset:
    """parsed를 주면 실제 변경·새 문서도 읽는다 (v1 날짜를 v1 파일의 개정 이력에서 읽어야 해서 파싱이 필요하다)."""
    if project in C_DIRS:
        return load_c(parsed, project)
    teams, heads = load_teams(project)
    scenarios = load_scenarios(project, teams, heads)
    if parsed is not None:
        scenarios += load_real_changes(project, teams, heads, parsed)
        scenarios += load_new_documents(project, teams, heads, parsed)
    return Dataset(project, teams, heads, scenarios)


def load_teams(project: str) -> tuple[list[TeamInfo], dict[str, HeadDoc]]:
    """팀(인원풀)과 팀 문서(HEAD 현황). 문서 파일의 파싱은 team_objects가 한다 (파싱이 느려서 필요할 때만)."""
    roster = [r for r in _sheet(DOC_DIR / "회사_인원풀.xlsx", "프로젝트별 팀 구성") if r["프로젝트"] == project]
    teams = [
        TeamInfo(
            team_id=i,
            name=_text(r["팀"]),
            description=_text(r.get("하는 일")),
            keywords=tuple(k.strip() for k in _text(r.get("키워드")).split(",") if k.strip()),
            judge_excluded=_text(r["팀"]) in JUDGE_EXCLUDED_TEAMS,
        )
        for i, r in enumerate(roster, start=1)
    ]
    doc_dir = DOC_DIR / PROJECTS[project][0]
    heads = {
        _text(r["문서"]): HeadDoc(
            name=_text(r["문서"]),
            path=doc_dir / _text(r["파일"]),
            owner=_text(r["소유 팀"]),
            private=_text(r["공개 범위"]) == "팀 내부",
            version=_text(r["HEAD 버전"]),
        )
        for r in _sheet(doc_dir / "문서이력.xlsx", "HEAD 현황")
    }
    return teams, heads


def load_scenarios(project: str, teams: list[TeamInfo], heads: dict[str, HeadDoc]) -> list[Scenario]:
    """기존(라벨 엑셀) + 보강·대조셋(보완 엑셀) 변경과 정답. 데이터가 서로 맞지 않으면 DataError.

    실제 변경(CHG-)은 load_real_changes, 새 문서(v1)는 load_new_documents가 읽는다.
    """
    label_book = SCENARIO_DIR / PROJECTS[project][1]
    headers = _base_headers(label_book) + _supplement_headers(project) + _contrast_headers(project)
    ids = {h["id"] for h in headers}
    # 보완 엑셀은 A·B가 한 시트에 있어 다른 프로젝트 행은 건너뛴다. 어느 시나리오 시트에도 없는 ID는 오류다
    supplement_ids = {_text(r["ID"]) for name in ("보강 시나리오", "대조셋 시나리오") for r in _sheet(SUPPLEMENT, name)}
    gold_rows = (
        _gold_rows(label_book, "변경 상세(diff)", "시나리오 ID", ids, known=ids)
        | _gold_rows(SUPPLEMENT, "보강 diff", "ID", ids, known=supplement_ids)
        | _gold_rows(SUPPLEMENT, "대조셋 diff", "ID", ids, known=supplement_ids)
    )
    labels = (
        _labels(label_book, "영향 라벨", "시나리오 ID", "판정", ids, known=ids)
        | _labels(SUPPLEMENT, "보강 영향 라벨", "ID", "영향", ids, known=supplement_ids)
        | _labels(SUPPLEMENT, "대조셋 영향 라벨", "ID", "영향", ids, known=supplement_ids)
    )
    groups = _group_map()
    scenarios = [
        Scenario(
            id=h["id"], set=h["set"], document=h["document"], owner_team=h["owner"], kind=h["kind"],
            base_version=h["base_version"], file=h["file"],
            group=groups.get(h["id"], h["id"]),
            gold_rows=tuple(gold_rows.get(h["id"], ())),
            labels=labels.get(h["id"], {}),
        )
        for h in headers
    ]
    problems = _check(scenarios, headers, teams, heads, groups)
    if problems:
        raise DataError(f"[{project}] 데이터 {len(problems)}건이 맞지 않습니다:\n  " + "\n  ".join(problems))
    return scenarios


# 묶음마다 시트·열 이름이 조금씩 달라, 시나리오 머리 정보를 같은 모양의 dict로 맞춘다.
# expected_affected('영향 있음 팀 수')·group_column·head_file은 _check가 다른 시트와 맞춰 보는 데만 쓴다.

def _base_headers(label_book: Path) -> list[dict]:
    return [
        {
            "id": _text(r["시나리오 ID"]), "set": BASE, "document": _text(r["문서"]), "owner": _text(r["소유 팀"]),
            "kind": _text(r["유형"]), "base_version": _text(r["기준 버전"]),
            "file": SCENARIO_DIR / _text(r["제출본 파일"]),
            "expected_affected": r.get("영향 있음 팀 수"),
        }
        for r in _sheet(label_book, "시나리오")
        if r.get("시나리오 ID")
    ]


def _supplement_headers(project: str) -> list[dict]:
    return [
        {
            "id": _text(r["ID"]), "set": SUPPLEMENTED, "document": _text(r["문서"]), "owner": _text(r["소유 팀"]),
            "kind": _text(r["유형"]), "base_version": _text(r["기준 버전"]),
            "file": SCENARIO_DIR / _text(r["제출본 파일(3_변경시나리오/)"]),
            "expected_affected": r.get("영향 있음 팀 수"),
            "group_column": _text(r.get("그룹 ID(빈칸=혼자)")),
            "head_file": DOC_DIR / _text(r["HEAD 파일(1_문서세트/)"]),
        }
        for r in _sheet(SUPPLEMENT, "보강 시나리오")
        if r.get("ID") and r["프로젝트"] == project
    ]


def _contrast_headers(project: str) -> list[dict]:
    return [
        {
            "id": _text(r["ID"]), "set": CONTRAST, "document": _text(r["문서"]), "owner": _text(r["소유 팀"]),
            "kind": "", "base_version": _text(r["기준 버전"]), "file": None,
            "expected_affected": r.get("영향 있음 팀 수"),
            "group_column": _text(r.get("그룹 ID")),
        }
        for r in _sheet(SUPPLEMENT, "대조셋 시나리오")
        if r.get("ID") and r["프로젝트"] == project
    ]


def _rows_of(book: Path, sheet: str, id_column: str, ids: set[str], known: set[str]) -> Iterator[tuple[str, dict]]:
    """(시나리오 ID, 행) 중 이 프로젝트(ids) 것만. known(시나리오 시트에 있는 ID)에도 없는 ID면 DataError."""
    for r in _sheet(book, sheet):
        sid = _text(r.get(id_column))
        if sid not in known:
            raise DataError(f"{book.name} '{sheet}': 시나리오 시트에 없는 ID '{sid}'")
        if sid in ids:
            yield sid, r


def _gold_rows(book: Path, sheet: str, id_column: str, ids: set[str], *, known: set[str]) -> dict[str, list[dict]]:
    """시나리오 ID → 정답 diff 행 (build_judge_input이 읽는 열 이름 그대로)."""
    rows: dict[str, list[dict]] = defaultdict(list)
    for sid, r in _rows_of(book, sheet, id_column, ids, known):
        rows[sid].append({k: r.get(k) for k in ("구분", "위치", "항목", "이전 값", "이후 값")})
    return dict(rows)


def _labels(
    book: Path, sheet: str, id_column: str, verdict_column: str, ids: set[str], *, known: set[str],
) -> dict[str, dict[str, Label]]:
    """시나리오 ID → {팀 이름 → 정답}. 판정 칸이 '영향 있음'·'영향 없음'이 아니거나 같은 쌍이 두 번 나오면 DataError."""
    labels: dict[str, dict[str, Label]] = defaultdict(dict)
    for sid, r in _rows_of(book, sheet, id_column, ids, known):
        team, verdict = _text(r.get("팀")), _text(r.get(verdict_column))
        where = f"{book.name} '{sheet}' {sid}·{team}"
        if verdict not in (AFFECTED, NOT_AFFECTED):
            raise DataError(f"{where}: 판정 칸 값 '{verdict}'을(를) 알 수 없습니다")
        if team in labels[sid]:
            raise DataError(f"{where}: 같은 쌍의 라벨이 두 번 있습니다")
        labels[sid][team] = Label(affected=verdict == AFFECTED, boundary=_text(r.get("경계")) == "Y")
    return dict(labels)


def _group_map() -> dict[str, str]:
    """변경 ID → 그룹 ID ('그룹 ID' 시트의 '묶인 변경'은 쉼표로 이은 ID 목록). 한 변경이 두 그룹에 있으면 DataError."""
    groups: dict[str, str] = {}
    for r in _sheet(SUPPLEMENT, "그룹 ID"):
        group = _text(r["그룹 ID"])
        for member in (m.strip() for m in _text(r["묶인 변경"]).split(",")):
            if member and groups.setdefault(member, group) != group:
                raise DataError(f"그룹 ID: {member}가 {groups[member]}와 {group}에 모두 있습니다")
    return groups


def _check(
    scenarios: list[Scenario], headers: list[dict], teams: list[TeamInfo],
    heads: dict[str, HeadDoc], groups: dict[str, str],
) -> list[str]:
    """시트끼리 맞는지 본다. 틀린 곳을 모두 모아 돌려준다 (하나씩 고치고 다시 돌리지 않게)."""
    team_names = {t.name for t in teams}
    problems: list[str] = []
    seen: set[str] = set()
    for s, h in zip(scenarios, headers, strict=True):
        issues = _scenario_issues(s, h, team_names, heads, groups)
        if s.id in seen:
            issues.append("ID가 두 번 나옵니다")
        seen.add(s.id)
        problems += [f"{s.id}: {issue}" for issue in issues]
    return problems


def _scenario_issues(
    s: Scenario, h: dict, team_names: set[str], heads: dict[str, HeadDoc], groups: dict[str, str],
) -> list[str]:
    issues: list[str] = []
    head = heads.get(s.document)
    if head is None:
        issues.append(f"문서 '{s.document}'가 HEAD 현황에 없습니다")
    else:
        if s.owner_team != head.owner:
            issues.append(f"소유 팀 '{s.owner_team}'이 HEAD 현황('{head.owner}')과 다릅니다")
        # 시나리오는 지금 HEAD 위의 가상 제출이다. 버전이 다르면 diff·팀 문서 시점이 어긋난다 (0단계 5번)
        if s.base_version != head.version:
            issues.append(f"기준 버전 {s.base_version}이 HEAD 버전 {head.version}과 다릅니다")
        if "head_file" in h and h["head_file"].resolve() != head.path.resolve():
            issues.append(f"보강 시트의 HEAD 파일이 HEAD 현황 파일({head.path.name})과 다릅니다")
    if s.file is not None and not s.file.is_file():
        issues.append(f"제출본 파일이 없습니다: {s.file}")

    if not s.gold_rows:
        issues.append("정답 diff 행이 없습니다")
    if not s.labels:
        issues.append("영향 라벨이 없습니다")
    if unknown := sorted(set(s.labels) - team_names):
        issues.append(f"인원풀에 없는 팀 이름: {unknown}")
    if s.owner_team in s.labels:
        issues.append("소유 팀에 라벨이 있습니다 (소유 팀은 판정하지 않는다)")
    expected = h.get("expected_affected")
    actual = sum(label.affected for label in s.labels.values())
    if expected is not None and int(expected) != actual:
        issues.append(f"'영향 있음 팀 수'는 {expected}인데 라벨은 {actual}개입니다")

    group_column = h.get("group_column")
    if group_column is not None and group_column != groups.get(s.id, ""):
        issues.append(f"시트의 그룹 ID '{group_column}'이 그룹 ID 대응표('{groups.get(s.id, '')}')와 다릅니다")
    return issues


# ───────────── 실제 변경 (시점 맞추기, 0단계 5번) ─────────────

def load_real_changes(
    project: str, teams: list[TeamInfo], heads: dict[str, HeadDoc], parsed: Parsed,
) -> list[Scenario]:
    """문서이력 '변경 요청'(요청일·버전·파일) + 변경이력_정답(정답 diff·영향 팀 라벨). 맞지 않으면 DataError.

    변경마다 요청일 시점의 문서(docs)를 붙인다. 현재 HEAD를 쓰면 그 변경 뒤에 다른 팀이 고친 내용이 보여 답이 샌다.
    """
    doc_dir = DOC_DIR / PROJECTS[project][0]
    requests = [r for r in _sheet(doc_dir / "문서이력.xlsx", "변경 요청") if r.get("변경 ID")]
    answer = doc_dir / "변경이력_정답.xlsx"
    ids = {_text(r["변경 ID"]) for r in requests}
    gold_rows = _gold_rows(answer, "변경 상세(diff)", "변경 ID", ids, known=ids)
    history = _version_history(doc_dir, requests, heads, parsed)
    groups = _group_map()
    team_names = {t.name for t in teams}

    changes, problems = [], []
    label_rows: dict[str, list[dict]] = defaultdict(list)
    for cid, r in _rows_of(answer, "영향 팀 라벨", "변경 ID", ids, ids):
        label_rows[cid].append(r)
    for r in requests:
        cid, name, status = _text(r["변경 ID"]), _text(r["문서"]), _text(r["상태"])
        as_of, head = _text(r["요청일"]), heads.get(name)
        if head is None:
            problems.append(f"{cid}: 문서 '{name}'가 HEAD 현황에 없습니다")
            continue
        docs = _docs_at(history, as_of)
        labels, issues = _real_labels(label_rows[cid], head.owner, status, team_names)
        base = docs.get(name)
        if base is None or base.version != _text(r["기준 버전"]):
            issues.append(f"기준 버전 {_text(r['기준 버전'])}이 요청일({as_of}) 시점 버전"
                          f" {base.version if base else '(문서 없음)'}과 다릅니다")
        file = doc_dir / _text(r["파일"])
        if not file.is_file():
            issues.append(f"제출본 파일이 없습니다: {file}")
        if not gold_rows.get(cid):
            issues.append("정답 diff 행이 없습니다")
        problems += [f"{cid}: {i}" for i in issues]
        changes.append(Scenario(
            id=cid, set=REAL, document=name, owner_team=head.owner, kind=f"실제 변경({status})",
            base_version=_text(r["기준 버전"]), file=file, group=groups.get(cid, cid),
            gold_rows=tuple(gold_rows.get(cid, ())), labels=labels, docs=docs, as_of=as_of,
        ))
    if problems:
        raise DataError(f"[{project}] 실제 변경 데이터 {len(problems)}건이 맞지 않습니다:\n  " + "\n  ".join(problems))
    return changes


def load_new_documents(
    project: str, teams: list[TeamInfo], heads: dict[str, HeadDoc], parsed: Parsed,
) -> list[Scenario]:
    """새 문서(v1)가 처음 올라왔을 때의 판정 (보완 엑셀 '새 문서 v1 라벨', 테스트계획 2장 '새 문서(v1) 판정').

    제출본 = v1 파일. 다른 팀 문서는 그 v1이 올라온 날 '전에' HEAD였던 것만 보여 준다 (같은 날은 못 본 것으로).
    시트의 '올라온 날'·'그때 이미 있던 문서'가 버전 이력으로 계산한 값과 다르면 DataError.
    """
    doc_dir = DOC_DIR / PROJECTS[project][0]
    requests = [r for r in _sheet(doc_dir / "문서이력.xlsx", "변경 요청") if r.get("변경 ID")]
    history = _version_history(doc_dir, requests, heads, parsed)
    team_names = {t.name for t in teams}
    rows: dict[str, list[dict]] = defaultdict(list)
    for r in _sheet(SUPPLEMENT, "새 문서 v1 라벨"):
        if r["프로젝트"] == project:
            rows[_text(r["새 문서"])].append(r)

    changes, problems = [], []
    for name, label_rows in rows.items():
        first, head, cid = label_rows[0], heads.get(name), f"V1-{project}-{name}"
        if head is None:
            problems.append(f"{cid}: 문서 '{name}'가 HEAD 현황에 없습니다")
            continue
        as_of = _text(first["올라온 날"])
        v1_date, v1 = history[name][0]
        docs = _docs_at(history, as_of)
        # 시트 값: "요구사항정의서 v2, WBS_일정표 v1" (문서 이름 + 그때 버전), 없으면 "(없음)"
        listed = {d.strip() for d in _text(first["그때 이미 있던 문서(같은 날 올라온 것 제외)"]).split(",")} - {"", "(없음)"}
        history_docs = {f"{doc_name} {doc.version}" for doc_name, doc in docs.items()}
        issues = []
        if as_of != v1_date:
            issues.append(f"올라온 날 {as_of}이 v1 파일 개정 이력({v1_date})과 다릅니다")
        if listed != history_docs:
            issues.append(f"'그때 이미 있던 문서'가 버전 이력과 다릅니다: 시트에만 {sorted(listed - history_docs)},"
                          f" 이력에만 {sorted(history_docs - listed)}")
        labels: dict[str, Label] = {}
        for r in label_rows:
            team, verdict = _text(r["팀"]), _text(r["영향"])
            if _text(r["소유 팀"]) != head.owner:
                issues.append(f"소유 팀 '{_text(r['소유 팀'])}'이 HEAD 현황('{head.owner}')과 다릅니다")
            if team not in team_names:
                issues.append(f"인원풀에 없는 팀 이름: {team}")
            elif team == head.owner:
                issues.append("소유 팀에 라벨이 있습니다")
            elif verdict not in (AFFECTED, NOT_AFFECTED):
                issues.append(f"{team}: 영향 칸 값 '{verdict}'을(를) 알 수 없습니다")
            elif team in labels:
                issues.append(f"{team}: 같은 쌍의 라벨이 두 번 있습니다")
            else:
                labels[team] = Label(affected=verdict == AFFECTED, boundary=_text(r.get("경계")) == "Y")
        problems += [f"{cid}: {i}" for i in sorted(set(issues))]
        changes.append(Scenario(
            id=cid, set=NEW, document=name, owner_team=head.owner, kind=NEW, base_version="",
            file=v1.path, group=cid, gold_rows=(), labels=labels, docs=docs, as_of=as_of,
        ))
    if problems:
        raise DataError(f"[{project}] 새 문서 데이터 {len(problems)}건이 맞지 않습니다:\n  " + "\n  ".join(problems))
    return changes


def _version_history(
    doc_dir: Path, requests: list[dict], heads: dict[str, HeadDoc], parsed: Parsed,
) -> dict[str, list[tuple[str, HeadDoc]]]:
    """문서 이름 → [(반영일, 그 버전)] 날짜 순. v1은 v1 파일의 개정 이력, v2 이후는 승인된 변경의 처리일.

    마지막 버전이 HEAD 현황과 다르면 DataError (변경 요청 시트와 HEAD 현황이 서로 맞는지 확인).
    """
    history: dict[str, list[tuple[str, HeadDoc]]] = {}
    for name, head in heads.items():
        v1 = doc_dir / "v1" / head.path.name
        history[name] = [(_v1_date(v1, parsed), replace(head, path=v1, version="v1"))]
    for r in requests:
        if _text(r["상태"]) == "승인":
            name = _text(r["문서"])
            version = replace(heads[name], path=doc_dir / _text(r["파일"]), version=_text(r["요청 버전"]))
            history[name].append((_text(r["처리일"]), version))
    problems = []
    for name, versions in history.items():
        versions.sort(key=lambda v: v[0])
        last = versions[-1][1]
        if (last.version, last.path.resolve()) != (heads[name].version, heads[name].path.resolve()):
            problems.append(f"{name}: 승인된 마지막 버전 {last.version}이 HEAD 현황({heads[name].version})과 다릅니다")
    if problems:
        raise DataError("버전 이력이 HEAD 현황과 맞지 않습니다:\n  " + "\n  ".join(problems))
    return history


def _v1_date(path: Path, parsed: Parsed) -> str:
    """v1 파일 개정 이력 표의 'v1' 행 날짜. 하나로 정해지지 않으면 DataError."""
    try:
        refs = paragraph_refs(parsed.stored(path).document)
    except ParseError as exc:
        raise DataError(f"v1 파일을 읽지 못했습니다: {path} ({exc})") from exc
    dates = {c.strip() for r in refs if r.meta for row in (r.table_rows or ())
             if row and row[0].strip() == "v1" for c in row if DATE.fullmatch(c.strip())}
    if len(dates) != 1:
        raise DataError(f"{path.name}: 개정 이력의 v1 날짜가 하나가 아닙니다 {sorted(dates)}")
    return dates.pop()


def _docs_at(history: dict[str, list[tuple[str, HeadDoc]]], as_of: str) -> dict[str, HeadDoc]:
    """as_of(요청일) 시점의 문서: as_of '전에' 반영된 마지막 버전. 같은 날은 순서를 몰라 못 본 것으로 본다. 아직 없던 문서는 뺀다."""
    out = {}
    for name, versions in history.items():
        seen = [v for date, v in versions if date < as_of]
        if seen:
            out[name] = seen[-1]
    return out


# ───────────── C 테스트셋 (data/테스트셋C, C테스트셋_구성가이드 8장) ─────────────
# A·B와 파일 위치·열 이름이 달라 따로 읽는다. A·B 로더는 손대지 않는다.
# C는 v1 등록도 '변경 요청'의 한 줄이다(기준 버전 '-'). 그 행은 새 문서, 나머지는 실제 변경으로 나눈다.
# 시점은 날짜가 아니라 일시(YYYY-MM-DD HH:MM)로 맞춘다: 요청 일시 '전에' 승인된 버전만 보인다 (같은 분은 못 본 것으로).

C_DIRS = {"C": ROOT / "data" / "테스트셋C", "D": ROOT / "data" / "테스트셋D"}   # D = C를 팀 6개·묶음 제출·신규 수정본으로 다시 짠 것 (테스트셋D/README.md)
C_LABEL_FILE = Path("정답") / "영향팀_최종정답.xlsx"   # 라벨링_가이드 4장 D. 라벨 확정 전에는 없다
C_DIFF_COLUMNS = {   # C 정답 diff 열 → build_judge_input이 읽는 열 (A·B 정답 시트와 같은 이름)
    "변경 유형": "구분", "위치 (시트·행·열 / 절·문단 / 슬라이드)": "위치", "항목 ID 또는 항목명": "항목",
    "변경 전": "이전 값", "변경 후": "이후 값",
}
C_VERDICTS = {"있음": True, "영향 있음": True, "없음": False, "영향 없음": False}


def _when(value: object) -> str:
    """엑셀 일시 칸 → 'YYYY-MM-DD HH:MM' (문자열끼리 비교해 시점을 맞추므로 모양을 하나로)."""
    return value.strftime("%Y-%m-%d %H:%M") if isinstance(value, datetime) else _text(value)


def load_c(parsed: Parsed | None = None, project: str = "C") -> Dataset:
    """C 테스트셋: 팀·HEAD·'변경 요청' 200건 → 실제 변경(수정본) + 새 문서(v1). 맞지 않으면 DataError.

    parsed는 A·B와 모양을 맞추려고 받는다 (C는 v1 날짜를 문서이력에서 읽어 파싱이 필요 없다).
    라벨 파일이 아직 없으면 라벨 없이 읽는다 → --dry-run만 된다 (main이 막는다).
    """
    C_DIR = C_DIRS[project]
    roster = _sheet(C_DIR / "프로젝트정보" / "회사_인원풀.xlsx", "프로젝트별 팀 구성")
    teams = [
        TeamInfo(team_id=i, name=_text(r["팀명"]), description=_text(r.get("설명")),
                 keywords=tuple(k.strip() for k in _text(r.get("키워드")).split(",") if k.strip()),
                 judge_excluded=_text(r["팀명"]) in JUDGE_EXCLUDED_TEAMS)
        for i, r in enumerate(roster, start=1)
    ]
    team_by_id = {_text(r["팀 ID"]): _text(r["팀명"]) for r in roster}
    book = C_DIR / "프로젝트정보" / "문서이력.xlsx"
    head_rows = _sheet(book, "HEAD 현황")
    heads = {
        _text(r["문서명"]): HeadDoc(name=_text(r["문서명"]), path=C_DIR / _text(r["최신 HEAD 파일"]),
                                  owner=_text(r["소유 팀"]), private=_text(r["공개 범위"]) == "팀 내부",
                                  version=_text(r["HEAD 버전"]))
        for r in head_rows
    }
    doc_format = {_text(r["문서명"]): _text(r["형식"]) for r in head_rows}
    id_type = {_text(r["문서명"]): _text(r["ID 체계(평가용: ①표준/②자체/③없음)"]) for r in head_rows}
    requests = [r for r in _sheet(book, "변경 요청") if r.get("제출 ID")]
    ids = {_text(r["제출 ID"]) for r in requests}
    problems: list[str] = []

    history: dict[str, list[tuple[str, HeadDoc]]] = defaultdict(list)
    for r in requests:
        name = _text(r["문서"])
        if _text(r["상태"]) == "승인" and name in heads:
            history[name].append((_when(r["승인·반려 일시"]),
                                  replace(heads[name], path=C_DIR / _text(r["파일(상대 경로)"]), version=_text(r["제출 버전"]))))
    for name, head in heads.items():
        versions = sorted(history.get(name, []), key=lambda v: v[0])
        history[name] = versions
        if not versions or (versions[-1][1].version, versions[-1][1].path.resolve()) != (head.version, head.path.resolve()):
            problems.append(f"{name}: 승인된 마지막 버전이 HEAD 현황({head.version})과 다릅니다")

    gold: dict[str, list[dict]] = defaultdict(list)
    for r in _sheet(C_DIR / "정답" / "변경상세_정답.xlsx", "변경 상세(diff)"):
        sid = _text(r.get("제출 ID"))
        if sid not in ids:
            problems.append(f"변경상세_정답: 문서이력에 없는 제출 ID '{sid}'")
        gold[sid].append({new: r.get(old) for old, new in C_DIFF_COLUMNS.items()})
    labels, label_problems = _c_labels(ids, team_by_id, C_DIR / C_LABEL_FILE)
    problems += label_problems

    changes = []
    for r in requests:
        sid, name, status = _text(r["제출 ID"]), _text(r["문서"]), _text(r["상태"])
        as_of, base, head = _when(r["요청일시"]), _text(r["기준 버전"]), heads.get(name)
        if head is None:
            problems.append(f"{sid}: 문서 '{name}'가 HEAD 현황에 없습니다")
            continue
        docs = _docs_at(history, as_of)
        new = base == "-"
        issues = []
        seen = docs.get(name)
        if new and seen is not None:
            issues.append(f"새 문서인데 요청 일시({as_of})에 이미 {seen.version}이 있습니다")
        if not new and (seen is None or seen.version != base):
            issues.append(f"기준 버전 {base}이 요청 일시({as_of}) 시점 버전 {seen.version if seen else '(문서 없음)'}과 다릅니다")
        file = C_DIR / _text(r["파일(상대 경로)"])
        if not file.is_file():
            issues.append(f"제출본 파일이 없습니다: {file}")
        if new == bool(gold.get(sid)):
            issues.append("새 문서인데 정답 diff 행이 있습니다" if new else "정답 diff 행이 없습니다")
        if head.owner in labels.get(sid, {}):
            issues.append("소유 팀에 라벨이 있습니다 (소유 팀은 판정하지 않는다)")
        problems += [f"{sid}: {i}" for i in issues]
        changes.append(Scenario(
            id=sid, set=NEW if new else REAL, document=name, owner_team=head.owner,
            kind=NEW if new else f"실제 변경({status})", base_version="" if new else base, file=file,
            group=_text(r.get("그룹 ID(평가용)")) or sid, gold_rows=tuple(gold.get(sid, ())),
            labels=labels.get(sid, {}), docs=docs, as_of=as_of,
            tags={"trigger": _text(r.get("변경 계기")), "format": doc_format[name], "id_type": id_type[name]},
            team_tags=_team_id_types(docs, name, id_type, [t.name for t in teams]),
        ))
    if problems:
        raise DataError(f"[{project}] 데이터 {len(problems)}건이 맞지 않습니다:\n  " + "\n  ".join(problems))
    return Dataset(project, teams, heads, changes)


def _team_id_types(docs: dict[str, HeadDoc], changed: str, id_type: dict[str, str], teams: list[str]) -> dict[str, str]:
    """팀 → 그 시점에 판정기가 볼 수 있는 팀 문서(바뀐 문서·'팀 내부' 제외)의 ID 유형.

    한 팀이 여러 문서를 가지므로 가장 표준에 가까운 유형 하나로 센다(① > ② > ③): ID 하나라도 있으면 참조 경로가 생길 수 있다.
    볼 문서가 없으면 '문서 없음'.
    """
    owned: dict[str, list[str]] = defaultdict(list)
    for name, doc in docs.items():
        if name != changed and not doc.private:
            owned[doc.owner].append(id_type[name])
    return {team: min(owned[team]) if owned[team] else "문서 없음" for team in teams}


def _c_labels(ids: set[str], team_by_id: dict[str, str], C_LABELS: Path) -> tuple[dict[str, dict[str, Label]], list[str]]:
    """최종정답 '영향 팀 라벨' → {제출 ID → {팀 이름 → 정답}}. 팀은 '대상 팀 ID'로 맞춘다 (이름은 바뀔 수 있다)."""
    labels: dict[str, dict[str, Label]] = defaultdict(dict)
    problems: list[str] = []
    if not C_LABELS.is_file():
        print(f"  ! 라벨 파일이 아직 없습니다 ({C_LABELS.relative_to(ROOT)}): 라벨 없이 읽습니다", file=sys.stderr)
        return {}, []
    for r in _sheet(C_LABELS, "영향 팀 라벨"):
        sid, tid, verdict = _text(r.get("제출 ID")), _text(r.get("대상 팀 ID")), _text(r.get("영향(있음/없음)"))
        where = f"영향팀_최종정답 {sid}·{tid}"
        team = team_by_id.get(tid)
        if sid not in ids:
            problems.append(f"{where}: 문서이력에 없는 제출 ID")
        elif team is None:
            problems.append(f"{where}: 인원풀에 없는 팀 ID")
        elif verdict not in C_VERDICTS:
            problems.append(f"{where}: 영향 칸 값 '{verdict}'을(를) 알 수 없습니다")
        elif team in labels[sid]:
            problems.append(f"{where}: 같은 쌍의 라벨이 두 번 있습니다")
        else:
            labels[sid][team] = Label(affected=C_VERDICTS[verdict], boundary=_text(r.get("경계(Y/N)")) == "Y")
    return dict(labels), problems


def _real_labels(
    rows: list[dict], owner: str, status: str, team_names: set[str],
) -> tuple[dict[str, Label], list[str]]:
    """실제 변경 라벨 행 → {팀 → 정답}. 소유 팀 행은 뺀다. 경계 열이 없어 근거가 '경계'로 시작하면 경계 사례로 본다."""
    labels: dict[str, Label] = {}
    issues: list[str] = []
    for r in rows:
        team, verdict = _text(r.get("팀")), _text(r.get("판정"))
        if _text(r.get("상태")) != status:
            issues.append(f"{team}: 라벨 상태 '{_text(r.get('상태'))}'가 변경 요청 상태 '{status}'와 다릅니다")
        if team not in team_names:
            issues.append(f"인원풀에 없는 팀 이름: {team}")
        if verdict in OWNER_VERDICTS:
            if team != owner:
                issues.append(f"'{team}'이 소유 팀 행인데 HEAD 현황 소유 팀은 '{owner}'입니다")
            continue
        if verdict not in (AFFECTED, NOT_AFFECTED):
            issues.append(f"{team}: 판정 칸 값 '{verdict}'을(를) 알 수 없습니다")
        elif team in labels:
            issues.append(f"{team}: 같은 쌍의 라벨이 두 번 있습니다")
        else:
            labels[team] = Label(affected=verdict == AFFECTED, boundary=_text(r.get("근거")).startswith("경계"))
    if not labels:
        issues.append("영향 라벨이 없습니다")
    return labels, issues


# ───────────── 파싱 (승인 원본은 파일 캐시, 실행 안에서는 메모리) ─────────────

class Parsed:
    def __init__(self, cache_dir: Path | None = PARSE_CACHE) -> None:
        self.mask_key = settings.PII_MASK_KEY or "eval-only-mask-key"
        self.cache_dir = cache_dir   # None이면 파일 캐시를 쓰지 않는다
        self._stored: dict[Path, PreparedDocument] = {}
        self._material: dict[Path, tuple[str, tuple]] = {}
        self._entities: dict[Path, tuple] = {}
        self._submitted: dict[Path, PreparedDocument] = {}
        self._analysis: dict[tuple[Path, Path], AnalysisResult] = {}

    def team_material(self, path: Path) -> tuple[str, tuple]:
        """팀 문서의 (outline, 엔티티). 변경마다 같은 파일을 다시 뽑지 않게 파일당 한 번만 만든다."""
        if path not in self._material:
            doc = self.stored(path).document
            self._material[path] = (outline(doc), tuple(entity_refs(doc)))
        return self._material[path]

    def entities(self, path: Path) -> tuple:
        """문서의 엔티티(정의·참조 구분 포함). 참조 관계(재료 5)를 만들 때 쓴다. 파일당 한 번만 뽑는다."""
        if path not in self._entities:
            self._entities[path] = tuple(extract_entities(self.stored(path).document))
        return self._entities[path]

    def stored(self, path: Path) -> PreparedDocument:
        """승인 원본(HEAD·이전 버전) 파싱 → 마스킹. 파일이 같고 코드·마스킹 키가 같으면 캐시를 쓴다 (테스트계획 0단계 6번)."""
        if path not in self._stored:
            self._stored[path] = self._cached(path)
        return self._stored[path]

    def _cached(self, path: Path) -> PreparedDocument:
        def parse() -> PreparedDocument:
            return prepare_stored(path, label=path.name, kordoc_cli=settings.KORDOC_CLI, mask_key=self.mask_key)

        if self.cache_dir is None:
            return parse()
        # 운영(app/worker/parsed_cache.py)과 같은 키: 파일 내용 해시 + 서명(파서 버전·pipeline 코드 해시·마스킹 키 식별자)
        signature = cache_signature(path, kordoc_cli=settings.KORDOC_CLI, mask_key=self.mask_key)
        key = self.cache_dir / file_sha256(path) / f"{signature_id(signature)}.json"
        if key.is_file():
            try:
                return PreparedDocument.loads(key.read_text(encoding="utf-8"))
            except (ValueError, KeyError, TypeError, AttributeError):
                print(f"  ! 파싱 캐시 형식이 맞지 않아 다시 만듭니다: {key}", file=sys.stderr)
        prepared = parse()
        key.parent.mkdir(parents=True, exist_ok=True)
        tmp = key.with_suffix(".tmp")
        tmp.write_text(prepared.dumps(), encoding="utf-8")
        tmp.replace(key)   # 쓰다 멈춰도 깨진 캐시가 남지 않게
        return prepared

    def submitted(self, path: Path) -> PreparedDocument:
        """제출본(승인 전) 파싱 → 마스킹 → 인젝션 검사. 실행 안에서만 기억한다 (diff와 참조 경로가 같이 쓴다)."""
        if path not in self._submitted:
            self._submitted[path] = prepare(path, kordoc_cli=settings.KORDOC_CLI, mask_key=self.mask_key)
        return self._submitted[path]

    def analysis(self, scenario: Scenario, head_path: Path) -> AnalysisResult:
        """제출본 vs 기준 버전 분석 (diff 행 + 경미 판단). 행과 경미 판단이 같이 쓰므로 한 번만 만든다."""
        key = (scenario.file, head_path)
        if key not in self._analysis:
            new = self.submitted(scenario.file)
            self._analysis[key] = analyze(prepared=new, head_document=self.stored(head_path).document,
                                          mask_key=self.mask_key)
        return self._analysis[key]

    def rows(self, scenario: Scenario, head_path: Path) -> list[dict]:
        return self.analysis(scenario, head_path).rows


def team_objects(
    data: Dataset, parsed: Parsed, changed_document: str, shown: dict[str, HeadDoc] | None = None,
) -> dict[int, Team]:
    """팀 양식(Team·TeamDocument)을 채운다. 팀 문서는 마스킹을 거친 파일에서 outline·엔티티를 뽑는다.

    shown: 보여 줄 문서 (문서 이름 → 그때의 버전). None이면 지금 HEAD (시나리오). 실제 변경은 요청일 시점 (0단계 5번)
    """
    docs: dict[str, list[TeamDocument]] = defaultdict(list)
    for name, head in (data.heads if shown is None else shown).items():
        if name == changed_document:
            continue  # 운영도 바뀌는 문서 자신은 뺀다 (documents/service._impact_input)
        try:
            doc_outline, entities = parsed.team_material(head.path)
        except ParseError as exc:
            print(f"  ! 팀 문서를 읽지 못해 뺍니다: {name} ({exc})", file=sys.stderr)
            continue
        docs[head.owner].append(TeamDocument(name, doc_outline, entities, head.private))
    return {
        t.team_id: Team(t.team_id, t.name, t.description, t.keywords, tuple(docs[t.name]), t.judge_excluded)
        for t in data.teams
    }


# ───────────── 판정 1건 ─────────────

def build_problem(
    data: Dataset, parsed: Parsed, scenario: Scenario, *, gold_diff: bool,
    signals: tuple[str, ...] = (), embeddings: EmbeddingCache | None = None,
    min_similarity: float = MIN_SIMILARITY, hub_min_references: int | None = None,
    materials: Materials = OFF, past: list[PastRecord] | None = None, past_log: list[dict] | None = None,
) -> tuple[dict, dict[int, Team], Plan]:
    """(문제지 전체, 팀, 조각 계획). 문제지 전체는 규칙 기준선·대상 검증·신호 확인에, 조각 계획은 LLM 판정에 쓴다.

    materials: 5단계 새 재료 중 켠 것 (기본값: 모두 꺼짐 = v_base 문제지).
    """
    shown = scenario.docs or data.heads
    if scenario.set == NEW:
        # 새 문서: 비교할 HEAD가 없어 문서 전체가 '추가' 행이다 (gold_diff여도 같다). 운영과 같은 함수.
        # 상한을 넘으면 나눠서 판정한다 (judge/split.py)
        rows = new_document_rows(parsed.submitted(scenario.file).document)
    elif gold_diff:
        rows = list(scenario.gold_rows)
    elif scenario.file is None:
        raise ValueError(f"{scenario.id}: 제출본 파일이 없어 파이프라인 diff를 만들 수 없습니다 (--gold-diff로 돌린다)")
    else:
        rows = parsed.rows(scenario, shown[scenario.document].path)   # 실제 변경은 기준 버전 파일과 비교한다
    if materials.context and scenario.set != NEW:   # 4-3: 엑셀·파이프라인 diff 같은 규칙. 새 문서는 빼고 (materials.attach_context)
        rows = attach_context(rows, changed_documents(parsed, scenario, shown))
    teams = team_objects(data, parsed, scenario.document, scenario.docs)
    owner = next((t for t in teams.values() if t.name == scenario.owner_team), None)
    build = partial(
        build_judge_input,
        document_name=scenario.document, owner_team=owner, teams=list(teams.values()),
        signals=team_signals(parsed, scenario, shown, teams, rows, signals, embeddings, min_similarity,
                             hub_min_references, materials, data, past, past_log),
        document_team_private=data.heads[scenario.document].private,
        materials=materials,
    )
    return build(rows=rows), teams, plan_chunks(rows, lambda part: build(rows=part))


def team_signals(
    parsed: Parsed, scenario: Scenario, shown: dict[str, HeadDoc], teams: dict[int, Team],
    rows: list[dict], signals: tuple[str, ...], embeddings: EmbeddingCache | None,
    min_similarity: float = MIN_SIMILARITY, hub_min_references: int | None = None,
    materials: Materials = OFF, data: Dataset | None = None,
    past: list[PastRecord] | None = None, past_log: list[dict] | None = None,
) -> dict[int, TeamSignals]:
    """--signals로 고른 재료 5·6과 5단계 새 재료(materials)를 팀별로 만든다. 고르지 않은 재료는 빈 값."""
    fields: dict[int, dict] = defaultdict(dict)   # 팀 ID → TeamSignals 필드 값

    def put(name: str, by_team: dict[int, object]) -> None:
        for team_id, value in by_team.items():
            fields[team_id][name] = value

    private = [name for name, doc in shown.items() if doc.private]
    team_names = {tid: [doc.name for doc in team.documents] for tid, team in teams.items()}
    if REFERENCE in signals or materials.hierarchy:
        entities = {}
        for name, doc in shown.items():   # 바뀐 문서도 넣는다: 경로의 출발점이다
            try:
                entities[name] = parsed.entities(doc.path)
            except ParseError:
                continue   # team_objects가 이미 경고를 출력했다
        # 바뀐 문서는 기준 버전 + 제출본의 엔티티를 합친다 (판정은 승인 전에 '이번 변경으로' 영향받는 팀을 찾는 일)
        #   제출본에서 새로 생긴 ID → 이번 변경으로 새로 생기는 연결
        #   제출본에서 지운 ID    → 기준 버전 쪽에 남아 있어 '끊기는 연결'의 팀도 잡힌다 (제출본만 쓰면 놓친다)
        entities[scenario.document] = (*entities.get(scenario.document, ()), *submitted_entities(parsed, scenario))
        if REFERENCE in signals:
            put("reference_path", reference_signals(entities, scenario.document, team_names, private, hub_min_references))
        if materials.hierarchy:   # 4-7: 같은 엔티티로 반대 방향(바뀐 문서가 참조하는 팀 문서)
            put("changed_document_follows", followed_signals(entities, scenario.document, team_names, private))
    if RELATED in signals:
        # team_objects가 바뀐 문서와 읽지 못한 문서를 이미 뺐다. '팀 내부' 문서는 운영처럼 검색에서부터 뺀다
        team_docs = {
            tid: [
                embeddings.document(doc.name, shown[doc.name].path) for doc in team.documents if not doc.team_private
            ]
            for tid, team in teams.items()
        }
        put("related_paragraphs", related_signals(rows, team_docs, embeddings, min_similarity, keyword=materials.keyword))
    # 5단계 새 재료가 읽는 팀 문서: 마스킹된 HEAD, '팀 내부' 문서는 뺀다 (inputs.py 규칙 3)
    public = {
        tid: [(doc.name, parsed.stored(shown[doc.name].path).document) for doc in team.documents if not doc.team_private]
        for tid, team in teams.items()
    } if materials.schedule or materials.assignment or materials.shared_fields else {}
    if materials.schedule:   # 바뀐 문서는 기준 버전만 본다 (운영 judge_materials와 같다). 새 문서는 기준 버전이 없다
        head = (scenario.document, parsed.stored(shown[scenario.document].path).document) \
            if scenario.set != NEW and scenario.document in shown else None
        put("schedule_paragraphs", schedule_paragraphs(rows, public, head, {tid: team.name for tid, team in teams.items()}))
    if materials.assignment:
        documents = [item for items in public.values() for item in items]
        documents += [(scenario.document, doc) for doc in changed_documents(parsed, scenario, shown)]
        put("assigned_items", assigned_items(rows, documents, {tid: team.name for tid, team in teams.items()}))
    if materials.shared_fields:   # 수정 2: 운영 judge_materials와 같은 함수
        put("shared_fields", shared_fields(rows, public))
    if materials.alert_history and data is not None:
        put("alert_history", alert_history(rows, earlier_changes(data, scenario, teams)))
    if past is not None:   # 재료 7 (--past-from): 이 변경보다 앞선 기록만 들어온다
        put("past_decisions", past_signals(rows, teams, past, embeddings, past_log,
                                           scenario.document if materials.past_outcomes else None))
    return {team_id: TeamSignals(**values) for team_id, values in fields.items()}


def changed_documents(parsed: Parsed, scenario: Scenario, shown: dict[str, HeadDoc]) -> list:
    """바뀐 문서의 마스킹된 파싱 결과: 기준 버전(있으면), 그다음 제출본(있으면). 4-3 앞뒤 문맥·4-5 담당 팀이 쓴다."""
    documents = []
    if scenario.document in shown and scenario.set != NEW:
        documents.append(parsed.stored(shown[scenario.document].path).document)
    if scenario.file is not None:
        try:
            documents.append(parsed.submitted(scenario.file).document)
        except (ParseError, InjectionBlocked) as exc:
            print(f"  ! {scenario.id} 제출본을 읽지 못해 새 재료는 기준 버전만 봅니다: {exc}", file=sys.stderr)
    return documents


def earlier_changes(data: Dataset, scenario: Scenario, teams: dict[int, Team]) -> list:
    """4-6 알림 이력: 이 실제 변경의 요청일 '전'에 요청된 실제 변경과 그 라벨(사람이 확정한 최종 알림).

    같은 날 것은 순서를 몰라 못 본 것으로 본다 (답이 새지 않게). 시나리오는 서로 독립이라 이력이 없다.
    """
    if scenario.set != REAL or not scenario.as_of:
        return []
    now = date.fromisoformat(scenario.as_of[:10])
    team_ids = {team.name: tid for tid, team in teams.items()}
    history = []
    for other in data.scenarios:
        if other.set != REAL or not other.as_of:
            continue
        # C: 반려·승인대기 제출은 알림을 낸 것으로 치지 않는다 (구성가이드 6-2). A·B는 4·5단계 결과 재현을 위해 그대로 둔다
        if data.project in C_DIRS and other.kind != "실제 변경(승인)":
            continue
        then = date.fromisoformat(other.as_of[:10])
        if then >= now:
            continue
        alerted = {team_ids[name]: label.affected for name, label in other.labels.items() if name in team_ids}
        history.append(past_change(other.document, other.gold_rows, (now - then).days, alerted, team_ids.get(other.owner_team)))
    return history


# ───────────── 재료 7 과거 기록 (테스트계획 14장 'A·B 확인 실험') ─────────────

PAST_CHANGE_CHARS = 200   # 운영 documents/submission_service.CHANGE_TEXT_CHARS와 같다


@dataclass(frozen=True)
class PastRecord:
    """기록 없이 돌린 판정에서 다수결이 라벨과 달랐던 쌍 = 사람이 고친 기록. days_ago는 쓸 때 다시 센다."""
    scenario: str
    team: str
    decision: PastDecision


def load_past_records(
    run_dirs: list[Path], data: Dataset, excluded: set[str], all_outcomes: bool = False,
) -> dict[str, list[PastRecord]]:
    """변경 ID → 그 변경에서 생긴 기록. 놓침 → '추가', 과잉 → '제외'.
    all_outcomes(수정 3): 맞힌 쌍도 '있음-AI맞음'·'없음-AI맞음'으로 남기고, 바뀐 행의 ID를 같이 남긴다 (운영 submission_service와 같다).

    변경 문장은 운영과 같다: 판정이 근거로 든 첫 행, 근거가 없으면('추가'는 AI가 '없음'이라 비어 있다) 첫 변경 행 (200자).
    """
    by_id = {s.id: s for s in data.scenarios}
    team_names = {t.team_id: t.name for t in data.teams}
    votes: dict[tuple[str, str], list[bool]] = defaultdict(list)
    labels: dict[tuple[str, str], bool] = {}
    cited: dict[tuple[str, str], list[int]] = {}
    for run in run_dirs:
        for line in (run / "pairs.jsonl").read_text(encoding="utf-8").splitlines():
            pair = json.loads(line)
            key = (pair["scenario"], pair["team"])
            votes[key].append(pair["pred"])
            labels[key] = pair["label"]
        for line in (run / "calls.jsonl").read_text(encoding="utf-8").splitlines():
            call = json.loads(line)
            for output in call.get("raw_outputs") or []:
                for team in output.get("teams", []):
                    key = (call["scenario"], team_names.get(team["team_id"], ""))
                    if team.get("affected") and (nos := (team.get("evidence") or {}).get("change_nos")):
                        cited.setdefault(key, nos)
    records: dict[str, list[PastRecord]] = defaultdict(list)
    for (scenario_id, team), preds in sorted(votes.items()):
        majority = sum(preds) * 2 > len(preds)
        scenario = by_id.get(scenario_id)
        if scenario is None or team in excluded or (majority == labels[(scenario_id, team)] and not all_outcomes):
            continue
        rows = [row for row in scenario.gold_rows if not row.get("노이즈")]
        numbers = [no for no in cited.get((scenario_id, team), []) if 1 <= no <= len(rows)] if majority else []
        source = rows[numbers[0] - 1] if numbers else (rows[0] if rows else None)
        if source is None:
            continue
        change = format_change_text(*(str(source.get(k) or "") for k in ("위치", "항목", "이전 값", "이후 값")))
        action = past_action(majority, labels[(scenario_id, team)])
        records[scenario_id].append(PastRecord(scenario_id, team, PastDecision(
            scenario.document, change.strip()[:PAST_CHANGE_CHARS], action, "승인권자", 0,
            tuple(sorted(change_ids(rows)))[:PAST_IDS] if all_outcomes else ())))
    return records


def earlier_records(data: Dataset, scenario: Scenario, records: dict[str, list[PastRecord]]) -> list[PastRecord]:
    """이 변경보다 앞선 변경의 기록 (days_ago를 채워서).

    실제 변경: 요청일이 앞선 실제 변경만 (같은 날은 순서를 몰라 못 본 것으로, 4-6 알림 이력과 같은 규칙).
    시나리오(기존·보강): 번호 순서로 앞선 시나리오만, 한 칸 = 1일. 번호 순서는 실제 시간이 아니다 (14장).
    """
    if scenario.set == REAL:
        if not scenario.as_of:
            return []
        now = date.fromisoformat(scenario.as_of[:10])
        earlier = [(other, (now - date.fromisoformat(other.as_of[:10])).days) for other in data.scenarios
                   if other.set == REAL and other.as_of and date.fromisoformat(other.as_of[:10]) < now]
    elif scenario.set in (BASE, SUPPLEMENTED):
        stream = [s for s in data.scenarios if s.set in (BASE, SUPPLEMENTED)]
        here = next(i for i, s in enumerate(stream) if s.id == scenario.id)
        earlier = [(other, here - i) for i, other in enumerate(stream[:here])]
    else:
        return []
    return [replace(record, decision=replace(record.decision, days_ago=days))
            for other, days in earlier for record in records.get(other.id, [])]


def past_signals(
    rows: list[dict], teams: dict[int, Team], earlier: list[PastRecord], embeddings: EmbeddingCache,
    log: list[dict] | None = None, outcomes_document: str | None = None,
) -> dict[int, tuple[PastDecision, ...]]:
    """팀 ID → 고른 기록. 운영 worker/past_decisions와 같은 고르기: 팀마다 그 팀 기록 안에서
    유사도(이번 바뀐 행들과 기록 문장의 코사인 중 최댓값) × 0.5^(경과일/30), 상위 5개.
    outcomes_document: 수정 3을 켰을 때 바뀐 문서 이름 (같은 문서·같은 ID 기록 우선 + 유사도 문턱, 운영과 같다)."""
    queries = change_queries(rows)
    if not earlier or not queries:
        return {}
    current = np.stack([embeddings.embed_query(query) for query in queries])
    vectors: dict[str, np.ndarray] = {}
    by_team: dict[int, list[tuple[PastDecision, float]]] = defaultdict(list)
    team_ids = {team.name: tid for tid, team in teams.items()}
    for record in earlier:
        tid = team_ids.get(record.team)
        if tid is None:
            continue
        text = record.decision.change
        if text not in vectors:
            vectors[text] = embeddings.embed_query(text)
        by_team[tid].append((record.decision, best_similarity(current, vectors[text].tolist())))
    pick = {} if outcomes_document is None else {
        "min_similarity": PAST_MIN_SIMILARITY, "document": outcomes_document, "ids": change_ids(rows)}
    picked = {tid: pick_past_decisions(items, **pick) for tid, items in by_team.items()}
    if log is not None:
        for tid, items in by_team.items():
            score = {id(decision): similarity for decision, similarity in items}
            log.append({"team": teams[tid].name, "candidates": len(items), "picked": [
                {**asdict(d), "similarity": round(score[id(d)], 3)} for d in picked[tid]]})
    return picked


def submitted_entities(parsed: Parsed, scenario: Scenario) -> tuple:
    """제출본의 엔티티. 제출본 파일이 없거나(대조셋) 읽지 못하면 빈 값 → 기준 버전만으로 경로를 그린다."""
    if scenario.file is None:
        return ()
    try:
        return tuple(extract_entities(parsed.submitted(scenario.file).document))
    except (ParseError, InjectionBlocked) as exc:
        # --gold-diff는 제출본을 읽지 않아도 판정할 수 있으니 멈추지 않는다
        print(f"  ! {scenario.id} 제출본을 읽지 못해 참조 경로는 기준 버전만 봅니다: {exc}", file=sys.stderr)
        return ()


def signal_pairs(problems: list[tuple[Scenario, dict, dict[int, Team]]], excluded: set[str]) -> list[dict]:
    """신호 확인용 판정 쌍: 정답 + 문제지에 실제로 들어간 참조 거리·최고 유사도 ('팀 내부' 거름을 거친 뒤 값)."""
    pairs = []
    for scenario, problem, _ in problems:
        for team in problem["teams"]:
            label = scenario.labels.get(team["name"])
            if label is None or team["name"] in excluded:
                continue
            scores = [paragraph["score"] for paragraph in team["related_paragraphs"]]
            pairs.append({"label": label.affected, "distance": team["reference_distance"],
                          "score": max(scores) if scores else None})
    return pairs


def minor_check(data: Dataset, parsed: Parsed, scenario: Scenario) -> MinorCheck | None:
    """경미한 변경 판단 → 경미면 서비스에서 판정 없이 바로 반영된다 (기획서 4-2, 규칙: app/pipeline/diff/minor.py).

    운영과 같은 값: analyze()가 낸 result.minor (= classify_minor(HEAD, 제출본, diff)).
    판단은 제출 단위라 문서 두 개가 있어야 한다 → 제출본 파일이 없는 변경(대조셋)은 None (판단 안 함).
    --gold-diff여도 판단한다: 경미 여부는 판정에 쓰는 diff 행이 아니라 제출본 파일로 정해지고, 서비스에서 판정기에 오지 않는 변경이다.
    실험은 늘 기준 버전 = HEAD라 덮어쓰기(경미 아님) 경우는 없다.
    """
    if scenario.file is None or scenario.set == NEW:   # 새 문서는 경미 아님 (minor.NEW_DOCUMENT)
        return None
    head = (scenario.docs or data.heads)[scenario.document]
    return parsed.analysis(scenario, head.path).minor


def check_targets(problems: list[tuple[Scenario, dict]], excluded: set[str]) -> None:
    """문제지의 판정 대상 팀 = 라벨의 팀 (소유 팀·판정 제외 팀 빼고)인지 변경마다 본다 (테스트계획 0단계 3번).

    excluded: 판정 제외 팀 이름 (라벨 엑셀에는 PMO 쌍이 남아 있어 라벨 쪽에서만 뺀다. 문제지에 있으면 남는 팀으로 걸린다)
    누락·남는 팀·중복 팀이 하나라도 있으면 모두 모아 DataError. 바뀐 문서가 '팀 내부'·경미한 변경은 호출하는 쪽이 먼저 뺀다.
    """
    problems_found = []
    for s, problem in problems:
        got = [t["name"] for t in problem["teams"]]
        expected = set(s.labels) - {s.owner_team} - excluded
        if dup := sorted({n for n in got if got.count(n) > 1}):
            problems_found.append(f"{s.id}: 중복 팀 {dup}")
        if missing := sorted(expected - set(got)):
            problems_found.append(f"{s.id}: 라벨엔 있는데 문제지에 없는 팀 {missing}")
        if extra := sorted(set(got) - expected):
            problems_found.append(f"{s.id}: 문제지엔 있는데 라벨에 없는 팀 {extra}")
    if problems_found:
        raise DataError(f"대상 불일치 {len(problems_found)}건:\n  " + "\n  ".join(problems_found))


DECISION_THRESHOLD = 0.5   # 참일 확률이 더 높으면 영향 있음. A·B로 고른 값이 아니다 (모델 비교 ⑥ 주 기준)
# 판정 양식(schemas.TeamJudgment.affected)의 정의 문장을 그대로 질문으로 쓴다
DECISION_QUESTION = ("문제지 teams에서 team_id {team_id}({name}) 팀만 본다. 이 변경 때문에 이 팀이 자기 산출물이나 코드를 "
                     "고쳐야 하는가? 위 판정 기준과 확신도·판정 규칙을 그대로 따른다.")


def decision_confidence(p: float) -> str:
    """확률 → 확신도 (표시용. 채점은 affected만 쓴다)."""
    margin = abs(p - 0.5)
    return "높음" if margin >= 0.3 else "중간" if margin >= 0.15 else "낮음"


class DecisionsClient:
    """judge()가 부르는 client.responses.parse(...)를 Luna Decisions(POST /v1/decisions) 호출로 바꾼다.

    instructions → developer 메시지, input(문제지 JSON) → user 메시지, 문제지의 팀마다 predicate 질문 하나.
    답은 판정 양식(JudgeOutput)으로 바꾼다: 확률 ≥ DECISION_THRESHOLD면 영향 있음, 이유 칸에는 확률. 거절한 팀은 빼서
    judge()가 빠진 팀으로 다시 묻고, 그래도 없으면 '있음·낮음'으로 채우게 한다. 추론 강도는 Decisions에 칸이 없다.
    """

    def __init__(self, client) -> None:
        self.client = client
        self.responses = SimpleNamespace(parse=self.parse)

    def parse(self, *, model: str, instructions: str, input: str, text_format=None, **_):
        teams = json.loads(input)["teams"]
        decision = self.client.decisions.create(
            model=model,
            input=[{"role": "developer", "content": instructions}, {"role": "user", "content": input}],
            questions=[{"type": "predicate", "name": str(t["team_id"]),
                        "instructions": DECISION_QUESTION.format(team_id=t["team_id"], name=t["name"])} for t in teams],
        )
        judged = []
        for answer in decision.answers:
            if answer.type != "predicate":   # refusal: 빠진 팀으로 둔다
                continue
            p = float(answer.probability)
            judged.append(TeamJudgment(
                team_id=int(answer.name), evidence=Evidence(change_nos=[], shared_entities=[], reference_path=[]),
                reason=f"p={p:.4f}", affected=p >= DECISION_THRESHOLD, confidence=decision_confidence(p)))
        usage = decision.usage
        return SimpleNamespace(output_parsed=JudgeOutput(teams=judged), usage=SimpleNamespace(
            input_tokens=usage.input_tokens if usage else 0, output_tokens=usage.output_tokens if usage else 0))


def judge_once(
    plan: Plan, teams: dict[int, Team], client, model: str, effort: str, materials: Materials = OFF,
) -> dict:
    """조각 계획을 판정한다. 수정본은 대부분 1조각 = judge() 한 번과 같다 (judge/split.py).
    materials: 문제지를 만들 때 켠 새 재료 (프롬프트에 그 칸을 읽는 문장이 붙는다)."""
    started = time.perf_counter()
    try:
        llm = client if isinstance(client, DecisionsClient) else with_reasoning(client, model, effort)
        result = judge_plan(plan, client=llm, model=model, materials=materials)
    except Exception as exc:  # noqa: BLE001 — LLM이 답을 못 했으니 채점하지 않고 실패로만 남긴다 (summary의 failed)
        return {"status": API_ERROR, "error": f"{type(exc).__name__}: {exc}"[:300],
                "latency_ms": round((time.perf_counter() - started) * 1000)}
    return {
        "status": OK,
        "error": None,
        "prompt_hash": result.prompt_hash,
        "latency_ms": result.latency_ms,
        "calls": result.calls,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "fallback": [teams[i].name for i in result.fallback_team_ids],
        "chunks": result.chunks,
        "unseen_changes": result.unseen_changes,
        "truncated_teams": [teams[i].name for i in result.truncated_team_ids],   # 못 본 부분 때문에 '있음·낮음'으로 바꾼 팀
        "verdicts": {teams[j.team_id].name: (j.affected, j.confidence) for j in result.output.teams},
        "reasons": {teams[j.team_id].name: j.reason for j in result.output.teams},
        # 조각을 합친 뒤의 근거 변경 번호 (전체 번호). C 기록 켬(eval_past_c.py)이 기록 문장을 고를 때 쓴다
        "cited": {teams[j.team_id].name: list(j.evidence.change_nos) for j in result.output.teams},
        # LLM이 답한 그대로 (코드 검증·조각 합치기 전, 호출·조각마다 하나). 근거 칸(evidence)은 여기에만 남는다 (테스트계획 12장, 4단계부터)
        "raw_outputs": [o.model_dump(mode="json") for o in result.raw_outputs],
    }


def score_pairs(s: Scenario, problem: dict, r: dict, k: int, excluded: set[str]) -> list[dict]:
    """판정 1번(judge_once·baseline_once 결과) → 채점 쌍 (pairs.jsonl 한 줄씩). 라벨 엑셀에 남은 PMO 쌍은 뺀다 (테스트계획 1장)."""
    asked = {t["name"]: t for t in problem["teams"]}
    pairs = []
    for team_name, label in s.labels.items():
        if team_name in excluded:
            continue
        # check_targets를 통과했으니 나머지 라벨 팀은 모두 판정 대상이다
        affected, confidence = r["verdicts"].get(team_name, (True, "낮음"))
        pairs.append({"scenario": s.id, "set": s.set, "group": s.group, "kind": s.kind, "document": s.document, "repeat": k,
                      "team": team_name, "label": label.affected, "boundary": label.boundary,
                      "pred": affected, "confidence": confidence,
                      "reason": (r.get("reasons") or {}).get(team_name, r.get("error")),
                      # 규칙 재료: 방식과 상관없이 남긴다 (rule_by_distance, 나중에 규칙·LLM 겹쳐 읽기)
                      "shared": bool(asked[team_name]["shared_entities"]),
                      "distance": asked[team_name]["reference_distance"],
                      "path": asked[team_name]["reference_path"],
                      **s.tags, **({"team_id_type": s.team_tags[team_name]} if s.team_tags else {})})
    return pairs


def rule_verdict(shared: bool, distance: int | None, max_distance: int | None) -> bool:
    """규칙 기준선 (기획서 7-2 ①): 공유 엔티티가 있거나, 참조 거리가 max_distance 이내면 영향 있음.

    max_distance 0 = 공유 엔티티만, None = 거리와 상관없이 참조 경로만 있으면.
    """
    return shared or (distance is not None and (max_distance is None or distance <= max_distance))


def baseline_once(problem: dict, method: str, max_distance: int | None) -> dict:
    """LLM 없는 방식(규칙·전체 발송). judge_once와 같은 모양으로 돌려준다."""
    started = time.perf_counter()
    verdicts = {
        t["name"]: (method == ALL or rule_verdict(bool(t["shared_entities"]), t["reference_distance"], max_distance), None)
        for t in problem["teams"]
    }
    return {"status": OK, "error": None, "prompt_hash": None, "calls": 0, "input_tokens": 0, "output_tokens": 0,
            "fallback": [], "chunks": 0, "unseen_changes": 0, "truncated_teams": [], "verdicts": verdicts, "latency_ms": round((time.perf_counter() - started) * 1000)}


# ───────────── 지표 ─────────────

def metrics(pairs: list[dict]) -> dict:
    def score(items: list[dict]) -> dict:
        tp = sum(p["label"] and p["pred"] for p in items)
        fp = sum(not p["label"] and p["pred"] for p in items)
        fn = sum(p["label"] and not p["pred"] for p in items)
        tn = sum(not p["label"] and not p["pred"] for p in items)
        recall = tp / (tp + fn) if tp + fn else None
        precision = tp / (tp + fp) if tp + fp else None
        f1 = 2 * recall * precision / (recall + precision) if recall and precision else None
        f2 = 5 * recall * precision / (4 * precision + recall) if recall and precision else None   # 운영 기준 ③
        r = lambda x: round(x, 4) if x is not None else None
        return {"pairs": len(items), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
                "recall": r(recall), "precision": r(precision), "f1": r(f1), "f2": r(f2),
                "accuracy": r((tp + tn) / len(items)) if items else None}

    return {"all": score(pairs), "boundary": score([p for p in pairs if p["boundary"]])}


def breakdown(pairs: list[dict]) -> dict:
    """어디서 맞히고 어디서 놓치나: 변경 유형별·팀별·QA 제외 (0단계 10번 "LLM이 어디서 값을 더해야 하는지")."""
    def by(key: str) -> dict:
        return {value: metrics([p for p in pairs if p[key] == value])["all"] for value in sorted({p[key] for p in pairs})}

    # C만 있는 칸(계기·형식·ID 유형, Scenario.tags)은 있을 때만 나눈다 → A·B summary 모양은 그대로
    extra = {f"by_{key}": by(key) for key in ("trigger", "format", "id_type", "team_id_type") if pairs and key in pairs[0]}
    return {"by_kind": by("kind"), "by_team": by("team"),
            "no_qa": metrics([p for p in pairs if p["team"] != QA_TEAM])["all"], **extra}


def rule_by_distance(pairs: list[dict]) -> dict:
    """참조 거리 기준 후보마다 규칙 점수 (기준은 A·B로 정한다, 테스트계획 0단계 10번). 쌍의 shared·distance로 다시 계산한다."""
    return {
        name: metrics([{**p, "pred": rule_verdict(p["shared"], p["distance"], cut)} for p in pairs])["all"]
        for name, cut in RULE_DISTANCES.items()
    }


def majority_cv(pairs: list[dict], folds: int = 5) -> dict:
    """메타데이터 지름길 (0단계 11번): 변경 내용을 안 읽고 (팀, 바뀐 문서, 변경 유형) 다수결로 찍으면 얼마나 맞나.

    프로젝트 안 그룹 단위 교차검증: 같은 그룹은 한 겹에만 둔다. 나머지 겹의 라벨로 표를 만들어 떼어 둔 겹을 찍는다.
    표에 없는 조합은 그 팀의 다수결, 그것도 없으면 '영향 있음' (대체 답). 동률도 '영향 있음'.
    라벨만 쓰므로 판정 방식과 상관없이 같은 값이 나온다.
    """
    pairs = [p for p in pairs if p["repeat"] == 0]
    groups = sorted({p["group"] for p in pairs})
    random.Random(0).shuffle(groups)
    fold_of = {g: i % folds for i, g in enumerate(groups)}

    def vote(items: list[dict]) -> dict:
        votes: dict = defaultdict(lambda: [0, 0])
        for p in items:
            votes[p["key"]][p["label"]] += 1
        return {key: yes >= no for key, (no, yes) in votes.items()}

    predicted, fallback = [], 0
    for f in range(folds):
        train = [p for p in pairs if fold_of[p["group"]] != f]
        full = vote([{**p, "key": (p["team"], p["document"], p["kind"])} for p in train])
        by_team = vote([{**p, "key": p["team"]} for p in train])
        for p in pairs:
            if fold_of[p["group"]] != f:
                continue
            key = (p["team"], p["document"], p["kind"])
            if key not in full:
                fallback += 1
            predicted.append({**p, "pred": full[key] if key in full else by_team.get(p["team"], True)})
    return {"folds": folds, "groups": len(groups), "metrics": metrics(predicted),
            "fallback_rate": round(fallback / len(predicted), 4) if predicted else None,   # 대체 답으로 채운 쌍 비율
            **breakdown(predicted)}


def token_report(plans: dict[str, Plan]) -> str:
    """조각 문제지의 실제 토큰 (o200k_base). split.CHARS_PER_TOKEN 어림이 맞는지, 조각이 상한 안인지 본다 (--dry-run)."""
    import tiktoken

    from app.intelligence.judge.split import CHARS_PER_TOKEN, CHUNK_TOKENS

    encoding = tiktoken.get_encoding("o200k_base")
    texts = [json.dumps(c.problem, ensure_ascii=False) for plan in plans.values() for c in plan.chunks]
    tokens = [len(encoding.encode(t)) for t in texts]
    if not tokens:
        return "토큰: 조각 없음"
    ratio = sum(map(len, texts)) / sum(tokens)
    return (f"토큰(o200k): 조각 {len(tokens)}개, 최대 {max(tokens)} / 중간 {statistics.median(tokens):.0f}"
            f" (상한 {CHUNK_TOKENS}, 넘은 조각 {sum(t > CHUNK_TOKENS for t in tokens)}개),"
            f" 글자/토큰 {ratio:.2f} (어림값 {CHARS_PER_TOKEN})")


def consistency(pairs: list[dict]) -> float | None:
    by_pair: dict[tuple[str, str], set[bool]] = defaultdict(set)
    for p in pairs:
        by_pair[(p["scenario"], p["team"])].add(p["pred"])
    return round(sum(len(v) == 1 for v in by_pair.values()) / len(by_pair), 4) if by_pair else None


# ───────────── 실행 ─────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", choices=[*sorted(PROJECTS), *C_DIRS], default="A",
                    help="C는 data/테스트셋C (실제 변경 = 수정본, 새 문서 = v1). --sets 실제 '새 문서'로 돌린다")
    ap.add_argument("--limit", type=int, help="앞에서부터 N건만")
    ap.add_argument("--only", nargs="*", help="이 변경 ID만 (예: TR-A-001 CHG-001)")
    ap.add_argument("--sets", nargs="+", choices=SETS, default=list(TUNING_SETS),
                    help="판정할 변경 묶음. 기본은 조정용(기존·보강). 대조셋은 5단계 측정용이고 --gold-diff로만 돈다")
    ap.add_argument("--model", default="", help="비우면 운영 설정(.env LLM_FLAGSHIP_MODEL, 없으면 core/config.py 기본값)")
    ap.add_argument("--effort", default="", help="추론 정도. 비우면 운영 설정(LLM_JUDGE_REASONING_EFFORT)")
    ap.add_argument("--repeat", type=int, default=1, help="같은 입력을 N번 판정 (일치율)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--gold-diff", action="store_true", help="파이프라인 diff 대신 정답 diff 행으로 판정")
    ap.add_argument("--dry-run", action="store_true", help="LLM을 부르지 않고 입력 크기만 본다")
    ap.add_argument("--signals", nargs="*", choices=(REFERENCE, RELATED), default=[],
                    help="문제지에 넣을 재료 5·6 (ref 참조 경로, related 유사 문단). ablation G1·G2·G3 (5단계)")
    # 유사 문단 문턱: 운영 파일(related_paragraphs.MIN_SIMILARITY)을 고치지 않고 후보값을 바꿔 보려고 옵션으로 뺐다.
    # 최종값은 신호 확인이 아니라 LLM 판정 결과(G2 재현율·정밀도·입력 길이)로 A·B에서 정하고, C 전에 운영 파일에 확정한다
    ap.add_argument("--min-similarity", type=float, default=MIN_SIMILARITY,
                    help=f"유사 문단 문턱 (기본 {MIN_SIMILARITY}, 운영값). 이보다 낮은 문단은 문제지에 넣지 않는다")
    ap.add_argument("--method", choices=(LLM, RULE, ALL), default=LLM,
                    help="판정 방식: llm / rule 규칙 기준선(공유 엔티티·참조 거리, LLM 없음) / all 전체 발송 기준선")
    ap.add_argument("--rule-distance", type=int, default=2,
                    help="rule: 참조 거리가 이 값 이내면 영향 있음 (0 = 공유 엔티티만). summary의 rule_by_distance에 다른 기준도 나온다")
    ap.add_argument("--hub-min-refs", type=int, default=None,
                    help="ref: 다른 문서를 N개 이상 참조하는 문서(허브)는 참조 경로의 중간 경유지로 쓰지 않는다")
    ap.add_argument("--per-team", type=int, default=None,
                    help="related: 팀마다 넣는 유사 문단 수 (비우면 운영값 related_paragraphs.PER_TEAM)")
    ap.add_argument("--per-query", type=int, default=None,
                    help="related: 바뀐 행 하나로 팀마다 찾는 후보 수 (비우면 운영값 related_paragraphs.PER_QUERY). "
                         "행이 하나뿐인 변경은 이 수보다 많은 문단이 실리지 않으므로 --per-team을 올릴 때 같이 올린다")
    ap.add_argument("--text-chars", type=int, default=None,
                    help="related: 문단 하나 글자 수 (0 = 청크 전체, 비우면 운영값 related_paragraphs.TEXT_CHARS)")
    ap.add_argument("--chunk-tokens", type=int, default=None,
                    help="조각 하나의 토큰 상한 (비우면 운영값 judge/split.CHUNK_TOKENS). 1단계 조각 크기 확정용")
    # 5단계 새 재료 (테스트계획 5단계 ③). 재료마다 하나씩 켠다. 안 켜면 v_base와 같은 문제지·프롬프트
    ap.add_argument("--keyword", action="store_true", help="4-2ⓐ 유사 문단에 키워드(BM25) 섞기 (--signals related 필요)")
    ap.add_argument("--context", action="store_true", help="4-3 바뀐 행의 앞뒤 문맥")
    ap.add_argument("--schedule", action="store_true", help="4-4 바뀐 날짜 ±7일 안 날짜가 적힌 이 팀 일정 (바뀐 문서의 이 팀 담당 행 + 팀 문서)")
    ap.add_argument("--assignment", action="store_true", help="4-5 바뀐 ID를 문서가 그 팀 담당으로 적은 표 행")
    ap.add_argument("--alert-history", action="store_true", help="4-6 같은 ID·값을 다룬 앞선 실제 변경의 알림 (실제 변경만)")
    ap.add_argument("--hierarchy", action="store_true", help="4-7 바뀐 문서가 참조하는(따르는) 팀 문서")
    # 6단계 C 평가 뒤 개선 (판정기_개선방향.md). --improved는 셋 다
    ap.add_argument("--alert-new-values", action="store_true", help="수정 1 알림 이력의 새 값 (--alert-history 필요)")
    ap.add_argument("--shared-fields", action="store_true", help="수정 2 공유 ID의 바뀐 칸 + 확신도 '높음' 정의")
    ap.add_argument("--past-outcomes", action="store_true", help="수정 3 과거 기록을 확정 결과 전부로 + 좁은 우선순위 (--past-from과 같이)")
    ap.add_argument("--improved", action="store_true", help="수정 1·2·3 모두 (v_improved의 개선 부분)")
    ap.add_argument("--rule", nargs="*", default=[], choices=["schedule", "named", "maybe"],
                    help="프롬프트 조정 ①②③ 판정 기준 문장 (④·⑤는 --alert-history·--hierarchy를 켜면 붙음)")
    ap.add_argument("--past-from", nargs="+", type=Path, default=None, metavar="RUN",
                    help="재료 7 과거 기록: 기록 없이 돌린 결과 폴더(eval_runs/…)에서 기록을 만든다 (14장). --signals related 필요")
    ap.add_argument("--decisions", action="store_true",
                    help="모델 비교 ⑥: Luna Decisions API(POST /v1/decisions)로 판정 (--model gpt-6-luna만, 추론 강도 없음)")
    ap.add_argument("--label", default="", help="결과 폴더 이름에 붙일 말")
    args = ap.parse_args()
    materials = Materials(keyword=args.keyword, context=args.context, schedule=args.schedule,
                          assignment=args.assignment, alert_history=args.alert_history, hierarchy=args.hierarchy,
                          alert_new_values=(args.alert_new_values or args.improved) and args.alert_history,
                          shared_fields=args.shared_fields or args.improved,
                          past_outcomes=args.past_outcomes or args.improved,
                          **{f"rule_{name}": True for name in args.rule})
    if args.keyword and RELATED not in args.signals:
        ap.error("--keyword는 유사 문단 재료라 --signals related와 같이 씁니다")
    if args.decisions and args.model != "gpt-6-luna":
        ap.error("--decisions는 gpt-6-luna만 지원합니다 (--model gpt-6-luna)")
    if args.past_from and RELATED not in args.signals:
        ap.error("--past-from은 기록 문장 유사도에 임베딩을 쓰므로 --signals related와 같이 씁니다")
    if args.alert_history and REAL not in args.sets:
        ap.error("--alert-history는 실제 변경에서만 이력이 생깁니다 (--sets 실제)")
    # 운영 파일은 고치지 않고 이 실행에서만 바꾼다 (top_paragraphs·_paragraph가 부를 때마다 모듈 값을 읽는다)
    if args.per_team is not None:
        related_paragraphs.PER_TEAM = args.per_team
    if args.per_query is not None:
        related_paragraphs.PER_QUERY = args.per_query
    if args.text_chars is not None:
        related_paragraphs.TEXT_CHARS = args.text_chars or sys.maxsize
    if args.chunk_tokens is not None:
        split.CHUNK_TOKENS = args.chunk_tokens   # plan_chunks가 부를 때마다 모듈 값을 읽는다
    if CONTRAST in args.sets and not args.gold_diff:
        ap.error("대조셋은 제출본 파일이 없어 --gold-diff로만 판정할 수 있습니다")
    if args.method == RULE and REFERENCE not in args.signals:
        args.signals.append(REFERENCE)   # 규칙은 참조 거리가 있어야 계산된다

    parsed = Parsed()
    data = load_dataset(args.project, parsed if {REAL, NEW} & set(args.sets) else None)
    scenarios = [
        s for s in data.scenarios
        if s.set in args.sets and (not args.only or s.id in args.only)
    ][: args.limit]
    signals = tuple(args.signals)
    embeddings = EmbeddingCache(parsed.mask_key) if RELATED in signals else None
    model = model_name(args.model)
    args.effort = args.effort or reasoning_effort("LLM_JUDGE_REASONING_EFFORT")

    by_set = ", ".join(f"{name} {sum(s.set == name for s in scenarios)}" for name in args.sets)
    print(f"[{args.project}] 시나리오 {len(scenarios)}건({by_set}) 입력을 만듭니다"
          f" (diff: {'정답' if args.gold_diff else '파이프라인'}, 재료 5·6: {list(signals) or '없음'}{f', 유사 문단 문턱 {args.min_similarity}' if RELATED in signals else ''}"
          f", 새 재료: {list(materials.names()) or '없음'})")
    problems: list[tuple[Scenario, dict, dict[int, Team]]] = []
    plans: dict[str, Plan] = {}   # 변경 ID → 조각 계획 (LLM 판정용)
    input_errors = []
    # 바뀐 문서가 '팀 내부'면 판정할 팀이 없다 (IMP-06). 라벨엔 '영향 없음'이 남아 있지만 판정·채점에서 빼고 건수만 적는다
    private = [s for s in scenarios if data.heads[s.document].private]
    scenarios = [s for s in scenarios if not data.heads[s.document].private]
    minor: list[tuple[Scenario, str]] = []   # (변경, 경미 사유)
    excluded = {t.name for t in data.teams if t.judge_excluded}
    records = load_past_records(args.past_from, data, excluded, materials.past_outcomes) if args.past_from else None
    past_logs: dict[str, list[dict]] = {}   # 변경 ID → 팀마다 후보 수·고른 기록 (past.jsonl)
    if records is not None:
        print(f"  과거 기록: {sum(map(len, records.values()))}개"
              f" {dict(Counter(r.decision.action for rs in records.values() for r in rs))} ← {[p.name for p in args.past_from]}")
    for s in scenarios:
        try:
            past = earlier_records(data, s, records) if records is not None else None
            past_logs[s.id] = []
            problem, teams, plans[s.id] = build_problem(data, parsed, s, gold_diff=args.gold_diff,
                                           signals=signals, embeddings=embeddings,
                                           min_similarity=args.min_similarity,
                                           hub_min_references=args.hub_min_refs, materials=materials,
                                           past=past, past_log=past_logs[s.id])
        except Exception as exc:  # noqa: BLE001 — 한 건이 실패해도 나머지는 평가한다
            status = INJECTION if isinstance(exc, InjectionBlocked) else PARSE_FAIL if isinstance(exc, ParseError) else INPUT_FAIL
            input_errors.append({"scenario": s.id, "status": status, "error": f"{type(exc).__name__}: {exc}"[:300]})
            print(f"  ! {s.id} {status}: {exc}", file=sys.stderr)
            continue
        if not problem["changes"]:
            input_errors.append({"scenario": s.id, "status": NO_ROWS, "error": "diff가 변경을 못 찾음"})
            print(f"  ! {s.id} 변경 행 0건", file=sys.stderr)
        check = minor_check(data, parsed, s)
        if check is not None and check.is_minor:   # 서비스에서 판정기에 오지 않는다 → 판정·채점에서 빼고 건수만 적는다
            minor.append((s, check.reason))
            continue
        problems.append((s, problem, teams))

    sizes = [len(json.dumps(p, ensure_ascii=False)) for _, p, _ in problems]
    print(f"  입력 {len(problems)}건, 실패 {len(input_errors)}건, 입력 글자 수 평균 {statistics.mean(sizes or [0]):.0f}"
          f" / 최대 {max(sizes or [0])}")
    chunked = {s.id: plans[s.id] for s, _, _ in problems}
    print(f"  조각: 나눈 변경 {sum(len(c.chunks) > 1 for c in chunked.values())}건,"
          f" 조각 수 {dict(sorted(Counter(len(c.chunks) for c in chunked.values()).items()))} (조각 수: 변경 수),"
          f" 조각 수 상한 초과로 못 보는 행 {sum(c.omitted_changes for c in chunked.values())},"
          f" 잘린 칸 {sum(c.truncated_cells for c in chunked.values())}")
    if args.dry_run:
        print("  " + token_report(chunked))
    # C는 라벨 확정 전에도 입력을 점검할 수 있게 라벨 없이 읽는다. 라벨 없는 변경은 채점할 수 없어 실제 판정은 막는다
    unlabeled = [s.id for s, _, _ in problems if not s.labels]
    if unlabeled and not args.dry_run:
        print(f"라벨이 없는 변경 {len(unlabeled)}건이 있어 판정할 수 없습니다 (--dry-run만): {unlabeled[:5]}…", file=sys.stderr)
        return 2
    if unlabeled:
        print(f"  라벨 없음 {len(unlabeled)}건: 대상 일치 검증에서 뺍니다")
    check_targets([(s, p) for s, p, _ in problems if s.labels], excluded)
    # 경미로 빠졌는데 영향 있음 라벨이 있는 변경: 판정기가 아니라 경미 규칙의 실수 → 경미 규칙 담당에게 넘길 목록
    minor_misses = [s.id for s, _ in minor
                    if any(label.affected for team, label in s.labels.items() if team not in excluded)]
    print(f"  대상 일치 검증 통과{f'(라벨 있는 {len(problems) - len(unlabeled)}건만)' if unlabeled else ''}: 판정 쌍 {sum(len(p['teams']) for _, p, _ in problems)}개"
          f" (판정 제외 팀 {sorted(excluded)})\n"
          f"  뺀 변경: 팀 내부 문서 {len(private)}건 {[s.id for s in private]},"
          f" 경미 {len(minor)}건 {[s.id for s, _ in minor]} (그중 영향 있음 라벨 있음 {minor_misses})"
          + ("" if not args.gold_diff else " — 경미 판단은 --gold-diff여도 제출본 파일로 한다 (대조셋은 파일이 없어 안 함)"))
    for s, reason in minor:
        print(f"    경미 {s.id}: {reason}")
    report = signal_report(signal_pairs(problems, excluded)) if signals else None
    if report:
        print("  신호 확인 (구간별 '영향 있음' 비율, 구간끼리 비슷하면 판정에 도움이 안 되는 재료):\n"
              + json.dumps(report, ensure_ascii=False, indent=2))
    if records is not None:
        with_past = [s.id for s, p, _ in problems if any(t.get("past_decisions") for t in p["teams"])]
        print(f"  과거 기록이 붙은 변경 {len(with_past)}건 / {len(problems)}건,"
              f" 붙은 팀 칸 {sum(bool(t.get('past_decisions')) for _, p, _ in problems for t in p['teams'])}")
    if args.dry_run:
        return 0 if not input_errors else 1

    if args.method == LLM:
        from app.worker.tasks.impact import get_llm_client

        client = get_llm_client()
        if client is None:
            print("OPENAI_API_KEY가 없습니다. --dry-run만 할 수 있습니다.", file=sys.stderr)
            return 2
        if args.decisions:
            client, args.effort = DecisionsClient(client), "decisions"

        def predict(s: Scenario, p: dict, t: dict[int, Team]) -> dict:
            return judge_once(plans[s.id], t, client, model, args.effort, materials)
        run_name, how = args.effort, f"모델 {model}, 추론 {args.effort}"
    else:
        def predict(s: Scenario, p: dict, t: dict[int, Team]) -> dict:
            return baseline_once(p, args.method, args.rule_distance)
        model = args.effort = None   # LLM을 쓰지 않는다
        run_name = f"rule_d{args.rule_distance}" if args.method == RULE else ALL
        if args.hub_min_refs:
            run_name += f"_hub{args.hub_min_refs}"
        how = f"규칙: 공유 엔티티 또는 참조 거리 {args.rule_distance} 이내" if args.method == RULE else "전체 발송"

    out_dir = RUNS / f"{datetime.now():%Y%m%d_%H%M%S}_{args.project}_{run_name}{'_' + args.label if args.label else ''}"
    out_dir.mkdir(parents=True)
    jobs = [(s, p, t, k) for s, p, t in problems for k in range(args.repeat)]
    print(f"  판정 {len(jobs)}번 ({how}, 동시 {args.concurrency}) → {out_dir}")

    if records is not None:   # 변경마다 팀별 후보 수·고른 기록 (14장 '베끼기' 확인용)
        (out_dir / "past.jsonl").write_text("".join(
            json.dumps({"scenario": s.id, "teams": past_logs.get(s.id, [])}, ensure_ascii=False) + "\n"
            for s, _, _ in problems), encoding="utf-8")
    pairs, calls = [], []
    with ThreadPoolExecutor(args.concurrency) as pool, \
            (out_dir / "pairs.jsonl").open("w", encoding="utf-8") as pf, \
            (out_dir / "calls.jsonl").open("w", encoding="utf-8") as cf:
        # 판정 전에 빠진 변경(인젝션 차단·파싱 실패·입력 실패)도 호출 기록에 한 줄씩 남긴다
        for e in input_errors:
            if e["status"] != NO_ROWS:
                call = {"scenario": e["scenario"], "repeat": None, "status": e["status"], "error": e["error"]}
                calls.append(call)
                cf.write(json.dumps(call, ensure_ascii=False) + "\n")
        futures = {pool.submit(predict, s, p, t): (s, p, k) for s, p, t, k in jobs}
        for done, fut in enumerate(as_completed(futures), start=1):
            s, problem, k = futures[fut]
            r = fut.result()
            call = {"scenario": s.id, "repeat": k, "kind": s.kind, "changes": len(problem["changes"]),
                    **{x: r.get(x) for x in
                    ("status", "error", "latency_ms", "calls", "input_tokens", "output_tokens", "fallback",
                     "chunks", "unseen_changes", "truncated_teams", "prompt_hash", "raw_outputs")}}
            calls.append(call)
            cf.write(json.dumps(call, ensure_ascii=False) + "\n")
            cf.flush()   # 실행 중 비용 감시가 토큰을 읽는다
            if r["error"]:
                print(f"  ! {s.id}#{k} {r['error']}", file=sys.stderr)
                continue   # API 오류: 쌍을 만들지 않아 채점에서 빠진다. 건수·ID는 summary의 failed에 남는다
            for pair in score_pairs(s, problem, r, k, excluded):
                pairs.append(pair)
                pf.write(json.dumps(pair, ensure_ascii=False) + "\n")
            print(f"  {done}/{len(jobs)} {s.id} {r['latency_ms'] / 1000:.1f}s", flush=True)

    judged = [c for c in calls if c["status"] == OK]
    latencies = sorted(c["latency_ms"] for c in judged)
    judged_pairs = {(s.id, t["name"]) for s, p, _ in problems for t in p["teams"]}
    labeled_pairs = {(s.id, team) for s, _, _ in problems for team in s.labels}
    summary = {
        "project": args.project, "method": args.method,
        "rule_distance": args.rule_distance if args.method == RULE else None,
        "hub_min_refs": args.hub_min_refs,
        "model": model, "effort": args.effort, "prompt_version": PROMPT_VERSION if args.method == LLM else None,
        "prompt_hash": sorted({c["prompt_hash"] for c in judged if c["prompt_hash"]}),   # 한 실행 안에서는 1개여야 정상
        "status_counts": dict(Counter(c["status"] for c in calls)),
        "gold_diff": args.gold_diff, "signals": list(signals), "min_similarity": args.min_similarity,
        # 5단계 새 재료 (켠 것만). 재료마다 프롬프트 해시가 다르다 (재료 해석 문장)
        "materials": list(materials.names()),
        "past_from": [p.name for p in args.past_from] if args.past_from else None,
        # 모델 비교 ⑥ Luna Decisions: 질문 문장·기준값 (prompt_hash는 developer 메시지 = 같은 프롬프트)
        "decisions": {"question": DECISION_QUESTION, "threshold": DECISION_THRESHOLD} if args.decisions else None,   # 재료 7 과거 기록 (14장)
        "chunk_tokens": split.CHUNK_TOKENS, "per_team": related_paragraphs.PER_TEAM, "per_query": related_paragraphs.PER_QUERY, "text_chars": "전체" if related_paragraphs.TEXT_CHARS == sys.maxsize else related_paragraphs.TEXT_CHARS,
        "signal_report": report, "repeat": args.repeat, "sets": args.sets, "scenarios": len(problems),
        "input_errors": input_errors,
        "unlabeled_pairs": len(judged_pairs - labeled_pairs),
        "private_skipped": [s.id for s in private],  # 팀 내부 문서라 판정·채점에서 뺀 변경
        "minor_skipped": {s.id: reason for s, reason in minor},   # 경미한 변경이라 판정·채점에서 뺀 변경 → 사유
        "minor_misses": minor_misses,                # 그중 영향 있음 라벨이 있는 변경 → 경미 규칙 담당에게
        "call_errors": sum(c["status"] == API_ERROR for c in calls),
        # API 오류로 채점에서 뺀 변경 (--only로 다시 돌린다)
        "failed": sorted({c["scenario"] for c in calls if c["status"] == API_ERROR}),
        "fallback_teams": sum(len(c["fallback"] or []) for c in judged),
        # 분할 판정 (테스트계획 2장 '입력 크기 상한과 분할'): 나눈 호출 수, 못 본 행, 그 때문에 '있음·낮음'으로 바꾼 팀
        "split": {"chunked_calls": sum((c.get("chunks") or 0) > 1 for c in judged),
                  "chunks": sum(c.get("chunks") or 0 for c in judged),
                  "unseen_changes": sum(c.get("unseen_changes") or 0 for c in judged),
                  "truncated_teams": sum(len(c.get("truncated_teams") or []) for c in judged)},
        # 성공한 호출만 (오류는 바로 끝나 시간이 짧게 잡힌다)
        "latency_ms": {"mean": round(statistics.mean(latencies)) if latencies else None,
                       "p50": round(statistics.median(latencies)) if latencies else None,
                       "p95": latencies[max(0, math.ceil(len(latencies) * 0.95) - 1)] if latencies else None},
        "tokens": {"input": sum(c["input_tokens"] for c in judged),
                   "output": sum(c["output_tokens"] for c in judged)},
        "metrics": metrics(pairs),
        # 묶음별로도 본다: 대조셋만의 점수는 전체 점수에 묻히지 않게 따로 낸다 (테스트계획 2장 ②)
        "metrics_by_set": {name: metrics([p for p in pairs if p["set"] == name]) for name in args.sets},
        "consistency": consistency(pairs) if args.repeat > 1 else None,
        **breakdown(pairs),
        # 참조 거리가 문제지에 있을 때만 (--signals ref). 방식과 상관없이 쌍의 재료로 다시 계산한다
        "rule_by_distance": rule_by_distance(pairs) if REFERENCE in signals else None,
        # 참고 기준선: 메타데이터 다수결 (프로젝트 안 그룹 단위 교차검증, 0단계 11번). 라벨만 써서 방식과 상관없다
        "meta_majority": majority_cv(pairs),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("metrics", "no_qa", "by_kind", "rule_by_distance", "consistency",
                                               "meta_majority", "latency_ms", "status_counts", "prompt_hash", "call_errors", "failed",
                                               "fallback_teams", "split", "unlabeled_pairs", "private_skipped",
                                               "minor_skipped", "minor_misses")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
