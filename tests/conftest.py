"""
Pytest fixtures for Splunk Platform Automator Testing Framework.

Live AWS tests compose suite + topology into an isolated SPA_ENV_DIR and call bin/spa.
"""
import pytest
import atexit
import os
import re
import sys
import json
import shutil
import signal
import tempfile
import uuid
import yaml
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from deployment_compose import compose_deployment_config, load_suite, suite_topology_ids
from spa_testutil import AGENT_ENV_VARS

_LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)
os.environ["PYTHONPATH"] = _LIB + (
    os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""
)

_TESTS_DIR = Path(__file__).resolve().parent
_DEPLOYMENT_ROOT = _TESTS_DIR / "deployment"

_FAILED_RUNLOG_STATUSES = ("failed", "unreachable")
_FAILED_RUNLOG_KINDS = ("host_result", "phase_end")
_RUNLOG_MSG_LIMIT = 800
_LIVE_ENV_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
_CCM_NAME_MAX = 100
_LIVE_AWS_ENV_PREFIX = "test-"
_LIVE_AWS_INSTANCE_STATES = ("pending", "running", "stopping", "stopped")


def live_test_env_id(suite_id, topology_id, timestamp=None, suffix=None) -> str:
    """CCM/AWS lab id: spa-test-<topology>-<ts>-<hex> or test-<topology>-<ts>-<hex>."""
    slug = _LIVE_ENV_ID_UNSAFE.sub("_", str(topology_id or "lab")).strip("_-") or "lab"
    prefix = "spa-test" if suite_id == "ccm" else "test"
    ts = str(int(time.time()) if timestamp is None else timestamp)
    hex6 = suffix or uuid.uuid4().hex[:6]
    tail = f"-{ts}-{hex6}"
    budget = _CCM_NAME_MAX - len(prefix) - 1 - len(tail)
    if budget < 1:
        slug = "lab"
    elif len(slug) > budget:
        slug = slug[:budget].rstrip("_-") or "lab"
    return f"{prefix}-{slug}{tail}"


def live_aws_region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "eu-central-1"


def terminate_live_aws_test_instances(env_id=None, region=None, client=None) -> int:
    """Terminate EC2 instances tagged SplunkEnvID=<this live env id>. Never wildcard test-*."""
    if not env_id:
        return 0
    env_id = str(env_id)
    if not env_id.startswith(_LIVE_AWS_ENV_PREFIX):
        return 0
    if client is None:
        import boto3

        client = boto3.client("ec2", region_name=region or live_aws_region())
    filters = [
        {"Name": "instance-state-name", "Values": list(_LIVE_AWS_INSTANCE_STATES)},
        {"Name": "tag:SplunkEnvID", "Values": [env_id]},
    ]
    ids = []
    for page in client.get_paginator("describe_instances").paginate(Filters=filters):
        for reservation in page.get("Reservations") or []:
            for instance in reservation.get("Instances") or []:
                tags = {item["Key"]: item["Value"] for item in instance.get("Tags") or []}
                seid = tags.get("SplunkEnvID") or ""
                if seid != env_id or not seid.startswith(_LIVE_AWS_ENV_PREFIX):
                    continue
                instance_id = instance.get("InstanceId")
                if instance_id:
                    ids.append(instance_id)
    ids = list(dict.fromkeys(ids))
    if not ids:
        return 0
    client.terminate_instances(InstanceIds=ids)
    return len(ids)


def failure_archive_root(project_root) -> Path:
    return Path(project_root) / "tests" / ".deployment_failures"


def failure_archive_dir(project_root, topology_id, env_id) -> Path:
    return failure_archive_root(project_root) / f"{topology_id}_{env_id}"


def iter_failed_runlog_lines(logs_dir: Path, limit: int = 50):
    """Yield redacted host/task/msg lines for failed or unreachable jsonl events."""
    from spa.runlog import redact

    if not logs_dir or not logs_dir.is_dir():
        return
    yielded = 0
    for path in sorted(logs_dir.glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("status") not in _FAILED_RUNLOG_STATUSES:
                continue
            if event.get("kind") not in _FAILED_RUNLOG_KINDS:
                continue
            task = event.get("task") or event.get("phase_title") or event.get("kind")
            host = event.get("host") or ""
            msg = str(event.get("msg") or event.get("text") or "")[:_RUNLOG_MSG_LIMIT]
            text = redact(f"{path.name} {event.get('status')} {host} {task}: {msg}")
            yield text
            yielded += 1
            if yielded >= limit:
                return


def _copy_env_logs_and_config(dest: Path, env_dir) -> None:
    if not env_dir:
        return
    env_path = Path(env_dir)
    logs = env_path / "logs"
    if logs.is_dir():
        shutil.copytree(logs, dest / "logs", dirs_exist_ok=True)
    config = env_path / "config" / "splunk_config.yml"
    if config.is_file():
        config_dest = dest / "config"
        config_dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config, config_dest / "splunk_config.yml")


def rebuild_failure_summary(dest: Path, topology_id, env_id) -> None:
    commands = []
    spa_output = dest / "spa_output.txt"
    if spa_output.is_file():
        for line in spa_output.read_text(encoding="utf-8").splitlines():
            if line.startswith("=== spa ") and line.endswith(" ==="):
                commands.append(line[4:-4].strip())
    parts = [
        f"topology_id: {topology_id}",
        f"env_id: {env_id}",
        "failed commands:",
    ]
    if commands:
        parts.extend(f"  {item}" for item in commands)
    else:
        parts.append("  (none recorded)")
    parts.append("failed tasks:")
    task_lines = list(iter_failed_runlog_lines(dest / "logs"))
    if task_lines:
        parts.extend(f"  {item}" for item in task_lines)
    else:
        parts.append("  (none recorded)")
    from spa.runlog import redact

    dest.mkdir(parents=True, exist_ok=True)
    (dest / "summary.txt").write_text(redact("\n".join(parts) + "\n"), encoding="utf-8")


def append_live_failure_report(log_path: Path, nodeid: str, longrepr) -> None:
    """Append one failed live test immediately so SIGINT cannot drop the traceback."""
    from spa.runlog import redact

    log_path.parent.mkdir(parents=True, exist_ok=True)
    body = redact(str(longrepr) if longrepr is not None else "failed")
    stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    block = f"{stamp} {nodeid}\n{body.rstrip()}\n---\n"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(block)
        handle.flush()
        os.fsync(handle.fileno())


def live_failure_log_path() -> Path | None:
    """Suite runners set SPA_TEST_SUITE; local pytest must not write this file."""
    if not os.environ.get("SPA_TEST_SUITE"):
        return None
    return _TESTS_DIR / ".deployment_logs" / "failures.log"


def archive_failed_run(project_root, topology_id, env_id, env_dir, args, result) -> Path:
    from spa.runlog import redact

    dest = failure_archive_dir(project_root, topology_id, env_id)
    dest.mkdir(parents=True, exist_ok=True)
    header = f"=== spa {' '.join(args)} (exit {result.returncode}) ===\n"
    chunks = [header]
    if result.stdout:
        chunks.append(result.stdout if result.stdout.endswith("\n") else result.stdout + "\n")
    if result.stderr:
        chunks.append(result.stderr if result.stderr.endswith("\n") else result.stderr + "\n")
    section = redact("".join(chunks))
    if not section.endswith("\n"):
        section += "\n"
    spa_output = dest / "spa_output.txt"
    with spa_output.open("a", encoding="utf-8") as handle:
        if spa_output.stat().st_size:
            handle.write("\n")
        handle.write(section)
    _copy_env_logs_and_config(dest, env_dir)
    rebuild_failure_summary(dest, topology_id, env_id)
    return dest


def refresh_failure_archive(project_root, topology_id, env_id, env_dir) -> Path:
    dest = failure_archive_dir(project_root, topology_id, env_id)
    dest.mkdir(parents=True, exist_ok=True)
    _copy_env_logs_and_config(dest, env_dir)
    rebuild_failure_summary(dest, topology_id, env_id)
    return dest


def workspace_is_green(manager, request) -> bool:
    if isinstance(manager, LocalWorkspaceManager):
        return False
    if getattr(manager, "_spa_failed", False) or getattr(manager, "_keep_workspace", False):
        return False
    node = getattr(request, "node", None)
    store = getattr(node, "_previousfailed_by_key", None) or {}
    if store.get(getattr(manager, "topology_id", None)) is not None:
        return False
    return True


def prune_stale_archives(manager, request) -> int:
    if not workspace_is_green(manager, request):
        return 0
    root = failure_archive_root(manager.project_root)
    if not root.is_dir():
        return 0
    prefix = f"{manager.topology_id}_"
    removed = 0
    for path in list(root.iterdir()):
        if path.is_dir() and path.name.startswith(prefix):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    if removed:
        print(
            f"[TEARDOWN] Removed {removed} stale failure archive(s) for {manager.topology_id}"
        )
    return removed


def pytest_generate_tests(metafunc):
    """Parametrize live tests from --deployment-suite (not tests/configs/*.yml)."""
    if "topology_id" not in metafunc.fixturenames:
        return
    if metafunc.config.getoption("--local", default=False):
        metafunc.parametrize("topology_id", ["local"], scope="class")
        return
    suite_id = metafunc.config.getoption("--deployment-suite") or "aws"
    suite = load_suite(_DEPLOYMENT_ROOT, suite_id)
    ids = suite_topology_ids(suite)
    if not ids:
        ids = ["NO_TOPOLOGIES_FOUND"]
    metafunc.parametrize("topology_id", ids, scope="class")


def _sibling_dir(project_root: str, *names: str):
    parent = Path(project_root).resolve().parent
    for name in names:
        candidate = parent / name
        if candidate.is_dir():
            return str(candidate)
    return None


class WorkspaceManager:
    """Isolated SPA_ENV_DIR per topology. SPA_HOME is this checkout; tests call bin/spa."""

    def __init__(
        self,
        topology_id: str,
        worker_id: str,
        project_root: str,
        suite_id: str = "aws",
        ami_resolver=None,
        os_resolver=None,
    ):
        self.topology_id = topology_id
        self.suite_id = suite_id
        self.worker_id = worker_id
        self.project_root = project_root
        self._ami_resolver = ami_resolver
        self._os_resolver = os_resolver
        self._workspace_root = None
        self.work_dir = project_root
        self.env_dir = None
        self.venv_bin = None
        self.splunk_env_id = None
        self.config_data = None
        self.is_provisioned = False
        self.is_splunk_installed = False
        self.is_splunk_configured = False
        self.is_apps_deployed = False
        self._keep_workspace = False
        self._spa_failed = False
        self._spa_proc = None
        self._destroyed = False
        self._shutdown_installed = False
        self._prev_sigint = None
        self._prev_sigterm = None

    def setup(self) -> dict:
        self._workspace_root = tempfile.mkdtemp(
            prefix=f"spa_test_{self.worker_id}_{self.topology_id}_"
        )
        self.splunk_env_id = live_test_env_id(self.suite_id, self.topology_id)
        self.env_dir = os.path.join(self._workspace_root, self.splunk_env_id)
        os.makedirs(os.path.join(self.env_dir, "config"))
        os.makedirs(os.path.join(self.env_dir, "inventory"))
        if self.suite_id == "aws":
            os.makedirs(os.path.join(self.env_dir, "terraform", "aws"))
        elif self.suite_id == "virtualbox":
            os.makedirs(os.path.join(self.env_dir, ".vagrant"))
        software_dir = _sibling_dir(self.project_root, "Software")
        baseconfig_dir = _sibling_dir(self.project_root, "Baseconfigs", "baseconfigs")
        spa_yml = {"spa_home": self.project_root}
        if software_dir:
            spa_yml["software_dir"] = software_dir
        if baseconfig_dir:
            spa_yml["baseconfig_dir"] = baseconfig_dir
        with open(os.path.join(self.env_dir, ".spa.yml"), "w", encoding="utf-8") as handle:
            yaml.safe_dump(spa_yml, handle, sort_keys=False)
        print(f"\n[SETUP] Creating isolated env at: {self.env_dir}")
        if os.environ.get("SPA_TEST_SUITE"):
            self._install_shutdown_handlers()
        self.prepare_config()
        return self.get_env_data()

    def get_env_data(self) -> dict:
        return {
            "work_dir": self.work_dir,
            "env_dir": self.env_dir,
            "splunk_env_id": self.splunk_env_id,
            "project_root": self.project_root,
            "venv_bin": self.venv_bin,
            "topology_id": self.topology_id,
            "suite_id": self.suite_id,
        }

    def prepare_config(self, ami_resolver=None, os_resolver=None) -> dict:
        dest_config_path = os.path.join(self.env_dir, "config", "splunk_config.yml")
        os.makedirs(os.path.dirname(dest_config_path), exist_ok=True)
        ami_resolver = ami_resolver if ami_resolver is not None else self._ami_resolver
        os_resolver = os_resolver if os_resolver is not None else self._os_resolver
        self.config_data = compose_deployment_config(
            Path(self.project_root) / "tests",
            suite_id=self.suite_id,
            topology_id=self.topology_id,
            ami_resolver=ami_resolver,
            os_resolver=os_resolver,
        )
        if self.suite_id == "aws":
            aws = self.config_data.setdefault("terraform", {}).setdefault("aws", {})
            tags = aws.setdefault("tags", {})
            tags["SplunkEnvID"] = self.splunk_env_id
            tags["TestConfig"] = self.topology_id
            tags["Env"] = f"SPA Test {self.topology_id}"
        elif self.suite_id == "ccm":
            ccm = self.config_data.setdefault("ccm", {})
            ccm["name"] = self.splunk_env_id

        software_dir = _sibling_dir(self.project_root, "Software")
        baseconfig_dir = _sibling_dir(self.project_root, "Baseconfigs", "baseconfigs")
        if software_dir or baseconfig_dir:
            dirs = self.config_data.setdefault("splunk_dirs", {})
            if software_dir:
                dirs["splunk_software_dir"] = software_dir
            if baseconfig_dir:
                dirs["splunk_baseconfig_dir"] = baseconfig_dir

        with open(dest_config_path, "w", encoding="utf-8") as handle:
            yaml.safe_dump(self.config_data, handle, sort_keys=False)
        return self.config_data
    
    def get_all_roles(self) -> set:
        """Extract all roles from config, including iter host entries."""
        all_roles = set()
        if self.config_data and "splunk_hosts" in self.config_data:
            for host in self.config_data["splunk_hosts"]:
                if "roles" in host:
                    all_roles.update(host["roles"])
        return all_roles

    def spa_bin(self) -> str:
        return os.path.join(self.project_root, "bin", "spa")

    def get_spa_env(self) -> dict:
        env = os.environ.copy()
        for name in AGENT_ENV_VARS:
            env.pop(name, None)
        env["SPA_HOME"] = self.work_dir
        env["SPA_ENV_DIR"] = self.env_dir
        env["SPLUNK_CONFIG_FILE"] = os.path.join(self.env_dir, "config", "splunk_config.yml")
        env["ANSIBLE_CONFIG"] = os.path.join(self.work_dir, "ansible.cfg")
        admin = env.get("SPLUNK_ADMIN_PASSWORD")
        if admin:
            env.setdefault("SPLUNK_IDXC_PASSWORD", admin)
            env.setdefault("SPLUNK_SHC_PASSWORD", admin)
        return env

    def run_spa(self, args: list, extra: list = None) -> subprocess.CompletedProcess:
        cmd = [self.spa_bin(), *args]
        if extra:
            cmd.extend(["--", *extra])
        self._spa_proc = subprocess.Popen(
            cmd,
            cwd=self.work_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.get_spa_env(),
            start_new_session=True,
        )
        try:
            stdout, stderr = self._spa_proc.communicate()
            returncode = self._spa_proc.returncode
        except KeyboardInterrupt:
            self._terminate_spa_child()
            raise
        finally:
            self._spa_proc = None
        result = subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
        if result.returncode != 0:
            self._spa_failed = True
            logs = os.path.join(self.env_dir, "logs")
            print(f"\n--- spa {' '.join(args)} FAILED (exit {result.returncode}) ---")
            print(f"Run log directory: {logs}")
            if result.stdout:
                print(result.stdout[-4000:])
            if result.stderr:
                print(result.stderr[-2000:])
            self._print_failed_runlog()
            self._archive_failed_run(args, result)
        return result

    def _archive_failed_run(self, args: list, result: subprocess.CompletedProcess) -> None:
        dest = archive_failed_run(
            self.project_root,
            self.topology_id,
            self.splunk_env_id,
            self.env_dir,
            args,
            result,
        )
        print(f"[TEST] Failure summary: {dest / 'summary.txt'}")

    def _print_failed_runlog(self) -> None:
        logs = Path(self.env_dir) / "logs" if self.env_dir else None
        for text in iter_failed_runlog_lines(logs, limit=20):
            print(f"[RUNLOG] {text}")

    def _install_shutdown_handlers(self):
        if self._shutdown_installed:
            return
        atexit.register(self.shutdown_from_signal)
        self._prev_sigint = signal.getsignal(signal.SIGINT)
        self._prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGINT, self._on_shutdown_signal)
        signal.signal(signal.SIGTERM, self._on_shutdown_signal)
        self._shutdown_installed = True

    def _on_shutdown_signal(self, signum, frame):
        print(f"\n[TEARDOWN] {signal.Signals(signum).name}: spa destroy --yes")
        self.shutdown_from_signal()
        prev = self._prev_sigint if signum == signal.SIGINT else self._prev_sigterm
        if callable(prev):
            prev(signum, frame)

    def _signal_spa_child(self, proc, sig):
        try:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, sig)
            elif sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.send_signal(sig)
        except (ProcessLookupError, PermissionError, OSError, AttributeError):
            try:
                if sig == signal.SIGKILL:
                    proc.kill()
                else:
                    proc.terminate()
            except OSError:
                pass

    def _terminate_spa_child(self):
        proc = self._spa_proc
        if proc is None:
            return
        if proc.poll() is not None:
            self._spa_proc = None
            return
        # SIGINT lets terraform checkpoint state; SIGTERM often leaves orphan EC2.
        for sig, timeout in (
            (signal.SIGINT, 60),
            (signal.SIGTERM, 15),
            (signal.SIGKILL, 5),
        ):
            if proc.poll() is not None:
                break
            self._signal_spa_child(proc, sig)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                continue
        self._spa_proc = None

    def _sweep_aws_test_instances(self):
        if self.suite_id != "aws" or not self.splunk_env_id:
            return
        try:
            n = terminate_live_aws_test_instances(self.splunk_env_id)
        except Exception as exc:
            print(f"[TEARDOWN] AWS tag sweep failed: {exc}")
            return
        if n:
            print(f"[TEARDOWN] AWS tag sweep terminated {n} instance(s) for {self.splunk_env_id}")

    def shutdown_from_signal(self):
        """Kill an in-flight spa child, then destroy; AWS also tag-sweeps test instances."""
        self._terminate_spa_child()
        if not self._destroyed and self.is_provisioned:
            self.destroy_infrastructure()
        else:
            self._sweep_aws_test_instances()
        self.cleanup()

    def destroy_infrastructure(self):
        if self._destroyed:
            self._sweep_aws_test_instances()
            return
        if not self.is_provisioned:
            self._sweep_aws_test_instances()
            return
        self._destroyed = True
        print("\n[TEARDOWN] spa destroy --yes")
        try:
            result = self.run_spa(["destroy", "--yes"])
            if result.returncode != 0:
                print(f"[TEARDOWN] Destroy failed (exit code {result.returncode})")
                print(f"[TEARDOWN] Keeping env dir for terraform state: {self.env_dir}")
                self._keep_workspace = True
        except Exception as exc:
            print(f"Error during infrastructure destroy: {exc}")
            self._keep_workspace = True
        self._sweep_aws_test_instances()

    def cleanup(self):
        root = self._workspace_root
        if not root:
            return
        if self._keep_workspace:
            print(
                f"[TEARDOWN] Destroy failed; logs kept under tests/.deployment_failures. "
                f"Removing workspace: {root}"
            )
        elif os.path.exists(root):
            print(f"[TEARDOWN] Cleaning up workspace: {root}")
        if os.path.exists(root):
            shutil.rmtree(root, ignore_errors=True)
        self._workspace_root = None


class LocalWorkspaceManager:
    """Run verification against an existing env. Does not compose or destroy."""

    def __init__(self, project_root: str):
        self.project_root = project_root
        self.work_dir = project_root
        self.env_dir = os.environ.get("SPA_ENV_DIR", project_root)
        self.topology_id = "local"
        self.suite_id = None
        self.splunk_env_id = "local"
        self.config_data = None
        self.is_provisioned = True
        self.is_splunk_installed = True
        self.is_splunk_configured = True
        self.is_apps_deployed = True
        self._workspace_root = None
        config_path = os.path.join(self.env_dir, "config", "splunk_config.yml")
        if not os.path.isfile(config_path):
            config_path = os.path.join(project_root, "config", "splunk_config.yml")
        if os.path.isfile(config_path):
            with open(config_path, encoding="utf-8") as handle:
                self.config_data = yaml.safe_load(handle)

    def prepare_config(self, ami_resolver=None) -> dict:
        return self.config_data or {}

    @property
    def venv_bin(self) -> str:
        return ""

    def spa_bin(self) -> str:
        return os.path.join(self.project_root, "bin", "spa")

    def get_spa_env(self) -> dict:
        env = os.environ.copy()
        for name in AGENT_ENV_VARS:
            env.pop(name, None)
        env["SPA_HOME"] = self.work_dir
        env["SPA_ENV_DIR"] = self.env_dir
        env["ANSIBLE_CONFIG"] = os.path.join(self.work_dir, "ansible.cfg")
        return env

    def run_spa(self, args: list, extra: list = None) -> subprocess.CompletedProcess:
        cmd = [self.spa_bin(), *args]
        if extra:
            cmd.extend(["--", *extra])
        result = subprocess.run(
            cmd,
            cwd=self.work_dir,
            capture_output=True,
            text=True,
            env=self.get_spa_env(),
        )
        if result.returncode != 0:
            logs = os.path.join(self.env_dir, "logs")
            print(f"\n--- spa {' '.join(args)} FAILED (exit {result.returncode}) ---")
            print(f"Run log directory: {logs}")
            if result.stdout:
                print(result.stdout[-4000:])
            if result.stderr:
                print(result.stderr[-2000:])
        return result

    def get_all_roles(self) -> set:
        all_roles = set()
        if self.config_data and "splunk_hosts" in self.config_data:
            for host in self.config_data["splunk_hosts"]:
                if "roles" in host:
                    all_roles.update(host["roles"])
        return all_roles

    def get_env_data(self) -> dict:
        return {
            "work_dir": self.work_dir,
            "env_dir": self.env_dir,
            "splunk_env_id": self.splunk_env_id,
            "is_local": True,
        }

    def destroy_infrastructure(self):
        print("[LOCAL] Skipping infrastructure destroy in local mode")

    def cleanup(self):
        pass


def pytest_addoption(parser):
    """Add custom command-line options."""
    parser.addoption(
        "--local",
        action="store_true",
        default=False,
        help="Run verification against existing local deployment (no workspace creation)",
    )
    parser.addoption(
        "--deployment-suite",
        action="store",
        default="aws",
        help="Live suite id under tests/deployment/suites/ (default: aws)",
    )


def _live_suite_for_ansible_tmp(config):
    """Suite id for ansible tmp isolation; local (non-aws) runs keep the old layout."""
    suite = os.environ.get("SPA_TEST_SUITE")
    if suite:
        return suite
    if config is None:
        return None
    from spa_testutil import selects_local_tests

    markexpr = (config.option.markexpr or "").strip()
    if not markexpr or selects_local_tests(markexpr):
        return None
    if "aws" not in markexpr:
        return None
    return config.getoption("--deployment-suite") or "aws"


def _ensure_local_test_env(config=None) -> None:
    """Writable per-worker ansible tmp so xdist workers do not share files."""
    from spa_testutil import worker_local_dir

    tests_dir = Path(os.path.dirname(os.path.abspath(__file__)))
    base = tests_dir / ".ansible_tmp"
    suite = _live_suite_for_ansible_tmp(config)
    if suite:
        base = base / suite
    ansible_tmp = worker_local_dir(base)
    ansible_tmp.mkdir(parents=True, exist_ok=True)
    os.environ["ANSIBLE_LOCAL_TMP"] = str(ansible_tmp)
    os.environ["ANSIBLE_LOCAL_TEMP"] = str(ansible_tmp)


def pytest_configure(config):
    """Strip inherited path vars for local runs; always set worker-local ansible tmp."""
    from spa_testutil import INHERITED_PATH_VARS, selects_local_tests

    config.addinivalue_line(
        "markers",
        "software_live: live spa software proving set (SPA_SOFTWARE_LIVE=1; not PR CI)",
    )
    markexpr = (config.option.markexpr or "").strip()
    if markexpr and selects_local_tests(markexpr):
        for name in INHERITED_PATH_VARS:
            os.environ.pop(name, None)
    _ensure_local_test_env(config)


@pytest.fixture(autouse=True)
def _isolated_user_spa_config(request, tmp_path, monkeypatch):
    """Tests must never write the operator's ~/.config/spa (paths.yml, environments.yml)."""
    if request.node.get_closest_marker("aws"):
        return
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))


@pytest.fixture(autouse=True)
def _no_live_cloud(request, monkeypatch):
    """Only aws-marked or software_live tests may reach AWS, CCM, or the fetcher."""
    if request.node.get_closest_marker("aws"):
        return
    if request.node.get_closest_marker("software_live"):
        return
    from spa_testutil import LIVE_CLOUD_ENV_VARS, NO_LIVE_CLOUD_ENV

    for name in LIVE_CLOUD_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in NO_LIVE_CLOUD_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture(autouse=True)
def _default_spa_env_dir(request, tmp_path, monkeypatch):
    """Operator spa commands need an env dir; skip AWS workspaces and marked tests."""
    if request.node.get_closest_marker("aws"):
        return
    if request.node.get_closest_marker("software_live"):
        return
    import spa_testutil

    if request.node.get_closest_marker("no_spa_env"):
        monkeypatch.delenv("SPA_ENV_DIR", raising=False)
        monkeypatch.setattr(spa_testutil, "DEFAULT_SUBPROCESS_ENV", {})
        return
    from spa_testutil import PROJECT_ROOT, write_min_env

    dest = write_min_env(tmp_path / "spa-operator-env")
    monkeypatch.setenv("SPA_HOME", str(PROJECT_ROOT))
    monkeypatch.setenv("SPA_ENV_DIR", str(dest))
    monkeypatch.delenv("SPLUNK_CONFIG_FILE", raising=False)
    monkeypatch.setattr(
        spa_testutil,
        "DEFAULT_SUBPROCESS_ENV",
        {"SPA_HOME": str(PROJECT_ROOT), "SPA_ENV_DIR": str(dest)},
    )


# Global workspace storage for class-scoped fixture
_workspaces = {}


@pytest.fixture(scope="class")
def workspace_manager(request, worker_id, topology_id):
    """Isolated SPA_ENV_DIR per topology, or the existing env in --local mode."""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    if request.config.getoption("--local"):
        print("\n[LOCAL] Running in local mode against existing deployment")
        manager = LocalWorkspaceManager(project_root)
        _workspaces[topology_id] = manager
        yield manager
        _workspaces.pop(topology_id, None)
        return

    suite_id = request.config.getoption("--deployment-suite") or "aws"
    manager = WorkspaceManager(topology_id, worker_id, project_root, suite_id=suite_id)
    manager.setup()
    _workspaces[topology_id] = manager
    yield manager
    if getattr(manager, "_spa_failed", False):
        dest = refresh_failure_archive(
            manager.project_root,
            manager.topology_id,
            manager.splunk_env_id,
            manager.env_dir,
        )
        print(f"[TEST] Failure summary: {dest / 'summary.txt'}")
    manager.destroy_infrastructure()
    prune_stale_archives(manager, request)
    manager.cleanup()
    _workspaces.pop(topology_id, None)


def pytest_sessionfinish(session, exitstatus):
    """Last-chance destroy+rmtree if SIGINT skipped fixture teardown (xdist workers)."""
    for manager in list(_workspaces.values()):
        shutdown = getattr(manager, "shutdown_from_signal", None)
        if callable(shutdown):
            shutdown()
        cleanup = getattr(manager, "cleanup", None)
        if callable(cleanup):
            cleanup()


@pytest.fixture(scope="class")
def deployment_env(workspace_manager):
    """
    Legacy-compatible fixture that returns environment dict.
    """
    return workspace_manager.get_env_data()


def get_workspace_for_config(topology_id: str) -> WorkspaceManager:
    """Get existing workspace manager for a topology id."""
    return _workspaces.get(topology_id)


# ============================================================================
# Incremental testing hooks
# See https://docs.pytest.org/en/latest/example/simple.html#incremental-testing-test-steps
# ============================================================================

def _incremental_param_key(item):
    """Isolate incremental fail-fast per live topology_id (class parent is shared)."""
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return None
    return callspec.params.get("topology_id")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Mark subsequent tests as xfail if a previous incremental test failed."""
    outcome = yield
    rep = outcome.get_result()
    
    if "incremental" in item.keywords:
        if rep.when == "call" and rep.failed:
            store = getattr(item.parent, "_previousfailed_by_key", None)
            if store is None:
                store = {}
                item.parent._previousfailed_by_key = store
            store[_incremental_param_key(item)] = item

    if rep.when == "call" and rep.failed:
        dest = live_failure_log_path()
        if dest is not None:
            append_live_failure_report(dest, item.nodeid, rep.longrepr)


def pytest_runtest_setup(item):
    """Skip tests if previous incremental test failed."""
    if "incremental" in item.keywords:
        # Check for always_run marker
        if "always_run" in item.keywords:
            return

        store = getattr(item.parent, "_previousfailed_by_key", None) or {}
        previousfailed = store.get(_incremental_param_key(item))
        if previousfailed is not None:
            pytest.xfail(f"Previous test failed: {previousfailed.name}")


# ============================================================================
# Parallel execution support
# ============================================================================

@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """
    Assign xdist_group markers from parametrized fixtures.

    topology_id groups keep a live topology on one worker. scenario_scope_result
    keeps succeeds/assertions/snapshot for one app-scope scenario on one worker.
    Requires --dist=loadgroup (run_local_tests.sh and run_ansible_tests.sh add it with -n).

    Also rejects a local node that the CLI help, CLI config, CLI runtime,
    CLI hosts, Ansible chunks, and unit CI jobs would each select more than
    once, so no node runs in two jobs.

    Note: tryfirst=True ensures this runs BEFORE xdist's hook processes markers
    and before -m deselects anything.
    """
    from spa_testutil import local_job_partition_errors, xdist_group_name

    errors = local_job_partition_errors(
        (item.nodeid, {mark.name for mark in item.iter_markers()}) for item in items
    )
    if errors:
        raise pytest.UsageError("Local CI job overlap:\n  " + "\n  ".join(errors))

    for item in items:
        if not hasattr(item, "callspec"):
            continue
        group_name = xdist_group_name(item.callspec.params)
        if group_name is not None:
            # pytest-xdist requires a positional argument, not name=
            item.add_marker(pytest.mark.xdist_group(group_name))


@pytest.fixture(scope="module")
def agent_schema():
    """Cached `spa agent schema` JSON for CLI-runtime tests that only read the catalog."""
    from spa_testutil import run_spa_inprocess

    result = run_spa_inprocess(["agent", "schema"])
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="session")
def worker_id(request):
    """
    Get xdist worker ID or 'master' for non-parallel runs.
    """
    if hasattr(request.config, 'workerinput'):
        return request.config.workerinput['workerid']
    return "master"

