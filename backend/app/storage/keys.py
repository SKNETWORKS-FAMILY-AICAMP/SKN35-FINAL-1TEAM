"""문서 저장 키. 회사 이름이 바뀌어도 경로가 바뀌지 않도록 회사 ID를 사용한다."""

from app.storage.base import InvalidStorageKey, validate_key


def company_key(company_id: int, area: str, filename: str) -> str:
    if company_id <= 0 or area not in {"temp", "head"}:
        raise InvalidStorageKey("회사 ID 또는 저장 영역이 올바르지 않습니다.")
    return validate_key(f"company_{company_id}/{area}/{filename}")


def document_key(key: str, company_id: int, *, area: str | None = None, legacy_local: bool = False) -> str:
    """다른 회사 키를 거절한다. 이전 로컬 경로는 DB 권한 확인 후에만 허용한다."""
    if company_id <= 0 or (area is not None and area not in {"temp", "head"}):
        raise InvalidStorageKey("회사 ID 또는 저장 영역이 올바르지 않습니다.")
    key = validate_key(key)
    if legacy_local:
        candidate = key.removeprefix("storage/")
        if candidate.startswith(("temp/", "head/")):
            if area is not None and not candidate.startswith(f"{area}/"):
                raise InvalidStorageKey("저장 영역이 일치하지 않습니다.")
            return candidate
    prefix = f"company_{company_id}/"
    allowed = (f"{prefix}{area}/",) if area else tuple(f"{prefix}{part}/" for part in ("temp", "head"))
    if not key.startswith(allowed) or not key.rsplit("/", 1)[-1]:
        raise InvalidStorageKey("회사의 문서 저장 영역이 일치하지 않습니다.")
    return key
