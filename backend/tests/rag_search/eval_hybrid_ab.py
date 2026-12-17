"""Run on a disposable skn35-rag-ab container (see eval_keyword_search.py).

Use paradedb/paradedb:v0.27.2-pg16 with --network none. Tables are rolled back.
"""
import re
import subprocess
from itertools import combinations, zip_longest
from statistics import mean
from types import SimpleNamespace

from eval_query_strategies import CASES, ID_PATTERN, load_passages, rank_of_all

from app.intelligence.embedding.factory import get_embedder
from app.intelligence.retrieval.fusion import fuse_rankings
from app.intelligence.retrieval.reranker import score_passages
from app.pipeline.chunking.chunk import document_input


def normalize(q):
    def replace(m):
        space = " " if q[m.end():m.end()+1].isalpha() else ""
        return f"{m[1].upper()}-{m[2]}{space}"

    return ID_PATTERN.sub(replace, q)


def split(q):
    return re.split(r"(?<=\?)\s+(?=\S)", q)


def merge(lists):
    return list(dict.fromkeys(i for row in zip_longest(*lists) for i in row if i is not None))


def quote(s):
    return "'" + s.replace("'", "''") + "'"


def search(texts, queries):
    model = get_embedder()
    docs = model.embed_documents([document_input(t) for t in texts])
    sql = ["BEGIN", "CREATE EXTENSION IF NOT EXISTS vector",
           "CREATE EXTENSION IF NOT EXISTS pg_search",
           "CREATE TABLE ab_chunks(chunk_id int PRIMARY KEY, body text, emb vector(768))",
           "INSERT INTO ab_chunks VALUES " + ",".join(
               f"({i},{quote(t)},'{v}')" for i, (t, v) in enumerate(zip(texts, docs, strict=True))),
           "CREATE INDEX ab_bm ON ab_chunks USING paradedb (chunk_id, (body::pdb.lindera('korean')))"]
    for q in queries:
        sql.extend([
            f"SELECT array_agg(chunk_id) FROM (SELECT chunk_id FROM ab_chunks "
            f"ORDER BY emb <=> '{model.embed_query(q)}', chunk_id LIMIT 20) v",
            f"SELECT array_agg(chunk_id) FROM (SELECT chunk_id FROM ab_chunks WHERE body ||| {quote(q)} "
            "ORDER BY pdb.score(chunk_id) DESC, chunk_id LIMIT 20) k",
        ])
    result = subprocess.run(
        ["docker", "exec", "-i", "-e", "PGCLIENTENCODING=UTF8", "skn35-rag-ab",
         "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"],
        input=";\n".join(sql + ["ROLLBACK;"]), encoding="utf-8", capture_output=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr[-1200:])
    lines = iter(result.stdout.splitlines())
    rankings = {}
    for q in queries:
        vec, bm = [[SimpleNamespace(chunk_id=int(i), version_number=1)
                    for i in re.findall(r"\d+", next(lines))] for _ in range(2)]
        assert len(vec) == 20
        hits, _, _ = fuse_rankings(vec, bm, scope="head", candidates=20)
        ids = [h.chunk_id for h in hits[:20]]
        scores = score_passages(q, [texts[i] for i in ids])
        final = sorted(zip(ids, scores, strict=True), key=lambda x: -x[1])
        rankings[q] = ids, [i for i, _ in final[:5]]
        print(q, len(bm), rankings[q][1], flush=True)
    return rankings


def main():
    import torch
    torch.set_num_threads(4)
    passages = load_passages()
    pairs = {a + "+" + b: (q + " " + r, m + n)
             for (a, (q, m)), (b, (r, n)) in combinations(list(CASES.items())[:8], 2) if m != n}
    plans = {}
    for key, (q, markers) in (CASES | pairs).items():
        groups = [{i for i, (name, t) in enumerate(passages) if name.endswith(".pdf") and m in t}
                  for m in markers]
        assert all(groups)
        plans[key] = groups, [[q], [normalize(q)], split(q), split(normalize(q))]
    queries = list(dict.fromkeys(q for _, variants in plans.values() for qs in variants for q in qs))
    print(len(passages), "blocks,", len(queries), "unique searches", flush=True)
    ranks = search([t for _, t in passages], queries)
    for dataset in (CASES, pairs):
        rows = []
        for key in dataset:
            groups, variants = plans[key]
            row = [(rank_of_all(merge([ranks[q][0] for q in qs]), groups),
                    rank_of_all(merge([ranks[q][1] for q in qs])[:5], groups)) for qs in variants]
            print(key, row)
            rows.append(row)
        for method, col in zip(["base", "id", "split", "both"], zip(*rows), strict=True):
            candidates, final = zip(*col)
            print(method, "candidate union", sum(map(bool, candidates)), "final@1/3/5",
                  [sum(0 < r <= k for r in final) for k in (1, 3, 5)],
                  "MRR", round(mean(1/r if r else 0 for r in final), 3))


if __name__ == "__main__":
    main()
