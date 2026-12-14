"""판정 재료 6: 바뀐 행 → 팀 문서 관련 문단 (worker/related_paragraphs.py). DB·모델은 가짜로 바꾼다."""

from app.intelligence.embedding.search import ChunkHit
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

    async def search(record, vectors, revision):
        assert len(vectors) == 1 and revision == "r"
        return {3: (paragraph,)}

    monkeypatch.setattr(related, "_search", search)
    signals, log = related.related_signals({"project_id": 1}, [_row("SFR-012", "a", "b")])
    assert signals[3].related_paragraphs == (paragraph,) and log["paragraphs"] == 1

    async def broken(record, vectors, revision):
        raise ConnectionError("db down")

    monkeypatch.setattr(related, "_search", broken)
    assert related.related_signals({"project_id": 1}, [_row("SFR-012", "a", "b")]) == ({}, {"error": "ConnectionError"})
    assert related.related_signals({}, [_row("SFR-012", "a", "b")]) == ({}, {"skipped": "no_project"})
