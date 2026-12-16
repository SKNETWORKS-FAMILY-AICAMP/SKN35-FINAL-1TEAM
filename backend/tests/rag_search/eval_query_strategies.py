"""Run retrieval-only query strategy comparisons against checked-in parser fixtures."""

import argparse
import math
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import mean
from time import perf_counter

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))

CASES = {
    "TC-01": ("EX-07에서 PG 응답이 10초 안에 오지 않으면 어떻게 처리하나요?", ("예외 ID: EX-07",)),
    "TC-02": ("결제창에서 인증까지 했는데 결제사가 응답을 안 해요. 승인 요청을 한 번 더 보내나요?",
              ("예외 ID: EX-07",)),
    "TC-03": ("IF-033은 어떤 데이터를 어느 주기로 수신하나요?", ("ERP 재고 수신(5분 주기)",)),
    "TC-04": ("쇼핑몰에서 ERP 재고 수량을 얼마나 자주 받아오나요?", ("ERP 재고 수신(5분 주기)",)),
    "TC-08": ("회원가입 인증 메일을 보내는 데 실패하면 몇 번 재시도하고, 이후 화면에 무엇을 보여주나요?",
              ("예외 ID: EX-02",)),
    "TC-09": ("같은 이메일로 새 회원가입을 시도하면 어떤 안내가 나오나요?", ("예외 ID: EX-01",)),
    "TC-18": ("ERP에 환불 전표는 언제 보내고, 어느 인터페이스를 쓰나요?", ("ERP 환불 전표 전송(다음 날",)),
    "TC-19": ("배송이 끝난 뒤 고객이 직접 누르지 않으면 며칠 후에 자동으로 구매확정되나요?",
              ("배송완료 7일 경과",)),
    "ID": ("IF023은 어떤 업무 단계에서 사용되나요?", ("단계: 배송 조회",)),
    "복합": ("ERP 재고 수량을 얼마나 자주 받아오나요? PG 응답이 없으면 승인 요청을 다시 보내나요?",
             ("ERP 재고 수신(5분 주기)", "예외 ID: EX-07")),
}

# Domain terminology only. No answer values or expected chunk identifiers.
TERMS = (
    ("결제사가", "PG"),
    ("응답을 안 해요", "응답 타임아웃"),
    ("응답이 없으면", "응답 타임아웃"),
    ("한 번 더 보내나요", "재승인 요청"),
    ("다시 보내나요", "재요청"),
    ("받아오나요", "수신"),
    ("얼마나 자주", "주기"),
    ("배송이 끝난 뒤", "배송완료 후"),
    ("자동으로 구매확정", "자동 구매확정"),
    ("인증 메일을 보내는 데 실패", "인증 메일 발송 실패"),
    ("같은 이메일로 새 회원가입", "중복 이메일 회원가입"),
)
ID_PATTERN = re.compile(r"\b(IF|FR|EX|BR)-?(\d{2,3})(?!\d)", re.IGNORECASE)
TOKEN_PATTERN = re.compile(r"[\w]+(?:-[\w]+)*")


def query_variants(question):
    rewritten = ID_PATTERN.sub(lambda m: f"{m[1].upper()}-{m[2]}", question)
    added = []
    for original, term in TERMS:
        if original in question:
            rewritten = rewritten.replace(original, term)
            added.append(term)
    for match in ID_PATTERN.finditer(question):
        prefix, number = match.groups()
        added.extend((f"{prefix.upper()}-{number}", f"{prefix.upper()}{number}"))
    parts = [part.strip() for part in rewritten.split("?") if part.strip()]
    multi = tuple(dict.fromkeys([question, *parts])) if len(parts) > 1 else tuple(
        dict.fromkeys((question, rewritten)),
    )
    return {
        "원문": (question,),
        "리라이트": (rewritten,),
        "확장": (" ".join(dict.fromkeys([question, *added])),),
        "멀티쿼리": multi,
    }


def load_passages():
    root = BACKEND / "app/pipeline/parsing/parsing_test"
    passages = []
    for name in ("em_02_업무프로세스정의서.pdf", "em_01_요구사항정의서.xlsx"):
        source = (root / f"{name}.parsed.txt").read_text(encoding="utf-8")
        heading = ""
        for line in source.splitlines():
            value = line.strip()
            if value.startswith("제목 경로:"):
                heading = value.removeprefix("제목 경로:").strip()
            elif (line.startswith("        ") and "  |  " in value
                  or line.startswith("    ") and not line.startswith("        ")
                  and not value.startswith("[")):
                passages.append((name, f"{heading}\n{value}"))
            elif value == "단계: 자동 구매확정" and "배송완료 7일 경과" in passages[-1][1]:
                prior_name, prior_text = passages[-1]
                passages[-1] = prior_name, f"{prior_text}\n{value}"
    return passages


def tokens(text):
    return TOKEN_PATTERN.findall(text.casefold())


class LocalBM25:
    def __init__(self, passages):
        self.counts = [Counter(tokens(passage)) for passage in passages]
        self.lengths = [sum(count.values()) for count in self.counts]
        self.average = mean(self.lengths)
        frequencies = Counter(token for count in self.counts for token in count)
        self.idf = {
            token: math.log1p((len(self.counts) - df + 0.5) / (df + 0.5))
            for token, df in frequencies.items()
        }

    def search(self, query):
        terms = set(tokens(query)) & self.idf.keys()
        scores = []
        for index, (count, length) in enumerate(zip(self.counts, self.lengths, strict=True)):
            norm = 1.2 * (0.25 + 0.75 * length / self.average)
            score = sum(self.idf[term] * count[term] * 2.2 / (count[term] + norm) for term in terms)
            if score:
                scores.append((index, score))
        return [index for index, _ in sorted(scores, key=lambda item: (-item[1], item[0]))[:20]]


def rank_of_all(ranking, groups):
    ranks = [next((rank for rank, index in enumerate(ranking, 1) if index in group), 0)
             for group in groups]
    return max(ranks) if all(ranks) else 0


def evaluate():
    import numpy as np
    import torch
    from huggingface_hub import try_to_load_from_cache
    from sentence_transformers import SentenceTransformer

    from app.intelligence.embedding.factory import CHECKPOINT
    from app.intelligence.embedding.gemma import QUERY_PREFIX
    from app.intelligence.retrieval.fusion import BM25_WEIGHT, RRF_K, VECTOR_WEIGHT
    from app.intelligence.retrieval.reranker import score_passages
    from app.pipeline.chunking.chunk import document_input

    torch.set_num_threads(4)
    config = try_to_load_from_cache(CHECKPOINT, "config.json")
    checkpoint = str(Path(config).parent) if isinstance(config, str) else CHECKPOINT
    embedder = SentenceTransformer(checkpoint, device="cpu")
    passages = load_passages()
    texts = [passage for _, passage in passages]
    bm25 = LocalBM25(texts)
    embeddings = embedder.encode([document_input(text) for text in texts], prompt="",
                                 normalize_embeddings=True, show_progress_bar=False)
    score_passages("검색 준비", [texts[0]])
    print(f"문서 블록 {len(texts)}개 · CPU 스레드 4개 · 모델 로딩 및 적재 시간 제외", flush=True)

    measurements = {}
    for case, (question, markers) in CASES.items():
        groups = [{i for i, (name, passage) in enumerate(passages)
                   if name.endswith(".pdf") and marker in passage} for marker in markers]
        if not all(groups):
            raise ValueError(f"{case}의 기준 근거가 파서 fixture에 없습니다.")
        for method, variants in query_variants(question).items():
            start = perf_counter()
            vectors = embedder.encode([QUERY_PREFIX + variant for variant in variants], prompt="",
                                      normalize_embeddings=True, show_progress_bar=False)
            scores = Counter()
            for variant, vector in zip(variants, vectors, strict=True):
                vector_rank = np.argsort(-(embeddings @ vector), kind="stable")[:20]
                for ranking, weight in ((vector_rank, VECTOR_WEIGHT), (bm25.search(variant), BM25_WEIGHT)):
                    for rank, index in enumerate(ranking, 1):
                        scores[index] += weight / (RRF_K + rank)
            candidates = sorted(scores, key=lambda index: (-scores[index], index))[:20]
            scores = score_passages(question, [texts[index] for index in candidates])
            final = sorted(zip(candidates, scores, strict=True), key=lambda pair: -pair[1])[:5]
            row = (rank_of_all(candidates, groups), rank_of_all([index for index, _ in final], groups),
                   (perf_counter() - start) * 1000, len(variants))
            measurements.setdefault(method, []).append(row)
            print(f"{case} | {method} | 후보 {row[0] or '-'} | 최종 {row[1] or '-'} | "
                  f"{row[2]:.0f} ms | 검색 {row[3]}회", flush=True)

    for method, rows in measurements.items():
        ranks = [row[1] for row in rows]
        print(f"{method} | 후보@20 {sum(row[0] > 0 for row in rows)}/{len(rows)} | "
              f"최종@1/3/5 {'/'.join(str(sum(0 < rank <= k for rank in ranks)) for k in (1, 3, 5))} | "
              f"MRR@5 {mean(1/rank if rank else 0 for rank in ranks):.3f} | "
              f"평균 {mean(row[2] for row in rows):.0f} ms | 검색 {sum(row[3] for row in rows)}회")


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    evaluate()
