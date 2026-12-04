"""영향 팀 판정 LLM 호출 (IMP-02) 테스트.

실제 API 대신 정해 둔 답을 돌려주는 가짜 클라이언트로, 호출 뒤의 코드 검증만 확인한다.
"""

import json
from types import SimpleNamespace

from app.intelligence.judge.inputs import (
    EntityRef,
    Team,
    TeamDocument,
    build_judge_input,
)
from app.intelligence.judge.llm import FALLBACK_REASON, judge
from app.intelligence.judge.schemas import Evidence, JudgeOutput, TeamJudgment

ROWS = [{"유형": "수정", "위치": "2. 기능 요구사항 > SFR-012", "항목": "상세 설명",
         "이전 값": "50,000원 이상이면 무료", "이후 값": "70,000원 이상이면 무료"}]

PLANNING = Team(1, "업무분석·기획", documents=(TeamDocument("요구사항정의서", "기능 요구사항"),))
DESIGN = Team(2, "디자인&퍼블리싱", "UI 가이드", ("화면 퍼블리싱",))
ORDER = Team(4, "주문·결제 업무개발", "주문·결제 API", ("주문·결제",), (
    TeamDocument("인터페이스정의서_주문결제", "주문 생성", (EntityRef("SFR-012", "IF-008 > 관련 요구사항"),)),
))
QA = Team(6, "QA", "테스트케이스", ("테스트",))


class FakeClient:
    """client.responses.parse(...) 를 흉내 낸다. 받은 입력을 기록하고 정해 둔 답을 차례로 돌려준다."""

    def __init__(self, *replies: JudgeOutput):
        self.replies = list(replies)
        self.asked_team_ids: list[list[int]] = []
        self.responses = self

    def parse(self, *, model, instructions, input, text_format):
        self.asked_team_ids.append([team["team_id"] for team in json.loads(input)["teams"]])
        usage = SimpleNamespace(input_tokens=100, output_tokens=20)
        return SimpleNamespace(output_parsed=self.replies.pop(0), usage=usage)


def evidence(**fields) -> Evidence:
    return Evidence(**({"change_nos": [], "shared_entities": [], "reference_path": [], "fix_locations": []} | fields))


def judgment(team_id: int, affected: bool, **evidence_fields) -> TeamJudgment:
    return TeamJudgment(team_id=team_id, evidence=evidence(**evidence_fields), reason="이유", affected=affected,
                        confidence="높음")


def problem():
    return build_judge_input(document_name="요구사항정의서", owner_team=PLANNING, rows=ROWS,
                             teams=[PLANNING, DESIGN, ORDER, QA])


def test_판정할_팀이_없으면_LLM을_부르지_않는다():
    client = FakeClient()
    empty = build_judge_input(document_name="요구사항정의서", owner_team=PLANNING, rows=ROWS, teams=[PLANNING])

    result = judge(empty, client=client, model="test")

    assert (result.output.teams, result.calls, client.asked_team_ids) == ([], 0, [])


def test_답을_코드로_검증하고_빠진_팀만_다시_묻고_끝내_빠지면_영향_있음으로_채운다():
    first = JudgeOutput(teams=[
        judgment(4, True, change_nos=[1, 9], shared_entities=["SFR-012", "IF-999"],
                 reference_path=["지어낸 경로"], fix_locations=["인터페이스정의서_주문결제 > IF-008"]),
        judgment(2, False, fix_locations=["UI가이드 > 어딘가"]),   # 위치를 짚을 재료가 없는 팀
        judgment(99, True),                                         # 입력에 없는 팀
        judgment(4, False),                                         # 같은 팀 중복
    ])                                                              # QA(6)는 빠짐
    client = FakeClient(first, JudgeOutput(teams=[]))               # 다시 물어도 QA 빠짐

    result = judge(problem(), client=client, model="test")
    design, order, qa = result.output.teams                         # 문제지의 팀 순서 그대로

    assert client.asked_team_ids == [[2, 4, 6], [6]]                # 두 번째는 빠진 팀만
    assert [t.team_id for t in result.output.teams] == [2, 4, 6]
    assert order.affected and order.evidence == evidence(
        change_nos=[1], shared_entities=["SFR-012"], fix_locations=["인터페이스정의서_주문결제 > IF-008"])
    assert design.evidence.fix_locations == []
    assert (qa.team_id, qa.affected, qa.confidence, qa.reason) == (6, True, "낮음", FALLBACK_REASON)
    assert (result.calls, result.input_tokens, result.output_tokens, result.fallback_team_ids) == (2, 200, 40, (6,))
    assert result.raw_outputs == (first, JudgeOutput(teams=[]))      # 원본 답은 검증 전 그대로 남는다
