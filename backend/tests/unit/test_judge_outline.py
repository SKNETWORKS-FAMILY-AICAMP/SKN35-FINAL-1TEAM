"""팀 문서 구조(outline) 테스트 — app/intelligence/judge/outline.py"""

from app.intelligence.judge.outline import OUTLINE_CHARS, outline
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument


def heading(text: str, *parents: str) -> Block:
    return Block(BlockKind.HEADING, Location(index=0), text, heading_path=(*parents, text))


def table_row(sheet: str, *columns: str) -> Block:
    return Block(BlockKind.TABLE_ROW, Location(sheet=sheet, row=1), "행", table_columns=columns)


def test_deepest_headings_go_under_their_parent():
    doc = ParsedDocument((
        heading("가나유통 온라인몰\n인터페이스정의서"),
        heading("1. 개요", "표지"),
        Block(BlockKind.PARAGRAPH, Location(index=1), "본문은 넣지 않는다"),
        heading("3. 인터페이스 상세", "표지"),
        heading("IF-008  주문 생성", "표지", "3. 인터페이스 상세"),
        heading("IF-008 주문 생성", "표지", "3. 인터페이스 상세"),  # 공백만 다른 같은 제목
        heading("IF-009 결제 승인", "표지", "3. 인터페이스 상세"),
    ), "docx")
    assert outline(doc) == (
        "가나유통 온라인몰 인터페이스정의서, 1. 개요, 3. 인터페이스 상세(IF-008 주문 생성, IF-009 결제 승인)"
    )


def test_single_level_headings_are_all_kept_even_when_long():
    titles = [f"SCR-{i:03} 화면 이름" for i in range(40)]  # 한 단계뿐 → 모두 상위 → 상한을 넘어도 자르지 않는다
    text = outline(ParsedDocument(tuple(map(heading, titles)), "pptx"))
    assert text == ", ".join(titles)
    assert len(text) > OUTLINE_CHARS


def test_chapters_under_a_lone_title_stay_on_top():
    doc = ParsedDocument((
        heading("테스트계획서"),
        heading("1. 목적과 범위", "테스트계획서"),
        heading("2. 테스트 단계", "테스트계획서"),
    ), "docx")
    assert outline(doc) == "테스트계획서, 1. 목적과 범위, 2. 테스트 단계"


def test_long_documents_show_fewer_children_with_count():
    leaves = [f"IF-{i:03} 인터페이스 이름" for i in range(40)]
    doc = ParsedDocument((
        heading("1. 개요", "제목"),
        heading("3. 인터페이스 상세", "제목"),
        *(heading(leaf, "제목", "3. 인터페이스 상세") for leaf in leaves),
        heading("4. 비고", "제목"),
    ), "docx")
    text = outline(doc)
    assert len(text) <= OUTLINE_CHARS
    assert text.startswith("1. 개요, 3. 인터페이스 상세(IF-000 인터페이스 이름, ")
    assert text.endswith("개), 4. 비고")  # 뒤쪽 상위 제목도 남는다
    shown = text.count("IF-")
    assert f"외 {len(leaves) - shown}개" in text


def test_xlsx_lists_sheets_with_column_names():
    doc = ParsedDocument((
        heading("엑셀은 제목을 쓰지 않는다"),
        table_row("표지", "열 1", "열 2"),                # 파서가 붙인 이름 → 시트 이름만
        table_row("2. 기능 요구사항", "요구사항 ID", "요구사항명"),
        table_row("2. 기능 요구사항", "요구사항 ID", "요구사항명"),  # 같은 표의 다음 행
        table_row("2. 기능 요구사항", "No", "이슈"),       # 같은 시트의 다른 표
    ), "xlsx")
    assert outline(doc) == "표지, 2. 기능 요구사항(요구사항 ID, 요구사항명, No, 이슈)"


def test_xlsx_drops_columns_before_sheets():
    columns = [f"열이름{i:02}" for i in range(20)]
    doc = ParsedDocument(tuple(table_row(f"{i}. 시트", *columns) for i in range(1, 6)), "xlsx")
    text = outline(doc)
    assert len(text) <= OUTLINE_CHARS
    assert all(f"{i}. 시트(열이름00" in text for i in range(1, 6))  # 시트 5개 모두 남고 앞쪽 열부터 보인다
    assert "외 " in text  # 열 이름이 줄었다는 표시


def test_document_without_structure_is_empty():
    assert outline(ParsedDocument((), "docx")) == ""
    assert outline(ParsedDocument((), "xlsx")) == ""
