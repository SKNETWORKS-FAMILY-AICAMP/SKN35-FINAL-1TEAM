"""팀 소유 문서의 구조(outline) — 판정 입력 재료 3 (TeamDocument.outline)

판정기는 팀 문서 원문 대신 "이 문서에 어떤 장·시트가 있는지"만 본다. LLM 요약은 쓰지 않는다.
실험(tools/eval_judge.py)과 운영(worker/tasks/impact.py)이 이 함수 하나를 같이 써야
테스트에서 본 outline과 서비스의 outline이 같아진다.

모양: "상위 항목(하위 항목, …)"을 문서 순서대로 쉼표로 잇는다.
    xlsx          상위 = 시트 이름, 하위 = 그 시트의 열 이름
                  예: "2. 기능 요구사항(요구사항 ID, 대분류, 요구사항명, 외 5개)"
    그 밖의 형식   상위 = 가장 깊은 단계가 아닌 제목, 하위 = 가장 깊은 단계의 제목
    (docx·pptx·    예: "1. 개요, 3. 인터페이스 상세(IF-001 회원가입, IF-002 로그인, …)"
     hwpx·pdf·md)  제목이 한 단계뿐인 문서(pptx 슬라이드 제목 등)와, 위 단계가 문서 제목 하나뿐인 문서는 모두 상위다.

길이를 맞추는 규칙 — 뒤쪽을 잘라 버리지 않는다
    상위 항목은 항상 모두 넣는다. 길이를 넘으면 상위마다 보여 줄 하위 항목 수를 똑같이 하나씩 줄이고,
    못 보여 준 하위 항목은 "외 N개"로 적어 판정기가 빠진 게 있다는 걸 알게 한다.
    상위 항목만으로도 상한을 넘는 큰 문서는 그대로 길게 둔다. 잘라서 조용히 놓치는 것보다
    문제지가 커지는 편이 안전하다 (커진 문제지는 입력 상한·분할 규칙이 맡는다, 테스트계획 2장).

길이 상한 OUTLINE_CHARS = 370자 (근거, 26.12.11 측정)
    조각 상한 12k 토큰(테스트계획 2장) 안에 팀 정보가 조각마다 반복해 들어가므로, outline 전체를 그 1/4(3k 토큰)로 묶는다.
    팀 문서는 한 문제지에 최대 13개(프로젝트 HEAD 14개 - 바뀐 문서) → 문서당 약 230토큰.
    outline 글은 1자 ≈ 0.62토큰(o200k_base로 잰 값) → 230 / 0.62 ≈ 370자.

xlsx를 따로 보는 이유: 엑셀 파서는 시트를 표로만 읽어 제목 블록이 거의 없다 (HEAD 28개 점검, 26.12.06).
마스킹된 문서(prepare()의 결과)를 넣는다. 이 함수는 마스킹하지 않는다.
"""

from __future__ import annotations

import re

from app.pipeline.models import Block, BlockKind, ParsedDocument

OUTLINE_CHARS = 370

# 열 이름이 없는 표에 파서가 붙인 이름 (xlsx_parser prefix="열 "). 구조 정보가 없으므로 뺀다
_PLACEHOLDER_COLUMN = re.compile(r"열 \d+")
_SEPARATOR = ", "

Section = tuple[str, list[str]]  # (상위 항목, 하위 항목들)


def outline(doc: ParsedDocument) -> str:
    """문서 구조를 한 줄 글로. 상위 항목은 모두 넣고, 하위 항목은 OUTLINE_CHARS 안에 들어가는 만큼."""
    sections = _sheet_sections(doc) if doc.source_format == "xlsx" else _heading_sections(doc)
    return _fit(sections)


def _sheet_sections(doc: ParsedDocument) -> list[Section]:
    """시트 이름 → 열 이름 (시트 순서대로). 한 시트에 표가 여럿이면 열 이름을 순서대로 모은다."""
    columns: dict[str, list[str]] = {}
    for block in doc.blocks:
        sheet = block.location.sheet
        if not sheet:
            continue
        names = columns.setdefault(sheet, [])
        for column in map(_one_line, block.table_columns):
            if column and not _PLACEHOLDER_COLUMN.fullmatch(column) and column not in names:
                names.append(column)
    return list(columns.items())


def _heading_sections(doc: ParsedDocument) -> list[Section]:
    """가장 깊은 단계의 제목을 바로 앞 상위 제목 아래로 모은다. 같은 제목은 한 번만."""
    headings = [block for block in doc.blocks if block.kind == BlockKind.HEADING and _one_line(block.text)]
    deepest = max(map(_depth, headings), default=0)
    # 위 단계 제목이 문서 제목 하나뿐이면(예: 제목 > 1. 개요, 2. 범위) 장 제목이 하위로 밀리지 않게 한 단계로 본다
    single_level = sum(_depth(h) < deepest for h in headings) <= 1

    sections: dict[str, list[str]] = {}  # 상위 제목 → 하위 제목 (dict라 문서 순서가 유지된다)
    current: list[str] | None = None     # 지금 하위 제목을 받을 상위 제목의 목록
    for block in headings:
        title = _one_line(block.text)
        is_leaf = not single_level and _depth(block) == deepest
        if is_leaf and current is not None:
            if title not in current:
                current.append(title)
        else:  # 상위 제목 (같은 제목이 다시 나오면 그 자리로 돌아간다). 상위 없이 나온 하위 제목도 여기로
            current = sections.setdefault(title, [])
    return list(sections.items())


def _fit(sections: list[Section]) -> str:
    """상위마다 하위 항목을 최대 limit개만 보여 준다. limit를 하나씩 줄여 상한에 맞춘다."""
    widest = max((len(children) for _, children in sections), default=0)
    for limit in range(widest, -1, -1):
        text = _SEPARATOR.join(_section_text(name, children, limit) for name, children in sections)
        if len(text) <= OUTLINE_CHARS:
            return text
    return text  # 상위 항목만으로도 상한을 넘는다 → 자르지 않는다 (모듈 설명 참고)


def _section_text(name: str, children: list[str], limit: int) -> str:
    """예: "3. 인터페이스 상세(IF-001 회원가입, IF-002 로그인, 외 8개)"."""
    if not children:
        return name
    shown = children[:limit]
    if len(children) > limit:
        shown.append(f"외 {len(children) - limit}개")
    return f"{name}({_SEPARATOR.join(shown)})"


def _depth(block: Block) -> int:
    """제목 단계 (1부터). 파서가 제목 경로를 주지 않으면 1단계로 본다."""
    return len(block.heading_path) or 1


def _one_line(text: str) -> str:
    """줄바꿈·겹친 공백을 한 칸으로 (예: "SCR-001  로그인" → "SCR-001 로그인")."""
    return " ".join(text.split())
