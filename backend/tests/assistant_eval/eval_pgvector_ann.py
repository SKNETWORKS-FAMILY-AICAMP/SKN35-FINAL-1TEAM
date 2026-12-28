"""Measure real pgvector exact/ANN search using the production search_chunks SQL.

No fake vectors, mocked DB, or assumed index usage. Run against a populated
evaluation database. Natural and forced diagnostic plans are reported separately.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

from app.db.session import SessionLocal
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval.hybrid_search import search_chunks
from app.organizations.models import User
from app.projects.models import Project, ProjectMember
from load_eval_docset import PROJECTS
from retrieval_gold import GOLD
from sqlalchemy import event, select, text

MODES = {
    "exact": ("SET LOCAL enable_indexscan = off", "SET LOCAL enable_indexonlyscan = off",
              "SET LOCAL enable_bitmapscan = off"),
    "natural": (),
    "forced_ann": ("SET LOCAL enable_seqscan = off", "SET LOCAL enable_sort = off"),
}


def uses_hnsw(plan, indexes):
    return (plan.get("Index Name") in indexes
            or any(uses_hnsw(child, indexes) for child in plan.get("Plans", [])))


async def measure(project_id, user, revision, vector, k, mode, indexes, repeats):
    captured = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT") and "document_chunk" in statement and "ORDER BY" in statement:
            captured.append((statement, parameters))

    async with SessionLocal() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        # Pooled connections keep generic plans from an earlier mode; without this the timed query may not use HNSW.
        await db.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
        for command in MODES[mode]:
            await db.execute(text(command))
        connection = await db.connection()
        event.listen(connection.sync_connection, "before_cursor_execute", capture)
        times = []
        try:
            for _ in range(repeats):
                started = time.perf_counter()
                hits = await search_chunks(db, vector, project_id=project_id, user=user,
                                           revision=revision, limit=k)
                times.append((time.perf_counter() - started) * 1000)
        finally:
            event.remove(connection.sync_connection, "before_cursor_execute", capture)
        if not captured:
            raise RuntimeError("Production vector SELECT was not captured")
        statement, parameters = captured[-1]
        raw = (await connection.exec_driver_sql(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, parameters
        )).scalar_one()
        plan = json.loads(raw) if isinstance(raw, str) else raw
        plan = plan[0]
        return {"chunk_ids": [hit.chunk_id for hit in hits], "latency_ms": times,
                "hnsw_used": uses_hnsw(plan["Plan"], indexes), "plan": plan}


def summarize(rows, mode, k):
    group = [row for row in rows if row["k"] == k]
    verified = [row for row in group if row[mode]["hnsw_used"]]
    latencies = sorted(t for row in group for t in row[mode]["latency_ms"])
    ann_latencies = sorted(t for row in verified for t in row[mode]["latency_ms"])
    return {"queries": len(group), "hnsw_queries": len(verified),
            "mean_ms": statistics.mean(latencies), "p50_ms": statistics.median(latencies),
            "p95_ms": latencies[max(0, -(-95 * len(latencies) // 100) - 1)],
            "ann_mean_ms": statistics.mean(ann_latencies) if ann_latencies else None,
            "ann_recall": statistics.mean(row[mode]["recall"] for row in verified) if verified else None}


async def main(args):
    async with SessionLocal() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        database, version = (await db.execute(text("SELECT current_database(), version()"))).one()
        pgvector = await db.scalar(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))
        indexes = set((await db.scalars(text("""
            SELECT i.relname FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
            JOIN pg_class t ON t.oid=x.indrelid JOIN pg_am a ON a.oid=i.relam
            WHERE t.oid='document_chunk'::regclass AND a.amname='hnsw' AND x.indisvalid
        """))).all())
        if not indexes or not pgvector:
            raise RuntimeError("No valid pgvector HNSW index found")
        targets = {}
        for tag, (_, name) in PROJECTS.items():
            if args.project and tag != args.project:
                continue
            pid = (await db.scalars(select(Project.project_id).where(Project.name == name))).one()
            uid = (await db.scalars(select(ProjectMember.user_id).where(
                ProjectMember.project_id == pid, ProjectMember.role == "PM", ProjectMember.is_deleted == "N"
            ))).one()
            targets[tag] = (pid, await db.get(User, uid))
    revision = model_revision()
    embedder = get_embedder(revision)
    rows = []
    for tag, question, _, _ in GOLD:
        if tag not in targets:
            continue
        pid, user = targets[tag]
        vector = embedder.embed_query(question)
        for k in (5, 10):
            row = {"project": tag, "question": question, "k": k}
            for mode in MODES:
                row[mode] = await measure(pid, user, revision, vector, k, mode, indexes, args.repeats)
            exact = set(row["exact"]["chunk_ids"])
            if row["exact"]["hnsw_used"] or len(exact) != k:
                raise RuntimeError("Exact baseline is invalid or has fewer than k results")
            for mode in ("natural", "forced_ann"):
                row[mode]["recall"] = len(exact & set(row[mode]["chunk_ids"])) / len(exact)
            rows.append(row)
        print(f"{tag} {question}: {len(rows)} query/k measurements", flush=True)
    result = {"database": database, "postgres": version, "pgvector": pgvector,
              "revision": revision, "indexes": sorted(indexes), "repeats": args.repeats,
              "summary": {str(k): {mode: summarize(rows, mode, k) for mode in MODES} for k in (5, 10)},
              "rows": rows}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], indent=2), flush=True)
    if any(not row["forced_ann"]["hnsw_used"] for row in rows):
        raise SystemExit("Forced ANN did not use HNSW for all queries; see actual plans in result")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--project", choices=PROJECTS)
    parser.add_argument("--repeats", type=int, default=3)
    arguments = parser.parse_args()
    if arguments.repeats < 1:
        parser.error("--repeats must be positive")
    asyncio.run(main(arguments))
