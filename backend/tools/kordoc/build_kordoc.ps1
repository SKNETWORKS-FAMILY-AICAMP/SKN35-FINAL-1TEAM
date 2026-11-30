# 수정판 kordoc 빌드 (Windows PowerShell) — 원본 chrisryugj/kordoc 3b3f960 + kordoc-fork-3b3f960.patch
#
#   사용: powershell -ExecutionPolicy Bypass -File build_kordoc.ps1 [-Dest 설치폴더]   (기본: %LOCALAPPDATA%\skn35-kordoc — 저장소 밖)
#   결과: <설치폴더>\dist\cli.js  → 백엔드 .env 의 KORDOC_CLI 에 이 절대 경로를 넣는다 (마지막에 출력됨)
#   필요: git, Node.js 20 이상
param([string]$Dest = (Join-Path $env:LOCALAPPDATA "skn35-kordoc"))
$ErrorActionPreference = "Stop"
$Dest = [System.IO.Path]::GetFullPath($Dest)   # 절대 경로로 (KORDOC_CLI 에 그대로 넣을 수 있게)

$BaseCommit = "3b3f960"
$Patch = Join-Path $PSScriptRoot "kordoc-fork-$BaseCommit.patch"

$major = 0
try { $major = [int](node -p "process.versions.node.split('.')[0]") } catch {}
if ($major -lt 20) { throw "Node.js 20 이상이 필요합니다" }
if (-not (Test-Path $Patch)) { throw "패치 파일이 없습니다: $Patch" }
if (Test-Path $Dest) { throw "이미 있습니다: $Dest (지우고 다시 실행하세요)" }

git clone -q https://github.com/chrisryugj/kordoc.git $Dest
Push-Location $Dest
try {
    git checkout -q $BaseCommit
    # 패치는 LF 줄바꿈 — Windows git 의 autocrlf 와 상관없이 적용되게 한다
    git apply --ignore-whitespace $Patch
    npm ci --ignore-scripts --no-audit --no-fund
    npm run build
    node --import tsx --test tests/fork-role-equation-caption.test.ts tests/regress-issue-47.test.ts tests/record.test.ts
} finally { Pop-Location }

Write-Host ""
Write-Host "완료: KORDOC_CLI=$Dest\dist\cli.js"
