"""판정 재료 5·6을 DB 없이 만든다 (테스트계획 ablation G1·G2·G3). eval_judge.py가 쓴다.

재료 5 참조 경로: 문서 파일에서 뽑은 엔티티 → pipeline/entities/references.py (운영과 같은 순수 함수)
재료 6 유사 문단: 운영은 DB(document_chunk, pgvector)를 검색한다. 실험의 A·B HEAD는 DB에 없으므로
    1. HEAD 파일을 운영과 같은 방법으로 청크·임베딩해 파일 캐시에 둔다 (worker/tasks/embedding.py와 같은 순서)
       parse_stored_document → build_chunks(source_is_original=True) → embed_documents(document_input(청크 글))
    2. 검색만 numpy로 바꾼다 (운영은 근사 검색 HNSW, 여기는 전부 비교 → 결과가 아주 조금 다를 수 있다)
    3. 질문 만들기(change_queries)·문단 고르기(top_paragraphs)는 운영 함수를 그대로 쓴다
    → 청크·모델·고르는 규칙이 운영과 같아야 실험이 서비스와 같은 재료를 잰다 (테스트계획 3장 재료 5·6).

신호 확인(signal_report): LLM 없이 참조 거리·유사도 구간별로 '영향 있음' 비율을 본다 (0단계 10·15번).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.core.config import settings
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.judge.inputs import TeamSignals
from app.intelligence.retrieval.hybrid_search import ChunkHit
from app.pipeline.analyze import (
    chunking_fingerprint,
    parse_stored_document,
    pipeline_fingerprint,
)
from app.pipeline.chunking.chunk import (
    MAX_TOKENS,
    TARGET_TOKENS,
    build_chunks,
    document_input,
)
from app.pipeline.entities.references import (
    build_reference_graph,
    hub_documents,
    reference_paths,
    team_reference_paths,
)
from app.pipeline.models import Entity
from app.worker.parsed_cache import file_sha256, signature_id
from app.worker.related_paragraphs import (
    MIN_SIMILARITY,
    PER_QUERY,
    change_queries,
    top_paragraphs,
)

EMBED_CACHE = Path(__file__).resolve().parent / ".embed_cache"   # .gitignore에 있다 (마스킹된 청크 글만)


# ───────────── 재료 5: 참조 경로 ─────────────

def reference_signals(
    entities_by_document: Mapping[str, Iterable[Entity]],
    changed_document: str,
    team_documents: Mapping[int, Iterable[str]],
    private_documents: Iterable[str] = (),
    hub_min_references: int | None = None,
) -> dict[int, tuple[str, ...]]:
    """팀 ID → 바뀐 문서에서 그 팀 문서까지 가장 짧은 참조 경로. 연결 없는 팀은 빠진다.

    entities_by_document: 그 시점에 보이는 모든 문서(바뀐 문서 포함)의 엔티티.
                          바뀐 문서는 기준(HEAD) 버전과 제출본의 엔티티를 합쳐 넘긴다 (새로 생기는 연결 + 끊기는 연결)
    private_documents:    '팀 내부' 문서. 경로가 지나가지 않게 한다
    hub_min_references:   다른 문서를 이만큼 이상 참조하는 문서는 중간 경유지로 쓰지 않는다 (None = 제한 없음)
    """
    graph = build_reference_graph(entities_by_document)
    hubs = hub_documents(graph, hub_min_references) if hub_min_references else set()
    paths = reference_paths(graph, changed_document, skip=set(private_documents), no_transit=hubs)
    return team_reference_paths(paths, team_documents)


# ───────────── 재료 6: 유사 문단 ─────────────

@dataclass(frozen=True)
class IndexedDocument:
    """HEAD 문서 하나의 청크와 벡터. 벡터는 길이 1로 정규화돼 있어 내적 = 코사인 유사도."""

    name: str
    headings: tuple[str, ...]
    texts: tuple[str, ...]
    vectors: np.ndarray   # (청크 수, 차원)
    locations: tuple[dict, ...] = ()   # 청크마다 첫 출처의 위치 (운영 document_chunk.metadata[0].location)


class EmbeddingCache:
    """HEAD 파일 → IndexedDocument. 파일·모델·청크 코드·마스킹 키가 같으면 파일 캐시를 다시 쓴다.

    임베딩은 CPU에서 문서 하나에 수십 초 걸릴 수 있다. 처음 한 번만 느리다.
    """

    def __init__(self, mask_key: str, cache_dir: Path = EMBED_CACHE) -> None:
        self.mask_key = mask_key
        self.cache_dir = cache_dir
        self.revision = model_revision()
        self._memory: dict[Path, IndexedDocument] = {}
        # 캐시를 무효로 만드는 조건 전부 (운영 embedding._signature와 같은 항목). 키 원문은 남기지 않는다
        mask_hash = hmac.new(mask_key.encode(), b"mask-key", hashlib.sha256).hexdigest()
        self._signature = signature_id(
            f"{self.revision}:{pipeline_fingerprint()}:{chunking_fingerprint()}:{mask_hash}"
        )

    def document(self, name: str, path: Path) -> IndexedDocument:
        if path not in self._memory:
            self._memory[path] = self._load_or_build(name, path)
        return self._memory[path]

    def embed_query(self, text: str) -> np.ndarray:
        return np.asarray(get_embedder(self.revision).embed_query(text), dtype=np.float32)

    def _load_or_build(self, name: str, path: Path) -> IndexedDocument:
        key = self.cache_dir / file_sha256(path) / f"{self._signature}.npz"
        if key.is_file():
            with np.load(key, allow_pickle=False) as saved:
                meta = json.loads(str(saved["meta"]))
                if "locations" in meta:   # 위치가 없는 예전 캐시는 다시 만든다
                    return IndexedDocument(
                        name, tuple(meta["headings"]), tuple(meta["texts"]), saved["vectors"],
                        tuple(meta["locations"]),
                    )

        document = self._build(name, path)
        key.parent.mkdir(parents=True, exist_ok=True)
        tmp = key.with_name(key.stem + ".tmp.npz")   # np.savez는 확장자가 .npz가 아니면 붙여 버린다
        meta = json.dumps(
            {"headings": document.headings, "texts": document.texts, "locations": document.locations},
            ensure_ascii=False,
        )
        np.savez(tmp, vectors=document.vectors, meta=np.array(meta))
        tmp.replace(key)   # 쓰다 멈춰도 깨진 캐시가 남지 않게
        return document

    def _build(self, name: str, path: Path) -> IndexedDocument:
        # 운영(worker/tasks/embedding._embed_locked)과 같은 순서·같은 인자다. 바꾸면 운영과 다른 재료를 재게 된다
        _, original = parse_stored_document(path, label=name, kordoc_cli=settings.KORDOC_CLI)
        embedder = get_embedder(self.revision)
        limit = min(MAX_TOKENS, embedder.max_input_tokens)
        chunks = build_chunks(
            original, embedder.count_tokens, source_is_original=True,
            mask_key=self.mask_key, target=min(TARGET_TOKENS, limit), max_tokens=limit,
        )
        vectors = embedder.embed_documents([document_input(chunk.text) for chunk in chunks]) if chunks else []
        return IndexedDocument(
            name,
            tuple(chunk.heading or "" for chunk in chunks),
            tuple(chunk.text for chunk in chunks),
            np.asarray(vectors, dtype=np.float32).reshape(len(chunks), -1),
            tuple((chunk.sources[0].to_dict()["location"] if chunk.sources else {}) for chunk in chunks),
        )


def related_signals(
    rows: list[dict],
    team_documents: Mapping[int, Iterable[IndexedDocument]],
    embeddings: EmbeddingCache,
    min_similarity: float = MIN_SIMILARITY,
) -> dict[int, tuple]:
    """팀 ID → 관련 문단 (RelatedParagraph 튜플). 운영 worker/related_paragraphs.related_signals의 DB 없는 판.

    team_documents: 팀마다 그 팀 HEAD 문서들 (바뀐 문서와 '팀 내부' 문서는 빼고 넘긴다. 운영도 검색에서부터 뺀다:
                    검색 뒤에 거르면 팀당 문단 자리를 팀 내부 문서가 차지했다가 빠진다)
    """
    queries = change_queries(rows)
    if not queries:
        return {}
    query_matrix = np.stack([embeddings.embed_query(query) for query in queries])   # (질문 수, 차원)

    by_team = {}
    for team_id, documents in team_documents.items():
        documents = [doc for doc in documents if len(doc.texts)]
        if not documents:
            continue
        # 팀 문서의 청크를 한 줄로 이어 붙인다. owners[i] = i번째 청크가 몇 번째 문서 것인지
        chunk_matrix = np.concatenate([doc.vectors for doc in documents])               # (청크 수, 차원)
        owners = np.repeat(np.arange(len(documents)), [len(doc.texts) for doc in documents])
        starts = np.cumsum([0] + [len(doc.texts) for doc in documents])
        similarity = chunk_matrix @ query_matrix.T                                       # (청크 수, 질문 수)

        # 운영처럼 '질문마다 가까운 PER_QUERY개'를 먼저 뽑고, 문턱·중복 제거·팀당 개수는 top_paragraphs에 맡긴다
        hits = []
        for column in similarity.T:
            for row in np.argsort(-column)[:PER_QUERY]:
                doc = documents[owners[row]]
                index = int(row - starts[owners[row]])   # 그 문서 안에서 몇 번째 청크인지
                hits.append(ChunkHit(
                    chunk_id=int(row),   # 팀 안에서만 겹치지 않으면 된다 (같은 청크를 한 번만 남기는 데 쓴다)
                    document_id=0, version_id=0, document_name=doc.name, chunk_idx=index,
                    heading=doc.headings[index] or None, text=doc.texts[index],
                    metadata=[{"location": doc.locations[index]}] if doc.locations else [],
                    similarity=float(column[row]),
                ))
        if paragraphs := top_paragraphs(hits, min_similarity):
            by_team[team_id] = paragraphs
    return by_team


def merge_signals(
    paths: Mapping[int, tuple[str, ...]],
    paragraphs: Mapping[int, tuple],
) -> dict[int, TeamSignals]:
    """재료 5·6을 팀별 TeamSignals 하나로 합친다. 한쪽만 있는 팀도 넣는다."""
    return {
        team_id: TeamSignals(reference_path=paths.get(team_id, ()), related_paragraphs=paragraphs.get(team_id, ()))
        for team_id in set(paths) | set(paragraphs)
    }


# ───────────── 신호 확인 (0단계 10·15번, LLM 없음) ─────────────

# 유사도 구간. 문턱(--min-similarity) 아래 문단은 문제지에 안 들어가 '문단 없음'으로 묶인다.
# 0.35·0.40 구간은 문턱을 낮춰(예: 0.30) 돌릴 때만 보인다 → 어디부터 신호가 생기는지 본다
SCORE_BINS = (0.35, 0.40, 0.45, 0.50, 0.55)


def _distance_bucket(distance: int | None) -> str:
    return "연결 없음" if distance is None else f"거리 {distance}" if distance <= 2 else "거리 3+"


def _score_bucket(score: float | None) -> str:
    if score is None:
        return "문단 없음"
    lower = max((edge for edge in SCORE_BINS if score >= edge), default=None)
    if lower is None:
        return f"< {SCORE_BINS[0]:.2f}"
    upper = next((edge for edge in SCORE_BINS if edge > lower), None)
    return f"{lower:.2f}~{upper:.2f}" if upper else f">= {lower:.2f}"


def signal_report(pairs: Iterable[dict]) -> dict[str, dict[str, dict]]:
    """판정 쌍마다 {label: 영향 있음 여부, distance: 참조 거리|None, score: 최고 유사도|None} → 구간별 '영향 있음' 비율.

    구간끼리 비율이 거의 같으면 그 재료는 판정에 도움이 안 된다 → 파이프라인 담당에게 품질 피드백 (테스트계획 0단계 10·15번).
    """
    tables: dict[str, dict[str, list[bool]]] = {"참조 거리": defaultdict(list), "유사도": defaultdict(list)}
    for pair in pairs:
        tables["참조 거리"][_distance_bucket(pair["distance"])].append(pair["label"])
        tables["유사도"][_score_bucket(pair["score"])].append(pair["label"])
    return {
        name: {
            bucket: {"쌍": len(labels), "영향 있음": sum(labels), "비율": round(sum(labels) / len(labels), 3)}
            for bucket, labels in sorted(buckets.items())
        }
        for name, buckets in tables.items()
    }
