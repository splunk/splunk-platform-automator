"""Standing walkers: no CLI password interpolation; spa_splunk auth-file lifetime; secret-result no_log."""

from __future__ import annotations

import os
import re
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
    "ldap_root_passwd",
)

_AUTH_DEST_MARKERS = (
    "spa_cli_auth",
    "spa_cli_remote_password",
    "spa_cli_secret",
)

_URI_KEYS = ("ansible.builtin.uri", "uri")
_GET_URL_KEYS = ("ansible.builtin.get_url", "get_url")
_SET_FACT_KEYS = ("ansible.builtin.set_fact", "set_fact")
_TEMPFILE_KEYS = ("ansible.builtin.tempfile", "tempfile")

_PASSWORD_URL_MARKERS = (
    "splunk_admin_password",
    "splunkbase_password",
    "o11y_api_token",
    "snow_password",
)

_NAME_SECRET_MARKERS = (
    "splunk_admin_password",
    "splunkbase_password",
    "splunk_shc_pass",
    "o11y_api_token",
    "snow_password",
    "ldap_root_passwd",
)

_REQUIRED_SECRET_KINDS = (
    "cli-auth-copy",
    "user-seed",
    "secret-body",
    "secret-header",
    "token-set-fact",
    "cup-token",
    "hec-token-fetch",
    "secret-ini",
    "loginpage-user-info",
    "login-content",
    "ldap-pass-file",
    "terraform-env",
    "pass4symmkey",
)
_DEBUG_KEYS = ("ansible.builtin.debug", "debug")
_LDAP_CLI_RE = re.compile(r"\b(slappasswd|ldapadd)\b")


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


def _module_spec(task, keys):
    for key in keys:
        spec = task.get(key)
        if isinstance(spec, dict):
            return spec
    return None


def _headers_blob(spec) -> str:
    headers = spec.get("headers") or {}
    if isinstance(headers, dict):
        return "\n".join("%s: %s" % (key, value) for key, value in headers.items())
    return str(headers)


def _uri_url(spec) -> str:
    return str(spec.get("url") or "")


def _body_mapping(spec):
    body = spec.get("body")
    return body if isinstance(body, dict) else None


def _ini_writes_secret(task, spec) -> bool:
    option = str(spec.get("option") or "").lower()
    if option in {"password", "token"}:
        return True
    loop = task.get("loop") or []
    if not isinstance(loop, list):
        return False
    for item in loop:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or item.get("option") or item.get("varkey") or "").lower()
        if key in {"password", "token"}:
            return True
    return False


def _secret_result_kind(task):
    """Return a kind label when the task result or request body/header is a secret."""
    copy = _copy_spec(task)
    if copy is not None:
        dest = _copy_dest(copy)
        if any(marker in dest for marker in _AUTH_DEST_MARKERS):
            return "cli-auth-copy"
        content = str(copy.get("content") or "")
        if dest.endswith("cup_token") or "hostvars[cup_host].cup_token" in content:
            return "cup-token"
        if "ldap_root_passwd" in content:
            return "ldap-pass-file"
    ini = _ini_spec(task)
    if ini is not None:
        path = str(ini.get("path") or "")
        if "user-seed.conf" in path:
            return "user-seed"
        option = str(ini.get("option") or "")
        if option == "login_content":
            return "login-content"
        if option.lower() == "pass4symmkey":
            return "pass4symmkey"
        if _ini_writes_secret(task, ini):
            return "secret-ini"
    uri = _module_spec(task, _URI_KEYS)
    if uri is not None:
        url = _uri_url(uri)
        headers = _headers_blob(uri)
        body = _body_mapping(uri)
        if "X-Auth-Token" in headers or "X-SF-TOKEN" in headers:
            return "secret-header"
        if "Authorization" in headers and "Splunk" in headers:
            return "secret-header"
        if body is not None:
            keys = {str(key).lower() for key in body}
            if keys & {"password", "token", "secret"}:
                return "secret-body"
            values = "\n".join(str(value) for value in body.values())
            if any(
                marker in values
                for marker in ("splunkbase_password", "o11y_api_token", "_snow_password", "_sim_o11y_api_token")
            ):
                return "secret-body"
        if "account:login" in url:
            return "secret-body"
        if "/services/authorization/tokens" in url:
            return "cup-token"
        if "/storage/passwords" in url:
            return "secret-body"
        if "/services/data/inputs/http?" in url or url.rstrip("/").endswith("/services/data/inputs/http"):
            return "hec-token-fetch"
    get_url = _module_spec(task, _GET_URL_KEYS)
    if get_url is not None:
        headers = _headers_blob(get_url)
        if "X-Auth-Token" in headers or "splunkbase_token" in headers:
            return "secret-header"
    set_fact = _module_spec(task, _SET_FACT_KEYS)
    if set_fact is not None:
        keys = set(set_fact)
        if keys & {"splunkbase_token", "cup_token", "_snow_password", "_sim_o11y_api_token"}:
            return "token-set-fact"
        if "splunk_loginpage_user_info" in keys:
            return "loginpage-user-info"
        if "terraform_env" in keys:
            return "terraform-env"
    tempfile = _module_spec(task, _TEMPFILE_KEYS)
    if tempfile is not None and str(tempfile.get("suffix") or "").endswith(".cup_token"):
        return "cup-token"
    blob = _cli_blob(task)
    if blob and "hostvars[cup_host].cup_token" in blob:
        return "cup-token"
    if blob and "pass4SymmKey" in blob and (
        "btool" in blob or "egrep" in blob or "grep" in blob
    ):
        return "pass4symmkey"
    return None


def _task_label(rel: str, task) -> str:
    return "%s: %s" % (rel, task.get("name") or "(unnamed)")


def test_cli_tasks_do_not_interpolate_admin_password():
    """Standard: command/shell/argv must not interpolate admin/SHC/LDAP/remote passwords or literal -auth admin:."""
    leaks = []
    for path in _ansible_yaml_files():
        rel = _rel_ansible(path)
        for task, _no_log, _ancestors in _iter_file_tasks(path):
            blob = _cli_blob(task)
            if not blob:
                continue
            hits = _secret_hits(blob)
            if not hits:
                continue
            leaks.append("%s (%s)" % (rel, ", ".join(sorted(set(hits)))))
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
    """Standard: tasks whose result or request body/header is a secret use no_log; no splunk hash-passwd."""
    found_kinds = set()
    user_seed = []
    hash_passwd = []
    missing_no_log = []
    name_leaks = []
    ldap_hidden_cli = []
    terraform_debug = []
    for path in _ansible_yaml_files():
        rel = _rel_ansible(path)
        for task, no_log, _ancestors in _iter_file_tasks(path):
            name = str(task.get("name") or "")
            name_hits = [marker for marker in _NAME_SECRET_MARKERS if marker in name]
            if name_hits:
                name_leaks.append("%s (%s)" % (_task_label(rel, task), ", ".join(name_hits)))
            blob = _cli_blob(task)
            if "hash-passwd" in blob:
                hash_passwd.append(_task_label(rel, task))
            if blob and _LDAP_CLI_RE.search(blob) and no_log:
                ldap_hidden_cli.append(_task_label(rel, task))
            debug = _module_spec(task, _DEBUG_KEYS)
            if debug is not None and "terraform_env" in str(debug):
                terraform_debug.append(_task_label(rel, task))
            kind = _secret_result_kind(task)
            if kind is None:
                continue
            found_kinds.add(kind)
            if kind == "user-seed":
                user_seed.append((rel, no_log, _ini_spec(task), task))
            if not no_log:
                missing_no_log.append("%s [%s]" % (_task_label(rel, task), kind))
    assert not missing_no_log, "secret-result tasks missing no_log: " + "; ".join(missing_no_log)
    missing_kinds = [kind for kind in _REQUIRED_SECRET_KINDS if kind not in found_kinds]
    assert not missing_kinds, "secret-result walker found no tasks for: " + ", ".join(missing_kinds)
    assert user_seed, "user-seed.conf ini_file task is missing"
    assert not hash_passwd, "first-party tasks must not run splunk hash-passwd: " + "; ".join(
        hash_passwd
    )
    assert not name_leaks, "task names interpolate secrets: " + "; ".join(name_leaks)
    assert not ldap_hidden_cli, (
        "ldapadd/slappasswd must keep bind errors visible: " + "; ".join(ldap_hidden_cli)
    )
    assert not terraform_debug, "do not debug terraform_env: " + "; ".join(terraform_debug)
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


def test_authenticated_uri_passwords_use_module_field():
    """Standard: authenticated uri passes password via the module field, never in the URL."""
    url_leaks = []
    missing_password_field = []
    for path in _ansible_yaml_files():
        rel = _rel_ansible(path)
        for task, _no_log, _ancestors in _iter_file_tasks(path):
            uri = _module_spec(task, _URI_KEYS)
            if uri is None:
                continue
            url = _uri_url(uri)
            url_hits = [marker for marker in _PASSWORD_URL_MARKERS if marker in url]
            if url_hits:
                url_leaks.append("%s (%s)" % (_task_label(rel, task), ", ".join(url_hits)))
            if "user" not in uri:
                continue
            if "password" in uri:
                continue
            headers = _headers_blob(uri)
            if "X-Auth-Token" in headers or "X-SF-TOKEN" in headers or "Authorization" in headers:
                continue
            missing_password_field.append(_task_label(rel, task))
    assert not url_leaks, "uri URL interpolates a password: " + "; ".join(url_leaks)
    assert not missing_password_field, (
        "authenticated uri missing module password field: " + "; ".join(missing_password_field)
    )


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
