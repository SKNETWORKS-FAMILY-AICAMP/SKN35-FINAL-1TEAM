"""4단계 설정 비교: 기준 설정(실행 여러 개)과 후보 설정(실행 여러 개)을 같은 쌍에서 비교한다 (계획서 9장 '설정 비교').

    PYTHONPATH=. uv run python tools/compare_configs.py --base <실행>... --cand <실행>...

- 회차별 재현율·정밀도 평균(범위), 쌍마다 다수결로 갈린 쌍(새로 맞힘 / 새로 틀림),
- 그룹 단위 부트스트랩(1,000번, 실행·회차의 TP·FP·FN 합산)으로 낸 차이의 95% 구간,
- 놓침의 확신도 분포('없음·높음' 수)를 낸다.
"""
import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path


def load(runs: list[str]) -> tuple[dict, int]:
    """(변경, 팀) → 쌍 정보 + 판정 목록(실행·회차 전부). 회차 수도 돌려준다."""
    pairs: dict[tuple, dict] = {}
    for i, run in enumerate(runs):
        for line in (Path(run) / "pairs.jsonl").read_text(encoding="utf-8").splitlines():
            p = json.loads(line)
            e = pairs.setdefault((p["scenario"], p["team"]), {**p, "by_rep": {}})
            e["by_rep"][(i, p["repeat"])] = (p["pred"], p["confidence"])
    reps = sorted(next(iter(pairs.values()))["by_rep"])  # 회차 순서를 모든 쌍에서 같게 맞춘다
    for e in pairs.values():
        assert sorted(e["by_rep"]) == reps, f"회차가 빠진 쌍: {e['scenario']} {e['team']}"
        e["preds"] = [e["by_rep"][r][0] for r in reps]
        e["confs"] = [e["by_rep"][r] for r in reps]
    return pairs, len(reps)


def rp(tp, fp, fn):
    return tp / (tp + fn) if tp + fn else 0.0, tp / (tp + fp) if tp + fp else 0.0


def counts(pairs, keys):
    tp = fp = fn = 0
    for k in keys:
        p = pairs[k]
        for pred in p["preds"]:
            tp += p["label"] and pred
            fp += pred and not p["label"]
            fn += p["label"] and not pred
    return tp, fp, fn


def per_run(pairs, n):
    out = []
    for i in range(n):
        tp = sum(p["label"] and p["preds"][i] for p in pairs.values())
        fp = sum(p["preds"][i] and not p["label"] for p in pairs.values())
        fn = sum(p["label"] and not p["preds"][i] for p in pairs.values())
        out.append(rp(tp, fp, fn))
    return out


def majority(p):
    return sum(p["preds"]) * 2 > len(p["preds"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", nargs="+", required=True)
    ap.add_argument("--cand", nargs="+", required=True)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    base, nb = load(a.base)
    cand, nc = load(a.cand)
    keys = sorted(base.keys() & cand.keys())
    assert len(keys) == len(base) == len(cand), f"쌍이 다름: 기준 {len(base)}, 후보 {len(cand)}, 공통 {len(keys)}"

    for name, pairs, n in (("기준", base, nb), ("후보", cand, nc)):
        runs = per_run(pairs, n)
        r = [x[0] for x in runs]
        pr = [x[1] for x in runs]
        fns = Counter(c for p in pairs.values() if p["label"] for pred, c in p["confs"] if not pred)
        print(f"{name} ({n}회): 재현율 {sum(r)/n:.3f} ({min(r):.3f}~{max(r):.3f}) / 정밀도 {sum(pr)/n:.3f} ({min(pr):.3f}~{max(pr):.3f})"
              f" | 회차별 {[f'{x:.3f}/{y:.3f}' for x, y in runs]} | 놓침 확신도(회차 합) {dict(fns)}")

    groups = defaultdict(list)
    for k in keys:
        groups[base[k]["group"]].append(k)
    gl = list(groups.values())
    rnd = random.Random(a.seed)
    dr, dp = [], []
    for _ in range(1000):
        sample = [k for g in (rnd.choice(gl) for _ in gl) for k in g]
        rb, pb = rp(*counts(base, sample))
        rc, pc = rp(*counts(cand, sample))
        dr.append(rc - rb)
        dp.append(pc - pb)
    rb, pb = rp(*counts(base, keys))
    rc, pc = rp(*counts(cand, keys))
    q = lambda v: (sorted(v)[25], sorted(v)[974])
    print(f"차이 (후보 − 기준, 합산): 재현율 {100*(rc-rb):+.1f}%p [{100*q(dr)[0]:+.1f} ~ {100*q(dr)[1]:+.1f}], "
          f"정밀도 {100*(pc-pb):+.1f}%p [{100*q(dp)[0]:+.1f} ~ {100*q(dp)[1]:+.1f}]  ({len(gl)}그룹)")

    print("\n다수결이 갈린 쌍: 변경 | 팀 | 정답 | 기준 판정들 | 후보 판정들 | 후보 확신도 | 후보 이유(마지막)")
    rows = defaultdict(list)
    for k in keys:
        mb, mc = majority(base[k]), majority(cand[k])
        if mb == mc:
            continue
        label = base[k]["label"]
        kind = ("새로 맞힘" if mc == label else "새로 틀림") + (" (놓침 쪽)" if label else " (과잉 쪽)")
        rows[kind].append(k)
    for kind in ("새로 맞힘 (놓침 쪽)", "새로 틀림 (놓침 쪽)", "새로 맞힘 (과잉 쪽)", "새로 틀림 (과잉 쪽)"):
        print(f"\n## {kind}: {len(rows[kind])}")
        for k in rows[kind]:
            c = cand[k]
            print(f"- {k[0]} | {k[1]} | {'있음' if c['label'] else '없음'} | {base[k]['preds']} | {c['preds']} | "
                  f"{[x[1] for x in c['confs']]} | {c['reason'][:110]}")


if __name__ == "__main__":
    main()
