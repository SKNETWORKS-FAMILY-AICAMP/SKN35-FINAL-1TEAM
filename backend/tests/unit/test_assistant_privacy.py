"""챗봇 입력 마스킹: 개인정보가 그래프(LLM·검색·추적) 안으로 들어가지 않는지."""

import pytest

from app.assistant import privacy
from app.assistant.privacy import graph_input, mask_text
from app.safety.pii.detector import detect_pii
from app.safety.pii.masker import mask_pii


@pytest.fixture(autouse=True)
def mask_key(monkeypatch):
    monkeypatch.setattr(privacy.settings, "PII_MASK_KEY", "test-key")


@pytest.mark.parametrize(("text", "secret", "token"), [
    ("010-1234-5678로 연락하면 돼?", "1234", "[PHONE_"),
    ("０１０－１２３４－５６７８ 누구 번호야?", "５６７８", "[PHONE_"),  # 전각 숫자
    ("주민번호 900101-1234567 저장해도 돼?", "1234567", "[RRN_"),
    ("계좌 110-123-456789로 입금해?", "456789", "[ACCOUNT_"),
    ("배송지: 서울시 강남구 테헤란로 123", "테헤란로", "[ADDRESS_"),
    ("minsu.kim@hedy.co.kr으로 보내면 돼?", "hedy", "[EMAIL_"),
    ("01012345678@naver.com 누구야?", "naver", "[EMAIL_"),
])
def test_mask_text_hides_pii(text, secret, token):
    masked = mask_text(text)
    assert secret not in masked and token in masked


@pytest.mark.parametrize("text", [
    "SFR-012 배송비 70,000원 언제 바뀌었어?", "TB_ORDER 2026-12-18 변경 v2→v3", "IF-036 발주번호 PO-202611-00001 형식 맞아?",
])
def test_mask_text_keeps_ids_amounts_dates(text):
    assert mask_text(text) == text


def test_email_token_keeps_sentence_and_ignores_case():
    masked = mask_text("Kim@Hedy.co.kr으로 보낸 문서, kim@hedy.co.kr 맞아?")
    first, second = masked.split("으로 보낸 문서, ")
    assert first == second.removesuffix(" 맞아?") and first.startswith("[EMAIL_")
    assert mask_text("@우리팀 v2.0@HEAD 확인") == "@우리팀 v2.0@HEAD 확인"


def test_question_token_matches_document_token():
    document = "고객센터 010-1234-5678"
    token = mask_pii(document, detect_pii(document), "test-key").split()[-1]
    assert token in mask_text("010 1234 5678 어디 번호야?")  # 띄어쓰기가 달라도 같은 토큰


def test_masks_without_document_key(monkeypatch):
    monkeypatch.setattr(privacy.settings, "PII_MASK_KEY", None)
    assert mask_text("010-1234-5678").startswith("[PHONE_")


def test_graph_input_masks_question_and_history():
    state = graph_input(" 010-1234-5678은? ", [
        {"question": "010-1111-2222 누구야?", "answer": "010-3333-4444예요", "sources": ["요구사항정의서 v2"]}])
    text = str(state)
    assert not any(raw in text for raw in ("1234-5678", "1111-2222", "3333-4444"))
    assert state["history"][0]["sources"] == ["요구사항정의서 v2"]
