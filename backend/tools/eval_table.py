"""eval_runs 실행 폴더들의 summary.json → 비교표(마크다운). 팀 공유용 결과표에 붙여 넣는다.

    PYTHONPATH=. uv run python tools/eval_table.py tools/eval_runs/20261214_142546_A_rule_d2 tools/eval_runs/...

방식(규칙·메타데이터·ML·LLM)과 상관없이 summary.json의 같은 칸을 읽으므로, 새 방식도 같은 칸으로 저장하면 그대로 붙는다.
"""

import json
import sys
from pathlib import Path


def setting(s: dict) -> str:
    if s["method"] == "rule":
        hub = f", 허브 {s['hub_min_refs']}+ 경유 금지" if s.get("hub_min_refs") else ""
        return f"규칙 (엔티티 또는 거리 {s['rule_distance']} 이내{hub})"
    if s["method"] == "all":
        return "전체 발송"
    return f"LLM {s['model']} / {s['effort']}"


def f2(m: dict) -> float | None:
    """재현율에 무게를 둔 F (운영 기준 ③). summary에는 F1까지만 있어 TP·FP·FN으로 계산한다."""
    denom = 5 * m["tp"] + 4 * m["fn"] + m["fp"]
    return round(5 * m["tp"] / denom, 4) if denom else None


def row(project: str, name: str, m: dict, q: dict, p50, run: str) -> str:
    return (f"| {project} | {name} | {m['pairs']} | {m['recall']} | {m['precision']} | {f2(m)} "
            f"| {q['recall']} / {q['precision']} | {m['tp']} / {m['fp']} / {m['fn']} "
            f"| {p50 if p50 is not None else '—'} | `{run}` |")


def rows(s: dict, run: str) -> list[str]:
    p50 = s["latency_ms"]["p50"] if s["method"] == "llm" else None
    out = [row(s["project"], setting(s), s["metrics"]["all"], s["no_qa"], p50, run)]
    meta = s.get("meta_majority")   # 라벨만 써서 방식과 상관없이 같은 값. 실행마다 붙어 있다
    if meta:
        name = f"메타데이터 다수결 (참고, 그룹 {meta['folds']}겹 교차검증, 대체 답 {meta['fallback_rate']:.0%})"
        out.append(row(s["project"], name, meta["metrics"]["all"], meta["no_qa"], None, run))
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")   # Windows 콘솔 기본(cp949)으로는 '—'를 못 쓴다
    print("| 프로젝트 | 방식·설정 | 쌍 | 재현율 | 정밀도 | F2 | QA 제외 재현율 / 정밀도 | TP / FP / FN | p50(ms) | 실행 폴더 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for run in sys.argv[1:]:
        path = Path(run)
        print("\n".join(rows(json.loads((path / "summary.json").read_text(encoding="utf-8")), path.name)))


if __name__ == "__main__":
    main()
