"""판정기 개선 수정 1·2·3 (판정기_개선방향.md, 26.12.28). 끄면 v_final과 같아야 한다."""

from dataclasses import replace

import pytest

from app.intelligence.judge import materials as m
from app.intelligence.judge.inputs import (
    EntityRef,
    PastDecision,
    Team,
    TeamDocument,
    TeamSignals,
    build_judge_input,
    past_action,
    past_affected,
    pick_past_decisions,
)
from app.intelligence.prompts import judge as prompts
from app.intelligence.prompts.judge import build_system_prompt
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument

COLUMNS = ("테이블 ID", "컬럼", "설명")


def _row(row: int, *cells: str) -> Block:
    return Block(BlockKind.TABLE_ROW, Location(sheet="컬럼", row=row), " | ".join(cells),
                 table_columns=COLUMNS, table_rows=(cells,))


TEAM_DOC = ParsedDocument((
    Block(BlockKind.TABLE_HEADER, Location(sheet="컬럼", row=1), " | ".join(COLUMNS), table_columns=COLUMNS),
    _row(2, "SFR-101", "한도금액", "식대 한도 30,000원"),
    _row(3, "SFR-102", "결재자", "팀장"),
), "xlsx")


def _change(location, before="", after="", item=""):
    return {"유형": "수정", "위치": location, "항목": item, "이전 값": before, "이후 값": after}


# ───────────── 스위치·프롬프트 ─────────────

def test_switches_off_keep_v_final_prompt_and_each_switch_changes_its_sentence():
    base = build_system_prompt(materials=m.V_FINAL)
    assert build_system_prompt(materials=replace(m.V_FINAL, alert_new_values=False)) == base
    new_values = build_system_prompt(materials=replace(m.V_FINAL, alert_new_values=True))
    assert prompts._RULES["alert_history"] in base and prompts._RULES["alert_history"] not in new_values
    assert "9. 같은 결정에서 이 팀이 이미 알림을 받았거나" in new_values and "already_alerted_rows는 이번 변경 중" in new_values
    shared = build_system_prompt(materials=replace(m.V_FINAL, shared_fields=True))
    assert prompts._HIGH_CONFIDENCE in base and prompts._HIGH_CONFIDENCE_SHARED in shared
    assert "\n11. shared_entities[].changed_in_team_doc가 false" in shared   # ④ 9번·①b 10번 뒤에 붙는다
    outcomes = build_system_prompt(materials=replace(m.V_FINAL, past_outcomes=True))
    assert prompts._PAST_SECTION in base and prompts._PAST_SECTION not in outcomes
    assert "'있음-AI맞음'" in outcomes and "same_document=true인 기록이 2개 이상" in outcomes
    # 알림 이력이 없는 작업은 새 값 문장도 붙지 않는다
    assert m.for_job(m.ENABLED, False).alert_new_values is False


def test_replace_once_refuses_missing_sentence():
    with pytest.raises(ValueError):
        prompts._replace_once("abc", "없는 문장", "x")


# ───────────── 수정 1 새 값 ─────────────

def test_already_alerted_rows_are_rows_whose_new_words_the_team_already_knows():
    first = m.past_change("정책서", [_change("한도", "30,000원", "50,000원", "식대")], 5, {4: True, 6: False})
    rows = [
        _change("가이드 > 식대", "30,000원", "50,000원"),          # 1: 이미 알린 50,000원을 옮겨 적음
        {**_change("표지", "x", "y"), "노이즈": True},              # 노이즈: 번호에서 빠진다
        _change("개정 이력", "v1", "v2"),                          # 2: 새 낱말 v2
        _change("가이드 > 심야", "30,000원", "50,000원, 심야 70,000원"),   # 3: 새 값 70,000원이 섞임
        _change("가이드 > 비고", "삭제된 문장", ""),                # 4: 새 낱말 없음 → 넣지 않음
    ]
    history = m.alert_history(rows, [first])
    assert history[4].known_words >= {"50,000원"} and history[6].known_words is None   # 6팀은 알림받은 적이 없다
    assert m.already_alerted_rows(rows, history[4].known_words) == [1]
    # 소유 팀(직접 반영)도 이미 아는 값으로 본다
    assert m.alert_history(rows, [replace(first, owner=9)])[9].known_words >= {"50,000원"}


def test_already_alerted_rows_column_only_when_switch_on_and_numbered_per_problem():
    team = Team(4, "정산팀")
    history = m.AlertHistory(("50,000원",), None, None, (), known_words=frozenset({"50,000원"}))
    signals = {4: TeamSignals(alert_history=history)}
    rows = [_change("개정 이력", "v1", "v2"), _change("가이드", "30,000원", "50,000원")]

    def problem(materials, part=rows):
        return build_judge_input(document_name="d", owner_team=None, rows=part, teams=[team], signals=signals,
                                 materials=materials)["teams"][0]["alert_history"]

    on = replace(m.V_FINAL, alert_new_values=True)
    assert "already_alerted_rows" not in problem(m.V_FINAL)
    assert problem(on)["already_alerted_rows"] == [2]
    assert problem(on, rows[1:])["already_alerted_rows"] == [1]   # 조각으로 나뉘면 그 조각의 번호
    none = {4: TeamSignals(alert_history=replace(history, known_words=None))}
    assert build_judge_input(document_name="d", owner_team=None, rows=rows, teams=[team], signals=none,
                             materials=on)["teams"][0]["alert_history"]["already_alerted_rows"] is None


# ───────────── 수정 2 공유 ID의 바뀐 칸 ─────────────

def test_shared_fields_checks_changed_column_or_old_value_at_the_id_row():
    team_docs = {4: [("테이블정의서", TEAM_DOC)]}
    # 바뀐 열(한도금액)이 팀 문서 SFR-101 행의 열 → True
    assert m.shared_fields([_change("SFR-101", "30,000원", "50,000원", "한도금액")], team_docs) == {
        4: {("SFR-101", "테이블정의서"): True}}
    # 열은 다르지만 옛 값(30,000원)이 그 행에 있음 → True
    assert m.shared_fields([_change("SFR-1 SFR-101", "30,000원", "50,000원", "비고")], team_docs)[4][
        ("SFR-101", "테이블정의서")] is True
    # 바뀐 열·옛 값이 그 행에 없음 → False
    assert m.shared_fields([_change("SFR-102 > 결재", "2단계", "3단계", "단계 수")], team_docs) == {
        4: {("SFR-102", "테이블정의서"): False}}
    # 새로 생긴 행(열·옛 값 없음) → 판단할 수 없음 None
    assert m.shared_fields([_change("SFR-102", "", "새 행")], team_docs)[4][("SFR-102", "테이블정의서")] is None
    # 노이즈 행·팀 문서에 없는 ID는 보지 않는다
    assert m.shared_fields([{**_change("SFR-101", "30,000원", "x", "한도금액"), "노이즈": True}], team_docs) == {}
    assert m.shared_fields([_change("SFR-999", "a", "b", "c")], team_docs) == {}


def test_shared_fields_prefers_true_over_none_over_false():
    team_docs = {4: [("테이블정의서", TEAM_DOC)]}
    rows = [_change("SFR-102", "2단계", "3단계", "단계 수"), _change("SFR-102 > 결재자", "팀장", "본부장", "결재자")]
    assert m.shared_fields(rows, team_docs)[4][("SFR-102", "테이블정의서")] is True
    rows = [_change("SFR-102", "2단계", "3단계", "단계 수"), _change("SFR-102", "", "새 행")]
    assert m.shared_fields(rows, team_docs)[4][("SFR-102", "테이블정의서")] is None


def test_changed_in_team_doc_is_added_to_shared_entities_only_when_switch_on():
    team = Team(4, "정산팀", documents=(TeamDocument("테이블정의서", "", (EntityRef("SFR-101", "컬럼 > SFR-101"),)),))
    signals = {4: TeamSignals(shared_fields={("SFR-101", "테이블정의서"): False})}
    rows = [_change("SFR-101", "a", "b", "c")]

    def entities(materials):
        return build_judge_input(document_name="d", owner_team=None, rows=rows, teams=[team], signals=signals,
                                 materials=materials)["teams"][0]["shared_entities"]

    assert "changed_in_team_doc" not in entities(m.V_FINAL)[0]
    assert entities(replace(m.V_FINAL, shared_fields=True))[0]["changed_in_team_doc"] is False
    no_signal = build_judge_input(document_name="d", owner_team=None, rows=rows, teams=[team],
                                  materials=replace(m.V_FINAL, shared_fields=True))
    assert no_signal["teams"][0]["shared_entities"][0]["changed_in_team_doc"] is None


# ───────────── 수정 3 과거 기록 ─────────────

def test_past_action_names_all_four_outcomes():
    assert past_action(False, True) == "추가" and past_action(True, False) == "제외"
    assert past_action(True, True) == "있음-AI맞음" and past_action(False, False) == "없음-AI맞음"
    assert [past_affected(a) for a in ("추가", "제외", "있음-AI맞음", "없음-AI맞음")] == [True, False, True, False]


def test_pick_keeps_same_document_same_id_first_and_drops_low_similarity():
    same = PastDecision("정책서", "same", "없음-AI맞음", "승인권자", 10, ("IF-021",))
    other_doc = PastDecision("가이드", "other", "제외", "승인권자", 0, ("IF-021",))
    high = PastDecision("가이드", "high", "있음-AI맞음", "승인권자", 0)
    low = PastDecision("가이드", "low", "제외", "승인권자", 0)
    items = [(same, 0.1), (other_doc, 0.3), (high, 0.8), (low, 0.59)]
    picked = pick_past_decisions(items, min_similarity=0.6, document="정책서", ids=frozenset({"IF-021"}))
    assert [d.change for d in picked] == ["same", "high"]
    # 기본값은 v_final 고르기 그대로 (문턱 없음, 유사도 × 최근)
    assert [d.change for d in pick_past_decisions(items)] == ["high", "low", "other", "same"]


def test_past_entry_shows_same_document_and_shared_ids_only_when_switch_on():
    team = Team(4, "정산팀")
    decision = PastDecision("정책서", "x", "없음-AI맞음", "승인권자", 2, ("IF-021", "IF-099"))
    signals = {4: TeamSignals(past_decisions=(decision,))}
    rows = [_change("IF-021 한도", "a", "b")]

    def entry(materials):
        return build_judge_input(document_name="정책서", owner_team=None, rows=rows, teams=[team], signals=signals,
                                 materials=materials)["teams"][0]["past_decisions"][0]

    assert entry(m.V_FINAL) == {"document": "정책서", "change": "x", "action": "없음-AI맞음", "actor": "승인권자", "days_ago": 2}
    assert entry(replace(m.V_FINAL, past_outcomes=True)) == {
        "document": "정책서", "change": "x", "action": "없음-AI맞음", "actor": "승인권자", "days_ago": 2,
        "same_document": True, "shared_ids": ["IF-021"]}
