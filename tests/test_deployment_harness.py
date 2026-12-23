"""Local tests for live-deployment incremental fail-fast, archives, and prune."""

from __future__ import annotations

import ast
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


def _class_scoped_instance_fixtures(path: Path) -> list[str]:
    """Names of class-scoped pytest fixtures still defined as instance methods."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            is_class_fixture = False
            is_classmethod = False
            for dec in item.decorator_list:
                if isinstance(dec, ast.Name) and dec.id == "classmethod":
                    is_classmethod = True
                    continue
                call = dec if isinstance(dec, ast.Call) else None
                if call is None:
                    continue
                func = call.func
                is_fixture = (isinstance(func, ast.Name) and func.id == "fixture") or (
                    isinstance(func, ast.Attribute) and func.attr == "fixture"
                )
                if not is_fixture:
                    continue
                for kw in call.keywords:
                    if kw.arg == "scope" and isinstance(kw.value, ast.Constant) and kw.value.value == "class":
                        is_class_fixture = True
            if is_class_fixture and not is_classmethod:
                found.append(f"{path.name}::{node.name}.{item.name}")
    return found


def test_class_scoped_fixtures_are_classmethods():
    """pytest 9+ warns (pytest 10 removes) class-scoped fixtures as instance methods."""
    tests_dir = PROJECT_ROOT / "tests"
    bad: list[str] = []
    for path in sorted(tests_dir.glob("test_*.py")):
        bad.extend(_class_scoped_instance_fixtures(path))
    assert bad == [], (
        "Class-scoped fixtures must use @classmethod (pytest PytestRemovedIn10Warning): "
        + ", ".join(bad)
    )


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


def test_live_test_env_id_embeds_topology_and_fits_ccm_pattern():
    import re

    plugin_dir = str(PROJECT_ROOT / "ansible" / "plugins" / "inventory")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    from schema import CCM_NAME_PATTERN
    from conftest import live_test_env_id

    ccm = live_test_env_id("ccm", "cm_2idxc_3shc_ds", timestamp=1798029756, suffix="abc123")
    assert ccm == "spa-test-cm_2idxc_3shc_ds-1798029756-abc123"
    assert re.fullmatch(CCM_NAME_PATTERN, ccm)
    aws = live_test_env_id("aws", "2idx_sh_ds_hf_uf", timestamp=1798029756, suffix="abc123")
    assert aws == "test-2idx_sh_ds_hf_uf-1798029756-abc123"


def test_live_test_env_id_truncates_to_ccm_max_length():
    from conftest import live_test_env_id

    huge = "x" * 120
    name = live_test_env_id("ccm", huge, timestamp=1, suffix="ab12")
    assert len(name) <= 100
    assert name.startswith("spa-test-")
    assert name.endswith("-1-ab12")


def test_workspace_cleanup_removes_dir_after_failed_destroy(tmp_path):
    """Destroy failure must not leave spa_test_* trees under TMPDIR."""
    from conftest import WorkspaceManager

    root = tmp_path / "spa_test_gw0_lab_abc"
    root.mkdir()
    (root / "leftover").write_text("x", encoding="utf-8")
    manager = WorkspaceManager("lab", "gw0", str(PROJECT_ROOT), suite_id="aws")
    manager._workspace_root = str(root)
    manager._keep_workspace = True
    manager.cleanup()
    assert not root.exists()


def test_pytest_sessionfinish_cleans_workspace_after_shutdown(monkeypatch):
    import conftest
    from conftest import WorkspaceManager

    cleaned = []
    manager = WorkspaceManager("lab", "gw0", str(PROJECT_ROOT), suite_id="aws")
    monkeypatch.setattr(manager, "shutdown_from_signal", lambda: cleaned.append("shutdown"))
    monkeypatch.setattr(manager, "cleanup", lambda: cleaned.append("cleanup"))
    conftest._workspaces["lab"] = manager
    try:
        conftest.pytest_sessionfinish(None, 1)
    finally:
        conftest._workspaces.pop("lab", None)
    assert cleaned == ["shutdown", "cleanup"]


def test_workspace_shutdown_destroys_when_provisioned(monkeypatch):
    from conftest import WorkspaceManager

    manager = WorkspaceManager("cm_2idxc_3shc_ds", "gw0", str(PROJECT_ROOT), suite_id="ccm")
    manager.is_provisioned = True
    seen = []

    def fake_run(args, extra=None):
        seen.append(list(args))
        return _completed(["spa", *args], returncode=0)

    monkeypatch.setattr(manager, "run_spa", fake_run)
    manager.shutdown_from_signal()
    assert seen == [["destroy", "--yes"]]
    manager.shutdown_from_signal()
    assert seen == [["destroy", "--yes"]]


def test_workspace_shutdown_kills_running_spa_session(monkeypatch):
    import signal as signalmod

    from conftest import WorkspaceManager

    manager = WorkspaceManager("lab", "gw0", str(PROJECT_ROOT), suite_id="aws")
    manager.is_provisioned = True
    killed = []

    class FakeProc:
        pid = 4242

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            killed.append("terminate")

        def kill(self):
            killed.append("kill")

    manager._spa_proc = FakeProc()
    seen = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(
        manager,
        "run_spa",
        lambda args, extra=None: seen.append(list(args)) or _completed(["spa", *args], returncode=0),
    )
    manager.shutdown_from_signal()
    assert killed[0] == (4242, signalmod.SIGINT)
    assert seen == [["destroy", "--yes"]]
    assert manager._spa_proc is None


def test_aws_shutdown_sweeps_instances_by_splunk_env_id(monkeypatch):
    from conftest import WorkspaceManager

    manager = WorkspaceManager("2idx_sh_ds_hf_uf", "gw0", str(PROJECT_ROOT), suite_id="aws")
    manager.is_provisioned = True
    manager.splunk_env_id = "test-2idx_sh_ds_hf_uf-1-abc123"
    swept = []
    monkeypatch.setattr(
        manager,
        "run_spa",
        lambda args, extra=None: _completed(["spa", *args], returncode=1),
    )
    monkeypatch.setattr(
        "conftest.terminate_live_aws_test_instances",
        lambda env_id=None, **kwargs: swept.append(env_id) or 3,
    )
    manager.shutdown_from_signal()
    assert swept == ["test-2idx_sh_ds_hf_uf-1-abc123"]


def test_terminate_live_aws_test_instances_requires_live_env_id():
    """A missing env id must not terminate every SplunkEnvID=test-* lab."""
    from conftest import terminate_live_aws_test_instances

    class FakeEC2:
        def __init__(self):
            self.terminated = []

        def get_paginator(self, name):
            assert name == "describe_instances"
            instances = [
                {
                    "InstanceId": "i-kitchen",
                    "Tags": [
                        {"Key": "SplunkEnvID", "Value": "test-2site_idxc-1-aaa"},
                    ],
                },
                {
                    "InstanceId": "i-c3",
                    "Tags": [
                        {"Key": "SplunkEnvID", "Value": "test-cm_2idxc_3shc_ds-1-bbb"},
                    ],
                },
            ]

            class Paginator:
                def paginate(self, Filters=None):
                    return [{"Reservations": [{"Instances": instances}]}]

            return Paginator()

        def terminate_instances(self, InstanceIds):
            self.terminated.extend(InstanceIds)
            return {"TerminatingInstances": []}

    client = FakeEC2()
    assert terminate_live_aws_test_instances(client=client) == 0
    assert client.terminated == []
    assert (
        terminate_live_aws_test_instances(
            env_id="test-cm_2idxc_3shc_ds-1-bbb", client=client
        )
        == 1
    )
    assert client.terminated == ["i-c3"]


def test_terminate_live_aws_test_instances_skips_registered_labs():
    from conftest import terminate_live_aws_test_instances

    class FakeEC2:
        def __init__(self):
            self.terminated = []

        def get_paginator(self, name):
            assert name == "describe_instances"
            instances = [
                {
                    "InstanceId": "i-test1",
                    "Tags": [
                        {"Key": "SplunkEnvID", "Value": "test-single_node-1-abc"},
                        {"Key": "Env", "Value": "SPA Testing"},
                    ],
                },
                {
                    "InstanceId": "i-lab",
                    "Tags": [
                        {"Key": "Env", "Value": "SPA Testing"},
                        {"Key": "SPADirName", "Value": "itsi_multi_instance"},
                    ],
                },
            ]

            class Paginator:
                def paginate(self, Filters=None):
                    return [{"Reservations": [{"Instances": instances}]}]

            return Paginator()

        def terminate_instances(self, InstanceIds):
            self.terminated.extend(InstanceIds)
            return {"TerminatingInstances": []}

    client = FakeEC2()
    count = terminate_live_aws_test_instances(
        env_id="test-single_node-1-abc", client=client
    )
    assert count == 1
    assert client.terminated == ["i-test1"]
    assert terminate_live_aws_test_instances(env_id="itsi_multi_instance", client=client) == 0


def test_append_live_failure_report_redacts_and_flushes(tmp_path):
    from conftest import append_live_failure_report

    dest = tmp_path / "logs" / "failures.log"
    append_live_failure_report(
        dest,
        "test_deployment.py::TestSplunkDeployment::test_11_verify_app_deployment[cm_2idxc_3shc_ds_es_sh]",
        "password: hunter2-secret\nundefined _verify_standalone_sh",
    )
    text = dest.read_text(encoding="utf-8")
    assert "test_11_verify_app_deployment[cm_2idxc_3shc_ds_es_sh]" in text
    assert "_verify_standalone_sh" in text
    assert "hunter2-secret" not in text
    assert text.endswith("---\n")
