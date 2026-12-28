"""영향 팀 판정 새 재료: 켜고 끄기와 재료 만들기 (테스트계획 5단계 ③, 26.12.18)

켜고 끄는 곳
    ENABLED      운영(판정 워커 worker/tasks/impact.py)의 스위치. 지금 V_IMPROVED = v_final + 개선 수정 1·2·3 (해시 8717c3fd, 알림 이력 있으면 b040a1d5).
    V_FINAL      C·D 최종 평가 설정 (해시 0c2edc66 / cd586ad2). 모두 끄면 v_base(해시 8a1b6e4a).
    실험         tools/eval_judge.py가 재료마다 옵션(--keyword, --context …)으로 Materials를 만들어 넘긴다. ENABLED는 건드리지 않는다.
    4-2ⓑ 표 행 단위 청크는 측정 뒤 채택하지 않아 코드를 되돌렸다 (26.12.18, 운영 청크 지문을 바꾸지 않으려고).

켜면 생기는 것
    재료가 켜지면 문제지에 새 칸이 생기고(inputs.build_judge_input), 프롬프트에 그 칸을 읽는 문장이 붙는다(prompts/judge.py).
    꺼져 있으면 칸도 문장도 없다 → 꺼진 상태의 문제지·프롬프트는 이 파일이 생기기 전과 한 글자도 같다.

재료 만들기 (이 파일의 함수는 모두 순수 함수다. DB·LLM을 모르므로 운영과 실험이 같은 함수를 쓴다)
    4-3 attach_context     바뀐 행에 앞뒤 문맥(같은 행의 다른 칸 / 같은 제목 아래 앞뒤 문단)을 붙인다
    4-4 schedule_paragraphs 바뀐 날짜 근처 날짜가 적힌 문단: 바뀐 문서 안 이 팀 담당 일정 행 + 팀 문서
    4-5 assigned_items     바뀐 ID에 문서가 적어 둔 담당 팀 (화면설계서 '담당 개발팀' 등)
    4-6 alert_history      같은 ID·값을 다룬 최근 변경에서 팀마다 알림을 받았는지
    4-7 (참조 그래프)       pipeline/entities/references.team_followed_documents — 바뀐 문서가 참조하는(따르는) 팀 문서
    4-2ⓐ (키워드 섞기)      worker/related_paragraphs.top_paragraphs(keyword=True)
    수정 2 shared_fields   공유 ID에서 바뀐 열·옛 값이 팀 문서의 그 ID 자리에 있는지 (수정 1은 alert_history의 already_alerted_rows)

글은 마스킹된 문서(analyze의 PreparedDocument)에서만 가져온다. 이 파일은 마스킹하지 않는다 (inputs.py 규칙 6).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

from app.pipeline.diff.diff import ParagraphRef, location_label, paragraph_refs
from app.pipeline.entities.extract import extract_ids, find_ids
from app.pipeline.models import ParsedDocument

# ───────────── 켜고 끄기 ─────────────

@dataclass(frozen=True)
class Materials:
    """5단계 ③ 새 재료 스위치. 기본값은 모두 꺼짐 (= v_base)."""

    keyword: bool = False        # 4-2ⓐ 본문 문구: 유사 문단 검색에 키워드(BM25)를 섞고, 벡터 문턱 아래여도 키워드로 걸린 문단은 넣는다
    context: bool = False        # 4-3 앞뒤 문맥: 바뀐 행마다 같은 행의 다른 칸(표) 또는 같은 제목 아래 앞뒤 문단(글)을 붙인다
    schedule: bool = False       # 4-4 다른 문서의 일정: 바뀐 날짜 ±7일 안 날짜가 적힌 이 팀 일정(바뀐 문서의 이 팀 담당 행, 팀 문서 문단)을 그 팀 칸에 붙인다
    assignment: bool = False     # 4-5 담당 팀: 바뀐 ID에 문서가 적어 둔 담당 팀(예: 화면설계서 '담당 개발팀')을 그 팀 칸에 붙인다
    alert_history: bool = False  # 4-6 알림 이력: 같은 ID·값을 다룬 최근 변경에서 이 팀이 알림을 받았는지를 그 팀 칸에 붙인다
    hierarchy: bool = False      # 4-7 문서 상하위 관계: 바뀐 문서가 참조하는(따르는) 이 팀 문서를 그 팀 칸에 붙인다
    # 프롬프트 조정 (재료가 아니라 판정 기준 문장, prompts/judge._RULES). ④·⑤ 문장은 alert_history·hierarchy를 켜면 같이 붙는다
    rule_schedule: bool = False  # ① 일정이 바뀐 경우의 기준
    rule_named: bool = False     # ② 담당·대상으로 이름이 적혀 있다는 것만으로는 아님
    rule_maybe: bool = False     # ③ '가능성'은 고칠 것을 구체적으로 말할 수 있을 때
    # 7단계 D 평가 뒤 개선 (판정기_개선방향.md, 26.12.28). 끄면 v_final과 같다
    alert_new_values: bool = False  # 수정 1: 알림 이력에 '이미 알린 값만 옮겨 적은 행 번호'(already_alerted_rows)를 넣고 ④ 문장을 그 칸으로 바꾼다
    shared_fields: bool = False     # 수정 2: 공유 ID마다 바뀐 칸이 이 팀 문서의 그 자리에 있는지 + 확신도 '높음' 정의
    past_outcomes: bool = False     # 수정 3: 과거 기록을 확정 결과 전부로('있음-AI맞음'·'없음-AI맞음' 더함) + 좁은 우선순위

    def names(self) -> tuple[str, ...]:
        """켜진 재료 이름 (결과 기록용)."""
        return tuple(name for name, on in vars(self).items() if on)


OFF = Materials()       # 모두 꺼짐 = v_base. 함수 인자의 기본값으로 쓴다
# v_final (5단계 ⑧, 26.12.22). 유사 문단 5·5·전체는 related_paragraphs에 있다.
# alert_history(4-6 v2 + ④ 문장)는 작업에 알림 이력이 있을 때만 켜진다 (worker/tasks/impact.py):
# 있으면 프롬프트 해시 cd586ad2, 없으면 0c2edc66
V_FINAL = Materials(keyword=True, schedule=True, alert_history=True, rule_schedule=True)
# v_improved = v_final + 개선 수정 1·2·3 (26.12.28, 측정 전, 판정기_개선방향.md). 해시는 tests/unit/test_judge_materials.py
V_IMPROVED = replace(V_FINAL, alert_new_values=True, shared_fields=True, past_outcomes=True)
ENABLED = V_IMPROVED   # 운영 스위치


def for_job(enabled: Materials, has_alert_history: bool) -> Materials:
    """이 작업에 쓸 스위치: 알림 이력이 없으면 alert_history를 끈다 (빈 칸과 ④ 문장을 붙이지 않는다 = 실험의 '알림 이력 없음').
    새 값(수정 1)은 알림 이력 칸 안의 값이라 같이 끈다."""
    return enabled if has_alert_history else replace(enabled, alert_history=False, alert_new_values=False)


# ───────────── 공통: 문서의 문단·표 행 ─────────────

CONTEXT_KEY = "문맥"   # 변경 행(dict)에 붙이는 앞뒤 문맥 칸 이름. inputs.ChangeRow가 읽는다

_PAGE_PART = re.compile(r"^(\d+쪽|슬라이드 \d+)$")


def _row_label(row: Sequence[str | None]) -> str:
    """표 행을 가리키는 이름: 처음으로 값이 있는 칸 (diff._row_label과 같은 규칙)."""
    return " ".join(next((value for value in row if value), "").split())


def _row_text(columns: Sequence[str], row: Sequence[str | None], skip: str = "") -> str:
    """표 행 하나를 "열: 값 | 열: 값" 글로. skip 열(바뀐 칸)은 뺀다."""
    return " | ".join(
        f"{column}: {' '.join(value.split())}"
        for column, value in zip(columns, row)
        if value and not _same_column(column, skip)
    )


def _same_column(column: str, item: str) -> bool:
    """diff 행의 '항목'과 표 열 이름이 같은 열인지. 두 줄 머리글은 "일정 > 종료"처럼 이어져 있다."""
    if not item:
        return False
    column, item = " ".join(column.split()), " ".join(item.split())
    return column == item or column.endswith(f"> {item}") or item.endswith(f"> {column}")


def _location_key(location: str) -> str:
    """위치 글자를 비교용으로: 쪽·슬라이드 번호를 빼고 공백을 하나로. 엑셀 정답 diff는 쪽 번호를 안 적는 일이 많다."""
    parts = [" ".join(part.split()) for part in location.split(">")]
    return " > ".join(part for part in parts if part and not _PAGE_PART.match(part))


def _units(document: ParsedDocument) -> list[tuple[ParagraphRef, tuple[str | None, ...] | None]]:
    """문서의 비교 단위: 표 행이면 (문단, 행), 글이면 (문단, None). 표지·개정 이력은 뺀다."""
    units = []
    for ref in paragraph_refs(document):
        if ref.meta:
            continue
        if ref.table_rows:
            units.extend((ref, row) for row in ref.table_rows)
        else:
            units.append((ref, None))
    return units


# ───────────── 4-3 앞뒤 문맥 ─────────────

CONTEXT_CHARS = 300   # 문맥 칸 하나의 글자 수 상한 (문제지가 길어지지 않게)


def attach_context(rows: Iterable[Mapping[str, object]], documents: Sequence[ParsedDocument]) -> list[dict]:
    """변경 행마다 '문맥' 칸을 붙인 새 목록. 파이프라인 diff와 엑셀 정답 diff가 같은 규칙을 쓴다 (테스트계획 10장).

    documents: 위치를 찾을 문서. 기준(HEAD) 버전을 먼저, 제출본을 다음에 준다 (추가된 행은 제출본에만 있다).
    규칙: 바뀐 행의 '위치'로 문서의 문단·표 행을 찾는다.
        표 행이면 같은 행의 안 바뀐 다른 칸을 "열: 값 | 열: 값"으로
        글이면 같은 제목 아래 바로 앞 문단과 바로 뒤 문단을 "앞: … / 뒤: …"로
        찾지 못하면 빈 글 (문맥 없이 판정한다)
    새 문서(기준 버전 없음)에는 부르지 않는다: 모든 행이 이미 문제지에 있어 문맥이 같은 글을 되풀이한다 (B 새 문서 문제지 +34%).
    """
    finders = [_ContextFinder(document) for document in documents]
    attached = []
    for row in rows:
        location, item = str(row.get("위치") or ""), str(row.get("항목") or "")
        context = next((text for finder in finders if (text := finder.context(location, item))), "")
        attached.append({**row, CONTEXT_KEY: context})
    return attached


class _ContextFinder:
    """문서 하나에서 위치 글자 → 그 자리의 앞뒤 문맥."""

    def __init__(self, document: ParsedDocument) -> None:
        self._units = _units(document)
        self._by_key: dict[str, int] = {}
        for index, (ref, row) in enumerate(self._units):
            label = location_label(ref, _row_label(row)) if row is not None else location_label(ref)
            self._by_key.setdefault(_location_key(label), index)   # 같은 위치가 또 나오면 처음 것

    def context(self, location: str, item: str) -> str:
        index = self._find(_location_key(location))
        if index is None:
            return ""
        ref, row = self._units[index]
        if row is not None:
            return _row_text(ref.table_columns, row, skip=item)[:CONTEXT_CHARS]
        before, after = self._neighbor(index, -1), self._neighbor(index, +1)
        half = CONTEXT_CHARS // 2
        return " / ".join(
            f"{label}: {text[:half]}" for label, text in (("앞", before), ("뒤", after)) if text
        )

    def _find(self, key: str) -> int | None:
        if not key:
            return None
        if key in self._by_key:
            return self._by_key[key]
        # 한쪽 위치에만 앞마디(시트 이름·상위 제목)가 더 붙은 경우: 끝이 맞는 것 중 처음
        return next(
            (index for label, index in self._by_key.items()
             if label.endswith(f"> {key}") or key.endswith(f"> {label}")),
            None,
        )

    def _neighbor(self, index: int, step: int) -> str:
        """같은 제목·같은 시트·같은 슬라이드 안의 바로 앞(-1)·뒤(+1) 글. 표 행이면 행 전체를 글로."""
        ref = self._units[index][0]
        place = (ref.heading_path, ref.location.sheet, ref.location.slide)
        neighbor = index + step
        while 0 <= neighbor < len(self._units) and self._units[neighbor][0] is ref:
            neighbor += step   # 같은 표의 다른 행이 아니라 다른 블록으로 넘어갈 때까지
        if not 0 <= neighbor < len(self._units):
            return ""
        other, row = self._units[neighbor]
        if (other.heading_path, other.location.sheet, other.location.slide) != place:
            return ""
        return _row_text(other.table_columns, row) if row is not None else " ".join(other.text.split())


# ───────────── 4-4 다른 문서의 일정 ─────────────

# 바뀐 날짜에서 이만큼 안쪽 날짜가 적힌 문단만. 근거: 4단계 놓침 중 근거가 바뀐 문서의 이 팀 담당 일정 행이던
# 3쌍(TR-A-052 디자인 7일, CHG-B08 DA 3일, TR-B-042 DA 7일)을 모두 담는 가장 작은 값 (5단계 ③ 4-4 확인, 26.12.18)
SCHEDULE_WINDOW_DAYS = 7
SCHEDULE_PER_TEAM = 3       # 팀마다 넣는 문단 수 (유사 문단 PER_TEAM과 같은 크기)
SCHEDULE_CHARS = 300        # 문단 하나의 글자 수 상한

# 2027-02-12 · 2027.02.12 · 2027/2/12 · 2027년 2월 12일
_DATE = re.compile(r"(20\d{2})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})(?!\d)")


@dataclass(frozen=True)
class ScheduleParagraph:
    """바뀐 날짜 근처 날짜가 적힌 팀 문서 문단 (재료 4-4)."""

    document: str
    location: str
    text: str                          # 마스킹된 글 (표 행이면 "열: 값 | …")
    days_apart: int                    # 바뀐 날짜와 가장 가까운 날짜의 차이 (일)


def find_dates(*texts: str) -> list[date]:
    """글에 나온 날짜 (없는 날짜 2027-02-30 같은 것은 버린다)."""
    found = []
    for text in texts:
        for year, month, day in _DATE.findall(text or ""):
            try:
                found.append(date(int(year), int(month), int(day)))
            except ValueError:
                continue
    return found


def change_dates(rows: Iterable[Mapping[str, object]]) -> list[date]:
    """바뀐 행의 이전·이후 값에 나온 날짜. 노이즈 행은 뺀다."""
    return sorted({
        day for row in rows if not row.get("노이즈")
        for day in find_dates(str(row.get("이전 값") or ""), str(row.get("이후 값") or ""))
    })


def schedule_paragraphs(
    rows: Iterable[Mapping[str, object]],
    team_documents: Mapping[int, Iterable[tuple[str, ParsedDocument]]],
    changed_document: tuple[str, ParsedDocument] | None = None,
    team_names: Mapping[int, str] | None = None,
) -> dict[int, tuple[ScheduleParagraph, ...]]:
    """팀 ID → 바뀐 날짜 근처(±SCHEDULE_WINDOW_DAYS) 날짜가 적힌 문단, 가까운 순 SCHEDULE_PER_TEAM개.

    찾는 곳 두 가지 (4단계 놓침의 근거가 있던 곳, 5단계 ③ 4-4 확인)
        바뀐 문서(기준 버전) 안에서 담당 칸(담당 팀·수행 주체)에 그 팀이 적힌 표 행. 예: WBS M2 날짜가 바뀌면 같은 WBS의
            'DA 담당 연계 설계' 행. 바뀐 행 자신은 문제지에 이미 있으므로 뺀다. 새 문서(기준 버전 없음)는 None.
        그 팀 문서의 날짜가 적힌 문단 (바뀐 문서와 '팀 내부' 문서는 빼고 넘긴다, inputs.py 규칙 3)
    team_names: 팀 ID → 팀 이름 (바뀐 문서의 담당 칸을 팀에 맞출 때 쓴다).
    바뀐 행에 날짜가 없으면 빈 사전 (일정 변경이 아니다).
    """
    changed = change_dates(rows)
    if not changed:
        return {}
    found: dict[int, list] = {}

    def add(team_id: int, name: str, order: int, ref: ParagraphRef, row, text: str) -> None:
        days = [abs((day - near).days) for day in find_dates(text) for near in changed]
        if days and min(days) <= SCHEDULE_WINDOW_DAYS:
            label = location_label(ref, _row_label(row)) if row is not None else location_label(ref)
            found.setdefault(team_id, []).append((min(days), name, order, ScheduleParagraph(
                document=name, location=label, text=text[:SCHEDULE_CHARS], days_apart=min(days),
            )))

    if changed_document is not None and team_names:
        name, document = changed_document
        changed_rows = [_location_key(str(row.get("위치") or "")) for row in rows]
        for order, (ref, row) in enumerate(_units(document)):
            if row is None or _is_changed_row(location_label(ref, _row_label(row)), changed_rows):
                continue
            owners = {
                team_id
                for column, value in zip(ref.table_columns, row)
                if value and _OWNER_COLUMN.match(" ".join(column.split()))
                for team_id in _matching_teams(value, team_names)
            }
            for team_id in owners:
                add(team_id, name, order, ref, row, _row_text(ref.table_columns, row))
    for team_id, documents in team_documents.items():
        for name, document in documents:
            for order, (ref, row) in enumerate(_units(document)):
                add(team_id, name, order, ref, row,
                    _row_text(ref.table_columns, row) if row is not None else " ".join(ref.text.split()))
    by_team = {}
    for team_id, items in found.items():
        items.sort(key=lambda item: item[:3])   # 가까운 날짜 → 문서 이름 → 문서 안 순서
        by_team[team_id] = tuple(paragraph for *_, paragraph in items[:SCHEDULE_PER_TEAM])
    return by_team


def _is_changed_row(label: str, changed_rows: Sequence[str]) -> bool:
    """이 표 행이 바뀐 행 중 하나인지 (위치 글자로. 한쪽에만 앞마디가 더 붙은 경우도 같은 행으로 본다)."""
    key = _location_key(label)
    return any(
        key == other or key.endswith(f"> {other}") or other.endswith(f"> {key}") for other in changed_rows if other
    )


# ───────────── 4-5 담당 팀 ─────────────

ASSIGNED_PER_TEAM = 5   # 팀마다 넣는 담당 표시 수

# 담당 팀을 적는 열: '담당 개발팀'(요구사항·화면설계서) · '담당 업무팀'(테이블정의서) · '담당 팀'(WBS) · '조치 팀'(결함)
_ASSIGNEE_COLUMN = re.compile(r"^(담당\s*(개발|업무)?\s*팀|조치\s*팀)$")
_OWNER_COLUMN = re.compile(r"^(담당\s*(개발|업무)?\s*팀|조치\s*팀|수행\s*주체)$")   # 4-4: 위 열 + 테스트계획서 '수행 주체'
_NAME_SPLIT = re.compile(r"[,/\n]+|\s+및\s+")
_NAME_NOISE = re.compile(r"[\s·&()]+")


@dataclass(frozen=True)
class AssignedItem:
    """바뀐 ID를 이 팀이 맡는다고 적은 문서의 표 행 (재료 4-5)."""

    id: str
    document: str
    location: str
    column: str                        # 담당을 적은 열 이름 (예: 담당 개발팀)
    value: str                         # 그 칸의 글 그대로 (예: 주문·결제 업무개발)


def _team_key(name: str) -> str:
    return _NAME_NOISE.sub("", name).lower()


def _matching_teams(value: str, team_names: Mapping[int, str]) -> list[int]:
    """담당 칸 글 → 팀 ID. 팀 이름과 서로 포함 관계면 같은 팀으로 본다 ("주문·결제" ↔ "주문·결제 업무개발")."""
    matched = []
    for part in _NAME_SPLIT.split(value):
        key = _team_key(part)
        if len(key) < 2:
            continue
        matched.extend(
            team_id for team_id, name in team_names.items()
            if (team := _team_key(name)) and (key in team or team in key) and team_id not in matched
        )
    return matched


def assigned_items(
    rows: Iterable[Mapping[str, object]],
    documents: Iterable[tuple[str, ParsedDocument]],
    team_names: Mapping[int, str],
) -> dict[int, tuple[AssignedItem, ...]]:
    """팀 ID → 바뀐 ID를 그 팀이 맡는다고 적은 표 행.

    documents: (문서 이름, 마스킹된 문서). 바뀐 문서(기준 버전·제출본)도 넣는다: 화면설계서가 바뀌면 그 화면 행에 담당 팀이 있다.
               '팀 내부' 문서는 빼고 넘긴다 (inputs.py 규칙 3).
    표 행의 첫 칸(행 이름)에 바뀐 ID가 있고, 담당 열(_ASSIGNEE_COLUMN)의 글이 팀 이름과 맞으면 그 팀 것으로 본다.
    """
    changed = frozenset().union(*(
        extract_ids(*(str(row.get(key) or "") for key in ("위치", "항목", "이전 값", "이후 값")))
        for row in rows if not row.get("노이즈")
    ))
    if not changed:
        return {}
    by_team: dict[int, list[AssignedItem]] = {}
    seen: set[tuple[int, str, str]] = set()
    for name, document in documents:
        for ref, row in _units(document):
            if row is None:
                continue
            ids = [item_id for item_id, *_ in find_ids(row[0] or "")] if row else []
            hit = next((item_id for item_id in ids if item_id in changed), None)
            if hit is None:
                continue
            for column, value in zip(ref.table_columns, row):
                if not value or not _ASSIGNEE_COLUMN.match(" ".join(column.split())):
                    continue
                for team_id in _matching_teams(value, team_names):
                    if (team_id, hit, name) in seen:   # 같은 문서의 같은 ID는 한 번만 (기준 버전·제출본이 겹친다)
                        continue
                    seen.add((team_id, hit, name))
                    by_team.setdefault(team_id, []).append(AssignedItem(
                        id=hit, document=name, location=location_label(ref, _row_label(row)),
                        column=" ".join(column.split()), value=" ".join(value.split()),
                    ))
    return {team_id: tuple(items[:ASSIGNED_PER_TEAM]) for team_id, items in by_team.items()}


# ───────────── 수정 2 공유 ID의 바뀐 칸 ─────────────

def shared_fields(
    rows: Iterable[Mapping[str, object]],
    team_documents: Mapping[int, Iterable[tuple[str, ParsedDocument]]],
) -> dict[int, dict[tuple[str, str], bool | None]]:
    """팀 ID → {(공유 ID, 팀 문서 이름): 그 ID에서 바뀐 칸이 팀 문서의 그 ID 자리에도 있는지}.

    자리 = 그 ID가 나오는 팀 문서의 표 행 또는 문단. 바뀐 행 하나마다 아래 중 하나라도 맞으면 True
        바뀐 열(항목)이 그 표 행의 열이거나 그 글에 나온다
        바뀌면서 없어진 낱말(이전 값에만 있는 것: 옛 값)이 그 글에 나온다
    판단할 것이 없으면(항목도 없어진 낱말도 없음 = 행·문단이 새로 생김) None. 바뀐 행이 여럿이면 True > None > False.
    False는 '그 ID 자리에 바뀐 칸·옛 값이 없다'는 뜻이다. 문서의 다른 곳에 있을 수는 있다 (유사 문단이 따로 찾는다).
    team_documents: 마스킹된 팀 HEAD 문서. '팀 내부' 문서는 빼고 넘긴다 (inputs.py 규칙 3).
    """
    fields: dict[str, list[tuple[str, frozenset[str]]]] = {}   # ID → (바뀐 열, 없어진 낱말)
    for row in rows:
        if row.get("노이즈"):
            continue
        texts = [str(row.get(key) or "") for key in ("위치", "항목", "이전 값", "이후 값")]
        item = " ".join(texts[1].split())
        removed = frozenset(_words(texts[2]) - _words(texts[3]))
        for item_id in extract_ids(*texts):
            fields.setdefault(item_id, []).append((item, removed))
    if not fields:
        return {}
    by_team: dict[int, dict[tuple[str, str], bool | None]] = {}
    for team_id, documents in team_documents.items():
        for name, document in documents:
            for ref, row in _units(document):
                text = _row_text(ref.table_columns, row) if row is not None else " ".join(ref.text.split())
                columns = ref.table_columns if row is not None else ()
                words = _words(text)
                for item_id in extract_ids(text) & fields.keys():
                    found = _field_found(fields[item_id], text, columns, words)
                    key = (item_id, name)
                    before = by_team.setdefault(team_id, {}).get(key, False)
                    by_team[team_id][key] = True if True in (before, found) else None if None in (before, found) else False
    return by_team


def _field_found(changes: list[tuple[str, frozenset[str]]], text: str, columns: Sequence[str], words: set[str]) -> bool | None:
    """바뀐 행들 중 하나라도 이 자리(표 행·문단)에 바뀐 열이나 옛 값이 있으면 True.
    없지만 판단할 수 없는 행(열·옛 값 없음)이 하나라도 있으면 None (재현율 쪽으로: False는 확실할 때만)."""
    unknown = False
    for item, removed in changes:
        if not item and not removed:
            unknown = True
            continue
        if item and (any(_same_column(column, item) for column in columns) or item in text):
            return True
        if removed & words:
            return True
    return None if unknown else False


# ───────────── 4-6 알림 이력 ─────────────

ALERT_PER_TEAM = 3   # 팀마다 넣는 이력 수 (최근 것부터)
# '같은 결정' = 바뀌면서 새로 생긴 낱말이 하나라도 겹침. 후속 변경은 문서·ID·문장이 달라도 새 값(70,000원·10개사·웹훅)을 같이 쓴다.
# 26.12.20 확인(LLM 없음, 손으로 단 세부 결정과 비교): B 같은 결정 62짝 모두 묶고 잘못 1짝, A 12짝 중 9짝(놓친 3짝은 테스트 입력처럼
# 규칙에서 유도한 값). 이전 방식(ID·값·단위 목록 숫자)은 B 52짝·잘못 2. ID는 같은 화면이 다른 결정으로 바뀐 것도 묶어서 뺐다.
# ponytail: 흔한 새 낱말('검토'·'추가')이 겹치면 엉뚱하게 묶인다. 운영에서 늘면 문서 빈도가 높은 낱말을 빼는 조건을 더한다
_WORD = re.compile(r"[±]?\d[\d,.]*(?:\s*[~∼]\s*\d[\d,.]*)?[가-힣A-Za-z%]*|[가-힣A-Za-z][가-힣A-Za-z0-9_\-]+")   # 숫자는 붙은 글자째 (단위 목록 없음)
_JOSA = re.compile(r"(으로|에서|까지|부터|에게|이며|이고|하고|은|는|이|가|을|를|의|에|로|와|과|도|만)$")
_WORD_DATE = re.compile(r"\d{4}\s*[-./년]\s*\d{1,2}\s*[-./월]\s*\d{1,2}일?")   # 날짜는 뺀다: 출처 칸의 '(2026-11-03)'이 다른 결정을 묶는다


def _words(text: str) -> set[str]:
    words = set()
    for word in _WORD.findall(_WORD_DATE.sub(" ", text)):
        word = _JOSA.sub("", word.replace(" ", ""))
        if len(word) >= 2:
            words.add(word)
    return words


def new_words(rows: Iterable[Mapping[str, object]]) -> frozenset[str]:
    """바뀌면서 새로 생긴 낱말. 추가된 표 행은 행 이름(위치 끝 마디)도 새 글, 삭제된 행은 옛 글로 본다 ('2,000만원 미만' 행이 생긴 경우)."""
    found: set[str] = set()
    for row in rows:
        if row.get("노이즈"):
            continue
        before, after = str(row.get("이전 값") or "").strip(), str(row.get("이후 값") or "").strip()
        name = str(row.get("위치") or "").split(">")[-1]
        found |= _words(f"{after} {'' if before else name}") - _words(f"{before} {'' if after else name}")
    return frozenset(found)


@dataclass(frozen=True)
class PastChange:
    """이번 요청 전에 확정된 변경 하나와 그때 팀마다 보낸 최종 알림 (사람이 확정한 값)."""

    document: str
    summary: str                       # 바뀐 내용 한 줄 (마스킹된 글)
    words: frozenset[str]              # 바뀌면서 새로 생긴 낱말 (문서·문장이 달라도 같은 결정의 후속 변경을 찾는다)
    days_ago: int
    alerted: Mapping[int, bool]        # 팀 ID → 알림을 받았는지. 그때 판정 대상이 아니었던 팀(소유 팀)은 없다
    owner: int | None = None           # 그 문서의 소유 팀 ID = 그 결정을 자기 문서에 직접 반영한 팀


@dataclass(frozen=True)
class AlertRecord:
    """같은 결정으로 보이는 앞선 변경 하나와 그때 이 팀이 알림을 받았는지 (재료 4-6)."""

    document: str
    change: str
    alerted: bool | None               # None = 이 팀이 그 문서의 소유 팀이라 판정 대상이 아니었다 (직접 바꾼 팀)
    days_ago: int


@dataclass(frozen=True)
class AlertHistory:
    """한 팀의 알림 이력 (재료 4-6). 맨 위 줄이 '알림 X'라도 이 결정에서 받은 적이 있는지 바로 보이게 요약을 먼저 둔다."""

    same_decision: tuple[str, ...]            # 같은 결정으로 묶은 근거: 이번 변경과 겹친 새 낱말
    alerted_before: AlertRecord | None        # 이 결정에서 이 팀이 처음 알림을 받은 변경
    changed_own_document: AlertRecord | None  # 이 팀이 자기 문서에 같은 결정을 직접 반영한 변경 (처음 것)
    recent: tuple[AlertRecord, ...]           # 최근 변경과 그때 알림 여부, 최근 것부터 ALERT_PER_TEAM개 (소유 팀이던 변경 제외)
    # 수정 1: 같은 결정에서 이 팀이 이미 알림받았거나 직접 반영한 앞 변경들의 새 낱말 (= 이 팀이 이미 아는 값).
    # None = 그런 변경이 없다(처음 알리는 결정). 행마다 비교는 inputs가 한다 (조각마다 행 번호가 다시 매겨지므로)
    known_words: frozenset[str] | None = None


def already_alerted_rows(rows: Sequence[Mapping[str, object]], known: frozenset[str]) -> list[int]:
    """이미 아는 값만 옮겨 적은 행 번호 (1부터, 노이즈 행을 뺀 문제지 changes[].no와 같다).
    행의 새 낱말이 하나 이상이고 모두 known 안에 있으면 그 행. 새 낱말이 없는 행(지우기만 함 등)은 넣지 않는다.
    26.12.28 크로스체크: 변경 전체로 비교하면 버전·개정 이력·절 번호 낱말 때문에 C 후속 쌍 1,096개 중 빈 경우가 0개였다."""
    numbered = [row for row in rows if not row.get("노이즈")]
    return [no for no, row in enumerate(numbered, start=1) if (words := new_words([row])) and words <= known]


def past_change(
    document: str, rows: Iterable[Mapping[str, object]], days_ago: int, alerted: Mapping[int, bool],
    owner: int | None = None,
) -> PastChange:
    """확정된 변경의 행 → PastChange. 운영(백엔드가 넘긴 이력)과 실험(앞선 실제 변경의 라벨)이 같은 모양을 만든다."""
    rows = [row for row in rows if not row.get("노이즈")]
    first = rows[0] if rows else {}
    summary = f"{first.get('위치') or ''} {first.get('항목') or ''}: {first.get('이전 값') or ''} → {first.get('이후 값') or ''}"
    if len(rows) > 1:
        summary += f" 외 {len(rows) - 1}건"
    return PastChange(
        document=document,
        summary=" ".join(summary.split())[:200],
        words=new_words(rows),
        days_ago=days_ago,
        alerted=dict(alerted),
        owner=owner,
    )


def alert_history(
    rows: Iterable[Mapping[str, object]], history: Iterable[PastChange],
) -> dict[int, AlertHistory]:
    """팀 ID → 같은 결정으로 보이는 앞선 변경에서 그 팀이 받은 알림과, 그 팀이 직접 바꾼 변경.

    history: 이번 요청 전에 확정된 변경만 넘긴다 (같은 날 것은 못 본 것으로 본다. 테스트계획 5단계 4-6).
    '같은 결정'은 바뀌면서 새로 생긴 낱말이 하나라도 겹치면으로 본다 (new_words).
    운영에는 그룹 ID가 없기 때문이다. 판단 방향(그러니 있음·없음)은 넣지 않는다: 칸의 뜻만 준다.
    """
    now = new_words(rows)
    found: dict[int, dict] = {}
    for past in sorted(history, key=lambda past: past.days_ago):   # 최근 것부터
        shared = past.words & now
        if not shared:
            continue
        teams: dict[int, bool | None] = dict(past.alerted)
        if past.owner is not None:
            teams[past.owner] = None
        for team_id, alerted in teams.items():
            team = found.setdefault(team_id, {"same": set(), "alerted": None, "own": None, "recent": [], "known": None})
            record = AlertRecord(past.document, past.summary, alerted, past.days_ago)
            team["same"] |= shared
            if alerted is not False:   # 알림받았거나 직접 반영한 변경의 새 낱말 = 이 팀이 이미 아는 값
                team["known"] = (team["known"] or set()) | past.words
            if alerted is None:
                team["own"] = record          # 오래된 쪽으로 덮어 처음 것이 남는다
            else:
                if alerted:
                    team["alerted"] = record
                if len(team["recent"]) < ALERT_PER_TEAM:
                    team["recent"].append(record)
    return {
        team_id: AlertHistory(
            same_decision=tuple(value[:60] for value in sorted(team["same"], key=len)[:5]),   # 짧은 낱말부터
            alerted_before=team["alerted"],
            changed_own_document=team["own"],
            recent=tuple(team["recent"]),
            known_words=None if team["known"] is None else frozenset(team["known"]),
        )
        for team_id, team in found.items()
    }
