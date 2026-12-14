"""scope="approved" 검색 결과 묶기 (search._latest_per_text). DB 없이 행 모양만 흉내 낸다."""

from types import SimpleNamespace

from app.intelligence.embedding.search import _latest_per_text


def _row(document_id, text_hash, version_number, distance):
    return SimpleNamespace(document_id=document_id, text_hash=text_hash, version_number=version_number, distance=distance)


def test_same_text_across_versions_is_kept_once_as_latest_with_version_list():
    rows = [
        _row(4, "a", 1, 0.10), _row(4, "a", 3, 0.10), _row(4, "a", 2, 0.10),   # 같은 글 v1~v3
        _row(4, "b", 3, 0.20),                                                   # v3에서 바뀐 글
        _row(4, "b-old", 1, 0.25),                                               # v1의 옛 글
        _row(5, "a", 1, 0.30),                                                   # 다른 문서의 같은 글은 따로
    ]
    kept, versions = _latest_per_text(rows)
    assert [(r.document_id, r.text_hash, r.version_number) for r in kept] == [
        (4, "a", 3), (4, "b", 3), (4, "b-old", 1), (5, "a", 1),
    ]
    assert versions[(4, "a")] == (1, 2, 3)
    assert versions[(4, "b-old")] == (1,)
    assert versions[(5, "a")] == (1,)
