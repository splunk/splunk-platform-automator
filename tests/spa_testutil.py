"""Shared helpers for spa CLI tests (no agent envelope, PYTHONPATH=lib)."""

from __future__ import annotations

import ast
import io
import itertools
import os
import re
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Mapping, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPA = PROJECT_ROOT / "bin" / "spa"
LIB = PROJECT_ROOT / "lib"

AGENT_ENV_VARS = (
    "SPA_AGENT",
    "CLAUDECODE",
    "CLAUDE_CODE",
    "CURSOR_AGENT",
    "CURSOR_TRACE_ID",
    "CODEX_THREAD_ID",
)

INHERITED_PATH_VARS = (
    "SPA_HOME",
    "SPA_ENV_DIR",
    "SPA_VENV_DIR",
    "SPA_SOFTWARE_DIR",
    "SPA_BASECONFIG_DIR",
    "SPA_APPS_DIR",
    "SPLUNK_CONFIG_FILE",
    "ANSIBLE_CONFIG",
    "ANSIBLE_INVENTORY",
    "ANSIBLE_ROLES_PATH",
    "ANSIBLE_INVENTORY_PLUGINS",
    "ANSIBLE_LOOKUP_PLUGINS",
    "ANSIBLE_VARS_PLUGINS",
    "ANSIBLE_CACHE_PLUGIN_CONNECTION",
)


def worker_local_dir(base: Path) -> Path:
    """Per-xdist-worker subdirectory so parallel tests do not share temp files."""
    worker = os.environ.get("PYTEST_XDIST_WORKER") or "master"
    return Path(base) / worker


def xdist_group_name(params: Mapping) -> Optional[str]:
    """xdist loadgroup name so related parametrized tests share a worker."""
    if "topology_id" in params:
        return str(params["topology_id"])
    if "config_file" in params:
        return os.path.splitext(str(params["config_file"]))[0]
    scenario = params.get("scenario_scope_result")
    if scenario:
        return f"app_scope_{scenario}"
    return None


_MARK_KEYWORDS = frozenset({"and", "or", "not"})
_MARKER_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
LOCAL_JOB_MARKEXPRS = (
    "local and cli and not cli_runtime and not cli_config",
    "local and cli and cli_config and not cli_runtime",
    "local and cli and cli_runtime and not cli_hosts",
    "local and cli and cli_runtime and cli_hosts",
    "local and ansible and app_scope and not app_scope_b",
    "local and ansible and app_scope_b",
    "local and ansible and env_scaffold",
    "local and ansible and not app_scope and not app_scope_b and not env_scaffold",
    "local and not cli and not ansible",
)


def ensure_software_stubs(stub_dir: Path) -> None:
    """Installer, license, catalog, and PS-marker filenames validate and inventory need in CI."""
    stub = Path(stub_dir)
    (stub / "spa_ci_stub" / "org_s2_indexer_indexes").mkdir(parents=True, exist_ok=True)
    (stub / "spa_ci_stub" / "org_cluster_manager_base").mkdir(parents=True, exist_ok=True)
    for name in (
        "Splunk_Enterprise.lic",
        "Splunk_ITSI.lic",
        "splunk-9.4.0-000000000000-linux-amd64.tgz",
        "splunkforwarder-9.4.0-000000000000-linux-amd64.tgz",
    ):
        path = stub / name
        if not path.exists():
            path.write_text("# CI stub\n", encoding="utf-8")
    catalog = stub / "splunk-software.yml"
    if not catalog.exists():
        catalog.write_text(
            'schema_version: 1\n'
            'updated: "2026-01-01T00:00:00+00:00"\n'
            "versions:\n"
            '  - version: "9.4.0"\n'
            '    build: "000000000000"\n',
            encoding="utf-8",
        )


def satisfy_env_lookups(monkeypatch, start_dir: Optional[Path] = None) -> None:
    """Set empty config lookups to a placeholder so later command gates can run."""
    from spa.paths import resolve_spa_paths
    from spa.preflight import env_lookup_readiness, load_config_mapping

    paths = resolve_spa_paths(start_dir=start_dir)
    config_path = Path(paths.config_file)
    if not config_path.is_file():
        return
    for row in env_lookup_readiness(load_config_mapping(config_path)):
        if row["state"] != "set":
            monkeypatch.setenv(row["name"], "spa-test-value")


def selects_local_tests(markexpr: str) -> bool:
    """True when -m selects a test carrying the local marker."""
    from _pytest.mark.expression import Expression

    if "local" not in _MARKER_NAME.findall(markexpr):
        return False
    expression = Expression.compile(markexpr)
    others = list(dict.fromkeys(
        name
        for name in _MARKER_NAME.findall(markexpr)
        if name not in _MARK_KEYWORDS and name != "local"
    ))
    for bits in itertools.product((False, True), repeat=len(others)):
        enabled = {"local", *(name for name, bit in zip(others, bits) if bit)}

        def matches(name: str, /, enabled: set[str] = enabled, **kwargs: object) -> bool:
            return not kwargs and name in enabled

        if expression.evaluate(matches):
            return True
    return False


def matching_local_job_markexprs(markers: Sequence[str]) -> tuple[str, ...]:
    """CI local-job expressions that would select a node with these markers."""
    from _pytest.mark.expression import Expression

    enabled = set(markers)
    if "local" not in enabled:
        return ()
    hits = []
    for expr in LOCAL_JOB_MARKEXPRS:
        compiled = Expression.compile(expr)

        def matches(name: str, /, enabled: set[str] = enabled, **kwargs: object) -> bool:
            return not kwargs and name in enabled

        if compiled.evaluate(matches):
            hits.append(expr)
    return tuple(hits)


def local_job_partition_errors(nodes) -> list[str]:
    """One message per local node that would run in more than one CI job.

    nodes: iterable of (nodeid, marker names).
    """
    errors = []
    for nodeid, markers in nodes:
        jobs = matching_local_job_markexprs(tuple(markers))
        if len(jobs) > 1:
            errors.append("%s runs in %s" % (nodeid, " and ".join(repr(job) for job in jobs)))
    return errors


def module_pytestmark_names(path: Path) -> set[str]:
    """Marker names assigned to module-level pytestmark in a test file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets):
            continue
        names.update(_pytest_mark_names(node.value))
    return names


def _pytest_mark_names(node: ast.AST) -> set[str]:
    if isinstance(node, ast.List):
        names: set[str] = set()
        for elt in node.elts:
            names.update(_pytest_mark_names(elt))
        return names
    if isinstance(node, ast.Call):
        return _pytest_mark_names(node.func)
    if (
        isinstance(node, ast.Attribute)
        and node.attr
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
    ):
        return {node.attr}
    return set()


# Only pytest.mark.aws tests (manual) may reach AWS or CCM. Everything else
# runs without credentials so a missed mock fails instead of creating hosts.
LIVE_CLOUD_ENV_VARS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN",
    "CCM_TOKEN",
    "SPA_FETCHER_URL",
)
NO_LIVE_CLOUD_ENV: Mapping[str, str] = {
    "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
    "AWS_CONFIG_FILE": os.devnull,
    "AWS_EC2_METADATA_DISABLED": "true",
}


def strip_live_cloud(env) -> None:
    for name in LIVE_CLOUD_ENV_VARS:
        env.pop(name, None)
    env.update(NO_LIVE_CLOUD_ENV)


_THROWAWAY_XDG: Optional[str] = None
DEFAULT_SUBPROCESS_ENV: Mapping[str, str] = {}


def _throwaway_xdg_config_home() -> str:
    """Fallback user config dir when the caller did not isolate one."""
    global _THROWAWAY_XDG
    if _THROWAWAY_XDG is None:
        _THROWAWAY_XDG = tempfile.mkdtemp(prefix="spa-test-xdg-")
    return _THROWAWAY_XDG


def write_min_env(root: Path) -> Path:
    """Empty env dir with .spa.yml pointing at this checkout (not clone-equal)."""
    env = Path(root)
    env.mkdir(parents=True, exist_ok=True)
    (env / ".spa.yml").write_text("spa_home: %s\n" % PROJECT_ROOT, encoding="utf-8")
    (env / "config").mkdir(exist_ok=True)
    (env / "inventory").mkdir(exist_ok=True)
    return env


def min_env_vars(root: Path) -> dict:
    dest = write_min_env(root)
    return {
        "SPA_HOME": str(PROJECT_ROOT),
        "SPA_ENV_DIR": str(dest),
    }


def seed_software_dir(root: Path) -> Path:
    """Enterprise/UF tarballs so controller software checks pass in tests."""
    software = Path(root) / "Software"
    software.mkdir(parents=True, exist_ok=True)
    for arch_type, architecture in (
        ("splunk", "amd64"),
        ("splunk", "arm64"),
        ("splunkforwarder", "amd64"),
        ("splunkforwarder", "arm64"),
    ):
        name = "%s-9.3.2-000000000000-linux-%s.tgz" % (arch_type, architecture)
        (software / name).write_bytes(b"dummy")
    return software


def seed_baseconfig_dir(root: Path) -> Path:
    """Minimal PS marker layout so controller baseconfig checks pass in tests."""
    baseconfig = Path(root) / "baseconfigs"
    for name in ("org_s2_indexer_indexes", "org_cluster_manager_base"):
        (baseconfig / "ps" / name).mkdir(parents=True, exist_ok=True)
    return baseconfig


def clone_sibling_baseconfig_dir() -> Optional[Path]:
    """Directory spa init would discover next to this checkout (markers required)."""
    from spa.preflight import _has_baseconfig_apps

    for candidate in (PROJECT_ROOT / ".." / "baseconfigs", PROJECT_ROOT / "baseconfigs"):
        if candidate.is_dir() and _has_baseconfig_apps(candidate):
            return candidate.resolve()
    return None


def spa_env(extra: Optional[Mapping[str, str]] = None) -> dict:
    env = os.environ.copy()
    for name in (*AGENT_ENV_VARS, *INHERITED_PATH_VARS):
        env.pop(name, None)
    strip_live_cloud(env)
    env["PYTHONPATH"] = str(LIB) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    # Never let spa write the operator's ~/.config/spa (paths.yml, environments.yml).
    env.setdefault("XDG_CONFIG_HOME", _throwaway_xdg_config_home())
    # Reuse the runner venv so spa init/doctor do not clone SPA_HOME/.venv.
    env["SPA_VENV_DIR"] = str(PROJECT_ROOT / "tests" / ".venv")
    if extra:
        env.update(extra)
    return env


def run_spa(args: Sequence[str], env=None, cwd=None, extra_env=None, stdin=None):
    full = spa_env(DEFAULT_SUBPROCESS_ENV)
    if extra_env:
        full.update(extra_env)
    if env:
        full.update(env)
    return subprocess.run(
        [sys.executable, str(SPA), *args],
        cwd=cwd or PROJECT_ROOT,
        capture_output=True,
        text=True,
        env=full,
        input=stdin,
    )


def run_spa_inprocess(args: Sequence[str], env=None, cwd=None, extra_env=None, stdin=None):
    """Call spa.cli.main with redirected streams. Not a process-boundary check."""
    from spa.cli import main

    full = spa_env(DEFAULT_SUBPROCESS_ENV)
    if extra_env:
        full.update(extra_env)
    if env:
        full.update(env)
    # argparse wrapping follows COLUMNS, then the real TTY on sys.__stdout__.
    # Subprocess capture is a pipe (80 columns when COLUMNS is unset); pin it.
    full.setdefault("COLUMNS", "80")
    stdout = io.StringIO()
    stderr = io.StringIO()
    stdin_buf = io.StringIO("" if stdin is None else stdin)
    old_env = os.environ.copy()
    old_cwd = os.getcwd()
    old_stdin = sys.stdin
    rc: object = 1
    try:
        os.environ.clear()
        os.environ.update(full)
        os.chdir(cwd or PROJECT_ROOT)
        sys.stdin = stdin_buf
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                rc = main(list(args))
            except SystemExit as exc:
                rc = 0 if exc.code is None else exc.code
    finally:
        os.environ.clear()
        os.environ.update(old_env)
        os.chdir(old_cwd)
        sys.stdin = old_stdin
    if rc is None:
        returncode = 0
    elif isinstance(rc, bool):
        returncode = 0 if rc else 1
    elif isinstance(rc, int):
        returncode = rc
    else:
        returncode = 1
    return subprocess.CompletedProcess(
        args=[str(SPA), *args],
        returncode=returncode,
        stdout=stdout.getvalue(),
        stderr=stderr.getvalue(),
    )


def _spa_init_argv(args: Sequence[str]) -> list[str]:
    """Inject --skip-doctor and a default --provider unless the test already passed one."""
    argv = list(args)
    if "--skip-doctor" not in argv:
        argv.insert(0, "--skip-doctor")
    migrating = "--from" in argv or "--migrate" in argv
    composing = "--example" in argv or "--architecture" in argv
    if "--provider" not in argv and (composing or not migrating):
        argv[0:0] = ["--provider", "aws"]
    return argv


def run_spa_init(args: Sequence[str], env=None, cwd=None, extra_env=None):
    """Run spa init in-process. Tests pass --provider aws unless they pass one, since init requires a provider."""
    return run_spa_inprocess(
        ["init", *_spa_init_argv(args)], env=env, cwd=cwd, extra_env=extra_env
    )


def run_spa_init_subprocess(args: Sequence[str], env=None, cwd=None, extra_env=None):
    """Process-boundary spa init (bin/spa argv0 / inherited env)."""
    return run_spa(["init", *_spa_init_argv(args)], env=env, cwd=cwd, extra_env=extra_env)


_TASK_NEST_KEYS = (
    "block",
    "rescue",
    "always",
    "tasks",
    "pre_tasks",
    "post_tasks",
    "handlers",
)


def _walk_tasks(node, ancestors_no_log=False, ancestors=()):
    """Yield (task, ancestors_no_log, ancestors) for each mapping in Ansible YAML.

    Recurses into block/rescue/always and play tasks/pre_tasks/post_tasks/handlers.
    ancestors_no_log is True when this task or an ancestor set no_log: true.
    ancestors is a tuple of parent mappings (the wrapping block/play dicts).
    """
    if isinstance(node, list):
        for item in node:
            yield from _walk_tasks(item, ancestors_no_log, ancestors)
        return
    if not isinstance(node, dict):
        return
    no_log = ancestors_no_log or node.get("no_log") is True
    yield node, no_log, ancestors
    nested = ancestors + (node,)
    for key in _TASK_NEST_KEYS:
        child = node.get(key)
        if child:
            yield from _walk_tasks(child, no_log, nested)
