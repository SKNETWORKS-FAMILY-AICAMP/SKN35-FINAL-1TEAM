import anyio
import shutil
from pathlib import Path
from datetime import datetime

from fastapi import UploadFile
from fastapi.responses import FileResponse

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, ContentTooLargeError, NotFoundError
from app.core.enums import YN

from app.documents.schemas import DocumentUploadResponse, DocumentApproveResponse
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


async def upload_document(db: AsyncSession, file: UploadFile, user_id: int, project_id: int):

    # 1. 원본 파일명 확인
    if not file.filename:
        raise AppError("파일명이 존재하지 않습니다.")

    # 2. 저장 경로 생성
    upload_dir = STORAGE_DIR

    await anyio.to_thread.run_sync(
        lambda: upload_dir.mkdir(
            parents=True,
            exist_ok=True,
        )
    )

    # 3. 고유한 파일명 생성
    original_filename = file.filename

    extension = Path(original_filename).suffix.lower()  # 확장자
    file_name = original_filename.rstrip(extension)     # 확장자 이전까지의 파일 이름
    
    now = datetime.now()
    current_time = now.strftime('%Y%m%dT%H%M%S') # 파일명에 붙일 날짜 string

    stored_filename = f"{file_name}_{current_time}{extension}"
    stored_file_path = (upload_dir / stored_filename).relative_to(BASE_DIR).as_posix()

    # 4. 파일 저장
    file_size = 0

    try:
        async with await anyio.open_file(stored_file_path, "xb") as output:
            while chunk := await file.read(CHUNK_SIZE):
                file_size += len(chunk)

                if file_size > MAX_FILE_SIZE:
                    raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")

                await output.write(chunk)

    except Exception:
        # 저장 중 오류 발생 시 불완전한 파일 제거
        await anyio.to_thread.run_sync(
            stored_file_path.unlink,
            missing_ok=True,
        )
        raise

    finally:
        await file.close()

    # 5. DB 저장
    try:
        await doc_repo.create_wait_approval(db, user_id, project_id, now, stored_file_path.replace(stored_filename, ''), stored_filename)
    except Exception as e:
        raise e
    
    # 5. 결과 반환
    return DocumentUploadResponse(
        original_filename=original_filename,
        stored_filename=stored_filename,
        file_path=stored_file_path,
        file_size=file_size,
        user_id=user_id,
        project_id=project_id,
    )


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
