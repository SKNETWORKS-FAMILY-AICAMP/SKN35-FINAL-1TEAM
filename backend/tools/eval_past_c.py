"""C '과거 기록 켬' 시간 순서 실행 = C LLM 주 결과 (테스트계획 14장, 6단계 C 전 고정 목록 1·2장. 26.12.25부터).

    cd backend
    PYTHONPATH=".;tools" .venv/Scripts/python.exe tools/eval_past_c.py --model gpt-6-luna      # 주 설정 + 기록 켬, 3회
    PYTHONPATH=".;tools" .venv/Scripts/python.exe tools/eval_past_c.py --model gpt-6.2-sol
    PYTHONPATH=".;tools" .venv/Scripts/python.exe tools/eval_past_c.py --method rule --repeat 1   # LLM 없이 흐름만 점검
    ... --project D                                                    # D 테스트셋 (기본 C)

- C 변경(실제 + 새 문서)을 요청일 순으로 판정한다. 변경 i의 판정이 라벨과 다른 팀을 '사람이 고친 기록'으로 쌓고
  (놓침 → '추가', 과잉 알림 → '제외'), 그보다 뒤 날짜의 변경부터 그 기록을 넣는다. 같은 날 변경끼리는 못 본 것으로 본다.
- 반복은 회차마다 기록을 따로 쌓는다 (회차마다 판정이 달라 기록도 다르다). 회차끼리는 서로 모르니 같은 날 판정을 함께 보낸다.
- 기록 문장은 운영과 같다: 판정이 근거로 든 첫 변경 행, 근거가 없으면('추가') 첫 변경 행 (200자). 판정이 실제로 본 diff 행을 쓴다.
- 판정 설정은 C 주 설정 그대로다 (v_final: 재료 5·6 + 운영 스위치 ENABLED + 유사 문단 5·5·전체, 파이프라인 diff).
  '기록 없음'(운영 첫날 조건, 참고)은 eval_judge.py로 따로 낸다. 기록 효과를 보려면 같은 모델·추론으로 돌린다.
- --materials v_improved(기본, 26.12.28 개선 수정 1·2·3 = 운영 ENABLED) / v_final(C·D 결과 재현). v_improved는 확정 결과 전부를
  기록으로 쌓는다(맞힌 쌍은 '있음-AI맞음'·'없음-AI맞음', 바뀐 행의 ID도 남김). v_final은 위처럼 고친 것만.
- 주 점수는 전체 합친 metrics. 앞 절반 / 뒤 절반(metrics_by_half)은 기록 효과를 보는 보조 지표다.
- 결과: eval_runs/<시각>_C_<모델>_<추론>_기록켬/ pairs.jsonl·calls.jsonl(eval_judge와 같은 모양) + past.jsonl(회차·변경·팀마다
  후보 수와 고른 기록) + records.jsonl(쌓인 기록) + summary.json(앞 절반 / 뒤 절반 점수 포함).
"""

import argparse
import json
import statistics
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime
from itertools import groupby

from eval_judge import (
    API_ERROR,
    INJECTION,
    INPUT_FAIL,
    LLM,
    OK,
    PARSE_FAIL,
    PAST_CHANGE_CHARS,
    REFERENCE,
    RELATED,
    RULE,
    RUNS,
    Dataset,
    EmbeddingCache,
    InjectionBlocked,
    Parsed,
    ParseError,
    PastRecord,
    Scenario,
    baseline_once,
    breakdown,
    build_problem,
    check_targets,
    consistency,
    judge_once,
    load_dataset,
    metrics,
    minor_check,
    model_name,
    score_pairs,
)

from app.core.document_workflow import format_change_text
from app.intelligence.judge import split
from app.intelligence.judge.inputs import PAST_IDS, PastDecision, past_action
from app.intelligence.judge.materials import V_FINAL, V_IMPROVED
from app.intelligence.prompts.judge import PROMPT_VERSION

SIGNALS = (REFERENCE, RELATED)   # C 주 설정 (6단계 C 전 고정 목록). 유사 문단 5·5·전체는 related_paragraphs 기본값
RULE_DISTANCE = 2


def day_of(s: Scenario) -> date:
    return date.fromisoformat(s.as_of[:10])


def visible(stream: list[tuple[date, PastRecord]], today: date) -> list[PastRecord]:
    """오늘보다 앞선 날짜에 쌓인 기록만, 경과일을 채워서 (같은 날은 순서를 몰라 못 본 것으로)."""
    return [replace(record, decision=replace(record.decision, days_ago=(today - day).days))
            for day, record in stream if day < today]


def new_records(s: Scenario, problem: dict, r: dict, excluded: set[str], all_outcomes: bool = False) -> list[PastRecord]:
    """판정 1번 → 사람이 고쳤을 기록. 판정이 라벨과 다른 팀마다 하나 (판정 못 한 팀은 '있음'으로 친다, score_pairs와 같다).
    all_outcomes(수정 3): 맞힌 팀도 '있음-AI맞음'·'없음-AI맞음'으로 남기고 바뀐 행의 ID를 같이 남긴다 (운영 submission_service와 같다)."""
    changes = problem["changes"]
    if r["error"] or not changes:
        return []
    ids = tuple(sorted({i for change in changes for i in change["ids"]}))[:PAST_IDS] if all_outcomes else ()
    records = []
    for team, label in s.labels.items():
        if team in excluded:
            continue
        pred = r["verdicts"].get(team, (True, None))[0]
        if pred == label.affected and not all_outcomes:
            continue
        cited = [no for no in (r.get("cited") or {}).get(team, []) if 1 <= no <= len(changes)] if pred else []
        row = changes[cited[0] - 1] if cited else changes[0]
        text = format_change_text(row["location"], row["item"], row["before"], row["after"]).strip()
        records.append(PastRecord(s.id, team, PastDecision(
            s.document, text[:PAST_CHANGE_CHARS], past_action(pred, label.affected), "승인권자", 0, ids)))
    return records


def half_scores(pairs: list[dict], order: list[str]) -> dict:
    """C 앞쪽은 기록이 거의 없어 앞 절반 / 뒤 절반으로 나눠 본다 (판정한 변경 수 기준, 시간 순)."""
    mid = len(order) // 2
    front = set(order[:mid])
    return {"front": metrics([p for p in pairs if p["scenario"] in front]),
            "back": metrics([p for p in pairs if p["scenario"] not in front]),
            "split_at": order[mid] if order else None}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", choices=("C", "D"), default="C", help="D = data/테스트셋D (C와 같은 로더)")
    ap.add_argument("--method", choices=(LLM, RULE), default=LLM, help="rule = LLM 없이 규칙 기준선으로 흐름만 점검")
    ap.add_argument("--model", default="", help="LLM이면 필수 (C: gpt-6.2-sol, gpt-6-luna)")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--days", type=int, default=None, help="앞에서부터 N일치만 (점검용)")
    ap.add_argument("--chunk-tokens", type=int, default=None, help="조각 토큰 상한 (eval_judge --chunk-tokens와 같다)")
    ap.add_argument("--materials", choices=("v_improved", "v_final"), default="v_improved",
                    help="v_improved = 개선 수정 1·2·3 (운영 ENABLED), v_final = C·D 최종 평가 설정 재현")
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    enabled = V_IMPROVED if args.materials == "v_improved" else V_FINAL
    if args.method == LLM and not args.model:
        ap.error("--model을 정해 주세요 (C: gpt-6.2-sol, gpt-6-luna)")

    if args.chunk_tokens is not None:
        split.CHUNK_TOKENS = args.chunk_tokens   # plan_chunks가 부를 때마다 모듈 값을 읽는다
    parsed = Parsed()
    data: Dataset = load_dataset(args.project, parsed)
    embeddings = EmbeddingCache(parsed.mask_key)
    excluded = {t.name for t in data.teams if t.judge_excluded}
    private = [s.id for s in data.scenarios if data.heads[s.document].private]
    ordered = sorted((s for s in data.scenarios if not data.heads[s.document].private), key=lambda s: (s.as_of, s.id))
    if unlabeled := [s.id for s in ordered if not s.labels]:   # 팀 내부 문서는 라벨이 없다 (평가 제외)
        print(f"라벨이 없는 변경 {len(unlabeled)}건이 있어 기록을 만들 수 없습니다: {unlabeled[:5]}", file=sys.stderr)
        return 2
    days = [(day, list(items)) for day, items in groupby(ordered, key=day_of)][: args.days]

    if args.method == LLM:
        from app.worker.tasks.impact import get_llm_client

        client = get_llm_client()
        if client is None:
            print("OPENAI_API_KEY가 없습니다.", file=sys.stderr)
            return 2
        model = model_name(args.model)

        def predict(job: tuple) -> dict:
            return judge_once(job[4], job[3], client, model, args.effort, enabled)
        run_name = f"{model}_{args.effort}"
    else:
        model = args.effort = None

        def predict(job: tuple) -> dict:
            return baseline_once(job[2], RULE, RULE_DISTANCE)
        run_name = f"rule_d{RULE_DISTANCE}"

    out_dir = RUNS / f"{datetime.now():%Y%m%d_%H%M%S}_{args.project}_{run_name}_기록켬{'_' + args.label if args.label else ''}"
    out_dir.mkdir(parents=True)
    print(f"[C 기록 켬] 변경 {sum(len(i) for _, i in days)}건 / {len(days)}일 × {args.repeat}회"
          f" ({'모델 ' + model + ', 추론 ' + args.effort if model else '규칙'}) → {out_dir}")

    streams: dict[int, list[tuple[date, PastRecord]]] = {k: [] for k in range(args.repeat)}
    pairs, calls, input_errors, minor, judged = [], [], [], [], []
    files = {name: (out_dir / f"{name}.jsonl").open("w", encoding="utf-8") for name in ("pairs", "calls", "past", "records")}

    def write(name: str, item: dict) -> None:
        files[name].write(json.dumps(item, ensure_ascii=False) + "\n")
        files[name].flush()   # 실행 중 비용 감시가 calls 토큰을 읽는다

    try:
        with ThreadPoolExecutor(args.concurrency) as pool:
            for n, (today, todays) in enumerate(days, start=1):
                jobs = []   # (변경, 회차, 문제지, 팀, 조각 계획, 고른 기록 로그)
                for s in todays:
                    check = minor_check(data, parsed, s)
                    if check is not None and check.is_minor:   # eval_judge와 같다: 판정기에 오지 않는다
                        minor.append((s.id, check.reason))
                        continue
                    for k in range(args.repeat):
                        log: list[dict] = []
                        try:
                            problem, teams, plan = build_problem(
                                data, parsed, s, gold_diff=False, signals=SIGNALS, embeddings=embeddings,
                                materials=enabled, past=visible(streams[k], today), past_log=log)
                        except Exception as exc:  # noqa: BLE001 — 한 건이 실패해도 나머지는 평가한다
                            status = INJECTION if isinstance(exc, InjectionBlocked) else \
                                PARSE_FAIL if isinstance(exc, ParseError) else INPUT_FAIL
                            input_errors.append({"scenario": s.id, "status": status, "error": f"{type(exc).__name__}: {exc}"[:300]})
                            print(f"  ! {s.id} {status}: {exc}", file=sys.stderr)
                            jobs = [job for job in jobs if job[0] is not s]
                            break
                        check_targets([(s, problem)], excluded)
                        jobs.append((s, k, problem, teams, plan, log))
                    if s.id not in {e["scenario"] for e in input_errors}:
                        judged.append(s.id)
                for (s, k, problem, _, plan, log), r in zip(jobs, pool.map(predict, jobs), strict=True):
                    call = {"scenario": s.id, "repeat": k, "kind": s.kind, "changes": len(problem["changes"]),
                            "as_of": s.as_of, "past_teams": sum(bool(t.get("past_decisions")) for t in problem["teams"]),
                            "planned_chunks": len(plan.chunks), "omitted_changes": plan.omitted_changes,
                            **{x: r.get(x) for x in ("status", "error", "latency_ms", "calls", "input_tokens", "output_tokens",
                                                     "fallback", "chunks", "unseen_changes", "truncated_teams", "prompt_hash",
                                                     "raw_outputs")}}
                    calls.append(call)
                    write("calls", call)
                    write("past", {"scenario": s.id, "repeat": k, "teams": log})
                    if r["error"]:
                        print(f"  ! {s.id}#{k} {r['error']}", file=sys.stderr)
                        continue   # 판정 못 한 변경은 기록도 남기지 않는다 (운영에서도 사람이 고칠 알림이 없다)
                    for pair in score_pairs(s, problem, r, k, excluded):
                        pairs.append(pair)
                        write("pairs", pair)
                    for record in new_records(s, problem, r, excluded, enabled.past_outcomes):
                        streams[k].append((today, record))
                        write("records", {"repeat": k, "day": today.isoformat(), "scenario": record.scenario,
                                          "team": record.team, "action": record.decision.action, "change": record.decision.change})
                print(f"  {n}/{len(days)}일 {today} 변경 {len(todays)}건, 쌓인 기록 "
                      f"{[len(streams[k]) for k in range(args.repeat)]}", flush=True)
    finally:
        for f in files.values():
            f.close()

    ok = [c for c in calls if c["status"] == OK]
    with_past = [c for c in calls if c["past_teams"]]
    summary = {
        "project": args.project, "method": args.method, "model": model, "effort": args.effort,
        "prompt_version": PROMPT_VERSION if args.method == LLM else None,
        "prompt_hash": sorted({c["prompt_hash"] for c in ok if c["prompt_hash"]}),   # 기록이 붙은 변경과 안 붙은 변경은 해시가 다르다
        "signals": list(SIGNALS), "materials": list(enabled.names()), "past": "시간 순서, 회차마다 따로",
        "repeat": args.repeat, "days": len(days), "scenarios": len(judged), "chunk_tokens": split.CHUNK_TOKENS,
        # 조각 계획 (규칙 방식에서도 센다): 조각 수, 조각 수 상한 때문에 못 본 행
        "planned_chunks": sum(c["planned_chunks"] for c in calls), "omitted_changes": sum(c["omitted_changes"] for c in calls),
        "status_counts": dict(Counter(c["status"] for c in calls)),
        "failed": sorted({c["scenario"] for c in calls if c["status"] == API_ERROR}),
        "input_errors": input_errors, "private_skipped": private, "minor_skipped": dict(minor),
        "records": {k: dict(Counter(r.decision.action for _, r in stream)) for k, stream in streams.items()},
        "calls_with_past": f"{len(with_past)}/{len(calls)}",
        "past_team_slots": sum(c["past_teams"] for c in calls),
        "latency_ms_mean": round(statistics.mean(c["latency_ms"] for c in ok)) if ok else None,
        "tokens": {"input": sum(c["input_tokens"] for c in ok), "output": sum(c["output_tokens"] for c in ok)},
        "metrics": metrics(pairs),
        "metrics_by_set": {name: metrics([p for p in pairs if p["set"] == name]) for name in sorted({p["set"] for p in pairs})},
        "metrics_by_half": half_scores(pairs, judged),
        "consistency": consistency(pairs) if args.repeat > 1 else None,
        **breakdown(pairs),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("metrics", "metrics_by_half", "records", "calls_with_past", "planned_chunks", "omitted_changes",
                                               "status_counts", "failed", "input_errors", "prompt_hash")},
                     ensure_ascii=False, indent=2))
    return 0 if not input_errors and not summary["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
