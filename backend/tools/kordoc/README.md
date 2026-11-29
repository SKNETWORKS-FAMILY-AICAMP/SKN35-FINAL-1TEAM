# kordoc 수정판 — HWP·HWPX 파싱 엔진

HWP·HWPX 문서는 [kordoc](https://github.com/chrisryugj/kordoc)(MIT)을 우리 서비스에 맞게 고친 **수정판**으로 읽는다.
kordoc은 Node.js 프로그램이라, 서버마다 **Node 20 설치 + 빌드 한 번**이 필요하다. 이 폴더는 그 재료다.

| 파일 | 역할 |
|---|---|
| `kordoc-fork-3b3f960.patch` | 원본(3b3f960, v4.25.31) 대비 고친 부분 (14파일, +161/−16줄) |
| `build_kordoc.sh` | macOS·Linux·Docker 빌드 |
| `build_kordoc.ps1` | Windows 빌드 |

## 빌드

macOS·Linux:
```bash
bash backend/tools/kordoc/build_kordoc.sh
```
Windows (PowerShell):
```powershell
powershell -ExecutionPolicy Bypass -File backend\tools\kordoc\build_kordoc.ps1
```

- 원본을 받아 패치를 적용하고 빌드한 뒤, 수정판 테스트를 돌린다 (npm 설치 스크립트는 실행하지 않음)
- 결과는 **저장소 밖**에 생긴다: macOS `~/.cache/skn35-kordoc`, Windows `%LOCALAPPDATA%\skn35-kordoc`
  (다른 위치: 첫 인자 / `-Dest`. Docker 예: `bash build_kordoc.sh /opt/kordoc`)
- 마지막에 출력되는 경로를 `.env`에 넣는다: `KORDOC_CLI=<빌드 폴더>/dist/cli.js`
- 백엔드 Settings는 `.env`를 `os.environ`에 넣지 않으므로 파서에 경로를 넘긴다:
  `KordocParser(KordocCliClient(cli=settings.KORDOC_CLI))`
- 파서 버전은 `4.25.31+skn35`로 기록된다 (`+skn35` = 수정판)

## 왜 이 방식인가 (Node·빌드가 필요한 이유)

### 처음 검토한 방식: Python만으로 읽기

설치가 간단한 방식을 먼저 검토했다.
- **HWPX**: zip 안 XML을 직접 읽는 자체 파서 (`app/pipeline/parsing/hwp/hwpx_parser.py`, 지금은 비교·대체용으로 남겨 둠)
- **HWP**: 순수 Python 라이브러리(syhwp 등)
- **kordoc**: 필요한 알고리즘만 Python으로 옮겨 씀

`pip` 설치만으로 끝나고 Node가 필요 없다는 장점이 있었지만, 우리 서비스와 맞지 않았다.

### 맞지 않았던 이유

**1. 같은 문서가 형식에 따라 다른 결과를 낸다**
우리 서비스의 핵심은 **변경 비교(diff)**다. 같은 문서를 HWP로 올렸다가 HWPX로 다시 올리면 "변경 0건"이 나와야 한다.
형식마다 엔진이 다르면 표 병합·줄바꿈·머리말 처리가 달라져, 내용은 그대로인데 가짜 변경이 생긴다.
검색(RAG)용이라면 조금 달라도 괜찮지만, 변경 알림 서비스에서는 그대로 오알림이 된다.

**2. HWP 표 병합을 못 읽는다**
순수 Python HWP 라이브러리는 표 병합 칸을 제대로 읽지 못했다 (검토한 공개 비교 측정에서 표 구조 4/8, 병합 칸 0/23).
우리 diff는 표를 "행 단위 `열 이름: 값`"으로 비교하므로, 병합이 틀리면 표 변경 감지가 크게 틀어진다.
공문서·산출물은 병합 표가 많다.

**3. kordoc을 Python으로 옮기면 사실상 새로 짜는 일이다**
필요한 알고리즘 몇 개만 옮기는 것은 가능하지만, HWP·HWPX 읽기 전체를 맡기려면 kordoc의 해당 부분(약 3만 줄)을 옮겨야 한다.
우리가 고친 것은 그중 160줄뿐이다.

### 그래서: kordoc 수정판을 그대로 실행한다

- HWP·HWPX **둘 다 같은 엔진(kordoc)**으로 읽는다 → 같은 문서는 형식과 상관없이 같은 결과
- 원본 kordoc에서 두 형식의 결과가 달랐던 부분을 고쳤다 (패치):
  머리말·꼬리말 표시, 수식 캡션, 덧말, 그림 캡션, 병합이 덮는 끝 열, 레이아웃 표, 수식 앞 줄바꿈, 레코드 상한 경고
- 대가: Node 20 + 빌드 한 번 (이 폴더의 스크립트)

### 결과 (로컬 측정)

| 항목 | 결과 |
|---|---|
| 같은 문서 HWP·HWPX 쌍 (공개 샘플 191쌍) | 187쌍(97.9%) diff 변경 0건 (수정 전 164쌍, 85.9%) |
| 공문서 HWPX 시험셋 39건 (표 394개) | 글자 100%, 표 모양 98.9%, 병합 100%, 칸 97.7% |
| 변경 탐지 (정답 172건) | 재현율 99.6%, 위치 99.6% |
| kordoc 자체 테스트 | 5,406개 통과 |

## 패치 다시 만들기

원본 kordoc을 `3b3f960`에 체크아웃하고 수정한 뒤:
```bash
git add -A && git diff --cached --binary > kordoc-fork-3b3f960.patch
```
패치 안 테스트 샘플은 MIT·Apache 라이선스만 쓴다 (rhwp, hwplib, hwpxlib).
