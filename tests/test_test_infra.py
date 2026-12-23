"""xdist isolation and runner pins (unit job)."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.local

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_worker_local_dir_isolates_xdist_workers(tmp_path, monkeypatch):
    from spa_testutil import worker_local_dir

    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    path_a = worker_local_dir(tmp_path)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
    path_b = worker_local_dir(tmp_path)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    serial = worker_local_dir(tmp_path)

    assert path_a != path_b
    assert path_a.name == "gw0"
    assert path_b.name == "gw1"
    assert serial.name == "master"


def test_xdist_group_name_keeps_app_scope_scenario_together():
    from spa_testutil import xdist_group_name

    ds_only = xdist_group_name({"scenario_scope_result": "ds_only"})
    other = xdist_group_name({"scenario_scope_result": "minimal_direct"})
    assert ds_only == "app_scope_ds_only"
    assert other == "app_scope_minimal_direct"
    assert ds_only != other
    assert xdist_group_name({"config_file": "lab.yml"}) == "lab"
    assert xdist_group_name({"topology_id": "single_node"}) == "single_node"
    assert xdist_group_name({}) is None


def _parse_worker_args(*argv: str) -> tuple[str, str]:
    helper = PROJECT_ROOT / "tests" / "run_deployment_common.sh"
    quoted = " ".join(shlex.quote(arg) for arg in argv)
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source {shlex.quote(str(helper))}; "
            f"parse_worker_args {quoted}; "
            'printf "WORKER_COUNT=%s\\nHAS_PARALLEL=%s\\n" "$WORKER_COUNT" "$HAS_PARALLEL"',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    parsed = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key] = value
    assert "WORKER_COUNT" in parsed and "HAS_PARALLEL" in parsed, result.stdout
    return parsed["WORKER_COUNT"], parsed["HAS_PARALLEL"]


@pytest.mark.parametrize(
    "argv, serial, worker_count",
    [
        (["-n", "1"], True, "1"),
        (["-n1"], True, "1"),
        (["--numprocesses=1"], True, "1"),
        (["-n", "0"], True, "0"),
        (["-p", "no:xdist"], True, "1"),
        (["-n", "3"], False, "3"),
        (["-n", "auto"], False, "auto"),
        ([], False, ""),
    ],
)
def test_parse_worker_args_serial_and_parallel(argv, serial, worker_count):
    count, has_parallel = _parse_worker_args(*argv)
    assert count == worker_count
    if argv:
        assert has_parallel == "true"
        if serial:
            assert count in {"0", "1"}
        else:
            assert count not in {"0", "1"}
    else:
        assert has_parallel == "false"
        assert count == ""


def _apply_suite_output_defaults(*argv: str) -> tuple[str, str]:
    helper = PROJECT_ROOT / "tests" / "run_deployment_common.sh"
    quoted = " ".join(shlex.quote(arg) for arg in argv)
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source {shlex.quote(str(helper))}; "
            f"PYTEST_ARGS=({quoted}); "
            "apply_suite_output_defaults; "
            'printf "ARGS=%s\\nUNBUF=%s\\n" "${PYTEST_ARGS[*]}" "${PYTHONUNBUFFERED:-}"',
        ],
        env={key: value for key, value in os.environ.items() if key != "PYTHONUNBUFFERED"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    parsed = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key] = value
    return parsed.get("ARGS", ""), parsed.get("UNBUF", "")


def test_apply_suite_output_defaults_unbuffered_verbose_short_tb():
    args, unbuf = _apply_suite_output_defaults()
    assert unbuf == "1"
    assert "-v" in args.split()
    assert "--tb=short" in args.split()


def test_apply_suite_output_defaults_keeps_quiet_and_custom_tb():
    args, unbuf = _apply_suite_output_defaults("-q", "--tb=long")
    assert unbuf == "1"
    assert "-v" not in args.split()
    assert "--tb=long" in args.split()
    assert "--tb=short" not in args.split()


def test_live_runners_apply_output_defaults():
    for name in (
        "run_deployment_tests.sh",
        "run_deployment_aws_tests.sh",
        "run_deployment_ccm_tests.sh",
        "run_deployment_vbox_tests.sh",
    ):
        text = (PROJECT_ROOT / "tests" / name).read_text(encoding="utf-8")
        assert "apply_suite_output_defaults" in text, name


def test_ansible_parallel_runs_use_loadgroup():
    """-n must use loadgroup so app-scope xdist_group markers keep a scenario on one worker."""
    for name in (
        "run_local_tests.sh",
        "run_ansible_tests.sh",
        "run_app_scope_scenarios_tests.sh",
    ):
        text = (PROJECT_ROOT / "tests" / name).read_text(encoding="utf-8")
        assert '"$arg" == "-n"' in text, name
        assert "--dist=loadgroup" in text, name
