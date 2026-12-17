"""Compare production routing with the same retriever forced to use one question."""
import asyncio
import json
import re
from regex_split_baseline import split_question as regex_split
from itertools import combinations
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import torch
from eval_natural_queries import CASES, document_input, fuse_rankings, get_embedder, load_passages, quote, rank_of_all, sql
from app.intelligence.retrieval import retriever
from app.intelligence.retrieval.hybrid_search import ChunkHit


async def main():
    print(await retriever.classify_question("문서 보존 기간은 얼마인가요? 온실 센서는 언제 교정하나요?"), flush=True)
    torch.set_num_threads(4)
    passages = load_passages()
    vectors = get_embedder().embed_documents([document_input(t) for _, t in passages])
    values = ",".join(f"({i},{quote(t)},'{v}')" for i,((_,t),v) in enumerate(zip(passages,vectors)))
    sql("BEGIN; CREATE TABLE chunks(id int PRIMARY KEY, body text, emb vector(768));"
        f"INSERT INTO chunks VALUES {values}; CREATE INDEX idx ON chunks USING paradedb "
        "(id,(body::pdb.lindera('korean'))); COMMIT;")

    async def search_fixture(db, vector, *, query_text, limit, **kwargs):
        lines = sql(f"SELECT array_agg(id) FROM (SELECT id FROM chunks ORDER BY emb <=> '{vector}',id LIMIT 20)a;"
                    f"SELECT array_agg(id) FROM (SELECT id FROM chunks WHERE body ||| {quote(query_text)} "
                    "ORDER BY pdb.score(id) DESC,id LIMIT 20)b;")
        rankings = [[SimpleNamespace(chunk_id=int(i),version_number=1) for i in re.findall(r'\d+',line)] for line in lines]
        hits,_,_ = fuse_rankings(*rankings,scope="head",candidates=limit)
        return [ChunkHit(chunk_id=h.chunk_id,document_id=1,version_id=1,chunk_idx=h.chunk_id,
                         document_name=passages[h.chunk_id][0],text=passages[h.chunk_id][1],
                         heading=None,metadata=[],similarity=0) for h in hits[:limit]]

    cases = dict(CASES)
    for (a,(q,m)),(b,(r,n)) in combinations(list(CASES.items())[:8],2):
        if m != n:
            cases[a+"+"+b] = (q+" "+r,m+n)
    rows = []
    with patch.object(retriever,"search_chunks",search_fixture):
        await retriever.retrieve(None,"검색 준비",project_id=1,user=None)
        for index,(key,(question,markers)) in enumerate(cases.items()):
            groups = [{i for i,(name,t) in enumerate(passages) if name.endswith(".pdf") and m in t} for m in markers]
            assert all(groups)
            for mode in (("regex","llm") if index%2==0 else ("llm","regex")):
                async def split(q):
                    plan = ([retriever.SearchQuery(part) for part in regex_split(q)]
                            if mode == "regex" else await retriever.classify_question(q))
                    parts.extend(part.question for part in plan)
                    # Keep the candidate budget fixed when comparing splitters.
                    return [retriever.SearchQuery(part.question) for part in plan]

                parts = []
                with patch.object(retriever, "split_question", split):
                    start = perf_counter()
                    hits = await retriever.retrieve(None,question,project_id=1,user=None)
                    ms = round((perf_counter()-start)*1000)
                rank = rank_of_all([h.chunk_id for h in hits],groups)
                rows.append(dict(case=key,mode=mode,ms=ms,rank=rank,parts=parts))
                print(key,mode,ms,rank,flush=True)
    Path(__file__).with_name("llm_split_results.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
