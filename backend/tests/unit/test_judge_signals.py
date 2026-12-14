"""실험용 재료 6 (tools/judge_signals.py): 오프라인 유사 문단 검색과 신호 확인. 임베딩 모델은 가짜로 바꾼다."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from judge_signals import IndexedDocument, merge_signals, related_signals, signal_report


class FakeEmbeddings:
    """질문 글에 '결제'가 있으면 x축, 아니면 y축 벡터."""

    def embed_query(self, text):
        return np.array([1.0, 0.0] if "결제" in text else [0.0, 1.0], dtype=np.float32)


def _doc(name, vectors):
    texts = tuple(f"{name} 문단 {i}" for i in range(len(vectors)))
    return IndexedDocument(name, tuple(f"{name} > {i}" for i in range(len(vectors))), texts,
                           np.array(vectors, dtype=np.float32))


def test_related_signals_pick_similar_chunks_per_team_above_threshold():
    rows = [{"유형": "수정", "위치": "결제 승인", "항목": "", "이전 값": "a", "이후 값": "b"}]
    teams = {
        1: [_doc("인터페이스", [[0.6, 0.8], [1.0, 0.0]]), _doc("빈 문서", np.zeros((0, 2)))],
        2: [_doc("화면", [[0.0, 1.0]])],    # 유사도 0 → 문턱(0.40) 아래
    }
    signals = related_signals(rows, teams, FakeEmbeddings())
    assert list(signals) == [1]
    assert [(p.document, p.location, p.score) for p in signals[1]] == [
        ("인터페이스", "인터페이스 > 1", 1.0), ("인터페이스", "인터페이스 > 0", 0.6),
    ]
    assert related_signals([], teams, FakeEmbeddings()) == {}
    # 출처 위치가 있으면 운영과 같은 모양으로 위치를 만든다
    located = IndexedDocument("보안", ("",), ("보안 문단",), np.array([[1.0, 0.0]], dtype=np.float32), ({"page": 3, "index": 0},))
    assert related_signals(rows, {1: [located]}, FakeEmbeddings())[1][0].location == "3쪽 > 문단 1"
    # 문턱을 올리면 0.6 문단이 빠지고, 내리면(0.0) 다른 팀의 유사도 0 문단도 들어온다
    assert [p.score for p in related_signals(rows, teams, FakeEmbeddings(), min_similarity=0.7)[1]] == [1.0]
    assert set(related_signals(rows, teams, FakeEmbeddings(), min_similarity=0.0)) == {1, 2}


def test_merge_and_signal_report():
    merged = merge_signals({1: ("a", "b")}, {2: ("p",)})
    assert merged[1].reference_path == ("a", "b") and merged[2].related_paragraphs == ("p",)

    report = signal_report([
        {"label": True, "distance": 1, "score": 0.52},
        {"label": False, "distance": 1, "score": None},
        {"label": False, "distance": None, "score": 0.42},
        {"label": True, "distance": 4, "score": 0.60},
    ])
    assert report["참조 거리"]["거리 1"] == {"쌍": 2, "영향 있음": 1, "비율": 0.5}
    assert set(report["참조 거리"]) == {"거리 1", "거리 3+", "연결 없음"}
    assert set(report["유사도"]) == {"0.50~0.55", "문단 없음", "0.40~0.45", ">= 0.55"}
