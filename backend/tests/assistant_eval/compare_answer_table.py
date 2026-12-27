"""답변 생성 단계 비교표: 모델 × 프로젝트(A/B) 행, 문항 단위 부트스트랩 95% 구간, PNG 한 장.

사용:
  python tests/assistant_eval/compare_answer_table.py --out storage/rag_cmp_full_20261222 \\
      --patch storage/rag_cmp_answer_fix_20261222
--patch 폴더의 answerx-* 결과가 --out 폴더의 같은 이름 결과를 대신한다(보강 문항을 고쳐 다시 평가했을 때).
PNG에는 matplotlib이 필요하다(프로젝트 의존성 아님): uv run --with matplotlib python ...
결과: <out>/answer_metrics.json, <out>/answer_metrics_table.png
"""

from __future__ import annotations

import argparse
import collections
import json
import random
from pathlib import Path

from analyze_model_compare_projects import project_of
from compare_llm_models import load_rows, usage_metrics

MODELS = {"luna-medium": "gpt-6-luna medium", "terra-medium": "gpt-6.1-terra medium", "sol-medium": "gpt-6.2-sol medium"}
BOOT = 2000


def _judge(row):
    return row["judgement"]


def _answered(row):
    return not row.get("insufficient")


# 지표별 (분자, 분모). None이면 그 행은 이 지표에서 제외한다. 값은 compare_llm_models.stage_metrics와 같은 정의.
METRICS = {
    "correct": lambda r: (float(_judge(r)["correctness"] == "correct"), 1),
    "faithful": lambda r: (float(bool(_judge(r).get("faithful"))), 1) if _answered(r) else None,
    "accuracy": lambda r: (float(bool(_judge(r)["citation_supported"])), 1) if _judge(r).get("citation_supported") is not None else None,
    "relevant": lambda r: (float(bool(_judge(r)["relevant"])), 1),
    "halluc": lambda r: (float(bool(_judge(r)["unsupported"])), 1),
    # 대용 지표: 주장 정밀도 = 근거 있는 주장 / 전체 사실 주장, 재현율 = 핵심 사실을 빠짐없이 답한 비율
    "precision": lambda r: (_judge(r)["factual_claims"] - min(len(_judge(r)["unsupported"]), _judge(r)["factual_claims"]),
                            _judge(r)["factual_claims"]) if _answered(r) else None,
    "recall": lambda r: (float(bool(_judge(r)["complete"])), 1),
}


def _ratio(cases):
    num = sum(a for case in cases for a, _ in case)
    den = sum(b for case in cases for _, b in case)
    return num / den if den else None


def estimate(items, key, rng):
    by_case = collections.defaultdict(list)
    for row in items:
        value = METRICS[key](row)
        if value:
            by_case[row["case_id"]].append(value)
    cases = list(by_case.values())
    boots = sorted(x for x in (_ratio([rng.choice(cases) for _ in cases]) for _ in range(BOOT)) if x is not None)
    return _ratio(cases), boots[int(.025 * len(boots))], boots[int(.975 * len(boots)) - 1]


def load(out: Path, patch: Path | None):
    rows = [r for r in load_rows(out / "runs.jsonl") if r["stage"] == "answer"]
    if patch:
        fixed = [r for r in load_rows(patch / "runs.jsonl") if r["stage"] == "answer"]
        rows = [r for r in rows if not r["case_id"].startswith("answerx-")] + fixed
    return [r for r in rows if r["status"] == "ok" and r.get("judgement") and r["model"] in MODELS]


def compute(out: Path, patch: Path | None) -> dict:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    baseline = json.loads(Path(manifest["baseline"]).read_text(encoding="utf-8"))
    rng, result = random.Random(11), {}
    rows = load(out, patch)
    for model in MODELS:
        for project in "AB":
            items = [r for r in rows if r["model"] == model and project_of(r, baseline) == project]
            repeats = [sum(_judge(r)["correctness"] == "correct" for r in items if r["repeat"] == k) /
                       max(1, sum(1 for r in items if r["repeat"] == k)) for k in sorted({r["repeat"] for r in items})]
            labels = collections.defaultdict(set)
            for r in items:
                labels[r["case_id"]].add(_judge(r)["correctness"])
            seconds = sorted(r["seconds"] for r in items)
            costs = [usage_metrics(r.get("calls", []), manifest["prices"])["cost_usd"] for r in items]
            result[f"{model}/{project}"] = {
                "n_cases": len(labels), "est": {key: estimate(items, key, rng) for key in METRICS},
                "repeat_range": [min(repeats), max(repeats)], "agreement": sum(len(v) == 1 for v in labels.values()) / len(labels),
                "p50": seconds[len(seconds) // 2], "p95": seconds[int(.95 * len(seconds))],
                "cost_per_1000": sum(costs) / len(costs) * 1000}
    return result


COLUMNS = [("correct", "Correctness\n답변 정확도 ↑ (95% 구간)"), ("faithful", "Faithfulness\n충실도 ↑ (95% 구간)"),
           ("accuracy", "Accuracy\n출처 정확도 ↑ (95% 구간)"), ("relevant", "Relevance\n관련성 ↑"),
           ("halluc", "Hallucination\n환각률 ↓ (95% 구간)"), ("precision", "Precision\n주장 정밀도 ↑ (95% 구간)"),
           ("recall", "Recall\n핵심 재현율 ↑ (95% 구간)")]


def render(result: dict, path: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = ["Malgun Gothic", "AppleGothic", "NanumGothic", "sans-serif"]
    plt.rcParams["axes.unicode_minus"] = False
    head = ["모델", "프로젝트"] + [label for _, label in COLUMNS] + ["회차별\nCorrectness ↑", "일치율 ↑", "Latency\np50 / p95 ↓", "Cost\n1,000건당 ↓"]
    rows = []
    for model, name in MODELS.items():
        for project in "AB":
            x = result[f"{model}/{project}"]
            cells = [f"{x['est'][k][0]:.3f}" if k == "relevant" else f"{x['est'][k][0]:.3f} [{x['est'][k][1]:.3f}, {x['est'][k][2]:.3f}]"
                     for k, _ in COLUMNS]
            rows.append([name if project == "A" else "", project, *cells, f"{x['repeat_range'][0]:.3f}~{x['repeat_range'][1]:.3f}",
                         f"{x['agreement']:.3f}", f"{x['p50']:.1f}초 / {x['p95']:.1f}초", f"약 ${x['cost_per_1000']:.2f}"])
    bg, header, fg, green = "#1f2328", "#2d333b", "#e6edf3", "#7ee787"
    fig, ax = plt.subplots(figsize=(21, 3.9), dpi=150)
    ax.axis("off")
    table = ax.table(cellText=rows, colLabels=head, loc="upper center", cellLoc="center",
                     colWidths=[.095, .04, .1, .09, .1, .05, .09, .09, .09, .07, .045, .075, .065])
    table.auto_set_font_size(False)
    table.set_fontsize(9.5)
    table.scale(1, 2.1)
    for (r, c), cell in table.get_celld().items():
        cell.set_edgecolor("#3d444d")
        cell.set_facecolor(header if r == 0 else bg)
        cell.get_text().set_color(fg)
        if r == 0:
            cell.get_text().set_fontweight("bold")
            cell.set_height(cell.get_height() * 1.4)
        if c == 0 and r:
            cell.get_text().set_ha("left")
            cell.visible_edges = "LRT" if r % 2 else "LRB"

    def mark(row, col):
        table[row, col].get_text().set_fontweight("bold")
        table[row, col].get_text().set_color(green)

    for p, project in enumerate("AB"):
        lines = {model: 1 + 2 * i + p for i, model in enumerate(MODELS)}
        for col, (key, _) in enumerate(COLUMNS, 2):
            if key == "relevant":
                continue
            values = {m: result[f"{m}/{project}"]["est"][key][0] for m in MODELS}
            best = (min if key == "halluc" else max)(values.values())
            for m, v in values.items():
                if v == best:
                    mark(lines[m], col)
        costs = {m: result[f"{m}/{project}"]["cost_per_1000"] for m in MODELS}
        for m, v in costs.items():
            if v == min(costs.values()):
                mark(lines[m], 12)
    fig.patch.set_facecolor(bg)
    cases = {p: result[f"luna-medium/{p}"]["n_cases"] for p in "AB"}
    fig.text(.5, .95, "답변 생성 단계 · 모델 × 프로젝트(A/B) RAG 평가지표 (3회 반복)", ha="center", color=fg, fontsize=13, fontweight="bold")
    fig.text(.5, .03, f"95% 구간 = 문항 단위 부트스트랩(A {cases['A']}문항, B {cases['B']}문항). ↑ = 높을수록 좋음, ↓ = 낮을수록 좋음. 초록 굵은 글씨 = 프로젝트 내 최고(환각률·비용은 최저). "
             "일치율 = 3회 반복에서 정답 판정이 모두 같았던 문항 비율.\nAccuracy = 각 [n] 인용이 근거로 뒷받침되는 비율. Precision = 근거 있는 주장의 비율, "
             "Recall = 핵심 사실을 빠짐없이 답한 비율(답변 생성용 대용 지표). 채점: gpt-6.1-terra(LLM). 비용은 후보 모델 호출만.",
             ha="center", color="#9198a1", fontsize=8.5)
    plt.subplots_adjust(top=.88, bottom=.12, left=.005, right=.995)
    fig.savefig(path, facecolor=bg, bbox_inches="tight", pad_inches=.3)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--patch", type=Path, help="answerx-* 결과를 대신할 폴더")
    parser.add_argument("--no-image", action="store_true")
    args = parser.parse_args()
    result = compute(args.out, args.patch)
    (args.out / "answer_metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    for key, value in result.items():
        print(key, value["n_cases"], {k: round(v[0], 3) for k, v in value["est"].items()}, round(value["agreement"], 3), round(value["cost_per_1000"], 2))
    if not args.no_image:
        render(result, args.out / "answer_metrics_table.png")


if __name__ == "__main__":
    main()
