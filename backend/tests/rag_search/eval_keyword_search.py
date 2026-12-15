"""Compare PostgreSQL FTS and pg_search on the local Compose database's HEADs.

Start an isolated test database first:
    docker run --rm -d --name skn35-keyword-eval --network none --cpus 2 --memory 1g -e POSTGRES_HOST_AUTH_METHOD=trust paradedb/paradedb:v0.27.2-pg16
From the repository root, with backend dependencies and kiwipiepy installed:
    python backend/tests/rag_search/eval_keyword_search.py
    docker stop skn35-keyword-eval
The evaluation labels refer to the current local fixture's chunk IDs.
"""

import json
import re
import subprocess
import sys
from pathlib import Path
from statistics import mean

from kiwipiepy import Kiwi

CASES = (
    ("CHG-005 변경 승인", {241}),
    ("SFR-017 배송 단계 조회", {175, 262}),
    ("SER-003 회원 탈퇴 주문 정보 보관", {202, 289}),
    ("회원가입할 때 비밀번호 조건이 어떻게 되나요?", {159, 246}),
    ("이메일 주소를 회원정보에서 수정할 수 있나요?", {163, 250}),
    ("송장번호로 택배가 어디까지 왔는지 확인", {175, 262}),
    ("로그인 유지하지 않으면 세션이 언제 끝나나요?", {200, 287}),
    ("결제 승인 요청이 타임아웃되면 재승인하나요?", {203, 290}),
    ("ERP 재고 변경이 쇼핑몰에 몇 분 내 반영되나요?", {204, 291}),
    ("구 쇼핑몰 회원 데이터 이행 정합성을 어떻게 검증하나요?", {205, 292}),
    ("동시 사용자 천 명 상품 검색 API 응답 시간", {198, 285}),
    ("비밀번호와 휴대폰번호는 각각 어떻게 암호화하나요?", {199, 286}),
    ("월간 서비스 가용률 목표", {201, 288}),
    ("비회원 주문 허용 여부를 누가 결정하나요?", {206, 293}),
)
IDENTIFIER = re.compile(r"(\b[A-Za-z]+-\d+\b)")


def postgres(sql, container="service"):
    connection = (
        ["sh", "-c", 'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"']
        if container == "service"
        else ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres"]
    )
    result = subprocess.run(
        ["docker", "exec", "-i", "-e", "PGCLIENTENCODING=UTF8", container, *connection],
        input=sql, text=True, encoding="utf-8", capture_output=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def tokenize(kiwi, value):
    terms = []
    for index, segment in enumerate(IDENTIFIER.split(value)):
        if index % 2:
            terms.append(segment.replace("-", "").lower())
        else:
            terms.extend(
                token.form.lower()
                for token in kiwi.tokenize(segment)
                if token.tag.startswith(("NN", "XR", "VV", "VA")) or token.tag in {"SL", "SN"}
                if token.form.isalnum()
            )
    return terms


def literal(value):
    return "'" + value.replace("'", "''") + "'"


def compare(corpus, embeddings, queries, vectors):
    payload = literal(json.dumps([
        {"id": key, "text": " ".join(tokens), "embedding": embeddings[key]}
        for key, tokens in corpus.items()
    ]))
    statements = []
    for _ in range(11):
        for tokens, vector in zip(queries, vectors, strict=True):
            fts = literal(" | ".join(sorted(tokens)))
            bm25 = literal(" ".join(sorted(tokens)))
            statements.extend([
                f"SELECT pg_temp.measure($q$SELECT id FROM keyword_eval "
                f"WHERE tokens @@ to_tsquery('simple', {fts}) "
                f"ORDER BY ts_rank_cd(tokens, to_tsquery('simple', {fts})) DESC, id LIMIT 20$q$);",
                f"SELECT pg_temp.measure($q$SELECT id FROM keyword_eval "
                f"WHERE text ||| {bm25} ORDER BY pdb.score(id) DESC, id LIMIT 20$q$);",
                f"SELECT pg_temp.measure($q$SELECT id FROM keyword_eval "
                f"ORDER BY embedding <=> {literal(json.dumps(vector))}::vector LIMIT 20$q$);",
            ])
    return postgres(f"""
        SET standard_conforming_strings = on;
        BEGIN;
        CREATE EXTENSION IF NOT EXISTS vector;
        CREATE EXTENSION IF NOT EXISTS pg_search;
        CREATE TABLE keyword_eval AS
        SELECT id, text, to_tsvector('simple', text) AS tokens, embedding::vector(768)
        FROM jsonb_to_recordset({payload}::jsonb) AS row(id bigint, text text, embedding text);
        CREATE INDEX keyword_eval_fts ON keyword_eval USING gin(tokens);
        CREATE INDEX keyword_eval_bm25 ON keyword_eval
            USING paradedb(id, (text::pdb.whitespace)) WITH (key_field = 'id');
        CREATE INDEX ON keyword_eval USING hnsw(embedding vector_cosine_ops);
        ANALYZE keyword_eval;
        SELECT json_build_object(
            'pg_search', (SELECT extversion FROM pg_extension WHERE extname = 'pg_search'),
            'fts_index_bytes', pg_relation_size('keyword_eval_fts'),
            'bm25_index_bytes', pg_relation_size('keyword_eval_bm25')
        );
        CREATE FUNCTION pg_temp.measure(query text) RETURNS json LANGUAGE plpgsql AS $$
        DECLARE
            started timestamptz := clock_timestamp();
            hits bigint[];
        BEGIN
            EXECUTE 'SELECT ARRAY(' || query || ')' INTO hits;
            RETURN json_build_array(hits, extract(epoch FROM clock_timestamp() - started) * 1000);
        END
        $$;
        {"\n".join(statements)}
        ROLLBACK;
    """, container="skn35-keyword-eval")


def first_rank(results, expected):
    return next((rank for rank, key in enumerate(results[:10], 1) if key in expected), 0)


def rrf(*rankings):
    scores = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
    return sorted(scores, key=lambda key: (-scores[key], key))


def main():
    rows = postgres("""
        SELECT json_build_array(c.chunk_id, c.heading, c.text, c.embedding::text, c.model_revision)
        FROM document_chunk c JOIN document d ON c.version_id = d.head_version_id
        WHERE d.is_deleted = 'N' ORDER BY c.chunk_id;
    """)
    kiwi = Kiwi()
    assert "승인" in tokenize(kiwi, "승인을") and "chg005" in tokenize(kiwi, "CHG-005")
    corpus = {key: tokenize(kiwi, text if heading and text.startswith(heading)
                            else f"{heading or ''} {text}") for key, heading, text, _, _ in rows}
    if not corpus or not all(expected <= corpus.keys() for _, expected in CASES):
        raise SystemExit("The local HEAD index does not contain the evaluation fixture IDs.")

    revisions = {revision for _, _, _, _, revision in rows}
    if len(revisions) != 1:
        raise SystemExit("HEAD chunks must share one embedding model revision.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.intelligence.embedding.factory import get_embedder

    embedder = get_embedder(revisions.pop())
    vectors = [list(map(float, embedder.embed_query(query))) for query, _ in CASES]
    queries = [set(tokenize(kiwi, query)) for query, _ in CASES]
    embeddings = {key: vector for key, _, _, vector, _ in rows}
    metadata, *measurements = compare(corpus, embeddings, queries, vectors)
    print(metadata)
    print(f"HEAD chunks: {len(corpus)}, labeled queries: {len(CASES)}")
    ranks = []
    names = ("FTS", "BM25", "Vector", "FTS+RRF", "BM25+RRF")
    for index, (query, expected) in enumerate(CASES):
        fts, bm25, vector = [row[0] for row in measurements[3 * index : 3 * index + 3]]
        rankings = (fts, bm25, vector, rrf(fts, vector), rrf(bm25, vector))
        positions = [first_rank(hits, expected) for hits in rankings]
        ranks.append(positions)
        print(f"{query}: " + ", ".join(f"{name}={pos or '-'}" for name, pos in zip(names, positions)))
    for name, positions in zip(names, zip(*ranks), strict=True):
        print(
            f"{name}: Hit@1={sum(pos == 1 for pos in positions)}/{len(positions)}, "
            f"Hit@3={sum(0 < pos <= 3 for pos in positions)}/{len(positions)}, "
            f"Hit@10={sum(bool(pos) for pos in positions)}/{len(positions)}, "
            f"MRR@10={mean(1 / pos if pos else 0 for pos in positions):.3f}"
        )
    for offset, name in enumerate(names[:3]):
        durations = sorted(row[1] for row in measurements[3 * len(CASES) + offset :: 3])
        print(f"{name} warm server p95: {durations[(95 * len(durations) + 99) // 100 - 1]:.3f} ms")


if __name__ == "__main__":
    main()
