"""3단계 B 확인 집계: 반복 실행 결과를 부분집합별로 채점하고, 두 실행(엑셀 diff ↔ 파이프라인 diff)의 판정이 갈린 쌍을 뽑는다.

    PYTHONPATH=. uv run python tools/compare_runs.py <실행 폴더> [<비교할 실행 폴더>]

- 회차별 점수의 평균(범위)와, 쌍마다 다수결(반복의 절반 넘게 '있음')로 낸 점수를 같이 낸다.
- 뒤집힘 = 같은 실행 안에서 회차끼리 판정이 갈린 쌍.
- 그룹 ID가 G-X-로 시작하면 A와 B에 걸친 그룹이다(테스트계획 2장 ① '3단계 B 확인 해석').
- 두 번째 폴더를 주면 다수결 판정이 갈린 (변경, 팀) 쌍과, 그 쌍이 각 실행 안에서 뒤집혔는지를 적는다.
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

SUBSETS = {
    "전체": lambda p: True,
    "시나리오(기존+보강)": lambda p: p["set"] in ("기존", "보강"),
    "  기존": lambda p: p["set"] == "기존",
    "  보강": lambda p: p["set"] == "보강",
    "실제 변경": lambda p: p["set"] == "실제",
    "A와 그룹 겹침": lambda p: p["group"].startswith("G-X-"),
    "A와 그룹 안 겹침": lambda p: not p["group"].startswith("G-X-"),
    "QA 제외": lambda p: p["team"] != "QA",
    "경계": lambda p: p["boundary"],
    "경계 아님": lambda p: not p["boundary"],
}


def load(run: Path) -> tuple[dict, int]:
    """(변경, 팀) → 쌍 정보 + 회차별 판정 목록."""
    pairs: dict[tuple, dict] = {}
    repeats = set()
    for line in (run / "pairs.jsonl").read_text(encoding="utf-8").splitlines():
        p = json.loads(line)
        key = (p["scenario"], p["team"])
        pairs.setdefault(key, {**p, "preds": {}})["preds"][p["repeat"]] = p["pred"]
        repeats.add(p["repeat"])
    return pairs, len(repeats)


def score(items: list[tuple[bool, bool]]) -> dict:
    tp = sum(l and p for l, p in items)
    fp = sum(p and not l for l, p in items)
    fn = sum(l and not p for l, p in items)
    tn = len(items) - tp - fp - fn
    r = tp / (tp + fn) if tp + fn else None
    pr = tp / (tp + fp) if tp + fp else None
    f2 = 5 * pr * r / (4 * pr + r) if r and pr else None
    f1 = 2 * pr * r / (pr + r) if r and pr else None
    return {"n": len(items), "tp": tp, "fp": fp, "fn": fn, "tn": tn, "recall": r, "precision": pr, "f2": f2, "f1": f1}


def majority(p: dict) -> bool:
    return sum(p["preds"].values()) * 2 > len(p["preds"])


def fmt(x) -> str:
    return "—" if x is None else f"{x:.3f}"


def report(pairs: dict, n_rep: int) -> None:
    print("| 구분 | 쌍 (있음) | 재현율 평균 (범위) | 정밀도 평균 (범위) | F2 평균 | F1 평균 | 다수결 재현율 / 정밀도 / F2 | 다수결 TP/FP/FN/TN | 뒤집힌 쌍 | 매번 놓침 / 매번 과잉 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for name, keep in SUBSETS.items():
        sel = [p for p in pairs.values() if keep(p)]
        if not sel:
            continue
        per = [score([(p["label"], p["preds"][k]) for p in sel if k in p["preds"]]) for k in range(n_rep)]
        def agg(key):
            v = [s[key] for s in per if s[key] is not None]
            return f"{sum(v)/len(v):.3f} ({min(v):.3f}~{max(v):.3f})" if v else "—"
        f2s = [s["f2"] for s in per if s["f2"] is not None]
        f1s = [s["f1"] for s in per if s["f1"] is not None]
        always_fn = sum(p["label"] and not any(p["preds"].values()) for p in sel)
        always_fp = sum(not p["label"] and all(p["preds"].values()) for p in sel)
        m = score([(p["label"], majority(p)) for p in sel])
        flips = sum(len(set(p["preds"].values())) > 1 for p in sel)
        pos = sum(p["label"] for p in sel)
        print(f"| {name} | {len(sel)} ({pos}) | {agg('recall')} | {agg('precision')} | "
              f"{(sum(f2s)/len(f2s)) if f2s else 0:.3f} | {(sum(f1s)/len(f1s)) if f1s else 0:.3f} | {fmt(m['recall'])} / {fmt(m['precision'])} / {fmt(m['f2'])} | "
              f"{m['tp']}/{m['fp']}/{m['fn']}/{m['tn']} | {flips} ({flips/len(sel):.1%}) | {always_fn} / {always_fp} |")
    by_team = defaultdict(list)
    for p in pairs.values():
        by_team[p["team"]].append((p["label"], majority(p)))
    print("\n| 팀 (다수결) | 쌍 (있음) | 재현율 | 정밀도 | TP/FP/FN |")
    print("|---|---|---|---|---|")
    for team, items in sorted(by_team.items()):
        s = score(items)
        print(f"| {team} | {s['n']} ({s['tp']+s['fn']}) | {fmt(s['recall'])} | {fmt(s['precision'])} | {s['tp']}/{s['fp']}/{s['fn']} |")
    by_kind = defaultdict(list)
    for p in pairs.values():
        by_kind[p["kind"]].append((p["label"], majority(p)))
    print("\n| 유형 (다수결) | 쌍 (있음) | 놓침 | 과잉 |")
    print("|---|---|---|---|")
    for kind, items in sorted(by_kind.items()):
        s = score(items)
        print(f"| {kind} | {s['n']} ({s['tp']+s['fn']}) | {s['fn']}/{s['tp']+s['fn']} | {s['fp']}/{s['fp']+s['tn']} |")
    print("\n놓침(다수결) 목록: 변경 | 팀 | 회차별 판정 | 경계 | 확신도 | 이유")
    for (sc, team), p in sorted(pairs.items()):
        if p["label"] and not majority(p):
            print(f"- {sc} | {team} | {p['preds']} | {p['boundary']} | {p['confidence']} | {p['reason'][:120]}")


def compare(a: dict, b: dict) -> None:
    common = a.keys() & b.keys()
    only = (a.keys() ^ b.keys())
    print(f"\n## 두 실행 비교: 공통 쌍 {len(common)}, 한쪽에만 있는 쌍 {len(only)} {sorted(only)[:10]}")
    rows = []
    for key in sorted(common):
        ma, mb = majority(a[key]), majority(b[key])
        if ma != mb:
            fa = len(set(a[key]["preds"].values())) > 1
            fb = len(set(b[key]["preds"].values())) > 1
            rows.append((key, a[key]["label"], ma, mb, a[key]["preds"], b[key]["preds"], fa or fb))
    print(f"다수결 판정이 갈린 쌍: {len(rows)} (어느 한쪽 실행 안에서도 뒤집힌 쌍 {sum(r[-1] for r in rows)})")
    print("| 변경 | 팀 | 정답 | 앞 실행 | 뒤 실행 | 앞 회차 | 뒤 회차 | 실행 안 뒤집힘 |")
    print("|---|---|---|---|---|---|---|---|")
    for (sc, team), label, ma, mb, pa, pb, flip in rows:
        o = lambda x: "있음" if x else "없음"
        print(f"| {sc} | {team} | {o(label)} | {o(ma)} | {o(mb)} | {list(pa.values())} | {list(pb.values())} | {'예' if flip else '아니오'} |")


def main() -> None:
    runs = [Path(a) for a in sys.argv[1:]]
    loaded = [load(r) for r in runs]
    for run, (pairs, n) in zip(runs, loaded):
        print(f"\n# {run.name} (반복 {n}회)\n")
        report(pairs, n)
    if len(loaded) == 2:
        compare(loaded[0][0], loaded[1][0])


if __name__ == "__main__":
    main()
