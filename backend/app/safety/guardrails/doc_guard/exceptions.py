"""파일 검증에서 쓰는 거부 오류."""

from fastapi import status

from app.core.exceptions import AppError


class FileRejectedError(AppError):
    """검증에 걸린 파일. HTTP 400으로 응답한다."""

    status_code = status.HTTP_400_BAD_REQUEST
    detail = "제출할 수 없는 파일입니다."


class FileTooLargeError(FileRejectedError):
    """파일 크기가 상한을 넘은 경우. HTTP 413으로 응답한다."""

    status_code = status.HTTP_413_CONTENT_TOO_LARGE
