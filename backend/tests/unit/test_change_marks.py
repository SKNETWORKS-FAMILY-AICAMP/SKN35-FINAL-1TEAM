"""취소선·빨간 글씨 변경 표시 (26.11 파이프라인 팀 합의: 둘 다 변경, diff 경계 X-06·X-07·X-08).
- 유형 이름은 정답 시트와 같게: '삭제 표시(취소선)', '변경 표시(빨간 글씨)'
- 취소선만 그은 제출이 '문장 부호만 바뀜'으로 보여 경미한 변경(승인 없이 반영)이 되던 문제"""

from app.pipeline.diff.diff import RED_KIND, STRIKE_KIND, diff_documents, to_rows
from app.pipeline.diff.minor import classify_minor
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument
from app.pipeline.normalizing.normalize import expression_key

RULE = "같은 이메일 계정이 여럿이면 최근 로그인 계정만 이행한다."


def doc(text: str) -> ParsedDocument:
    blocks = (
        Block(BlockKind.HEADING, Location(index=0), "업무 규칙"),
        Block(BlockKind.PARAGRAPH, Location(index=1), text, heading_path=("업무 규칙",)),
        Block(BlockKind.PARAGRAPH, Location(index=2), "다른 규칙은 그대로다.", heading_path=("업무 규칙",)),
    )
    return ParsedDocument(blocks=blocks, source_format="docx")


def kinds(old: str, new: str) -> list[str]:
    return [row["유형"] for row in to_rows(diff_documents(doc(old), doc(new)))]


def test_strikethrough_only_is_named_like_the_answer_sheet():
    assert kinds(RULE, f"~~{RULE}~~") == [STRIKE_KIND]


def test_red_text_only_is_named_like_the_answer_sheet():
    assert kinds(RULE, f"<red>{RULE}</red>") == [RED_KIND]


def test_marking_and_rewording_together_is_a_plain_modification():
    assert kinds(RULE, f"~~{RULE.replace('최근', '가장 최근')}~~") == ["수정"]


def test_removing_a_strikethrough_is_not_called_a_deletion_mark():
    assert STRIKE_KIND not in kinds(f"~~{RULE}~~", RULE)


def test_strikethrough_is_not_a_punctuation_only_change():
    assert expression_key(RULE) != expression_key(f"~~{RULE}~~")
    assert expression_key("10~20일") == expression_key("10 ~ 20일")    # 범위 물결표는 그대로 문장 부호


def test_strikethrough_only_submission_is_not_minor():
    old, new = doc(RULE), doc(f"~~{RULE}~~")
    assert not classify_minor(old, new, diff_documents(old, new)).is_minor


def test_technical_identifiers_require_approval():
    for before, after in (
        ("GET /users/{id}", "GET /users/id"),
        ("field-name", "fieldname"),
        ("user Id", "userId"),
        ("api.example.com", "api-example.com"),
    ):
        old, new = doc(before), doc(after)
        assert not classify_minor(old, new, diff_documents(old, new)).is_minor
