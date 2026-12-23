"""챗봇 검색 평가: '내용 질의' 질문(retrieval_gold.py)으로 근거 문단을 찾는지 잰다. LLM 답변은 만들지 않는다.

먼저 load_eval_docset.py로 평가 프로젝트를 올려 둔다. backend 폴더에서:
    PYTHONPATH=. uv run python tests/assistant_eval/eval_retrieval.py [--user ID] [--project A|B] [--limit N] [--out 결과.json]
    --user를 빼면 평가 프로젝트마다 그 프로젝트의 PM으로 검색한다 (load_eval_org.py 이후 PM이 프로젝트별로 다름)
    load_eval_org.py를 실행한 뒤에는 원래 PM이 멤버에서 빠지고 '팀 내부' 문서가 생긴다. 26.12.17 결과는 그 전(PM, 모든 문서 열람)에
    잰 값이다. 다시 재려면 A·B 둘 다 멤버인 계정을 쓰고, 팀 내부 문서 질문은 그 팀원 기준으로 따로 본다.

두 단계를 따로 잰다 (어디서 근거를 놓쳤는지 나누려고):
1. 후보: 질문 원문으로 하이브리드 검색(벡터+BM25, RRF) 상위 20개 — 재랭킹 전. 근거가 후보에라도 들었는지
2. 최종: 챗봇과 같은 경로 — search_documents(질문 나누기·재랭킹 상위 5) → grade_docs 기준(재랭커 점수)
   → 같은 글 합치기. 답변 LLM이 실제로 받는 문단이다
지표 (최종 기준):
- hit@k: 상위 k개 안에 근거 문단이 하나라도 있는 질문 비율
- recall@5: 모든 근거(groups)를 찾은 질문 비율. 근거가 하나뿐인 질문은 hit@5와 같다
- 근거 재현율: 찾은 근거 수 / 전체 근거 수 (복합·불일치 질문의 부분 점수)
- MRR: 첫 근거 문단 순위의 역수 평균 (못 찾으면 0)
질문 나누기(retriever.split_question)가 질문마다 OpenAI를 한 번 부른다 (적은 비용). 재랭커·임베딩은 로컬 CPU.
모델 준비 시간을 제외하고 원문 후보 검색과 챗봇 검색의 지연을 각각 측정한다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from load_eval_docset import PROJECTS
from retrieval_gold import GOLD

from app.assistant.answer_post import MATERIAL_PASSAGES
from app.assistant.retrieval_extra import CANDIDATE_SCORE, unique_hits
from app.assistant.search import search_documents, warm_up
from app.db.session import SessionLocal, engine
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval import hybrid_search, retriever
from app.intelligence.retrieval.hybrid_search import search_chunks
from app.organizations.models import User
from app.projects.models import Project, ProjectMember

CANDIDATES = 20
KS = (1, 3, 5)


def matches(group: list, document: str, heading: str | None, text: str) -> bool:
    """group: 한 문단에 모두 있어야 하는 문자열 목록, 또는 그런 목록들의 대안 목록 (하나만 맞으면 된다)."""
    if group and isinstance(group[0], list):
        return any(matches(option, document, heading, text) for option in group)
    body = f"{heading or ''}\n{text}"
    return all((term[4:] in document) if term.startswith("doc:") else (term in body) for term in group)


def label(group: list) -> str:
    if group and isinstance(group[0], list):
        return " 또는 ".join(label(option) for option in group)
    return " + ".join(group)


def found_groups(groups: list[list[str]], hits: list[dict]) -> list[int | None]:
    """근거마다 처음 찾은 순위(1부터). 못 찾으면 None."""
    ranks: list[int | None] = []
    for group in groups:
        rank = next((i for i, hit in enumerate(hits, 1)
                     if matches(group, hit["document_name"], hit.get("heading"), hit["text"])), None)
        ranks.append(rank)
    return ranks


async def candidates(user: User, project_id: int, question: str) -> list[dict]:
    revision = model_revision()
    vector = get_embedder(revision).embed_query(question)
    async with SessionLocal() as db:
        hits = await search_chunks(db, vector, project_id=project_id, user=user, revision=revision,
                                   query_text=question, limit=CANDIDATES, per_search_limit=CANDIDATES)
    return [{"document_name": h.document_name, "heading": h.heading, "text": h.text} for h in hits]


async def final(user: User, project_id: int, question: str) -> list[dict]:
    """챗봇 retrieve → grade_docs → build_materials와 같은 문단."""
    hits = await search_documents(user, project_id, question)
    kept = [hit for hit in hits if hit.get("rerank_score", 0) >= CANDIDATE_SCORE]
    return unique_hits(kept, MATERIAL_PASSAGES)


async def main() -> None:
    # 검색 모듈의 후보 목록 디버그 출력을 숨긴다 (이 실행에서만)
    retriever.print = hybrid_search.print = lambda *args, **kwargs: None
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", type=int, help="검색할 사용자 ID. 빼면 프로젝트별 PM")
    parser.add_argument("--project", choices=list(PROJECTS), help="한 평가 프로젝트만 검색")
    parser.add_argument("--limit", type=int, default=0, help="앞에서 몇 개만")
    parser.add_argument("--out", help="질문별 결과를 저장할 JSON 경로")
    options = parser.parse_args()

    async with SessionLocal() as db:
        project_ids, users = {}, {}
        for tag, (_, name) in PROJECTS.items():
            if options.project and tag != options.project:
                continue
            project_id = await db.scalar(select(Project.project_id).where(Project.name == name))
            if project_id is None:
                sys.exit(f"평가 프로젝트 '{name}'가 없습니다. load_eval_docset.py를 먼저 실행하세요.")
            user_id = options.user or await db.scalar(select(ProjectMember.user_id).where(
                ProjectMember.project_id == project_id, ProjectMember.role == "PM",
                ProjectMember.is_deleted == "N"))
            user = await db.get(User, user_id) if user_id else None
            if user is None:
                sys.exit(f"'{name}'에서 검색할 사용자가 없습니다.")
            project_ids[tag], users[tag] = project_id, user

    rows = [row for row in GOLD if options.project is None or row[0] == options.project]
    if options.limit:
        rows = rows[: options.limit]
    results = []
    try:
        await asyncio.to_thread(warm_up)
        for index, (tag, question, kind, groups) in enumerate(rows, 1):
            started = time.perf_counter()
            cand = await candidates(users[tag], project_ids[tag], question)
            candidate_seconds = time.perf_counter() - started
            final_started = time.perf_counter()
            hits = await final(users[tag], project_ids[tag], question)
            final_seconds = time.perf_counter() - final_started
            elapsed = time.perf_counter() - started
            results.append({
                "project": tag, "question": question, "type": kind, "groups": groups,
                "candidate_ranks": found_groups(groups, cand), "final_ranks": found_groups(groups, hits),
                "final_count": len(hits), "seconds": round(elapsed, 2),
                "candidate_seconds": round(candidate_seconds, 3),
                "final_seconds": round(final_seconds, 3),
                "final": [{"doc": h["document_name"], "heading": h.get("heading"),
                           "rerank_score": h.get("rerank_score")} for h in hits],
            })
            print(f"{index}/{len(rows)} [{tag}] {question} ({final_seconds:.2f}초)", file=sys.stderr)
    finally:
        await engine.dispose()

    report(results)
    if options.out:
        Path(options.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n질문별 결과: {options.out}")


def scores(items: list[dict]) -> dict[str, float]:
    n = len(items)
    first = [min((r for r in item["final_ranks"] if r), default=None) for item in items]
    found = sum(sum(r is not None for r in item["final_ranks"]) for item in items)
    total = sum(len(item["groups"]) for item in items)
    out = {f"hit@{k}": sum(1 for r in first if r and r <= k) / n for k in KS}
    out["recall@5"] = sum(all(r is not None for r in item["final_ranks"]) for item in items) / n
    out["근거 재현율"] = found / total
    out["MRR"] = sum(1 / r for r in first if r) / n
    out["후보@20 (전부)"] = sum(all(r is not None for r in item["candidate_ranks"]) for item in items) / n
    out["최종 0개"] = sum(item["final_count"] == 0 for item in items) / n
    return out


def report(results: list[dict]) -> None:
    columns = ["hit@1", "hit@3", "hit@5", "recall@5", "근거 재현율", "MRR", "후보@20 (전부)", "최종 0개"]
    groups = defaultdict(list)
    for item in results:
        groups[item["type"]].append(item)
        groups[f"프로젝트 {item['project']}"].append(item)
    print(f"# 검색 평가 · 질문 {len(results)}개 · 최종 = 재랭킹 상위 5 중 점수 {CANDIDATE_SCORE} 이상\n")
    print("| 구분 | 질문 | " + " | ".join(columns) + " |")
    print("|---|---|" + "---|" * len(columns))
    for name, items in [("전체", results), *sorted(groups.items())]:
        values = scores(items)
        cells = [f"{values[c]:.2f}" if c == "MRR" else f"{values[c]:.0%}" for c in columns]
        print(f"| {name} | {len(items)} | " + " | ".join(cells) + " |")
    seconds = sorted(item["seconds"] for item in results)
    print(f"\n질문당 시간 중앙값 {seconds[len(seconds) // 2]:.1f}초 (후보 검색 + 최종 검색)")
    for key, name in (("candidate_seconds", "후보 검색"), ("final_seconds", "챗봇 검색")):
        times = sorted(item[key] for item in results)
        p95 = times[math.ceil(len(times) * 0.95) - 1]
        print(f"{name}: 평균 {statistics.mean(times):.2f}초 · P50 {statistics.median(times):.2f}초 · P95 {p95:.2f}초")

    missed = [item for item in results if not all(r is not None for r in item["final_ranks"])]
    print(f"\n# 근거를 다 찾지 못한 질문 {len(missed)}개 (근거 | 후보@20 순위 → 최종 순위 | 최종 문단)")
    for item in missed:
        print(f"- [{item['project']}·{item['type']}] {item['question']}")
        for group, cand, fin in zip(item["groups"], item["candidate_ranks"], item["final_ranks"], strict=True):
            print(f"    {label(group)} | {cand or '-'} → {fin or '-'}")
        docs = ", ".join(f"{h['doc'][:16]}({h['rerank_score']:.1f})" for h in item["final"]) or "없음"
        print(f"    최종: {docs}")


if __name__ == "__main__":
    asyncio.run(main())
