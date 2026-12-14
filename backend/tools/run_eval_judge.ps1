# 영향 팀 판정 평가 실행 (eval_judge.py를 PowerShell에서 돌리는 래퍼). 어느 폴더에서 실행해도 된다.
#   .\backend\tools\run_eval_judge.ps1 --project A --dry-run      # LLM 없이 입력·대상 일치만 점검
#   .\backend\tools\run_eval_judge.ps1 --project A --limit 5      # 앞 5건만 실제 판정
#   .\backend\tools\run_eval_judge.ps1 --project A --only TR-A-003 TR-A-010   # 실패 건만 다시
# 옵션 전체: .\backend\tools\run_eval_judge.ps1 --help
# 결과: backend\tools\eval_runs\<시각>_<프로젝트>_<추론>\ (pairs.jsonl, calls.jsonl, summary.json)
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $env:PYTHONPATH = "."
    uv run python tools/eval_judge.py @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
