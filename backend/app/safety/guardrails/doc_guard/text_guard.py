"""텍스트 형식(md·txt) 검사."""

from pathlib import Path

from app.safety.guardrails.doc_guard.exceptions import FileRejectedError

# 일반 텍스트로 읽는 확장자
TEXT_EXTENSIONS = {"md", "txt"}


def check_text(path: Path) -> None:
    """UTF-8/CP949 디코딩 가능 여부, 널 문자(바이너리), 빈 내용을 검사한다."""
    data = path.read_bytes()
    # UTF-8(BOM 허용)을 먼저, 안 되면 CP949(Windows 한글)로 읽는다
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # 두 인코딩 모두 실패
        raise FileRejectedError("읽을 수 없는 인코딩입니다. UTF-8 또는 CP949로 저장해 주세요.")

    # 널 문자가 있으면 이름만 바꾼 바이너리 파일로 본다
    if "\x00" in text:
        raise FileRejectedError("텍스트 파일이 아닙니다.")
    # 공백·줄바꿈만 있는 파일
    if not text.strip():
        raise FileRejectedError("빈 파일입니다.")
