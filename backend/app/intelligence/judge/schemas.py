"""영향 팀 판정 출력 스키마 (IMP-02)

LLM이 채워야 하는 답안지 양식이다. OpenAI Responses API의 구조화 출력(text_format)으로 넘기면
LLM은 이 양식을 벗어나 답할 수 없다. 받은 결과는 제출자 화면(기본 체크)·알림 근거·추론 로그에 그대로 쓰고,
양식이 확정되면 version_team_impact 의 ai_* 컬럼이 된다.

작성 규칙
1. 필드 순서 = LLM이 쓰는 순서다. 근거 → 이유 → 결론 순으로 두어 근거를 먼저 모은 뒤 판정하게 한다.
2. 모든 필드는 필수이고 기본값을 두지 않는다 (구조화 출력 strict 모드 규칙). 해당 없으면 빈 배열.
3. Field description 은 JSON 스키마에 실려 LLM에게 그대로 보인다. LLM이 읽을 지시문으로 쓴다.
4. 판정 기준(무엇이 "영향 있음"인가)은 여기가 아니라 시스템 프롬프트에 둔다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Confidence = Literal["높음", "중간", "낮음"]




class Evidence(BaseModel):
    """판정 근거. 문제지(build_judge_input 결과)에 있는 정보만 옮겨 적는다."""  # 문제지: build_judge_input() 함수가 돌려주는 데이터(dict)

    change_nos: list[int] = Field(
        description="이 팀에 영향을 준 변경 번호 (문제지 changes[].no). 영향이 없으면 빈 배열."
    )
    shared_entities: list[str] = Field(
        description="판정에 쓴 공유 엔티티 (예: SFR-012, TB_ORDER). 문제지에서 이 팀의 shared_entities[].id 값만 그대로 적는다."
    )
    reference_path: list[str] = Field(
        description="바뀐 문서에서 이 팀 문서까지의 경로 (문서 이름 순서). 문제지에 경로가 있을 때만 옮겨 적고, 없으면 빈 배열."
    )
    # 수정 위치(fix_locations)는 26.12.10 팀 결정으로 뺐다. 로드맵 기능이다.


class TeamJudgment(BaseModel):
    """팀 하나에 대한 판정."""

    team_id: int = Field(description="문제지 teams[].team_id 를 그대로 적는다.")
    evidence: Evidence
    reason: str = Field(description="판정 이유를 한두 문장으로 쓴다.")
    affected: bool = Field(description="이 변경 때문에 이 팀이 자기 산출물이나 코드를 고쳐야 하면 true.")
    confidence: Confidence = Field(
        description=(
            "판정 확신도: 높음 / 중간 / 낮음. "
            "영향 없음(affected=false)을 '높음'으로 쓰려면, 이 팀 문서가 바뀐 대상(같은 데이터·화면·인터페이스·업무 흐름·일정)을 "
            "다루지 않는다는 것이 입력에서 분명해야 한다. 이 팀 문서가 같은 대상을 다루는데 바뀐 값이 본문에 적혀 있는지 "
            "입력만으로 확인할 수 없으면 '높음'으로 쓰지 않는다."
        )
    )


class JudgeOutput(BaseModel):
    """판정 결과 전체. 문제지의 팀마다 TeamJudgment 하나."""

    teams: list[TeamJudgment] = Field(description="문제지 teams 의 모든 팀을 하나도 빠뜨리지 않고 판정한다.")
