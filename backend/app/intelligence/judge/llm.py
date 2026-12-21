"""영향 팀 판정 LLM 호출 (IMP-02)

judge(문제지) → 팀별 판정. 순서는 다음과 같다.
    1. 판정할 팀이 없으면 LLM을 부르지 않는다 ('팀 내부' 문서, 소유 팀만 있는 프로젝트)
    2. LLM 호출: OpenAI Responses API + 구조화 출력으로 답안지 양식(JudgeOutput)을 강제한다
    3. LLM 검증 후 다시 코드로 검증: 입력에 없는 팀·중복 팀을 버리고, 입력에 없는 근거(변경 번호·엔티티·경로)를 지운다
    4. 답에서 빠진 팀은 그 팀들만 한 번 더 묻는다
    5. 그래도 빠진 팀은 '영향 있음 · 확신도 낮음'으로 채운다 (놓치는 것보다 괜한 알림이 낫다, 기획서 6-5)

지키는 규칙
- DB를 모른다. 결과 저장(작업 큐·DB·추론 로그)은 부르는 쪽이 한다.
- OpenAI 클라이언트는 부르는 쪽이 만들어 넘긴다. API 키·타임아웃은 거기서 정하고, 테스트에서는 가짜 클라이언트를 넣는다.
- API 오류(인증·네트워크·타임아웃)는 잡지 않고 그대로 올린다. 실패를 '영향 있음'으로 덮으면 실험 결과가 오염된다.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from openai import OpenAI

from app.intelligence.judge.materials import OFF, Materials
from app.intelligence.judge.schemas import Evidence, JudgeOutput, TeamJudgment
from app.intelligence.prompts.judge import PROMPT_VERSION, build_system_prompt

MAX_CALLS = 2  # 첫 호출 + 빠진 팀 재요청 1번
FALLBACK_REASON = "판정 응답에서 빠진 팀이라 놓치지 않도록 영향 있음으로 두었습니다. 직접 확인이 필요합니다."


@dataclass(frozen=True)
class JudgeResult:
    """판정 결과와, 실험 결과·추론 로그에 함께 남길 정보."""

    output: JudgeOutput                       # 문제지의 팀 순서 그대로, 팀마다 판정 하나
    model: str
    prompt_version: str                       # 사람이 붙인 프롬프트 이름 (예: judge_v1)
    prompt_hash: str                          # 프롬프트·출력 양식 글의 지문. 버전을 안 올리고 고쳐도 결과가 섞이지 않는다. 프롬프트나 답안지 양식 글이 한 글자라도 바뀌면 지문이 자동으로 달라진다
    recency_rule: bool                        # 과거 기록 최신성 지시를 켰는지(시간 가중치 지시 켬/끔)
    calls: int                                # LLM 호출 횟수 (0: 판정할 팀 없음, 2: 빠진 팀 재요청)
    latency_ms: int                           # 호출에 걸린 시간 합계
    input_tokens: int
    output_tokens: int
    fallback_team_ids: tuple[int, ...] = ()   # 두 번 물어도 빠져서 규칙으로 채운 팀
    raw_outputs: tuple[JudgeOutput, ...] = () # 호출마다 LLM이 답한 그대로 (코드 검증 전). output 과 비교하면 무엇을 고쳤는지 보인다
    # 분할 판정 (judge/split.py). judge() 한 번이면 1조각·못 본 부분 없음
    chunks: int = 1                           # 문제지를 나눈 조각 수
    unseen_changes: int = 0                   # 못 본 행 수 (조각 수 초과·조각 실패·칸 잘림)
    truncated_team_ids: tuple[int, ...] = ()  # 못 본 부분이 있어 '영향 없음'을 '영향 있음·낮음'으로 바꾼 팀
    change_locations: Mapping[int, str] = field(default_factory=dict)  # 근거에 쓴 변경 번호(전체 기준) → 그 행의 위치


def judge(
    problem: dict, *, client: OpenAI, model: str, recency_rule: bool = False, materials: Materials = OFF,
) -> JudgeResult:
    """문제지(build_judge_input 결과)를 받아 팀별 영향 여부를 판정한다.

    materials: 문제지를 만들 때 켠 5단계 새 재료. 같은 값을 넘겨야 프롬프트에 그 칸을 읽는 문장이 붙는다.
    """
    instructions = build_system_prompt(recency_rule=recency_rule, materials=materials)
    teams = problem["teams"]
    valid_change_nos = {change["no"] for change in problem["changes"]}

    judged: dict[int, TeamJudgment] = {}
    raw_outputs: list[JudgeOutput] = []
    pending = teams
    calls = input_tokens = output_tokens = 0
    started = time.perf_counter()

    while pending and calls < MAX_CALLS:
        response = client.responses.parse(
            model=model,
            instructions=instructions,
            input=json.dumps({**problem, "teams": pending}, ensure_ascii=False),
            text_format=JudgeOutput,
        )
        calls += 1
        if response.usage:
            input_tokens += response.usage.input_tokens
            output_tokens += response.usage.output_tokens

        # 거절 등으로 파싱된 답이 없으면 빈 답으로 보고, 아래에서 빠진 팀으로 처리한다.
        output = response.output_parsed or JudgeOutput(teams=[])
        raw_outputs.append(output)
        judged.update(_keep_valid(output, pending, valid_change_nos))
        pending = [team for team in teams if team["team_id"] not in judged]

    fallback_team_ids = tuple(team["team_id"] for team in pending)
    judged.update({team_id: _fallback(team_id) for team_id in fallback_team_ids})

    return JudgeResult(
        output=JudgeOutput(teams=[judged[team["team_id"]] for team in teams]),
        model=model,
        prompt_version=PROMPT_VERSION,
        prompt_hash=_fingerprint(instructions),
        recency_rule=recency_rule,
        calls=calls,
        latency_ms=round((time.perf_counter() - started) * 1000),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        fallback_team_ids=fallback_team_ids,
        raw_outputs=tuple(raw_outputs),
    )


def _keep_valid(output: JudgeOutput, asked_teams: list[dict], valid_change_nos: set[int]) -> dict[int, TeamJudgment]:
    """물어본 팀의 판정만 남기고, 근거는 입력에 있는 것만 남긴다."""
    teams_by_id = {team["team_id"]: team for team in asked_teams}
    kept: dict[int, TeamJudgment] = {}

    for judgment in output.teams:
        team = teams_by_id.get(judgment.team_id)
        if team is None or judgment.team_id in kept:  # 입력에 없는 팀, 같은 팀이 두 번 → 버린다
            continue
        evidence = _keep_valid_evidence(judgment.evidence, team, valid_change_nos)
        kept[judgment.team_id] = judgment.model_copy(update={"evidence": evidence})

    return kept


def _keep_valid_evidence(evidence: Evidence, team: dict, valid_change_nos: set[int]) -> Evidence:
    """LLM이 적은 근거 중 문제지에 실제로 있는 것만 남긴다 (지어낸 근거가 화면에 나가지 않게)."""
    entity_ids = {entity["id"] for entity in team["shared_entities"]}

    return Evidence(
        change_nos=[no for no in evidence.change_nos if no in valid_change_nos],
        shared_entities=[entity for entity in evidence.shared_entities if entity in entity_ids],
        reference_path=list(team["reference_path"]),  # 입력의 경로를 그대로 쓴다. LLM이 옮겨 적은 값은 쓰지 않는다
    )


def _fallback(team_id: int) -> TeamJudgment:
    """답에서 끝내 빠진 팀. 누락보다 과잉 알림 쪽으로 실패한다."""
    return TeamJudgment(
        team_id=team_id,
        evidence=Evidence(change_nos=[], shared_entities=[], reference_path=[]),
        reason=FALLBACK_REASON,
        affected=True,
        confidence="낮음",
    )


def _fingerprint(instructions: str) -> str:
    """프롬프트와 출력 양식(칸 설명도 LLM이 읽는 지시문이기 때문에 출력 양식까지 보냄)을 합친 글의 짧은 지문."""
    schema = json.dumps(JudgeOutput.model_json_schema(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256((instructions + schema).encode("utf-8")).hexdigest()[:8]

# 이번에 LLM한테 보낸 지시문이 정확히 어떤 글이었는지 8글자로 만드는 해시번호(지문) (ex. 'a3f9c21e')
# 같은 글이면 항상 같은 결과가 나오고 한 글자만 달라도 완전히 다른 결과가 나온다.
