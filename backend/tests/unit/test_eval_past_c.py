"""C 기록 켬 시간 순서 실행 테스트 — tools/eval_past_c.py (테스트계획 14장). 파일·LLM 없음."""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from eval_judge import REAL, Label, PastRecord, Scenario
from eval_past_c import half_scores, new_records, visible

from app.intelligence.judge.inputs import PastDecision

CHANGES = [{"no": 1, "location": "1장", "item": "길이", "before": "8자", "after": "10자", "ids": ["SFR-101"]},
           {"no": 2, "location": "2장", "item": "한도", "before": "5만", "after": "7만", "ids": []}]


def scenario() -> Scenario:
    labels = {"가": Label(True, False), "나": Label(False, False), "다": Label(True, False), "PMO": Label(False, False)}
    return Scenario("CHG-C-010", REAL, "경비규정", "기획", "실제 변경(승인)", "v1", None, "G1", (), labels, as_of="2026-04-02 10:00")


def test_records_follow_verdict_errors_and_cite_the_judged_row() -> None:
    # 가: 놓침 → '추가'(근거 없음 → 첫 행), 나: 과잉 → '제외'(근거 2번 행), 다: 맞음, PMO: 판정 제외 팀
    r = {"error": None, "verdicts": {"가": (False, "높음"), "나": (True, "중간"), "다": (True, "높음"), "PMO": (True, "높음")},
         "cited": {"나": [2], "다": [1]}}
    records = {rec.team: rec.decision for rec in new_records(scenario(), {"changes": CHANGES}, r, {"PMO"})}
    assert set(records) == {"가", "나"}
    assert (records["가"].action, records["가"].change) == ("추가", "1장 길이: 10자")
    assert (records["나"].action, records["나"].change) == ("제외", "2장 한도: 7만")


def test_missing_team_counts_as_affected_and_failed_call_leaves_nothing() -> None:
    r = {"error": None, "verdicts": {"가": (True, "높음"), "다": (True, "높음")}, "cited": {"나": [9]}}   # 나: 답 없음, 번호 범위 밖
    (record,) = new_records(scenario(), {"changes": CHANGES}, r, {"PMO"})
    assert (record.team, record.decision.action, record.decision.change) == ("나", "제외", "1장 길이: 10자")
    assert new_records(scenario(), {"changes": CHANGES}, {"error": "timeout", "verdicts": {}}, set()) == []


def test_all_outcomes_keep_correct_verdicts_with_ids() -> None:
    # 수정 3: 맞힌 팀(다)도 '있음-AI맞음'으로 남고, 모든 기록에 바뀐 행의 ID가 붙는다
    r = {"error": None, "verdicts": {"가": (False, "높음"), "나": (True, "중간"), "다": (True, "높음")},
         "cited": {"나": [2], "다": [1]}}
    records = {rec.team: rec.decision for rec in new_records(scenario(), {"changes": CHANGES}, r, {"PMO"}, True)}
    assert {team: d.action for team, d in records.items()} == {"가": "추가", "나": "제외", "다": "있음-AI맞음"}
    assert records["다"].change == "1장 길이: 10자" and records["다"].ids == ("SFR-101",)
    r["verdicts"]["나"] = (False, "높음")
    assert new_records(scenario(), {"changes": CHANGES}, r, {"PMO"}, True)[1].decision.action == "없음-AI맞음"


def test_only_earlier_days_are_visible_with_days_ago() -> None:
    rec = PastRecord("CHG-C-001", "가", PastDecision("경비규정", "x", "추가", "승인권자", 0))
    stream = [(date(2026, 4, 1), rec), (date(2026, 4, 2), rec)]
    seen = visible(stream, date(2026, 4, 2))
    assert [r.decision.days_ago for r in seen] == [1]   # 같은 날 기록은 못 본다
    assert visible(stream, date(2026, 4, 1)) == []


def test_half_scores_split_by_time_order() -> None:
    pairs = [{"scenario": s, "label": True, "pred": pred, "boundary": False}
             for s, pred in (("a", True), ("b", True), ("c", False), ("d", False))]
    halves = half_scores(pairs, ["a", "b", "c", "d"])
    assert halves["split_at"] == "c"
    assert (halves["front"]["all"]["recall"], halves["back"]["all"]["recall"]) == (1.0, 0.0)


def test_judge_once_cites_whole_document_numbers_after_split(monkeypatch) -> None:
    from eval_judge import judge_once
    from test_judge_split import ORDER, QA, FakeClient, build, row

    from app.intelligence.judge import split

    rows = [row("1. 회원", i) for i in range(1, 4)] + [row("2. 주문", 90), row("2. 주문", 91)]
    base = split.estimate_tokens(build([]))
    monkeypatch.setattr(split, "CHUNK_TOKENS", base + (split.estimate_tokens(build([rows[0]])) - base) * 3 + 5)
    plan = split.plan_chunks(rows, build)
    r = judge_once(plan, {2: ORDER, 3: QA}, FakeClient(), "test", "")
    assert len(plan.chunks) == 2 and r["error"] is None
    assert r["cited"] == {ORDER.name: [4], QA.name: []}   # 둘째 조각의 1번 = 전체 4번 행 (SFR-090)
