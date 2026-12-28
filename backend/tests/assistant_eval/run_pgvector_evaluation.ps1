param(
    [int]$Repeats = 3,
    [int]$EmbeddingTimeout = 1800,
    [switch]$SkipOpenAI,
    [switch]$ResumeLatest,
    [switch]$GemmaUpgrade
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../../..')).Path
$backend = Join-Path $root 'backend'
$python = Join-Path $backend '.venv/Scripts/python.exe'
$runId = (Get-Date -Format 'yyyyMMdd_HHmmss') + '_' + ([Guid]::NewGuid().ToString('N').Substring(0, 6))
$dbName = "pgvector_eval_$runId"
$redisName = "heady-pgvector-eval-$runId"
$out = Join-Path $PSScriptRoot "results/pgvector_$runId"
$worker = $null
$redisStarted = $false
$state = [ordered]@{ database = $dbName; output = $out; started = (Get-Date).ToString('o'); steps = [ordered]@{} }

if ($GemmaUpgrade) { $ResumeLatest = $true }
if ($ResumeLatest) {
    $latest = Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'results') -Directory -Filter 'pgvector_*' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($null -eq $latest) { throw 'No existing evaluation run found.' }
    $out = $latest.FullName
    $previous = Get-Content -LiteralPath (Join-Path $out 'run_status.json') -Encoding utf8 -Raw | ConvertFrom-Json
    if (-not $previous.finished -or $previous.database -notmatch '^pgvector_eval_[0-9_]+[a-f0-9]+$') {
        throw 'Run is still active or is not an isolated evaluation database.'
    }
    $evidence = @(Get-Content -LiteralPath (Join-Path $out 'approval.jsonl') -Encoding utf8 | ForEach-Object { $_ | ConvertFrom-Json })
    $approvedRows = @($evidence | Where-Object type -eq 'approved_embedding')
    $scopeRows = @($evidence | Where-Object type -eq 'scope')
    if ($approvedRows.Count -ne 65 -or $scopeRows.Count -ne 40 -or
        @($scopeRows | Where-Object { -not $_.passed }).Count -ne 0 -or $evidence[-1].type -ne 'completed') {
        throw 'Approval/scope evidence is incomplete; refusing to skip approval.'
    }
    $dbName = $previous.database
    $state = [ordered]@{
        database = $dbName; output = $out; started = $previous.started; resumed = (Get-Date).ToString('o');
        previous_launcher_error = $previous.error; steps = [ordered]@{
            approval = [ordered]@{ status = 'completed_verified_from_jsonl'; approved_versions = $approvedRows.Count;
                scope_tests = $scopeRows.Count; original_exit_code = $previous.steps.approval.exit_code }
        }
    }
    if ($GemmaUpgrade) {
        $state.baseline_output = $out
        $out = Join-Path $PSScriptRoot "results/gemma_upgrade_$runId"
        $state.output = $out
        $state.started = (Get-Date).ToString('o')
    }
}

function Save-State {
    $state | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $out 'run_status.json') -Encoding utf8
}

function Invoke-Native {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
}

function Invoke-Evaluation {
    param([string]$Name, [string[]]$Arguments)
    $state.steps[$Name] = [ordered]@{ status = 'running'; started = (Get-Date).ToString('o') }
    Save-State
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    # A separate log is retained for every actual process, including failures.
    $log = Join-Path $out "$Name.log"
    # Native foreground execution exposes the actual exit code through LASTEXITCODE.
    # PowerShell 5 Start-Process can report a null ExitCode for an exited child.
    Push-Location $backend
    $oldErrorPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $python @Arguments 2>&1 | ForEach-Object { $_.ToString() } |
            Tee-Object -FilePath $log | ForEach-Object { Write-Host $_ }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $oldErrorPreference
        Pop-Location
    }
    $state.steps[$Name].status = if ($code -eq 0) { 'process_completed' } else { 'failed' }
    $state.steps[$Name].exit_code = $code
    $state.steps[$Name].finished = (Get-Date).ToString('o')
    Save-State
    return ($code -eq 0)
}

if (-not (Test-Path -LiteralPath $python)) { throw "Missing backend Python: $python" }
New-Item -Path $out -ItemType Directory -Force | Out-Null
Save-State
Push-Location $root
try {
    Write-Host "Evaluation results: $out" -ForegroundColor Cyan
    # Reuse the running PostgreSQL server, never its existing service database.
    $pgUser = (& docker compose exec -T postgres printenv POSTGRES_USER | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($pgUser)) { throw 'Cannot access running PostgreSQL container.' }
    if (-not $ResumeLatest) {
        Invoke-Native docker @('compose','exec','-T','postgres','createdb','-U',$pgUser,$dbName)
        foreach ($file in @('01_extensions.sql','02_schema.sql')) {
            Invoke-Native docker @('compose','exec','-T','postgres','psql','-U',$pgUser,'-d',$dbName,'-v','ON_ERROR_STOP=1','-f',"/docker-entrypoint-initdb.d/$file")
        }
        Invoke-Native docker @('compose','run','--rm','--no-deps','-e',"PGDATABASE=$dbName",'migrate')
    } else {
        Write-Host "Resuming existing database: $dbName (65 approved versions; 40 scope cases passed)"
    }

    # Dedicated temporary Redis container on a dynamically assigned host port:
    # no chance of an existing Celery worker consuming evaluation tasks.
    Invoke-Native docker @('run','-d','--rm','--name',$redisName,'-p','127.0.0.1::6379','redis:7.4-alpine')
    $redisStarted = $true
    $portMapping = (& docker port $redisName 6379/tcp | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $portMapping -notmatch '^127\.0\.0\.1:(\d+)$') { throw "Unexpected Redis port: $portMapping" }
    $redisPort = $Matches[1]
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        $pong = (& docker exec $redisName redis-cli ping | Out-String).Trim()
        if ($LASTEXITCODE -eq 0 -and $pong -eq 'PONG') { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { throw 'Dedicated Redis did not become ready.' }

    # Environment overrides only affect this PowerShell process and its children.
    $env:PYTHONPATH = $backend
    $env:PYTHONUTF8 = '1'
    $env:PYTHONUNBUFFERED = '1'
    # Do not write TLS session keys to a path inherited from the host.
    Remove-Item Env:SSLKEYLOGFILE -ErrorAction SilentlyContinue
    $env:POSTGRES_DB = $dbName
    $env:POSTGRES_HOST = '127.0.0.1'
    $pgPortMapping = (& docker compose port postgres 5432 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $pgPortMapping -notmatch ':(\d+)$') { throw "Unexpected PostgreSQL port: $pgPortMapping" }
    $env:POSTGRES_PORT = $Matches[1]
    $env:STORAGE_BACKEND = 'local'
    $env:LOCAL_STORAGE_DIR = Join-Path $backend "storage/$dbName"
    $env:REDIS_URL = "redis://127.0.0.1:$redisPort/1"
    $env:CELERY_BROKER_URL = $env:REDIS_URL
    $kordoc = Join-Path $backend 'storage/rag_baseline_kordoc/dist/cli.js'
    if (Test-Path -LiteralPath $kordoc) { $env:KORDOC_CLI = $kordoc }
    $state.redis = $redisName
    $state.storage = $env:LOCAL_STORAGE_DIR
    Save-State

    $scriptDir = $PSScriptRoot
    if (-not $ResumeLatest) {
        $workerLog = Join-Path $out 'worker.log'
        $workerErr = Join-Path $out 'worker.stderr.log'
        $worker = Start-Process -FilePath $python -ArgumentList @('-m','celery','-A','app.worker.celery_app','worker','-Q','embedding','-P','solo','-c','1','-l','info') `
            -WorkingDirectory $backend -RedirectStandardOutput $workerLog -RedirectStandardError $workerErr -WindowStyle Hidden -PassThru
        Start-Sleep -Seconds 4
        if ($worker.HasExited) { throw "Embedding worker exited. See $workerErr" }
        $approved = Invoke-Evaluation 'approval' @((Join-Path $scriptDir 'eval_pgvector_approval.py'),'--out',(Join-Path $out 'approval.jsonl'),'--timeout',"$EmbeddingTimeout")
        if (-not $approved) { throw 'Approval/embedding/scope evaluation failed. Inspect its actual logs; later evaluations require a complete corpus.' }
    }

    if ($GemmaUpgrade) {
        $reindexed = Invoke-Evaluation 'reindex' @((Join-Path $scriptDir 'eval_pgvector_reindex.py'),'--out',(Join-Path $out 'reindex.jsonl'))
        if (-not $reindexed) { throw 'Actual reindex failed; see its logs. Old baseline result files were preserved.' }
    }
    Invoke-Native docker @('compose','exec','-T','postgres','psql','-U',$pgUser,'-d',$dbName,'-v','ON_ERROR_STOP=1','-c','ANALYZE document_chunk; ANALYZE document; ANALYZE document_version;')
    $ann = Invoke-Evaluation 'ann' @((Join-Path $scriptDir 'eval_pgvector_ann.py'),'--out',(Join-Path $out 'ann.json'),'--repeats',"$Repeats")
    $modelArgs = @((Join-Path $scriptDir 'eval_pgvector_models.py'),'--out',(Join-Path $out 'models.json'))
    if (-not $SkipOpenAI) { $modelArgs += '--allow-openai' }
    $models = Invoke-Evaluation 'models' $modelArgs
    $retrieval = Invoke-Evaluation 'retrieval' @((Join-Path $scriptDir 'eval_retrieval.py'),'--out',(Join-Path $out 'retrieval.json'))

    $state.status = if ($ann -and $models -and $retrieval) { 'processes_completed_review_required' } else { 'partial_or_failed' }
    if (-not ($ann -and $models -and $retrieval)) { throw 'One or more actual evaluation processes failed; inspect run_status.json and logs.' }
} catch {
    $state.status = 'incomplete'
    $state.error = $_.Exception.Message
    Write-Host "`nEvaluation stopped: $($state.error)" -ForegroundColor Red
    throw
} finally {
    if ($null -ne $worker -and -not $worker.HasExited) { Stop-Process -Id $worker.Id -ErrorAction SilentlyContinue }
    if ($redisStarted) { & docker stop $redisName | Out-Null }
    $state.finished = (Get-Date).ToString('o')
    Save-State
    Pop-Location
    Write-Host "`nResults and logs: $out" -ForegroundColor Cyan
    Write-Host "Evaluation DB retained: $dbName"
}
