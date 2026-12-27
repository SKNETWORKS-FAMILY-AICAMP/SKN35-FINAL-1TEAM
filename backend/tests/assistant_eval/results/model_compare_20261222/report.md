# RAG 단계별 LLM 비교

비율은 0~1. N/A는 미측정 또는 API 기능 미지원입니다.
Decisions 질문 분리는 판별 실험만 포함하고, 답변 생성은 미지원입니다.
답변은 저장된 baseline 근거를 동일하게 사용하며, 근거 검증의 controlled/previous labels는 JSON에서 별도 집계합니다.

## intent

| 지표 | intent-rule | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|---:|
| not_started | N/A | N/A | N/A | N/A | N/A |
| attempted | 504 | 504 | 504 | 504 | 504 |
| ok | 504 | 504 | 504 | 504 | 504 |
| errors | 0 | 0 | 0 | 0 | 0 |
| skipped | 0 | 0 | 0 | 0 | 0 |
| unsupported | 0 | 0 | 0 | 0 | 0 |
| partial | 0 | 0 | 0 | 0 | 0 |
| p50_seconds | 0.0000 | 0.3191 | 1.4406 | 2.0333 | 2.3958 |
| p95_seconds | 0.0001 | 0.6558 | 2.6952 | 3.3697 | 4.3652 |
| api_failure_rate | N/A | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| input_tokens | 0 | 913317 | 2164749 | 2183901 | 2164749 |
| cached_input_tokens | 0 | 0 | 2137160 | 585848 | 2137160 |
| output_tokens | 0 | 0 | 80438 | 49226 | 46025 |
| reasoning_tokens | 0 | 0 | 42851 | 3608 | 10691 |
| usage_coverage | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| cost_per_1000_usd | 0.0000 | 0.1812 | 0.1290 | 7.4603 | 0.7363 |
| judge_cost_usd | N/A | N/A | N/A | N/A | N/A |

| 지표 | intent-rule | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|---:|
| accuracy_any_gold | 0.5774 | 0.9405 | 0.9861 | 0.9940 | 0.9821 |
| accuracy_primary | 0.5536 | 0.9345 | 0.9742 | 0.9821 | 0.9702 |
| macro_precision | 0.7327 | 0.9398 | 0.9797 | 0.9842 | 0.9778 |
| macro_recall | 0.5032 | 0.9297 | 0.9757 | 0.9891 | 0.9702 |
| macro_f1 | 0.5149 | 0.9343 | 0.9773 | 0.9865 | 0.9734 |
| weighted_f1 | 0.5097 | 0.9348 | 0.9743 | 0.9822 | 0.9702 |
| compound_all_intents | 0.0000 | 0.0000 | 0.2500 | 0.2500 | 0.2500 |
| compound_recognition | N/A | 0.9167 | 0.2500 | 0.2500 | 0.2500 |

## split

| 지표 | luna-decisions | original | regex | sol-medium | luna-medium | terra-medium |
|---|---:|---:|---:|---:|---:|---:|
| not_started | N/A | N/A | N/A | N/A | N/A | N/A |
| attempted | 36 | 171 | 171 | 171 | 171 | 171 |
| ok | 36 | 171 | 171 | 171 | 171 | 171 |
| errors | 0 | 0 | 0 | 0 | 0 | 0 |
| skipped | 0 | 0 | 0 | 0 | 0 | 0 |
| unsupported | 135 | 0 | 0 | 0 | 0 | 0 |
| partial | 36 | 0 | 0 | 0 | 0 | 0 |
| p50_seconds | 0.4814 | 8.7425 | 9.2856 | 8.7032 | 8.8219 | 10.5314 |
| p95_seconds | 0.7757 | 19.1881 | 19.9071 | 14.9043 | 15.0448 | 20.1056 |
| api_failure_rate | 0.0000 | N/A | N/A | 0.0000 | 0.0000 | 0.0000 |
| input_tokens | 23373 | 0 | 0 | 73296 | 69534 | 69534 |
| cached_input_tokens | 0 | 0 | 0 | 0 | 0 | 0 |
| output_tokens | 0 | 0 | 0 | 8226 | 17305 | 14799 |
| reasoning_tokens | 0 | 0 | 0 | 271 | 10946 | 8450 |
| usage_coverage | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| cost_per_1000_usd | 0.0649 | 0.0000 | 0.0000 | 1.3383 | 0.0913 | 0.8394 |
| judge_cost_usd | N/A | 0.0289 | 0.0274 | 0.0190 | 0.0202 | 0.0195 |

| 지표 | luna-decisions | original | regex | sol-medium | luna-medium | terra-medium |
|---|---:|---:|---:|---:|---:|---:|
| retrieval_scored | 0 | 171 | 171 | 171 | 171 | 171 |
| labelled_plan_scored | 36 | 36 | 36 | 36 | 36 | 36 |
| ndcg_labelled_queries | 0 | 159 | 159 | 159 | 159 | 159 |
| hit@1 | N/A | 0.7895 | 0.7895 | 0.7953 | 0.7895 | 0.7953 |
| hit@3 | N/A | 0.8421 | 0.8421 | 0.8655 | 0.8772 | 0.8655 |
| hit@5 | N/A | 0.8772 | 0.8772 | 0.8830 | 0.8830 | 0.8830 |
| recall@1 | N/A | 0.7105 | 0.7105 | 0.7135 | 0.7105 | 0.7135 |
| recall@3 | N/A | 0.7632 | 0.7807 | 0.8187 | 0.8363 | 0.8187 |
| recall@5 | N/A | 0.8246 | 0.8421 | 0.8450 | 0.8509 | 0.8450 |
| chunk_recall@1 | N/A | 0.4813 | 0.4813 | 0.4818 | 0.4792 | 0.4797 |
| chunk_recall@3 | N/A | 0.5911 | 0.5982 | 0.6108 | 0.6170 | 0.6108 |
| chunk_recall@5 | N/A | 0.6535 | 0.6559 | 0.6533 | 0.6648 | 0.6638 |
| precision@1 | N/A | 0.7895 | 0.7895 | 0.7953 | 0.7895 | 0.7953 |
| precision@3 | N/A | 0.3860 | 0.3977 | 0.4055 | 0.4133 | 0.4055 |
| precision@5 | N/A | 0.2772 | 0.2772 | 0.2737 | 0.2807 | 0.2784 |
| ndcg@1 | N/A | 0.8491 | 0.8491 | 0.8553 | 0.8491 | 0.8553 |
| ndcg@3 | N/A | 0.6860 | 0.6972 | 0.7068 | 0.7129 | 0.7070 |
| ndcg@5 | N/A | 0.6965 | 0.7000 | 0.6999 | 0.7080 | 0.7059 |
| mrr | N/A | 0.8208 | 0.8208 | 0.8270 | 0.8280 | 0.8289 |
| all_evidence@5 | N/A | 0.7719 | 0.8070 | 0.8070 | 0.8187 | 0.8070 |
| candidate_all_evidence@20 | N/A | 0.8772 | 0.8772 | 0.8713 | 0.8772 | 0.8713 |
| candidate_recall@20 | N/A | 0.8947 | 0.8947 | 0.8830 | 0.8889 | 0.8860 |
| over_split | N/A | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| under_split | N/A | 0.5000 | 0.2500 | 0.0000 | 0.0000 | 0.0000 |
| anchor_preservation | N/A | 0.7500 | 0.8750 | 1.0000 | 1.0000 | 1.0000 |
| split_exact | N/A | 0.5000 | 0.7500 | 1.0000 | 1.0000 | 1.0000 |
| semantic_plan_judged | N/A | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| meaning_preserved | N/A | 0.5000 | 0.3889 | 0.8056 | 0.6944 | 0.7500 |
| semantic_split_correct | N/A | 0.5000 | 0.7500 | 1.0000 | 1.0000 | 1.0000 |
| scope_accuracy | N/A | 0.3333 | 0.3333 | 0.8889 | 0.8056 | 0.8333 |
| needs_split_correct | 1.0000 | 0.5000 | 0.7500 | 1.0000 | 1.0000 | 1.0000 |
| single_scope_accuracy | 0.6667 | 0.5000 | 0.5000 | 0.9444 | 0.8333 | 0.8333 |
| split_seconds_p50_seconds | N/A | 0.0000 | 0.0000 | 1.4932 | 1.2298 | 2.5163 |
| split_seconds_p95_seconds | N/A | 0.0000 | 0.0001 | 2.1753 | 2.3263 | 4.2458 |
| search_seconds_p50_seconds | N/A | 8.7425 | 9.2856 | 7.1391 | 7.2312 | 8.0247 |
| search_seconds_p95_seconds | N/A | 19.1881 | 19.9071 | 13.4375 | 13.4375 | 17.6056 |

## answer

| 지표 | luna-decisions | sol-medium | luna-medium | terra-medium |
|---|---:|---:|---:|---:|
| not_started | N/A | N/A | N/A | N/A |
| attempted | 0 | 141 | 141 | 141 |
| ok | 0 | 141 | 141 | 141 |
| errors | 0 | 0 | 0 | 0 |
| skipped | 15 | 15 | 15 | 15 |
| unsupported | 141 | 0 | 0 | 0 |
| partial | 0 | 0 | 0 | 0 |
| p50_seconds | N/A | 6.4754 | 4.4329 | 8.1212 |
| p95_seconds | N/A | 10.4666 | 8.7580 | 13.8253 |
| api_failure_rate | N/A | 0.0000 | 0.0000 | 0.0000 |
| input_tokens | 0 | 667242 | 664281 | 664281 |
| cached_input_tokens | 0 | 321316 | 595179 | 595179 |
| output_tokens | 0 | 65992 | 102962 | 64197 |
| reasoning_tokens | 0 | 5545 | 67799 | 25632 |
| usage_coverage | N/A | 1.0000 | 1.0000 | 1.0000 |
| cost_per_1000_usd | N/A | 10.0301 | 0.4685 | 3.0994 |
| judge_cost_usd | N/A | 0.5104 | 0.4429 | 0.4759 |

| 지표 | luna-decisions | sol-medium | luna-medium | terra-medium |
|---|---:|---:|---:|---:|
| judged | N/A | 141 | 141 | 141 |
| correct_rate | N/A | 0.7730 | 0.7943 | 0.7872 |
| partial_rate | N/A | 0.2057 | 0.1489 | 0.1844 |
| wrong_rate | N/A | 0.0000 | 0.0142 | 0.0071 |
| refused_rate | N/A | 0.0213 | 0.0426 | 0.0213 |
| correct_or_partial | N/A | 0.9787 | 0.9433 | 0.9716 |
| correct_per_attempt | N/A | 0.7730 | 0.7943 | 0.7872 |
| faithful | N/A | 1 | 0.9846 | 0.9704 |
| relevant | N/A | 1 | 1 | 1 |
| complete | N/A | 0.7660 | 0.7660 | 0.7589 |
| citation_supported | N/A | 0.9556 | 0.9769 | 0.9630 |
| citation_validity | N/A | 1 | 1 | 1 |
| citation_coverage | N/A | 0.9899 | 0.9960 | 0.9971 |
| hallucination_rate | N/A | 0.0000 | 0.0142 | 0.0284 |
| hallucination_among_answers | N/A | 0.0000 | 0.0154 | 0.0296 |
| unsupported_claim_rate | N/A | 0.0000 | 0.0040 | 0.0059 |
| appropriate_refusal_precision | N/A | 0.5000 | 0.4545 | 0.5000 |
| generation_p50_seconds | N/A | 6.4754 | 4.4329 | 8.1212 |
| generation_p95_seconds | N/A | 10.4666 | 8.7580 | 13.8253 |

## grounding

| 지표 | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|
| not_started | N/A | N/A | N/A | N/A |
| attempted | 204 | 204 | 204 | 204 |
| ok | 204 | 204 | 204 | 204 |
| errors | 0 | 0 | 0 | 0 |
| skipped | 0 | 0 | 0 | 0 |
| unsupported | 0 | 0 | 0 | 0 |
| partial | 0 | 0 | 0 | 0 |
| p50_seconds | 0.2803 | 1.0767 | 1.3359 | 1.9205 |
| p95_seconds | 0.4969 | 2.1822 | 2.7829 | 4.8812 |
| api_failure_rate | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| input_tokens | 151593 | 142005 | 144045 | 142005 |
| cached_input_tokens | 17595 | 20070 | 13830 | 20070 |
| output_tokens | 0 | 17439 | 3593 | 9130 |
| reasoning_tokens | 0 | 14223 | 713 | 5992 |
| usage_coverage | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| cost_per_1000_usd | 0.0675 | 0.1047 | 1.4765 | 0.8387 |
| judge_cost_usd | N/A | N/A | N/A | N/A |

| 지표 | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|
| accuracy | 0.9118 | 0.9559 | 0.9559 | 0.9265 |
| precision | 0.7222 | 0.8367 | 0.8235 | 0.7368 |
| recall | 0.9286 | 0.9762 | 1.0000 | 1.0000 |
| f1 | 0.8125 | 0.9011 | 0.9032 | 0.8485 |
| f2 | 0.8784 | 0.9447 | 0.9589 | 0.9333 |
| false_acceptance | 0.0714 | 0.0238 | 0.0000 | 0.0000 |
| false_rejection | 0.0926 | 0.0494 | 0.0556 | 0.0926 |
| decision_coverage | 1.0000 | 1.0000 | 1.0000 | 1.0000 |

### 통제 사례만 비교

| 지표 | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|
| accuracy | 1.0000 | 0.9444 | 0.9306 | 0.8333 |
| precision | 1.0000 | 0.9268 | 0.8864 | 0.7647 |
| recall | 1.0000 | 0.9744 | 1.0000 | 1.0000 |
| f1 | 1.0000 | 0.9500 | 0.9398 | 0.8667 |
| f2 | 1.0000 | 0.9645 | 0.9750 | 0.9420 |
| false_acceptance | 0.0000 | 0.0256 | 0.0000 | 0.0000 |
| false_rejection | 0.0000 | 0.0909 | 0.1515 | 0.3636 |
| decision_coverage | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
