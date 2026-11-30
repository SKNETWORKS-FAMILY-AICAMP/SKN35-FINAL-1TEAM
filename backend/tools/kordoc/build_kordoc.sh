#!/usr/bin/env bash
# 수정판 kordoc 빌드 (macOS·Linux) — 원본 chrisryugj/kordoc 3b3f960 + kordoc-fork-3b3f960.patch
#
#   사용: bash build_kordoc.sh [설치 폴더]        (기본: ~/.cache/skn35-kordoc — 저장소 밖)
#   결과: <설치 폴더>/dist/cli.js  → 백엔드 .env 의 KORDOC_CLI 에 이 절대 경로를 넣는다 (마지막에 출력됨)
#         Docker 에서는 예: bash build_kordoc.sh /opt/kordoc
#   필요: git, Node.js 20 이상
#
# 원본을 받아 패치를 적용하고 빌드한다. npm 설치 스크립트는 실행하지 않는다(--ignore-scripts).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${1:-${XDG_CACHE_HOME:-$HOME/.cache}/skn35-kordoc}"
mkdir -p "$(dirname "$DEST")"
DEST="$(cd "$(dirname "$DEST")" && pwd)/$(basename "$DEST")"   # 절대 경로로
BASE_COMMIT="3b3f960"
PATCH="$HERE/kordoc-fork-$BASE_COMMIT.patch"

node_major=$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)
if [ "$node_major" -lt 20 ]; then
  echo "Node.js 20 이상이 필요합니다 (지금: $(node -v 2>/dev/null || echo 없음))" >&2
  exit 1
fi
[ -f "$PATCH" ] || { echo "패치 파일이 없습니다: $PATCH" >&2; exit 1; }

if [ -e "$DEST" ]; then
  echo "이미 있습니다: $DEST (지우고 다시 실행하세요)" >&2
  exit 1
fi

git clone -q https://github.com/chrisryugj/kordoc.git "$DEST"
cd "$DEST"
git checkout -q "$BASE_COMMIT"
git apply "$PATCH"
npm ci --ignore-scripts --no-audit --no-fund
npm run build

# 수정판 테스트만 빠르게 확인 (전체는 npm test, 수 분)
node --import tsx --test tests/fork-role-equation-caption.test.ts tests/regress-issue-47.test.ts tests/record.test.ts

echo
echo "완료: KORDOC_CLI=$DEST/dist/cli.js"
