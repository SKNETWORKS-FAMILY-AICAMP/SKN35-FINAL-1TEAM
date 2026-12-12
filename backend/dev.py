"""로컬 개발 서버를 한 번에 띄운다 (macOS·Windows 공용). backend/에서:

    uv run python dev.py              # DB·Redis·clamd(docker compose) → API(uvicorn --reload) + 워커(Celery)
    uv run python dev.py --port 8001  # API 포트만 바꿀 때
    uv run python dev.py --no-embedding  # 임베딩 워커·Beat 없이 (HF 접근 권한이 없을 때)

- DB·Redis·clamd는 docker compose로 띄우고 건강 검사(healthcheck)가 통과할 때까지 기다린다. 이미 떠 있으면 그대로 쓴다.
  그다음 스키마 마이그레이션(compose의 migrate, 한 번 돌고 끝남)을 실행하고, 실패하면 API·워커를 띄우지 않는다.
  Ctrl+C로 끌 때 DB·Redis·clamd는 끄지 않는다 (다음 실행이 빠르고 데이터가 남는다). 끄려면 루트에서 docker compose stop
- 워커는 parse·default 큐를 스레드 4개로 처리한다 (Windows는 Celery 기본 방식(prefork)이 안 돼서 threads로 통일).
- 임베딩 워커(embedding 큐, 한 번에 하나)와 Beat(예약 작업)도 함께 띄운다. 승인돼 HEAD가 된 문서가 청크·벡터로 저장된다.
  EmbeddingGemma는 HF 접근 승인이 필요한 모델이라 처음 한 번 HF_TOKEN(또는 hf auth login)으로 내려받아야 한다.
- uvicorn은 코드가 바뀌면 다시 뜨지만 워커는 아니다. 파서·워커 코드를 고쳤으면 Ctrl+C 후 다시 실행한다.
- 둘 중 하나가 죽으면 나머지도 끄고 끝낸다 (한쪽만 살아 있으면 "분석 중"에서 멈춘 것처럼 보인다).
- Ctrl+C뿐 아니라 터미널 창·탭을 닫거나(SIGHUP) kill(SIGTERM)해도 API·워커를 같이 끈다.
  강제 종료(kill -9)처럼 정리할 틈이 없었으면, 다음 실행 때 지난번에 남은 API·워커(부모 없는 프로세스)를 먼저 끈다 (macOS·Linux).
  Windows는 콘솔 창을 닫으면 같은 콘솔의 자식도 함께 꺼진다.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
IS_WINDOWS = os.name == "nt"
STOP_TIMEOUT_SECONDS = 10


def say(text: str) -> None:
    """터미널이 이미 닫혔으면(출력 실패) 조용히 넘어간다. 정리 도중 출력 오류로 멈추지 않게."""
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


def log(message: str) -> None:
    say(f"[dev] {message}")


def _stop_signal(signum, frame) -> None:
    raise KeyboardInterrupt  # Ctrl+C와 같은 길로 정리한다


def api_args(port: int) -> list[str]:
    return ["-m", "uvicorn", "app.main:app", "--reload", "--port", str(port)]


WORKER_ARGS = [
    "-m", "celery", "-A", "app.worker.celery_app", "worker",
    "-Q", "analyze,parse,default", "--pool=threads", "-c", "4", "-n", "worker@%h", "-l", "info",
]
# 임베딩 워커: 승인돼 HEAD가 된 문서를 청크로 나눠 벡터로 저장한다 (app/worker/tasks/embedding.py).
# 분석 워커와 나누는 이유: 한 건이 길고(최대 30분) 모델(EmbeddingGemma)을 메모리에 올리므로, 분석 스레드와 같이 돌면
# 사용자가 기다리는 분석이 밀린다. 운영(docker-compose.prod.yml의 embedding-worker)과 같은 구성이다.
# solo: 한 번에 하나만 처리하고 Windows에서도 돈다.
EMBEDDING_WORKER_ARGS = [
    "-m", "celery", "-A", "app.worker.celery_app", "worker",
    "-Q", "embedding", "--pool=solo", "-n", "embedding@%h", "-l", "info",
]
# Beat: 예약 작업 (celery_app.beat_schedule). 임베딩 누락분 재요청(30분), 멈춘 분석 정리(5분), 새벽 정리 작업.
# 예약 기록 파일은 저장소 밖 임시 폴더에 둔다.
BEAT_ARGS = [
    "-m", "celery", "-A", "app.worker.celery_app", "beat", "-l", "info",
    "-s", str(Path(tempfile.gettempdir()) / "heady-celerybeat-schedule"),
]


def leftover_pids() -> list[int]:
    """지난 dev.py 실행에서 남은 API·워커: 이 backend/.venv의 python으로 위 명령을 실행 중이고 부모가 없는(PPID 1) 프로세스."""
    if IS_WINDOWS:
        return []
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], check=False, capture_output=True, text=True).stdout
    signatures = (" ".join(api_args(0)[:4]), *(" ".join(args) for args in (WORKER_ARGS, EMBEDDING_WORKER_ARGS, BEAT_ARGS)))
    venv = str(BACKEND_DIR / ".venv")  # 다른 프로젝트의 uvicorn·celery는 건드리지 않는다
    pids = []
    for line in out.splitlines():
        pid, ppid, command = line.strip().split(None, 2)
        if ppid == "1" and command.startswith(venv) and any(sig in command for sig in signatures):
            pids.append(int(pid))
    return pids


def stop_leftovers() -> None:
    pids = leftover_pids()
    if not pids:
        return
    log(f"지난번에 남은 API·워커를 끕니다 (PID {', '.join(map(str, pids))})")
    for pid in pids:
        try:
            os.killpg(pid, signal.SIGTERM) if os.getpgid(pid) == pid else os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline and any(_alive(pid) for pid in pids):
        time.sleep(0.3)
    for pid in pids:
        if _alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL) if os.getpgid(pid) == pid else os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# 계속 떠 있어야 하는 서비스. 한 번 돌고 끝나는 migrate는 --wait가 "종료됨"을 실패로 보므로 따로 돌린다
INFRA_SERVICES = ["postgres", "redis", "clamd"]
MIGRATE_SERVICE = "migrate"


def start_infra() -> None:
    """DB·Redis·clamd를 healthy가 될 때까지 띄운 뒤, 스키마 마이그레이션(migrate)을 끝까지 실행한다."""
    if shutil.which("docker") is None:
        sys.exit("[dev] docker 명령을 찾을 수 없습니다. Docker Desktop을 설치·실행한 뒤 다시 시도하세요.")
    if not (ROOT_DIR / ".env").exists():
        sys.exit("[dev] 프로젝트 루트에 .env가 없습니다. .env.example을 복사해 값을 채운 뒤 다시 실행하세요.")
    log(f"DB·Redis·clamd 시작 (docker compose up -d --wait {' '.join(INFRA_SERVICES)})")
    result = subprocess.run(
        ["docker", "compose", "up", "-d", "--wait", *INFRA_SERVICES], check=False, cwd=ROOT_DIR
    )
    if result.returncode != 0:
        sys.exit("[dev] DB·Redis·clamd를 띄우지 못했습니다. Docker Desktop이 켜져 있는지, 위 compose 로그를 확인하세요.")
    log(f"스키마 마이그레이션 실행 (docker compose run --rm {MIGRATE_SERVICE})")
    result = subprocess.run(
        ["docker", "compose", "run", "--rm", MIGRATE_SERVICE], check=False, cwd=ROOT_DIR
    )
    if result.returncode != 0:
        sys.exit("[dev] 스키마 마이그레이션이 실패했습니다. 위 psql 로그를 확인하세요 (docker/postgres/migrations).")


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def spawn(name: str, args: list[str]) -> subprocess.Popen:
    """자식 프로세스를 띄우고 출력 줄마다 [이름]을 붙여 보여 준다."""
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    # macOS·Linux: 따로 프로세스 그룹을 만들어 uvicorn 리로더의 자식까지 한 번에 끈다
    # Windows: 같은 콘솔에 두면 Ctrl+C가 자식에게도 그대로 간다
    extra = {} if IS_WINDOWS else {"start_new_session": True}
    proc = subprocess.Popen(
        [sys.executable, *args],
        cwd=BACKEND_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **extra,
    )

    def pump() -> None:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace").rstrip()
            say(f"[{name}] {line}")

    threading.Thread(target=pump, daemon=True).start()
    return proc


def stop(procs: dict[str, subprocess.Popen]) -> None:
    """부드럽게 끄고(SIGTERM: uvicorn·Celery 모두 정상 종료. SIGINT는 백그라운드 실행 때 무시될 수 있다), 시간 안에 안 꺼지면 강제로 끈다. 자식의 자식(uvicorn 리로더)까지."""
    for proc in procs.values():
        if proc.poll() is None and not IS_WINDOWS:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    for name, proc in procs.items():
        try:
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            log(f"{name}이(가) 꺼지지 않아 강제로 끕니다")
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], check=False, capture_output=True)
            else:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="로컬 DB·Redis·clamd·API·워커를 한 번에 띄운다")
    parser.add_argument("--port", type=int, default=8000, help="API 포트 (기본 8000)")
    parser.add_argument(
        "--no-embedding", action="store_true",
        help="임베딩 워커·Beat를 띄우지 않는다 (HF 접근 권한이 없거나 메모리를 아낄 때)",
    )
    args = parser.parse_args()

    stop_leftovers()
    if port_in_use(args.port):
        sys.exit(f"[dev] {args.port} 포트를 이미 쓰고 있습니다. 따로 띄운 uvicorn을 끄거나 --port로 바꾸세요.")
    start_infra()

    # 터미널을 닫거나(SIGHUP) kill(SIGTERM)해도 Ctrl+C처럼 자식을 끄고 나간다
    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop_signal)

    procs = {"api": spawn("api", api_args(args.port)), "worker": spawn("worker", WORKER_ARGS)}
    if not args.no_embedding:
        procs["embedding"] = spawn("embedding", EMBEDDING_WORKER_ARGS)
        procs["beat"] = spawn("beat", BEAT_ARGS)
    log(f"API http://localhost:{args.port}/docs · {', '.join(list(procs)[1:])} 실행 중 · 끄려면 Ctrl+C")

    exit_code = 0
    try:
        while True:
            dead = [name for name, proc in procs.items() if proc.poll() is not None]
            if dead:
                log(f"{', '.join(dead)}이(가) 멈췄습니다. 나머지도 끕니다 (위 [{dead[0]}] 로그를 확인하세요)")
                exit_code = 1
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        log("끄는 중…")
    finally:
        stop(procs)
    log("API·워커를 껐습니다 (DB·Redis·clamd는 그대로, 끄려면 프로젝트 루트에서 docker compose stop)")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
