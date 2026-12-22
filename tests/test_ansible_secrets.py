"""Standing walkers: no CLI password interpolation; spa_splunk auth-file lifetime; secret-result no_log."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from spa_testutil import PROJECT_ROOT, _walk_tasks

pytestmark = pytest.mark.local

ANSIBLE_ROOT = PROJECT_ROOT / "ansible"
WRAPPER_SRC = (
    PROJECT_ROOT / "ansible" / "roles" / "splunk_software" / "files" / "spa_splunk"
)
HANDLERS_MAIN = PROJECT_ROOT / "ansible" / "roles" / "splunk_common" / "handlers" / "main.yml"

# Slice 2 files only. Paths are relative to ansible/. Companion assertion fails if
# an excluded file no longer interpolates a CLI secret (list cannot go stale).
SLICE2_CLI_EXCLUSIONS = (
    "roles/apps_es/tasks/es_install_search_head.yml",
    "roles/apps_es/tasks/es_install_deployer.yml",
    "verification/wait_for_kvstore.yml",
    "verification/verify_es.yml",
)

_CLI_HANDLER_NAMES = (
    "Wait for SHC service ready and call push bundle",
    "Push shcluster bundle",
    "Initiate SHC rolling restart",
    "Apply indexer cluster bundle",
    "Reload deploy-server",
)

_CMD_KEYS = (
    "ansible.builtin.command",
    "command",
    "ansible.builtin.shell",
    "shell",
)

_SECRET_MARKERS = (
    "splunk_admin_password",
    "splunk_shc_pass",
    "-auth admin:",
)

_AUTH_DEST_MARKERS = (
    "spa_cli_auth",
    "spa_cli_remote_password",
    "spa_cli_secret",
)


def _ansible_yaml_files():
    files = []
    for pattern in ("*.yml", "*.yaml"):
        files.extend(path for path in ANSIBLE_ROOT.rglob(pattern) if path.is_file())
    return sorted(files)


def _rel_ansible(path: Path) -> str:
    return path.relative_to(ANSIBLE_ROOT).as_posix()


def _load_yaml(path: Path):
    text = path.read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)
    return loaded


def _iter_file_tasks(path: Path):
    loaded = _load_yaml(path)
    for task, no_log, ancestors in _walk_tasks(loaded):
        yield task, no_log, ancestors


def _flatten_cli(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_flatten_cli(item))
        return out
    if isinstance(value, dict):
        out = []
        if "cmd" in value:
            out.extend(_flatten_cli(value["cmd"]))
        if "argv" in value:
            out.extend(_flatten_cli(value["argv"]))
        return out
    return [str(value)]


def _cli_fragments(task):
    fragments = []
    for key in _CMD_KEYS:
        if key in task:
            fragments.extend(_flatten_cli(task[key]))
    return fragments


def _cli_blob(task) -> str:
    return "\n".join(_cli_fragments(task))


def _secret_hits(blob: str) -> list[str]:
    return [marker for marker in _SECRET_MARKERS if marker in blob]


def _uses_spa_splunk(task) -> bool:
    return "spa_splunk" in _cli_blob(task)


def _include_stem(task, stem: str) -> bool:
    include = task.get("ansible.builtin.include_tasks") or task.get("include_tasks")
    if include is not None:
        raw = include if isinstance(include, str) else (
            include.get("file") if isinstance(include, dict) else ""
        )
        if raw and stem in str(raw):
            return True
    role = task.get("ansible.builtin.include_role") or task.get("include_role")
    if isinstance(role, dict):
        tasks_from = str(role.get("tasks_from") or "")
        name = tasks_from[:-4] if tasks_from.endswith(".yml") else tasks_from
        if name == stem:
            return True
    return False


def _contains_task(items, task) -> bool:
    for item in items:
        if item is task:
            return True
        if isinstance(item, dict):
            for key in ("block", "rescue", "always"):
                if _contains_task(item.get(key) or [], task):
                    return True
    return False


def _index_in_block(block_tasks, task):
    for index, item in enumerate(block_tasks):
        if item is task:
            return index
        if isinstance(item, dict) and _contains_task(
            (item.get("block") or []) + (item.get("rescue") or []) + (item.get("always") or []),
            task,
        ):
            return index
    return None


def _nested_includes(nodes, stem: str) -> bool:
    for node, _no_log, _ancestors in _walk_tasks(nodes):
        if _include_stem(node, stem):
            return True
    return False


def _wrapped_in_auth_block(task, ancestors) -> bool:
    for parent in reversed(ancestors):
        block_tasks = parent.get("block")
        if not isinstance(block_tasks, list):
            continue
        index = _index_in_block(block_tasks, task)
        if index is None:
            continue
        earlier = block_tasks[:index]
        always = parent.get("always") or []
        if _nested_includes(earlier, "cli_auth_ensure") and _nested_includes(
            always, "cli_auth_cleanup"
        ):
            return True
    return False


def _copy_spec(task):
    spec = task.get("ansible.builtin.copy") or task.get("copy")
    return spec if isinstance(spec, dict) else None


def _ini_spec(task):
    spec = task.get("community.general.ini_file") or task.get("ini_file")
    return spec if isinstance(spec, dict) else None


def _copy_dest(spec) -> str:
    return str(spec.get("dest") or "")


def test_cli_tasks_do_not_interpolate_admin_password():
    """Standard: command/shell/argv must not interpolate admin/SHC/remote passwords or literal -auth admin:."""
    excluded = []
    leaks = []
    found_exclusions = set()
    for path in _ansible_yaml_files():
        rel = _rel_ansible(path)
        is_excluded = rel in SLICE2_CLI_EXCLUSIONS
        file_hits = []
        for task, _no_log, _ancestors in _iter_file_tasks(path):
            blob = _cli_blob(task)
            if not blob:
                continue
            hits = _secret_hits(blob)
            if not hits:
                continue
            file_hits.extend(hits)
            if is_excluded:
                continue
            leaks.append("%s (%s)" % (rel, ", ".join(sorted(set(hits)))))
        if is_excluded:
            found_exclusions.add(rel)
            if file_hits:
                excluded.append(rel)
    missing = [rel for rel in SLICE2_CLI_EXCLUSIONS if rel not in found_exclusions]
    assert not missing, "slice-2 exclusion list names missing files: %s" % ", ".join(missing)
    stale = [rel for rel in SLICE2_CLI_EXCLUSIONS if rel not in excluded]
    assert not stale, (
        "slice-2 exclusion list is stale; these files no longer interpolate CLI secrets: %s"
        % ", ".join(stale)
    )
    assert not leaks, "CLI tasks interpolate secrets: " + "; ".join(leaks)


def test_wrapper_tasks_are_wrapped_in_auth_block():
    """Standard: every spa_splunk task sits in an ensure/cleanup block; CLI handlers are include_tasks."""
    unwrapped = []
    for path in _ansible_yaml_files():
        rel = _rel_ansible(path)
        for task, _no_log, ancestors in _iter_file_tasks(path):
            if not _uses_spa_splunk(task):
                continue
            if not _wrapped_in_auth_block(task, ancestors):
                unwrapped.append("%s: %s" % (rel, task.get("name") or "(unnamed)"))
    assert not unwrapped, "spa_splunk tasks missing cli_auth ensure/cleanup block: " + "; ".join(
        unwrapped
    )

    handlers = yaml.safe_load(HANDLERS_MAIN.read_text(encoding="utf-8")) or []
    assert isinstance(handlers, list)
    by_name = {task.get("name"): task for task in handlers if isinstance(task, dict)}
    missing_handlers = [name for name in _CLI_HANDLER_NAMES if name not in by_name]
    assert not missing_handlers, "CLI handler names missing: " + ", ".join(missing_handlers)
    bare = []
    for name in _CLI_HANDLER_NAMES:
        task = by_name[name]
        has_include = (
            "ansible.builtin.include_tasks" in task or "include_tasks" in task
        )
        has_command = "ansible.builtin.command" in task or "command" in task
        if not has_include or has_command:
            bare.append(name)
    assert not bare, "CLI handlers must be include_tasks, not a bare command: " + ", ".join(bare)


def test_secret_result_tasks_use_no_log():
    """Standard: auth-file/secret copies and user-seed.ini_file use no_log; no splunk hash-passwd."""
    auth_copies = []
    user_seed = []
    hash_passwd = []
    missing_no_log = []
    for path in _ansible_yaml_files():
        rel = _rel_ansible(path)
        for task, no_log, _ancestors in _iter_file_tasks(path):
            blob = _cli_blob(task)
            if "hash-passwd" in blob:
                hash_passwd.append("%s: %s" % (rel, task.get("name") or "(unnamed)"))
            copy = _copy_spec(task)
            if copy is not None:
                dest = _copy_dest(copy)
                if any(marker in dest for marker in _AUTH_DEST_MARKERS):
                    auth_copies.append((rel, dest, no_log, task.get("name")))
                    if not no_log:
                        missing_no_log.append("%s dest=%s" % (rel, dest))
            ini = _ini_spec(task)
            if ini is not None and "user-seed.conf" in str(ini.get("path") or ""):
                user_seed.append((rel, no_log, ini, task))
                if not no_log:
                    missing_no_log.append("%s user-seed.ini_file" % rel)
    assert auth_copies, "cli auth/secret copy tasks are missing"
    assert user_seed, "user-seed.conf ini_file task is missing"
    assert not hash_passwd, "first-party tasks must not run splunk hash-passwd: " + "; ".join(
        hash_passwd
    )
    assert not missing_no_log, "secret-result tasks missing no_log: " + "; ".join(missing_no_log)
    hashed_present = []
    password_present = False
    for _rel, _no_log, ini, task in user_seed:
        keys = []
        option = str(ini.get("option") or "")
        if option:
            keys.append((option, str(ini.get("state") or "present")))
        loop = task.get("loop") or []
        if isinstance(loop, list):
            for item in loop:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("varkey") or item.get("option") or "")
                if not key:
                    continue
                keys.append((key, str(item.get("state") or "present")))
        for key, state in keys:
            if key == "PASSWORD" and state != "absent":
                password_present = True
            if key == "HASHED_PASSWORD" and state != "absent":
                hashed_present.append(key)
    assert password_present, "user-seed.conf must write PASSWORD"
    assert not hashed_present, "user-seed.conf must not write HASHED_PASSWORD"


def test_spa_splunk_exec_appends_auth_except_for_cmd(tmp_path):
    """Shipped helper: spa_splunk execs splunk with -auth from the 0600 file; skips -auth for cmd."""
    assert WRAPPER_SRC.is_file(), "spa_splunk wrapper is missing"
    bindir = tmp_path / "bin"
    rundir = tmp_path / "var" / "run"
    bindir.mkdir(parents=True)
    rundir.mkdir(parents=True)
    wrapper = bindir / "spa_splunk"
    wrapper.write_bytes(WRAPPER_SRC.read_bytes())
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    argv_log = tmp_path / "argv.log"
    splunk = bindir / "splunk"
    splunk.write_text(
        "#!/bin/sh\nprintf '%%s\\0' \"$@\" > %s\n" % argv_log.as_posix(),
        encoding="utf-8",
    )
    splunk.chmod(splunk.stat().st_mode | stat.S_IXUSR)
    auth = rundir / "spa_cli_auth"
    auth.write_text("admin:sentinel-cli-auth", encoding="utf-8")
    os.chmod(auth, 0o600)
    env = os.environ.copy()
    env.pop("SPA_AUTH_FILE", None)
    env.pop("SPA_REMOTE_PASSWORD_FILE", None)
    env.pop("SPA_SECRET_FILE", None)

    def _run(argv):
        result = subprocess.run(
            [str(wrapper), *argv],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        recorded = Path(argv_log).read_bytes().split(b"\0")
        return [part.decode("utf-8") for part in recorded if part]

    recorded = _run(["show", "shcluster-status"])
    auth_value = auth.read_text(encoding="utf-8")
    assert recorded[:2] == ["show", "shcluster-status"]
    assert "-auth" in recorded
    assert recorded[recorded.index("-auth") + 1] == auth_value

    cmd_recorded = _run(["cmd", "btool", "server", "list"])
    assert cmd_recorded[:4] == ["cmd", "btool", "server", "list"]
    assert "-auth" not in cmd_recorded

    remote = rundir / "spa_cli_remote_password"
    remote.write_text("sentinel-remote-password", encoding="utf-8")
    os.chmod(remote, 0o600)
    remote_recorded = _run(["add", "search-server", "idx.example:8089", "-remoteUsername", "admin"])
    remote_value = remote.read_text(encoding="utf-8")
    assert "-remotePassword" in remote_recorded
    assert remote_recorded[remote_recorded.index("-remotePassword") + 1] == remote_value
    remote.unlink()

    secret = rundir / "spa_cli_secret"
    secret.write_text("sentinel-shc-secret", encoding="utf-8")
    os.chmod(secret, 0o600)
    secret_recorded = _run(["init", "shcluster-config", "-shcluster_label", "lab"])
    secret_value = secret.read_text(encoding="utf-8")
    assert "-secret" in secret_recorded
    assert secret_recorded[secret_recorded.index("-secret") + 1] == secret_value

    remote.write_text("sentinel-remote-password", encoding="utf-8")
    os.chmod(remote, 0o600)
    cmd_with_files = _run(["cmd", "btool", "server", "list"])
    assert cmd_with_files == ["cmd", "btool", "server", "list"]
