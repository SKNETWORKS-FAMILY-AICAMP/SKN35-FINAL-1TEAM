from datetime import datetime

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN, DocumentGrade
from app.documents.models import WaitApproval, Document, DocumentVersions


# 승인 대기 문서 데이터 적재 후 반환
async def create_wait_approval(
    db: AsyncSession,
    user_id: int,
    project_id: int,
    created_date: datetime,
    s3_path: str,
    document_name: str
) -> WaitApproval:
    wait_approval = WaitApproval(
        user_id=user_id,
        project_id=project_id,
        created_date=created_date,
        s3_path=s3_path,
        document_name=document_name,
    )

    db.add(wait_approval)
    await db.flush()

    return wait_approval


# 승인 대기 문서 삭제
async def delete_wait_approval(
    db: AsyncSession,
    wait_id: int
) -> WaitApproval:
    wait_approval = await db.get(WaitApproval, wait_id)
    if wait_approval is None:
        return False

    await db.delete(wait_approval)
    await db.flush()

    return True


# 승인 대기 문서 조회
async def get_wait_approval(db: AsyncSession, wait_id: int):
    return await db.scalar(
        select(WaitApproval).where(WaitApproval.wait_id == wait_id)
    )


# 승인 대기 문서 document table 적재
async def create_document(
    db: AsyncSession,
    project_id: int,
    name: str,
    is_deleted: YN,
    created_at: datetime
) -> Document:
    document = Document(
        project_id=project_id,
        name=name,
        is_deleted=is_deleted,
        created_at=created_at
    )

    db.add(document)
    await db.flush()

    return document


# 승인 대기 문서 document_versions table 적재
async def create_document_versions(
    db: AsyncSession,
    document_id: int,
    created_user: int,
    version_number: int,
    base_version_id: int,
    s3_path: str,
    file_hash: str,
    change_note: str,
    document_grade: DocumentGrade,
    created_at: datetime
) -> DocumentVersions:
    document_version = DocumentVersions(
        document_id=document_id,
        created_user=created_user,
        version_number=version_number,
        base_version_id=base_version_id,
        s3_path=s3_path,
        file_hash=file_hash,
        change_note=change_note,
        document_grade=document_grade,
        created_at=created_at
    )

    db.add(document_version)
    await db.flush()

    return document_version
