"""변경 보기의 문서 정보(meta): 표지·개정 이력 변경은 묶음(hunks)이 아니라 meta 목록으로 따로 나온다.
판정·요약에 넘기는 변경 목록(to_rows include_meta=False)에는 계속 빠진다."""

from app.pipeline.diff.diff import diff_documents, to_rows
from app.pipeline.diff.view import change_view
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument

COVER = ("항목", "내용")


def doc(author: str, password: str) -> ParsedDocument:
    rows = (("문서명", "요구사항 정의서"), ("작성자", author))
    blocks = [
        Block(BlockKind.TABLE_ROW, Location(index=i), f"항목: {k}  |  내용: {v}", heading_path=("표지",),
              table_columns=COVER, table_rows=((k, v),))
        for i, (k, v) in enumerate(rows)
    ]
    body = ("1. 개요", "이 문서는 회원 기능 요구사항을 정리한다.", f"BR-01 비밀번호는 {password} 이상이어야 한다.",
            "BR-02 로그인 5회 실패 시 잠근다.")
    blocks += [Block(BlockKind.PARAGRAPH, Location(index=len(rows) + i), text, heading_path=("1. 개요",))
               for i, text in enumerate(body)]
    return ParsedDocument(blocks=tuple(blocks), source_format="pdf")


def view_of(old: ParsedDocument, new: ParsedDocument):
    return change_view(old, new, diff_documents(old, new))


def test_author_change_goes_to_meta_not_hunks():
    view = view_of(doc("홍길동", "8자"), doc("김철수", "8자"))
    assert view.hunks == ()
    assert len(view.meta) == 1
    p = view.meta[0]
    assert p.type == "modified"
    assert "홍길동" in p.before and "김철수" in p.after
    assert view.as_dict()["meta"][0]["id"] == p.id


def test_body_and_meta_changes_are_split():
    old, new = doc("홍길동", "8자"), doc("김철수", "10자")
    view = view_of(old, new)
    changed = [p for h in view.hunks for p in h.paragraphs if p.type != "unchanged"]
    assert [p.after for p in changed] == ["BR-01 비밀번호는 10자 이상이어야 한다."]
    assert len(view.meta) == 1
    # 판정·요약용 변경 목록은 그대로 본문 1건
    assert len(to_rows(diff_documents(old, new), include_meta=False)) == 1


def test_no_meta_change_gives_empty_list():
    view = view_of(doc("홍길동", "8자"), doc("홍길동", "10자"))
    assert view.meta == ()
    assert view.as_dict()["meta"] == []


def test_changed_cover_row_next_to_body_change_is_not_shown_as_context():
    # 본문 첫 문단(표지 바로 뒤)이 바뀌어도 바뀐 표지 칸이 '그대로' 문맥 줄로 끼지 않는다
    def with_heading(author: str, heading: str) -> ParsedDocument:
        blocks = list(doc(author, "8자").blocks)
        blocks[2] = Block(BlockKind.PARAGRAPH, Location(index=2), heading, heading_path=("1. 개요",))
        return ParsedDocument(blocks=tuple(blocks), source_format="pdf")

    view = view_of(with_heading("홍길동", "1. 개요"), with_heading("김철수", "1. 개요 (개정)"))
    shown = [p.after for h in view.hunks for p in h.paragraphs]
    assert not any("작성자" in (text or "") for text in shown)
    assert [p.type for p in view.meta] == ["modified"]
