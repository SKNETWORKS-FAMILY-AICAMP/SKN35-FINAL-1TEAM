"""MCP 전송권으로 파일 업로드·다운로드를 처리하는 HTTP 라우터."""

from html import escape

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import UploadFile

from app.core.exceptions import AppError, ContentTooLargeError, ServiceUnavailableError
from app.db.session import SessionDep
from app.documents import service
from app.mcp.transfers import authorize_transfer

router = APIRouter(prefix="/files", tags=["mcp-files"])
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


async def _authorize(db, direction, ticket, *, consume=False):
    # server.py가 이 라우터를 직접 가져오지 않도록 실행 시 현재 정책을 참조한다.
    from app.mcp.server import mcp_app

    try:
        return await authorize_transfer(
            db, direction, ticket, consume=consume, policy=mcp_app.policy
        )
    except SQLAlchemyError as exc:
        raise ServiceUnavailableError("파일 전송 인증을 확인할 수 없습니다.") from exc


@router.post(
    "/uploads/{ticket}", name="mcp_file_upload", status_code=status.HTTP_201_CREATED
)
async def upload_file(
    ticket: str, request: Request, db: SessionDep, response: Response
):
    identity, transfer = await _authorize(db, "upload", ticket, consume=True)
    project_id = transfer["target_id"]
    # multipart를 파싱하기 전에 회사·멤버 권한을 다시 검사한다.
    await service.validate_document_upload(db, project_id, identity.user)
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > service.MAX_FILE_SIZE + 1024 * 1024
    ):
        raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
    async with request.form(max_files=1, max_fields=0) as form:
        file = form.get("file")
        if len(form) != 1 or not isinstance(file, UploadFile):
            raise AppError(
                "multipart/form-data의 file 필드에 파일 하나를 전송해주세요."
            )
        uploaded = await service.upload_document_file(
            db, file, project_id, identity.user, upload_id=transfer["upload_id"]
        )
    response.headers.update(PRIVATE_HEADERS)
    if "text/html" in request.headers.get("accept", ""):
        return _page(
            "업로드 완료",
            (
                f"<p>{escape(uploaded.original_filename)} 파일을 업로드했습니다.</p>"
                "<p>채팅으로 돌아가 업로드 완료를 알려주세요. AI가 업로드 상태를 확인할 수 있습니다.</p>"
                "<p>파일은 임시 저장 상태입니다. 문서 분석·제출은 별도입니다.</p>"
            ),
            status_code=201,
        )
    return {
        **uploaded.model_dump(),
        "project_id": project_id,
        "status": "uploaded",
        "message": "파일을 임시 저장했습니다. 문서 분석·제출은 별도입니다.",
    }


def _page(title: str, body: str, *, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="ko"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><body><main><h1>{title}</h1>{body}</main></body></html>",
        status_code=status_code,
        headers={
            **PRIVATE_HEADERS,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        },
    )


@router.get(
    "/uploads/{ticket}", name="mcp_file_upload_page", response_class=HTMLResponse
)
async def upload_page(ticket: str, db: SessionDep):
    identity, transfer = await _authorize(db, "upload", ticket)
    await service.validate_document_upload(db, transfer["target_id"], identity.user)
    # 상대 action으로 프록시의 외부 경로를 그대로 사용하며 전송권은 쿠키에 저장하지 않는다.
    return _page(
        "문서 파일 업로드",
        (
            "<p>업로드할 파일을 선택해주세요. 최대 50MB이며 링크는 발급 후 5분 동안 한 번 사용할 수 있습니다.</p>"
            '<form method="post" enctype="multipart/form-data">'
            '<input type="file" name="file" required><button type="submit">업로드</button></form>'
        ),
    )


@router.get("/downloads/{ticket}", name="mcp_file_download")
async def download_file(ticket: str, db: SessionDep):
    identity, transfer = await _authorize(db, "download", ticket)
    version_id = transfer["target_id"]
    response = await service.download_document(db, identity.user, version_id=version_id)
    response.headers.update(PRIVATE_HEADERS)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
