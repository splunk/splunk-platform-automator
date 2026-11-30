"""Local tests for live-deployment incremental fail-fast, archives, and prune."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

pytestmark = pytest.mark.local

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_incremental_key_serial_second_topology_still_runs(tmp_path):
    """Under -n 1 the class parent is shared; topology B must still run step 1."""
    conftest_src = PROJECT_ROOT / "tests" / "conftest.py"
    tests_dir = str(PROJECT_ROOT / "tests")
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    incremental: sequential fail-fast\n",
        encoding="utf-8",
    )
    (tmp_path / "conftest.py").write_text(
        "import importlib.util\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {tests_dir!r})\n"
        f"spec = importlib.util.spec_from_file_location('spa_live_conftest', Path({str(conftest_src)!r}))\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "pytest_runtest_makereport = mod.pytest_runtest_makereport\n"
        "pytest_runtest_setup = mod.pytest_runtest_setup\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe.py").write_text(
        "import pytest\n"
        "\n"
        "pytestmark = pytest.mark.incremental\n"
        "\n"
        "@pytest.mark.parametrize('topology_id', ['iso_a', 'iso_b'], scope='class')\n"
        "class TestInc:\n"
        "    def test_first(self, topology_id):\n"
        "        if topology_id == 'iso_a':\n"
        "            pytest.fail('iso_a first step fails')\n"
        "        print(f'RAN_FIRST_{topology_id}')\n"
        "\n"
        "    def test_second(self, topology_id):\n"
        "        print(f'RAN_SECOND_{topology_id}')\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-n", "1", "-q", "--tb=no", str(tmp_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": tests_dir
            + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
        },
    )
    out = result.stdout + result.stderr
    assert result.returncode != 0, out
    assert "1 failed" in out, out
    assert "2 passed" in out, out
    assert "1 xfailed" in out, out


def _completed(argv, stdout="", stderr="", returncode=1):
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)


def _write_failed_jsonl(logs_dir: Path, msg: str) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    event = {
        "status": "failed",
        "kind": "host_result",
        "host": "idx1",
        "task": "verify_ds",
        "msg": msg,
    }
    (logs_dir / "deploy.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")


def test_archive_failed_run_appends_redacted_summary(tmp_path):
    env_dir = tmp_path / "env"
    (env_dir / "config").mkdir(parents=True)
    (env_dir / "config" / "splunk_config.yml").write_text(
        "splunk_defaults:\n  splunk_admin_password: \"{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}\"\n",
        encoding="utf-8",
    )
    _write_failed_jsonl(
        env_dir / "logs",
        "package mismatch; password: hunter2-secret",
    )
    first = _completed(
        ["spa", "deploy", "--yes"],
        stdout="deploy stdout",
        stderr="token: leaked-token-value",
    )
    from conftest import archive_failed_run

    dest = archive_failed_run(
        tmp_path,
        "topo_a",
        "test-1",
        env_dir,
        ["deploy", "--yes"],
        first,
    )
    second = _completed(
        ["spa", "destroy", "--yes"],
        stdout="destroy stdout",
        stderr="destroy stderr",
    )
    dest_again = archive_failed_run(
        tmp_path,
        "topo_a",
        "test-1",
        env_dir,
        ["destroy", "--yes"],
        second,
    )
    assert dest == dest_again
    assert dest.name == "topo_a_test-1"
    spa_output = (dest / "spa_output.txt").read_text(encoding="utf-8")
    assert spa_output.count("=== spa ") == 2
    assert "=== spa deploy --yes (exit 1) ===" in spa_output
    assert "=== spa destroy --yes (exit 1) ===" in spa_output
    assert "leaked-token-value" not in spa_output
    assert "***" in spa_output
    summary = (dest / "summary.txt").read_text(encoding="utf-8")
    assert "topo_a" in summary
    assert "test-1" in summary
    assert "deploy --yes" in summary
    assert "destroy --yes" in summary
    assert "package mismatch" in summary
    assert "hunter2-secret" not in summary
    assert "***" in summary
    assert (dest / "logs" / "deploy.jsonl").is_file()
    assert (dest / "config" / "splunk_config.yml").is_file()


def test_prune_on_green_removes_only_that_topology(tmp_path):
    from conftest import WorkspaceManager, archive_failed_run, prune_stale_archives

    failures = tmp_path / "tests" / ".deployment_failures"
    stale_a = failures / "topo_a_test-old"
    stale_b = failures / "topo_b_test-old"
    stale_a.mkdir(parents=True)
    stale_b.mkdir(parents=True)
    (stale_a / "summary.txt").write_text("old a\n", encoding="utf-8")
    (stale_b / "summary.txt").write_text("old b\n", encoding="utf-8")

    green = WorkspaceManager("topo_a", "master", str(tmp_path), suite_id="aws")
    green._spa_failed = False
    green._keep_workspace = False
    request = types.SimpleNamespace(node=types.SimpleNamespace())
    removed = prune_stale_archives(green, request)
    assert removed >= 1
    assert not stale_a.exists()
    assert stale_b.exists()

    env_dir = tmp_path / "failed-env"
    (env_dir / "config").mkdir(parents=True)
    (env_dir / "config" / "splunk_config.yml").write_text("x: 1\n", encoding="utf-8")
    _write_failed_jsonl(env_dir / "logs", "boom")
    failed = WorkspaceManager("topo_a", "master", str(tmp_path), suite_id="aws")
    failed.env_dir = str(env_dir)
    failed.splunk_env_id = "test-fail"
    failed._spa_failed = True
    failed._keep_workspace = False
    archive_failed_run(
        tmp_path,
        "topo_a",
        "test-fail",
        env_dir,
        ["deploy", "--yes"],
        _completed(["spa", "deploy", "--yes"], stderr="fail"),
    )
    kept = failures / "topo_a_test-fail"
    assert kept.is_dir()
    removed_failed = prune_stale_archives(failed, request)
    assert removed_failed == 0
    assert kept.is_dir()
    assert stale_b.exists()
