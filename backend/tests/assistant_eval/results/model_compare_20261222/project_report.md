# A/B 프로젝트별 LLM 성능 비교

비율은 0~1. N/A는 미측정 또는 기능 미지원.
의도 미지정 공통 문항의 결과는 별도로 집계. 검증용 통제 사례와 과거 채점 사례도 구분.

## intent — A

| 지표 | intent-rule | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|---:|
| attempted | 294 | 294 | 294 | 294 | 294 |
| ok | 294 | 294 | 294 | 294 | 294 |
| errors | 0 | 0 | 0 | 0 | 0 |
| partial | 0 | 0 | 0 | 0 | 0 |
| skipped | 0 | 0 | 0 | 0 | 0 |
| unsupported | 0 | 0 | 0 | 0 | 0 |
| p50_seconds | 0.0000 | 0.3190 | 1.4099 | 2.0019 | 2.3876 |
| p95_seconds | 0.0001 | 0.6558 | 2.8314 | 3.4283 | 4.3652 |
| completion_rate | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| input_tokens | 0 | 532698 | 1262700 | 1273872 | 1262700 |
| cached_input_tokens | 0 | 0 | 1246694 | 341762 | 1246694 |
| cache_write_tokens | 0 | 0 | 15124 | 15124 | 15124 |
| output_tokens | 0 | 0 | 46450 | 28952 | 26616 |
| cost_per_1000_usd | 0.0000 | 0.1812 | 0.1281 | 7.4676 | 0.7320 |
| accuracy_any_gold | 0.5918 | 0.9388 | 0.9966 | 1.0000 | 0.9932 |
| accuracy_primary | 0.5612 | 0.9388 | 0.9864 | 0.9898 | 0.9830 |
| macro_precision | 0.7266 | 0.9418 | 0.9890 | 0.9916 | 0.9880 |
| macro_recall | 0.5269 | 0.9493 | 0.9921 | 0.9947 | 0.9894 |
| macro_f1 | 0.5486 | 0.9419 | 0.9903 | 0.9930 | 0.9885 |
| weighted_f1 | 0.5340 | 0.9395 | 0.9866 | 0.9899 | 0.9830 |
| compound_all_intents | 0.0000 | 0.0000 | 0.2500 | 0.2500 | 0.2500 |
| compound_recognition | N/A | 0.8750 | 0.2500 | 0.2500 | 0.2500 |

## intent — B

| 지표 | intent-rule | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|---:|
| attempted | 195 | 195 | 195 | 195 | 195 |
| ok | 195 | 195 | 195 | 195 | 195 |
| errors | 0 | 0 | 0 | 0 | 0 |
| partial | 0 | 0 | 0 | 0 | 0 |
| skipped | 0 | 0 | 0 | 0 | 0 |
| unsupported | 0 | 0 | 0 | 0 | 0 |
| p50_seconds | 0.0000 | 0.3184 | 1.5503 | 2.0605 | 2.4627 |
| p95_seconds | 0.0001 | 0.6587 | 2.4113 | 3.3697 | 4.4925 |
| completion_rate | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| input_tokens | 0 | 352800 | 836985 | 844395 | 836985 |
| cached_input_tokens | 0 | 0 | 826440 | 226230 | 826440 |
| cache_write_tokens | 0 | 0 | 9960 | 9960 | 9960 |
| output_tokens | 0 | 0 | 31984 | 18887 | 18352 |
| cost_per_1000_usd | 0.0000 | 0.1809 | 0.1311 | 7.4503 | 0.7493 |
| accuracy_any_gold | 0.5538 | 0.9538 | 0.9846 | 0.9846 | 0.9795 |
| accuracy_primary | 0.5385 | 0.9385 | 0.9692 | 0.9692 | 0.9641 |
| macro_precision | 0.4907 | 0.9515 | 0.9694 | 0.9694 | 0.9653 |
| macro_recall | 0.3753 | 0.9120 | 0.9778 | 0.9778 | 0.9639 |
| macro_f1 | 0.3564 | 0.9268 | 0.9731 | 0.9731 | 0.9637 |
| weighted_f1 | 0.4638 | 0.9379 | 0.9694 | 0.9694 | 0.9642 |
| compound_all_intents | 0.0000 | 0.0000 | 0.2500 | 0.2500 | 0.2500 |
| compound_recognition | N/A | 1 | 0.2500 | 0.2500 | 0.2500 |

## intent — 미지정

| 지표 | intent-rule | luna-decisions | luna-medium | sol-medium | terra-medium |
|---|---:|---:|---:|---:|---:|
| attempted | 15 | 15 | 15 | 15 | 15 |
| ok | 15 | 15 | 15 | 15 | 15 |
| errors | 0 | 0 | 0 | 0 | 0 |
| partial | 0 | 0 | 0 | 0 | 0 |
| skipped | 0 | 0 | 0 | 0 | 0 |
| unsupported | 0 | 0 | 0 | 0 | 0 |
| p50_seconds | 0.0000 | 0.4199 | 1.5137 | 2.0237 | 2.4631 |
| p95_seconds | 0.0003 | 0.8989 | 3.3100 | 3.9131 | 3.8567 |
| completion_rate | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| input_tokens | 0 | 27819 | 65064 | 65634 | 65064 |
| cached_input_tokens | 0 | 0 | 64026 | 17856 | 64026 |
| cache_write_tokens | 0 | 0 | 993 | 993 | 993 |
| output_tokens | 0 | 0 | 2004 | 1387 | 1057 |
| cost_per_1000_usd | 0.0000 | 0.1855 | 0.1181 | 7.4472 | 0.6515 |
| accuracy_any_gold | 0.6000 | 0.8000 | 0.8000 | 1.0000 | 0.8000 |
| accuracy_primary | 0.6000 | 0.8000 | 0.8000 | 1.0000 | 0.8000 |
| macro_precision | 0.3750 | 0.6667 | 0.6667 | 1.0000 | 0.6667 |
| macro_recall | 0.5000 | 0.7500 | 0.7500 | 1.0000 | 0.7500 |
| macro_f1 | 0.4167 | 0.7000 | 0.7000 | 1.0000 | 0.7000 |
| weighted_f1 | 0.4667 | 0.7200 | 0.7200 | 1.0000 | 0.7200 |
| compound_all_intents | N/A | N/A | N/A | N/A | N/A |
| compound_recognition | N/A | N/A | N/A | N/A | N/A |
