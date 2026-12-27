"""Real approval-to-HEAD-to-embedding integration evaluation on the document set.

Run only on a fresh, dedicated pgvector_eval_* database, local storage and isolated
Redis broker, with the real embedding Celery worker running on that same config.
Pending submissions are fixture setup. Approval uses the real service; the actual
worker must consume the queued work. No mocked DB/storage/LLM or HEAD updates.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from app.core.config import settings
from app.core.enums import ApprovalStatus, DocumentGrade
from app.db.session import SessionLocal
from app.documents.approval_service import approve_document
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.intelligence.embedding.factory import model_revision
from app.intelligence.retrieval.hybrid_search import search_chunks
from app.organizations.models import Company, User, UserStatus
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam
from app.storage import get_storage
from app.storage.keys import company_key
from app.worker.tasks.embedding import _embed_version
from load_eval_docset import DOCSET, PROJECTS, head_files
from sqlalchemy import func, select, text


def verify_isolation():
    if not settings.POSTGRES_DB.startswith("pgvector_eval_") or settings.POSTGRES_HOST not in ("localhost", "127.0.0.1"):
        raise RuntimeError("A dedicated local pgvector_eval_* database is required")
    if settings.STORAGE_BACKEND != "local" or not settings.LOCAL_STORAGE_DIR or not Path(settings.LOCAL_STORAGE_DIR).name.startswith("pgvector_eval_"):
        raise RuntimeError("Dedicated pgvector_eval_* local storage is required")
    for url in (settings.REDIS_URL, settings.CELERY_BROKER_URL or settings.REDIS_URL):
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1") or urlsplit(url).path in ("", "/", "/0"):
            raise RuntimeError("Dedicated local nonzero Redis database is required")


async def count_chunks(version_id):
    async with SessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(DocumentChunk).where(DocumentChunk.version_id == version_id))


async def wait_for_embedding(version_id, timeout):
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        async with SessionLocal() as db:
            version = await db.get(DocumentVersion, version_id)
            state = (version.analysis_metadata or {}).get("embedding", {})
        if state.get("status") == "READY":
            count = await count_chunks(version_id)
            if count:
                return count, time.monotonic() - started
            raise RuntimeError(f"READY without chunks: {version_id}")
        if state.get("status") in ("FAILED", "EMPTY"):
            raise RuntimeError(f"Embedding failed or empty: {version_id}: {state}")
        await asyncio.sleep(2)
    raise TimeoutError(f"Real Celery worker did not finish version {version_id}")


async def create_user(db, company, name):
    user = User(company_id=company.company_id, name=name, email=f"{uuid4().hex}@{company.email_domain}", status=UserStatus.INVITED)
    db.add(user)
    await db.flush()
    return user


async def setup():
    async with SessionLocal() as db:
        actual = await db.scalar(text("SELECT current_database()"))
        if actual != settings.POSTGRES_DB:
            raise RuntimeError("Unexpected connected database")
        if await db.scalar(select(func.count()).select_from(Document)):
            raise RuntimeError("Evaluation database must have no existing documents")
        company = Company(name="pgvector evaluation", email_domain=f"{uuid4().hex}.test")
        foreign = Company(name="foreign evaluation", email_domain=f"{uuid4().hex}.test")
        db.add_all([company, foreign])
        await db.flush()
        outsider = await create_user(db, company, "nonmember")
        external = await create_user(db, foreign, "foreign member")
        targets = {}
        for tag, (_, name) in PROJECTS.items():
            project = Project(company_id=company.company_id, name=name)
            db.add(project)
            await db.flush()
            teams = [ProjectTeam(project_id=project.project_id, name=name) for name in ("owner", "other")]
            db.add_all(teams)
            await db.flush()
            users = [await create_user(db, company, f"{tag}-{name}") for name in ("PM", "owner", "other")]
            members = [ProjectMember(project_id=project.project_id, user_id=user.user_id,
                       role=ProjectMemberRole.PM if i == 0 else ProjectMemberRole.MEMBER,
                       project_team_id=None if i == 0 else teams[i - 1].project_team_id)
                       for i, user in enumerate(users)]
            db.add_all(members)
            await db.flush()
            targets[tag] = (project, users, members)
        await db.commit()
        return company.company_id, outsider, external, targets


def record(out, value):
    with out.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")
    print(json.dumps(value, ensure_ascii=False), flush=True)


async def submit_and_approve(path, company_id, project, users, members, document_id, previous, expected):
    key = company_key(company_id, "temp", f"{uuid4().hex}{path.suffix}")
    with path.open("rb") as source:
        get_storage().save(key, source)
    async with SessionLocal() as db:
        if document_id is None:
            document = Document(project_id=project.project_id)
            db.add(document)
            await db.flush()
            document_id = document.document_id
        version = DocumentVersion(document_id=document_id, name=path.name, upload_user=members[1].project_member_id,
                                  project_team_id=members[1].project_team_id, base_version_id=previous,
                                  s3_path=key, file_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
                                  document_grade=DocumentGrade.PROJECT_PRIVATE)
        db.add(version)
        await db.flush()
        approval = DocumentApproval(version_id=version.version_id, from_user_id=members[1].project_member_id,
                                    to_user_id=members[0].project_member_id)
        db.add(approval)
        await db.flush()
        version_id, approval_id = version.version_id, approval.approval_id
        await db.commit()
    # Actual worker entry point, before approval: must refuse to index the pending version.
    await _embed_version(version_id)
    if await count_chunks(version_id):
        raise AssertionError("Pending version received chunks")
    async with SessionLocal() as db:
        response = await approve_document(db, approval_id, users[0])
    if response.status != ApprovalStatus.APPROVED or response.version_number != expected:
        raise AssertionError(f"Unexpected approval response: {response}")
    async with SessionLocal() as db:
        document = await db.get(Document, document_id)
        approval = await db.get(DocumentApproval, approval_id)
        if document.head_version_id != version_id or approval.status != ApprovalStatus.APPROVED:
            raise AssertionError("Approval did not persist HEAD and approved status")
    return document_id, version_id, approval_id


async def scope_tests(project, users, outsider, external, out):
    revision = model_revision()
    async with SessionLocal() as db:
        head = (await db.execute(select(DocumentChunk.version_id, DocumentChunk.embedding, DocumentVersion.name)
            .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
            .join(Document, Document.head_version_id == DocumentVersion.version_id)
            .where(Document.project_id == project.project_id, DocumentChunk.model_revision == revision)
            .limit(1))).one()
        old = (await db.execute(select(DocumentChunk.version_id, DocumentChunk.embedding, DocumentVersion.name)
            .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .where(Document.project_id == project.project_id, Document.head_version_id != DocumentVersion.version_id,
                   DocumentChunk.model_revision == revision).limit(1))).one()
        # Real DB permission state, rolled back after the checks; not a mocked query.
        version = await db.get(DocumentVersion, head.version_id)
        version.document_grade = DocumentGrade.TEAM_PRIVATE
        await db.flush()
        for label, user, row, scope, should_return in (
            ("authorized_head", users[1], head, "head", True),
            ("other_team", users[2], head, "head", False),
            ("same_company_nonmember", outsider, head, "head", False),
            ("other_company", external, head, "head", False),
            ("non_head_default", users[1], old, "head", False),
            ("approved_history_explicit", users[1], old, "approved", True),
        ):
            for query_text in ("", row.name):
                result = await search_chunks(db, row.embedding, project_id=project.project_id, user=user,
                    revision=revision, version_ids=[row.version_id], scope=scope, query_text=query_text, limit=5)
                passed = bool(result) == should_return and all(hit.version_id == row.version_id for hit in result)
                record(out, {"type": "scope", "project": project.name, "case": label,
                             "search": "hybrid" if query_text else "vector", "returned": len(result), "passed": passed})
                if not passed:
                    raise AssertionError(f"Scope test failed: {label}")
        # Unrestricted search must also exclude forbidden targets, not just
        # return zero for an explicitly requested version ID.
        for label, user, forbidden in (
            ("broad_other_team", users[2], head.version_id),
            ("broad_nonmember", outsider, None),
            ("broad_other_company", external, None),
            ("broad_non_head", users[1], old.version_id),
        ):
            row = old if label == "broad_non_head" else head
            for query_text in ("", row.name):
                hits = await search_chunks(db, row.embedding, project_id=project.project_id, user=user,
                    revision=revision, query_text=query_text, limit=20)
                violations = sum(not hit.is_head or forbidden is None or hit.version_id == forbidden for hit in hits)
                record(out, {"type": "scope", "project": project.name, "case": label,
                             "search": "hybrid" if query_text else "vector", "returned": len(hits),
                             "violations": violations, "passed": violations == 0})
                if violations:
                    raise AssertionError(f"Unrestricted scope test failed: {label}")
        await db.rollback()


async def main(args):
    verify_isolation()
    if args.out.exists():
        raise FileExistsError("Choose a new output file; existing evidence is never overwritten")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    company_id, outsider, external, targets = await setup()
    for tag, (folder, _) in PROJECTS.items():
        project, users, members = targets[tag]
        root = DOCSET / folder
        heads = head_files(root)
        for filename in heads:
            previous = document_id = None
            versions = sorted((int(p.name[1:]), p / filename) for p in root.iterdir()
                              if p.is_dir() and p.name.startswith("v") and p.name[1:].isdigit() and (p / filename).is_file())
            for sequence, (source_version, path) in enumerate(versions, 1):
                document_id, previous, approval_id = await submit_and_approve(path, company_id, project, users, members,
                                                                             document_id, previous, sequence)
                count, seconds = await wait_for_embedding(previous, args.timeout)
                record(args.out, {"type": "approved_embedding", "project": tag, "filename": filename,
                                  "source_version": source_version, "service_version": sequence, "version_id": previous,
                                  "approval_id": approval_id, "chunks": count, "worker_wait_seconds": seconds})
        await scope_tests(project, users, outsider, external, args.out)
    record(args.out, {"type": "completed"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=1800)
    asyncio.run(main(parser.parse_args()))
