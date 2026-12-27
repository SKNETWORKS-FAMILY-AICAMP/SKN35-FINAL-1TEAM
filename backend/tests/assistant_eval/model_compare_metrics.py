"""Pure metrics shared by the four-stage chatbot model comparison."""

from __future__ import annotations

import math
import statistics
from collections import Counter


def ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def mean(values) -> float | None:
    values = [value for value in values if value is not None]
    return statistics.mean(values) if values else None


def retrieval_metrics(ranks: list[int | None], relevance: list[int], relevant_count: int) -> dict:
    """Recall uses gold evidence groups; precision and binary nDCG use unique chunks."""
    result = {}
    first = min((rank for rank in ranks if rank is not None), default=None)
    for k in (1, 3, 5):
        found = sum(rank is not None and rank <= k for rank in ranks)
        result[f"hit@{k}"] = float(found > 0)
        result[f"recall@{k}"] = ratio(found, len(ranks))
        result[f"all_evidence@{k}"] = float(bool(ranks) and found == len(ranks))
        result[f"precision@{k}"] = sum(relevance[:k]) / k
        result[f"chunk_recall@{k}"] = ratio(sum(relevance[:k]), relevant_count)
        dcg = sum(value / math.log2(index + 2) for index, value in enumerate(relevance[:k]))
        ideal = sum(1 / math.log2(index + 2) for index in range(min(relevant_count, k)))
        result[f"ndcg@{k}"] = dcg / ideal if ideal else None
    result["mrr"] = 1 / first if first else 0.0
    return result


def classification_metrics(rows: list[dict]) -> dict:
    """Primary-intent macro metrics, plus the existing any-gold-label accuracy."""
    labels = sorted({row["gold_intents"][0] for row in rows})
    confusion = Counter((row["gold_intents"][0], row.get("prediction") or "failed") for row in rows)
    classes = {}
    for label in labels:
        tp = confusion[label, label]
        support = sum(count for (actual, _), count in confusion.items() if actual == label)
        predicted = sum(count for (_, actual), count in confusion.items() if actual == label)
        precision = ratio(tp, predicted) or 0.0
        recall = ratio(tp, support) or 0.0
        classes[label] = {
            "precision": precision, "recall": recall,
            "f1": ratio(2 * precision * recall, precision + recall) or 0.0,
            "support": support,
        }
    compounds = [row for row in rows if len(row["gold_intents"]) > 1]
    return {
        "accuracy_any_gold": ratio(sum(row.get("prediction") in row["gold_intents"] for row in rows), len(rows)),
        "accuracy_primary": ratio(sum(row.get("prediction") == row["gold_intents"][0] for row in rows), len(rows)),
        "macro_precision": mean(item["precision"] for item in classes.values()),
        "macro_recall": mean(item["recall"] for item in classes.values()),
        "macro_f1": mean(item["f1"] for item in classes.values()),
        "weighted_f1": ratio(sum(item["f1"] * item["support"] for item in classes.values()), len(rows)),
        "compound_all_intents": ratio(sum(set(row["gold_intents"]) <= set(row.get("represented_intents", [])) for row in compounds), len(compounds)),
        "compound_recognition": mean(row.get("compound_correct") for row in compounds),
        "per_class": classes,
        "confusion": {label: {pred: count for (actual, pred), count in confusion.items() if actual == label} for label in labels},
    }


def grounding_metrics(rows: list[dict], key: str = "supported") -> dict:
    """The positive class is an unsupported answer; no-decision is reported separately."""
    valid = [row for row in rows if row.get(key) is not None]
    unsupported = [row for row in rows if not row["gold_supported"]]
    supported = [row for row in rows if row["gold_supported"]]
    tp = sum(row.get(key) is False for row in unsupported)
    fp = sum(row.get(key) is False for row in supported)
    fn = sum(row.get(key) is True for row in unsupported)
    tn = sum(row.get(key) is True for row in supported)
    precision = ratio(tp, tp + fp)
    recall = ratio(tp, len(unsupported))
    p, r = precision or 0.0, recall or 0.0
    return {
        "accuracy": ratio(tp + tn, len(rows)), "precision": precision, "recall": recall,
        "f1": (ratio(2 * p * r, p + r) or 0.0) if recall is not None and precision is not None else None,
        "f2": (ratio(5 * p * r, 4 * p + r) or 0.0) if recall is not None and precision is not None else None,
        "false_acceptance": ratio(fn, len(unsupported)),
        "false_rejection": ratio(fp, len(supported)),
        "decision_coverage": ratio(len(valid), len(rows)),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn, "no_decision": len(rows) - len(valid),
    }


def latency_metrics(values: list[float]) -> dict:
    ordered = sorted(values)
    if not ordered:
        return {"mean_seconds": None, "p50_seconds": None, "p95_seconds": None}
    return {"mean_seconds": statistics.mean(ordered), "p50_seconds": statistics.median(ordered),
            "p95_seconds": ordered[math.ceil(len(ordered) * 0.95) - 1]}
