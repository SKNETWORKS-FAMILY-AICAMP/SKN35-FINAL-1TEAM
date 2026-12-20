"""영향 팀 판정 재료 7: 과거 기록 고르기 (worker/past_decisions.py). DB 조회는 test_submission_approval.py에서 본다."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import fakeredis

from app.core.enums import YN
from app.worker import past_decisions as past

NOW = datetime(2026, 12, 18, tzinfo=UTC)


def impact(team_id, ai, final, decided_by, days, text):
    return SimpleNamespace(
        project_team_id=team_id, ai_affected=ai, final_affected=final, decided_by=decided_by,
        decided_at=NOW - timedelta(days=days), ai_evidence={"change_text": text} if text else {},
    )


def test_db_rows_become_past_decisions_and_rows_without_text_are_dropped():
    rows = [
        (impact(4, YN.N, YN.Y, 7, 3, "4. 배송 > FR-012: 70,000원"), "요구사항정의서", 7),   # 제출자가 추가
        (impact(4, YN.Y, YN.N, 9, 40, "2. 회원 > SFR-001: 탈퇴"), "기능명세서", 7),        # 승인권자가 제외
        (impact(6, YN.Y, YN.N, 7, 1, ""), "옛 기록", 7),                                   # 12/18 전 기록: 문장 없음
    ]

    candidates = past.to_candidates(rows, NOW)

    assert [(team, d.document, d.action, d.actor, d.days_ago) for team, d in candidates] == [
        (4, "요구사항정의서", "추가", "제출자", 3), (4, "기능명세서", "제외", "승인권자", 40),
    ]


def test_similarity_is_the_best_match_among_changed_rows():
    current = past.np.asarray([[1.0, 0.0], [0.0, 1.0]], dtype=past.np.float32)
    assert past.best_similarity(current, [0.0, 2.0]) == 1.0
    assert round(past.best_similarity(current, [1.0, 1.0]), 3) == 0.707
    assert past.best_similarity(current, [-1.0, 0.0]) == 0.0      # 반대 방향은 0으로 자른다


def test_past_signals_pick_per_team_by_similarity_and_recency(monkeypatch):
    rows = [
        (impact(4, YN.N, YN.Y, 7, 0, "비슷함"), "A", 7),
        (impact(4, YN.N, YN.Y, 7, 0, "다름"), "B", 7),
        (impact(6, YN.Y, YN.N, 7, 0, "다름"), "C", 7),
    ]

    async def load(project_id, team_ids):
        assert (project_id, team_ids) == (1, {4, 6})
        return rows

    redis = fakeredis.FakeRedis(decode_responses=True)
    embedded_texts = []

    def embed(texts, revision):
        embedded_texts.extend(texts)
        return [[1.0, 0.0] if text == "비슷함" else [0.0, 1.0] for text in texts], revision

    monkeypatch.setattr(past, "_load", load)
    monkeypatch.setattr(past, "embed_texts", embed)
    monkeypatch.setattr("app.worker.tasks.documents.get_sync_redis", lambda: redis)
    monkeypatch.setattr(past, "pick_past_decisions", lambda items: tuple(d for d, s in sorted(items, key=lambda i: -i[1])[:1]))

    signals, log = past.past_signals({"project_id": 1}, {4, 6}, (["q"], [[1.0, 0.0]], "r"))

    assert [d.document for d in signals[4].past_decisions] == ["A"]      # 팀 4 기록 안에서 고른다
    assert [d.document for d in signals[6].past_decisions] == ["C"]
    assert (log["candidates"], log["teams"], log["picked"]) == (3, 2, 2)
    assert sorted(embedded_texts) == ["다름", "비슷함"]                  # 같은 문장은 한 번만

    # 두 번째 판정은 캐시를 쓴다
    embedded_texts.clear()
    past.past_signals({"project_id": 1}, {4, 6}, (["q"], [[1.0, 0.0]], "r"))
    assert embedded_texts == []


def test_past_signals_failures_do_not_stop_judgment(monkeypatch):
    assert past.past_signals({"project_id": 1}, {4}, None) == ({}, {"skipped": "no_embedding"})
    assert past.past_signals({}, {4}, (["q"], [[1.0]], "r")) == ({}, {"skipped": "no_project"})

    async def broken(project_id, team_ids):
        raise ConnectionError("db down")

    monkeypatch.setattr(past, "_load", broken)
    assert past.past_signals({"project_id": 1}, {4}, (["q"], [[1.0]], "r")) == ({}, {"error": "ConnectionError"})
