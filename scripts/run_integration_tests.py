"""Run live Redis 8.2 and PostgreSQL 18 integration tests locally."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

REDIS_IMAGE = "redis:8.2-alpine"
POSTGRES_IMAGE = "pgvector/pgvector:pg18"
HEALTH_TIMEOUT_SECONDS = 90


def _run_docker(*arguments: str, capture_output: bool = True) -> str:
    try:
        completed = subprocess.run(
            ["docker", *arguments],
            check=True,
            capture_output=capture_output,
            text=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError(
            "Docker CLI is not installed or not available on PATH."
        ) from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or str(error)).strip()
        raise RuntimeError(f"Docker command failed: {detail}") from error
    return completed.stdout.strip() if capture_output else ""


def _start_container(*arguments: str) -> str:
    container_id = _run_docker("run", "--detach", "--rm", *arguments)
    if not re.fullmatch(r"[0-9a-f]{12,64}", container_id):
        raise RuntimeError(
            f"Docker returned an unexpected container ID: {container_id}"
        )
    return container_id


def _wait_until_healthy(container_id: str, service: str) -> None:
    deadline = time.monotonic() + HEALTH_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = _run_docker(
            "inspect",
            "--format",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
            container_id,
        )
        if status == "healthy":
            return
        if status in {"dead", "exited"}:
            logs = _run_docker("logs", container_id)
            raise RuntimeError(f"{service} exited before becoming healthy:\n{logs}")
        time.sleep(1)
    raise RuntimeError(
        f"{service} did not become healthy within {HEALTH_TIMEOUT_SECONDS}s."
    )


def _published_port(container_id: str, container_port: int) -> int:
    mapping = _run_docker("port", container_id, f"{container_port}/tcp")
    match = re.search(r"127\.0\.0\.1:(\d+)", mapping)
    if not match:
        raise RuntimeError(f"Unexpected Docker port mapping: {mapping}")
    return int(match.group(1))


def _stop_containers(container_ids: list[str]) -> None:
    if not container_ids:
        return
    subprocess.run(
        ["docker", "stop", "--time", "10", *container_ids],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main() -> int:
    repository_root = Path(__file__).resolve().parents[1]
    suffix = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    postgres_name = f"catchnext-analyze-postgres-{suffix}"
    redis_name = f"catchnext-analyze-redis-{suffix}"
    container_ids: list[str] = []

    try:
        postgres_id = _start_container(
            "--name",
            postgres_name,
            "--publish",
            "127.0.0.1::5432",
            "--env",
            "POSTGRES_DB=weasel_test",
            "--env",
            "POSTGRES_USER=weasel",
            "--env",
            "POSTGRES_PASSWORD=weasel",
            "--health-cmd",
            "pg_isready -U weasel -d weasel_test",
            "--health-interval",
            "2s",
            "--health-timeout",
            "3s",
            "--health-retries",
            "30",
            POSTGRES_IMAGE,
        )
        container_ids.append(postgres_id)

        redis_id = _start_container(
            "--name",
            redis_name,
            "--publish",
            "127.0.0.1::6379",
            "--health-cmd",
            "redis-cli ping",
            "--health-interval",
            "2s",
            "--health-timeout",
            "3s",
            "--health-retries",
            "30",
            REDIS_IMAGE,
        )
        container_ids.append(redis_id)

        _wait_until_healthy(postgres_id, "PostgreSQL 18")
        _wait_until_healthy(redis_id, "Redis 8.2")

        postgres_port = _published_port(postgres_id, 5432)
        redis_port = _published_port(redis_id, 6379)
        environment = os.environ.copy()
        environment.update(
            {
                "TEST_DB_URL": (
                    f"jdbc:postgresql://127.0.0.1:{postgres_port}/weasel_test"
                ),
                "TEST_DB_USERNAME": "weasel",
                "TEST_DB_PASSWORD": "weasel",
                "SEARCH_IDEMPOTENCY_REDIS_TEST_HOST": "127.0.0.1",
                "SEARCH_IDEMPOTENCY_REDIS_TEST_PORT": str(redis_port),
                "SEARCH_IDEMPOTENCY_REDIS_TEST_DATABASE": "0",
            }
        )

        completed = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-m", "integration"],
            cwd=repository_root,
            env=environment,
            check=False,
        )
        return completed.returncode
    except RuntimeError as error:
        print(f"Integration test setup failed: {error}", file=sys.stderr)
        return 1
    finally:
        _stop_containers(container_ids)


if __name__ == "__main__":
    raise SystemExit(main())
