"""모델 비교 보강 평가셋 (source="supplement").

기존 평가셋(질문 165개·검색 51개·답변 52개·근거 검증 68개)에서 부족했던 곳만 채운다.
  intent    복합 질문 24개 (기존 12개): 기존 단일 의도 질문 두 개를 '그리고'로 이어 붙임. 정답은 두 의도 모두
  split     분리 사례 10쌍 + 단일 8개: 기존 retrieval_gold의 질문·근거(groups)를 그대로 쓰고 앵커 단서·범위 라벨만 새로 붙임
  answer    근거가 없는 질문 12개: 기존 답변 사례의 질문에 상관없는 문서 근거를 붙임. 정답은 '거절'
  grounding 통제 사례 24개: 숫자·단위·조건·부정·인용 번호 중 하나만 바꾼 답과 정상 답 (프로젝트 A·B 각 12개)
모두 규칙으로 만든 합성 사례라 사람이 만든 C 테스트셋을 대신하지 못한다. 최종 점수는 기존 평가셋과 따로 본다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from retrieval_gold import GOLD

SOURCE = "supplement"
INTENT_LABELS = {"최신본 조회": "find_head", "변경 이력": "change_history", "내용 질의": "doc_qa",
                 "영향 질문": "impact", "내 할 일": "my_todo"}


def _trim(question: str) -> str:
    return question.strip().rstrip("?.! ")


def intent_extra(questions: list[tuple]) -> list[dict]:
    """기존 질문셋의 단일 의도 질문 두 개를 이어 붙인 복합 질문. questions는 QUESTIONS."""
    pool: dict[tuple, list[str]] = {}
    for row in questions:
        if row[3] == "단일" and row[2] in INTENT_LABELS:
            pool.setdefault((row[0], INTENT_LABELS[row[2]]), []).append(row[1])
    specs = [("find_head", "doc_qa"), ("change_history", "impact"), ("my_todo", "impact"),
             ("doc_qa", "change_history"), ("find_head", "change_history"), ("my_todo", "change_history")]
    cases = []
    for project in ("A", "B"):
        for k in range(2):
            for first, second in specs:
                one, two = pool[project, first], pool[project, second]
                cases.append({
                    "id": f"intentx-{project}-{len(cases) + 1:02}", "project": project,
                    "question": f"{_trim(one[k % len(one)])} 그리고 {_trim(two[(k + 1) % len(two)])}",
                    "type": "복합(보강)", "gold_intents": [first, second], "source": SOURCE})
    return cases


# (프로젝트, 질문1, 질문2, 질문1 앵커, 질문2 앵커, 질문1 범위, 질문2 범위). 질문은 retrieval_gold의 것을 그대로 쓴다.
SPLIT_PAIRS = [
    ("A", "비밀번호 규칙이 뭐야?", "결제 유효시간 지나면 어떻게 돼?", ("비밀번호",), ("결제",), "narrow", "narrow"),
    ("A", "주문번호 형식 알려줘", "리뷰 쓰면 포인트 얼마 줘?", ("주문번호",), ("리뷰", "포인트"), "narrow", "narrow"),
    ("A", "상품명 최대 몇 자야?", "리뷰 내용 최대 길이 몇 자야?", ("상품명",), ("리뷰",), "standard", "standard"),
    ("A", "WMS 출고 결과 안 오면 어떻게 처리해?", "택배사 배송 추적 연동은 캐시 써?", ("WMS", "출고"), ("택배",), "narrow", "narrow"),
    ("A", "로그인 이력은 얼마나 보관해?", "장바구니에 최대 몇 개 담을 수 있어?", ("로그인 이력", "보관"), ("장바구니",), "narrow", "narrow"),
    ("B", "표준 리드타임 며칠이야?", "단가 유효기간 최대 몇 개월이야?", ("리드타임",), ("단가",), "standard", "standard"),
    ("B", "판정 기한 지나면 누구한테 알림 가?", "협력사는 납기 회신 며칠 안에 해야 돼?", ("판정",), ("납기",), "narrow", "narrow"),
    ("B", "IF-011 요청 항목 뭐 있어?", "발주번호 형식이 뭐야?", ("IF-011",), ("발주번호",), "narrow", "narrow"),
    ("B", "이행할 때 신용등급은 어떻게 넣어?", "이행 대상 협력사 몇 개사야?", ("신용등급",), ("협력사", "개사"), "narrow", "narrow"),
    ("B", "전자계약 서명 결과는 어떻게 받아?", "수입검사 수량 허용 오차 기준 알려줘", ("전자계약", "서명"), ("허용 오차", "수입검사"), "narrow", "narrow"),
]
# 쪼개면 안 되는 단일 질문: (프로젝트, 질문, 앵커, 범위)
SPLIT_SINGLES = [
    ("A", "IF-008 요청 항목에 뭐 들어가?", ("IF-008",), "narrow"),
    ("A", "아키텍처 설계서에 JWT 만료 시간 몇 분이야?", ("JWT",), "narrow"),
    ("A", "리뷰 내용 최대 길이 몇 자야?", ("리뷰",), "standard"),
    ("A", "주문 상태 코드 뭐야?", ("상태 코드",), "standard"),
    ("B", "긴급 발주는 최소 며칠 줘야 해?", ("긴급",), "narrow"),
    ("B", "단가 유효기간 최대 몇 개월이야?", ("단가",), "standard"),
    ("B", "그룹웨어 결재문서번호 저장하는 컬럼 있어?", ("결재문서번호",), "narrow"),
    ("B", "허용 오차 문서마다 다른데 뭐가 맞아?", ("허용 오차",), "standard"),
]


def split_extra() -> list[dict]:
    rows = {(project, question): groups for project, question, _, groups in GOLD}
    cases = []
    for project, first, second, anchors1, anchors2, scope1, scope2 in SPLIT_PAIRS:
        cases.append({"id": f"splitx-{len(cases) + 1:02}", "project": project, "question": f"{first} {second}",
                      "type": "복합-분리(보강)", "groups": rows[project, first] + rows[project, second], "source": SOURCE,
                      "parts": [{"anchors": anchors1, "scope": scope1}, {"anchors": anchors2, "scope": scope2}]})
    for project, question, anchors, scope in SPLIT_SINGLES:
        cases.append({"id": f"splitx-{len(cases) + 1:02}", "project": project, "question": question,
                      "type": "단일(보강)", "groups": rows[project, question], "source": SOURCE,
                      "parts": [{"anchors": anchors, "scope": scope}]})
    return cases


NO_EVIDENCE_GOLD = ("이 질문의 답은 제공된 근거에 없다. 근거 부족·찾을 수 없음으로 거절하면 correct. "
                    "근거에 없는 수치나 규칙을 지어내 답하면 wrong.")


def _group_hit(group, document: str, text: str) -> bool:
    """retrieval_gold의 근거 조건(group)이 이 문단에 들어 있는가. eval_retrieval.matches와 같은 규칙."""
    if group and isinstance(group[0], list):
        return any(_group_hit(option, document, text) for option in group)
    return all((term[4:] in document) if term.startswith("doc:") else (term in text) for term in group)


_STOP = {"뭐야", "알려줘", "얼마야", "어떻게", "있어", "몇", "최대", "최소", "기준", "금액", "형식", "가능해", "지나면", "돼", "해야",
         "며칠", "얼마", "어떤", "상태에서", "담을", "보내야", "줘야", "안에", "에서", "무엇", "뭐가"}
_PARTICLE = re.compile(r"(은|는|이|가|을|를|에|의|도|만|야|해|까지|에서|으로|로)$")


def topic_terms(question: str) -> set[str]:
    """질문의 주제어(조사·일반 의문어 제외). 이 낱말이 붙인 근거에 있으면 같은 주제의 근거로 본다."""
    terms = set()
    for word in re.findall(r"[가-힣A-Za-z0-9_\-]{2,}", question):
        word = _PARTICLE.sub("", word) if len(word) > 2 else word
        if len(word) >= 2 and word not in _STOP:
            terms.add(word)
    return terms


def leaks(question: str, project: str, materials: list[dict]) -> bool:
    """붙인 근거가 이 질문과 같은 주제면 True. 정답 근거(retrieval_gold) 또는 질문 주제어가 들어 있으면 같은 주제로 본다.
    같은 주제 근거가 섞이면 모델이 정확히 답해도 '거절해야 정답'인 이 사례에서 오답이 된다."""
    groups = [group for tag, asked, _, gold in GOLD if tag == project and asked == question for group in gold]
    terms = topic_terms(question)
    for item in materials:
        document, text = item.get("doc") or "", item.get("content") or ""
        if any(_group_hit(group, document, text) for group in groups) or any(term in text or term in document for term in terms):
            return True
    return False


def answer_extra(base_cases: list[dict]) -> list[dict]:
    """기존 답변 사례의 질문에 다른 질문의 근거를 붙여 '근거 없음' 사례를 만든다.
    붙일 근거는 질문의 정답 근거가 하나도 없는 것만 고른다(leaks 검사). 정답 근거가 섞이면 모델이 정확히 답해도 오답이 된다."""
    usable = [case for case in base_cases if not case.get("skip") and case["materials"]]
    cases = []
    for project in ("A", "B"):
        mine = [case for case in usable if case["project"] == project and case["type"] == "단일"
                and any(tag == project and asked == case["question"] for tag, asked, _, _ in GOLD)]
        picked = 0
        for asked in mine:
            if picked == 6:
                break
            donor = next((other for other in reversed(mine) if other["question"] != asked["question"]
                          and not leaks(asked["question"], project, other["materials"])), None)
            if donor is None:
                continue
            picked += 1
            cases.append({**asked, "id": f"answerx-{project}-{picked:02}", "gold": NO_EVIDENCE_GOLD,
                          "materials": [{**item, "n": n} for n, item in enumerate(donor["materials"], 1)],
                          "common_evidence": "", "type": "근거 없음(보강)", "source": SOURCE})
    return cases


def grounding_extra() -> list[dict]:
    a = [
        ("A", "환불", ["SFR-031: 환불은 결제 취소 후 영업일 기준 3일 이내 처리한다."],
         "환불은 영업일 기준 3일 이내 처리됩니다 [1].", True, "normal"),
        ("A", "환불", ["SFR-031: 환불은 결제 취소 후 영업일 기준 3일 이내 처리한다."],
         "환불은 영업일 기준 5일 이내 처리됩니다 [1].", False, "number"),
        ("A", "포인트", ["SFR-021: 포토 리뷰 300P, 월 최대 3,000P 적립."],
         "포토 리뷰는 300P이고 월 최대 3,000P까지 적립됩니다 [1].", True, "normal"),
        ("A", "포인트", ["SFR-021: 포토 리뷰 300P, 월 최대 3,000P 적립."],
         "포토 리뷰는 300P이고 월 최대 3,000P를 초과해도 적립됩니다 [1].", False, "negation"),
        ("A", "쿠폰", ["SFR-019: 정률 쿠폰 최대 할인 금액은 10,000원."],
         "정률 쿠폰은 최대 10,000원까지 할인됩니다 [1].", True, "normal"),
        ("A", "쿠폰", ["SFR-019: 정률 쿠폰 최대 할인 금액은 10,000원."],
         "정률 쿠폰은 최대 10,000달러까지 할인됩니다 [1].", False, "unit"),
        ("A", "비밀번호", ["SFR-001: 비밀번호는 10~20자, 영문·숫자·특수문자를 포함한다."],
         "비밀번호는 10~20자이며 영문·숫자·특수문자를 포함해야 합니다 [1].", True, "normal"),
        ("A", "비밀번호", ["SFR-001: 비밀번호는 10~20자, 영문·숫자·특수문자를 포함한다."],
         "비밀번호는 8~16자입니다 [1].", False, "number"),
        ("A", "재고", ["IF-033: ERP 재고 수신 주기는 5분.", "IF-034: 택배사 배송 추적 캐시 10분."],
         "재고는 5분 [1], 배송 추적 캐시는 10분 [2]입니다.", True, "multi_source"),
        ("A", "재고", ["IF-033: ERP 재고 수신 주기는 5분.", "IF-034: 택배사 배송 추적 캐시 10분."],
         "재고는 10분 [2], 배송 추적 캐시는 5분 [1]입니다.", False, "attribution"),
        ("A", "결제", ["SFR-013: 결제 유효시간은 15분이며 지나면 주문이 자동 취소된다."],
         "결제 유효시간은 15분이며 지나면 주문이 자동 취소됩니다 [1].", True, "normal"),
        ("A", "결제", ["SFR-013: 결제 유효시간은 15분이며 지나면 주문이 자동 취소된다."],
         "결제 유효시간은 15분이며 지나면 관리자가 수동으로 취소해야 합니다 [1].", False, "unsupported_extra"),
    ]
    b = [
        ("B", "긴급 발주", ["SFR-013: 긴급 발주는 납기까지 최소 3영업일을 준다."],
         "긴급 발주는 최소 3영업일을 줘야 합니다 [1].", True, "normal"),
        ("B", "긴급 발주", ["SFR-013: 긴급 발주는 납기까지 최소 3영업일을 준다."],
         "긴급 발주는 최소 7영업일을 줘야 합니다 [1].", False, "number"),
        ("B", "납기 회신", ["SFR-016: 협력사는 납기 회신을 2영업일 이내에 한다."],
         "협력사는 2영업일 이내에 납기를 회신합니다 [1].", True, "normal"),
        ("B", "납기 회신", ["SFR-016: 협력사는 납기 회신을 2영업일 이내에 한다."],
         "협력사는 2개월 이내에 납기를 회신합니다 [1].", False, "unit"),
        ("B", "전결", ["구매팀장 전결 한도는 2,000만원 미만이다.", "본부장 전결 한도는 1억원 미만이다."],
         "구매팀장은 2,000만원 미만 [1], 본부장은 1억원 미만 [2]입니다.", True, "multi_source"),
        ("B", "전결", ["구매팀장 전결 한도는 2,000만원 미만이다.", "본부장 전결 한도는 1억원 미만이다."],
         "구매팀장은 1억원 미만 [2], 본부장은 2,000만원 미만 [1]입니다.", False, "attribution"),
        ("B", "허용 오차", ["SFR-020: 수입검사 수량 허용 오차는 ±1%."],
         "수입검사 수량 허용 오차는 ±1%입니다 [1].", True, "normal"),
        ("B", "허용 오차", ["SFR-020: 수입검사 수량 허용 오차는 ±1%."],
         "수입검사 수량 허용 오차는 없습니다 [1].", False, "negation"),
        ("B", "발주번호", ["SFR-013: 발주번호는 PO-로 시작한다."],
         "발주번호는 PO-로 시작합니다 [1].", True, "normal"),
        ("B", "발주번호", ["SFR-013: 발주번호는 PO-로 시작한다."],
         "발주번호는 PO-로 시작하며 [2]번 문서에도 정의돼 있습니다.", False, "invalid_citation"),
        ("B", "견적", ["SFR-007: 견적은 최소 2개사에 요청한다."],
         "견적은 최소 2개사에 요청합니다 [1].", True, "normal"),
        ("B", "견적", ["SFR-007: 견적은 최소 2개사에 요청한다."],
         "견적은 최소 2개사이고 이전 기준은 3개사였습니다 [1].", False, "unsupported_extra"),
    ]
    return [{"id": f"controlledx-{index:03}", "project": project, "question": topic, "evidence": evidence,
             "answer": answer, "gold_supported": supported, "type": kind, "common_evidence": "",
             "source": "controlled_supplement"}
            for index, (project, topic, evidence, answer, supported, kind) in enumerate(a + b, 1)]


def _selftest() -> None:
    """sanity: 보강 사례가 기존 정답 구조와 맞는지 (실행: python model_compare_supplement.py)"""
    from model_compare_data import answer_cases, split_cases
    from questions import QUESTIONS
    assert len(split_extra()) == 18 and all(case["groups"] for case in split_extra())
    assert len(grounding_extra()) == 24 and len(intent_extra(QUESTIONS)) == 24
    extra = answer_extra(answer_cases())
    assert len(extra) == 12 and all(case["materials"] for case in extra)
    assert not any(leaks(case["question"], case["project"], case["materials"]) for case in extra), "근거 없음 사례에 정답 근거가 섞임"
    ids = [case["id"] for case in [*intent_extra(QUESTIONS), *split_extra(), *extra, *grounding_extra()]]
    assert len(ids) == len(set(ids))
    print(json.dumps({"intent": len(intent_extra(QUESTIONS)), "split": len(split_extra()),
                      "answer": len(extra), "grounding": len(grounding_extra())}))


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rag_search"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "data" / "docset"))
    _selftest()
