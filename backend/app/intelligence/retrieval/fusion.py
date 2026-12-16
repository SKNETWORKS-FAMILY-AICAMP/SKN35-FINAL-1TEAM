"""벡터와 키워드 검색 순위를 가중 RRF로 합친다."""

from collections.abc import Sequence
from typing import Literal

RRF_K = 60
VECTOR_WEIGHT = 0.7
BM25_WEIGHT = 0.3

Scope = Literal["head", "approved"]


def fuse_rankings(vector_rows, keyword_rows, *, scope: Scope, candidates: int):
    histories = {}
    representatives = {}
    ranks = {}
    for ranking, weight in ((vector_rows, VECTOR_WEIGHT), (keyword_rows, BM25_WEIGHT)):
        if scope == "approved":
            ranking, versions = latest_per_text(ranking)
            for key, numbers in versions.items():
                histories.setdefault(key, set()).update(numbers)
        for rank, row in enumerate(ranking[:candidates], 1):
            key = (row.document_id, row.text_hash) if scope == "approved" else row.chunk_id
            ranks[key] = ranks.get(key, 0) + weight / (RRF_K + rank)
            current = representatives.setdefault(key, row)
            if (row.version_number or 0) > (current.version_number or 0):
                representatives[key] = row
    ordered = sorted(ranks, key=lambda key: (-ranks[key], representatives[key].chunk_id))
    return (
        [representatives[key] for key in ordered],
        {key: tuple(sorted(numbers)) for key, numbers in histories.items()},
        {representatives[key].chunk_id: ranks[key] for key in ordered},
    )


def latest_per_text(rows: Sequence) -> tuple[list, dict[tuple[int, str], tuple[int, ...]]]:
    """같은 문서의 같은 글(text_hash)을 가장 최근 버전 하나로 묶는다. 거리순은 유지한다.

    같은 글이면 벡터도 같아(재사용) 거리가 같다 → 어느 버전을 남겨도 순위는 같고, 최근 버전이 출처로 알맞다.
    후보를 limit × HISTORY_OVERFETCH개만 보므로, 아주 많은 버전에 같은 글이 있으면 그보다 오래된 버전 번호는 빠질 수 있다.
    """
    groups: dict[tuple[int, str], list] = {}
    for row in rows:
        groups.setdefault((row.document_id, row.text_hash), []).append(row)
    latest = {key: max(group, key=lambda r: r.version_number or 0) for key, group in groups.items()}
    versions = {
        key: tuple(sorted({r.version_number for r in group if r.version_number is not None}))
        for key, group in groups.items()
    }
    kept = [row for row in rows if latest[(row.document_id, row.text_hash)] is row]
    return kept, versions
