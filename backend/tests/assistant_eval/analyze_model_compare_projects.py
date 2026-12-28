"""Produce A/B-specific comparison tables from a completed model comparison run."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from compare_llm_models import REPORT_COLUMNS, display, stage_metrics, usage_metrics


def project_of(row: dict, baseline: list[dict]) -> str:
    if row.get("project"):
        return row["project"]
    if row["stage"] == "grounding":
        if row["case_id"].startswith("historical-"):
            index = int(row["case_id"].split("-")[-1]) - 1
            return baseline[index]["project"]
        if row.get("source") == "controlled":
            # The explicit controlled fixtures are derived from A's commerce policies
            # or B's procurement/partner/lead-time policies, respectively.
            return "B" if row["question"] in ("구매", "협력사", "리드타임") else "A"
    return "미지정"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    baseline = json.loads(Path(manifest["baseline"]).read_text(encoding="utf-8"))
    prices = manifest.get("prices", {})
    rows = json.loads((out / "results.json").read_text(encoding="utf-8"))
    grouped = {}
    for row in rows:
        project = project_of(row, baseline)
        row["model_usage"] = usage_metrics(row.get("calls", []), prices)
        grouped.setdefault((row["stage"], row["model"], project), []).append(row)
    summary = []
    for (stage, model, project), items in sorted(grouped.items()):
        metrics = stage_metrics(stage, items)
        summary.append({"stage": stage, "model": model, "project": project, **metrics})
        if stage == "grounding":
            for source in sorted({row.get("source", "unknown") for row in items}):
                subset = [row for row in items if row.get("source") == source]
                summary.append({"stage": "grounding_" + source, "model": model, "project": project, **stage_metrics(stage, subset)})
    (out / "project_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    flat = [{key: value for key, value in row.items() if not isinstance(value, (dict, list))} for row in summary]
    keys = list(dict.fromkeys(key for row in flat for key in row))
    with (out / "project_summary.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, keys)
        writer.writeheader()
        writer.writerows(flat)
    lines = ["# A/B 프로젝트별 LLM 성능 비교", "", "비율은 0~1. N/A는 미측정 또는 기능 미지원.",
             "의도 미지정 공통 문항의 결과는 별도로 집계. 검증용 통제 사례와 과거 채점 사례도 구분.", ""]
    common = ("attempted", "ok", "errors", "partial", "skipped", "unsupported", "p50_seconds", "p95_seconds",
              "completion_rate", "input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "cost_per_1000_usd")
    for stage in ("intent", "split", "answer", "grounding", "grounding_controlled", "grounding_previous_llm_judge"):
        for project in ("A", "B", "미지정"):
            records = [row for row in summary if row["stage"] == stage and row["project"] == project]
            if not records:
                continue
            lines.extend([f"## {stage} — {project}", "", "| 지표 | " + " | ".join(row["model"] for row in records) + " |",
                          "|---|" + "---:|" * len(records)])
            for key in (*common, *REPORT_COLUMNS["grounding" if stage.startswith("grounding") else stage]):
                lines.append("| " + key + " | " + " | ".join(display(row.get(key)) for row in records) + " |")
            lines.append("")
    (out / "project_report.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
