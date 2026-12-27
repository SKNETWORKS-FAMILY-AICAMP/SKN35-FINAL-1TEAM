"""Evaluate the real Gemma document-title input format on the same 1,355 chunks.

No test-specific labels or answer content enter the vectors. Re-encode the actual
masked heading/body, preserving the exact original text for evidence scoring.
No production DB writes. Cache new real vectors by full input and model revision.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import time
from pathlib import Path

import numpy as np
from eval_gemma_query import PREFIX, load_cached_corpus, normalized
from run_chunk_eval import CACHE, GOLD, Gemma, evaluate, summarize

from app.pipeline.chunking.chunk import document_input
from app.pipeline.chunking.hashing import embedding_input_hash


def titled_input(chunk: dict) -> str | None:
    heading = (chunk.get("heading") or "").strip()
    text = chunk["text"]
    if not heading or not text.startswith(heading + "\n"):
        return None
    body = text[len(heading) + 1:]
    if not body.strip():
        return None
    return f"title: {heading} | text: {body}"


def save_cache(path, cache):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(pickle.dumps(cache))
    tmp.replace(path)


def main(args):
    if args.out.exists():
        raise FileExistsError(args.out)
    model = Gemma()
    corpus, baseline, counts = load_cached_corpus(model)
    path = CACHE / f"emb_gemma_title_{model.e.revision}.pkl"
    cache = pickle.loads(path.read_bytes()) if path.exists() else {}
    matrices = {}
    start = time.perf_counter()
    for tag, chunks in corpus.items():
        inputs = [titled_input(chunk) for chunk in chunks]
        for chunk, candidate in zip(chunks, inputs, strict=True):
            actual = document_input(chunk["text"], chunk["heading"])
            if actual != (candidate or document_input(chunk["text"])) or chunk["hash"] != embedding_input_hash(actual):
                raise RuntimeError("Experiment does not match the production embedding input")
        mapping = {hashlib.sha256(x.encode()).hexdigest(): x for x in inputs if x is not None}
        missing = [(k, x) for k, x in mapping.items() if k not in cache]
        print(f"{tag}: {len(chunks)} chunks, {len(missing)} new actual title inputs", flush=True)
        for i in range(0, len(missing), 32):
            batch = missing[i:i + 32]
            texts = [x for _, x in batch]
            if any(model.count(x) > model.max_len for x in texts):
                raise RuntimeError("Title input would truncate a chunk")
            values = model.e.embed_documents(texts)
            cache.update((key, np.asarray(value, dtype=np.float32)) for (key, _), value in zip(batch, values, strict=True))
            save_cache(path, cache)
            print(f"{tag}: {min(i+32,len(missing))}/{len(missing)} encoded", flush=True)
        matrices[tag] = normalized([baseline[tag][i] if x is None else cache[hashlib.sha256(x.encode()).hexdigest()]
                                    for i, x in enumerate(inputs)])
    q = normalized(model.e._encode([PREFIX + row[1] for row in GOLD]))
    variants = {"original": baseline, "explicit_heading_title": matrices,
                "mean_document_views": {tag: normalized(baseline[tag] + matrices[tag]) for tag in counts},
                "title_weighted_views": {tag: normalized(0.25 * baseline[tag] + 0.75 * matrices[tag]) for tag in counts}}
    results = {}
    for name, matrix in variants.items():
        rows = evaluate(corpus, matrix, GOLD, q)
        results[name] = {"all": summarize(rows), "A": summarize([r for r in rows if r["project"] == "A"]),
                         "B": summarize([r for r in rows if r["project"] == "B"]), "rows": rows}
        print(name, results[name]["all"], flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    selected = max(variants, key=lambda name: (results[name]["A"]["recall@5(전체근거)"], results[name]["A"]["MRR"]))
    args.out.write_text(json.dumps({"counts": counts, "revision": model.e.revision, "seconds": time.perf_counter() - start,
                                   "selected_on_A": selected, "variants": results}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    main(parser.parse_args())
