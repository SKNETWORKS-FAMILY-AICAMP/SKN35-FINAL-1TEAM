"""Reindex the already-approved evaluation corpus using the real worker code.

Only the isolated evaluation DB may be modified. Preserve all approval records
and source files. Verify every resulting chunk's input hash and code fingerprint.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from eval_pgvector_approval import scope_tests, verify_isolation
from load_eval_docset import PROJECTS
from sqlalchemy import select, text

from app.core.config import settings
from app.core.enums import ApprovalStatus
from app.db.session import SessionLocal
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.intelligence.embedding.factory import model_revision
from app.organizations.models import User
from app.pipeline.chunking.chunk import document_input
from app.pipeline.chunking.hashing import embedding_input_hash
from app.projects.models import Project
from app.worker.tasks.embedding import _embed_version, _source_hashes


async def verify_scope(out: Path):
    if out.exists():
        raise FileExistsError(out)
    async with SessionLocal() as db:
        users = {u.name: u for u in (await db.scalars(select(User))).all()}
        projects = {p.name: p for p in (await db.scalars(select(Project))).all()}
    for tag, (_, name) in PROJECTS.items():
        await scope_tests(projects[name], [users[f"{tag}-{role}"] for role in ("PM", "owner", "other")],
                          users["nonmember"], users["foreign member"], out)
    evidence = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    if len(evidence) != 40 or not all(row["passed"] for row in evidence):
        raise RuntimeError("Incomplete post-reindex scope evidence")


async def main(out: Path):
    verify_isolation()
    async with SessionLocal() as db:
        actual = await db.scalar(text("SELECT current_database()"))
        if actual != settings.POSTGRES_DB:
            raise RuntimeError("Wrong database")
        rows = (await db.execute(select(DocumentVersion.version_id, DocumentVersion.name,
                                        DocumentVersion.version_number, Document.head_version_id)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .join(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
            .where(DocumentApproval.status == ApprovalStatus.APPROVED, Document.is_deleted == "N")
            .order_by(Document.document_id, DocumentVersion.version_number))).all()
    if len(rows) != 65 or sum(row.version_id == row.head_version_id for row in rows) != 33:
        raise RuntimeError("Expected the complete isolated 65-version/33-HEAD evaluation corpus")
    revision = model_revision()
    hashes = _source_hashes()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise FileExistsError(out)
    with out.open("w", encoding="utf-8") as log:
        for index, row in enumerate(rows, 1):
            start = time.perf_counter()
            count = await _embed_version(row.version_id)
            async with SessionLocal() as db:
                chunks = (await db.scalars(select(DocumentChunk).where(DocumentChunk.version_id == row.version_id))).all()
            if not chunks or any(
                c.model_revision != revision or any(getattr(c, k) != v for k, v in hashes.items())
                or c.text_hash != embedding_input_hash(document_input(c.text, c.heading)) for c in chunks
            ):
                raise RuntimeError(f"Stale or invalid vectors after reindex: {row.version_id}")
            record = {"version_id": row.version_id, "filename": row.name, "version": row.version_number,
                      "is_head": row.version_id == row.head_version_id, "chunks": len(chunks),
                      "worker_return": count, "seconds": time.perf_counter() - start}
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
            log.flush()
            print(f"{index}/{len(rows)} {row.name} v{row.version_number} ({len(chunks)} chunks)", flush=True)
        await verify_scope(out.with_name("scope.jsonl"))
        log.write(json.dumps({"type": "completed", "code_hashes": hashes, "revision": revision,
                              "scope_tests_passed": 40}) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    asyncio.run(main(parser.parse_args().out))
