"""Run isolated MCP tests without inheriting production connection settings.

Run from backend: .venv/Scripts/python.exe tools/run_mcp_tests.py [pytest options]
External models/LLM, Redis and S3 are replaced by test fixtures.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--report-name", default="mcp-results")
    options, pytest_options = parser.parse_known_args()
    if not options.report_name or any(
        char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        for char in options.report_name
    ):
        parser.error("--report-name must contain only letters, digits, - or _")
    backend = Path(__file__).resolve().parents[1]
    os.chdir(backend)
    os.environ.update(
        {
            "POSTGRES_USER": "test",
            "POSTGRES_PASSWORD": "test",
            "POSTGRES_DB": "test",
            "POSTGRES_HOST": "127.0.0.1",
            "JWT_SECRET_KEY": "isolated-mcp-test-key-" * 3,
            "MCP_PUBLIC_BASE_URL": "http://127.0.0.1:8000",
            "MCP_ALLOWED_HOSTS": "127.0.0.1:*,localhost:*,[::1]:*",
            "MCP_ALLOWED_ORIGINS": "http://127.0.0.1:*,http://localhost:*,http://[::1]:*",
            "STORAGE_BACKEND": "local",
            "MAIL_ENABLED": "false",
            "CLAMAV_ENABLED": "false",
            "LANGSMITH_TRACING": "false",
            "OPENAI_API_KEY": "",
            "REDIS_URL": "redis://127.0.0.1:1/0",
            "CELERY_BROKER_URL": "memory://",
            "AWS_ACCESS_KEY_ID": "isolated-test",
            "AWS_SECRET_ACCESS_KEY": "isolated-test",
            "AWS_SESSION_TOKEN": "",
            "AWS_EC2_METADATA_DISABLED": "true",
            "PYTHONIOENCODING": "utf-8",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
        }
    )
    output = backend.parent / "output" / "test-results"
    output.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-u",
        "-m",
        "pytest",
        "app/mcp/tests",
        "-q",
        "--tb=short",
        "-o",
        "asyncio_default_fixture_loop_scope=function",
        f"--junitxml={output / (options.report_name + '.xml')}",
        *pytest_options,
    ]
    with (
        (output / (options.report_name + ".log")).open("w", encoding="utf-8") as log,
        subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as process,
    ):
        for chunk in iter(lambda: process.stdout.read(1), ""):
            log.write(chunk)
            log.flush()
            print(chunk, end="", flush=True)
        return process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
