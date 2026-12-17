"""kordoc 결과의 글자 모양(크기·굵게)으로 번호 없는 소제목을 찾는다 (hwp_parser.kordoc_to_blocks)."""

from app.pipeline.parsing.hwp.hwp_parser import kordoc_to_blocks


def _para(text, size, bold=False, spans=None):
    block = {"type": "paragraph", "text": text, "style": {"fontSize": size, **({"bold": True} if bold else {})}}
    if spans is not None:
        block["spans"] = spans
    return block


def test_bold_short_paragraph_becomes_heading_under_numbered_heading():
    blocks = kordoc_to_blocks([
        _para("5. 인터페이스 상세", 13, bold=True),
        _para("IF-025 ERP 자재 마스터 수신", 11, bold=True),
        _para("요청 항목", 10),
        _para("본 인터페이스는 매일 새벽 자재 마스터를 받는다.", 10),
        _para("본문 크기를 정하는 두 번째 평문", 10),
    ])
    kinds = {b["text"]: (b["type"], b.get("heading_path")) for b in blocks}
    assert kinds["IF-025 ERP 자재 마스터 수신"][0] == "heading"
    assert kinds["IF-025 ERP 자재 마스터 수신"][1] == ["5. 인터페이스 상세"]
    assert kinds["요청 항목"] == ("paragraph", ["5. 인터페이스 상세", "IF-025 ERP 자재 마스터 수신"])


def test_partly_bold_smaller_or_sentence_paragraphs_stay_paragraphs():
    blocks = kordoc_to_blocks([
        _para("본문입니다", 10),
        _para("배송비 무료 안내", 10, bold=True,
              spans=[{"text": "배송비 ", "bold": False}, {"text": "무료 안내", "bold": True}]),
        _para("작은 굵은 글씨", 9, bold=True),
        _para("반드시 승인을 받아야 한다.", 10, bold=True),
        _para("크기 정보 없는 문단", None),
    ])
    assert all(b["type"] == "paragraph" for b in blocks)
    assert not any(k.startswith("_") for b in blocks for k in b)  # 임시 키는 남기지 않는다
