"""scope="approved" 검색 결과 묶기 (search.latest_per_text). DB 없이 행 모양만 흉내 낸다."""

from types import SimpleNamespace

from app.intelligence.retrieval.fusion import fuse_rankings, latest_per_text


def _row(document_id, text_hash, version_number, distance):
    return SimpleNamespace(document_id=document_id, text_hash=text_hash, version_number=version_number, distance=distance)


def test_same_text_across_versions_is_kept_once_as_latest_with_version_list():
    rows = [
        _row(4, "a", 1, 0.10), _row(4, "a", 3, 0.10), _row(4, "a", 2, 0.10),   # 같은 글 v1~v3
        _row(4, "b", 3, 0.20),                                                   # v3에서 바뀐 글
        _row(4, "b-old", 1, 0.25),                                               # v1의 옛 글
        _row(5, "a", 1, 0.30),                                                   # 다른 문서의 같은 글은 따로
    ]
    kept, versions = latest_per_text(rows)
    assert [(r.document_id, r.text_hash, r.version_number) for r in kept] == [
        (4, "a", 3), (4, "b", 3), (4, "b-old", 1), (5, "a", 1),
    ]
    assert versions[(4, "a")] == (1, 2, 3)
    assert versions[(4, "b-old")] == (1,)
    assert versions[(5, "a")] == (1,)


def test_hybrid_fuses_same_text_across_rankings_and_keeps_latest_version():
    older = SimpleNamespace(document_id=4, text_hash="a", version_number=1, chunk_id=10)
    latest = SimpleNamespace(document_id=4, text_hash="a", version_number=3, chunk_id=11)
    unrelated = SimpleNamespace(document_id=5, text_hash="a", version_number=2, chunk_id=12)

    rows, versions, scores = fuse_rankings([older, unrelated], [latest], scope="approved", candidates=20)

    assert rows == [latest, unrelated]
    assert versions[(4, "a")] == (1, 3)
    assert scores == {11: 0.7 / 61 + 0.3 / 61, 12: 0.7 / 62}
