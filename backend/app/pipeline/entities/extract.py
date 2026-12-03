"""
* 엔티티 추출·정제 (CHG-02): 요구사항·프로세스·화면·인터페이스·테이블·UI·테스트 ID와 API 경로

받는 것
- 정해진 접두어의 ID만: 'AES-256', 'SHA-256', 'ORD-YYYYMMDD-6' 같은 일반 표기는 잡히지 않는다 (일반 단어 제거)
- 표기 흔들림은 diff와 같은 normalize_text로 맞춘 뒤 찾는다: 전각, 대시 종류(– — − ‐), 폭 없는 공백,
  줄바꿈, 위첨자(각주 번호 'SFR-012¹'이 'SFR-0121'이 되지 않게)
- 하이픈 앞뒤 공백 한 칸('SFR - 012', PDF·칸 줄바꿈), 소문자('sfr-012' → 'SFR-012')
  단, 한 글자 접두어(P)는 대문자·붙여 쓴 것만 ('p-01', 'P - 10%'는 일반 글일 가능성이 큼)
- 하위 번호 'IF-001-1', 'SCR-002-03' → 상위 ID 'IF-001', 'SCR-002'
- 범위: 'IF-025 ~ IF-031', 'IF-025~031', 'IF-025 – IF-031', 'IF-025부터 IF-031까지', 거꾸로 쓴 범위.
  최대 _MAX_RANGE개까지 펼치고 펼친 번호는 from_range. 접두어가 다른 범위·더 넓은 범위는 양 끝만.
  대시 범위는 끝에도 접두어가 있을 때만 ('IF-001-1'은 하위 번호)
- 'TB_ORDER.DLV_FEE' → 컬럼 엔티티 + 테이블 엔티티 'TB_ORDER' (소문자 'tb_order'도 대문자로)
- API는 '/api/…' 경로만 키로 (URL 'https://host/api/…'도). 인터페이스정의서는 메서드와 URL이 다른 칸이라
  파싱 결과에 메서드가 붙지 않는다 (v1 문서 API 97건 모두 경로만) → 메서드를 키에 넣으면 문서끼리 안 맞는다.
  끝의 '/', '/**'(권한 표 와일드카드)는 뗀다

받지 않는 것 (이유)
- 변경 기록 번호(CHG-…, TR-…): 산출물이 아니다
- 구분자 없는 'SFR 012', 'SFR_012', 'IF021': 일반 단어·코드와 구분할 수 없다
- 영문 접미 'SFR-012a': 하위 항목인지 다른 체계인지 모호하다
- 컬럼명 단독 'MBR_ID': 여러 테이블에 같은 이름이 있다
- 번호 자릿수는 적힌 그대로 ('SFR-12'와 'SFR-012'를 맞추지 않음. 문서 간 매칭 단계에서 정할 일)

정의(define)와 참조(mention)
- 정의: 제목·짧은 문단이 그 ID로 시작 ('3.2 IF-001 회원가입'처럼 번호가 앞에 있어도), 표 행 키(첫 열),
  열 이름에 'ID'가 들어간 칸('TC ID', '화면 ID'. 단 '관련·참조·연관' 열은 참조)
- 그 밖은 참조. API 경로는 IF가 정의하므로 항상 참조. 범위를 펼친 번호도 참조

중복 제거: 한 문단에서 같은 ID는 하나 (정의 우선, 글자로 나온 것이 펼친 것보다 우선). 다른 문단은 위치마다 남긴다.
표지·개정 이력 문단(diff의 meta)과 추출 노이즈는 보지 않는다 (diff와 같은 문단 기준: paragraph_refs).
접두어는 발주기관마다 다를 수 있어 prefixes 인자로 바꿀 수 있다. 기본값은 data/docset/README.md 'ID 체계'.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache

from app.pipeline.diff.diff import location_label, paragraph_refs
from app.pipeline.models import Block, BlockKind, Entity, ParsedDocument
from app.pipeline.normalizing.normalize import normalize_text

# 접두어 → 묶음. 요구사항은 공공 제안요청서 분류(SFR 기능·PER 성능·SER 보안·INR/SIR 인터페이스·DAR 데이터·
# TER 테스트·QUR 품질·COR 제약·PMR 관리·PSR 지원·ECR 장비)
DEFAULT_PREFIXES: Mapping[str, str] = {
    **dict.fromkeys(("SFR", "PER", "SER", "INR", "SIR", "DAR", "TER", "QUR", "COR", "PMR", "PSR", "ECR"), "요구사항"),
    **dict.fromkeys(("P", "BR", "EX"), "프로세스"),
    "SCR": "화면",
    "IF": "인터페이스",
    "CMP": "UI",
    **dict.fromkeys(("TC", "DEF"), "테스트"),
}

_MAX_RANGE = 50       # 이보다 넓은 범위는 펼치지 않고 양 끝만 ('SFR-001 ~ SFR-999' 같은 '전체' 표기)
_DEFINE_MAX_LEN = 80  # ID로 시작하는 이 길이 이하 문단은 그 ID의 제목 (kordoc이 제목으로 표시하지 않은 항목 제목)

_EDGE = r"(?<![A-Za-z0-9_])"                 # 앞이 영숫자가 아님 ('INDEX-01'의 EX, 'XIF-001'의 IF 제외)
_END = r"(?:-\d{1,4})*(?![\d]|[A-Za-z])"      # 하위 번호는 먹고, 뒤에 숫자·영문이 붙으면 ID가 아님
_TABLE = re.compile(_EDGE + r"(TB_[A-Z0-9]+(?:_[A-Z0-9]+)*)(?:\.([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*))?", re.IGNORECASE)
_API = re.compile(r"(?:https?://[A-Za-z0-9.\-]+(?::\d+)?|(?<![\w/.\-]))(/api(?:/[A-Za-z0-9_\-.{}:]+)+)")
_NUMBERING = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[IVX]+\.|[가-하]\.|\(\d+\)|\d+\))\s*")   # 제목 앞 번호 '3.2', 'II.', '가.'
_REF_COLUMN = re.compile(r"관련|참조|연관|상위|하위")


@dataclass(frozen=True)
class _Hit:
    start: int
    id: str
    kind: str
    group: str
    from_range: bool = False


@lru_cache(maxsize=8)
def _id_patterns(prefixes: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    alt = "|".join(sorted(map(re.escape, prefixes), key=len, reverse=True))   # 긴 접두어 먼저
    single = re.compile(rf"{_EDGE}({alt})( ?- ?)(\d{{1,6}}){_END}", re.IGNORECASE)
    ranged = re.compile(
        rf"{_EDGE}({alt}) ?- ?(\d{{1,6}}) ?(~|∼|〜|부터|-) ?(?:({alt}) ?- ?)?(\d{{1,6}}){_END}", re.IGNORECASE
    )
    return single, ranged


def _prefix_ok(prefix: str, sep: str) -> bool:
    """한 글자 접두어는 대문자·붙여 쓴 것만 ('p-01', 'P - 10%' 제외)"""
    return len(prefix) > 1 or (prefix.isupper() and sep == "-")


def _scan(text: str, prefixes: Mapping[str, str]) -> list[_Hit]:
    """정규화한 글에서 찾은 엔티티 (나온 순서, 같은 ID는 하나: 글자로 나온 것이 펼친 것보다 우선)"""
    single, ranged = _id_patterns(tuple(prefixes))
    upper = {p.upper(): p for p in prefixes}
    found: dict[str, _Hit] = {}

    def add(hit: _Hit) -> None:
        old = found.get(hit.id)
        if old is None or (old.from_range and not hit.from_range):
            found[hit.id] = hit

    for m in single.finditer(text):
        if _prefix_ok(m[1], m[2]):
            p = upper[m[1].upper()]
            add(_Hit(m.start(), f"{p}-{m[3]}", p, prefixes[p]))
    for m in ranged.finditer(text):
        p = upper[m[1].upper()]
        end_p = upper[m[4].upper()] if m[4] else None
        if m[3] == "-" and end_p is None:
            continue                                         # 'IF-001-1'은 하위 번호
        if (end_p or p) != p or not _prefix_ok(m[1], "-"):
            continue                                         # 'PER-001 ~ DAR-001': 양 끝은 위에서 잡힘
        add(_Hit(m.start(), f"{p}-{m[5]}", p, prefixes[p]))  # 'IF-025 ~ 031'의 끝 번호
        lo, hi = sorted((int(m[2]), int(m[5])))
        width = len(m[2]) if int(m[2]) == lo else len(m[5])
        if hi - lo <= _MAX_RANGE:
            for n in range(lo + 1, hi):
                add(_Hit(m.start(), f"{p}-{n:0{width}d}", p, prefixes[p], from_range=True))
    for m in _TABLE.finditer(text):
        table = m[1].upper()
        add(_Hit(m.start(), table, "TB", "테이블"))
        if m[2]:
            add(_Hit(m.start(), f"{table}.{m[2].upper()}", "COLUMN", "테이블"))
    for m in _API.finditer(text):
        path = m[1].rstrip(".,:;*/")                        # '/api/v1/products/**' → '/api/v1/products'
        if path.count("/") >= 2:                            # '/api' 단독 제외
            add(_Hit(m.start(1), path, "API", "API"))
    return sorted(found.values(), key=lambda h: h.start)


def find_ids(text: str, prefixes: Mapping[str, str] = DEFAULT_PREFIXES) -> list[tuple[str, str, str, bool]]:
    """글 하나에서 (id, kind, group, from_range) 목록. 나온 순서, 중복 제거."""
    return [(h.id, h.kind, h.group, h.from_range) for h in _scan(normalize_text(text), prefixes)]


def extract_ids(*texts: str, prefixes: Mapping[str, str] = DEFAULT_PREFIXES) -> frozenset[str]:
    """글들에서 엔티티 ID 집합만. 예: "SFR-012 무료배송, TB_ORDER.DLV_FEE" → {"SFR-012", "TB_ORDER", "TB_ORDER.DLV_FEE"}"""
    return frozenset(h.id for text in texts for h in _scan(normalize_text(text), prefixes))


def extract_entities(doc: ParsedDocument, prefixes: Mapping[str, str] = DEFAULT_PREFIXES) -> list[Entity]:
    """문서 하나의 엔티티 (문단 순서대로). 표지·개정 이력·노이즈 문단은 뺀다."""
    out: list[Entity] = []
    for ref in paragraph_refs(doc):
        if ref.meta:
            continue
        block = doc.blocks[ref.order]
        hits = _scan(normalize_text(ref.text), prefixes)
        if not hits:
            continue
        defined = _defined_ids(block, hits, prefixes)
        location = location_label(ref)
        for h in hits:
            out.append(Entity(id=h.id, kind=h.kind, group=h.group,
                              role="define" if h.id in defined else "mention",
                              block_order=ref.order, location=location, from_range=h.from_range))
    return out


def _defined_ids(block: Block, hits: list[_Hit], prefixes: Mapping[str, str]) -> set[str]:
    """이 문단이 '정의'하는 ID (API·범위를 펼친 번호는 정의가 아니다)"""
    candidates = {h.id for h in hits if h.kind != "API" and not h.from_range}
    if block.kind.is_table:
        out: set[str] = set()
        for row in block.table_rows:
            for i, (name, value) in enumerate(zip(block.table_columns, row)):
                is_key = i == 0 or ("ID" in name.upper() and not _REF_COLUMN.search(name))
                if value and is_key:
                    out |= {h.id for h in _scan(normalize_text(value), prefixes)}
        return out & candidates
    # 제목·짧은 문단: 번호('3.2', '가.')를 뗀 뒤 맨 앞이 ID면 그 ID 하나
    text = normalize_text(block.text)
    if block.kind != BlockKind.HEADING and len(text) > _DEFINE_MAX_LEN:
        return set()
    head = _NUMBERING.sub("", text, count=1)
    first = _scan(head[:60], prefixes)
    if first and first[0].start == 0 and first[0].id in candidates:
        return {first[0].id}
    return set()
