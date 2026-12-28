"""5단계 새 재료 (app/intelligence/judge/materials.py)와 켜고 끄는 스위치. 모두 끄면 v_base와 같아야 한다."""

import sys

from app.intelligence.judge import materials as m
from app.intelligence.judge.inputs import Team, TeamSignals, build_judge_input
from app.intelligence.judge.llm import _fingerprint
from app.intelligence.prompts.judge import build_system_prompt
from app.intelligence.retrieval.hybrid_search import ChunkHit
from app.pipeline.entities.references import (
    build_reference_graph,
    team_followed_documents,
)
from app.pipeline.models import Block, BlockKind, Entity, Location, ParsedDocument
from app.worker import related_paragraphs
from app.worker.related_paragraphs import top_paragraphs

COLUMNS = ("화면 ID", "화면명", "담당 개발팀")


def _row_block(row: int, *cells: str) -> Block:
    return Block(BlockKind.TABLE_ROW, Location(sheet="화면목록", row=row), " | ".join(cells),
                 table_columns=COLUMNS, table_rows=(cells,))


SCREENS = ParsedDocument((
    Block(BlockKind.TABLE_HEADER, Location(sheet="화면목록", row=1), " | ".join(COLUMNS), table_columns=COLUMNS),
    _row_block(2, "SCR-001", "주문", "프론트엔드팀"),
    _row_block(3, "SCR-002", "결제", "결제개발팀 / 프론트엔드팀"),
), "xlsx")


def _para(index: int, text: str) -> Block:
    return Block(BlockKind.PARAGRAPH, Location(index=index), text, heading_path=("2. 일정",))


SCHEDULE = ParsedDocument((
    Block(BlockKind.HEADING, Location(index=0), "2. 일정", heading_path=("2. 일정",)),
    _para(1, "통합 테스트는 2026-03-10에 시작한다."),
    _para(2, "오픈은 2026.04.01이다."),
    _para(3, "운영 이관은 2026년 9월 1일."),
), "docx")


def _change(location, before="", after="", item=""):
    return {"유형": "수정", "위치": location, "항목": item, "이전 값": before, "이후 값": after}


def test_all_off_keeps_v_base_prompt_and_problem():
    # 프롬프트 해시 8a1b6e4a = v_base (테스트계획 5단계). 재료를 모두 끄면 한 글자도 바뀌지 않는다
    assert _fingerprint(build_system_prompt()) == "8a1b6e4a"
    assert build_system_prompt(materials=m.Materials()) == build_system_prompt()
    ruled = build_system_prompt(materials=m.Materials(rule_schedule=True, rule_named=True))
    assert "8. truncated" in ruled and "\n9. 일정이 바뀐 경우" in ruled and "\n10. 바뀐 내용이나 재료에" in ruled
    assert ruled.index("10. 바뀐 내용") < ruled.index("# 확신도") and "# 추가 재료" not in ruled
    assert m.OFF == m.Materials() and m.OFF.names() == ()
    # v_final (5단계 ⑧, C·D 최종 평가): 알림 이력 없으면 해시 0c2edc66, 있으면 cd586ad2. 유사 문단 팀당 5·후보 5·청크 전체
    assert m.V_FINAL.names() == ("keyword", "schedule", "alert_history", "rule_schedule")
    assert _fingerprint(build_system_prompt(materials=m.for_job(m.V_FINAL, False))) == "0c2edc66"
    assert _fingerprint(build_system_prompt(materials=m.for_job(m.V_FINAL, True))) == "cd586ad2"
    # v_improved = v_final + 개선 수정 1·2·3 (26.12.28) = 운영: 알림 이력 없으면 8717c3fd, 있으면 b040a1d5
    assert m.ENABLED is m.V_IMPROVED
    assert m.ENABLED.names() == (*m.V_FINAL.names(), "alert_new_values", "shared_fields", "past_outcomes")
    assert m.for_job(m.ENABLED, False).names() == ("keyword", "schedule", "rule_schedule", "shared_fields", "past_outcomes")
    assert _fingerprint(build_system_prompt(materials=m.for_job(m.ENABLED, False))) == "8717c3fd"
    assert _fingerprint(build_system_prompt(materials=m.for_job(m.ENABLED, True))) == "b040a1d5"
    assert (related_paragraphs.PER_TEAM, related_paragraphs.PER_QUERY, related_paragraphs.TEXT_CHARS) == (5, 5, sys.maxsize)
    on = build_system_prompt(materials=m.Materials(context=True))
    assert on.startswith(build_system_prompt()) and "# 추가 재료" in on and "context" in on

    team = Team(1, "결제개발팀", "결제", (), ())
    signals = {1: TeamSignals(schedule_paragraphs=(m.ScheduleParagraph("일정", "2. 일정", "글", 3),))}
    rows = [{**_change("2. 일정", "a", "b"), m.CONTEXT_KEY: "앞: x"}]
    off = build_judge_input(document_name="d", owner_team=None, rows=rows, teams=[team], signals=signals)
    assert "context" not in off["changes"][0] and "schedule_paragraphs" not in off["teams"][0]
    lit = build_judge_input(document_name="d", owner_team=None, rows=rows, teams=[team], signals=signals,
                            materials=m.Materials(context=True, schedule=True))
    assert lit["changes"][0]["context"] == "앞: x" and lit["teams"][0]["schedule_paragraphs"]


def test_context_is_other_cells_for_rows_and_neighbors_for_paragraphs():
    rows = m.attach_context([_change("화면목록 > SCR-002", "결제", "간편결제", item="화면명")], [SCREENS])
    assert rows[0][m.CONTEXT_KEY] == "화면 ID: SCR-002 | 담당 개발팀: 결제개발팀 / 프론트엔드팀"
    rows = m.attach_context([_change("2. 일정 > 문단2", "a", "b")], [SCHEDULE])
    assert rows[0][m.CONTEXT_KEY] == "앞: 통합 테스트는 2026-03-10에 시작한다. / 뒤: 운영 이관은 2026년 9월 1일."
    assert m.attach_context([_change("없는 위치")], [SCREENS])[0][m.CONTEXT_KEY] == ""


WBS_COLUMNS = ("WBS ID", "작업", "담당 팀", "종료")
WBS = ParsedDocument(tuple(
    Block(BlockKind.TABLE_ROW, Location(sheet="WBS", row=row), " | ".join(cells),
          table_columns=WBS_COLUMNS, table_rows=(cells,))
    for row, cells in enumerate((
        ("3.5", "연계 설계", "공통기술·연계&데이터(DA)", "2026-11-20"),   # DA 담당, 바뀐 날짜와 7일
        ("3.10", "정합성 점검", "구매업무분석·기획, PMO", "2026-11-27"),   # 바뀐 행 자신
        ("4.3", "연계 개발", "공통기술·연계&데이터(DA)", "2027-02-01"),    # DA 담당이지만 멀다
    ), 2)
), "xlsx")
TEAM_NAMES = {1: "공통기술·연계&데이터(DA)", 2: "구매업무분석·기획"}


def test_schedule_finds_nearby_dates_only():
    rows = [_change("일정 > 통합 테스트", "2026-03-10", "2026-03-17")]
    found = m.schedule_paragraphs(rows, {1: [("일정표", SCHEDULE)]})
    assert [(p.location, p.days_apart) for p in found[1]] == [("2. 일정 > 문단1", 0)]   # 2026-04-01은 15일 → 7일 밖
    assert m.schedule_paragraphs([_change("2. 일정", "a", "b")], {1: [("일정표", SCHEDULE)]}) == {}


def test_schedule_takes_team_owned_rows_of_the_changed_document():
    # WBS 3.10 종료가 바뀌면 같은 WBS에서 DA 담당 3.5(7일)가 DA 칸에 붙는다. 바뀐 행 자신과 먼 행은 뺀다
    rows = [_change("WBS > 3.10", "2026-11-27", "2026-12-04", item="종료")]
    found = m.schedule_paragraphs(rows, {}, ("WBS_일정표", WBS), TEAM_NAMES)
    assert list(found) == [1]
    assert [(p.document, p.days_apart) for p in found[1]] == [("WBS_일정표", 7)]
    assert "연계 설계" in found[1][0].text
    assert m.schedule_paragraphs(rows, {}) == {}   # 바뀐 문서를 안 주면(새 문서) 팀 문서만 본다


def test_assignment_matches_changed_id_rows_to_named_teams():
    rows = [_change("화면목록 > SCR-002", "결제", "간편결제", item="화면명")]
    found = m.assigned_items(rows, [("화면설계서", SCREENS)], {1: "프론트엔드팀", 2: "결제개발팀", 3: "백엔드팀"})
    assert set(found) == {1, 2} and found[2][0].column == "담당 개발팀" and found[2][0].id == "SCR-002"
    assert m.assigned_items([_change("머리말", "a", "b")], [("화면설계서", SCREENS)], {1: "프론트엔드팀"}) == {}


def test_alert_history_links_by_shared_new_words_newest_first():
    old = m.past_change("요구사항", [_change("SFR-012", "50,000원 이상 무료", "70,000원 이상 무료")], 30, {1: True, 2: False})
    new = m.past_change("인터페이스", [_change("IF-021 amount", "5만", "70,000원")], 5, {1: False})
    unrelated = m.past_change("화면", [_change("SCR-009", "a", "bb")], 1, {1: True})
    history = m.alert_history([_change("정책", "배송비 50,000원", "배송비 70,000원")], [old, new, unrelated])
    assert history[1].same_decision == ("70,000원",)
    assert [r.days_ago for r in history[1].recent] == [5, 30] and history[2].recent[0].alerted is False   # 최근 것부터
    assert history[1].alerted_before.days_ago == 30 and history[2].alerted_before is None   # 맨 위가 X여도 처음 받은 알림이 보인다


def test_alert_history_links_follow_ups_without_numbers_or_unit_list():
    """숫자 없는 결정(폴링 → 웹훅)과 단위 목록에 없던 숫자(10개사)도 묶는다. 원래 있던 낱말·같은 ID만으로는 묶지 않는다."""
    arch = m.past_change("아키텍처", [_change("전자계약", "5분 주기 폴링", "웹훅 수신")], 2, {1: True})
    screen = m.past_change("화면", [_change("SCR-008", "결재선 1,000만원", "결재선 2,000만원")], 3, {1: True})
    history = m.alert_history([_change("SCR-008 > IF-036", "5분 주기 폴링", "실시간(웹훅)")], [arch, screen])
    assert [r.document for r in history[1].recent] == ["아키텍처"] and history[1].same_decision == ("웹훅",)
    plan = m.past_change("테스트계획", [_change("인수", "파일럿 5개사", "파일럿 10개사")], 1, {1: True})
    assert m.alert_history([_change("WBS 5.5", "5개사 참여", "10개사 참여")], [plan])[1].same_decision == ("10개사",)


def test_alert_history_new_table_row_name_and_owner():
    """표가 행째로 바뀌면 새 값은 행 이름에 있다('2,000만원 미만' 행 추가). 날짜는 묶는 근거가 아니다.
    앞선 변경 문서의 소유 팀은 그때 판정 대상이 아니었다 → '직접 바꾼 팀'으로 보인다."""
    policy = m.past_change("정책", [_change("승인 한도 > 1,000만원 미만", "팀장 전결", ""),
                                    _change("승인 한도 > 2,000만원 미만", "", "팀장 전결")], 3, {1: True}, owner=7)
    dated = m.past_change("요구", [_change("SFR-020 출처", "v1(2026-10-21)", "v3(2026-11-11)")], 2, {1: True})
    history = m.alert_history([_change("BR-07", "1,000만원 미만은 팀장", "2,000만원 미만은 팀장 (출처 2026-11-11)")], [policy, dated])
    assert [r.document for r in history[1].recent] == ["정책"] and history[1].same_decision == ("2,000만원",)
    assert history[7].changed_own_document.document == "정책" and history[7].recent == () and history[7].alerted_before is None


def test_hierarchy_is_documents_the_changed_document_refers_to():
    def mention(entity_id, role):
        return Entity(id=entity_id, kind="SFR", group="", role=role, block_order=0, location="")
    graph = build_reference_graph({
        "요구사항": (mention("SFR-012", "define"),),
        "테스트": (mention("SFR-012", "mention"),),
        "내부메모": (mention("SFR-012", "define"),),
    })
    teams = {1: ["요구사항"], 2: ["내부메모"], 3: ["테스트"]}
    assert team_followed_documents(graph, "테스트", teams, skip={"내부메모"}) == {1: ("요구사항",)}
    assert team_followed_documents(graph, "요구사항", teams) == {}


def _hit(chunk_id, similarity, hybrid=None, keyword_rank=None):
    return ChunkHit(chunk_id=chunk_id, document_id=1, version_id=1, document_name="d", chunk_idx=chunk_id,
                    heading=None, text=f"문단 {chunk_id}", metadata=[], similarity=similarity,
                    hybrid_score=hybrid, keyword_rank=keyword_rank)


def test_keyword_mixing_keeps_threshold_and_lets_keyword_hits_in():
    hits = [
        _hit(1, 0.55, hybrid=0.011),                   # 벡터만
        _hit(2, 0.20, hybrid=0.014, keyword_rank=1),   # 문턱 아래지만 키워드로 걸림 → 들어온다
        _hit(3, 0.30, hybrid=0.012),                   # 문턱 아래, 키워드도 아님 → 빠진다
        _hit(4, 0.45, hybrid=0.016, keyword_rank=2),   # 둘 다
        _hit(4, 0.45, hybrid=0.009),                   # 같은 청크가 다른 질문에서 → 높은 합친 점수만
    ]
    picked = top_paragraphs(hits, keyword=True)
    assert [(p.text, p.found_by) for p in picked] == [("문단 4", "둘 다"), ("문단 2", "키워드"), ("문단 1", "벡터")]
    # 끄면 지금(v_base)과 같다: 유사도 순, 문턱 아래는 키워드여도 빠지고 found_by는 비어 있다
    assert [(p.text, p.found_by) for p in top_paragraphs(hits)] == [("문단 1", ""), ("문단 4", "")]


def test_worker_builds_only_enabled_materials(monkeypatch):
    from app.worker import judge_materials as worker

    monkeypatch.setattr(worker, "changed_documents", lambda record: [("제출본", SCREENS)])
    rows = [_change("화면목록 > SCR-002", "결제", "간편결제", item="화면명")]
    loaded = [
        ({"team_id": 1, "name": "일정표", "storage_key": "k1"}, SCHEDULE),
        ({"team_id": 2, "name": "내부 화면", "storage_key": "k2", "team_private": True}, SCREENS),   # 팀 내부: 안 쓴다
    ]
    info = {"teams": [{"team_id": 2, "name": "결제개발팀"}], "document_name": "화면설계서"}
    assert worker.material_signals({}, info, rows, loaded, m.OFF) == (rows, {}, {})   # 꺼짐 = 아무것도 안 함

    lit, fields, log = worker.material_signals(
        {"head": {"storage_key": "h"}}, info, rows, loaded, m.Materials(context=True, assignment=True, alert_history=True),
    )
    assert lit[0][m.CONTEXT_KEY].startswith("화면 ID: SCR-002")
    assert [item.document for item in fields[2]["assigned_items"]] == ["화면설계서"]   # 바뀐 문서에서만
    assert log["alert_history"] == 0   # 백엔드가 이력을 아직 안 넘기면 빈 값
    new_doc, _, log = worker.material_signals({}, info, rows, loaded, m.Materials(context=True))
    assert m.CONTEXT_KEY not in new_doc[0] and log["context"] == {"skipped": "new_document"}
