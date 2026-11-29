import anyio
import hashlib
from uuid import uuid4
import shutil
from pathlib import Path
from datetime import datetime

from fastapi import UploadFile
from fastapi.responses import FileResponse

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AppError, ConflictError, ContentTooLargeError, ForbiddenError, NotFoundError,
)
from app.core.enums import YN

from app.documents.schemas import (
    DocumentUploadResponse, DocumentApproveResponse,
    NewDocumentUploadRequest, UpdateDocumentUploadRequest,
)
from app.organizations.models import User
from app.documents import repository as doc_repo

from app.utils import file_hash

# backend 디렉터리
BASE_DIR = Path(__file__).resolve().parents[2]

# 파일 저장 루트
STORAGE_DIR = BASE_DIR / "storage" / "temp"
HEAD_DIR = BASE_DIR / "storage" / "head"

# 파일 크기 제한: 50MB
MAX_FILE_SIZE = 50 * 1024 * 1024

# 한 번에 읽을 크기: 1MB
CHUNK_SIZE = 1024 * 1024


async def upload_new_document(
    db: AsyncSession, body: NewDocumentUploadRequest, current_user: User,
):
    return await _upload_document(db, body, current_user)


async def upload_updated_document(
    db: AsyncSession, body: UpdateDocumentUploadRequest, current_user: User,
):
    return await _upload_document(db, body, current_user)


async def _upload_document(
    db: AsyncSession,
    body: NewDocumentUploadRequest | UpdateDocumentUploadRequest,
    current_user: User,
):
    stored_path = None
    file_created = False
    try:
        original_filename = body.file.filename
        if (
            not original_filename or original_filename in {".", ".."}
            or Path(original_filename).name != original_filename
            or any(char in original_filename for char in ('\\', '/', ':', '\x00'))
        ):
            raise AppError("올바르지 않은 파일명입니다.")
        
        name = body.name.strip() if body.name is not None else original_filename
        if not name or len(name) > 255:
            raise AppError("문서명은 1자 이상 255자 이하여야 합니다.")

        project = await doc_repo.get_project(db, body.project_id)
        if project is None or project.company_id != current_user.company_id:
            raise NotFoundError("프로젝트를 찾을 수 없습니다.")
        
        uploader = await doc_repo.get_member(db, body.project_id, current_user.user_id)
        if uploader is None:
            raise ForbiddenError("프로젝트 멤버만 문서를 업로드할 수 있습니다.")
        
        team = await doc_repo.get_team(db, body.project_team_id)
        if team is None or team.project_id != body.project_id:
            raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")
        
        if uploader.project_team_id != body.project_team_id:
            raise ForbiddenError("소속 팀의 문서만 업로드할 수 있습니다.")
        
        approver = await doc_repo.get_approver(db, body.to_user_id)
        if approver is None or approver.project_id != body.project_id:
            raise NotFoundError("프로젝트 승인자를 찾을 수 없습니다.")
        
        if approver.is_approval != YN.Y:
            raise ForbiddenError("선택한 멤버에게 승인 권한이 없습니다.")
        
        if approver.project_member_id == uploader.project_member_id:
            raise AppError("본인을 승인자로 지정할 수 없습니다.")

        document = None
        base_version_id = None
        version_number = 1
        if isinstance(body, UpdateDocumentUploadRequest):
            document = await doc_repo.get_document_for_update(db, body.document_id)
            if (
                document is None or document.project_id != body.project_id
                or document.is_deleted == YN.Y
            ):
                raise NotFoundError("문서를 찾을 수 없습니다.")
            
            base = await doc_repo.get_version(db, body.base_version_id)
            if base is None or base.document_id != document.document_id:
                raise AppError("기준 버전이 해당 문서의 버전이 아닙니다.")
            
            # if document.head_version_id != base.version_id:
            #     raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")
            
            if base.project_team_id != body.project_team_id:
                raise ForbiddenError("문서 소유 팀이 일치하지 않습니다.")
            
            if await doc_repo.has_pending_approval(db, document.document_id):
                raise ConflictError("이미 승인 대기 중인 버전이 있습니다.")
            
            base_version_id = base.version_id
            version_number = None # 수정본은 승인할 때 버전 번호를 확정한다.

        await anyio.to_thread.run_sync(lambda: STORAGE_DIR.mkdir(parents=True, exist_ok=True))
        
        stored_filename = f"{uuid4().hex}{Path(original_filename).suffix.lower()}"
        stored_path = STORAGE_DIR / stored_filename
        file_size = 0
        digest = hashlib.sha256()

        async with await anyio.open_file(stored_path, "xb") as output:
            file_created = True
            while chunk := await body.file.read(CHUNK_SIZE):
                file_size += len(chunk)
                if file_size > MAX_FILE_SIZE:
                    raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
                digest.update(chunk)
                await output.write(chunk)

        file_path = stored_path.relative_to(BASE_DIR).as_posix()

        if document is None:
            document = await doc_repo.create_document(db, body.project_id)

        version = await doc_repo.create_document_version(
            db, 
            document_id=document.document_id, 
            project_team_id=body.project_team_id,
            name=name, 
            upload_user=uploader.project_member_id,
            version_number=version_number,
            base_version_id=base_version_id,
            s3_path=file_path, 
            file_hash=digest.hexdigest(),
            change_note=body.change_note, 
            document_grade=body.document_grade,
        )

        approval = await doc_repo.create_document_approval(
            db, 
            version_id=version.version_id, 
            to_user_id=approver.project_member_id,
            from_user_id=uploader.project_member_id,
        )

        response = DocumentUploadResponse(
            document_id=document.document_id, 
            version_id=version.version_id,
            approval_id=approval.approval_id, 
            version_number=version.version_number,
            status=approval.status, 
            original_filename=original_filename,
            stored_filename=stored_filename, 
            file_path=file_path, 
            file_size=file_size,
            user_id=current_user.user_id, 
            project_id=body.project_id,
        )

        # commit 실패까지 이 범위에서 처리해야 임시 파일도 함께 정리할 수 있다.
        await db.commit()

        return response
    except Exception:
        try:
            await db.rollback()
        finally:
            if file_created:
                await anyio.to_thread.run_sync(lambda: stored_path.unlink(missing_ok=True))
        raise
    finally:
        await body.file.close()


async def download_document(file_name: str):

    # 1. 프로젝트 및 사용자별 저장 디렉터리
    download_dir = STORAGE_DIR

    # 2. 파일 경로 검증
    # ../ 등을 이용한 다른 디렉터리 접근 방지
    if (file_name in {".", ".."} or Path(file_name).name != file_name or "\\" in file_name):
        raise AppError("올바르지 않은 파일명입니다.")

    # 3. 다운로드할 파일 경로
    file_path = download_dir / file_name

    # 심볼릭 링크를 통한 경로 이탈도 방지
    if not file_path.resolve().is_relative_to(file_path.resolve()):
        raise AppError("허용되지 않은 파일 경로입니다.")

    # 4. 파일 존재 여부 확인
    if not file_path.is_file():
        raise NotFoundError("파일을 찾을 수 없습니다.")

    # 5. 파일 다운로드 응답
    return FileResponse(
        path=file_path,
        filename=file_name,
        media_type="application/octet-stream",
        content_disposition_type="attachment",
    )


async def approve_document(db, wait_id, project_id, created_user, name):
    upload_dir = HEAD_DIR
    await anyio.to_thread.run_sync(
        lambda: upload_dir.mkdir(
            parents=True,
            exist_ok=True,
        )
    )
    
    # 1. HEAD로 문서 이동
    wait_approval = await doc_repo.get_wait_approval(db, wait_id)
    if not wait_approval:
        raise NotFoundError("데이터를 조회할 수 없습니다.")

    document_name = wait_approval.document_name

    temp_path = STORAGE_DIR / document_name
    head_path = HEAD_DIR / document_name

    shutil.move(temp_path, head_path)
    print('승인 파일 HEAD 이동 완료')
    
    # 2. 새 문서 정보 document table 적재
    current_version_id = 1
    is_deleted: YN = 'N'
    now = datetime.now()
    file_hash_sha256 = file_hash.generate_file_hash(head_path)
    
    try:
        document = await doc_repo.create_document(db, project_id, created_user, name, current_version_id, is_deleted, now)
    except Exception as e:
        raise e
    
    # 3. document_id를 받아 document_versions table 적재
    s3_path = head_path.relative_to(BASE_DIR).as_posix().replace(document_name, '')
    document_id = document.document_id

    try:
        document_version = await doc_repo.create_document_versions(
            db, 
            document_id,
            created_user, 
            current_version_id, 
            None, 
            s3_path,
            file_hash_sha256,
            'change_note', # 문서 parsing pipeline 적용 필요
            'PROJECT_PRIVATE',
            now
        )
    except Exception as e:
        raise e

    print(f'document_version = {document_version}')

    # 4. wait_approval 데이터 삭제
    try:
        result = await doc_repo.delete_wait_approval(db, wait_id)
    except:
        raise e

    if not result:
        raise AppError("데이터를 삭제하지 못했습니다.")

    return DocumentApproveResponse(
        document_id=document_id,
        name=document_name
    )
