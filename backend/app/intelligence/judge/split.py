"""입력 크기 상한과 분할 (IMP-02, 테스트계획 2장 '입력 크기 상한과 분할')

새 문서(v1)는 문서 전체가 '추가' 행이라 한 번에 넣으면 120초 타임아웃에 걸린다. 앞부분만 자르면 뒤에만 관련된 팀을
'영향 없음'으로 조용히 놓친다. 그래서 상한을 넘으면 자르지 않고 나눠서 판정하고 합친다. 수정본은 대부분 한 조각이다.

    rows ─ 조각 나누기 ─ 조각마다 build_judge_input ─ 칸 값 줄이기 ─ 동시에 judge() ─ 합치기 ─ 못 본 부분 처리

순서 (계획서 '순서' 1~4)
    1. 칸 값 줄이기 (모든 입력): 이전·이후 값의 앞뒤 공통 부분을 걷어내고 바뀐 곳 주변 CONTEXT_CHARS자만 남긴다.
       그래도 CELL_CHARS자가 넘으면 자르고 잘린 칸으로 센다. 새 문서('추가')는 이전 값이 없어 상한만 적용된다.
       문제지를 만든 '뒤에' 줄이므로 공유 엔티티(ids)는 줄이기 전 전체 글로 계산된다.
    2. 상한 안이면 한 번에 판정한다.
    3. 넘으면 제목(위치의 첫 마디) 단위로 묶어 나누고, 한 절도 넘치면 행 단위로 나눈다.
       조각마다 build_judge_input을 다시 불러 공유 엔티티를 그 조각 행으로 계산한다. 조각은 동시에 호출한다.
       조각 수는 MAX_CHUNKS개까지. 넘는 행은 못 본 부분이다.
    4. 못 본 부분(조각 실패·조각 수 초과·칸 잘림)이 있으면 '영향 없음'으로 끝난 팀을 코드가 '영향 있음·낮음'으로 바꾼다.
       프롬프트 지시로는 '영향 없음·낮음'이 그대로 나가 막지 못한다. 바꾼 팀은 truncated_team_ids에 남긴다.

상한 숫자: 조각 16k 토큰은 1단계(26.12.15)에서 확정했다 (gpt-5.6-luna·추론 low, 새 문서 3건 8k/12k/16k 모두 p95 16초 안 → 가장 큰 16k).
C 첫 판정 전(26.12.26) 32k로 올렸다 (아래 CHUNK_TOKENS 주석).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import openai
from openai import OpenAI

from app.intelligence.judge.llm import JudgeResult, judge
from app.intelligence.judge.materials import OFF, Materials
from app.intelligence.judge.schemas import Evidence, JudgeOutput, TeamJudgment

CHUNK_TOKENS = 32_000   # 조각 하나의 문제지 토큰 상한 (팀 정보 포함, 시스템 프롬프트 제외). 1단계 16k (26.12.15) → C 전 32k (26.12.26)
# 32k로 올린 이유: 5단계 재료(유사 문단 전체·팀당 5, 키워드, 일정, 알림 이력, 과거 기록)로 팀 칸이 커져 16k에서는
# 팀 칸만으로 상한을 넘었다 → 행 하나씩 조각이 되어 C에서 1,817행을 못 봄. 32k는 못 본 행 0, gpt-5.6-luna medium p95 23.8초.
MAX_CHUNKS = 20         # 가장 큰 문서(176k 토큰)도 약 15조각
CELL_CHARS = 1_000      # 줄인 뒤 칸 하나의 글자 수 상한 (지금 데이터 최대 219자 → 발동하지 않는 안전장치)
CONTEXT_CHARS = 40      # 칸 값 줄이기: 바뀐 곳 앞뒤로 남길 글자 수
# ponytail: 토큰을 글자 수로 어림한다 (tiktoken은 처음 쓸 때 인코딩 파일을 내려받아 워커에 네트워크 의존이 생긴다).
#   값은 A 문제지 JSON을 o200k_base로 잰 비율 (26.12.14: 수정본 2.00, 새 문서 2.19). 작은 쪽을 써서 토큰을 넉넉히 센다.
#   eval_judge --dry-run이 실제 비율을 같이 출력한다
CHARS_PER_TOKEN = 2.0
UNSEEN_REASON = "내용 {n}건을 보지 못해 놓치지 않도록 영향 있음으로 두었습니다. 직접 확인이 필요합니다."
CONFIDENCE_ORDER = {"낮음": 0, "중간": 1, "높음": 2}
# 잠깐 기다렸다 다시 하면 되는 오류 (호출 수 제한·연결·서버, 워커 impact.TRANSIENT_ERRORS와 같은 묶음).
# 이 오류가 난 조각만 기다렸다가 다시 부른다 (성공한 조각은 다시 부르지 않는다). 그래도 안 되면 오류를 올려
# 부르는 쪽(워커)이 작업 전체를 다시 시도하게 한다. 시간 초과는 다시 해도 같으므로 '못 본 부분'
RETRY_ERRORS = (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError)
CHUNK_RETRIES = 2          # 실패한 조각만 다시 부르는 횟수
RETRY_WAIT_SECONDS = 5.0   # n번째 다시 부르기 전에 n × 이 값만큼 기다린다 (5초, 10초)


@dataclass(frozen=True)
class Chunk:
    problem: dict          # 이 조각의 문제지 (칸 값 줄이기 적용 뒤)
    offset: int            # 이 조각 첫 행 앞에 있는 행 수. 조각 안 번호 + offset = 전체 번호


@dataclass(frozen=True)
class Plan:
    chunks: tuple[Chunk, ...]
    omitted_changes: int   # 조각 수 상한을 넘어 판정하지 못한 행 수
    truncated_cells: int   # CELL_CHARS를 넘어 잘린 행 수


def estimate_tokens(problem: dict) -> int:
    return round(len(json.dumps(problem, ensure_ascii=False)) / CHARS_PER_TOKEN)


def plan_chunks(rows: Sequence[Mapping[str, object]], build: Callable[[list], dict]) -> Plan:
    """rows를 상한에 맞는 조각들로 나눈다. build(rows) → 문제지 (build_judge_input에 나머지 인자를 묶은 것).

    노이즈 행은 build_judge_input이 빼므로 여기서도 먼저 뺀다 (전체 번호가 문제지 번호와 맞도록).
    """
    rows = [row for row in rows if not row.get("노이즈")]
    groups = _pack(rows, build)
    kept, omitted = groups[:MAX_CHUNKS], groups[MAX_CHUNKS:]
    chunks, offset, truncated = [], 0, 0
    for group in kept:
        problem, cut = shorten_changes(build(group))
        chunks.append(Chunk(problem, offset))
        offset += len(group)
        truncated += cut
    plan = Plan(tuple(chunks), sum(len(g) for g in omitted), truncated)
    unseen = plan.omitted_changes + plan.truncated_cells
    if not unseen:
        return plan   # 문제지 모양은 그대로 (지금까지의 입력과 같다)
    # 못 본 부분이 있으면 모든 조각 문제지에 표시한다: truncated(문서 전체를 보여 주지 못함), omitted_changes(못 본 행 수).
    # 이 표시로 LLM에게 알리는 프롬프트 문장은 보조라 아직 넣지 않았다. 놓침은 judge_plan이 코드로 막는다
    return replace(plan, chunks=tuple(
        replace(c, problem={**c.problem, "truncated": True, "omitted_changes": unseen}) for c in plan.chunks
    ))


def _pack(rows: list, build: Callable[[list], dict]) -> list[list]:
    """앞에서부터 상한에 들어가는 만큼 채운다. 크기는 실제 문제지로 잰다 (같은 ID가 여러 행에 나와도 공유 엔티티는 한 번).

    행을 더하면 문제지는 커지기만 하므로 이분 탐색으로 가장 많이 들어가는 끝을 찾는다.
    끝이 절(위치의 첫 마디) 중간이면 그 절의 시작에서 끊어 절을 다음 조각으로 통째로 넘긴다 (한 절도 넘치면 행 단위로).
    행 하나만으로도 넘치면 그 행 하나를 한 조각으로 둔다.
    """
    def fits(start: int, end: int) -> bool:
        return estimate_tokens(build(rows[start:end])) <= CHUNK_TOKENS

    def section(i: int) -> str:
        return str(rows[i].get("위치") or "").split(" > ")[0]

    groups, start = [], 0
    while start < len(rows):
        low, high = start + 1, len(rows)   # low는 늘 들어간다고 본다 (행 하나는 넘쳐도 한 조각)
        while low < high:
            mid = (low + high + 1) // 2
            if fits(start, mid):
                low = mid
            else:
                high = mid - 1
        end = low
        if end < len(rows) and section(end - 1) == section(end):   # 절 중간에서 끊겼다
            cut = next((i for i in range(end - 1, start, -1) if section(i - 1) != section(i)), None)
            end = cut or end   # 이 조각 안에 절 경계가 없으면 (한 절이 넘침) 행 단위로 끊는다
        groups.append(rows[start:end])
        start = end
    return groups or [[]]


def shorten_changes(problem: dict) -> tuple[dict, int]:
    """칸 값 줄이기. (줄인 문제지, CELL_CHARS를 넘어 잘린 행 수)."""
    changes, truncated = [], 0
    for change in problem["changes"]:
        before, after, cut = shorten(change["before"], change["after"])
        truncated += cut
        changes.append({**change, "before": before, "after": after})
    return {**problem, "changes": changes}, truncated


def shorten(before: str, after: str) -> tuple[str, str, bool]:
    """앞뒤 공통 부분을 걷어내고 바뀐 곳 앞뒤 CONTEXT_CHARS자만 남긴다. 걷어낸 쪽에는 '…'. (이전, 이후, 잘렸는지)."""
    if before and after:
        head = len(os.path.commonprefix([before, after]))
        tail = len(os.path.commonprefix([before[head:][::-1], after[head:][::-1]]))
        start = max(0, head - CONTEXT_CHARS)

        def trim(text: str) -> str:
            end = min(len(text), len(text) - tail + CONTEXT_CHARS)
            return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")

        before, after = trim(before), trim(after)
    cut = len(before) > CELL_CHARS or len(after) > CELL_CHARS
    return before[:CELL_CHARS], after[:CELL_CHARS], cut


def judge_plan(
    plan: Plan, *, client: OpenAI, model: str, recency_rule: bool = False, materials: Materials = OFF,
) -> JudgeResult:
    """조각을 동시에 판정하고 합친다.

    오류를 그대로 올리는 경우 (judge와 같은 규칙: 실패를 '영향 있음'으로 덮지 않는다)
      - 조각이 하나도 답하지 못함
      - 일시적인 오류(RETRY_ERRORS)가 난 조각을 CHUNK_RETRIES번 다시 불러도 안 됨 → 부르는 쪽이 다시 시도한다
    그 밖의 조각 실패(시간 초과 등)는 '못 본 부분'이다.
    """
    started = time.perf_counter()

    def run(chunks: Sequence[Chunk]) -> list[JudgeResult | Exception]:
        with ThreadPoolExecutor(max(1, len(chunks))) as pool:
            futures = [pool.submit(judge, c.problem, client=client, model=model, recency_rule=recency_rule,
                                   materials=materials)
                       for c in chunks]
        results: list[JudgeResult | Exception] = []
        for future in futures:
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 — 조각 하나의 실패는 다시 부르거나 '못 본 부분'으로 처리한다
                results.append(exc)
        return results

    outcomes = run(plan.chunks)
    for attempt in range(1, CHUNK_RETRIES + 1):
        again = [i for i, r in enumerate(outcomes) if _retryable(r)]
        if not again:
            break
        time.sleep(RETRY_WAIT_SECONDS * attempt)
        for i, result in zip(again, run([plan.chunks[i] for i in again]), strict=True):
            outcomes[i] = result
    if retry := [r for r in outcomes if _retryable(r)]:
        raise retry[0]
    done = [(c, r) for c, r in zip(plan.chunks, outcomes, strict=True) if isinstance(r, JudgeResult)]
    if not done:
        raise next(r for r in outcomes if isinstance(r, Exception))

    failed_rows = sum(len(c.problem["changes"]) for c, r in zip(plan.chunks, outcomes, strict=True)
                      if isinstance(r, Exception))
    unseen = plan.omitted_changes + plan.truncated_cells + failed_rows
    teams = [team["team_id"] for team in done[0][0].problem["teams"]]
    merged = [_merge([(c.offset, _judgment(r, team_id)) for c, r in done]) for team_id in teams]
    truncated_ids = tuple(j.team_id for j in merged if unseen and not j.affected)
    if unseen:
        merged = [_unseen(j, unseen) if j.team_id in truncated_ids else j for j in merged]

    # 합친 change_nos는 전체 기준 번호다 → 번호마다 그 행의 위치를 같이 남긴다 (근거 화면·로그에서 어느 행인지 보이게)
    locations = {c.offset + change["no"]: change["location"] for c, _ in done for change in c.problem["changes"]}
    cited = sorted({no for j in merged for no in j.evidence.change_nos})

    first = done[0][1]
    return replace(
        first,
        output=JudgeOutput(teams=merged),
        calls=sum(r.calls for _, r in done),
        latency_ms=round((time.perf_counter() - started) * 1000),   # 동시 호출이라 가장 긴 조각만큼
        input_tokens=sum(r.input_tokens for _, r in done),
        output_tokens=sum(r.output_tokens for _, r in done),
        fallback_team_ids=tuple(t for t in teams if any(t in r.fallback_team_ids for _, r in done)),
        raw_outputs=tuple(o for _, r in done for o in r.raw_outputs),
        chunks=len(plan.chunks),
        unseen_changes=unseen,
        truncated_team_ids=truncated_ids,
        change_locations={no: locations[no] for no in cited},
    )


def _retryable(outcome: JudgeResult | Exception) -> bool:
    # 시간 초과(APITimeoutError)는 연결 오류의 하위 종류지만 다시 해도 같으므로 뺀다
    return isinstance(outcome, RETRY_ERRORS) and not isinstance(outcome, openai.APITimeoutError)


def _judgment(result: JudgeResult, team_id: int) -> TeamJudgment:
    return next(j for j in result.output.teams if j.team_id == team_id)


MORE_PARTS_REASON = " (다른 부분 {n}곳에서도 영향이 있습니다)"


def _merged_reason(reason: str, affected_parts: int) -> str:
    """영향 있음 조각이 여럿이면 대표 근거 뒤에 나머지 조각 수만 붙인다."""
    return reason + (MORE_PARTS_REASON.format(n=affected_parts - 1) if affected_parts > 1 else "")


def _merge(parts: list[tuple[int, TeamJudgment]]) -> TeamJudgment:
    """조각 판정 합치기 (계획서 '조각 결과 합치기' 표). 조각이 하나면 그대로."""
    if len(parts) == 1:
        return parts[0][1]
    affected = [j for _, j in parts if j.affected]
    pick = affected or [j for _, j in parts]
    best = max(pick, key=lambda j: CONFIDENCE_ORDER[j.confidence])
    unique = lambda items: list(dict.fromkeys(items))
    return TeamJudgment(
        team_id=best.team_id,
        evidence=Evidence(
            change_nos=unique(offset + no for offset, j in parts for no in j.evidence.change_nos),
            shared_entities=unique(e for _, j in parts for e in j.evidence.shared_entities),
            reference_path=best.evidence.reference_path,   # 입력의 경로라 조각마다 같다
        ),
        # 근거는 확신도가 가장 높은 조각 하나만 쓴다. 조각 근거를 다 이으면 수백 자가 되고,
        # 확신도(가장 높은 값)와 다른 조각의 '낮은 확신' 문장이 섞여 배지와 어긋난다
        reason=_merged_reason(best.reason, len(affected)),
        affected=bool(affected),
        confidence=best.confidence,
    )


def _unseen(judgment: TeamJudgment, unseen: int) -> TeamJudgment:
    return judgment.model_copy(update={
        "affected": True, "confidence": "낮음",
        "reason": f"{judgment.reason} ({UNSEEN_REASON.format(n=unseen)})",
    })
