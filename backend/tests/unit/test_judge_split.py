"""입력 크기 상한과 분할 (judge/split.py) 테스트. 실제 API 대신 문제지를 보고 답을 정하는 가짜 클라이언트를 쓴다."""

import json
from functools import partial
from types import SimpleNamespace

import pytest

from app.intelligence.judge import split
from app.intelligence.judge.inputs import (
    EntityRef,
    Team,
    TeamDocument,
    build_judge_input,
)
from app.intelligence.judge.schemas import Evidence, JudgeOutput, TeamJudgment

OWNER = Team(1, "업무분석·기획")
ORDER = Team(2, "주문·결제 업무개발", documents=(TeamDocument("인터페이스정의서", "주문", (EntityRef("SFR-090"),)),))
QA = Team(3, "QA")


def row(section: str, no: int, text: str = "내용") -> dict:
    return {"유형": "추가", "위치": f"{section} > SFR-{no:03d}", "항목": "설명", "이전 값": "", "이후 값": text}


def build(rows):
    return build_judge_input(document_name="요구사항정의서", owner_team=OWNER, rows=rows, teams=[OWNER, ORDER, QA])


class FakeClient:
    """'SFR-090'이 들어 있는 조각에서만 주문팀이 영향 있음. fail에 든 SFR이 보이는 조각은 오류."""

    def __init__(self, fail: str = ""):
        self.fail = fail
        self.responses = self

    def parse(self, *, model, instructions, input, text_format):
        problem = json.loads(input)
        if self.fail and self.fail in input:
            raise TimeoutError("조각 시간 초과")
        hit = [c["no"] for c in problem["changes"] if "SFR-090" in c["location"]]
        teams = [TeamJudgment(team_id=t["team_id"], reason=f"조각 {problem['changes'][0]['location']}",
                              evidence=Evidence(change_nos=hit if t["team_id"] == 2 else [], shared_entities=[],
                                                reference_path=[]),
                              affected=t["team_id"] == 2 and bool(hit), confidence="높음")
                 for t in problem["teams"]]
        return SimpleNamespace(output_parsed=JudgeOutput(teams=teams), usage=SimpleNamespace(input_tokens=10, output_tokens=2))


def test_칸_값_줄이기는_바뀐_곳_주변만_남긴다():
    before = "가" * 100 + "5회" + "나" * 100
    after = "가" * 100 + "3회" + "나" * 100

    b, a, cut = split.shorten(before, after)

    # 바뀐 글자는 '5'→'3' 하나. 그 앞뒤 40자('회'도 공통 부분이라 뒤 40자에 든다)
    assert (b, a, cut) == ("…" + "가" * 40 + "5회" + "나" * 39 + "…", "…" + "가" * 40 + "3회" + "나" * 39 + "…", False)
    assert split.shorten("짧은 값", "짧은 글") == ("짧은 값", "짧은 글", False)   # 짧으면 그대로
    assert split.shorten("", "다" * 1500) == ("", "다" * 1000, True)            # 새 문서: 상한만, 잘린 칸으로 센다


def test_작으면_한_조각이고_judge_한_번과_같다():
    plan = split.plan_chunks([row("1. 기능", 1)], build)

    result = split.judge_plan(plan, client=FakeClient(), model="test")

    assert (len(plan.chunks), plan.omitted_changes, result.chunks, result.calls) == (1, 0, 1, 1)
    assert [j.affected for j in result.output.teams] == [False, False]


def test_상한을_넘으면_절_단위로_나누고_번호를_전체_기준으로_합친다(monkeypatch):
    rows = [row("1. 회원", i) for i in range(1, 4)] + [row("2. 주문", 90), row("2. 주문", 91)]
    base = split.estimate_tokens(build([]))
    per_row = split.estimate_tokens(build([rows[0]])) - base
    monkeypatch.setattr(split, "CHUNK_TOKENS", base + per_row * 3 + 5)   # 한 조각에 3행

    plan = split.plan_chunks(rows, build)
    result = split.judge_plan(plan, client=FakeClient(), model="test")
    order, qa = result.output.teams

    # 절을 쪼개지 않는다: 1절 3행 / 2절 2행
    assert [[c["location"] for c in chunk.problem["changes"]] for chunk in plan.chunks] == [
        ["1. 회원 > SFR-001", "1. 회원 > SFR-002", "1. 회원 > SFR-003"], ["2. 주문 > SFR-090", "2. 주문 > SFR-091"]]
    assert (order.affected, order.evidence.change_nos, order.reason) == (True, [4], "조각 2. 주문 > SFR-090")
    assert result.change_locations == {4: "2. 주문 > SFR-090"}            # 전체 번호 → 그 행의 위치
    assert all("truncated" not in c.problem for c in plan.chunks)       # 다 봤으면 문제지 모양은 그대로
    assert (qa.affected, result.chunks, result.calls, result.input_tokens, result.truncated_team_ids) == (
        False, 2, 2, 20, ())
    # 공유 엔티티는 조각마다 그 조각 행으로 계산된다
    assert [len(c.problem["teams"][0]["shared_entities"]) for c in plan.chunks] == [0, 1]


def test_못_본_부분이_있으면_영향_없음을_영향_있음_낮음으로_바꾼다(monkeypatch):
    rows = [row(f"{i}. 절", i) for i in range(1, 5)] + [row("9. 주문", 90)]
    base = split.estimate_tokens(build([]))
    per_row = split.estimate_tokens(build([rows[0]])) - base
    monkeypatch.setattr(split, "CHUNK_TOKENS", base + per_row + 5)   # 한 조각에 1행
    monkeypatch.setattr(split, "MAX_CHUNKS", 3)

    plan = split.plan_chunks(rows, build)
    result = split.judge_plan(plan, client=FakeClient(fail="SFR-002"), model="test")
    order, qa = result.output.teams

    assert (len(plan.chunks), plan.omitted_changes) == (3, 2)               # SFR-090이 있는 행도 못 봤다
    assert {(c.problem["truncated"], c.problem["omitted_changes"]) for c in plan.chunks} == {(True, 2)}
    assert result.unseen_changes == 3                                       # 넘친 2행 + 실패한 조각 1행
    assert [(j.affected, j.confidence) for j in (order, qa)] == [(True, "낮음"), (True, "낮음")]
    assert "내용 3건을 보지 못해" in qa.reason
    assert result.truncated_team_ids == (2, 3)


def test_조각이_모두_실패하면_오류를_올린다():
    plan = split.plan_chunks([row("1. 기능", 1)], build)

    with pytest.raises(TimeoutError):
        split.judge_plan(plan, client=FakeClient(fail="SFR-001"), model="test")


def test_노이즈_행은_조각에서도_빠진다():
    plan = split.plan_chunks([row("1. 기능", 1), {**row("1. 기능", 2), "노이즈": True}], partial(build))

    assert [c["no"] for c in plan.chunks[0].problem["changes"]] == [1]
