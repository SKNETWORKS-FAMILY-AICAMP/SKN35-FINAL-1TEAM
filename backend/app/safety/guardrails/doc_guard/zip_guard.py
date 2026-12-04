"""ZIP 기반 형식(docx·pptx·xlsx·hwpx) 검사. 본문은 파싱하지 않고 컨테이너 구조만 본다."""

import io
import re
import zipfile
from pathlib import Path
from typing import BinaryIO
from urllib.parse import unquote

from lxml import etree

from app.safety.guardrails.doc_guard.exceptions import FileRejectedError
from app.safety.guardrails.doc_guard.ole_guard import (
    OLE_MAGIC,
    OLE_OBJECT_MESSAGE,
    check_script,
)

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
# .rels 전체를 합친 크기 상한 (5MB). 작은 파일 여러 개로 검사를 오래 붙잡는 것을 막는다.
MAX_RELS_TOTAL_SIZE = 5 * 1024 * 1024
# 내장을 허용하는 형식: Office 차트는 원본 데이터를 이런 파일로 품고 있다
# 품은 문서도 같은 규칙으로 다시 검사한다
SAFE_EMBEDDINGS = (".docx", ".pptx", ".xlsx")
MAX_NESTING = 2  # 문서 속 문서를 따라 들어가는 깊이
MAX_NESTED_SIZE = 50 * 1024 * 1024  # 품은 문서 하나의 크기 상한 (50MB)
# 외부를 가리키면 거부하는 관계 종류 (문서를 열 때 바깥 내용을 불러온다)
EXTERNAL_BLOCKED = {"oleObject", "frame", "subDocument", "image"}
# 문서 안을 가리켜도 거부하는 관계 종류: embeddings/ 폴더 밖에 숨긴 OLE·ActiveX·매크로를 잡는다
INTERNAL_BLOCKED = {"oleObject", "control", "activeXControlBinary", "vbaProject"}
# 내 PC의 파일을 가리키는 주소: file:///C:/... 또는 C:\...
LOCAL_TARGET = re.compile(r"file:///(?![/\\])|[a-z]:[\\/]", re.IGNORECASE)


def check_zip(path: Path, extension: str) -> None:
    """구형·암호 문서, 압축 폭탄, 필수 내부 파일, 매크로, 내장 객체, 외부 참조를 검사한다."""
    with path.open("rb") as source:
        # 합계 상한은 품은 문서까지 모두 더해서 센다
        _check_archive(source, extension, {"total": 0, "settings": 0}, depth=0)


def _check_archive(source: BinaryIO, extension: str, used: dict[str, int], depth: int) -> None:
    """ZIP 하나를 검사한다. 품은 Office 문서가 있으면 다시 자신을 부른다."""
    # 확장자는 ZIP 계열인데 OLE로 시작하면 암호가 걸렸거나 구형 Office 문서다
    head = source.read(len(OLE_MAGIC))
    source.seek(0)
    if head == OLE_MAGIC:
        raise FileRejectedError(
            "암호가 걸렸거나 구형 형식의 문서입니다. 암호 없이 최신 형식으로 저장해 주세요."
        )
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()  # 압축을 풀지 않고 목차만 읽는다
            # 내부 파일 개수
            if len(entries) > MAX_ZIP_ENTRIES:
                raise FileRejectedError("압축 내부 파일 수가 너무 많습니다.")

            # 압축 폭탄: 푼 크기가 너무 크거나, 일정 크기를 넘으면서 압축률이 비정상
            total = sum(entry.file_size for entry in entries)
            compressed = sum(entry.compress_size for entry in entries)
            used["total"] += total
            if used["total"] > MAX_ZIP_TOTAL_SIZE or (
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
                    _check_relations(_read_settings(archive, name, used))
                if lowered.endswith(SAFE_EMBEDDINGS):  # 문서 속 문서
                    if depth >= MAX_NESTING:
                        raise FileRejectedError("문서 안에 문서가 너무 여러 겹으로 들어 있습니다.")
                    with archive.open(name) as file:
                        inner = file.read(MAX_NESTED_SIZE + 1)
                    if len(inner) > MAX_NESTED_SIZE:
                        raise FileRejectedError("문서에 내장된 파일이 너무 큽니다.")
                    kind = lowered.rsplit(".", 1)[-1]
                    _check_archive(io.BytesIO(inner), kind, used, depth + 1)
                if extension == "hwpx" and not lowered.endswith("/"):
                    if lowered.startswith("scripts/"):
                        script = _read_settings(archive, name, used)
                        utf16 = script.startswith(b"\xff\xfe") or b"\x00" in script
                        check_script(script.decode("utf-16" if utf16 else "utf-8-sig"))
                    elif lowered.startswith("bindata/"):
                        with archive.open(name) as file:
                            head = file.read(16)
                        if lowered.endswith(".ole") or OLE_MAGIC in head:
                            raise FileRejectedError(OLE_OBJECT_MESSAGE)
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


def _read_settings(archive: zipfile.ZipFile, name: str, used: dict[str, int]) -> bytes:
    """.rels·스크립트를 읽고 합계 상한을 확인한다."""
    data = _read_xml(archive, name)
    used["settings"] += len(data)
    if used["settings"] > MAX_RELS_TOTAL_SIZE:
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
    """외부 템플릿·객체·이미지 참조와 내장 OLE·ActiveX·매크로 관계를 거부한다. 일반 하이퍼링크는 허용한다."""
    # 외부 엔티티를 읽지 않고 네트워크에 접속하지 않는 파서
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    for relation in etree.fromstring(data, parser).iter("{*}Relationship"):
        kind = relation.get("Type", "").rsplit("/", 1)[-1]  # 주소의 마지막 단어가 종류
        target = unquote(relation.get("Target", "")).strip()
        if relation.get("TargetMode", "").lower() != "external":  # 문서 안을 가리키는 참조
            if kind in INTERNAL_BLOCKED and not target.lower().endswith(SAFE_EMBEDDINGS):
                raise FileRejectedError("내장 객체나 매크로가 포함된 파일은 제출할 수 없습니다.")
            continue
        # 템플릿은 내 PC 경로·단순 파일명이면 정상이고, 인터넷·네트워크 공유면 위험하다
        remote = not LOCAL_TARGET.match(target) and (
            # Windows는 \ 와 / 를 섞어 써도 네트워크 경로로 본다
            ":" in target or target.startswith("\\") or target.replace("\\", "/").startswith("//")
        )
        if kind in EXTERNAL_BLOCKED or (kind == "attachedTemplate" and remote):
            raise FileRejectedError("외부 템플릿·객체·이미지를 불러오는 문서는 제출할 수 없습니다.")
