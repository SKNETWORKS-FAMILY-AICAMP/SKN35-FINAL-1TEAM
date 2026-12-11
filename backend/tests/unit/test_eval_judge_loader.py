"""판정 평가 로더 테스트 — tools/eval_judge.py (load_teams·load_scenarios, 테스트계획 0단계 2번)

실제 data/docset 엑셀을 읽는다 (파싱·LLM 없음, 몇 초).
"""

import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import eval_judge
from eval_judge import CONTRAST, HeadDoc, Label, Scenario, TeamInfo


@pytest.mark.parametrize(("project", "sets", "pairs"), [
    # 쌍 = 기존 × 6팀(PMO 포함) + 보강·대조셋 × 5팀(PMO 제외) / B는 팀이 하나 적다
    ("A", {"기존": 75, "보강": 9, "대조셋": 4}, 75 * 6 + (9 + 4) * 5),
    ("B", {"기존": 60, "보강": 16, "대조셋": 4}, 60 * 5 + (16 + 4) * 4),
])
def test_real_data_loads_every_set(project, sets, pairs):
    data = eval_judge.load_dataset(project)
    assert Counter(s.set for s in data.scenarios) == sets
    assert sum(len(s.labels) for s in data.scenarios) == pairs
    assert all(s.gold_rows for s in data.scenarios)
    assert all((s.file is None) == (s.set == CONTRAST) for s in data.scenarios)


def test_groups_come_from_the_group_sheet():
    by_id = {s.id: s for p in "AB" for s in eval_judge.load_dataset(p).scenarios}
    assert by_id["TR-A-007"].group == by_id["CA-01"].group == "G-A-05"   # 대조셋과 같은 사건
    assert by_id["TR-A-001"].group == by_id["TR-B-001"].group == "G-X-01"  # 프로젝트를 넘는 그룹
    assert by_id["TR-A-002"].group == "TR-A-002"                          # 묶이지 않은 변경은 혼자서 한 그룹


def test_check_reports_every_mismatch():
    teams = [TeamInfo(1, "기획", "", ()), TeamInfo(2, "QA", "", ())]
    heads = {"요구사항정의서": HeadDoc("요구사항정의서", Path("req.xlsx"), "기획", False, "v3")}
    good = Scenario(
        id="X-1", set=CONTRAST, document="요구사항정의서", owner_team="기획", kind="", base_version="v3",
        file=None, group="G-1", gold_rows=({"구분": "수정"},), labels={"QA": Label(True, False)},
    )
    header = {"expected_affected": 1, "group_column": "G-1"}
    assert eval_judge._check([good], [header], teams, heads, {"X-1": "G-1"}) == []

    bad = replace(good, base_version="v2", labels={"기획": Label(True, False), "품질관리": Label(False, False)})
    problems = eval_judge._check([bad], [header], teams, heads, {})
    assert any("기준 버전 v2" in p for p in problems)
    assert any("인원풀에 없는 팀 이름: ['품질관리']" in p for p in problems)
    assert any("소유 팀에 라벨" in p for p in problems)
    assert any("그룹 ID 'G-1'" in p for p in problems)
    assert not any("영향 있음 팀 수" in p for p in problems)  # 1 = 1 (기획 쪽 라벨 1개)
