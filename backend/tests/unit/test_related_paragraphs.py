"""판정 재료 6: 바뀐 행 → 팀 문서 관련 문단 (worker/related_paragraphs.py). DB·모델은 가짜로 바꾼다."""

from app.intelligence.retrieval.hybrid_search import ChunkHit
from app.worker import related_paragraphs as related


def _row(location, before="", after="", kind="수정", **extra):
    return {"유형": kind, "위치": location, "항목": "", "이전 값": before, "이후 값": after, **extra}


def test_queries_use_location_and_changed_text_skip_noise_and_are_capped(monkeypatch):
    rows = [
        _row("2. 기능 요구사항 > SFR-012", "50,000원", "70,000원"),
        _row("3. 비기능", before="삭제된 규칙", kind="삭제"),
        _row("머리말", "a", "b", 노이즈=True),
    ]
    assert related.change_queries(rows) == ["2. 기능 요구사항 > SFR-012: 70,000원", "3. 비기능: 삭제된 규칙"]
    monkeypatch.setattr(related, "MAX_QUERIES", 1)
    assert len(related.change_queries(rows)) == 1


def test_signals_are_grouped_by_team_and_failures_do_not_raise(monkeypatch):
    class FakeEmbedder:
        def embed_query(self, text):
            return [1.0]

    monkeypatch.setattr(related, "model_revision", lambda: "r")
    monkeypatch.setattr(related, "get_embedder", lambda revision: FakeEmbedder())
    paragraph = related._paragraph(ChunkHit(
        chunk_id=1, document_id=5, version_id=7, document_name="06_인터페이스정의서", chunk_idx=0,
        heading="3. 상세 > IF-021", text="3. 상세 > IF-021\n항목명: amount | 타입: Long", metadata=[], similarity=0.512,
    ))
    assert (paragraph.location, paragraph.text, paragraph.score) == ("3. 상세 > IF-021", "항목명: amount | 타입: Long", 0.512)

    async def search(record, vectors, revision, queries=(), keyword=False):
        assert len(vectors) == 1 and revision == "r"
        return {3: (paragraph,)}

    monkeypatch.setattr(related, "_search", search)
    signals, log = related.related_signals({"project_id": 1}, [_row("SFR-012", "a", "b")])
    assert signals[3].related_paragraphs == (paragraph,) and log["paragraphs"] == 1

    async def broken(record, vectors, revision, queries=(), keyword=False):
        raise ConnectionError("db down")

    monkeypatch.setattr(related, "_search", broken)
    assert related.related_signals({"project_id": 1}, [_row("SFR-012", "a", "b")]) == ({}, {"error": "ConnectionError"})
    assert related.related_signals({}, [_row("SFR-012", "a", "b")]) == ({}, {"skipped": "no_project"})


def test_location_follows_change_row_shape_from_chunk_sources():
    def src(**location):
        return [{"order": 1, "location": location}]

    assert related.chunk_location("2. 기능 요구사항", src(row=5, sheet_number=3)) == "2. 기능 요구사항"
    assert related.chunk_location("3. 보안 > 접근 통제", src(page=4, index=12)) == "4쪽 > 3. 보안 > 접근 통제"
    assert related.chunk_location("화면 목록", src(slide=2)) == "슬라이드 2 > 화면 목록"
    # 제목이 없을 때만 번호 (스캔·평문 PDF, 제목 없는 시트)
    assert related.chunk_location(None, src(page=7, index=0)) == "7쪽 > 문단 1"
    assert related.chunk_location("", src(row=12)) == "12행"
    assert related.chunk_location(None, []) == ""


def test_team_private_versions_are_not_searched(monkeypatch):
    from types import SimpleNamespace

    from app.core.enums import DocumentGrade

    versions = [
        SimpleNamespace(document_id=1, version_id=10, project_team_id=7, document_grade=DocumentGrade.PROJECT_PRIVATE),
        SimpleNamespace(document_id=2, version_id=20, project_team_id=7, document_grade=DocumentGrade.TEAM_PRIVATE),
        SimpleNamespace(document_id=3, version_id=30, project_team_id=8, document_grade=DocumentGrade.TEAM_PRIVATE),
        SimpleNamespace(document_id=9, version_id=90, project_team_id=8, document_grade=DocumentGrade.PROJECT_PRIVATE),
    ]
    searched = []

    async def list_versions(db, project_id):
        return versions

    async def search(db, vector, *, project_id, revision, version_ids, limit):
        searched.append(tuple(version_ids))
        return []

    class FakeEngine:
        async def dispose(self):
            pass

    monkeypatch.setattr(related.doc_repo, "list_team_head_versions", list_versions)
    monkeypatch.setattr(related, "search_chunks", search)
    monkeypatch.setattr(related, "create_async_engine", lambda *a, **k: FakeEngine())
    monkeypatch.setattr(related, "AsyncSession", lambda engine: _NullSession())
    import asyncio

    # 문서 9가 바뀐 문서 → 팀 8은 팀 내부 문서뿐이라 검색하지 않는다
    assert asyncio.run(related._search({"project_id": 1, "document_id": 9}, [[1.0]], "r")) == {}
    assert searched == [(10,)]


class _NullSession:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False
