"""엑셀 숨긴 행 (26.11 파이프라인 팀 합의: 숨김 열·행은 diff 아님, diff 경계 X-02·X-03).
숨긴 행은 검색·화면에는 넣지 않고, 비교할 때만 기억해서 '숨김 처리'가 삭제로 나오지 않게 한다."""

from openpyxl import Workbook

from app.pipeline.analyze import dump_document, load_document
from app.pipeline.diff.diff import ChangeType, diff_documents
from app.pipeline.parsing.structured.xlsx_parser import XlsxParser

HEADER = ("요구사항 ID", "요구사항명", "상세 설명")
ROWS = [
    ("SFR-001", "회원 가입", "이메일 인증 후 가입을 완료한다."),
    ("SFR-002", "로그인", "아이디와 비밀번호로 로그인한다."),
    ("SFR-003", "상품 검색", "상품명 키워드로 검색한다."),
]


def workbook(path, rows=ROWS, hidden=()):
    book = Workbook()
    sheet = book.active
    sheet.title = "2. 기능 요구사항"
    sheet.append(HEADER)
    for row in rows:
        sheet.append(row)
    for number in hidden:              # 시트 행 번호 (머리글이 1행)
        sheet.row_dimensions[number].hidden = True
    book.save(path)
    return str(path)


def parse(path):
    return XlsxParser().parse(path)


def texts(blocks):
    return " / ".join(b.text for b in blocks)


def test_hidden_row_is_kept_only_for_comparison(tmp_path):
    doc = parse(workbook(tmp_path / "a.xlsx", hidden=(3,)))
    assert "SFR-002" not in texts(doc.blocks)
    assert "SFR-002" in texts(doc.hidden_blocks)
    assert "SFR-001" not in texts(doc.hidden_blocks)


def test_no_hidden_rows_means_no_hidden_blocks(tmp_path):
    assert parse(workbook(tmp_path / "a.xlsx")).hidden_blocks == ()


def test_hiding_a_row_is_not_a_change(tmp_path):
    old = parse(workbook(tmp_path / "old.xlsx"))
    new = parse(workbook(tmp_path / "new.xlsx", hidden=(3,)))
    assert diff_documents(old, new).changes == ()
    assert diff_documents(new, old).changes == ()      # 다시 보이게 해도 변경 아님


def test_adding_a_hidden_row_is_not_a_change(tmp_path):
    old = parse(workbook(tmp_path / "old.xlsx"))
    extra = ("SFR-004", "초안", "검토 중인 요구사항")
    new = parse(workbook(tmp_path / "new.xlsx", rows=[*ROWS, extra], hidden=(5,)))
    assert diff_documents(old, new).changes == ()


def test_really_deleting_a_row_is_still_a_deletion(tmp_path):
    old = parse(workbook(tmp_path / "old.xlsx", hidden=(4,)))
    new = parse(workbook(tmp_path / "new.xlsx", rows=ROWS[1:], hidden=(3,)))
    changes = diff_documents(old, new).changes
    assert [c.type for c in changes] == [ChangeType.DELETED]
    assert "SFR-001" in changes[0].old.text


def test_hidden_blocks_survive_the_parse_cache(tmp_path):
    doc = parse(workbook(tmp_path / "a.xlsx", hidden=(3,)))
    assert load_document(dump_document(doc)).hidden_blocks == doc.hidden_blocks
