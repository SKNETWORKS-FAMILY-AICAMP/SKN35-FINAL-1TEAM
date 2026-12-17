"""쪽 나눔·줄바꿈 위치만 달라진 PDF를 같게 읽는다 (아키텍처설계서 v1→v2: 개정 이력 한 줄로 쪽 나눔이 밀려
같은 문장이 둘로 나뉘거나 제목이 두 줄로 읽혀 가짜 삭제·수정이 생겼다)."""

from app.pipeline.parsing.structured.pdf_parser import (
    _continues_paragraph,
    _continues_title,
)

HEIGHTS = {1: 842.0, 2: 842.0}
RIGHT = {1: 556.0, 2: 556.0}


def joins(previous_text, previous, current, *, last_right=556.0, line=9.0, right=RIGHT):
    return _continues_paragraph(
        previous_text, previous, current, line=line, last_line_right=last_right,
        text_right=right, page_heights=HEIGHTS,
    )


def test_sentence_cut_at_page_bottom_continues_on_next_page_top():
    assert joins("… 외부 SaaS 2개(전자계약·메일·SMS)다. ERP 연계는", (1, (48, 765, 556, 774)), (2, (53, 51, 352, 61)))


def test_wrapped_line_read_as_list_item_continues_on_same_page():
    assert joins("… BUYER_LEAD(구매팀장)·QC(품질검사원)", (2, (48, 509, 542, 519)), (2, (48, 523, 547, 547)),
                 last_right=542)


def test_finished_sentence_is_not_joined():
    assert not joins("모두 EAI 어댑터를 거치며 API 서버가 ERP에 직접 접속하지 않는다.", (1, (48, 765, 556, 774)),
                     (2, (48, 51, 352, 61)))
    assert not joins("역할별 기능 허용은 권한 매트릭스를 따른다", (2, (48, 509, 542, 519)), (2, (48, 523, 547, 547)))


def test_short_last_line_is_a_real_paragraph_end():
    # 마지막 줄이 줄 폭의 70%도 안 차면 줄이 넘친 게 아니라 문단이 끝난 것이다
    assert not joins("결재선은 아래와 같음", (2, (48, 509, 250, 519)), (2, (48, 523, 547, 547)), last_right=250)


def test_short_diagram_labels_are_not_joined():
    # 구조도 맨 오른쪽 열: 라벨이 쪽 오른쪽 끝에 닿아도 본문 줄 길이(글자 25자)가 안 되면 잇지 않는다
    right = {1: 1119.0}
    assert not joins("schemas.py 출력 JSON (영향·확신도·근거)", (1, (923, 369, 1118, 380)), (1, (923, 384, 973, 395)),
                     last_right=1119, line=10.7, right=right)


def test_fragment_away_from_page_edges_or_far_below_is_not_joined():
    cut = "… 외부 SaaS 2개(전자계약·메일·SMS)다. ERP 연계는"
    assert not joins(cut, (1, (48, 400, 556, 410)), (2, (48, 51, 352, 61)))     # 앞 조각이 쪽 아래가 아님
    assert not joins(cut, (1, (48, 765, 556, 774)), (2, (48, 400, 352, 410)))   # 뒤 조각이 쪽 위가 아님
    assert not joins(cut, (2, (48, 500, 556, 510)), (2, (48, 540, 556, 550)))   # 같은 쪽인데 한 줄 넘게 떨어짐
    assert not joins(cut, (2, (48, 500, 556, 510)), (2, (90, 512, 556, 522)))   # 들여쓰기가 다름


def test_title_second_line_right_below_is_joined():
    assert _continues_title((48, 93, 422, 110), (48, 119, 252, 136), "다온정밀 구매·발주 시스템(협력사 포털) 구축",
                            "아키텍처_보안_권한설계서")
    # 가운데 정렬 제목
    assert _continues_title((150, 93, 450, 110), (200, 119, 400, 136), "가나유통 온라인몰", "요구사항정의서")


def test_numbered_section_or_distant_line_is_not_joined_to_title():
    assert not _continues_title((48, 93, 422, 110), (48, 119, 252, 136), "문서 제목", "1. 개요")
    assert not _continues_title((48, 93, 422, 110), (48, 160, 252, 177), "문서 제목", "부제목")
