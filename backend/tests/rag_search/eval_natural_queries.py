"""Fixed natural-language cases, timed against the isolated skn35-rag-natural DB."""
import json
import re
import subprocess
from collections import Counter
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import torch
from eval_hybrid_ab import (CASES, document_input, fuse_rankings, get_embedder,
                            load_passages, quote, rank_of_all, score_passages)

QUESTIONS = [
    ("TC-02", "카드 인증 뒤 결제 쪽에서 아무 답이 없는데 승인을 또 요청해도 되나요?"),
    ("TC-04", "쇼핑몰 재고 숫자는 창고 시스템에서 몇 분마다 넘어와요?"),
    ("TC-08", "가입 확인 메일 발송이 계속 실패하면 화면에 뭐가 떠요?"),
    ("TC-09", "전에 가입한 이메일 주소로 다시 계정을 만들면 어떻게 돼요?"),
    ("TC-18", "환불 내역을 회계 쪽으로 넘기는 시점이 언제예요?"),
    ("TC-19", "물건을 받고도 구매자가 버튼을 안 누르면 언제 구매가 확정돼요?"),
    ("TC-02", "상담 중에 고객님이 문의하셔서 절차를 확인하고 있어요. 카드 인증은 끝났는데 결제 업체가 답을 주지 않을 때 승인을 한 번 더 요청해도 되나요? 안내할 때 참고하려고 합니다."),
    ("TC-04", "운영팀에 새로 들어와서 업무를 인수인계 받는 중이에요. 쇼핑몰이 ERP에서 재고 수량을 받아오는 간격은 얼마나 되나요? 관련 내용을 팀에 공유하려고 해요."),
    ("TC-08", "고객센터에서 가입 관련 안내 문구를 정리하는 중입니다. 가입 확인 메일을 보내지 못하면 몇 번 더 시도하고 끝내 실패하면 어떤 화면이 뜨나요? 담당자에게 설명하려고 해요."),
    ("TC-09", "회원 안내 자료를 업데이트하고 있어서 처리 기준을 알고 싶습니다. 이미 쓰고 있는 이메일 주소로 새 계정을 만들려고 하면 어떤 안내가 나오나요?"),
    ("TC-18", "정산 담당자가 자리를 비워서 대신 문의를 남겨요. 주문 환불 내역은 언제 회계 시스템에 전달하고 어떤 인터페이스를 사용하나요?"),
    ("TC-19", "고객 응대 매뉴얼을 읽다가 궁금한 부분이 생겼어요. 배송이 끝난 뒤 구매자가 직접 확인하지 않으면 며칠 뒤에 자동으로 구매가 확정되나요?"),
]
TERMS = {"결제": "PG", "아무 답": "응답 타임아웃", "답을 주지": "응답 타임아웃",
         "창고 시스템": "ERP", "재고": "재고 수신", "가입 확인 메일": "인증 메일 발송",
         "이메일 주소": "회원가입 이메일", "회계": "ERP 전표", "구매가 확정": "자동 구매확정"}


def sql(statement):
    result = subprocess.run(["docker", "exec", "-i", "-e", "PGCLIENTENCODING=UTF8",
                             "skn35-rag-natural", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1",
                             "-U", "postgres"], input=statement, encoding="utf-8",
                            capture_output=True, check=True)
    return result.stdout.splitlines()


def main():
    torch.set_num_threads(4)
    passages = load_passages()
    texts = [t for _, t in passages]
    model = get_embedder()
    vectors = model.embed_documents([document_input(t) for t in texts])
    values = ",".join(f"({i},{quote(t)},'{v}')" for i,(t,v) in enumerate(zip(texts,vectors)))
    sql("BEGIN; CREATE TABLE natural_chunks(id int PRIMARY KEY, body text, emb vector(768));"
        f"INSERT INTO natural_chunks VALUES {values}; CREATE INDEX natural_bm ON natural_chunks "
        "USING paradedb(id,(body::pdb.lindera('korean'))); COMMIT;")

    def run(q, method):
        start = perf_counter()
        query = q
        if method == "compress":
            query = " ".join(s.strip() for s in re.findall(r"[^.?!]+[.?!]?", q) if s.endswith("?"))
        variants = [query]
        if method == "expand":
            terms = [term for word,term in TERMS.items() if word in q]
            if terms:
                variants.append(q + " " + " ".join(terms))
        queries = []
        for variant in variants:
            queries.extend([f"SELECT array_agg(id) FROM (SELECT id FROM natural_chunks ORDER BY emb <=> '{model.embed_query(variant)}',id LIMIT 20) a;",
                            f"SELECT array_agg(id) FROM (SELECT id FROM natural_chunks WHERE body ||| {quote(variant)} ORDER BY pdb.score(id) DESC,id LIMIT 20) b;"])
        lines = iter(sql("\n".join(queries)))
        total = Counter()
        for _ in variants:
            vec, bm = [[SimpleNamespace(chunk_id=int(i),version_number=1) for i in re.findall(r"\d+",next(lines))] for _ in range(2)]
            _, _, scores = fuse_rankings(vec,bm,scope="head",candidates=20)
            total.update(scores)
        ids = sorted(total,key=lambda i:(-total[i],i))[:20]
        scores = score_passages(q,[texts[i] for i in ids])
        final = sorted(zip(ids,scores),key=lambda pair:-pair[1])[:5]
        return [i for i,_ in final], round(1000*(perf_counter()-start))

    run("문서 검색 준비", "original")
    rows = []
    for i,(key,q) in enumerate(QUESTIONS):
        groups = [{j for j,(name,t) in enumerate(passages) if name.endswith(".pdf") and marker in t} for marker in CASES[key][1]]
        assert all(groups)
        methods = ["original","expand"] + (["compress"] if i>=6 else [])
        offset = i % len(methods)
        for method in methods[offset:]+methods[:offset]:
            hits,ms = run(q,method)
            row = dict(case=i+1,question=q,method=method,rank=rank_of_all(hits,groups),ms=ms,hits=hits)
            rows.append(row)
            print(i+1,method,row["rank"],ms,flush=True)
    Path(__file__).with_name("natural_query_results.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__ == "__main__":
    main()
