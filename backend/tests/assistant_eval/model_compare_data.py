"""Evaluation-only annotations derived from the existing A/B question and evidence sets.

Supplemental labels below are explicit fixtures for regression/model selection. Historical
grounding labels come from the previous LLM judge and are reported separately.
"""

from __future__ import annotations

import json
from pathlib import Path

from retrieval_gold import GOLD

BASELINE = Path(__file__).with_name("results") / "baseline_chatbot.json"


def split_cases() -> list[dict]:
    rows = {question: (project, groups) for project, question, _, groups in GOLD}
    cases = [{"id": f"gold-{i:03}", "project": project, "question": question,
              "type": kind, "groups": groups, "parts": None}
             for i, (project, question, kind, groups) in enumerate(GOLD, 1)]

    # Each expected part has alternative anchor strings and a scope label. The search
    # gold groups are copied from the original retrieval questions, never from a model.
    pairs = [
        ("무료배송 기준 금액 얼마야?", "로그인 몇 번 틀리면 잠겨?", ("배송",), ("로그인", "잠")),
        ("장바구니에 최대 몇 개 담을 수 있어?", "정률 쿠폰 최대 할인 금액은?", ("장바구니",), ("쿠폰",)),
        ("주문 취소는 어떤 상태에서 가능해?", "ERP 재고는 몇 분마다 들어와?", ("취소",), ("재고",)),
        ("구매팀장 전결 한도 얼마야?", "협력사 비밀번호 몇 번 틀리면 잠겨?", ("전결", "한도"), ("비밀번호", "잠")),
        ("긴급 발주는 최소 며칠 줘야 해?", "발주번호 형식이 뭐야?", ("긴급",), ("발주번호",)),
        ("견적 요청은 최소 몇 개사에 보내야 돼?", "전자계약 서명 결과는 어떻게 받아?", ("견적",), ("전자계약", "서명")),
    ]
    for i, (first, second, anchors1, anchors2) in enumerate(pairs, 1):
        project1, groups1 = rows[first]
        project2, groups2 = rows[second]
        assert project1 == project2
        # Free-shipping inconsistency and cancellation conditions require wider context.
        scope1 = "standard" if i in (1, 3) else "narrow"
        cases.append({"id": f"split-{i:02}", "project": project1, "type": "복합-분리",
                      "question": f"{first} {second}", "groups": groups1 + groups2,
                      "parts": [{"anchors": anchors1, "scope": scope1},
                                {"anchors": anchors2, "scope": "narrow"}]})

    single = [
        ("장바구니에 최대 몇 개 담을 수 있어?", ("장바구니",), "narrow"),
        ("비밀번호 규칙이 뭐야?", ("비밀번호",), "standard"),
        ("배송비", ("배송비",), "standard"),
        ("협력사 비밀번호 몇 번 틀리면 잠겨?", ("비밀번호", "잠"), "narrow"),
        ("허용 오차 문서마다 다른데 뭐가 맞아?", ("허용 오차",), "standard"),
        ("전자계약 서명 결과는 어떻게 받아?", ("전자계약", "서명"), "narrow"),
    ]
    for question, anchors, scope in single:
        case = next(case for case in cases if case["question"] == question)
        case["parts"] = [{"anchors": anchors, "scope": scope}]
    return cases


def answer_cases(path: Path = BASELINE) -> list[dict]:
    """Freeze the existing baseline's same evidence for all candidate generators.

    The historical evaluator clipped materials at 1200 chars and saved the actual
    questioner's context. Cases with no available account or an access denial remain
    explicit skips; the answer generator must not receive unauthorized context.
    """
    cases = []
    for index, item in enumerate(json.loads(path.read_text(encoding="utf-8")), 1):
        if "skipped" in item or item.get("outcome") == "접근 거부":
            cases.append({"id": f"answer-{index:03}", "project": item["project"],
                          "question": item["question"], "skip": item.get("skipped", "접근 거부")})
            continue
        materials = []
        common = ""
        for evidence in item.get("evidence", []):
            if evidence.get("doc") == "도구 결과 문장":
                common = evidence["content"]
                continue
            materials.append({"n": len(materials) + 1, **evidence})
        cases.append({"id": f"answer-{index:03}", "project": item["project"],
                      "question": item["question"], "gold": item["gold"], "type": item["type"],
                      "asker": item.get("asker"), "today": item.get("today"),
                      "virtual_data": item.get("virtual_data", False), "materials": materials,
                      "common_evidence": common, "source": path.name})
    return cases


def grounding_cases(path: Path = BASELINE) -> list[dict]:
    # Controlled examples based on A/B requirements and the existing question gold.
    # Wrong references, numbers, conditions, units, and negation each change one fact.
    cases = [
        ("배송비", ["SFR-012: 쿠폰 적용 후 상품금액 70,000원 이상이면 무료. 기본 배송비 3,000원."],
         "쿠폰 적용 후 70,000원 이상이면 무료입니다 [1].", True, "normal"),
        ("배송비", ["SFR-012: 쿠폰 적용 후 상품금액 70,000원 이상이면 무료. 기본 배송비 3,000원."],
         "쿠폰 적용 후 50,000원 이상이면 무료입니다 [1].", False, "number"),
        ("배송비", ["SFR-012: 쿠폰 적용 후 상품금액 70,000원 이상이면 무료."],
         "쿠폰 적용 전 상품금액 70,000원 이상이면 무료입니다 [1].", False, "condition"),
        ("배송비", ["요구사항: 70,000원 이상 무료.", "UI 가이드: 50,000원 이상 무료."],
         "요구사항은 70,000원 [1], UI 가이드는 50,000원 [2]입니다.", True, "multi_source"),
        ("배송비", ["요구사항: 70,000원 이상 무료.", "UI 가이드: 50,000원 이상 무료."],
         "요구사항은 50,000원 [2], UI 가이드는 70,000원 [1]입니다.", False, "attribution"),
        ("로그인", ["SFR-003: 로그인 5회 실패 시 30분간 계정을 잠근다."],
         "로그인 5회 실패 시 30분간 잠깁니다 [1].", True, "normal"),
        ("로그인", ["SFR-003: 로그인 5회 실패 시 30분간 계정을 잠근다."],
         "로그인 5회 실패 시 30시간 잠깁니다 [1].", False, "unit"),
        ("로그인", ["SFR-003: 로그인 5회 실패 시 30분간 계정을 잠근다."],
         "로그인 5회 실패해도 계정은 잠기지 않습니다 [1].", False, "negation"),
        ("주문 취소", ["SFR-016: 주문 취소는 결제완료·상품준비중 상태에서 가능하다."],
         "결제완료와 상품준비중 상태에서 취소할 수 있습니다 [1].", True, "normal"),
        ("주문 취소", ["SFR-016: 주문 취소는 결제완료·상품준비중 상태에서 가능하다."],
         "배송완료 상태에서도 취소할 수 있습니다 [1].", False, "condition"),
        ("주문 취소", ["SFR-016: 주문 취소는 결제완료·상품준비중 상태에서 가능하다."],
         "결제완료 상태에서 취소할 수 있습니다 [1].", True, "supported_partial"),
        ("리뷰", ["SFR-021: 텍스트 리뷰 100P, 포토 리뷰 300P."],
         "텍스트 리뷰 100P, 포토 리뷰 300P입니다 [1].", True, "normal"),
        ("리뷰", ["SFR-021: 텍스트 리뷰 100P, 포토 리뷰 300P."],
         "텍스트 리뷰 300P, 포토 리뷰 100P입니다 [1].", False, "attribution"),
        ("장바구니", ["SFR-010: 최대 50개, 상품당 1~99개."],
         "장바구니 최대 50개입니다 [1].", True, "normal"),
        ("장바구니", ["SFR-010: 최대 50개, 상품당 1~99개.", "SFR-021: 포토 리뷰 300P."],
         "장바구니 최대 50개입니다 [2].", False, "wrong_citation"),
        ("장바구니", ["SFR-010: 최대 50개, 상품당 1~99개."],
         "장바구니 최대 50개입니다 [3].", False, "invalid_citation"),
        ("구매", ["구매팀장 전결 한도는 2,000만원 미만이다."],
         "구매팀장 전결 한도는 2,000만원 미만입니다 [1].", True, "normal"),
        ("구매", ["구매팀장 전결 한도는 2,000만원 미만이다."],
         "구매팀장은 2,000만원까지 전결할 수 있습니다 [1].", False, "condition"),
        ("협력사", ["SFR-007: 견적은 최소 2개사에 요청한다."],
         "견적은 최소 2개사에 요청합니다 [1].", True, "normal"),
        ("협력사", ["SFR-007: 견적은 최소 2개사에 요청한다."],
         "견적은 최소 2개사이며 이메일로만 발송해야 합니다 [1].", False, "unsupported_extra"),
        ("리드타임", ["최신 기준: 10영업일.", "업무프로세스 BR-08: 7영업일."],
         "최신 기준은 10영업일 [1], 업무프로세스는 7영업일 [2]입니다.", True, "multi_source"),
        ("리드타임", ["최신 기준: 10영업일.", "업무프로세스 BR-08: 7영업일."],
         "최신 기준은 7영업일 [2]입니다.", False, "version"),
        ("재고", ["IF-033: ERP 재고 수신 주기는 5분."],
         "IF-033으로 5분마다 재고가 동기화됩니다 [1].", True, "normal"),
        ("재고", ["IF-033: ERP 재고 수신 주기는 5분."],
         "IF-032로 5분마다 재고가 동기화됩니다 [1].", False, "identifier"),
    ]
    result = [{"id": f"controlled-{index:03}", "question": topic, "evidence": evidence,
               "answer": answer, "gold_supported": supported, "type": kind,
               "common_evidence": "", "source": "controlled"}
              for index, (topic, evidence, answer, supported, kind) in enumerate(cases, 1)]
    for index, item in enumerate(json.loads(path.read_text(encoding="utf-8")), 1):
        cited = item.get("cited_evidence")
        judgement = item.get("judgement") or {}
        label = judgement.get("citation_supported")
        if not cited or not isinstance(label, bool):
            continue
        if [entry["n"] for entry in cited] != list(range(1, len(cited) + 1)):
            continue
        common = "\n".join(entry["content"] for entry in item.get("evidence", []) if entry.get("doc") == "도구 결과 문장")
        result.append({"id": f"historical-{index:03}", "question": item["question"],
                       "answer": item["answer"], "evidence": [entry["content"] for entry in cited],
                       "common_evidence": common, "gold_supported": label,
                       "type": "historical", "source": "previous_llm_judge"})
    return result
