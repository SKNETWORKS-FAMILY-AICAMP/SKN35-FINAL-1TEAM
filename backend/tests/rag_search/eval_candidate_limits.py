"""같은 질문에서 하이브리드 검색 후보 10개와 20개를 비교한다.

파서 테스트 데이터, 로컬 벡터 전수 검색과 BM25를 사용한다. 측정 시간은
질문 임베딩부터 재랭킹이 끝날 때까지이며, 문서 임베딩과 모델 준비는 제외한다.
"""

import argparse
import json
import subprocess
from statistics import mean, median
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import torch

from eval_natural_queries import QUESTIONS, quote
from eval_query_strategies import CASES, LocalBM25, load_passages, rank_of_all

from app.intelligence.embedding.factory import get_embedder
from app.intelligence.retrieval.fusion import fuse_rankings
from app.intelligence.retrieval.reranker import score_passages
from app.pipeline.chunking.chunk import document_input


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retry", action="store_true", help="기존 후보 10개 평가에서 실패한 세 질문을 비교한다.")
    parser.add_argument("--paradedb-container", help="비어 있는 임시 ParadeDB 컨테이너를 사용한다.")
    args = parser.parse_args()
    torch.set_num_threads(4)
    passages = load_passages()
    texts = [text for _, text in passages]
    embedder = get_embedder()
    embeddings = np.asarray(embedder.embed_documents([document_input(text) for text in texts]))
    bm25 = LocalBM25(texts)
    rows = [SimpleNamespace(chunk_id=index, version_number=1) for index in range(len(texts))]

    def sql(statement):
        return subprocess.run(
            ["docker", "exec", "-i", "-e", "PGCLIENTENCODING=UTF8", args.paradedb_container,
             "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres"],
            input=statement, encoding="utf-8", capture_output=True, check=True,
        ).stdout.splitlines()

    if args.paradedb_container:
        values = ",".join(f"({i},{quote(text)},'{vector.tolist()}')"
                          for i, (text, vector) in enumerate(zip(texts, embeddings, strict=True)))
        sql("BEGIN; CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_search;"
            "CREATE TABLE retry_chunks(id int PRIMARY KEY, body text, emb vector(768));"
            f"INSERT INTO retry_chunks VALUES {values};"
            "CREATE INDEX retry_bm ON retry_chunks USING paradedb(id,(body::pdb.lindera('korean'))); COMMIT;")

    def search(question, limit):
        start = perf_counter()
        vector = embedder.embed_query(question)
        if args.paradedb_container:
            lists = sql(
                f"SELECT ARRAY(SELECT id FROM retry_chunks ORDER BY emb <=> '{vector}',id LIMIT {limit});"
                f"SELECT ARRAY(SELECT id FROM retry_chunks WHERE body ||| {quote(question)} "
                f"ORDER BY pdb.score(id) DESC,id LIMIT {limit});"
            )
            vector_ids, keyword_ids = [
                [int(value) for value in line.strip("{}").split(",") if value] for line in lists
            ]
        else:
            vector_ids = np.argsort(-(embeddings @ vector), kind="stable")[:limit]
            keyword_ids = bm25.search(question)[:limit]
        ranked, _, _ = fuse_rankings(
            [rows[index] for index in vector_ids],
            [rows[index] for index in keyword_ids],
            scope="head",
            candidates=limit,
        )
        candidates = [row.chunk_id for row in ranked[:limit]]
        scores = score_passages(question, [texts[index] for index in candidates])
        final = sorted(zip(candidates, scores, strict=True), key=lambda pair: -pair[1])[:5]
        return candidates, [index for index, _ in final], round((perf_counter() - start) * 1000)

    search("검색 준비", 20)
    questions = [(case, question) for case, (question, _) in CASES.items()] + QUESTIONS
    if args.retry:
        compare_retries(search, passages, questions)
        return
    results = {10: [], 20: []}
    for index, (case, question) in enumerate(questions, 1):
        groups = [
            {i for i, (name, text) in enumerate(passages) if name.endswith(".pdf") and marker in text}
            for marker in CASES[case][1]
        ]
        if not all(groups):
            raise ValueError(f"{case}: 기준 근거가 파서 테스트 데이터에 없습니다.")
        for limit in ((10, 20) if index % 2 else (20, 10)):
            candidates, final, ms = search(question, limit)
            result = dict(index=index, case=case, limit=limit, ms=ms,
                          candidate_rank=rank_of_all(candidates, groups),
                          final_rank=rank_of_all(final, groups))
            results[limit].append(result)
            print(json.dumps(result), flush=True)

    for limit, measurements in results.items():
        times = [row["ms"] for row in measurements]
        print(json.dumps(dict(limit=limit, count=len(measurements),
                              candidate_hits=sum(row["candidate_rank"] > 0 for row in measurements),
                              final_hits=sum(row["final_rank"] > 0 for row in measurements),
                              mean_ms=round(mean(times)), median_ms=round(median(times)))), flush=True)


def compare_retries(search, passages, questions):
    # 이전 후보 10개 평가에서 최종 5개에 정답 근거를 모두 넣지 못한 질문.
    rewrites = {
        9: "IF-023 인터페이스 사용 업무 단계",
        10: "ERP 재고 수신 주기 및 PG 응답 타임아웃 시 승인 재요청 여부",
        17: "카드 인증 완료 후 PG 응답 타임아웃 시 승인 재요청 여부",
    }
    for index, rewritten_query in rewrites.items():
        case, question = questions[index - 1]
        groups = [
            {i for i, (name, text) in enumerate(passages) if name.endswith(".pdf") and marker in text}
            for marker in CASES[case][1]
        ]
        _, initial, initial_ms = search(question, 10)
        def run(query, limit):
            candidates, final, ms = search(query, limit)
            return {
                "candidate_rank": rank_of_all(candidates, groups),
                "final_rank": rank_of_all(final, groups),
                "search_ms": ms,
            }

        if index == 10:
            rewritten = run(rewritten_query, 10)
            original = run(question, 20)
        else:
            original = run(question, 20)
            rewritten = run(rewritten_query, 10)
        print(json.dumps({
            "index": index, "case": case, "question": question,
            "initial_rank": rank_of_all(initial, groups), "initial_ms": initial_ms,
            "original_20": original, "rewrite_10": {"query": rewritten_query, **rewritten},
        }, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
