"""파싱 결과 캐시. 한 번 파싱한 파일은 다시 파싱하지 않는다 (업로드 파일·HEAD·기준 버전 모두).

키: {회사}/parsed/{file_hash}/{signature_id}.json   (원본과 같은 저장소, 기한 없음)
    file_hash     파일 바이트 sha256 (백엔드가 업로드 때 계산해 document_version.file_hash에 넣는 값과 같다).
                  승인되면 원본이 temp/ → head/로 옮겨지지만 내용은 그대로라 키가 바뀌지 않는다.
    signature_id  cache_signature(파서 버전·pipeline 코드 해시·마스킹 키 식별자)의 해시.
                  코드나 키가 바뀌면 키가 달라져 예전 결과를 잘못 쓰지 않고, 처음 한 번만 다시 파싱한다.
값(JSON):
    {"format": "v1", "injection_checked": true, "prepared": <PreparedDocument.dumps()>}
    injection_checked  새 제출본으로 prepare()를 거쳤으면 true, 승인 원본으로 prepare_stored()만 거쳤으면 false.
                       같은 바이트의 파일을 새로 제출하면 false인 캐시는 쓰지 않고 다시 검사한다.

마스킹이 끝난 본문만 들어 있다 (원문 없음). 백엔드 API의 키 검사는 temp·head만 허용하므로 API로는 읽을 수 없다.

정리: 저장할 때 Redis 목록(PARSED_CACHE_REGISTRY)에 키 → 서명 ID를 올린다. 코드·키가 바뀌어 서명이 달라지면
예전 캐시는 다시 쓰이지 않으므로 Beat(maintenance.cleanup_stale_parsed_cache)가 지운다.
"""

import hashlib
import io
import json
import logging
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis_keys import PARSED_CACHE_REGISTRY
from app.pipeline.analyze import (
    SUPPORTED_EXTENSIONS,
    ParseError,
    PreparedDocument,
    cache_signature,
    prepare,
    prepare_stored,
)
from app.storage import FileStorage, validate_key

logger = logging.getLogger(__name__)

CACHE_FORMAT = "v1"
PARSED_AREA = "parsed"
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class SourceFile:
    """파싱할 원본. file_hash를 모르면 None (워커가 파일을 읽어 계산한다)."""

    storage_key: str
    file_hash: str | None = None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def signature_id(signature: str) -> str:
    return hashlib.sha256(signature.encode()).hexdigest()[:16]


def parsed_key(storage_key: str, file_hash: str, signature: str) -> str:
    """회사 폴더는 원본 키에서 가져온다 (company_3/temp/... → company_3/parsed/...)."""
    first = storage_key.split("/", 1)[0]
    owner = first if first.startswith("company_") else "shared"
    return validate_key(f"{owner}/{PARSED_AREA}/{file_hash}/{signature_id(signature)}.json")


def current_signature_ids() -> set[str] | None:
    """지금 코드·설정의 서명 ID (지원하는 확장자 전부). 하나라도 못 구하면 None → 정리하지 않는다
    (예: 이 워커에 kordoc이 없으면 HWP 서명을 몰라 HWP 캐시를 지난 것으로 잘못 지울 수 있다)."""
    out = set()
    for ext in SUPPORTED_EXTENSIONS:
        try:
            out.add(signature_id(cache_signature(
                Path(f"probe.{ext}"), kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY,
            )))
        except ParseError:
            return None
    return out


def _load(storage: FileStorage, key: str) -> tuple[PreparedDocument, bool] | None:
    try:
        with storage.open(key) as path:
            data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("format") != CACHE_FORMAT:
            return None
        return PreparedDocument.loads(data["prepared"]), bool(data["injection_checked"])
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError, AttributeError):
        logger.warning("파싱 캐시 형식이 맞지 않아 다시 만듭니다: %s", key)
        storage.delete(key)
        return None


def _usable(storage: FileStorage, key: str, *, submitted: bool) -> PreparedDocument | None:
    """제출본은 인젝션 검사를 거친 캐시만 쓴다. 검사 없이 만든 캐시는 지우고 다시 만든다."""
    found = _load(storage, key)
    if found is None:
        return None
    prepared, checked = found
    if checked or not submitted:
        return prepared
    storage.delete(key)
    return None


def _register(redis: Redis | None, key: str) -> None:
    if redis is None:
        return
    try:
        redis.hset(PARSED_CACHE_REGISTRY, key, PurePosixPath(key).stem)
    except RedisError:
        logger.warning("파싱 캐시 목록에 올리지 못했습니다: %s", key)


def _save(storage: FileStorage, key: str, prepared: PreparedDocument, *, checked: bool) -> None:
    body = json.dumps(
        {"format": CACHE_FORMAT, "injection_checked": checked, "prepared": prepared.dumps()},
        ensure_ascii=False,
    ).encode("utf-8")
    try:
        storage.save(key, io.BytesIO(body))
    except FileExistsError:
        pass  # 다른 작업이 같은 결과를 먼저 저장했다 (내용이 같다)


def get_prepared(
    storage: FileStorage,
    source: SourceFile,
    *,
    submitted: bool,
    label: str = "",
    redis: Redis | None = None,
) -> PreparedDocument:
    """캐시에 있으면 꺼내고, 없으면 파싱해서 저장한 뒤 돌려준다.

    submitted=True   새 제출본: prepare() (인젝션 검사 포함, 걸리면 InjectionBlocked)
    submitted=False  승인된 원본(HEAD·기준 버전): prepare_stored(label=...) (검사 없음)
    원본이 없으면 FileNotFoundError, 읽지 못하면 ParseError.
    redis: 주면 새로 저장한 캐시를 정리 목록에 올린다 (워커는 넘긴다).
    """
    kordoc_cli, mask_key = settings.KORDOC_CLI, settings.PII_MASK_KEY
    # 서명은 확장자만 보므로 파일을 내려받기 전에 계산할 수 있다
    signature = cache_signature(Path(source.storage_key), kordoc_cli=kordoc_cli, mask_key=mask_key)
    key = parsed_key(source.storage_key, source.file_hash, signature) if source.file_hash else None
    if key is not None and (hit := _usable(storage, key, submitted=submitted)) is not None:
        _register(redis, key)
        return hit

    with storage.open(source.storage_key) as path:
        if key is None:
            key = parsed_key(source.storage_key, file_sha256(path), signature)
            if (hit := _usable(storage, key, submitted=submitted)) is not None:
                _register(redis, key)
                return hit
        if submitted:
            prepared = prepare(path, kordoc_cli=kordoc_cli, mask_key=mask_key)
        else:
            prepared = prepare_stored(path, label=label, kordoc_cli=kordoc_cli, mask_key=mask_key)
    _save(storage, key, prepared, checked=submitted)
    _register(redis, key)
    return prepared
