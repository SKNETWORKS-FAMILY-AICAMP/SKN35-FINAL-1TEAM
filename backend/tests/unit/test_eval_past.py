"""재료 7 과거 기록 실험 코드 테스트 — tools/eval_judge.py --past-from (테스트계획 14장). 파일·LLM 없음."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from eval_judge import (
    BASE,
    REAL,
    SUPPLEMENTED,
    Dataset,
    Label,
    Scenario,
    TeamInfo,
    earlier_records,
    load_past_records,
)

TEAMS = [TeamInfo(1, "가", "", ()), TeamInfo(2, "나", "", ()), TeamInfo(9, "PMO", "", (), judge_excluded=True)]
ROWS = ({"위치": "1장", "항목": "길이", "이전 값": "8자", "이후 값": "10자"},
        {"위치": "2장", "항목": "배송비", "이전 값": "5만", "이후 값": "7만"})


def scenario(sid: str, set_: str, as_of: str = "") -> Scenario:
    labels = {"가": Label(True, False), "나": Label(False, False), "PMO": Label(True, False)}
    return Scenario(sid, set_, "요구사항정의서", "기획", "값 변경", "v1", None, sid, ROWS, labels, as_of=as_of)


def write_run(tmp: Path, pairs: list[tuple[str, str, bool, list[bool]]], cited: dict[tuple[str, int], list[int]]) -> Path:
    tmp.mkdir()
    lines = [{"scenario": s, "team": t, "label": label, "pred": pred, "repeat": k}
             for s, t, label, preds in pairs for k, pred in enumerate(preds)]
    (tmp / "pairs.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")
    calls = [{"scenario": s, "raw_outputs": [{"teams": [{"team_id": tid, "affected": True, "evidence": {"change_nos": nos}}]}]}
             for (s, tid), nos in cited.items()]
    (tmp / "calls.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in calls), encoding="utf-8")
    return tmp


def test_records_are_majority_disagreements_with_operational_change_text(tmp_path):
    data = Dataset("A", TEAMS, {}, [scenario("S1", BASE)])
    run = write_run(tmp_path / "run", [
        ("S1", "가", True, [False, False, True]),    # 놓침 (다수결 없음) → 추가, 첫 변경 행
        ("S1", "나", False, [True, True, False]),    # 과잉 → 제외, 판정이 근거로 든 2번 행
        ("S1", "PMO", True, [False, False, False]),  # 판정 제외 팀은 기록을 만들지 않는다
    ], {("S1", 2): [2]})
    records = load_past_records([run], data, {"PMO"})["S1"]
    assert [(r.team, r.decision.action, r.decision.change) for r in records] == [
        ("가", "추가", "1장 길이: 10자"), ("나", "제외", "2장 배송비: 7만")]


def test_only_earlier_changes_are_seen():
    data = Dataset("A", TEAMS, {}, [
        scenario("S1", BASE), scenario("S2", SUPPLEMENTED), scenario("S3", BASE),
        scenario("C1", REAL, "2026-11-01"), scenario("C2", REAL, "2026-11-05"), scenario("C3", REAL, "2026-11-05"),
    ])
    from eval_judge import PastDecision, PastRecord
    records = {sid: [PastRecord(sid, "가", PastDecision("문서", sid, "추가", "승인권자", 0))]
               for sid in ("S1", "S2", "S3", "C1", "C2", "C3")}
    seen = lambda sid: [(r.scenario, r.decision.days_ago) for r in earlier_records(data, data.scenarios[[s.id for s in data.scenarios].index(sid)], records)]
    assert seen("S3") == [("S1", 2), ("S2", 1)]        # 시나리오: 번호 순, 한 칸 = 1일, 실제 변경은 섞지 않음
    assert seen("S1") == []
    assert seen("C3") == [("C1", 4)]                   # 같은 날(C2)은 못 본다
    assert seen("C1") == []
