"""판정 재료 5·6을 DB 없이 만든다 (테스트계획 ablation G1·G2·G3). eval_judge.py가 쓴다.

재료 5 참조 경로: 문서 파일에서 뽑은 엔티티 → pipeline/entities/references.py (운영과 같은 순수 함수)
재료 6 유사 문단: 운영은 DB(document_chunk, pgvector)를 검색한다. 실험의 A·B HEAD는 DB에 없으므로
    1. HEAD 파일을 운영과 같은 방법으로 청크·임베딩해 파일 캐시에 둔다 (worker/tasks/embedding.py와 같은 순서)
       parse_stored_document → build_chunks(source_is_original=True) → embed_documents(document_input(청크 글))
    2. 검색만 numpy로 바꾼다 (운영은 근사 검색 HNSW, 여기는 전부 비교 → 결과가 아주 조금 다를 수 있다)
    3. 질문 만들기(change_queries)·문단 고르기(top_paragraphs)는 운영 함수를 그대로 쓴다
    → 청크·모델·고르는 규칙이 운영과 같아야 실험이 서비스와 같은 재료를 잰다 (테스트계획 3장 재료 5·6).

신호 확인(signal_report): LLM 없이 참조 거리·유사도 구간별로 '영향 있음' 비율을 본다 (0단계 10·15번).

5단계 새 재료 (테스트계획 5단계 ③)
    4-2ⓐ 키워드 섞기: related_signals(keyword=True). 운영 search_chunks(query_text=…)와 같은 순서로 고른다
         벡터 후보 20(numpy) + 키워드(BM25) 후보 20(로컬 DB의 ParadeDB Lindera, keyword_scores) → 운영 fusion.fuse_rankings(가중 RRF)로 합침 → 질문마다 PER_QUERY개
         → 운영 top_paragraphs(keyword=True)로 고른다 (문턱 유지 + 키워드 예외)
    4-7 문서 상하위 관계: followed_signals. 운영 references.team_followed_documents와 같은 함수
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import numpy as np

from app.core.config import settings
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval.fusion import fuse_rankings
from app.intelligence.retrieval.hybrid_search import HYBRID_CANDIDATES, ChunkHit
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
    team_followed_documents,
    team_reference_paths,
)
from app.pipeline.models import Entity
from app.worker import related_paragraphs
from app.worker.parsed_cache import file_sha256, signature_id
from app.worker.related_paragraphs import (
    MIN_SIMILARITY,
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


def followed_signals(
    entities_by_document: Mapping[str, Iterable[Entity]],
    changed_document: str,
    team_documents: Mapping[int, Iterable[str]],
    private_documents: Iterable[str] = (),
) -> dict[int, tuple[str, ...]]:
    """팀 ID → 바뀐 문서가 바로 참조하는(따르는) 그 팀 문서들. 재료 4-7 문서 상하위 관계 (운영 reference_signals.followed_signals)."""
    graph = build_reference_graph(entities_by_document)
    return team_followed_documents(graph, changed_document, team_documents, skip=set(private_documents))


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
    *,
    keyword: bool = False,
) -> dict[int, tuple]:
    """팀 ID → 관련 문단 (RelatedParagraph 튜플). 운영 worker/related_paragraphs.related_signals의 DB 없는 판.

    team_documents: 팀마다 그 팀 HEAD 문서들 (바뀐 문서와 '팀 내부' 문서는 빼고 넘긴다. 운영도 검색에서부터 뺀다:
                    검색 뒤에 거르면 팀당 문단 자리를 팀 내부 문서가 차지했다가 빠진다)
    keyword:        4-2ⓐ 키워드 섞기 (운영 judge/materials.ENABLED.keyword와 같은 동작). 꺼지면 v_base와 같은 벡터 검색
    """
    queries = change_queries(rows)
    if not queries:
        return {}
    query_matrix = np.stack([embeddings.embed_query(query) for query in queries])   # (질문 수, 차원)
    team_documents = {
        team_id: [doc for doc in documents if len(doc.texts)] for team_id, documents in team_documents.items()
    }
    if keyword:
        # 운영 BM25 색인은 프로젝트 전체 청크라 단어 희소도(IDF)를 모든 팀 문서로 센다.
        # 청크를 팀 순서대로 한 줄로 이어 점수를 매기고, 팀마다 자기 구간(offsets)만 잘라 쓴다
        texts = [text for documents in team_documents.values() for doc in documents for text in doc.texts]
        bm25_by_query = keyword_scores(texts, queries)
        offsets, total = {}, 0
        for team_id, documents in team_documents.items():
            offsets[team_id] = total
            total += sum(len(doc.texts) for doc in documents)

    by_team = {}
    for team_id, documents in team_documents.items():
        if not documents:
            continue
        chunks = _TeamChunks(documents)
        similarity = chunks.matrix @ query_matrix.T                                      # (청크 수, 질문 수)
        hit = chunks.hit
        hits = []
        if not keyword:
            # 운영처럼 '질문마다 가까운 PER_QUERY개'(eval_judge --per-query로 바꿀 수 있어 부를 때마다 모듈 값을 읽는다)를 먼저 뽑고, 문턱·중복 제거·팀당 개수는 top_paragraphs에 맡긴다
            for column in similarity.T:
                hits.extend(hit(int(row), column) for row in np.argsort(-column)[:related_paragraphs.PER_QUERY])
        else:
            team = slice(offsets[team_id], offsets[team_id] + len(chunks.owners))
            for column, bm25 in zip(similarity.T, bm25_by_query, strict=True):
                hits.extend(_hybrid_hits(column, bm25[team], hit))
        if paragraphs := top_paragraphs(hits, min_similarity, keyword=keyword):
            by_team[team_id] = paragraphs
    return by_team


class _TeamChunks:
    """한 팀 문서들의 청크를 한 줄로 이어 붙인 것. 줄 번호(row) → ChunkHit."""

    def __init__(self, documents: list[IndexedDocument]) -> None:
        self.documents = documents
        self.matrix = np.concatenate([doc.vectors for doc in documents])                    # (청크 수, 차원)
        self.owners = np.repeat(np.arange(len(documents)), [len(doc.texts) for doc in documents])   # 줄 → 문서 번호
        self.starts = np.cumsum([0] + [len(doc.texts) for doc in documents])                # 문서마다 첫 줄

    def hit(self, row: int, column: np.ndarray, **extra) -> ChunkHit:
        """row번째 청크의 검색 결과. column: 질문 하나에 대한 유사도. extra: 키워드 섞기의 hybrid_score·keyword_rank."""
        doc = self.documents[self.owners[row]]
        index = int(row - self.starts[self.owners[row]])   # 그 문서 안에서 몇 번째 청크인지
        return ChunkHit(
            chunk_id=int(row),   # 팀 안에서만 겹치지 않으면 된다 (같은 청크를 한 번만 남기는 데 쓴다)
            document_id=0, version_id=0, document_name=doc.name, chunk_idx=index,
            heading=doc.headings[index] or None, text=doc.texts[index],
            metadata=[{"location": doc.locations[index]}] if doc.locations else [],
            similarity=float(column[row]), **extra,
        )


def _hybrid_hits(similarity: np.ndarray, bm25: np.ndarray, hit) -> list[ChunkHit]:
    """질문 하나의 팀 청크 점수 → 운영 search_chunks(query_text=…, limit=PER_QUERY)와 같은 순서의 결과.

    벡터 가까운 순 HYBRID_CANDIDATES개와 BM25 높은 순(점수 > 0, 질문 단어가 하나라도 있는 청크) 같은 수를 운영 fuse_rankings로 합친다.
    """
    vector_rows = [SimpleNamespace(chunk_id=int(row), version_number=None)
                   for row in np.argsort(-similarity, kind="stable")[:HYBRID_CANDIDATES]]
    keyword_order = [int(row) for row in np.argsort(-bm25, kind="stable") if bm25[row] > 0][:HYBRID_CANDIDATES]
    keyword_rows = [SimpleNamespace(chunk_id=row, version_number=None) for row in keyword_order]
    fused, _, scores = fuse_rankings(vector_rows, keyword_rows, scope="head", candidates=HYBRID_CANDIDATES)
    ranks = {row: rank for rank, row in enumerate(keyword_order, 1)}
    return [hit(row.chunk_id, similarity, hybrid_score=scores[row.chunk_id], keyword_rank=ranks.get(row.chunk_id))
            for row in fused[:related_paragraphs.PER_QUERY]]


# ───────────── 4-2ⓐ 키워드 검색 (BM25, 운영과 같은 ParadeDB Lindera) ─────────────

# 운영 색인(docker/postgres/migrations/04_hybrid_search.sql)과 같은 분석기. 검색은 운영 retrieval/keyword.py와 같은 ||| 와 pdb.score
_KEYWORD_SQL = (
    "CREATE EXTENSION IF NOT EXISTS pg_search",
    "CREATE TEMP TABLE judge_keyword_chunks (chunk_id int PRIMARY KEY, body text NOT NULL)",
    "CREATE INDEX ON judge_keyword_chunks USING paradedb (chunk_id, (body::pdb.lindera('korean')))",
)
_KEYWORD_SEARCH = "SELECT chunk_id, pdb.score(chunk_id) FROM judge_keyword_chunks WHERE body ||| $1"


def keyword_scores(texts: list[str], queries: list[str]) -> list[np.ndarray]:
    """질문마다 청크 BM25 점수 (질문 단어가 하나도 없는 청크는 0). 줄 순서는 texts와 같다.

    로컬 DB(.env의 POSTGRES_*, docker compose의 postgres)에 임시 표를 만들어 색인·검색하고 롤백한다 → DB에 아무것도 남지 않는다.
    DB가 꺼져 있으면 연결 오류가 난다 (루트에서 docker compose up -d postgres).
    """
    if not texts or not queries:
        return [np.zeros(len(texts)) for _ in queries]
    return asyncio.run(_keyword_scores(texts, queries))


async def _keyword_scores(texts: list[str], queries: list[str]) -> list[np.ndarray]:
    conn = await asyncpg.connect(
        host=settings.POSTGRES_HOST, port=settings.POSTGRES_PORT, user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD, database=settings.POSTGRES_DB,
    )
    transaction = conn.transaction()
    await transaction.start()
    try:
        await conn.execute(_KEYWORD_SQL[0])
        await conn.execute(_KEYWORD_SQL[1])
        await conn.copy_records_to_table("judge_keyword_chunks", records=list(enumerate(texts)))
        await conn.execute(_KEYWORD_SQL[2])   # 넣은 뒤 색인한다 (운영처럼 단어 희소도는 표 전체로 센다)
        result = []
        for query in queries:
            scores = np.zeros(len(texts))
            for chunk_id, score in await conn.fetch(_KEYWORD_SEARCH, query):
                scores[chunk_id] = score
            result.append(scores)
        return result
    finally:
        await transaction.rollback()
        await conn.close()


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
