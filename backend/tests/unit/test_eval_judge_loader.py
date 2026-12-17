"""판정 평가 로더 테스트 — tools/eval_judge.py (load_teams·load_scenarios, 테스트계획 0단계 2번)

실제 data/docset 엑셀을 읽는다 (파싱·LLM 없음, 몇 초).
"""

import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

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


def test_check_targets_stops_on_missing_extra_duplicate_team():
    s = Scenario(
        id="X-1", set=CONTRAST, document="d", owner_team="기획", kind="", base_version="v1", file=None, group="X-1",
        gold_rows=(), labels={"QA": Label(False, False), "개발": Label(True, False), "PMO": Label(False, False)},
    )
    def problem(*names):
        return {"teams": [{"name": n} for n in names]}

    eval_judge.check_targets([(s, problem("QA", "개발"))], {"PMO"})   # 라벨의 PMO 쌍은 판정 제외 팀이라 뺀다
    with pytest.raises(eval_judge.DataError) as err:
        eval_judge.check_targets([(s, problem("QA", "품질관리", "품질관리", "PMO"))], {"PMO"})
    assert "중복 팀 ['품질관리']" in str(err.value)
    assert "문제지에 없는 팀 ['개발']" in str(err.value)
    assert "라벨에 없는 팀 ['PMO', '품질관리']" in str(err.value)   # 문제지에 판정 제외 팀이 남아 있어도 잡는다


def test_minor_check_uses_pipeline_rule_on_documents(tmp_path):
    head = tmp_path / "head.md"
    head.write_text("# 설계\n\n결재 후 배송하지 않는다.\n", encoding="utf-8")
    data = SimpleNamespace(heads={"설계서": SimpleNamespace(path=head)})
    parsed = eval_judge.Parsed(cache_dir=None)

    def check(text):
        new = tmp_path / f"new{len(list(tmp_path.iterdir()))}.md"
        new.write_text(f"# 설계\n\n{text}\n", encoding="utf-8")
        scenario = SimpleNamespace(file=new, docs=None, document="설계서", set="기존")
        return eval_judge.minor_check(data, parsed, scenario)

    assert check("결재 후 배송하지 안는다.").is_minor          # 받침 오타
    assert check("결재 후  배송하지 않는다").is_minor           # 공백·문장 부호
    assert not check("결제 후 배송하지 않는다.").is_minor       # 모음 오타는 뜻이 바뀔 수 있다
    assert not check("결재 후 배송하지 안는다. 5만원").is_minor  # 오타에 값이 섞이면 제출 전체가 판정 대상
    # 제출본 파일이 없으면(대조셋) 판단하지 않는다. --gold-diff여도 파일이 있으면 판단한다 (판정 diff와 무관)
    no_file = SimpleNamespace(file=None, docs=None, document="설계서", set="대조")
    assert eval_judge.minor_check(data, parsed, no_file) is None


def test_parse_cache_reuses_file_and_reparses_on_new_content(tmp_path, monkeypatch):
    calls, real = [], eval_judge.prepare_stored
    monkeypatch.setattr(eval_judge, "prepare_stored", lambda path, **kw: calls.append(path) or real(path, **kw))
    doc = tmp_path / "head.md"
    doc.write_text("# v3", encoding="utf-8")

    eval_judge.Parsed(cache_dir=tmp_path / "cache").stored(doc)
    eval_judge.Parsed(cache_dir=tmp_path / "cache").stored(doc)   # 새 실행: 파일 캐시에서 읽는다
    assert len(calls) == 1

    doc.write_text("# v4", encoding="utf-8")                       # 내용이 바뀌면 키가 달라져 다시 파싱
    eval_judge.Parsed(cache_dir=tmp_path / "cache").stored(doc)
    assert len(calls) == 2


def test_pmo_is_marked_judge_excluded():
    teams, _ = eval_judge.load_teams("A")
    assert [t.name for t in teams if t.judge_excluded] == ["PMO"]


def test_docs_at_sees_only_versions_before_request_date():
    def doc(version):
        return eval_judge.HeadDoc("요구사항정의서", Path(f"{version}.xlsx"), "기획", False, version)

    history = {"요구사항정의서": [("2026-10-06", doc("v1")), ("2026-10-27", doc("v2"))],
               "테스트케이스_결과서": [("2026-10-27", doc("v1"))]}
    assert eval_judge._docs_at(history, "2026-10-28")["요구사항정의서"].version == "v2"
    same_day = eval_judge._docs_at(history, "2026-10-27")     # 같은 날 반영된 버전은 못 본다
    assert same_day["요구사항정의서"].version == "v1"
    assert "테스트케이스_결과서" not in same_day                 # 그때 아직 없던 문서는 뺀다


def test_rule_baseline_uses_shared_entity_or_reference_distance():
    team = lambda shared, distance: {"name": "QA", "shared_entities": [{"id": "SFR-1"}] if shared else [],
                                     "reference_distance": distance}
    problem = {"teams": [team(True, None) | {"name": "a"}, team(False, 2) | {"name": "b"},
                         team(False, 3) | {"name": "c"}, team(False, None) | {"name": "d"}]}
    verdicts = lambda method, cut: {n: v for n, (v, _) in eval_judge.baseline_once(problem, method, cut)["verdicts"].items()}
    assert verdicts("rule", 2) == {"a": True, "b": True, "c": False, "d": False}
    assert verdicts("rule", 0) == {"a": True, "b": False, "c": False, "d": False}   # 공유 엔티티만
    assert verdicts("all", 0) == dict.fromkeys("abcd", True)                         # 전체 발송

    pairs = [{"label": True, "shared": False, "distance": 3, "boundary": False},
             {"label": False, "shared": False, "distance": 1, "boundary": False}]
    by = eval_judge.rule_by_distance(pairs)
    assert (by["거리 1"]["tp"], by["거리 1"]["fp"]) == (0, 1)
    assert (by["연결만 있으면"]["tp"], by["연결만 있으면"]["fp"]) == (1, 1)
