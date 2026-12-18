"""챗봇 검색 평가용 데이터: 문서세트 A·B의 HEAD(문서별 가장 높은 버전)를 평가 전용 프로젝트 2개에 올린다.

실제 서비스와 같은 파싱·청킹·임베딩(app.worker.tasks.embedding._embed_version)을 쓴다. 승인 흐름은 거치지 않고
문서·버전 행을 바로 HEAD로 만든다. 질문자는 --user 한 명(PM)이라 모든 문서를 볼 수 있다 (권한 평가는 따로 한다).
기존 프로젝트는 건드리지 않는다. 다시 실행하면 청크가 없는 버전만 다시 만든다.

backend 폴더에서 (로컬 DB·Redis가 떠 있어야 한다. 처음 한 번은 Docling 파싱·임베딩으로 오래 걸린다):
    PYTHONPATH=. uv run python tests/assistant_eval/load_eval_docset.py --user 3
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import re
import sys
import time
from pathlib import Path

from sqlalchemy import func, select

from app.core.enums import DocumentGrade
from app.db.session import SessionLocal, engine
from app.documents.models import Document, DocumentChunk, DocumentVersion
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectMemberRole
from app.storage import get_storage
from app.storage.keys import company_key
from app.worker.tasks.embedding import _embed_version

DOCSET = Path(__file__).resolve().parents[3] / "data" / "docset" / "1_문서세트"
# 질문셋의 프로젝트 열(A·B) → 문서세트 폴더, 평가 프로젝트 이름
PROJECTS = {
    "A": ("26.11.19쇼핑몰A", "[챗봇평가] 쇼핑몰A"),
    "B": ("26.11.20구매B", "[챗봇평가] 구매B"),
}
_VERSION_DIR = re.compile(r"^v(\d+)$")


def head_files(folder: Path) -> dict[str, tuple[int, Path]]:
    """파일 이름 → (가장 높은 버전, 경로). 엑셀 잠금 파일(~$)은 뺀다."""
    heads: dict[str, tuple[int, Path]] = {}
    for version_dir in folder.iterdir():
        match = _VERSION_DIR.match(version_dir.name)
        if not match or not version_dir.is_dir():
            continue
        number = int(match.group(1))
        for path in version_dir.iterdir():
            newer = path.name not in heads or heads[path.name][0] < number
            if path.is_file() and not path.name.startswith("~$") and newer:
                heads[path.name] = (number, path)
    return dict(sorted(heads.items()))


async def ensure_project(db, user: User, name: str) -> tuple[Project, ProjectMember]:
    project = await db.scalar(select(Project).where(Project.company_id == user.company_id, Project.name == name))
    if project is None:
        project = Project(company_id=user.company_id, name=name)
        db.add(project)
        await db.flush()
    member = await db.scalar(select(ProjectMember).where(
        ProjectMember.project_id == project.project_id, ProjectMember.user_id == user.user_id))
    if member is None:
        member = ProjectMember(project_id=project.project_id, user_id=user.user_id, role=ProjectMemberRole.PM)
        db.add(member)
        await db.flush()
    return project, member


async def ensure_document(db, project: Project, member: ProjectMember, tag: str,
                          filename: str, number: int, path: Path) -> int:
    """이 이름의 HEAD 버전 ID. 없으면 원본을 저장소에 올리고 문서·버전 행을 만든다."""
    existing = await db.scalar(
        select(DocumentVersion.version_id)
        .join(Document, Document.head_version_id == DocumentVersion.version_id)
        .where(Document.project_id == project.project_id, DocumentVersion.name == filename)
    )
    if existing is not None:
        return existing
    data = path.read_bytes()
    key = company_key(project.company_id, "head", f"chatbot_eval_{tag}_v{number}_{filename}")
    with path.open("rb") as file:
        get_storage().save(key, file)
    document = Document(project_id=project.project_id)
    db.add(document)
    await db.flush()
    version = DocumentVersion(
        document_id=document.document_id, name=filename, upload_user=member.project_member_id,
        version_number=number, s3_path=key, file_hash=hashlib.sha256(data).hexdigest(),
        document_grade=DocumentGrade.PROJECT_PRIVATE,
    )
    db.add(version)
    await db.flush()
    document.head_version_id = version.version_id
    return version.version_id


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", type=int, required=True, help="평가 프로젝트의 PM이 될 사용자 ID (질문자)")
    parser.add_argument("--project", choices=list(PROJECTS), help="한 프로젝트만")
    options = parser.parse_args()

    targets = [options.project] if options.project else list(PROJECTS)
    pending: list[tuple[str, str, int]] = []
    async with SessionLocal() as db:
        user = await db.get(User, options.user)
        if user is None:
            sys.exit(f"사용자 {options.user}가 없습니다.")
        for tag in targets:
            folder, name = PROJECTS[tag]
            project, member = await ensure_project(db, user, name)
            for filename, (number, path) in head_files(DOCSET / folder).items():
                version_id = await ensure_document(db, project, member, tag, filename, number, path)
                pending.append((tag, filename, version_id))
            print(f"{tag}: project_id={project.project_id} ({name})")
        await db.commit()

    try:
        for tag, filename, version_id in pending:
            async with SessionLocal() as db:
                chunks = await db.scalar(select(func.count()).where(DocumentChunk.version_id == version_id))
            if chunks:
                print(f"  {tag} {filename}: 청크 {chunks}개 (이미 있음)")
                continue
            started = time.perf_counter()
            try:
                await _embed_version(version_id)
            except Exception as exc:  # noqa: BLE001 — 한 문서가 실패해도 나머지는 올린다
                print(f"  {tag} {filename}: 실패 {type(exc).__name__}: {str(exc)[:150]}")
                continue
            async with SessionLocal() as db:
                chunks = await db.scalar(select(func.count()).where(DocumentChunk.version_id == version_id))
            print(f"  {tag} {filename}: 청크 {chunks}개 ({time.perf_counter() - started:.0f}초)")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
