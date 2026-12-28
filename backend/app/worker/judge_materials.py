"""영향 팀 판정 5단계 새 재료를 판정 워커에서 모은다 (judge/materials.py, 테스트계획 5단계 ③).

judge/materials.ENABLED에서 켠 재료만 만든다. 모두 꺼져 있으면(기본값) 아무것도 읽지 않고 빈 값을 돌려준다 → v_base 판정과 같다.
재료를 만드는 규칙은 judge/materials.py의 순수 함수다. 여기서는 워커가 이미 가진 것(변경 행, 팀 HEAD 문서, 바뀐 문서)을 넘기기만 한다.

    4-2ⓐ 키워드 섞기     여기가 아니라 worker/related_paragraphs.py (검색할 때 켠다)
    4-3 앞뒤 문맥         바뀐 문서의 HEAD·제출본 (파싱 캐시) → 변경 행에 '문맥' 칸
    4-4 다른 문서의 일정   바뀐 문서의 기준 버전(이 팀 담당 일정 행) + 팀 HEAD 문서 (impact._load_team_documents가 이미 읽은 것)
    4-5 담당 팀           팀 HEAD 문서 + 바뀐 문서
    4-6 알림 이력         impact_input.alert_history (백엔드가 넣어 줄 칸, 아래). 없으면 빈 값
    4-7 문서 상하위 관계   참조 그래프 (worker/reference_signals.followed_signals)
    수정 2 공유 ID의 바뀐 칸  팀 HEAD 문서 (26.12.28)

impact_input.alert_history (4-6, documents/analysis_service._impact_input이 채운다. 비면 impact가 재료를 끈다)
    [{"document": 문서 이름, "rows": 그때 변경 행(분석 결과 changes와 같은 열), "days_ago": 며칠 전,
      "alerted": {"팀 ID": 알림을 받았는지(사람이 확정한 값, version_team_impact.final_affected)},
      "owner_team_id": 그 문서의 소유 팀 ID(그 결정을 직접 반영한 팀, 판정 대상이 아니라 alerted에 없다)}]
    이번 요청 전에 승인·확정된 변경만 넣는다. 같은 날 것은 넣지 않는다 (테스트계획 5단계 4-6).

실패해도 판정은 그대로 한다 (재료가 하나 없을 뿐이다). 이유는 판정 기록(log["materials"])에 남긴다.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from app.intelligence.judge.materials import (
    Materials,
    alert_history,
    assigned_items,
    attach_context,
    past_change,
    schedule_paragraphs,
    shared_fields,
)
from app.pipeline.models import ParsedDocument
from app.worker.reference_signals import HEAD_LABEL, changed_documents, followed_signals

logger = logging.getLogger(__name__)


def material_signals(
    record: Mapping,
    info: Mapping,
    rows: list[dict],
    team_documents: Sequence[tuple[Mapping, ParsedDocument]],
    enabled: Materials,
) -> tuple[list[dict], dict[int, dict], dict]:
    """(판정에 넣을 변경 행, 팀 ID → TeamSignals에 더할 칸, 판정 기록 요약).

    변경 행은 4-3을 켰을 때만 '문맥' 칸이 붙는다. 팀 칸은 TeamSignals 필드 이름 그대로다 (impact에서 replace로 합친다).
    """
    if not enabled.names():
        return rows, {}, {}   # 모두 꺼짐 = v_base: 판정 기록에도 남기지 않는다
    log: dict = {"enabled": list(enabled.names())}
    public = [(item, doc) for item, doc in team_documents if not item.get("team_private")]   # 규칙 3: 팀 내부 문서는 쓰지 않는다
    changed = changed_documents(record) if enabled.context or enabled.schedule or enabled.assignment else []
    names = {team["team_id"]: team["name"] for team in info.get("teams", [])}
    fields: dict[int, dict] = {}

    def put(name: str, by_team: Mapping[int, object]) -> None:
        for team_id, value in by_team.items():
            fields.setdefault(team_id, {})[name] = value
        log[name] = len(by_team)

    def attempt(name: str, build) -> None:
        try:
            build()
        except Exception as exc:  # 재료 하나가 실패해도 판정은 계속한다
            logger.warning("판정 재료 %s 만들기 실패, 이 재료 없이 판정합니다", name, exc_info=True)
            log[name] = {"error": type(exc).__name__}

    if enabled.context and not record.get("head"):
        log["context"] = {"skipped": "new_document"}   # 새 문서는 모든 행이 문제지에 이미 있다. 문맥은 같은 글을 되풀이할 뿐이다
    elif enabled.context:
        def context() -> None:
            nonlocal rows
            # 기준 버전을 먼저 본다 (changed_documents는 제출본 → HEAD 순서)
            rows = attach_context(rows, [doc for _, doc in reversed(changed)])
            log["context"] = sum(bool(row.get("문맥")) for row in rows)
        attempt("context", context)
    if enabled.schedule:
        # 바뀐 문서는 기준 버전만 본다 (지금 일정). 새 문서는 기준 버전이 없다
        head = next((doc for label, doc in changed if label == HEAD_LABEL), None)
        changed_document = (info.get("document_name", ""), head) if head is not None else None
        attempt("schedule_paragraphs", lambda: put(
            "schedule_paragraphs", schedule_paragraphs(rows, _by_team(public), changed_document, names)))
    if enabled.assignment:
        documents = [(item["name"], doc) for item, doc in public]
        documents += [(info.get("document_name", ""), doc) for _, doc in changed]
        attempt("assigned_items", lambda: put("assigned_items", assigned_items(rows, documents, names)))
    if enabled.alert_history:
        def history() -> None:
            past = [
                past_change(item["document"], item.get("rows") or [], int(item.get("days_ago") or 0),
                            {int(team_id): bool(alerted) for team_id, alerted in (item.get("alerted") or {}).items()},
                            int(owner) if (owner := item.get("owner_team_id")) is not None else None)
                for item in info.get("alert_history") or []
            ]
            put("alert_history", alert_history(rows, past))
        attempt("alert_history", history)
    if enabled.shared_fields:   # 수정 2: 공유 ID의 바뀐 칸이 팀 문서의 그 자리에 있는지
        attempt("shared_fields", lambda: put("shared_fields", shared_fields(rows, _by_team(public))))
    if enabled.hierarchy:
        def follows() -> None:
            followed, log["followed"] = followed_signals(record, info, team_documents)
            put("changed_document_follows", followed)
        attempt("changed_document_follows", follows)
    return rows, fields, log


def _by_team(team_documents: Sequence[tuple[Mapping, ParsedDocument]]) -> dict[int, list[tuple[str, ParsedDocument]]]:
    by_team: dict[int, list[tuple[str, ParsedDocument]]] = {}
    for item, doc in team_documents:
        by_team.setdefault(item["team_id"], []).append((item["name"], doc))
    return by_team
