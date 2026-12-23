"""Measure Gemma query-side variants against existing real document embeddings.

Use the exact corpus and cached Gemma vectors from the prior chunk evaluation.
No answer-based query rewriting: the transformation sees only the user query.
Project A is the development split; B is reported separately as a project holdout
(not a new independent dataset, since the earlier evaluation already used B).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import re
import time
import unicodedata
from pathlib import Path

import numpy as np
from run_chunk_eval import (
    BASE,
    CACHE,
    CONFIGS,
    DOCSET,
    GOLD,
    PROJECTS,
    Gemma,
    evaluate,
    head_files,
    make_chunks,
    summarize,
)

PREFIX = "task: search result | query: "
REQUEST_END = re.compile(r"(?:\s*(?:알려\s*줘|알려\s*주세요|보여\s*줘|보여\s*주세요|설명해\s*줘|설명해\s*주세요|무엇인가요|무엇인가|뭐야|뭔가요|뭔지|인가요|입니까|인지))\s*$")


def compact_query(query: str) -> str:
    """Strip conversational request endings only; preserve nouns, IDs, numbers and question words."""
    text = unicodedata.normalize("NFKC", query).strip().rstrip("?？!！. ")
    text = " ".join(text.split())
    shortened = REQUEST_END.sub("", text).strip()
    return shortened if len(shortened) >= 2 else text


def normalized(matrix):
    matrix = np.asarray(matrix, dtype=np.float32)
    return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def load_cached_corpus(model):
    corpus = {tag: [] for tag in PROJECTS}
    for tag, (folder, _) in PROJECTS.items():
        for name, (_, path) in head_files(DOCSET / folder).items():
            cache = CACHE / f"parse_{hashlib.sha1(f'{path}{path.stat().st_mtime_ns}'.encode()).hexdigest()}.pkl"
            if not cache.exists():
                raise RuntimeError(f"Missing prior real parse cache: {name}")
            doc = pickle.loads(cache.read_bytes())
            corpus[tag].extend({**chunk, "doc": name} for chunk in make_chunks(CONFIGS[BASE], doc, model.count, model.tokenizer))
    counts = {tag: len(chunks) for tag, chunks in corpus.items()}
    if counts != {"A": 834, "B": 521}:
        raise RuntimeError(f"Corpus differs from previous comparison: {counts}")
    cache = pickle.loads((CACHE / "emb_gemma.pkl").read_bytes())
    vectors = {}
    for tag, chunks in corpus.items():
        keys = [hashlib.sha1(chunk["text"].encode()).hexdigest() for chunk in chunks]
        if any(key not in cache for key in keys):
            raise RuntimeError(f"Missing actual baseline embeddings for {tag}")
        vectors[tag] = normalized([cache[key] for key in keys])
    return corpus, vectors, counts


def main(args):
    if args.out.exists():
        raise FileExistsError(args.out)
    model = Gemma()
    corpus, vectors, counts = load_cached_corpus(model)
    print("Actual cached corpus:", counts, flush=True)
    questions = [row[1] for row in GOLD]
    compact = [compact_query(q) for q in questions]
    start = time.perf_counter()
    raw = normalized(model.e._encode([PREFIX + q for q in questions]))
    compact_vectors = normalized(model.e._encode([PREFIX + q for q in compact]))
    variants = {"original": raw, "compact": compact_vectors, "mean_views": normalized(raw + compact_vectors)}
    summaries = {}
    for name, queries in variants.items():
        rows = evaluate(corpus, vectors, GOLD, queries)
        summaries[name] = {"all": summarize(rows), "A": summarize([r for r in rows if r["project"] == "A"]),
                           "B": summarize([r for r in rows if r["project"] == "B"]), "rows": rows}
        print(name, summaries[name]["all"], flush=True)
    result = {"counts": counts, "revision": model.e.revision, "query_embedding_seconds": time.perf_counter() - start,
              "selection_rule": "Choose on A by Recall@5 then MRR; report B without selecting on B.", "variants": summaries}
    selected = max(variants, key=lambda name: (summaries[name]["A"]["recall@5(전체근거)"], summaries[name]["A"]["MRR"]))
    result["selected_on_A"] = selected
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Selected on A:", selected, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    main(parser.parse_args())
