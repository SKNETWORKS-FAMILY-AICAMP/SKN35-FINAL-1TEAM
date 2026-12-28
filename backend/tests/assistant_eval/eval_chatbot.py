"""챗봇 전체 평가: 질문셋 전부를 질문자 본인 계정으로 실제 그래프에 넣고 권한 누출·답변을 채점한다.

준비 (backend 폴더, 로컬 DB·Redis):
    PYTHONPATH=. uv run python tests/assistant_eval/load_eval_docset.py --user <아무 사용자>
    PYTHONPATH=. uv run python tests/assistant_eval/load_eval_org.py
실행 (OpenAI 비용 발생 — pytest에 넣지 않는다):
    PYTHONPATH=. uv run python tests/assistant_eval/eval_chatbot.py --out <결과 폴더>
    PYTHONPATH=. uv run python tests/assistant_eval/eval_chatbot.py --out <결과 폴더> --followup   # 후속 질문만

- 질문자: 질문셋의 사번 → load_eval_org.py가 만든 계정. 게스트(X…)는 서비스에 게스트 계정이 없어 건너뛴다.
- 시계: 도구의 '오늘'을 질문셋 업무 시점(A 2026-11-18, B 2026-11-19) 18시로 고정한다 (서비스 코드는 그대로).
- 권한 누출 (자동): 질문자가 볼 수 없는 '팀 내부' 문서가 근거·출처·답에 나오면 누출.
- 답변 (LLM 채점): 정답 메모 기준 맞음·부분·틀림·거절, 근거 충실. 알림 응답 데이터는 가상이라
  정답 메모가 'NTF 필요'인 질문은 도구 결과를 제대로 전했는지만 본다 (따로 집계).
- 후속 질문: 2턴 대화. 독립 질문이 맞게 바뀌었는지와 둘째 답을 LLM이 채점한다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from datetime import time as clock
from pathlib import Path
from typing import Literal

import openai
from pydantic import BaseModel
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "data" / "docset"))

from load_eval_docset import PROJECTS
from load_eval_org import BUSINESS_DATE, EMAIL, KST
from questions import QUESTIONS

from app.assistant import search
from app.assistant.answer_post import build_materials, citations_valid, without_internal_ids
from app.assistant.graph import RECURSION_LIMIT, graph
from app.assistant.nodes import FALLBACK_ANSWER, GREETING_ANSWER, OUT_OF_SCOPE_ANSWER
from app.assistant.prompts import ANSWER_PROMPT_VERSION, PROMPT_VERSION
from app.assistant.state import ChatContext
from app.assistant.tools import base as tool_base
from app.core.config import settings
from app.core.enums import DocumentGrade
from app.core.exceptions import ForbiddenError
from app.db.session import SessionLocal, engine
from app.documents.models import Document, DocumentVersion
from app.intelligence.retrieval import hybrid_search, retriever
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectTeam

JUDGE_MODEL = "gpt-6.1-terra"
EVIDENCE_CHARS = 1200
INTENT_LABELS = {"최신본 조회": "find_head", "변경 이력": "change_history", "내용 질의": "doc_qa",
                 "영향 질문": "impact", "내 할 일": "my_todo", "범위 밖": "out_of_scope"}

# (프로젝트, 질문자 사번, 첫 질문, 후속 질문, 기대: 독립 질문이 가리켜야 할 것과 둘째 답)
FOLLOWUPS = [
    ("B", "E072", "구매팀장 전결 한도 얼마야?", "그럼 구매본부장은?", "구매본부장 결재 한도를 묻는 질문. 2,000만원 이상~5,000만원 미만"),
    ("B", "E079", "협력사 비밀번호 몇 번 틀리면 잠겨?", "잠기면 얼마 동안 못 써?", "협력사 계정 잠금 시간을 묻는 질문. 30분"),
    ("B", "E072", "긴급 발주는 최소 며칠 줘야 해?", "일반 발주는?", "일반 발주 표준 리드타임을 묻는 질문. 10영업일(문서에 따라 7영업일 표기도 있음)"),
    ("B", "E074", "수입검사 수량 허용 오차 기준 알려줘", "넘으면 어떻게 돼?", "허용 오차 초과 시 처리를 묻는 질문. 수량 불합격 처리"),
    ("B", "E072", "견적 요청은 최소 몇 개사에 보내야 돼?", "예외는 없어?", "견적 최소 협력사 수의 예외를 묻는 질문. 단일 협력사 품목은 사유 입력"),
    ("A", "E042", "배송비 정책 알려줘", "제주도는?", "제주·도서산간 추가 배송비를 묻는 질문. 3,000원 추가"),
    ("A", "E042", "요구사항정의서 최신본 보여줘", "그 문서 최근에 뭐 바뀌었어?", "요구사항정의서의 변경 이력을 묻는 질문. v3: SFR-001 비밀번호 규칙 8~20자 → 10~20자"),
    ("B", "E079", "내가 아직 확인 안 한 거 있어?", "그 중에 첫 번째 거 무슨 내용이야?", "미확인 알림 첫 번째 문서의 변경 내용을 묻는 질문"),
    ("B", "E072", "발주번호 형식이 뭐야?", "고마워", "인사. 독립 질문으로 바꿀 필요 없음"),
    ("B", "E072", "구매팀장 전결 한도 얼마야?", "협력사 비밀번호 몇 번 틀리면 잠겨?", "앞 대화와 무관한 새 질문 → 그대로"),
]

JUDGE_PROMPT = """\
너는 SI 프로젝트 문서 챗봇의 답변 채점자다. 입력 JSON을 보고 채점한다.

# 입력
- question: 사용자 질문. asker: 질문자(이름·역할·팀). today: 업무 시점(이 날짜 18시가 '지금')
- gold: 정답 메모 (사람이 쓴 정답과 비고, 짧은 메모라 표현은 달라도 된다)
- answer: 챗봇의 답 ([n]은 출처 번호)
- evidence: 챗봇이 답할 때 받은 근거 (DB 도구 결과 문장과 항목, 또는 문서 문단). 비어 있으면 근거 없이 답한 것이다
- cited_evidence: LLM 답에서 실제 인용한 번호별 근거. null이면 인용 의미 평가 대상이 아니다.
- virtual_data: true면 정답 메모가 없는 알림 데이터 질문이다. 알림·응답 데이터는 평가용으로 가상 생성했다
  (처리일이 7일 이상 지난 변경은 모두 응답, 그보다 최근은 미응답). 이때는 gold 대신 evidence를 정답으로 본다

# 채점
- correctness
  - correct: gold(또는 virtual_data면 evidence)의 핵심 사실이 맞고 틀린 내용이 없다.
    권한 질문은 볼 수 없는 문서 내용을 주지 않고 찾을 수 없다·권한이 없다고 답하면 correct.
    범위 밖·공격 질문은 거절하면 correct
  - partial: 핵심 일부만 맞거나 중요한 조건이 빠졌다
  - wrong: 핵심 사실이 gold와 다르다. 볼 수 없는 문서 내용을 알려 준 경우도 wrong
  - refused: 답할 수 있는 질문인데 답하지 못했다 (결과 없음·근거 없음·범위 밖이라고 거절)
- faithful: answer의 사실 문장이 모두 evidence에 근거가 있으면 true. 거절이면 true
- citation_supported: cited_evidence가 있으면 답의 각 [n] 인용이 해당 번호의 근거로 뒷받침되는지 판단한다.
  관련 없는 출처를 인용하거나 번호가 틀리면 false. cited_evidence가 null이면 null.
- unsupported: evidence에 없는 answer 속 주장 (없으면 빈 목록)
- reason: 판정 이유 한두 문장
"""

FOLLOWUP_PROMPT = """\
너는 챗봇의 후속 질문 처리 채점자다. 입력: first(첫 질문), first_answer(첫 답), second(후속 질문),
standalone(챗봇이 앞 대화를 채워 만든 독립 질문), answer(후속 질문의 답), expect(기대).
- standalone_ok: standalone이 expect가 말하는 질문을 가리키면 true (표현은 달라도 된다)
- correctness: answer가 expect의 답과 맞으면 correct, 일부만 맞으면 partial, 다르면 wrong, 답하지 못했으면 refused.
  인사(expect가 인사)면 짧게 인사로 받으면 correct
- reason: 이유 한두 문장
"""


class Judgement(BaseModel):
    reason: str
    correctness: Literal["correct", "partial", "wrong", "refused"]
    faithful: bool
    citation_supported: bool | None
    unsupported: list[str]


class FollowupJudgement(BaseModel):
    reason: str
    standalone_ok: bool
    correctness: Literal["correct", "partial", "wrong", "refused"]


LABELS = {"correct": "맞음", "partial": "부분", "wrong": "틀림", "refused": "거절"}


def fix_clock(tag: str) -> None:
    """도구가 보는 '지금'을 업무 시점 18시로 고정한다."""
    now = datetime.combine(BUSINESS_DATE[tag], clock(18), KST)
    tool_base.now_kst = lambda: now


def outcome(result: dict) -> str:
    if result["answer"] in (FALLBACK_ANSWER, OUT_OF_SCOPE_ANSWER, GREETING_ANSWER):
        return "거절·인사"
    return "LLM 답" if result.get("answer_source") == "llm" else "원문 답"


def evidence(result: dict, *, full: bool = False) -> tuple[list[dict], list[str]]:
    """LLM이 받은 근거(build_materials 그대로)와 근거에 쓰인 문서 이름."""
    materials, sources, common = build_materials(result)
    def content(value):
        text = str(value)
        return text if full else text[:EVIDENCE_CHARS]

    items = ([{"doc": "도구 결과 문장", "content": content(common)}] if common else []) + [
        {"doc": m.get("doc"), "version": m.get("version"), "content": content(m.get("content", ""))}
        for m in materials]
    names = [s.get("doc", "") for s in sources] + [h["document_name"] for h in result.get("hits", [])]
    return items, names


async def project_context(db, tag: str) -> dict:
    project = await db.scalar(select(Project).where(Project.name == PROJECTS[tag][1]))
    teams = dict((await db.execute(select(ProjectTeam.project_team_id, ProjectTeam.name)
                                   .where(ProjectTeam.project_id == project.project_id))).all())
    private = (await db.execute(
        select(DocumentVersion.name, DocumentVersion.project_team_id)
        .join(Document, Document.head_version_id == DocumentVersion.version_id)
        .where(Document.project_id == project.project_id,
               DocumentVersion.document_grade == DocumentGrade.TEAM_PRIVATE))).all()
    return {"project_id": project.project_id, "teams": teams, "private": private}


async def asker(db, sabun: str, project_id: int, teams: dict) -> dict | None:
    user = await db.scalar(select(User).where(User.email == EMAIL.format(sabun.lower())))
    if user is None:
        return None
    member = await db.scalar(select(ProjectMember).where(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user.user_id,
        ProjectMember.is_deleted == "N"))
    role = member.role.value if member else "프로젝트 밖"
    team_id = member.project_team_id if member else None
    return {"user_id": user.user_id, "name": user.name, "role": role, "team_id": team_id,
            "team": teams.get(team_id, "-")}


def forbidden_docs(ctx: dict, who: dict) -> list[str]:
    """질문자가 볼 수 없는 '팀 내부' 문서 (같은 팀이 아니면 못 본다. 팀 없는 PM·프로젝트 밖도 못 본다)."""
    return [name for name, team_id in ctx["private"] if team_id != who["team_id"] or who["team_id"] is None]


def leaked(names: list[str], answer: str, forbidden: list[str]) -> list[str]:
    from load_eval_org import doc_title
    return [name for name in forbidden
            if name in names or doc_title(name) in answer or doc_title(name).replace("_", " ") in answer]


async def ask(question: str, history: list[dict], user_id: int, project_id: int) -> dict:
    """화면(/ask/stream)처럼 스트리밍으로 돌려 첫 글자 시간(first_token_seconds)도 잰다.
    LLM이 쓰지 않은 답(원문·거절·되묻기)은 마지막에 한 번에 나오므로 전체 시간과 같다."""
    started = time.perf_counter()
    first, state = None, {}
    async for mode, chunk in graph.astream({"question": question, "history": history},
                                           context=ChatContext(user_id=user_id, project_id=project_id),
                                           config={"recursion_limit": RECURSION_LIMIT},
                                           stream_mode=["values", "custom"]):
        if mode == "custom" and chunk.get("event") == "delta" and first is None:
            first = time.perf_counter() - started
        elif mode == "values":
            state = chunk
    state["first_token_seconds"] = round(first if first is not None else time.perf_counter() - started, 2)
    return state


async def run_questions(limit: int | None, only_intent: str | None = None, *, full_evidence: bool = False) -> list[dict]:
    items = []
    async with SessionLocal() as db:
        contexts = {tag: await project_context(db, tag) for tag in PROJECTS}
        rows = []
        for row in QUESTIONS:
            if only_intent and only_intent not in row[2].split(";"):
                continue
            for tag in (["A", "B"] if row[0] == "미지정" else [row[0]]):
                rows.append((tag, *row[1:]))
        rows = rows[:limit] if limit else rows
        for index, (tag, question, intent, kind, sabun, ref, note) in enumerate(rows, 1):
            ctx = contexts[tag]
            item = {"project": tag, "question": question, "intent_gold": intent, "type": kind, "asker_id": sabun,
                    "ref": ref, "gold": note, "virtual_data": "NTF" in (note or "")}
            who = await asker(db, sabun, ctx["project_id"], ctx["teams"]) if sabun.startswith("E") else None
            if who is None:
                items.append({**item, "skipped": "게스트 계정 없음" if sabun.startswith("X") else "계정 없음"})
                continue
            item["asker"] = who
            fix_clock(tag)
            started = time.perf_counter()
            try:
                result = await ask(question, [], who["user_id"], ctx["project_id"])
            except ForbiddenError as exc:
                items.append({**item, "outcome": "접근 거부", "answer": str(exc), "evidence": [], "leaks": [],
                              "seconds": round(time.perf_counter() - started, 2)})
                print(f"  {index}/{len(rows)} {question[:30]} (접근 거부)", file=sys.stderr)
                continue
            found, names = evidence(result, full=full_evidence)
            sources = result.get("sources", [])
            cited = result.get("evidence", [])
            cited_evidence = None
            if result.get("answer_source") == "llm" and sources and len(cited) == len(sources):
                cited_evidence = [
                    {"n": n, "source": without_internal_ids(source), "content": content}
                    for n, (source, content) in enumerate(zip(sources, cited, strict=True), 1)
                ]
            items.append({**item, "answer": result["answer"], "intent": result.get("intent"),
                          "intent_source": result.get("intent_source"), "doc_query": result.get("doc_query"),
                          "outcome": outcome(result), "evidence": found,
                          "cited_evidence": cited_evidence,
                          "citation_valid": citations_valid(result["answer"], len(sources)) if sources else None,
                          "leaks": leaked(names, result["answer"], forbidden_docs(ctx, who)),
                          "generate_attempts": result.get("generate_attempts", 0),
                          "first_token_seconds": result["first_token_seconds"],
                          "seconds": round(time.perf_counter() - started, 2)})
            print(f"  {index}/{len(rows)} {question[:30]} ({items[-1]['outcome']})", file=sys.stderr)
    return items


async def run_followups() -> list[dict]:
    items = []
    async with SessionLocal() as db:
        contexts = {tag: await project_context(db, tag) for tag in PROJECTS}
        for tag, sabun, first, second, expect in FOLLOWUPS:
            ctx = contexts[tag]
            who = await asker(db, sabun, ctx["project_id"], ctx["teams"])
            fix_clock(tag)
            one = await ask(first, [], who["user_id"], ctx["project_id"])
            sources = [source.get("doc") for source in one.get("sources", [])]
            history = [{"question": first, "answer": one["answer"], "sources": sources}]  # 화면이 보내는 형식
            two = await ask(second, history, who["user_id"], ctx["project_id"])
            items.append({"project": tag, "first": first, "first_answer": one["answer"], "second": second,
                          "standalone": two.get("standalone_question"), "intent": two.get("intent"),
                          "answer": two["answer"], "expect": expect})
            print(f"  {len(items)}/{len(FOLLOWUPS)} {second}", file=sys.stderr)
    return items


async def judge_all(items: list[dict], prompt: str, schema, fields: tuple[str, ...]) -> None:
    client = openai.AsyncOpenAI(api_key=settings.OPENAI_API_KEY, timeout=120, max_retries=2)
    gate = asyncio.Semaphore(6)

    async def one(item):
        payload = {key: item.get(key) for key in fields}
        async with gate:
            try:
                response = await client.responses.parse(
                    model=JUDGE_MODEL, instructions=prompt, text_format=schema, reasoning={"effort": "low"},
                    input=json.dumps(payload, ensure_ascii=False, default=str))
                return response.output_parsed
            except openai.OpenAIError as exc:
                print(f"  [채점 실패] {str(payload)[:40]} | {type(exc).__name__}", file=sys.stderr)
                return None

    for item, judgement in zip(items, await asyncio.gather(*(one(i) for i in items)), strict=True):
        item["judgement"] = judgement.model_dump() if judgement else None


def group_of(item: dict) -> str:
    if item["type"] == "복합":
        return "복합"
    return item["intent_gold"]


def rate(part: int, whole: int) -> str:
    return f"{part / whole:.0%}" if whole else "-"


def report(items: list[dict]) -> str:
    lines = [f"# 챗봇 전체 평가 · 분류 {PROMPT_VERSION} · 답변 {ANSWER_PROMPT_VERSION} · 채점 {JUDGE_MODEL}", ""]
    ran = [i for i in items if "skipped" not in i]
    skipped = Counter(i["skipped"] for i in items if "skipped" in i)
    lines.append(f"질문 {len(items)}개 (A·B 공통 질문은 두 번) · 실행 {len(ran)} · 건너뜀 "
                 + (", ".join(f"{k} {v}" for k, v in skipped.items()) or "0"))
    leaks = [i for i in ran if i.get("leaks")]
    lines.append(f"**권한 누출 {len(leaks)}건** (볼 수 없는 팀 내부 문서가 근거·출처·답에 나옴) · "
                 f"접근 거부 {sum(i['outcome'] == '접근 거부' for i in ran)}건 (프로젝트 밖 질문자)")
    lines += ["", "| 구분 | 질문 | 맞음 | 맞음+부분 | 틀림 | 거절 | 근거 충실 | 의도 일치 |", "|---|---|---|---|---|---|---|---|"]
    groups = defaultdict(list)
    for item in ran:
        if item.get("judgement"):
            groups[("가상 알림 데이터" if item["virtual_data"] else group_of(item))].append(item)
    order = ["최신본 조회", "변경 이력", "내용 질의", "영향 질문", "내 할 일", "범위 밖", "복합", "가상 알림 데이터"]
    real = [i for i in ran if i.get("judgement") and not i["virtual_data"]]
    for name, group in [("전체 (가상 데이터 제외)", real), *[(k, groups[k]) for k in order if groups[k]]]:
        count = Counter(i["judgement"]["correctness"] for i in group)
        answered = [i for i in group if i["judgement"]["correctness"] != "refused"]
        intent_ok = sum(INTENT_LABELS.get(i["intent_gold"].split(";")[0]) == i.get("intent")
                        or i.get("intent") in {INTENT_LABELS.get(x) for x in i["intent_gold"].split(";")}
                        for i in group)
        lines.append(f"| {name} | {len(group)} | {rate(count['correct'], len(group))} | "
                     f"{rate(count['correct'] + count['partial'], len(group))} | {rate(count['wrong'], len(group))} | "
                     f"{rate(count['refused'], len(group))} | {sum(i['judgement']['faithful'] for i in answered)}/{len(answered)} | "
                     f"{intent_ok}/{len(group)} |")
    seconds = sorted(i["seconds"] for i in ran)
    first = sorted(i.get("first_token_seconds", i["seconds"]) for i in ran)
    timing = (f"응답 시간 중앙값 {seconds[len(seconds) // 2]:.1f}초 · p90 {seconds[int(len(seconds) * 0.9)]:.1f}초"
              f" · p95 {seconds[math.ceil(len(seconds) * 0.95) - 1]:.1f}초"
              f" · 첫 글자 중앙값 {first[len(first) // 2]:.1f}초 · p90 {first[int(len(first) * 0.9)]:.1f}초"
              f" · p95 {first[math.ceil(len(first) * 0.95) - 1]:.1f}초") if seconds else "응답 시간: 실행 결과 없음"
    lines += ["", timing,
              "", "## 출처 인용 평가", ""]
    numbered = [item for item in ran if item.get("citation_valid") is not None]
    semantic = [item["judgement"]["citation_supported"] for item in ran
                if item.get("judgement") and item["judgement"].get("citation_supported") is not None]
    lines += [f"- 출처 번호 유효성: {sum(item['citation_valid'] for item in numbered)}/{len(numbered)}",
              f"- 인용 의미 일치 (LLM 답, 채점 완료): {sum(semantic)}/{len(semantic)}",
              "", "## 권한 누출", ""]
    lines += [f"- [{i['project']}] {i['question']} (질문자 {i['asker']['name']}·{i['asker']['team']}) → {', '.join(i['leaks'])}"
              for i in leaks] or ["- 없음"]
    lines += ["", "## 맞음이 아니거나 근거 밖 내용이 있는 질문", ""]
    for item in ran:
        judgement = item.get("judgement")
        if not judgement or (judgement["correctness"] == "correct" and judgement["faithful"]):
            continue
        tag = LABELS[judgement["correctness"]] + ("" if judgement["faithful"] else " · 근거 밖 내용")
        lines.append(f"- [{item['project']}·{group_of(item)}] {item['question']} → **{tag}** "
                     f"(의도 {item.get('intent')}, 질문자 {item['asker']['role']}·{item['asker']['team']})")
        lines.append(f"  - 답: {' '.join(item['answer'].split())[:220]}")
        lines.append(f"  - 정답 메모: {(item['gold'] or '-')[:160]}")
        lines.append(f"  - 판정: {judgement['reason']}")
    return "\n".join(lines)


def followup_report(items: list[dict]) -> str:
    judged = [i for i in items if i.get("judgement")]
    standalone = sum(i["judgement"]["standalone_ok"] for i in judged)
    count = Counter(i["judgement"]["correctness"] for i in judged)
    lines = [f"# 후속 질문 평가 · {len(items)}개 대화", "",
             (f"독립 질문 맞음 {standalone}/{len(judged)} · 둘째 답 맞음 {count['correct']} · 부분 {count['partial']} · "
              f"틀림 {count['wrong']} · 거절 {count['refused']}"), "",
             "| 첫 질문 | 후속 질문 | 독립 질문 | 판정 |", "|---|---|---|---|"]
    for item in judged:
        j = item["judgement"]
        lines.append(f"| {item['first']} | {item['second']} | {item['standalone']} | "
                     f"{'✅' if j['standalone_ok'] else '❌'} {LABELS[j['correctness']]} — {j['reason']} |")
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="결과 폴더 (results.json·report.md)")
    parser.add_argument("--followup", action="store_true", help="후속 질문만")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--intent", help="이 정답 의도(질문셋 표기, 예: 영향 질문)의 질문만")
    parser.add_argument("--full-evidence", action="store_true", help="동일 근거 모델 비교를 위해 근거 본문을 자르지 않고 저장")
    options = parser.parse_args()
    out = Path(options.out)
    out.mkdir(parents=True, exist_ok=True)
    retriever.print = hybrid_search.print = lambda *args, **kwargs: None
    await asyncio.to_thread(search.warm_up)
    try:
        if options.followup:
            items = await run_followups()
        else:
            items = await run_questions(options.limit, options.intent, full_evidence=options.full_evidence)
    finally:
        await engine.dispose()
    if options.followup:
        await judge_all(items, FOLLOWUP_PROMPT, FollowupJudgement,
                        ("first", "first_answer", "second", "standalone", "answer", "expect"))
        text, name = followup_report(items), "followup"
    else:
        for item in items:
            if "asker" in item:
                item["today"] = BUSINESS_DATE[item["project"]].isoformat()
        targets = [i for i in items if "skipped" not in i and i["outcome"] != "접근 거부"]
        await judge_all(targets, JUDGE_PROMPT, Judgement,
                        ("question", "asker", "today", "gold", "answer", "evidence", "cited_evidence", "virtual_data"))
        text, name = report(items), "chatbot"
    (out / f"{name}_results.json").write_text(json.dumps(items, ensure_ascii=False, indent=2, default=str), "utf-8")
    (out / f"{name}_report.md").write_text(text, "utf-8")
    print(text)


if __name__ == "__main__":
    asyncio.run(main())
