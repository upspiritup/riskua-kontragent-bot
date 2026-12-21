"""Тести deploy/ingest-cron.sh: журнал, сповіщення, захист від двох запусків, ротація.

Справжній docker не потрібен: у PATH лежить підробний, який записує свої аргументи і
завершується з потрібним кодом. Потрібні /bin/bash і /usr/bin/flock (util-linux), тож на
Windows тести пропускаються, а на CI (Linux) працюють. Команди — лише з рядків-літералів:
шляхи відносні до cwd, а змінне передається через оточення.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
FLOCK = Path("/usr/bin/flock")
FAKE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$FAKE_DOCKER_CALLS"
case "$*" in
    *riskua.bot.notify*) exit "${FAKE_NOTIFY_CODE:-0}" ;;
esac
echo "ingest output"
exit "${FAKE_INGEST_CODE:-0}"
"""
INGEST_CALL = "compose run --rm -T ingest edr"
MAX_LOG_BYTES = 5 * 1024 * 1024

pytestmark = pytest.mark.skipif(not FLOCK.exists(), reason="потрібні bash і flock (Linux)")


@pytest.fixture
def env(tmp_path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "RISKUA_LOG_DIR": str(tmp_path / "logs"),
        "FAKE_DOCKER_CALLS": str(tmp_path / "calls.txt"),
    }


def run(env: dict[str, str], ingest_code: int = 0, notify_code: int = 0) -> int:
    codes = {"FAKE_INGEST_CODE": str(ingest_code), "FAKE_NOTIFY_CODE": str(notify_code)}
    result = subprocess.run(
        ["/bin/bash", "deploy/ingest-cron.sh", "edr"], cwd=REPO, env={**env, **codes}, check=False
    )
    return result.returncode


def calls(env: dict[str, str]) -> list[str]:
    path = Path(env["FAKE_DOCKER_CALLS"])
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def log_text(env: dict[str, str]) -> str:
    return (Path(env["RISKUA_LOG_DIR"]) / "ingest-edr.log").read_text(encoding="utf-8")


def notify_call(code: int) -> str:
    return f"compose run --rm -T --no-deps bot python -m riskua.bot.notify edr {code}"


def test_success_writes_log_and_does_not_notify(env):
    assert run(env) == 0
    assert calls(env) == [INGEST_CALL]
    text = log_text(env)
    assert "edr: старт" in text
    assert "ingest output" in text
    assert "edr: код виходу 0" in text


@pytest.mark.parametrize("code", [1, 2, 125, 137])
def test_nonzero_exit_notifies_admin(env, code):
    assert run(env, ingest_code=code) == code
    assert calls(env) == [INGEST_CALL, notify_call(code)]


def test_failed_notification_is_logged_and_keeps_ingest_code(env):
    assert run(env, ingest_code=1, notify_code=1) == 1
    assert "сповіщення адміну не надіслано" in log_text(env)


def locked_by_nobody(log_dir: Path) -> bool:
    probe = subprocess.run(
        ["/usr/bin/flock", "-n", "ingest-edr.lock", "true"], cwd=log_dir, check=False
    )
    return probe.returncode == 0


def test_second_run_of_same_dataset_does_not_start(env):
    log_dir = Path(env["RISKUA_LOG_DIR"])
    log_dir.mkdir()
    holder = subprocess.Popen(["/usr/bin/flock", "ingest-edr.lock", "sleep", "30"], cwd=log_dir)
    try:
        # Чекаємо, доки тримач справді візьме блокування.
        deadline = time.monotonic() + 5
        while locked_by_nobody(log_dir):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert run(env) == 75
    finally:
        holder.kill()
        holder.wait()
    assert calls(env) == [notify_call(75)]
    assert "попередній запуск ще триває" in log_text(env)


def test_large_log_is_rotated(env):
    log_dir = Path(env["RISKUA_LOG_DIR"])
    log_dir.mkdir()
    (log_dir / "ingest-edr.log").write_bytes(b"x" * (MAX_LOG_BYTES + 1))
    (log_dir / "ingest-edr.log.1").write_text("older", encoding="utf-8")
    assert run(env) == 0
    assert (log_dir / "ingest-edr.log.1").stat().st_size == MAX_LOG_BYTES + 1
    assert (log_dir / "ingest-edr.log.2").read_text(encoding="utf-8") == "older"
    assert "ingest output" in log_text(env)
    assert len(log_text(env)) < MAX_LOG_BYTES
