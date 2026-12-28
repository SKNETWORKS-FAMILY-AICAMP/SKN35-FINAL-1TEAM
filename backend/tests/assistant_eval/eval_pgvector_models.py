"""Compare real Gemma, BGE-M3 and OpenAI vectors against the same approved HEAD corpus.

The service database stores Gemma vectors. Other models are actually invoked;
ranking is exact cosine search in memory to isolate model quality from ANN.
Only run against the isolated synthetic approval evaluation database.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import numpy as np
from app.core.config import settings
from app.core.enums import ApprovalStatus
from app.db.session import SessionLocal
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.projects.models import Project
from load_eval_docset import DOCSET, PROJECTS, head_files
from openai import OpenAI
from retrieval_gold import GOLD
from sqlalchemy import select, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "chunk_eval"))
from run_chunk_eval import evaluate, summarize


def normalized(values):
    result = np.asarray(values, dtype=np.float32)
    norm = np.linalg.norm(result, axis=1, keepdims=True)
    if not np.all(np.isfinite(result)) or np.any(norm == 0):
        raise ValueError("Invalid embedding returned by actual model")
    return result / norm


async def load_corpus():
    revision = model_revision()
    corpus, vectors = {}, {}
    async with SessionLocal() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        database = await db.scalar(text("SELECT current_database()"))
        if not database.startswith("pgvector_eval_"):
            raise RuntimeError("Only the synthetic pgvector_eval_* database may be used")
        for tag, (folder, name) in PROJECTS.items():
            rows = (await db.execute(select(DocumentVersion.name, DocumentChunk.heading, DocumentChunk.text,
                                            DocumentChunk.embedding)
                .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
                .join(Document, Document.head_version_id == DocumentVersion.version_id)
                .join(Project, Project.project_id == Document.project_id)
                .join(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
                .where(Project.name == name, Document.is_deleted == "N", DocumentApproval.status == ApprovalStatus.APPROVED,
                       DocumentChunk.model_revision == revision).order_by(DocumentChunk.chunk_id))).all()
            expected = set(head_files(DOCSET / folder))
            if {r.name for r in rows} != expected:
                raise RuntimeError(f"{tag}: actual approved HEAD corpus does not match the complete evaluation document set")
            corpus[tag] = [{"doc": r.name, "heading": r.heading, "text": r.text} for r in rows]
            vectors[tag] = normalized([r.embedding for r in rows])
    return corpus, vectors, revision


def openai_vectors(client, model, texts):
    result = []
    for start in range(0, len(texts), 32):
        batch = texts[start:start + 32]
        response = client.embeddings.create(model=model, input=batch)
        items = sorted(response.data, key=lambda item: item.index)
        if [item.index for item in items] != list(range(len(batch))):
            raise RuntimeError("OpenAI returned incomplete embeddings")
        result.extend(item.embedding for item in items)
    return normalized(result)


def main(args):
    if args.out.exists():
        raise FileExistsError("Choose a new output file")
    corpus, gemma_vectors, revision = asyncio.run(load_corpus())
    questions = [row[1] for row in GOLD]
    result = {"corpus": {tag: len(chunks) for tag, chunks in corpus.items()}, "gemma_revision": revision, "models": {}}
    args.out.parent.mkdir(parents=True, exist_ok=True)

    def save(name, vectors, query_vectors, seconds, document_source):
        rows = evaluate(corpus, vectors, GOLD, query_vectors)
        result["models"][name] = {"summary": summarize(rows), "rows": rows,
                                  "elapsed_seconds": seconds, "document_vectors": document_source}
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(name, result["models"][name]["summary"], flush=True)

    gemma = get_embedder(revision)
    started = time.perf_counter()
    save("embeddinggemma-300m", gemma_vectors, normalized([gemma.embed_query(q) for q in questions]),
         time.perf_counter() - started, "stored actual production vectors")

    from sentence_transformers import SentenceTransformer
    bge = SentenceTransformer("BAAI/bge-m3", device=settings.EMBEDDING_DEVICE or "cpu")
    started = time.perf_counter()
    bge_vectors = {tag: normalized(bge.encode([c["text"] for c in chunks], batch_size=8, show_progress_bar=True))
                   for tag, chunks in corpus.items()}
    save("bge-m3", bge_vectors, normalized(bge.encode(questions, batch_size=8)),
         time.perf_counter() - started, "fresh real BGE-M3 embeddings")

    if not args.allow_openai:
        raise SystemExit("OpenAI not executed: --allow-openai required for sending masked synthetic corpus externally")
    started = time.perf_counter()
    with OpenAI(api_key=settings.OPENAI_API_KEY, timeout=60, max_retries=2) as client:
        openai_corpus = {tag: openai_vectors(client, args.openai_model, [c["text"] for c in chunks])
                         for tag, chunks in corpus.items()}
        save(args.openai_model, openai_corpus, openai_vectors(client, args.openai_model, questions),
             time.perf_counter() - started, "fresh real OpenAI API embeddings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--allow-openai", action="store_true")
    parser.add_argument("--openai-model", default="text-embedding-3-small")
    main(parser.parse_args())
