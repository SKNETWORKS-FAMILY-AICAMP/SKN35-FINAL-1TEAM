"""영향 팀 판정 평가 (EXP-01·IMP-02 조정용). data/docset의 변경 시나리오를 운영과 같은 경로로 판정하고 라벨과 비교한다.

    cd backend
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --dry-run          # LLM 없이 입력만 만들어 점검
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --limit 5          # 앞 5건만 실제 판정
    PYTHONPATH=. uv run python tools/eval_judge.py --project A --effort minimal --label minimal
    PYTHONPATH=. uv run python tools/eval_judge.py --project B --repeat 3         # 같은 입력 3번 → 일치율

무엇을 재나 (판정 쌍 = 시나리오 × 소유 팀이 아닌 팀, 라벨 '영향 팀 라벨' 시트)
    재현율(1순위 지표, 놓친 팀이 가장 위험) · 정밀도 · F1 · 정확도
    경계 사례(경계=Y)만의 재현율·정확도, 대체 결과(빠진 팀 규칙 채움) 수, 호출 지연(평균·p95), 토큰
    --repeat N이면 쌍마다 N번 중 판정이 모두 같은 비율 (gpt-5 계열은 temperature로 고정할 수 없다)

어떻게 판정하나 (운영 app/worker/tasks/impact.py와 같은 함수)
    HEAD(문서이력.xlsx 'HEAD 현황') ↔ 시나리오 제출본을 prepare → analyze로 diff → 변경 행
    팀 = 회사_인원풀.xlsx '프로젝트별 팀 구성'(하는 일·키워드), 팀 문서 = 'HEAD 현황'의 소유 팀 문서(바뀐 문서 제외)
    → build_judge_input → judge(추론 정도 --effort)
    --gold-diff: 파이프라인 diff 대신 라벨 파일의 '변경 상세(diff)' 행을 쓴다 (diff 오류와 판정 오류를 나눠 볼 때)

주의
    A·B는 조정용이다. 여기서 나온 점수는 발표·보고 수치로 쓰지 않는다 (data/docset/README.md, 최종 점수는 C 테스트셋).
    실제 판정은 OpenAI API를 부른다 (A 75건 ≈ 판정 75번). 먼저 --dry-run·--limit으로 확인한다.
    결과: tools/eval_runs/<시각>_<label>/ 에 pairs.jsonl(쌍별 판정)·calls.jsonl(호출별)·summary.json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import openpyxl

from app.core.config import settings
from app.intelligence.judge.inputs import Team, TeamDocument, build_judge_input
from app.intelligence.judge.llm import judge
from app.intelligence.judge.outline import outline
from app.intelligence.prompts.judge import PROMPT_VERSION
from app.pipeline.analyze import (
    ParseError,
    PreparedDocument,
    analyze,
    prepare,
    prepare_stored,
)
from app.worker.tasks.impact import (
    JUDGE_REASONING_EFFORT,
    entity_refs,
    model_name,
    with_reasoning,
)

ROOT = Path(__file__).resolve().parents[2]
DOCSET = ROOT / "data" / "docset"
RUNS = Path(__file__).resolve().parent / "eval_runs"
PROJECTS = {
    "A": ("26.11.19쇼핑몰A", "26.11.19쇼핑몰A_변경시나리오_라벨.xlsx"),
    "B": ("26.11.20구매B", "26.11.20구매B_변경시나리오_라벨.xlsx"),
}
HEADER_ROW = 3  # 엑셀 시트마다 제목·빈 줄 뒤 3번째 줄이 열 이름
AFFECTED = "영향 있음"


# ───────────── 데이터 읽기 ─────────────

def _sheet(path: Path, name: str) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb[name].iter_rows(values_only=True))
    header = [str(c).strip() if c is not None else "" for c in rows[HEADER_ROW - 1]]
    out = [dict(zip(header, r, strict=False)) for r in rows[HEADER_ROW:]]
    return [r for r in out if any(v not in (None, "") for v in r.values())]


@dataclass(frozen=True)
class Scenario:
    id: str
    document: str
    owner_team: str
    kind: str
    file: Path


@dataclass
class Dataset:
    project: str
    teams: list[dict]                      # team_id·name·description·keywords
    heads: dict[str, dict]                 # 문서 이름 → {"path", "owner", "private"}
    scenarios: list[Scenario]
    labels: dict[tuple[str, str], dict]    # (시나리오, 팀 이름) → {"affected", "boundary"}
    gold_rows: dict[str, list[dict]]       # 시나리오 → 정답 변경 행


def load_dataset(project: str) -> Dataset:
    folder, label_file = PROJECTS[project]
    doc_dir = DOCSET / "1_문서세트" / folder
    label_path = DOCSET / "3_변경시나리오" / label_file

    teams = [
        {
            "team_id": i,
            "name": r["팀"],
            "description": r.get("하는 일") or "",
            "keywords": [k.strip() for k in str(r.get("키워드") or "").split(",") if k.strip()],
        }
        for i, r in enumerate(
            (r for r in _sheet(DOCSET / "1_문서세트" / "회사_인원풀.xlsx", "프로젝트별 팀 구성") if r["프로젝트"] == project),
            start=1,
        )
    ]
    heads = {
        r["문서"]: {"path": doc_dir / r["파일"], "owner": r["소유 팀"], "private": r["공개 범위"] == "팀 내부"}
        for r in _sheet(doc_dir / "문서이력.xlsx", "HEAD 현황")
    }
    scenarios = [
        Scenario(r["시나리오 ID"], r["문서"], r["소유 팀"], r["유형"], DOCSET / "3_변경시나리오" / r["제출본 파일"])
        for r in _sheet(label_path, "시나리오")
        if r.get("시나리오 ID")
    ]
    labels = {
        (r["시나리오 ID"], r["팀"]): {"affected": r["판정"] == AFFECTED, "boundary": r.get("경계") == "Y"}
        for r in _sheet(label_path, "영향 라벨")
        if r.get("시나리오 ID")
    }
    gold_rows: dict[str, list[dict]] = defaultdict(list)
    for r in _sheet(label_path, "변경 상세(diff)"):
        if r.get("시나리오 ID"):
            gold_rows[r["시나리오 ID"]].append(
                {k: r.get(k) for k in ("구분", "위치", "항목", "이전 값", "이후 값")}
            )
    return Dataset(project, teams, heads, scenarios, labels, dict(gold_rows))


# ───────────── 파싱 (실행 안에서 한 번만) ─────────────

class Parsed:
    def __init__(self) -> None:
        self.mask_key = settings.PII_MASK_KEY or "eval-only-mask-key"
        self._stored: dict[Path, PreparedDocument] = {}

    def stored(self, path: Path) -> PreparedDocument:
        if path not in self._stored:
            self._stored[path] = prepare_stored(
                path, label=path.name, kordoc_cli=settings.KORDOC_CLI, mask_key=self.mask_key,
            )
        return self._stored[path]

    def rows(self, scenario: Scenario, head_path: Path) -> list[dict]:
        new = prepare(scenario.file, kordoc_cli=settings.KORDOC_CLI, mask_key=self.mask_key)
        result = analyze(prepared=new, head_document=self.stored(head_path).document, mask_key=self.mask_key)
        return result.rows


def team_objects(data: Dataset, parsed: Parsed, changed_document: str) -> dict[int, Team]:
    docs: dict[str, list[TeamDocument]] = defaultdict(list)
    for name, head in data.heads.items():
        if name == changed_document:
            continue  # 운영도 바뀌는 문서 자신은 뺀다 (documents/service._impact_input)
        try:
            doc = parsed.stored(head["path"]).document
        except ParseError as exc:
            print(f"  ! 팀 문서를 읽지 못해 뺍니다: {name} ({exc})", file=sys.stderr)
            continue
        docs[head["owner"]].append(TeamDocument(name, outline(doc), entity_refs(doc), head["private"]))
    return {
        t["team_id"]: Team(t["team_id"], t["name"], t["description"], tuple(t["keywords"]), tuple(docs[t["name"]]))
        for t in data.teams
    }


# ───────────── 판정 1건 ─────────────

def build_problem(data: Dataset, parsed: Parsed, scenario: Scenario, *, gold_diff: bool) -> tuple[dict, dict[int, Team]]:
    head = data.heads[scenario.document]
    rows = data.gold_rows.get(scenario.id, []) if gold_diff else parsed.rows(scenario, head["path"])
    teams = team_objects(data, parsed, scenario.document)
    owner = next((t for t in teams.values() if t.name == scenario.owner_team), None)
    problem = build_judge_input(
        document_name=scenario.document, owner_team=owner, rows=rows, teams=teams.values(),
        document_team_private=head["private"],
    )
    return problem, teams


def judge_once(problem: dict, teams: dict[int, Team], client, model: str, effort: str) -> dict:
    started = time.perf_counter()
    try:
        result = judge(problem, client=with_reasoning(client, model, effort), model=model)
    except Exception as exc:  # noqa: BLE001 — 운영은 이때 모든 후보 팀을 영향 있음으로 둔다 (impact.fallback_teams)
        return {"error": f"{type(exc).__name__}: {exc}"[:300], "latency_ms": round((time.perf_counter() - started) * 1000),
                "verdicts": {t["name"]: (True, "낮음") for t in problem["teams"]}}
    return {
        "error": None,
        "latency_ms": result.latency_ms,
        "calls": result.calls,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "fallback": [teams[i].name for i in result.fallback_team_ids],
        "verdicts": {teams[j.team_id].name: (j.affected, j.confidence) for j in result.output.teams},
        "reasons": {teams[j.team_id].name: j.reason for j in result.output.teams},
    }


# ───────────── 지표 ─────────────

def metrics(pairs: list[dict]) -> dict:
    def score(items: list[dict]) -> dict:
        tp = sum(p["label"] and p["pred"] for p in items)
        fp = sum(not p["label"] and p["pred"] for p in items)
        fn = sum(p["label"] and not p["pred"] for p in items)
        tn = sum(not p["label"] and not p["pred"] for p in items)
        recall = tp / (tp + fn) if tp + fn else None
        precision = tp / (tp + fp) if tp + fp else None
        f1 = 2 * recall * precision / (recall + precision) if recall and precision else None
        r = lambda x: round(x, 4) if x is not None else None
        return {"pairs": len(items), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
                "recall": r(recall), "precision": r(precision), "f1": r(f1),
                "accuracy": r((tp + tn) / len(items)) if items else None}

    return {"all": score(pairs), "boundary": score([p for p in pairs if p["boundary"]])}


def consistency(pairs: list[dict]) -> float | None:
    by_pair: dict[tuple[str, str], set[bool]] = defaultdict(set)
    for p in pairs:
        by_pair[(p["scenario"], p["team"])].add(p["pred"])
    return round(sum(len(v) == 1 for v in by_pair.values()) / len(by_pair), 4) if by_pair else None


# ───────────── 실행 ─────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", choices=sorted(PROJECTS), default="A")
    ap.add_argument("--limit", type=int, help="앞에서부터 N건만")
    ap.add_argument("--only", nargs="*", help="이 시나리오 ID만 (예: TR-A-001 TR-A-071)")
    ap.add_argument("--model", default="", help="비우면 운영 설정(LLM_FLAGSHIP_MODEL, 없으면 gpt-5-mini)")
    ap.add_argument("--effort", default=JUDGE_REASONING_EFFORT, help="추론 정도 (운영 기본값과 같게 시작)")
    ap.add_argument("--repeat", type=int, default=1, help="같은 입력을 N번 판정 (일치율)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--gold-diff", action="store_true", help="파이프라인 diff 대신 정답 diff 행으로 판정")
    ap.add_argument("--dry-run", action="store_true", help="LLM을 부르지 않고 입력 크기만 본다")
    ap.add_argument("--label", default="", help="결과 폴더 이름에 붙일 말")
    args = ap.parse_args()

    data = load_dataset(args.project)
    scenarios = [s for s in data.scenarios if not args.only or s.id in args.only][: args.limit]
    parsed = Parsed()
    model = model_name(args.model or settings.LLM_FLAGSHIP_MODEL)

    print(f"[{args.project}] 시나리오 {len(scenarios)}건 입력을 만듭니다 (diff: {'정답' if args.gold_diff else '파이프라인'})")
    problems: list[tuple[Scenario, dict, dict[int, Team]]] = []
    input_errors = []
    for s in scenarios:
        try:
            problem, teams = build_problem(data, parsed, s, gold_diff=args.gold_diff)
        except Exception as exc:  # noqa: BLE001 — 한 건이 실패해도 나머지는 평가한다
            input_errors.append({"scenario": s.id, "error": f"{type(exc).__name__}: {exc}"[:300]})
            print(f"  ! {s.id} 입력 실패: {exc}", file=sys.stderr)
            continue
        if not problem["changes"]:
            input_errors.append({"scenario": s.id, "error": "변경 행 0건 (diff가 변경을 못 찾음)"})
            print(f"  ! {s.id} 변경 행 0건", file=sys.stderr)
        problems.append((s, problem, teams))

    sizes = [len(json.dumps(p, ensure_ascii=False)) for _, p, _ in problems]
    print(f"  입력 {len(problems)}건, 실패 {len(input_errors)}건, 입력 글자 수 평균 {statistics.mean(sizes or [0]):.0f}"
          f" / 최대 {max(sizes or [0])}, 잘린 입력 {sum(bool(p.get('truncated')) for _, p, _ in problems)}건")
    asked = {(s.id, t["name"]) for s, p, _ in problems for t in p["teams"]}
    wanted = {k for k in data.labels if k[0] in {s.id for s, _, _ in problems}}
    print(f"  판정 쌍 {len(asked)}개, 라벨 없는 쌍 {len(asked - wanted)}개, 규칙으로 영향 없음인 라벨 {len(wanted - asked)}개 (팀 내부 문서)")
    if args.dry_run:
        return 0 if not input_errors else 1

    from app.worker.tasks.impact import get_llm_client

    client = get_llm_client()
    if client is None:
        print("OPENAI_API_KEY가 없습니다. --dry-run만 할 수 있습니다.", file=sys.stderr)
        return 2

    out_dir = RUNS / f"{datetime.now():%Y%m%d_%H%M%S}_{args.project}_{args.effort}{'_' + args.label if args.label else ''}"
    out_dir.mkdir(parents=True)
    jobs = [(s, p, t, k) for s, p, t in problems for k in range(args.repeat)]
    print(f"  판정 {len(jobs)}번 (모델 {model}, 추론 {args.effort}, 동시 {args.concurrency}) → {out_dir}")

    pairs, calls = [], []
    with ThreadPoolExecutor(args.concurrency) as pool, \
            (out_dir / "pairs.jsonl").open("w", encoding="utf-8") as pf, \
            (out_dir / "calls.jsonl").open("w", encoding="utf-8") as cf:
        futures = {pool.submit(judge_once, p, t, client, model, args.effort): (s, p, k) for s, p, t, k in jobs}
        for done, fut in enumerate(as_completed(futures), start=1):
            s, problem, k = futures[fut]
            r = fut.result()
            call = {"scenario": s.id, "repeat": k, "kind": s.kind, "changes": len(problem["changes"]),
                    "truncated": bool(problem.get("truncated")), **{x: r.get(x) for x in
                    ("error", "latency_ms", "calls", "input_tokens", "output_tokens", "fallback")}}
            calls.append(call)
            cf.write(json.dumps(call, ensure_ascii=False) + "\n")
            asked = {t["name"] for t in problem["teams"]}
            for (sid, team_name), label in data.labels.items():
                if sid != s.id:
                    continue
                if team_name in asked:
                    affected, confidence = r["verdicts"].get(team_name, (True, "낮음"))
                else:  # 판정 대상이 아님 ('팀 내부' 문서, IMP-06) → 알림 없음
                    affected, confidence = False, "규칙"
                team = {"name": team_name}
                pair = {"scenario": s.id, "repeat": k, "team": team["name"], "label": label["affected"],
                        "boundary": label["boundary"], "pred": affected, "confidence": confidence,
                        "reason": (r.get("reasons") or {}).get(team["name"], r.get("error"))}
                pairs.append(pair)
                pf.write(json.dumps(pair, ensure_ascii=False) + "\n")
            if r["error"]:
                print(f"  ! {s.id}#{k} {r['error']}", file=sys.stderr)
            print(f"  {done}/{len(jobs)} {s.id} {r['latency_ms'] / 1000:.1f}s", flush=True)

    latencies = sorted(c["latency_ms"] for c in calls if c["latency_ms"] is not None)
    judged_pairs = {(s.id, t["name"]) for s, p, _ in problems for t in p["teams"]}
    summary = {
        "project": args.project, "model": model, "effort": args.effort, "prompt_version": PROMPT_VERSION,
        "gold_diff": args.gold_diff, "repeat": args.repeat, "scenarios": len(problems),
        "input_errors": input_errors,
        "unlabeled_pairs": len(judged_pairs - set(data.labels)),
        "rule_pairs": sum(p["confidence"] == "규칙" for p in pairs),  # 판정 대상 아님 (팀 내부 문서)
        "call_errors": sum(bool(c["error"]) for c in calls),
        "fallback_teams": sum(len(c["fallback"] or []) for c in calls),
        "latency_ms": {"mean": round(statistics.mean(latencies)) if latencies else None,
                       "p95": latencies[max(0, math.ceil(len(latencies) * 0.95) - 1)] if latencies else None},
        "tokens": {"input": sum(c["input_tokens"] or 0 for c in calls),
                   "output": sum(c["output_tokens"] or 0 for c in calls)},
        "metrics": metrics(pairs),
        "consistency": consistency(pairs) if args.repeat > 1 else None,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("metrics", "consistency", "latency_ms", "call_errors",
                                               "fallback_teams", "unlabeled_pairs", "rule_pairs")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
