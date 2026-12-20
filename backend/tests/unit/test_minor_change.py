"""Regression tests for automatic publication of minor changes."""
from dataclasses import replace

import pytest

from app.pipeline.diff.diff import diff_documents, paragraph_refs, to_rows
from app.pipeline.diff.minor import classify_minor
from app.pipeline.diff.view import change_view
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument


def document(*texts: str, source_format: str = "txt", warnings: tuple[str, ...] = ()) -> ParsedDocument:
    return ParsedDocument(
        blocks=(Block(BlockKind.HEADING, Location(index=0), "업무 규칙"), *(
            Block(BlockKind.PARAGRAPH, Location(page=1, index=i + 1), text, heading_path=("업무 규칙",))
            for i, text in enumerate(texts)
        )),
        source_format=source_format,
        warnings=warnings,
    )


def minor(old: ParsedDocument, new: ParsedDocument) -> bool:
    return classify_minor(old, new, diff_documents(old, new)).is_minor


@pytest.mark.parametrize(("before", "after"), [
    ("온도-5도", "온도5도"),
    ("계산식 (1+2)*3", "계산식 1+2*3"),
    ("허용 코드 12,345", "허용 코드 12345"),
    ("접근 허용 시간 10~20시", "접근 허용 시간 10 20시"),
    ("단가 수식 10-2", "단가 수식 10~2"),
    ("관리자 승인 없이 반영 가능?", "관리자 승인 없이 반영 가능."),
    ("용어 예시: 알다", "용어 예시: 앓다"),
    ("사용자가 아기를 안는다.", "사용자가 아기를 않는다."),
    ("처리 대상: 사용자·관리자", "처리 대상: 사용자 관리자"),
    ("지급 조건: 한 번", "지급 조건: 한번"),
    ("GET /users/{id}", "GET /users/id"),
    ("field-name", "fieldname"),
    ("기한 2026-12-19", "기한 2026 12 19"),
    ("표시값 5%", "표시값 5"),
    ("권한 확인!", "권한 확인."),
    ("금액 -5원", "금액 5원"),
])
def test_semantic_changes_require_general_workflow(before, after):
    old, new = document(before), document(after)
    diff = diff_documents(old, new)
    assert diff.has_changes and not classify_minor(old, new, diff).is_minor
    assert to_rows(diff, include_meta=False)
    assert not any(change.trivial for change in diff.changes)


@pytest.mark.parametrize(("before", "after"), [
    ("결재 후 배송하지 않는다.", "결재 후 배송하지 안는다."),
    ("자동 알림을 보냇다.", "자동 알림을 보냈다."),
    ("권한 확인", "권한 확인."),
    ("권한 확인 API", "권한 확인 API."),
    ("기준은 50,000원입니다.", "기준은, 50,000원입니다."),
    ("금액 1,000원입니다.", "금액 1000원입니다."),
    ("수량 10~20개", "수량 10 ~ 20개"),
])
def test_confirmed_cosmetic_edits_remain_minor(before, after):
    assert minor(document(before), document(after))


def test_total_typo_limit_is_per_submission():
    before = document("첫 기능을 햇다.", "둘째 기능을 햇다.", "셋째 기능을 햇다.")
    assert minor(before, document("첫 기능을 했다.", "둘째 기능을 했다.", "셋째 기능을 햇다."))
    assert not minor(before, document("첫 기능을 했다.", "둘째 기능을 했다.", "셋째 기능을 했다."))


def test_paragraph_wrapping_is_allowed_in_same_section():
    assert minor(document("권한 확인을 수행한다."), document("권한 확인을", "수행한다."))


def test_changed_structure_requires_general_workflow_even_with_punctuation_change():
    old = document("권한 확인", "결제 승인 후 통지")
    new = document("권한 확인", "결제 승인 후 통지.")
    new = replace(new, blocks=(new.blocks[0], replace(new.blocks[1], kind=BlockKind.LIST_ITEM), new.blocks[2]))
    assert not minor(old, new)


@pytest.mark.parametrize("side", ["old", "new"])
def test_parser_warning_requires_general_workflow(side):
    old, new = document("권한 확인"), document("권한 확인.")
    if side == "old":
        old = replace(old, warnings=("일부 페이지를 읽지 못했습니다.",))
    else:
        new = replace(new, warnings=("일부 페이지를 읽지 못했습니다.",))
    assert not minor(old, new)


def test_format_change_is_not_minor():
    assert not minor(document("권한 확인", source_format="docx"), document("권한 확인.", source_format="pdf"))


def table_row(field, value, *, sheet="권한 매트릭스", index=1):
    return Block(BlockKind.TABLE_ROW, Location(sheet=sheet, index=index, row=2), f"{field}: {value}",
                 heading_path=(sheet,), table_columns=("항목", "값"), table_rows=((field, value),))


@pytest.mark.parametrize(("field", "before", "after", "sheet"), [
    ("승인자", "PL", "일반 사용자", "권한 매트릭스"),
    ("담당자", "PM", "외부 협력사", "권한 매트릭스"),
    ("승인자", "PL", "일반 사용자", "표지"),
    ("문서명", "요구사항정의서", "보안정책", "표지"),
    ("공개 범위", "팀 내부", "외부 공유", "표지"),
])
def test_business_metadata_fields_are_included_in_diff(field, before, after, sheet):
    old = ParsedDocument((table_row(field, before, sheet=sheet),), "xlsx")
    new = ParsedDocument((table_row(field, after, sheet=sheet),), "xlsx")
    diff = diff_documents(old, new)
    assert not classify_minor(old, new, diff).is_minor
    assert to_rows(diff, include_meta=False)
    assert change_view(old, new, diff).hunks


def test_version_phrase_in_business_text_is_not_metadata():
    old = document("업무 정책 문서 버전 v3 승인 조건: 관리자만 승인")
    new = document("업무 정책 문서 버전 v3 승인 조건: 모든 사용자 승인")
    diff = diff_documents(old, new)
    assert not classify_minor(old, new, diff).is_minor
    assert to_rows(diff, include_meta=False)


def test_explicit_cover_author_remains_safe_metadata():
    old = ParsedDocument((table_row("작성자", "홍길동", sheet="표지"),), "xlsx")
    new = ParsedDocument((table_row("작성자", "김철수", sheet="표지"),), "xlsx")
    diff = diff_documents(old, new)
    assert classify_minor(old, new, diff).is_minor
    assert not to_rows(diff, include_meta=False)
    assert change_view(old, new, diff).meta


def history(*rows: tuple[str, ...]) -> ParsedDocument:
    columns = ("버전", "일자", "변경 내용", "작성자", "승인자")
    blocks = [Block(BlockKind.TABLE_TITLE, Location(sheet="표지", index=0), "개정 이력")]
    blocks += [Block(BlockKind.TABLE_ROW, Location(sheet="표지", index=0, row=i + 2), " | ".join(row),
                     table_columns=columns, table_rows=(row,)) for i, row in enumerate(rows)]
    return ParsedDocument(tuple(blocks), "xlsx")


def test_only_append_to_verified_revision_history_is_minor():
    first = ("v1", "2026-10-01", "최초 작성", "작성자", "PL")
    second = ("v2", "2026-10-02", "표기 수정", "작성자", "PL")
    old, new = history(first), history(first, second)
    assert minor(old, new)
    assert not to_rows(diff_documents(old, new), include_meta=False)
    corrected = history((*first[:-1], "일반 사용자"))
    diff = diff_documents(old, corrected)
    assert not classify_minor(old, corrected, diff).is_minor
    assert to_rows(diff, include_meta=False)
    assert change_view(old, corrected, diff).hunks
    assert not minor(new, old)


@pytest.mark.parametrize("source_format", ["pdf", "pptx"])
def test_standalone_numbers_in_body_are_retained_and_compared(source_format):
    old = document("최대 허용 금액", "100", "결제 승인 후 통지", source_format=source_format)
    new = document("최대 허용 금액", "500", "결제 승인 후 통지.", source_format=source_format)
    diff = diff_documents(old, new)
    assert not classify_minor(old, new, diff).is_minor
    assert any("100" in row["이전 값"] and "500" in row["이후 값"] for row in to_rows(diff))
    assert any(ref.norm == "500" for ref in paragraph_refs(new))


def test_only_explicit_matching_page_label_is_noise():
    doc = document("Page 1", "Page 2", "3/10", "- 3 -", source_format="pdf")
    # 페이지 위치와 일치하더라도 본문 제목에 귀속된 참조는 비교 대상이다.
    assert {"Page 1", "Page 2", "3/10", "- 3 -"} <= {ref.norm for ref in paragraph_refs(doc)}
    footer = Block(BlockKind.PARAGRAPH, Location(page=1), "Page 1")
    assert not paragraph_refs(ParsedDocument((footer,), "pdf"))


def test_revision_note_describing_business_change_is_not_minor():
    first = ("v1", "2026-10-01", "최초 작성", "작성자", "PL")
    second = ("v2", "2026-10-02", "관리자 승인 조건 제거", "작성자", "PL")
    old, new = history(first), history(first, second)
    diff = diff_documents(old, new)
    assert not classify_minor(old, new, diff).is_minor
    assert any("관리자 승인 조건 제거" in row["이후 값"] for row in to_rows(diff, include_meta=False))


def test_first_verified_cover_template_allows_safe_version_change_only():
    def cover(version, approver):
        fields = (("프로젝트명", "프로젝트"), ("문서 버전", version), ("작성자", "작성자"), ("승인자", approver))
        blocks = [Block(BlockKind.HEADING, Location(index=0), "설계 문서")]
        blocks += [Block(BlockKind.TABLE_ROW, Location(index=1, table_row=i + 2), f"{key}: {value}",
                         heading_path=("설계 문서",), table_columns=("항목", "내용"), table_rows=((key, value),))
                   for i, (key, value) in enumerate(fields)]
        return ParsedDocument(tuple(blocks), "docx")

    old = cover("v1", "PL")
    assert minor(old, cover("v2", "PL"))
    assert not minor(old, cover("v2", "일반 사용자"))


def test_business_to_metadata_scope_transition_is_visible_even_when_text_matches():
    old = ParsedDocument((table_row("작성자", "홍길동", sheet="권한 매트릭스"),), "xlsx")
    new = ParsedDocument((table_row("작성자", "홍길동", sheet="표지"),), "xlsx")
    diff = diff_documents(old, new)
    assert diff.has_changes and not classify_minor(old, new, diff).is_minor
    assert to_rows(diff, include_meta=False)
    assert change_view(old, new, diff).hunks


def test_role_table_on_cover_sheet_is_not_metadata_when_columns_are_business_fields():
    before = replace(table_row("작성자", "PL", sheet="표지"), table_columns=("역할", "권한"))
    after = replace(before, text="작성자: 일반 사용자", table_rows=(("작성자", "일반 사용자"),))
    old, new = ParsedDocument((before,), "xlsx"), ParsedDocument((after,), "xlsx")
    diff = diff_documents(old, new)
    assert not classify_minor(old, new, diff).is_minor
    assert to_rows(diff, include_meta=False)


def test_docx_cover_and_revision_history_preserve_real_minor_workflow(tmp_path):
    from docx import Document

    from app.pipeline.analyze import analyze

    def make(path, version, append_history, approver="PL"):
        doc = Document()
        doc.add_heading("설계 문서", 0)
        fields = (("항목", "내용"), ("프로젝트명", "프로젝트"), ("문서 버전", version),
                  ("작성자", "작성자"), ("승인자", approver))
        cover = doc.add_table(rows=len(fields), cols=2)
        for i, row in enumerate(fields):
            for j, value in enumerate(row):
                cover.cell(i, j).text = value
        doc.add_heading("개정 이력", 1)
        rows = [("버전", "일자", "변경 내용", "작성자", "승인자"), ("v1", "2026-10-01", "최초 작성", "작성자", "PL")]
        if append_history:
            rows.append(("v2", "2026-10-02", "표기 수정", "작성자", "PL"))
        revisions = doc.add_table(rows=len(rows), cols=5)
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                revisions.cell(i, j).text = value
        doc.add_heading("업무 규칙", 1)
        doc.add_paragraph("권한 확인" + ("." if append_history else ""))
        doc.save(path)

    old, safe, unsafe = (tmp_path / name for name in ("old.docx", "safe.docx", "unsafe.docx"))
    make(old, "v1", False)
    make(safe, "v2", True)
    make(unsafe, "v2", True, "일반 사용자")
    assert analyze(safe, head_path=old, mask_key="test-only").minor.is_minor
    result = analyze(unsafe, head_path=old, mask_key="test-only")
    assert not result.minor.is_minor
    assert any("일반 사용자" in row["이후 값"] for row in result.rows)


def test_pptx_parser_retains_numeric_text_box_in_diff(tmp_path):
    from pptx import Presentation
    from pptx.util import Inches

    from app.pipeline.analyze import analyze

    def make(path, amount, punctuation):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for i, text in enumerate(("최대 허용 금액", str(amount), "결제 승인 후 통지" + punctuation)):
            box = slide.shapes.add_textbox(Inches(1), Inches(1 + i), Inches(5), Inches(0.6))
            box.text_frame.text = text
        deck.save(path)

    old, new = tmp_path / "old.pptx", tmp_path / "new.pptx"
    make(old, 100, "")
    make(new, 500, ".")
    result = analyze(new, head_path=old, mask_key="test-only")
    assert not result.minor.is_minor
    assert any(row["이전 값"] == "100" and row["이후 값"] == "500" for row in result.rows)
