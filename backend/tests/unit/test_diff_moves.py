"""표 행 이동 판정 (diff 경계 X-13: 두 단계의 내용만 맞바꾸고 번호는 그대로 둔 흐름 변경).
예전에는 한 행만 '이동', 다른 행은 '수정'으로 나와 번호만 바뀐 칸까지 'A → A' 줄로 쏟아졌다."""

from app.pipeline.diff.diff import ChangeType, diff_documents, to_rows
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument

COLUMNS = ("No", "단계", "수행자", "시스템")


def doc(*rows: tuple[str, ...], intro: str = "출고·배송 흐름") -> ParsedDocument:
    blocks = [Block(BlockKind.PARAGRAPH, Location(index=0), intro, heading_path=("P-05",))]
    for n, row in enumerate(rows, start=1):
        text = "  |  ".join(f"{c}: {v}" for c, v in zip(COLUMNS, row))
        blocks.append(Block(BlockKind.TABLE_ROW, Location(index=n), text, heading_path=("P-05",),
                            table_columns=COLUMNS, table_rows=(row,)))
    blocks.append(Block(BlockKind.PARAGRAPH, Location(index=len(rows) + 1), "끝 문단", heading_path=("P-05",)))
    return ParsedDocument(blocks=tuple(blocks), source_format="docx")


PREPARE = ("주문 상품준비중 변경", "관리자", "웹(SCR-014)")
SHIP = ("WMS 출고 지시", "시스템", "VSM → EAI → WMS")
DELIVER = ("배송 완료 처리", "시스템", "WMS → EAI → VSM")


def test_swapping_two_steps_but_keeping_numbers_is_two_moves():
    old = doc(("1", *PREPARE), ("2", *SHIP), ("3", *DELIVER))
    new = doc(("1", *SHIP), ("2", *PREPARE), ("3", *DELIVER))
    result = diff_documents(old, new)
    assert [c.type for c in result.changes] == [ChangeType.MOVED, ChangeType.MOVED]
    rows = to_rows(result)
    assert all(row["이전 값"] != row["이후 값"] for row in rows)
    assert not any(row["유형"] == "수정" for row in rows)


def test_editing_a_row_in_place_is_still_a_modification():
    old = doc(("1", *PREPARE), ("2", *SHIP), ("3", *DELIVER))
    new = doc(("1", *PREPARE), ("2", "WMS 출고 지시", "시스템", "VSM → WMS"), ("3", *DELIVER))
    result = diff_documents(old, new)
    assert [c.type for c in result.changes] == [ChangeType.MODIFIED]


def test_row_modified_next_to_a_far_move_is_not_called_a_move():
    # 맨 끝 행을 맨 앞으로 옮기고(내용도 조금 고침) 가운데 행은 제자리에서 고친 경우: 가운데는 수정이다
    far = ("1", "반품 접수", "고객", "VSM")
    old = doc(("1", *PREPARE), ("2", *SHIP), ("3", *DELIVER), far)
    new = doc(("1", "반품 접수", "고객", "VSM 앱"), ("1", *PREPARE), ("2", "WMS 출고 지시", "시스템", "VSM → WMS"),
              ("3", *DELIVER))
    kinds = {c.new.text.split("단계: ")[1].split("  |")[0]: c.type for c in diff_documents(old, new).changes}
    assert kinds["WMS 출고 지시"] == ChangeType.MODIFIED
    assert kinds["반품 접수"] == ChangeType.MOVED
