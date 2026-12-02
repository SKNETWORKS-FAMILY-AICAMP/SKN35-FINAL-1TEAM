"""ZIP 기반 형식(docx·pptx·xlsx·hwpx) 검사. 본문은 파싱하지 않고 컨테이너 구조만 본다."""

import re
import zipfile
from pathlib import Path
from urllib.parse import unquote

from lxml import etree

from app.safety.guardrails.document.exceptions import FileRejectedError
from app.safety.guardrails.document.ole_guard import OLE_MAGIC

# 압축 폭탄 기준. shortcut: 임의로 잡은 값, 실제 산출물이 걸리면 조정한다.
MAX_ZIP_ENTRIES = 10_000  # ZIP 내부 파일 개수 상한
MAX_ZIP_TOTAL_SIZE = 500 * 1024 * 1024  # 압축을 푼 전체 크기 상한 (500MB)
MAX_ZIP_RATIO = 100  # 압축률 상한 (100배)
ZIP_RATIO_MIN_SIZE = 10 * 1024 * 1024  # 푼 크기가 10MB 이하면 압축률은 보지 않는다.

# ZIP 형식별로 반드시 있어야 하는 내부 파일
ZIP_REQUIRED = {
    "docx": "word/document.xml",
    "pptx": "ppt/presentation.xml",
    "xlsx": "xl/workbook.xml",
    "hwpx": "Contents/header.xml",
}

# 암호 걸린 문서를 거부할 때 쓰는 안내 문구
ENCRYPTED_MESSAGE = "암호가 걸린 문서입니다. 암호를 풀고 다시 올려 주세요."

# 검사하려고 메모리에 푸는 XML 하나의 크기 상한 (5MB)
MAX_XML_SIZE = 5 * 1024 * 1024
# 내장을 허용하는 형식: Office 차트는 원본 데이터를 이런 파일로 품고 있다
# shortcut: 품은 문서의 속은 다시 검사하지 않는다. 필요하면 check_zip을 재귀 호출한다.
SAFE_EMBEDDINGS = (".docx", ".pptx", ".xlsx")
# 외부를 가리키면 거부하는 관계 종류 (문서를 열 때 바깥 내용을 불러온다)
EXTERNAL_BLOCKED = {"oleObject", "frame", "subDocument"}
# 내 PC의 파일을 가리키는 주소: file:///C:/... 또는 C:\...
LOCAL_TARGET = re.compile(r"file:///(?![/\\])|[a-z]:[\\/]", re.IGNORECASE)


def check_zip(path: Path, extension: str) -> None:
    """구형·암호 문서, 압축 폭탄, 필수 내부 파일, 매크로, 내장 객체, 외부 참조를 검사한다."""
    # 확장자는 ZIP 계열인데 OLE로 시작하면 암호가 걸렸거나 구형 Office 문서다
    with path.open("rb") as file:
        if file.read(len(OLE_MAGIC)) == OLE_MAGIC:
            raise FileRejectedError(
                "암호가 걸렸거나 구형 형식의 문서입니다. 암호 없이 최신 형식으로 저장해 주세요."
            )
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()  # 압축을 풀지 않고 목차만 읽는다
            # 내부 파일 개수
            if len(entries) > MAX_ZIP_ENTRIES:
                raise FileRejectedError("압축 내부 파일 수가 너무 많습니다.")

            # 압축 폭탄: 푼 크기가 너무 크거나, 일정 크기를 넘으면서 압축률이 비정상
            total = sum(entry.file_size for entry in entries)
            compressed = sum(entry.compress_size for entry in entries)
            if total > MAX_ZIP_TOTAL_SIZE or (
                total > ZIP_RATIO_MIN_SIZE and total > compressed * MAX_ZIP_RATIO
            ):
                raise FileRejectedError("압축 폭탄으로 의심되는 파일입니다.")

            # ZIP 자체 암호 (각 항목 플래그의 0번 비트)
            if any(entry.flag_bits & 0x1 for entry in entries):
                raise FileRejectedError(ENCRYPTED_MESSAGE)

            # 필수 내부 파일: 이름만 바꾼 다른 ZIP을 걸러낸다
            names = {entry.filename for entry in entries}
            if ZIP_REQUIRED[extension] not in names:
                raise FileRejectedError(f"파일 내용이 확장자({extension})와 다릅니다.")

            # Office 매크로
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                raise FileRejectedError("매크로가 포함된 파일은 제출할 수 없습니다.")

            # HWPX 암호는 ZIP 플래그가 아니라 manifest에 기록된다
            manifest = "META-INF/manifest.xml"
            if (
                extension == "hwpx"
                and manifest in names
                and b"encryption-data" in _read_xml(archive, manifest)
            ):
                raise FileRejectedError(ENCRYPTED_MESSAGE)

            for name in names:
                lowered = name.lower()
                _check_embedded(lowered)  # 내장 객체·ActiveX
                if lowered.endswith(".rels"):  # 문서가 무엇을 참조하는지 적은 파일
                    _check_relations(_read_xml(archive, name))
    except FileRejectedError:  # 위에서 정한 거부 사유는 그대로 전달한다
        raise
    except Exception as exc:  # 조작된 ZIP은 zlib.error·UnicodeDecodeError 등 여러 예외가 난다
        raise FileRejectedError("손상되었거나 올바른 형식이 아닌 파일입니다.") from exc


def _read_xml(archive: zipfile.ZipFile, name: str) -> bytes:
    """내부 XML을 상한까지만 푼다. 목차의 크기가 거짓이어도 상한보다 많이 읽지 않는다."""
    with archive.open(name) as file:
        data = file.read(MAX_XML_SIZE + 1)  # 1바이트 더 읽어 초과 여부를 안다
    if len(data) > MAX_XML_SIZE:
        raise FileRejectedError("문서 내부의 설정 파일이 비정상적으로 큽니다.")
    return data


def _check_embedded(name: str) -> None:
    """name(소문자 내부 경로)이 ActiveX나 허용하지 않는 내장 객체면 거부한다."""
    if name.endswith("/"):  # 폴더 항목
        return
    folders = f"/{name}"
    if "/activex/" in folders:
        raise FileRejectedError("ActiveX 컨트롤이 포함된 파일은 제출할 수 없습니다.")
    # OLE 객체(.bin)나 실행 파일 등 문서가 아닌 것을 품은 경우
    if "/embeddings/" in folders and not name.endswith(SAFE_EMBEDDINGS):
        raise FileRejectedError("내장 객체가 포함된 파일은 제출할 수 없습니다. 그림으로 바꿔 올려 주세요.")


def _check_relations(data: bytes) -> None:
    """외부 템플릿·외부 객체 참조를 거부한다. 일반 하이퍼링크는 허용한다."""
    # 외부 엔티티를 읽지 않고 네트워크에 접속하지 않는 파서
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    for relation in etree.fromstring(data, parser).iter("{*}Relationship"):
        if relation.get("TargetMode", "").lower() != "external":
            continue  # 문서 안을 가리키는 참조
        kind = relation.get("Type", "").rsplit("/", 1)[-1]  # 주소의 마지막 단어가 종류
        target = unquote(relation.get("Target", "")).strip()
        # 템플릿은 내 PC 경로·단순 파일명이면 정상이고, 인터넷·네트워크 공유면 위험하다
        remote = not LOCAL_TARGET.match(target) and (
            ":" in target or target.startswith(("\\", "//"))
        )
        if kind in EXTERNAL_BLOCKED or (kind == "attachedTemplate" and remote):
            raise FileRejectedError("외부 템플릿이나 외부 객체를 불러오는 문서는 제출할 수 없습니다.")
