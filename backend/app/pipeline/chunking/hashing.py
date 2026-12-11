"""문단 해시, (해시, 등장 순번) 부여, 본문 해시.

- 문단 해시: 정규화된 문단 텍스트의 sha256 앞 16자리 (normalize.text_hash). diff와 임베딩 재사용이 같은 값을 쓴다.
- (해시, 등장 순번): 같은 글자의 문단이 여러 번 나오면 1, 2, 3… 으로 구분한다 (finalize_blocks가 이미 붙여 둔 값).
- 본문 해시: 노이즈가 아닌 문단 해시를 순서대로 묶은 sha256 (64자리) → document_version.file_hash 에 저장.

본문 해시를 파일 바이트가 아니라 본문으로 만드는 이유:
다운로드 파일에 문서 ID·버전 속성을 기록하면 파일 바이트가 바뀐다. 그래도 내용이 같으면 "같은 파일"로 감지해야 하므로
본문(정규화·마스킹 후 문단)으로 비교한다. 공백·빈 줄·전각/반각 같은 표현 차이는 정규화에서 흡수된다 (글자·숫자·쉼표가 다르면 다른 본문).
"""

import hashlib
from collections.abc import Iterable

from app.pipeline.models import Paragraph, ParsedDocument
from app.pipeline.normalizing.normalize import finalize_blocks, text_hash

__all__ = ["CONTENT_HASH_VERSION", "content_hash", "paragraph_hash", "paragraph_keys", "embedding_input_hash"]

# 본문 해시 계산 방식이 바뀌면 올린다. 값이 달라져서 예전 해시와 섞여도 "같은 파일"로 잘못 보지 않게 한다
CONTENT_HASH_VERSION = "v1"


def paragraph_hash(norm: str) -> str:
    """정규화된 문단 텍스트의 해시 (16자리). Paragraph.hash 와 같은 값."""
    return text_hash(norm)


def paragraph_keys(paragraphs: Iterable[Paragraph]) -> list[tuple[str, int]]:
    """문단마다 (해시, 등장 순번). 노이즈 문단은 뺀다. 임베딩 재사용·문단 매칭의 키."""
    return [(p.hash, p.occurrence) for p in paragraphs if not p.is_noise]


def content_hash(source: ParsedDocument | Iterable[Paragraph]) -> str:
    """본문 해시 (sha256 64자리). 노이즈가 아닌 문단 해시를 순서대로 묶는다.

    source: 마스킹까지 끝난 ParsedDocument(analyze.prepare 결과의 .document) 또는 그 Paragraph 목록.
    마스킹 토큰은 서버 키(PII_MASK_KEY)로 만들어지므로 키가 같아야 같은 본문이 같은 해시가 된다.
    본문이 없는 문서(빈 파일, 스캔 PDF)도 같은 값이 나오니, 문단이 없으면 "같은 파일" 판단에 쓰지 않는다.
    """
    paragraphs = finalize_blocks(source) if isinstance(source, ParsedDocument) else source
    digest = hashlib.sha256(CONTENT_HASH_VERSION.encode())
    for p in paragraphs:
        if p.is_noise:
            continue
        digest.update(b"\n")
        digest.update(p.hash.encode())
    return digest.hexdigest()


def embedding_input_hash(text: str) -> str:
    """임베딩 입력 문자열의 해시 (sha256 64자리). 청크 해시·임베딩 재사용 키가 쓴다."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
