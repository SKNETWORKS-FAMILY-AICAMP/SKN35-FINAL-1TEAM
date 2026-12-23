"""모델 비교 결과(runs.jsonl)의 보완 집계: 반복 일치율, 모델 간 쌍체 95% 신뢰구간, 프로젝트 A/B별 핵심 점수·비용·시간.

사용: python tests/assistant_eval/compare_report_extra.py --out storage/rag_cmp_full_20261222
기존 report.md의 지표를 대체하지 않고 부족한 부분만 채운다. 결과: <out>/extra_report.md, extra_summary.json
"""

from __future__ import annotations

import argparse
import itertools
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

from analyze_model_compare_projects import project_of
from compare_llm_models import load_rows, usage_metrics

BOOT = 2000


def score(row: dict) -> dict:
    """행 하나의 핵심 점수들 (없으면 키 생략). 점수는 0/1."""
    stage, ok = row["stage"], row["status"] in ("ok", "partial")
    if stage == "intent":
        return {"correct": float(ok and row.get("prediction") in row["gold_intents"])}
    if stage == "grounding":
        right = ok and row.get("supported") == row["gold_supported"]
        out = {"correct": float(right)}
        if not row["gold_supported"]:
            out["false_accept"] = float(ok and row.get("supported") is True)
        return out
    if stage == "split":
        out = {}
        if "needs_split_correct" in row:  # Decisions
            out["needs_split_correct"] = row["needs_split_correct"]
        metrics = row.get("metrics") or {}
        for key in ("all_evidence@5", "recall@5", "needs_split_correct", "meaning_preserved"):
            if key in metrics and metrics[key] is not None:
                out[key] = float(metrics[key])
        return out
    if stage == "answer" and row["status"] == "ok" and isinstance(row.get("judgement"), dict):
        judged = row["judgement"]
        return {"correct_or_partial": float(judged["correctness"] in ("correct", "partial")),
                "correct": float(judged["correctness"] == "correct"),
                "faithful": float(bool(judged["faithful"]))}
    return {}


def signature(row: dict):
    stage = row["stage"]
    if stage == "intent":
        return row.get("prediction")
    if stage == "grounding":
        return row.get("supported")
    if stage == "answer":
        return (row.get("judgement") or {}).get("correctness") if row["status"] == "ok" else None
    if stage == "split":
        if "prediction" in row:
            return json.dumps(row["prediction"], sort_keys=True)
        return json.dumps(sorted((p.get("question"), p.get("scope")) for p in row.get("parts") or []), ensure_ascii=False)


def mean(values):
    return sum(values) / len(values) if values else None


def percentile(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))] if values else None


def paired_ci(a: dict, b: dict, rng: random.Random):
    """a, b: {case_id: 반복 평균 점수}. 같은 문항끼리 차이(a-b)의 95% 부트스트랩 구간."""
    ids = sorted(set(a) & set(b))
    if len(ids) < 5:
        return None
    diffs = [a[i] - b[i] for i in ids]
    boots = sorted(mean([rng.choice(diffs) for _ in ids]) for _ in range(BOOT))
    return mean(diffs), boots[int(0.025 * BOOT)], boots[int(0.975 * BOOT)], len(ids)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((args.out / "manifest.json").read_text(encoding="utf-8"))
    prices = manifest["prices"]
    baseline = json.loads(Path(manifest["baseline"]).read_text(encoding="utf-8"))
    rows = load_rows(args.out / "runs.jsonl")
    for row in rows:
        row["_project"] = project_of(row, baseline)
        row["_scores"] = score(row)
        row["_cost"] = usage_metrics(row.get("calls", []), prices)["cost_usd"]

    groups = defaultdict(list)
    for row in rows:
        groups[row["stage"], row["model"]].append(row)

    summary, lines = {}, ["# 보완 집계 (반복 일치율 · 쌍체 신뢰구간 · A/B)", "",
                          "점수는 0~1. N/A는 해당 모델이 그 과제를 지원하지 않음. 비용은 후보 모델 호출만(채점 LLM 제외).", ""]

    # 1) 반복 일치율 + A/B 별 핵심 점수
    for stage in ("intent", "split", "answer", "grounding"):
        models = sorted({m for s, m in groups if s == stage})
        if not models:
            continue
        lines += [f"## {stage}", ""]
        metric_keys = sorted({k for m in models for r in groups[stage, m] for k in r["_scores"]})
        header = ["모델", "시도", "반복 일치율"] + [f"{k} (전체/A/B)" for k in metric_keys] + ["p50(s)", "p95(s)", "$ / 1000건 (전체/A/B)"]
        lines += ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        for model in models:
            items = groups[stage, model]
            by_case = defaultdict(list)
            for row in items:
                by_case[row["case_id"]].append(signature(row))
            multi = [sigs for sigs in by_case.values() if len(sigs) > 1]
            consistency = mean([float(len(set(map(str, sigs))) == 1) for sigs in multi]) if multi else None
            cells, store = [], {"consistency": consistency}
            for key in metric_keys:
                parts = {}
                for label, subset in (("all", items), ("A", [r for r in items if r["_project"] == "A"]),
                                      ("B", [r for r in items if r["_project"] == "B"])):
                    parts[label] = mean([r["_scores"][key] for r in subset if key in r["_scores"]])
                store[key] = parts
                cells.append(" / ".join("N/A" if parts[k] is None else f"{parts[k]:.3f}" for k in ("all", "A", "B")))
            secs = [r["seconds"] for r in items if r["status"] in ("ok", "partial")]
            costs = {}
            for label in ("all", "A", "B"):
                subset = [r for r in items if label == "all" or r["_project"] == label]
                known = [r["_cost"] for r in subset if r["_cost"] is not None and r["status"] in ("ok", "partial")]
                costs[label] = mean(known) * 1000 if known else None
            store.update(p50=percentile(secs, .5), p95=percentile(secs, .95), cost_per_1000=costs, n=len(items))
            summary[f"{stage}/{model}"] = store
            fmt = lambda v: "N/A" if v is None else f"{v:.3f}"
            lines.append("| " + " | ".join([model, str(len(items)), fmt(consistency), *cells, fmt(store["p50"]), fmt(store["p95"]),
                                              " / ".join("N/A" if costs[k] is None else f"{costs[k]:.3f}" for k in ("all", "A", "B"))]) + " |")
        lines.append("")

    # 2) 쌍체 95% 신뢰구간 (문항별 반복 평균의 차이, 부트스트랩)
    rng = random.Random(7)
    lines += ["## 모델 간 쌍체 차이 (왼쪽 − 오른쪽, 95% 부트스트랩 구간)", "",
              "구간이 0을 포함하면 이 문항 수로는 차이가 있다고 말하기 어렵습니다.", "",
              "| 단계 | 지표 | 비교 | 차이 | 95% 구간 | 공통 문항 |", "|---|---|---|---:|---|---:|"]
    primary = {"intent": ("correct",), "grounding": ("correct", "false_accept"),
               "split": ("all_evidence@5", "recall@5"), "answer": ("correct_or_partial", "faithful")}
    for stage, keys in primary.items():
        models = sorted({m for s, m in groups if s == stage})
        for key in keys:
            per_model = {}
            for model in models:
                cases = defaultdict(list)
                for row in groups[stage, model]:
                    if key in row["_scores"]:
                        cases[row["case_id"]].append(row["_scores"][key])
                if cases:
                    per_model[model] = {c: mean(v) for c, v in cases.items()}
            for first, second in itertools.combinations(per_model, 2):
                result = paired_ci(per_model[first], per_model[second], rng)
                if result:
                    diff, low, high, n = result
                    sig = " ★" if low > 0 or high < 0 else ""
                    lines.append(f"| {stage} | {key} | {first} − {second} | {diff:+.3f} | [{low:+.3f}, {high:+.3f}]{sig} | {n} |")
                    summary.setdefault("paired", []).append({"stage": stage, "metric": key, "pair": [first, second],
                                                             "diff": diff, "low": low, "high": high, "n": n})
    lines += ["", "★ = 구간이 0을 포함하지 않음.", ""]
    (args.out / "extra_report.md").write_text("\n".join(lines), encoding="utf-8")
    (args.out / "extra_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
