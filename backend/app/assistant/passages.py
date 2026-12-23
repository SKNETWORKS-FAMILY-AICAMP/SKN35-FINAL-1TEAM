"""영향 질문의 고칠 위치 찾기: 바뀐 항목(주제어·산출물 ID)이나 값이 글자 그대로 적힌 문단을 팀 문서에서 고른다.

의미 검색은 "리드타임 바뀐 거"로 정책서 문단은 찾지만, 컬럼 설명 한 줄에 '7영업일'이 남은 테이블정의서는 놓친다.
그래서 승인된 변경 요약에 나온 ID와 값(이전·이후)을 팀 문서에서 글자로 찾아 검색 결과에 더한다.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from app.assistant.tools.base import (
    FRAGMENT,
    GENERIC_WORDS,
    ID_PATTERN,
    term_in_text,
    with_arrows,
)

# 요약에 적힌 값: 숫자와 단위가 있는 것만 ("7영업일", "2,000만원", "±2%")
_VALUE = re.compile(r"[±]?\d[\d,.]*\s*(?:만\s*원|원|영업일|개월|일|자|분|시간|개사|개|%|명|건|초|회)")


def topic_words(terms: list[str] | None) -> list[str]:
    """글자로 찾을 주제어. ID가 있으면 ID만, 없으면 일반어를 뺀 주제어."""
    terms = [term.strip() for term in terms or [] if term and term.strip()]
    ids = [found for term in terms for found in ID_PATTERN.findall(term)]
    return list(dict.fromkeys(ids or [
        term for term in terms if len(term) >= 2 and any(word not in GENERIC_WORDS for word in term.split())
    ]))


def changed_words(summaries: list[str], terms: list[str] | None) -> tuple[list[str], list[str]]:
    """변경 요약에서 주제에 해당하는 부분의 (산출물 ID, 값). 함께 적힌 다른 변경의 값은 넣지 않는다."""
    fragments = [part for summary in summaries for part in FRAGMENT.split(with_arrows(summary)) if part.strip()]
    related = [part for part in fragments if any(term_in_text(term, part) for term in terms or [])] or fragments
    ids = [found for part in related for found in ID_PATTERN.findall(part)]
    values = [re.sub(r"\s+", "", found) for part in related for found in _VALUE.findall(part)]
    return list(dict.fromkeys(ids)), list(dict.fromkeys(values))


def _has_value(value: str, squashed: str) -> bool:
    """숫자 경계로 찾는다 ('7영업일'이 '17영업일' 안에 있다고 맞다고 하지 않는다). 문장 끝 마침표 뒤의 값은 찾는다."""
    return re.search(rf"(?<!\d)(?<!\d[,.]){re.escape(value)}", squashed) is not None


def literal_score(text: str, words: list[str], values: list[str]) -> int:
    """문단에 적힌 항목·값의 개수. 항목(주제어·ID)은 값보다 무겁게 본다."""
    squashed = re.sub(r"\s+", "", text)
    return (2 * sum(term_in_text(word, text) for word in words)
            + sum(_has_value(value, squashed) for value in values))


def prefilter(words: list[str], values: list[str]) -> list[str]:
    """DB에서 먼저 거를 글자. 여러 낱말 주제어는 낱말마다 찾는다."""
    parts = [part for word in words for part in word.split() if len(part) >= 2 and part not in GENERIC_WORDS]
    return list(dict.fromkeys([*parts, *values]))


def main_words(rows: list[dict], words: list[str]) -> list[str]:
    """문서에 실제로 적힌 첫 주제어. 분류기는 물은 대상을 먼저 적고, 뒤에는 '배치'처럼 흔한 말을 붙이기도 한다."""
    return next(([word] for word in words if any(term_in_text(word, row["text"]) for row in rows)), [])


def best_literal(rows: list[dict], words: list[str], values: list[str], limit: int) -> list[dict]:
    """항목·값이 가장 많이 적힌 문단 limit개. literal(점수)을 붙인다."""
    scored = [{**row, "literal": score} for row in rows if (score := literal_score(row["text"], words, values))]
    return sorted(scored, key=lambda row: row["literal"], reverse=True)[:limit]


# 산출물 ID와 컬럼명 (IF-012, TB_ORDER, ERP_SLIP_NO)
_ITEM = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*(?:[-_][A-Z0-9]+)+(?![A-Za-z0-9])")
_ASSIGNED = re.compile(r"담당\s*(?:개발|업무)팀")
_VALUE_NEAR = 40  # 항목 이름 뒤 이 글자 수 안에 적힌 첫 값을 그 항목의 값으로 본다


def changed_items(summaries: list[str]) -> list[str]:
    """변경 요약에 적힌 산출물 ID·컬럼명. "TB_ORDER.ERP_SLIP_NO"처럼 컬럼이 있으면 테이블 이름은 뺀다 (어디에나 적혀 있다)."""
    text = "\n".join(summaries)
    tables = {found for found in _ITEM.findall(text) if f"{found}." in text}
    return [found for found in dict.fromkeys(_ITEM.findall(text)) if found not in tables]


def search_keys(terms: list[str] | None, summaries: list[str]) -> list[str]:
    """바뀐 항목이 팀 문서에 적혀 있는지 찾을 말: 주제어, 없으면 요약의 ID·컬럼명.
    "무료배송 기준"은 '무료배송'으로 넓혀 찾는다. 좁게 찾으면 있는 곳을 두고 없다고 말하게 된다."""
    keys = []
    for word in topic_words(terms):
        if not re.match(r"[±\d]", word):  # 값은 항목이 아니다
            keys.append(" ".join(part for part in word.split() if part not in GENERIC_WORDS) or word)
    keys = list(dict.fromkeys(keys))
    keys = [key for key in keys if not any(key != other and key in other for other in keys)]
    return keys or changed_items(summaries)


_ROW_ID = re.compile(r"(?:ID|테이블명)\s*:\s*([A-Z][A-Z0-9]*(?:[-_][A-Z0-9]+)+)")


def _place(line: str, heading: str | None) -> str:
    """그 줄이 설명하는 산출물: 표 행의 ID, 없으면 제목의 마지막 ID (SCR-005 상품 상세 > Description → SCR-005)."""
    if found := _ROW_ID.search(line):
        return found.group(1)
    return next(reversed(_ITEM.findall(heading or "")), "")


def owned_items(rows: list[dict], team: str) -> list[str]:
    """담당 팀이 team으로 적힌 산출물 ("화면 ID: SCR-005 | … | 담당 개발팀: 회원·상품 업무개발" → SCR-005)."""
    return list(dict.fromkeys(
        place for row in rows for line in row["text"].splitlines()
        if _ASSIGNED.search(line) and team in line and (place := _place(line, row.get("heading")))))


def places_of(row: dict, words: list[str], team: str, owned: list[str]) -> list[str]:
    """words가 적힌 줄이 설명하는 산출물 이름. 다른 팀 문서면 team이 담당하는 산출물만."""
    heading = row.get("heading") or ""
    found = []
    for line in row["text"].splitlines():
        if not any(term_in_text(word, line) for word in words):
            continue
        place = _place(line, heading)
        if row["owner_team"] == team or place in owned:
            found.append(place or heading.split(">")[-1].strip())
    return found


def written_at(rows: list[dict], key: str, team: str, owned: list[str]) -> str | None:
    """key가 적힌 곳 이름 ("03_화면설계서.pptx SCR-005"). 팀 문서를 먼저 본다."""
    for row in sorted(rows, key=lambda row: row["owner_team"] != team):
        if places := places_of(row, [key], team, owned):
            place = f"{row['document_name']} {places[0]}".strip()
            # 담당 화면이라도 문서는 다른 팀 것일 수 있다: 문서를 고치는 팀을 함께 알린다
            return place if row["owner_team"] in (team, None) else f"{place} ({row['owner_team']} 문서)"
    return None


_PIECE = re.compile(r"\s\|\s|\.\s")  # 표의 칸, 문장


def current_values(rows: list[dict], word: str) -> tuple[list[str], list[str]]:
    """항목 이름이 적힌 줄에서 (지금 값, 함께 적힌 산출물 ID). "결제 유효시간 15분" → 15분, "유효시간 경과 … (IF-027)" → IF-027."""
    values, ids = [], []
    for row in rows:
        for line in row["text"].splitlines():
            if not term_in_text(word, line):
                continue
            ids += ID_PATTERN.findall(line)
            # 같은 칸·문장에 항목의 낱말과 함께 적힌 값 ("판정은 입고 후 3영업일 이내에 한다"). 옆 문장의 다른 값은 뺀다
            parts = [part for part in word.split() if part not in GENERIC_WORDS] or [word]
            near = [found.group() for piece in _PIECE.split(line) if any(part in piece for part in parts)
                    if (found := _VALUE.search(piece))]
            if near:
                values += [re.sub(r"\s+", "", value) for value in near]
                continue
            starts = [line.find(part) for part in word.split() if part in line]
            if starts and (found := _VALUE.search(line[min(starts):max(starts) + len(word) + _VALUE_NEAR])):
                values.append(re.sub(r"\s+", "", found.group()))
    # 같은 줄의 다른 값(허용 오차 ±1%)도 섞이므로 여러 곳에 적힌 값을 앞에 둔다
    return [value for value, _ in Counter(values).most_common()], list(dict.fromkeys(ids))


def linked_passages(rows: list[dict], word: str, values: list[str], ids: list[str], limit: int) -> list[dict]:
    """항목의 지금 값을 쓰는 문단: 값이 적힌 줄에 항목의 낱말이 있거나("결제기한일시 … + 15분"),
    항목과 함께 적힌 ID의 문단이다("IF-027 … 결제대기 상태로 15분 경과"). linked에 그 값을 적는다."""
    parts = [part for part in word.split() if len(part) >= 2 and part not in GENERIC_WORDS]
    found = []
    for row in rows:
        lines = row["text"].splitlines()
        in_heading = any(item in (row.get("heading") or "") for item in ids)
        scores = [(2 * (in_heading or any(item in line for item in ids)) + any(term_in_text(part, line) for part in parts), value)
                  for line in lines for value in values if _has_value(value, re.sub(r"\s+", "", line))]
        score, value = max(scores, default=(0, ""))
        if score:
            found.append((score, {**row, "literal": score, "linked": value}))
    return [row for _, row in sorted(found, key=lambda pair: pair[0], reverse=True)[:limit]]


# ── 영향 질문: 항목에서 연결된 산출물 따라가기 ──
_REQUIREMENT = re.compile(r"요구사항 ID\s*:\s*([A-Z][A-Z0-9]*(?:[-_][A-Z0-9]+)+)")
_RELATED_SCREENS = re.compile(r"관련 화면\s*(?:\|\s*열\d+)?\s*:\s*([^|\n]+)")
_UNIT = re.compile(r"[가-힣%]+$")


def requirement_ids(rows: list[dict], words: list[str]) -> list[str]:
    """항목을 정의한 요구사항 ID: 요구사항 줄에 항목이 적혀 있는 것. 추적표 줄은 정의가 아니라 뺀다."""
    return list(dict.fromkeys(
        found.group(1) for row in rows for line in row["text"].splitlines()
        if (found := _REQUIREMENT.search(line)) and not is_trace(line) and any(term_in_text(word, line) for word in words)))


def requirements_with_value(rows: list[dict], terms: list[str] | None, values: list[str]) -> list[str]:
    """바뀐 값과 주제의 낱말이 함께 적힌 요구사항 ("전결 한도" 2,000만원 → "2,000만원 미만은 구매팀장 전결"인 SFR-014)."""
    words = [word for term in terms or [] for word in term.split() if len(word) >= 2 and word not in GENERIC_WORDS]
    return requirement_ids(
        [{**row, "text": "\n".join(line for line in row["text"].splitlines()
                                   if any(_has_value(value, re.sub(r"\s+", "", line)) for value in values))}
         for row in rows], words)


# 옛 값 찾기: 범위("8~20자")는 끝 값이 같을 수 있어 통째로 비교한다
_RANGE_VALUE = re.compile(r"[±]?\d[\d,.~]*\s*(?:만\s*원|원|영업일|개월|일|자|분|시간|개사|개|%|명|건|초|회)")
RANGE_VALUE = _RANGE_VALUE  # 값 (10~20자, ±1%, 70,000원)
_COLUMN_NAME = re.compile(r"컬럼명\s*:\s*([A-Z][A-Z0-9_]+)")


_CHANGE_LOG = re.compile(r"(?:문서|변경)\s*이력")


def _is_change_log(row: dict) -> bool:
    """변경 이력 문서에는 옛 값이 적혀 있는 것이 맞다: 고칠 곳이 아니다."""
    return bool(_CHANGE_LOG.search(row.get("document_name") or ""))


def stale_places(rows: list[dict], key: str, summaries: list[str], team: str, owned: list[str]) -> list[tuple[str, str, str]]:
    """바뀐 항목이 옛 값으로 남아 있는 곳: (문서와 산출물, 옛 값, 문서를 가진 팀)."""
    found = []
    for part in (part for summary in summaries for part in FRAGMENT.split(with_arrows(summary)) if "→" in part and term_in_text(key, part)):
        old, new = ([re.sub(r"\s+", "", value) for value in _RANGE_VALUE.findall(side)] for side in part.split("→", 1))
        if not old or not new or old[-1] == new[0]:
            continue
        for row in rows:
            if _is_change_log(row):
                continue
            for line in row["text"].splitlines():
                squashed = re.sub(r"\s+", "", line)
                if _has_value(old[-1], squashed) and not _has_value(new[0], squashed) and (
                        places := places_of({**row, "text": line}, [key], team, owned)):
                    column = _COLUMN_NAME.search(line)
                    place = f"{places[0]}.{column.group(1)}" if column else places[0]
                    found.append((f"{row['document_name']} {place}", old[-1], row["owner_team"]))
    return list(dict.fromkeys(found))


@dataclass(frozen=True)
class ValueChange:
    """요약 한 조각의 "옛 값 → 새 값". words는 항목을 가리키는 낱말."""

    label: str
    old: str
    new: str
    words: tuple[str, ...]


_CHAPTER = re.compile(r"(?<![가-힣\d])\d+(?:장|절)(?![가-힣])")
_NOT_ITEM_WORDS = GENERIC_WORDS | {"이상", "미만", "이내", "이하", "초과", "대상", "상한", "산정", "안내", "구간", "시작", "결과", "수신"}


def _item_words(text: str) -> tuple[str, ...]:
    """"5장 표준 리드타임 7영업일" → (표준, 리드타임)."""
    text = _ITEM.sub(" ", _CHAPTER.sub(" ", _RANGE_VALUE.sub(" ", text)))
    return tuple(word for word in question_words(text) if word not in _NOT_ITEM_WORDS and re.search(r"[가-힣]", word))


def value_changes(summaries: list[str], terms: list[str] | None) -> tuple[list[ValueChange], list[str]]:
    """변경 요약(최근 것부터)에서 (숫자로 비교할 수 있는 변경, 비교할 수 없는 변경). 나중에 옛 값으로 되돌린 변경은 뺀다."""
    parts = [part.strip() for summary in summaries for part in FRAGMENT.split(with_arrows(summary)) if "→" in part]
    parts = [part for part in parts if any(term_in_text(term, part) for term in terms or [])] or parts
    changes: list[ValueChange] = []
    unchecked = []
    for part in dict.fromkeys(parts):
        left, right = part.split("→", 1)
        old, new = ([re.sub(r"\s+", "", value) for value in _RANGE_VALUE.findall(side)] for side in (left, right))
        if not old or not new:
            unchecked.append(part.rstrip("."))
            continue
        words = _item_words(left)
        if old[-1] == new[0] or any(later.new == old[-1] and set(later.words) & set(words) for later in changes):
            continue
        label = re.sub(r"\s*\([^)]*\)?\s*$", "", part).rstrip(". ")
        changes.append(ValueChange(label, old[-1], new[0], words))
    return changes, unchecked


def unreflected_places(rows: list[dict], changes: list[ValueChange]) -> list[tuple[ValueChange, dict, str]]:
    """옛 값만 적혀 있고 같은 항목을 말하는 곳. "반려 후 6개월"처럼 값만 같은 다른 항목은 뺀다.
    50,000원처럼 쉼표가 있는 큰 금액은 우연히 겹치는 일이 드물어 항목 이름이 없어도 찾는다. row의 text는 그 줄만 남긴다."""
    found, seen = [], set()
    for change in changes:
        for row in rows:
            if _is_change_log(row):
                continue
            for line in row["text"].splitlines():
                squashed = re.sub(r"\s+", "", line)
                if not _has_value(change.old, squashed) or _has_value(change.new, squashed):
                    continue
                if not any(term_in_text(word, line) for word in change.words) and not re.search(r"\d,\d{3}", change.old):
                    continue
                place = _place(line, row.get("heading")) or (row.get("heading") or "").split(">")[-1].strip()
                if column := _COLUMN_NAME.search(line):
                    place = f"{place}.{column.group(1)}"
                section = next(reversed(_ITEM.findall(row.get("heading") or "")), "")
                if section and not place.startswith(section):  # "P-03 발주 > 업무 규칙"의 BR-08 → P-03 BR-08
                    place = f"{section} {place}"
                if (row["document_name"], place) not in seen:
                    seen.add((row["document_name"], place))
                    found.append((change, {**row, "text": line}, place))
    return found


def same_topic_interfaces(rows: list[dict], terms: list[str] | None, changed: list[str], owned: list[str]) -> list[tuple[dict, str]]:
    """바뀐 것과 같은 주제의 다른 인터페이스 중 owned(팀이 맡은 테이블)를 쓰는 문단과 그 테이블. 주제 낱말이 많이 맞는 것부터."""
    words = [word for term in terms or [] for word in term.split() if len(word) >= 2 and word not in GENERIC_WORDS]
    found = []
    for row in rows:
        item, heading = last_item(row.get("heading")), row.get("heading") or ""
        if not item or not item.startswith("IF-") or item in changed:
            continue
        name = heading.rsplit(item, 1)[1]
        score = sum(word in name for word in set(words))
        if score and (table := next((table for table in owned if table.startswith("TB_") and term_in_text(table, row["text"])), None)):
            found.append((score, (row, table)))
    return [pair for _, pair in sorted(found, key=lambda pair: pair[0], reverse=True)]


_TRACE_PART = re.compile(r"\|\s*(화면|인터페이스)[^|:]*:\s*([^|\n]+)")
_TRACE_TEAM = re.compile(r"담당 개발팀\s*:\s*([^|\n]+)")


_INTERVAL = re.compile(r"(?<![가-힣])주기\s*(?:\|\s*열\d+)?\s*:\s*([^|\n]+)")
_STEP = re.compile(r"단계\s*:\s*([^|\n]+)")


def interface_summary(row: dict) -> str:
    """인터페이스 상세 문단 → "IF-034 재고 변경 ERP 전송 (주기: 실시간)"."""
    item = last_item(row.get("heading"))
    name = (row.get("heading") or "").rsplit(item, 1)[1].split(">")[0].strip() if item else ""
    interval = _INTERVAL.search(row["text"])
    return f"{item} {name}".strip() + (f" (주기: {interval.group(1).strip()})" if interval else "") if item else ""


def flow_summary(row: dict, items: list[str]) -> str:
    """업무 흐름 문단에서 items의 단계와 바로 다음 단계 → "서명 완료 수신·단가 확정(IF-036) → ERP 구매단가 전송(IF-028)"."""
    steps = [(step.group(1).strip(), [item for item in ID_PATTERN.findall(line) if item.startswith("IF-")])
             for line in row["text"].splitlines() if (step := _STEP.search(line))]
    at = next((index for index, (_, ids) in enumerate(steps) if set(ids) & set(items)), None)
    if at is None or at + 1 >= len(steps):
        return ""
    return " → ".join(f"{name}({', '.join(ids)})" if ids else name for name, ids in steps[at:at + 2])


def line_place(row: dict, word: str) -> str | None:
    """word가 적힌 줄이 설명하는 산출물 이름 (없으면 제목). 적혀 있지 않으면 None."""
    return next((_place(line, row.get("heading")) or (row.get("heading") or "").split(">")[-1].strip()
                 for line in row["text"].splitlines()[1:] or row["text"].splitlines() if term_in_text(word, line)), None)


def traced_requirements(rows: list[dict], items: list[str]) -> list[str]:
    """추적표에서 items(테이블·인터페이스·화면 ID)가 적힌 요구사항 ID."""
    return list(dict.fromkeys(
        _REQUIREMENT.search(line).group(1) for row in rows for line in row["text"].splitlines()
        if is_trace(line) and any(re.search(rf"(?<![A-Z0-9_-]){re.escape(item)}(?![A-Z0-9_-])", line) for item in items)))


def trace_sentence(line: str) -> tuple[str, list[str]]:
    """추적표 한 줄 → (안내 문장, 화면·인터페이스 ID)."""
    items = [item for _, value in _TRACE_PART.findall(line) for item in ID_PATTERN.findall(value)]
    team = _TRACE_TEAM.search(line)
    owner = f" (담당 개발팀: {team.group(1).strip()})" if team else ""
    return (f"요구사항 추적표에서 {_REQUIREMENT.search(line).group(1)}에 연결된 화면·인터페이스: {', '.join(items)}{owner}", items)


def is_trace(line: str) -> bool:
    """요구사항 추적표의 줄: 요구사항 하나에 화면·인터페이스·테스트케이스가 함께 적혀 있다."""
    return bool(_REQUIREMENT.search(line)) and "인터페이스" in line and "테스트케이스" in line and "화면" in line


def trace_rows(rows: list[dict], requirements: list[str]) -> list[dict]:
    """requirements의 추적표 줄만 남긴 문단."""
    found = []
    for row in rows:
        lines = [line for line in row["text"].splitlines()
                 if is_trace(line) and _REQUIREMENT.search(line).group(1) in requirements]
        if lines:
            found.append({**row, "text": "\n".join(lines)})
    return found


def screens_of(rows: list[dict], items: list[str]) -> list[str]:
    """인터페이스가 쓰이는 화면 ID ("IF ID: IF-008 | … | 관련 화면: SCR-007" → SCR-007)."""
    screens = []
    for row in rows:
        for line in row["text"].splitlines():
            if _place(line, row.get("heading")) in items and (found := _RELATED_SCREENS.search(line)):
                screens += ID_PATTERN.findall(found.group(1))
    return list(dict.fromkeys(screens))


def lines_with(rows: list[dict], items: list[str], limit: int) -> list[dict]:
    """items(ID)를 설명하는 줄만 남긴 문단 limit개."""
    found = []
    for row in rows:
        lines = [line for line in row["text"].splitlines() if _place(line, None) in items]
        if lines:
            found.append({**row, "text": "\n".join(lines)})
    return found[:limit]


def value_units(text: str) -> list[str]:
    """글에 적힌 값의 단위 ("2000자로 늘리면" → 자)."""
    return list(dict.fromkeys(
        unit.group() for value in _VALUE.findall(text) if (unit := _UNIT.search(re.sub(r"\s", "", value)))))


def has_unit_value(text: str, units: list[str]) -> bool:
    return any(value.replace(" ", "").endswith(tuple(units)) for value in _VALUE.findall(text)) if units else False


def last_item(heading: str | None) -> str | None:
    """제목이 설명하는 산출물 ID ("IF-015 리뷰 작성 > 요청 항목" → IF-015)."""
    return next(reversed(_ITEM.findall(heading or "")), None)


_NEW_VALUE = re.compile(r"(\S{2,}?)(?:\s*방식)?(?:으로|로)\s*(?:바뀌|바꾸|변경|전환|늘|줄|하면)")


def approved_already(question: str, terms: list[str] | None, summaries: list[str]) -> bool:
    """"웹훅으로 바뀌면"이라고 물었지만 그 값으로 바꾼 변경이 이미 승인됐는지. summaries는 최근 승인부터.
    그 뒤에 다시 다른 값으로 바뀌었으면(왼쪽에 적힌 값) 아직 일어나지 않은 변경으로 본다."""
    if not (found := _NEW_VALUE.search(question)):
        return False
    value = re.sub(r"\s", "", found.group(1)).lower()
    words = [word for term in terms or [] for word in term.split()
             if len(word) >= 2 and word not in GENERIC_WORDS and word.lower() not in value and value not in word.lower()]
    for part in (part for summary in summaries for part in FRAGMENT.split(with_arrows(summary)) if "→" in part):
        if not any(term_in_text(word, part) for word in words):
            continue
        before, after = (re.sub(r"\s", "", side).lower() for side in part.split("→", 1))
        if value in after:
            return True
        if value in before:
            return False
    return False


# ── 문서 내용 질문: 질문의 낱말이 한 줄에 함께 적힌 문단 ──
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]*|[가-힣]+")
_PARTICLE = re.compile(r"(?<=[가-힣]{2})(?:으로|에서|에게|까지|부터|은|는|이|가|을|를|의|에|도|만|로|와|과)$")
SAME_LINE_WORDS = 2  # 한 줄에 함께 적혀 있어야 하는 최소 낱말 수


def question_words(question: str) -> list[str]:
    """질문에서 조사를 뗀 낱말. 문서에 없는 말(몇, 왜, 생겼어)은 어차피 맞는 줄이 없어 따로 거르지 않는다."""
    words = [_PARTICLE.sub("", word) for word in _WORD.findall(question)]
    return list(dict.fromkeys(word for word in words if len(word) >= 2))


def same_line_passages(rows: list[dict], words: list[str], limit: int) -> list[dict]:
    """낱말이 한 줄에 가장 많이 함께 적힌 문단. 드문 낱말일수록 무겁게 본다 ('컬럼'보다 '전표번호')."""
    counts = {word: sum(term_in_text(word, row["text"]) for row in rows) for word in words}
    weight = {word: math.log(1 + len(rows) / count) for word, count in counts.items() if count}
    scored = []
    for row in rows:
        best = 0.0
        for line in row["text"].splitlines():
            matched = [word for word in weight if term_in_text(word, line)]
            if len(matched) >= SAME_LINE_WORDS:
                best = max(best, sum(weight[word] for word in matched))
        if best:
            scored.append((best, {**row, "literal": 1}))
    return [row for _, row in sorted(scored, key=lambda pair: pair[0], reverse=True)[:limit]]


# ── 문서 내용 질문: 컬럼 이름으로만 적힌 문단 ──
COLUMN_NAME_LABEL = "컬럼 한글명"  # 테이블정의서의 컬럼 줄 표시
_COLUMN = re.compile(r"컬럼명: *([A-Z][A-Z0-9_]+) *\| *컬럼 한글명: *([^|\n]+)")
MIN_NAME_LENGTH = 4  # '상태', '번호'처럼 짧은 말은 컬럼이 너무 많이 걸린다
MAX_COLUMNS = 3  # 이보다 많이 걸리면 무엇을 묻는지 알 수 없어 쓰지 않는다


def _same_name(word: str, name: str) -> bool:
    """신용등급 = 신용평가등급. 가운데 말을 줄여 부르는 것까지 같게 본다 (앞뒤 두 글자 이상이 맞아야 한다)."""
    if word == name:
        return True
    return any(name.startswith(word[:cut]) and name.endswith(word[cut:])
               for cut in range(2, len(word) - 1)) and len(name) > len(word)


def named_columns(definitions: list[str], words: list[str]) -> dict[str, str]:
    """질문이 말한 항목의 컬럼 {CREDIT_GRADE: 신용평가등급}. 테이블정의서의 컬럼 한글명으로 찾는다."""
    words = [word for word in words if len(word) >= MIN_NAME_LENGTH]
    columns = {}
    for text in definitions:
        for column, label in _COLUMN.findall(text):
            name = re.sub(r"\s", "", label)
            if any(_same_name(word, name) for word in words):
                columns[column] = label.strip()
    return columns if len(columns) <= MAX_COLUMNS else {}


def with_column_names(text: str, columns: dict[str, str]) -> str:
    """컬럼 이름 옆에 한글명을 붙인다. 읽는 쪽이 같은 항목인 것을 알 수 있어야 한다."""
    for column, label in columns.items():
        text = re.sub(rf"(?<![A-Z0-9_]){column}(?![A-Z0-9_])", f"{column}({label})", text)
    return text
