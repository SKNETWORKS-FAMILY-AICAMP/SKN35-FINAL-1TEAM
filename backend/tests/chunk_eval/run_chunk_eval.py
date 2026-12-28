"""청킹·임베딩 비교 실험: 같은 정답셋(retrieval_gold.py 51문항)으로 청킹 설정과 임베딩 모델을 바꿔 가며 검색 품질을 잰다.

DB·LLM·재랭커 없이 메모리에서 벡터 검색(코사인 상위 k)만 한다 → 청킹/임베딩의 효과만 분리해서 본다.
(운영 검색은 벡터+BM25+재랭킹이라 절대 수치는 baseline_report.md보다 낮을 수 있다. 같은 조건끼리의 '차이'를 본다.)

backend 폴더에서:
    PYTHONPATH=. uv run python tests/chunk_eval/run_chunk_eval.py [--models gemma,bge-m3,e5-small] [--skip-reuse]
- 파싱 결과와 임베딩은 backend/storage/chunk_eval_cache(git 제외)에 저장해 다시 실행하면 이어서 한다.
- 결과: tests/chunk_eval/results/<날짜>/results.json, report.md
- 모델: gemma는 HF 접근 승인(HF_TOKEN 또는 `hf auth login`)이 필요하다. bge-m3·e5-small은 공개 모델이라 처음 한 번 내려받는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import statistics
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np

try:  # 사내망 인증서(SSL 검증 실패)를 OS 인증서 저장소로 검증한다. 없으면 건너뛴다
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
sys.path.insert(0, str(BACKEND / "tests" / "assistant_eval"))

from load_eval_docset import DOCSET, PROJECTS, head_files  # noqa: E402
from retrieval_gold import GOLD  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.pipeline.analyze import parse_stored_document  # noqa: E402
from app.pipeline.chunking.chunk import build_chunks, document_input  # noqa: E402
from app.pipeline.normalizing.mask import mask_document  # noqa: E402

CACHE = BACKEND / "storage" / "chunk_eval_cache"
OUT = HERE / "results" / date.today().strftime("%Y%m%d")
KORDOC = BACKEND / "storage" / "rag_baseline_kordoc" / "dist" / "cli.js"  # .env의 KORDOC_CLI는 개인 PC 경로라 로컬 빌드를 우선 쓴다
KS = (1, 3, 5)

# 청킹 설정. 모두 gemma 토크나이저로 토큰을 센다 (모델 비교 때 청크 집합을 똑같이 두려는 것).
CONFIGS = {
    "fixed_500": {"kind": "fixed", "size": 500, "overlap": 0},
    "fixed_500_o50": {"kind": "fixed", "size": 500, "overlap": 50},
    "struct_256": {"kind": "struct", "target": 256, "max_tokens": 512},
    "struct_512": {"kind": "struct", "target": 512, "max_tokens": 1024},  # 현재 운영 설정
    "struct_1024": {"kind": "struct", "target": 1024, "max_tokens": 1024},
    "struct_512_overlap": {"kind": "struct", "target": 512, "max_tokens": 1024, "sentence_overlap_tokens": 64},
    "struct_512_noheading": {"kind": "struct", "target": 512, "max_tokens": 1024, "strip_heading": True},
}
BASE = "struct_512"
MODEL_CONFIGS = (BASE, "fixed_500")  # gemma 외 모델은 이 두 청킹에서만 잰다 (시간 절약)


# ---------- 임베딩 모델 ----------
class Gemma:
    name, repo = "gemma", "google/embeddinggemma-300m (운영)"

    def __init__(self):
        from app.intelligence.embedding.factory import get_embedder
        self.e = get_embedder()
        self.max_len = self.e.max_input_tokens
        self.tokenizer = self.e._model.tokenizer

    def count(self, text): return self.e.count_tokens(text)
    def docs(self, texts): return np.array(self.e.embed_documents([document_input(t) for t in texts]), dtype=np.float32)
    def query(self, text): return np.array(self.e.embed_query(text), dtype=np.float32)


class ST:
    """sentence-transformers 모델. 접두어는 모델 카드 규칙."""

    def __init__(self, name, repo, doc_prefix, query_prefix, max_len):
        from sentence_transformers import SentenceTransformer
        self.name, self.repo, self.dp, self.qp, self.max_len = name, repo, doc_prefix, query_prefix, max_len
        self.m = SentenceTransformer(repo, device="cpu")
        self.m.max_seq_length = max_len
        self.tokenizer = self.m.tokenizer

    def count(self, text): return len(self.tokenizer.encode(text, add_special_tokens=True, truncation=False, verbose=False))
    def docs(self, texts):
        return self.m.encode([self.dp + t for t in texts], batch_size=8, normalize_embeddings=True, show_progress_bar=False)
    def query(self, text):
        return self.m.encode([self.qp + text], normalize_embeddings=True, show_progress_bar=False)[0]


def load_model(name):
    if name == "gemma":
        return Gemma()
    if name == "bge-m3":
        return ST("bge-m3", "BAAI/bge-m3", "", "", 1024)
    if name == "e5-small":
        return ST("e5-small", "intfloat/multilingual-e5-small", "passage: ", "query: ", 512)
    raise SystemExit(f"모르는 모델: {name}")


# ---------- 문서 파싱 (캐시) ----------
def parse(path: Path):
    CACHE.mkdir(parents=True, exist_ok=True)
    key = CACHE / f"parse_{hashlib.sha1(f'{path}{path.stat().st_mtime_ns}'.encode()).hexdigest()}.pkl"
    if key.exists():
        return pickle.loads(key.read_bytes())
    _, doc = parse_stored_document(path, label=path.name, kordoc_cli=str(KORDOC) if KORDOC.exists() else None)
    key.write_bytes(pickle.dumps(doc))
    return doc


def all_versions(folder: Path) -> dict[str, list[tuple[int, Path]]]:
    """파일 이름 → [(버전, 경로)] 최신순."""
    found: dict[str, list] = defaultdict(list)
    for version_dir in folder.iterdir():
        if version_dir.is_dir() and version_dir.name[:1] == "v" and version_dir.name[1:].isdigit():
            for path in version_dir.iterdir():
                if path.is_file() and not path.name.startswith("~$"):
                    found[path.name].append((int(version_dir.name[1:]), path))
    return {name: sorted(items, reverse=True) for name, items in found.items()}


# ---------- 청킹 ----------
def fixed_chunks(doc, tokenizer, size, overlap):
    """구조를 모르는 기본 청킹: 문서를 한 줄로 이어 붙여 토큰 size개씩 자른다 (overlap만큼 겹침)."""
    masked, _ = mask_document(doc, settings.PII_MASK_KEY)
    lines = []
    for block in masked.blocks:
        if block.table_rows:
            lines += [" | ".join(v or "" for v in row) for row in block.table_rows]
        elif block.text.strip():
            lines.append(block.text.strip())
    ids = tokenizer.encode("\n".join(lines), add_special_tokens=False, truncation=False, verbose=False)
    step = size - overlap
    return [{"heading": None, "text": tokenizer.decode(ids[i:i + size], skip_special_tokens=True)}
            for i in range(0, max(len(ids), 1), step) if ids[i:i + size]]


def make_chunks(cfg, doc, counter, tokenizer):
    if cfg["kind"] == "fixed":
        return fixed_chunks(doc, tokenizer, cfg["size"], cfg["overlap"])
    out = []
    for c in build_chunks(doc, counter, mask_key=settings.PII_MASK_KEY, source_is_original=True,
                          **{k: v for k, v in cfg.items() if k in ("target", "max_tokens", "sentence_overlap_tokens")}):
        text, heading = c.text, c.heading
        if cfg.get("strip_heading") and heading and text.startswith(heading):
            text, heading = text[len(heading):].lstrip("\n"), None
        if text.strip():
            out.append({"heading": heading, "text": text, "hash": c.hash})
    return out


# ---------- 평가 ----------
def matches(group, document, heading, text):
    """retrieval_gold의 group 규칙 (eval_retrieval.matches와 같다)."""
    if group and isinstance(group[0], list):
        return any(matches(option, document, heading, text) for option in group)
    body = f"{heading or ''}\n{text}"
    return all((t[4:] in document) if t.startswith("doc:") else (t in body) for t in group)


def evaluate(corpus, vectors, queries, qvecs):
    """corpus: project -> [chunk dict], vectors: project -> matrix. 질문별 groups의 첫 적중 순위로 지표를 낸다."""
    rows = []
    for (project, question, qtype, groups), qv in zip(queries, qvecs):
        chunks = corpus[project]
        order = np.argsort(-(vectors[project] @ qv))[:20]
        ranks = []
        for group in groups:
            ranks.append(next((i for i, j in enumerate(order, 1)
                               if matches(group, chunks[j]["doc"], chunks[j]["heading"], chunks[j]["text"])), None))
        kept = [g for g in groups if any(matches(g, c["doc"], c["heading"], c["text"]) for c in chunks)]
        rows.append({"project": project, "q": question, "type": qtype, "ranks": ranks, "kept": len(kept), "n": len(groups)})
    return rows


def summarize(rows):
    n = len(rows)
    first = [min((r for r in row["ranks"] if r), default=None) for row in rows]
    groups = sum(row["n"] for row in rows)
    return {
        **{f"hit@{k}": sum(1 for r in first if r and r <= k) / n for k in KS},
        "recall@5(전체근거)": sum(all(r and r <= 5 for r in row["ranks"]) for row in rows) / n,
        "근거재현율@5": sum(1 for row in rows for r in row["ranks"] if r and r <= 5) / groups,
        "MRR": sum(1 / r for r in first if r) / n,
        "후보@20(전체근거)": sum(all(r for r in row["ranks"]) for row in rows) / n,
        "근거보존율": sum(row["kept"] for row in rows) / groups,  # 근거가 한 청크 안에 통째로 들어 있는 비율 (검색 이전의 상한)
    }


def chunk_stats(corpus, models):
    flat = [c for chunks in corpus.values() for c in chunks]
    tokens = sorted(models["gemma"].count(document_input(c["text"])) for c in flat)
    stats = {"청크수": len(flat), "토큰_평균": statistics.mean(tokens), "토큰_P50": tokens[len(tokens) // 2],
             "토큰_P95": tokens[int(len(tokens) * 0.95)], "토큰_최대": tokens[-1], "100토큰미만": sum(t < 100 for t in tokens) / len(tokens)}
    for name, model in models.items():  # 모델 입력 상한을 넘어 잘리는 청크 비율
        if name != "gemma":
            stats[f"{name}_잘림율"] = sum(model.count(c["text"]) > model.max_len for c in flat) / len(flat)
    stats["gemma_잘림율"] = sum(t > models["gemma"].max_len for t in tokens) / len(tokens)
    return stats


def embed_cached(model, texts, cache_file, timing):
    """텍스트 해시별로 벡터를 디스크에 저장해 같은 텍스트는 한 번만 임베딩한다."""
    store = pickle.loads(cache_file.read_bytes()) if cache_file.exists() else {}
    keys = [hashlib.sha1(t.encode()).hexdigest() for t in texts]
    missing = {k: t for k, t in zip(keys, texts) if k not in store}
    if missing:
        started = time.perf_counter()
        vecs = model.docs(list(missing.values()))
        elapsed = time.perf_counter() - started
        store.update(zip(missing, vecs))
        timing["chunks"] += len(missing)
        timing["seconds"] += elapsed
        cache_file.write_bytes(pickle.dumps(store))
        print(f"    임베딩 {len(missing)}개 {elapsed:.0f}초 ({len(missing) / elapsed:.1f}개/초)", flush=True)
    return np.array([store[k] for k in keys], dtype=np.float32)


def reuse_rate(cfg, models, versions):
    """같은 파일의 최신본과 직전본을 청킹해, 최신본 청크 중 해시가 같은(=임베딩 재사용되는) 비율."""
    same = total = 0
    for items in versions.values():
        if len(items) < 2:
            continue
        new, old = (make_chunks(cfg, parse(items[i][1]), models["gemma"].count, models["gemma"].tokenizer) for i in (0, 1))
        old_hashes = {c["hash"] for c in old}
        same += sum(c["hash"] in old_hashes for c in new)
        total += len(new)
    return {"재사용률": same / total if total else None, "최신본청크": total}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", default="gemma,bge-m3,e5-small")
    parser.add_argument("--configs", default=",".join(CONFIGS))
    parser.add_argument("--skip-reuse", action="store_true")
    parser.add_argument("--embed-configs", default="struct_512,fixed_500", help="임베딩까지 재는 청킹 (CPU라 느리다). 나머지는 청크 통계·근거보존율만")
    args = parser.parse_args()
    names = args.models.split(",")
    configs = args.configs.split(",")
    models = {}
    for name in dict.fromkeys(["gemma", *names]):  # gemma는 토큰 수 기준이라 항상 필요
        started = time.perf_counter()
        models[name] = load_model(name)
        print(f"모델 {name} 준비 {time.perf_counter() - started:.0f}초 (입력상한 {models[name].max_len})", flush=True)

    # 1) HEAD 파싱
    docs, versions = {}, {}
    for tag, (folder, _) in PROJECTS.items():
        versions[tag] = all_versions(DOCSET / folder)
        for filename, (number, path) in head_files(DOCSET / folder).items():
            started = time.perf_counter()
            try:
                docs[tag, filename] = parse(path)
            except Exception as exc:  # noqa: BLE001 — 못 읽는 문서는 건너뛰고 기록한다
                print(f"  파싱 실패 {tag} {filename}: {exc}", flush=True)
    print(f"HEAD 문서 {len(docs)}개 파싱 완료", flush=True)

    queries = [g for g in GOLD]
    result = {"models": {}, "configs": {}, "runs": {}}
    gemma = models["gemma"]
    qvec_cache = {}

    def qvecs_for(model):
        if model.name not in qvec_cache:
            started = time.perf_counter()
            vecs = [model.query(q[1]) for q in queries]
            qvec_cache[model.name] = (np.array(vecs, dtype=np.float32), (time.perf_counter() - started) / len(queries))
        return qvec_cache[model.name]

    for cfg_name in configs:
        cfg = CONFIGS[cfg_name]
        print(f"[{cfg_name}] 청킹", flush=True)
        corpus = {tag: [] for tag in PROJECTS}
        for (tag, filename), doc in docs.items():
            corpus[tag] += [{**c, "doc": filename} for c in make_chunks(cfg, doc, gemma.count, gemma.tokenizer)]
        result["configs"][cfg_name] = {**chunk_stats(corpus, models), **cfg}
        if cfg["kind"] == "struct" and not args.skip_reuse and not cfg.get("strip_heading"):
            result["configs"][cfg_name].update(reuse_rate(cfg, models, {k: v for t in versions.values() for k, v in t.items()}))
        if cfg_name not in args.embed_configs.split(","):
            groups = [g for q in queries for g in q[3]]
            kept = sum(any(matches(g, c["doc"], c["heading"], c["text"]) for c in corpus[q[0]]) for q in queries for g in q[3])
            result["configs"][cfg_name]["근거보존율"] = kept / len(groups)
            print(f"  (임베딩 생략) 근거보존율 {kept / len(groups):.1%}", flush=True)
            continue
        for name in (names if cfg_name in MODEL_CONFIGS else ["gemma"]):
            model = models[name]
            timing = result["models"].setdefault(name, {"chunks": 0, "seconds": 0.0})
            vectors = {}
            for tag, chunks in corpus.items():
                vectors[tag] = embed_cached(model, [c["text"] for c in chunks], CACHE / f"emb_{name}.pkl", timing)
            qv, qsec = qvecs_for(model)
            rows = evaluate(corpus, vectors, queries, qv)
            result["runs"][f"{cfg_name}|{name}"] = {"summary": summarize(rows), "rows": rows, "질문임베딩_ms": qsec * 1000}
            s = result["runs"][f"{cfg_name}|{name}"]["summary"]
            print(f"  {name}: hit@1 {s['hit@1']:.1%} hit@5 {s['hit@5']:.1%} recall@5 {s['recall@5(전체근거)']:.1%} MRR {s['MRR']:.3f} 보존 {s['근거보존율']:.1%}", flush=True)

    for name, t in result["models"].items():
        t["청크/초"] = t["chunks"] / t["seconds"] if t["seconds"] else None  # 캐시 적중분은 제외, 이번 실행에서 새로 계산한 것만
        t["입력상한"] = models[name].max_len
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"저장: {OUT / 'results.json'}")


if __name__ == "__main__":
    main()
