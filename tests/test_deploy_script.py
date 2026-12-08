"""Tests for ``scripts/deploy.sh``.

Only safe invocations are exercised here: ``--help``, ``--dry-run``,
``--dry-run --skip-tests``, ``--dry-run --rollback`` and invalid options.
A real deploy (which would touch the production server) is never run.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/deploy.sh"
TIMEOUT = 60


def run_deploy(*args: str, **env_overrides: str) -> subprocess.CompletedProcess[str]:
    """Run the deploy script with a clean DEPLOY_* environment."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("DEPLOY_")}
    for key in ("PYTHON", "ALLOW_DIRTY"):
        env.pop(key, None)
    env.update({key: str(value) for key, value in env_overrides.items()})
    return subprocess.run(
        ["bash", SCRIPT, *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=env,
        timeout=TIMEOUT,
    )


def fake_ssh(tmp_path: Path) -> tuple[Path, Path]:
    """Create an ssh stand-in that records any invocation."""
    marker = tmp_path / "ssh-called"
    fake = tmp_path / "ssh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(marker))}\n'
        "exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake, marker


def test_script_has_valid_bash_syntax() -> None:
    result = subprocess.run(
        ["bash", "-n", SCRIPT],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=TIMEOUT,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_help_prints_usage_and_flags() -> None:
    result = run_deploy("--help")

    assert result.returncode == 0, result.stderr
    assert "Usage: scripts/deploy.sh" in result.stdout
    for flag in ("--help", "--dry-run", "--skip-tests", "--install-deps", "--rollback"):
        assert flag in result.stdout, flag
    for variable in (
        "DEPLOY_HOST",
        "DEPLOY_SSH",
        "DEPLOY_PATH",
        "DEPLOY_SERVICE",
        "DEPLOY_KEEP_BACKUPS",
    ):
        assert variable in result.stdout, variable


def test_dry_run_skip_tests_prints_every_step() -> None:
    result = run_deploy(
        "--dry-run",
        "--skip-tests",
        DEPLOY_SSH="/nonexistent/ssh-binary",
    )

    assert result.returncode == 0, result.stderr
    assert "error:" not in result.stderr
    output = result.stdout

    steps = (
        "Creating server backup",
        "Streaming git archive",
        "Writing REVISION",
        "Removing legacy files",
        "Checking server dependencies",
        "Restarting",
        "journalctl",
    )
    positions = []
    for step in steps:
        assert step in output, f"missing step in dry-run output: {step}"
        positions.append(output.index(step))
    assert positions == sorted(positions), "deploy steps are out of order"

    # The backup must be streamed with tar and must skip SQLite sidecars.
    assert "tar -czf" in output
    assert "*.db*" in output
    assert "git archive --format=tar HEAD" in output
    assert "--exclude='./.env'" in output

    # The archive is streamed into the deploy path.
    archive_line = next(
        line for line in output.splitlines() if "git archive --format=tar HEAD" in line
    )
    tokens = shlex.split(archive_line)
    assert tokens[-2] == "kunetska@192.168.1.106"
    # The printed remote command must still parse as "tar -xf - -C <path>".
    assert shlex.split(tokens[-1]) == [
        "tar",
        "-xf",
        "-",
        "-C",
        "/home/kunetska/sanya-bot",
    ]

    # The deployed commit is recorded on the server, inside DEPLOY_PATH.
    revision_line = next(
        line
        for line in output.splitlines()
        if "printf" in line and "REVISION" in line
    )
    assert "'/home/kunetska/sanya-bot/REVISION'" in revision_line
    assert "${" not in revision_line
    assert "git archive --format=tar HEAD |" in output
    archive_lines = [
        line for line in output.splitlines() if "git archive --format=tar HEAD" in line
    ]
    assert all("REVISION" not in line for line in archive_lines)

    # Legacy files are cleaned up remotely, not locally.
    legacy_line = next(line for line in output.splitlines() if "cases.jsonl" in line)
    assert "scripts/eval/cases.jsonl" in legacy_line
    assert "pytest.ini" in legacy_line

    # Dry-run must never reach the server: the ssh binary does not exist at all.
    assert result.returncode == 0


def test_dry_run_checks_server_dependencies_before_restart() -> None:
    result = run_deploy(
        "--dry-run",
        "--skip-tests",
        DEPLOY_SSH="/nonexistent/ssh-binary",
    )

    assert result.returncode == 0, result.stderr
    output = result.stdout

    # The venv is import-checked on the server before the service restarts.
    assert "venv/bin/python -c 'import httpx, aiogram, aiohttp_socks'" in output
    assert "Checking server dependencies" in output
    assert output.index("import httpx") < output.index(
        "Restarting"
    ), "dependency check must run before the restart"

    # Without --install-deps a normal deploy never runs pip.
    assert "pip install" not in output
    assert "Skipping dependency installation" in output


def test_dry_run_install_deps_prints_pip_install() -> None:
    result = run_deploy(
        "--dry-run",
        "--skip-tests",
        "--install-deps",
        DEPLOY_SSH="/nonexistent/ssh-binary",
    )

    assert result.returncode == 0, result.stderr
    output = result.stdout

    assert "Installing server dependencies from requirements.txt" in output
    assert (
        "venv/bin/python -m pip install --disable-pip-version-check --quiet "
        "-r requirements.txt" in output
    )
    assert "Skipping dependency installation" not in output
    assert output.index("pip install") < output.index(
        "import httpx"
    ), "pip install must run before the import check"
    assert output.index("import httpx") < output.index("Restarting")


@pytest.mark.parametrize(
    "args",
    [
        ("--dry-run",),
        ("--dry-run", "--skip-tests"),
        ("--dry-run", "--rollback"),
        ("--dry-run", "--skip-tests", "--rollback"),
    ],
)
def test_dry_run_does_not_invoke_ssh(tmp_path: Path, args: tuple[str, ...]) -> None:
    ssh, marker = fake_ssh(tmp_path)

    result = run_deploy(*args, DEPLOY_SSH=str(ssh), PYTHON="/nonexistent/python")

    assert result.returncode == 0, result.stderr
    assert not marker.exists(), f"dry-run called ssh: {marker.read_text()}"
    assert str(ssh) in result.stdout  # the command is printed, just not executed


def test_dry_run_does_not_run_tests() -> None:
    result = run_deploy("--dry-run", PYTHON="/nonexistent/python")

    assert result.returncode == 0, result.stderr
    assert "/nonexistent/python -m pytest -q" in result.stdout


def test_dry_run_rollback_mentions_newest_backup() -> None:
    result = run_deploy(
        "--dry-run",
        "--rollback",
        DEPLOY_SSH="/nonexistent/ssh-binary",
    )

    assert result.returncode == 0, result.stderr
    output = result.stdout.lower()
    assert "newest backup" in output
    assert "tar -xzf" in output
    assert "sanya-bot-backup-*.tgz" in output
    assert "restarting" in output


def test_unknown_option_exits_2() -> None:
    result = run_deploy("--definitely-not-an-option")

    assert result.returncode == 2
    assert "unknown option: --definitely-not-an-option" in result.stderr
    assert "Creating server backup" not in result.stdout


def test_keep_backups_zero_is_rejected(tmp_path: Path) -> None:
    ssh, marker = fake_ssh(tmp_path)

    result = run_deploy(
        "--dry-run",
        "--skip-tests",
        DEPLOY_KEEP_BACKUPS="0",
        DEPLOY_SSH=str(ssh),
    )

    assert result.returncode != 0
    assert result.returncode != 127, "script tried to run a missing binary"
    assert "DEPLOY_KEEP_BACKUPS" in result.stderr
    assert "Creating server backup" not in result.stdout
    assert not marker.exists()
