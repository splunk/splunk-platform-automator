"""Cup config resolution, inventory hostvars, and connect PATH gate. Issue 62."""

from __future__ import annotations

import importlib.util
from dataclasses import replace

import pytest

from spa.paths import resolve_spa_paths
from spa.validate import validate_env
from spa_testutil import PROJECT_ROOT, run_spa_inprocess, write_min_env

pytestmark = [pytest.mark.local, pytest.mark.cli, pytest.mark.cli_config]

_PLUGIN = PROJECT_ROOT / "ansible" / "plugins" / "inventory" / "splunk-platform-automator.py"

VALIDATE_CONFIG = """\
plugin: splunk-platform-automator
schema_version: 1
splunk_defaults:
  splunk_admin_password: "{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}"
splunk_hosts:
  - name: sh1
    roles: [search_head]
"""


def _inventory_module():
    spec = importlib.util.spec_from_file_location("spa_inventory_plugin_cup", _PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Inventory:
    def __init__(self):
        self.hosts = {}

    def set_variable(self, host, key, value):
        self.hosts.setdefault(host, {})[key] = value


def _paths(tmp_path, body):
    config_path = tmp_path / "config" / "splunk_config.yml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(body, encoding="utf-8")
    base = resolve_spa_paths(start_dir=PROJECT_ROOT)
    return replace(
        base,
        spa_env_dir=tmp_path,
        config_file=config_path,
        inventory_dir=tmp_path / "inventory",
        terraform_state_dir=tmp_path / "terraform" / "aws",
        roots_differ=True,
    )


def _no_cup(name, **_kwargs):
    if name == "cup":
        return None
    import shutil

    return shutil.which(name)


def test_inventory_emits_resolved_cup_hostvars():
    module = _inventory_module()
    assert "cup" in module._HOST_VAR_SKIP
    inventory = _Inventory()
    config = {
        "cup": {"connect": True, "token_expire": 30, "name_prefix": "lab"},
        "splunk_hosts": [
            {
                "name": "sh1",
                "roles": ["search_head"],
                "cup": {"user": "cup_reader"},
            }
        ],
    }
    module.publish_host_vars(
        inventory,
        "sh1",
        config["splunk_hosts"][0],
        config=config,
    )
    hostvars = inventory.hosts["sh1"]
    assert "cup" not in hostvars
    assert hostvars["cup_connect"] is True
    assert hostvars["cup_user"] == "cup_reader"
    assert hostvars["cup_token_expire"] == 30
    assert hostvars["cup_insecure"] is True
    assert hostvars["cup_name_prefix"] == "lab"
    assert "cup_login" not in hostvars


def test_inventory_cup_login_uses_env_dir_not_splunk_env_name():
    module = _inventory_module()
    inventory = _Inventory()
    config = {
        "splunk_defaults": {"splunk_env_name": "splk"},
        "cup": {"connect": True},
        "splunk_hosts": [
            {"name": "sh1", "roles": ["search_head"]},
            {"name": "sh2", "roles": ["search_head"], "cup": {"name_prefix": "other"}},
        ],
    }
    for host in config["splunk_hosts"]:
        module.publish_host_vars(
            inventory, host["name"], host, config=config, env_dir="/labs/my-lab"
        )
    assert inventory.hosts["sh1"]["cup_login"] == "spa-my-lab-sh1"
    assert inventory.hosts["sh2"]["cup_login"] == "other-my-lab-sh2"
    from spa.cup import selected_cup_hosts

    listed = {row["host"]: row["login"] for row in selected_cup_hosts(config, "my-lab")}
    assert listed == {
        "sh1": inventory.hosts["sh1"]["cup_login"],
        "sh2": inventory.hosts["sh2"]["cup_login"],
    }


def test_inventory_optional_sections_include_cup():
    import ast

    tree = ast.parse(_PLUGIN.read_text(encoding="utf-8"))
    sections = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "optional_sections" for t in node.targets)
    ]
    assert sections, "optional_sections not found in inventory plugin"
    assert "cup" in ast.literal_eval(sections[0])


def test_validate_fails_connect_true_when_cup_missing(tmp_path, monkeypatch):
    from spa.cup import CUP_MISSING_ERROR

    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    monkeypatch.setenv("SPLUNK_ADMIN_PASSWORD", "present")
    body = VALIDATE_CONFIG.replace(
        "splunk_hosts:",
        "cup:\n  connect: true\nsplunk_hosts:",
    )
    result = validate_env(_paths(tmp_path, body))
    assert result.ok is False
    assert result.code == 1
    assert result.error == CUP_MISSING_ERROR
    assert "Install cup" in result.error


def test_token_expire_publishes_omit_safe_default():
    from spa.catalog import schema_key_details

    detail = schema_key_details()["cup.token_expire"]
    assert detail["default"] == 999


def test_cup_role_defaults_match_python_defaults():
    import yaml

    from spa.cup import CUP_DEFAULTS

    defaults = yaml.safe_load(
        (PROJECT_ROOT / "ansible" / "roles" / "cup_connect" / "defaults" / "main.yml").read_text(
            encoding="utf-8"
        )
    )
    assert defaults["cup_connect"] == CUP_DEFAULTS["connect"]
    assert defaults["cup_user"] == CUP_DEFAULTS["user"]
    assert defaults["cup_token_expire"] == CUP_DEFAULTS["token_expire"]
    assert defaults["cup_insecure"] == CUP_DEFAULTS["insecure"]
    assert defaults["cup_name_prefix"] == CUP_DEFAULTS["name_prefix"]


def test_require_cup_binary_none_when_connect_false_or_omitted(monkeypatch):
    from spa.cup import require_cup_binary

    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    assert require_cup_binary({}) is None
    assert require_cup_binary({"cup": {"connect": False}}) is None
    assert require_cup_binary({"cup": {"user": "admin"}}) is None
    assert require_cup_binary(
        {"splunk_hosts": [{"name": "sh1", "cup": {"user": "ops"}}]}
    ) is None


def test_validate_fails_host_connect_true_when_cup_missing(tmp_path, monkeypatch):
    from spa.cup import CUP_MISSING_ERROR

    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    monkeypatch.setenv("SPLUNK_ADMIN_PASSWORD", "present")
    body = """\
plugin: splunk-platform-automator
schema_version: 1
splunk_defaults:
  splunk_admin_password: "{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}"
splunk_hosts:
  - name: sh1
    roles: [search_head]
    cup:
      connect: true
"""
    result = validate_env(_paths(tmp_path, body))
    assert result.ok is False
    assert result.error == CUP_MISSING_ERROR


SELECTION_CONFIG = {
    "splunk_defaults": {"splunk_env_name": "splk"},
    "cup": {"connect": True},
    "splunk_hosts": [
        {"name": "sh1", "roles": ["search_head"]},
        {"name": "idx1", "roles": ["indexer"]},
        {
            "name": "sh2",
            "roles": ["search_head"],
            "cup": {"name_prefix": "other", "user": "cup_reader"},
        },
        {"name": "uf1", "roles": ["universal_forwarder"]},
        {"name": "ldap1", "roles": ["ldap_server"]},
    ],
}


def test_selected_hosts_default_profile_name_and_host_prefix_override():
    from spa.cup import selected_cup_hosts

    rows = selected_cup_hosts(SELECTION_CONFIG, "lab")
    by_host = {row["host"]: row for row in rows}
    assert set(by_host) == {"sh1", "idx1", "sh2"}
    assert by_host["sh1"]["login"] == "spa-lab-sh1"
    assert by_host["sh1"]["user"] == "admin"
    assert by_host["sh1"]["token_expire"] == 999
    assert by_host["sh1"]["insecure"] is True
    assert by_host["idx1"]["login"] == "spa-lab-idx1"
    assert by_host["sh2"]["login"] == "other-lab-sh2"
    assert by_host["sh2"]["user"] == "cup_reader"
    assert by_host["sh1"]["login"] != by_host["sh2"]["login"]


def test_prune_set_uses_exact_profile_names_only():
    from spa.cup import prune_profile_names, prune_set

    names = prune_profile_names(SELECTION_CONFIG, "lab")
    assert names == {"spa-lab-sh1", "spa-lab-idx1", "other-lab-sh2"}
    assert "spa-lab-uf1" not in names
    existing = {"spa-lab-sh1", "spa-lab-2-sh1", "other-lab-sh2", "hand-made"}
    assert prune_set(SELECTION_CONFIG, existing, "lab") == {"spa-lab-sh1", "other-lab-sh2"}
    assert "spa-lab-2-sh1" not in prune_set(SELECTION_CONFIG, existing, "lab")


def test_host_only_connect_selects_without_root_cup_block():
    from spa.cup import selected_cup_hosts

    config = {
        "splunk_defaults": {"splunk_env_name": "splk"},
        "splunk_hosts": [
            {"name": "sh1", "roles": ["search_head"], "cup": {"connect": True}},
            {"name": "idx1", "roles": ["indexer"]},
        ],
    }
    rows = selected_cup_hosts(config, "lab")
    assert [row["host"] for row in rows] == ["sh1"]
    assert rows[0]["login"] == "spa-lab-sh1"


def test_env_name_is_registered_init_name_else_dir_basename(tmp_path, monkeypatch):
    from spa.cup import cup_env_name
    from spa.registry import register_environment

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    named = tmp_path / "lab-dir"
    named.mkdir()
    unnamed = tmp_path / "my-lab"
    unnamed.mkdir()
    register_environment("blue", named)
    assert cup_env_name(named) == "blue"
    assert cup_env_name(str(named) + "/") == "blue"
    assert cup_env_name(unnamed) == "my-lab"

    module = _inventory_module()
    inventory = _Inventory()
    host = {"name": "sh1", "roles": ["search_head"]}
    config = {
        "splunk_defaults": {"splunk_env_name": "splk"},
        "cup": {"connect": True},
        "splunk_hosts": [host],
    }
    module.publish_host_vars(inventory, "sh1", host, config=config, env_dir=named)
    assert inventory.hosts["sh1"]["cup_login"] == "spa-blue-sh1"


def test_cup_list_data_absent_when_cup_missing_and_present_from_auth_list():
    from spa.cup import CUP_NOT_INSTALLED, cup_list_data, format_cup_list_text

    missing = cup_list_data(SELECTION_CONFIG, "lab", profiles=None, installed=False)
    assert missing["cup_installed"] is False
    assert missing["reason"] == CUP_NOT_INSTALLED
    assert "next" not in missing
    by_host = {row["host"]: row for row in missing["hosts"]}
    assert by_host["sh1"]["profile"] == "absent"
    assert by_host["sh1"]["login"] == "spa-lab-sh1"
    assert by_host["sh2"]["user"] == "cup_reader"
    text = format_cup_list_text(missing)
    assert "cup: not installed" in text
    assert "spa-lab-sh1" in text
    assert "not connected" in text
    assert "absent" not in text
    for row in missing["hosts"]:
        assert set(row) <= {
            "host",
            "login",
            "user",
            "token_expire",
            "insecure",
            "profile",
        }

    present = cup_list_data(
        SELECTION_CONFIG, "lab", profiles={"spa-lab-sh1", "spa-lab-2-sh1"}, installed=True
    )
    assert present["cup_installed"] is True
    assert "reason" not in present
    listed = {row["host"]: row for row in present["hosts"]}
    assert listed["sh1"]["profile"] == "present"
    assert listed["idx1"]["profile"] == "absent"
    assert listed["sh2"]["profile"] == "absent"
    present_text = format_cup_list_text(present)
    statuses = [line.rsplit("  ", 1)[-1] for line in present_text.splitlines() if line.strip()]
    assert "(connected)" in statuses
    assert "(not connected)" in statuses
    from spa.next_steps import cup_list_next

    follow = cup_list_next(present)
    assert follow
    assert "not connected" in follow[0]["ask"]
    all_connected = cup_list_data(
        SELECTION_CONFIG,
        "lab",
        profiles={"spa-lab-sh1", "spa-lab-idx1", "other-lab-sh2"},
        installed=True,
    )
    assert cup_list_next(all_connected) == []
    connected_text = format_cup_list_text(all_connected)
    assert "(not connected)" not in connected_text
    assert "(connected)" in connected_text


LIST_CONFIG = """\
plugin: splunk-platform-automator
schema_version: 1
splunk_defaults:
  splunk_env_name: splk
  splunk_admin_password: "{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}"
cup:
  connect: true
splunk_hosts:
  - name: sh1
    roles: [search_head]
  - name: uf1
    roles: [universal_forwarder]
"""


def test_cup_list_cli_shows_selection_when_cup_missing(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    dest = write_min_env(tmp_path / "lab")
    (dest / "config" / "splunk_config.yml").write_text(LIST_CONFIG, encoding="utf-8")
    env = {"SPA_HOME": str(PROJECT_ROOT), "SPA_ENV_DIR": str(dest)}
    human = run_spa_inprocess(["--no-agent", "cup", "list"], extra_env=env)
    assert human.returncode == 0, human.stderr
    assert "cup: not installed" in human.stdout
    assert "spa-lab-sh1" in human.stdout
    assert "not connected" in human.stdout
    assert "absent" not in human.stdout
    assert "uf1" not in human.stdout
    assert "Next:" not in human.stderr
    agent = run_spa_inprocess(["--agent", "cup", "list"], extra_env=env)
    payload = json.loads(agent.stdout)
    assert payload["ok"] is True
    assert payload["data"]["cup_installed"] is False
    assert payload["data"]["reason"] == "cup not installed"
    assert "next" not in payload["data"]
    hosts = {row["host"]: row for row in payload["data"]["hosts"]}
    assert set(hosts) == {"sh1"}
    assert hosts["sh1"]["login"] == "spa-lab-sh1"
    assert hosts["sh1"]["profile"] == "absent"


def test_cup_connect_skipped_when_cup_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    dest = write_min_env(tmp_path / "lab")
    (dest / "config" / "splunk_config.yml").write_text(LIST_CONFIG, encoding="utf-8")
    env = {"SPA_HOME": str(PROJECT_ROOT), "SPA_ENV_DIR": str(dest)}
    human = run_spa_inprocess(["--no-agent", "cup", "connect", "--yes"], extra_env=env)
    assert human.returncode == 1
    assert "cup not installed" in human.stderr
    agent = run_spa_inprocess(["--agent", "cup", "connect", "--yes"], extra_env=env)
    import json

    payload = json.loads(agent.stdout)
    assert payload["ok"] is False
    assert payload["error"] == "cup not installed"
    assert "data" not in payload


CUP_CONNECT_SENTINEL = "tok_sentinel_value_not_for_output"
_CUP_CONNECT_YML = PROJECT_ROOT / "ansible" / "cup_connect.yml"
_CUP_CONNECT_ROLE = PROJECT_ROOT / "ansible" / "roles" / "cup_connect" / "tasks"


def _walk_tasks(node, ancestors_no_log=False):
    if isinstance(node, list):
        for item in node:
            yield from _walk_tasks(item, ancestors_no_log)
        return
    if not isinstance(node, dict):
        return
    no_log = ancestors_no_log or node.get("no_log") is True
    yield node, no_log
    for key in ("block", "rescue", "always"):
        yield from _walk_tasks(node.get(key) or [], no_log)


def _include_role_task_file(task):
    spec = task.get("ansible.builtin.include_role") or task.get("include_role")
    if not isinstance(spec, dict) or spec.get("name") != "cup_connect":
        return None
    stem = spec.get("tasks_from") or "main"
    return _CUP_CONNECT_ROLE / ("%s.yml" % stem)


def _include_tasks_file(task, current):
    spec = task.get("ansible.builtin.include_tasks") or task.get("include_tasks")
    if spec is None:
        return None
    raw = spec if isinstance(spec, str) else spec.get("file")
    if not raw:
        return None
    path = (current.parent / raw).resolve()
    if _CUP_CONNECT_ROLE.resolve() not in path.parents and path.parent != _CUP_CONNECT_ROLE.resolve():
        return None
    return path


def _role_tasks_from(path, seen=None):
    import yaml

    seen = seen if seen is not None else set()
    resolved = path.resolve()
    if resolved in seen or not path.is_file():
        return []
    seen.add(resolved)
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    tasks = []
    for task, no_log in _walk_tasks(loaded):
        tasks.append((task, no_log))
        nested = _include_tasks_file(task, path)
        if nested is not None:
            tasks.extend(_role_tasks_from(nested, seen))
    return tasks


def _cup_connect_plays_and_tasks():
    import yaml

    plays = yaml.safe_load(_CUP_CONNECT_YML.read_text(encoding="utf-8")) or []
    tasks = []
    for play in plays:
        if not isinstance(play, dict):
            continue
        for task in play.get("tasks") or []:
            tasks.extend(_walk_tasks(task))
            included = _include_role_task_file(task if isinstance(task, dict) else {})
            if included is not None:
                tasks.extend(_role_tasks_from(included))
        for role in play.get("roles") or []:
            name = role if isinstance(role, str) else (role.get("role") or role.get("name"))
            if name != "cup_connect":
                continue
            stem = "main"
            if isinstance(role, dict):
                stem = role.get("tasks_from") or "main"
            tasks.extend(_role_tasks_from(_CUP_CONNECT_ROLE / ("%s.yml" % stem)))
    return plays, tasks


def test_shape_cup_connect_result_failed_row_is_not_ok():
    from spa.cup import cup_connect_error, shape_cup_connect_result

    data = shape_cup_connect_result(
        [
            {
                "host": "sh1",
                "login": "spa-lab-sh1",
                "user": "admin",
                "status": "created",
            },
            {
                "host": "idx1",
                "login": "spa-lab-idx1",
                "user": "admin",
                "status": "failed",
                "reason": "mint failed",
                "token": CUP_CONNECT_SENTINEL,
            },
        ]
    )
    assert [row["status"] for row in data["hosts"]] == ["created", "failed"]
    assert data["hosts"][1]["reason"] == "mint failed"
    for row in data["hosts"]:
        assert set(row) <= {"host", "login", "user", "status", "reason"}
        assert CUP_CONNECT_SENTINEL not in str(row)
    assert cup_connect_error(data["hosts"]) == "cup connect failed (idx1: mint failed)"


def test_shape_cup_connect_result_unreachable_is_skipped():
    from spa.cup import cup_connect_error, shape_cup_connect_result

    data = shape_cup_connect_result(
        [
            {
                "host": "sh1",
                "login": "spa-lab-sh1",
                "user": "admin",
                "status": "skipped",
                "reason": "ansible_host:8089 unreachable from operator machine",
            }
        ]
    )
    assert data["hosts"][0]["status"] == "skipped"
    assert "unreachable" in data["hosts"][0]["reason"]
    assert cup_connect_error(data["hosts"]) is None


def test_format_cup_connect_text_omits_token():
    from spa.cup import format_cup_connect_text, shape_cup_connect_result

    data = shape_cup_connect_result(
        [
            {
                "host": "sh1",
                "login": "spa-lab-sh1",
                "user": "admin",
                "status": "created",
                "token": CUP_CONNECT_SENTINEL,
            }
        ]
    )
    text = format_cup_connect_text(data)
    assert "spa-lab-sh1" in text
    assert "created" in text
    assert CUP_CONNECT_SENTINEL not in text
    assert "token" not in text.lower()


def test_cup_connect_rows_from_run_reads_custom_stats():
    from spa.cup import cup_connect_rows_from_run

    rows = cup_connect_rows_from_run(
        {
            "playbook": "cup_connect",
            "custom_stats": {
                "cup_connect_hosts": [
                    {
                        "host": "sh1",
                        "login": "spa-lab-sh1",
                        "user": "admin",
                        "status": "skipped",
                        "reason": "cup auth test passed",
                    }
                ]
            },
        }
    )
    assert rows[0]["host"] == "sh1"
    assert rows[0]["status"] == "skipped"


def test_cup_connect_secret_tasks_use_no_log_and_cup_login_uses_argv():
    _plays, tasks = _cup_connect_plays_and_tasks()
    secret_tasks = []
    cup_login_tasks = []
    for task, no_log in tasks:
        uri = task.get("ansible.builtin.uri") or task.get("uri") or {}
        command = task.get("ansible.builtin.command") or task.get("command") or {}
        if uri.get("password") is not None or "token" in str(uri.get("body") or "").lower():
            secret_tasks.append((task, no_log))
        argv = command.get("argv") if isinstance(command, dict) else None
        cmd = command.get("cmd") if isinstance(command, dict) else None
        argv_text = " ".join(str(part) for part in argv) if isinstance(argv, list) else str(argv or "")
        is_login = "cup_login_argv" in argv_text or (
            "auth" in argv_text
            and "login" in argv_text
            and "--help" not in argv_text
            and ("--token" in argv_text or "--token-file" in argv_text)
        )
        if is_login:
            cup_login_tasks.append((task, no_log, command))
        elif isinstance(cmd, str) and "auth login" in cmd:
            cup_login_tasks.append((task, no_log, command))
    assert secret_tasks, "expected credentialed uri tasks"
    for task, no_log in secret_tasks:
        assert no_log is True, task.get("name")
    assert cup_login_tasks, "expected cup auth login command"
    for task, no_log, command in cup_login_tasks:
        assert no_log is True, task.get("name")
        assert "argv" in command, task.get("name")
        assert "cmd" not in command, task.get("name")
        argv = command.get("argv") or []
        joined = " ".join(str(part) for part in argv)
        assert "/bin/sh" not in joined
        assert "bash" not in joined


def test_cup_connect_session_shapes_mocked_playbook_stats(tmp_path, monkeypatch):
    import json

    from spa.api import CommandResult, open_session

    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    dest = write_min_env(tmp_path / "lab")
    (dest / "config" / "splunk_config.yml").write_text(LIST_CONFIG, encoding="utf-8")
    monkeypatch.setenv("SPA_HOME", str(PROJECT_ROOT))
    monkeypatch.setenv("SPA_ENV_DIR", str(dest))

    def fake_run(self, name, **kwargs):
        assert name == "cup_connect"
        return CommandResult(
            ok=True,
            data={
                "playbook": "cup_connect",
                "log": str(dest / "logs" / "fake.jsonl"),
                "custom_stats": {
                    "cup_connect_hosts": [
                        {
                            "host": "sh1",
                            "login": "spa-lab-sh1",
                            "user": "admin",
                            "status": "failed",
                            "reason": "mint failed",
                            "token": CUP_CONNECT_SENTINEL,
                        }
                    ]
                },
            },
        )

    monkeypatch.setattr("spa.api.LocalSpaSession.run", fake_run)
    session = open_session(start_dir=str(dest))
    result = session.cup_connect(confirm=True, agent=True)
    assert result.ok is False
    assert result.code == 1
    assert "idx1" not in (result.error or "")
    assert "sh1" in (result.error or "")
    assert CUP_CONNECT_SENTINEL not in json.dumps(result.to_dict())
    assert result.data["hosts"][0]["status"] == "failed"
    assert "token" not in result.data["hosts"][0]

    env = {"SPA_HOME": str(PROJECT_ROOT), "SPA_ENV_DIR": str(dest)}
    human = run_spa_inprocess(["--no-agent", "cup", "connect", "--yes"], extra_env=env)
    assert human.returncode == 1
    assert "spa-lab-sh1" in human.stdout
    assert CUP_CONNECT_SENTINEL not in human.stdout + human.stderr
    agent = run_spa_inprocess(["--agent", "cup", "connect", "--yes"], extra_env=env)
    payload = json.loads(agent.stdout)
    assert payload["ok"] is False
    assert CUP_CONNECT_SENTINEL not in agent.stdout
    assert payload["data"]["hosts"][0]["status"] == "failed"


def test_runlog_envelope_keeps_cup_connect_custom_stats(tmp_path):
    from io import StringIO

    from spa.cup import cup_connect_rows_from_run
    from spa.paths import resolve_spa_paths
    from spa.runlog import RunLog
    from spa_testutil import min_env_vars

    extra = min_env_vars(tmp_path)
    paths = resolve_spa_paths(environ={**extra})
    log = RunLog(
        paths,
        "run",
        "ansible/cup_connect.yml",
        agent=True,
        heartbeat_seconds=0,
        stream=StringIO(),
    )
    log.emit(
        {
            "kind": "recap",
            "custom_stats": {
                "_run": {
                    "cup_connect_hosts": [
                        {
                            "host": "sh1",
                            "login": "spa-lab-sh1",
                            "user": "admin",
                            "status": "created",
                        }
                    ]
                }
            },
        }
    )
    fields = log.envelope_fields()
    rows = cup_connect_rows_from_run(fields)
    assert rows[0]["login"] == "spa-lab-sh1"
    assert rows[0]["status"] == "created"
    assert CUP_CONNECT_SENTINEL not in log.jsonl_path.read_text(encoding="utf-8")


DEPLOY_CUP_CONFIG = """\
plugin: splunk-platform-automator
schema_version: 1
terraform:
  aws:
    region: eu-central-1
cup:
  connect: true
splunk_defaults:
  splunk_env_name: splk
splunk_hosts:
  - name: idx1
    roles: [indexer]
  - name: idx2
    roles: [indexer]
"""

DEPLOY_NO_CUP_CONFIG = """\
plugin: splunk-platform-automator
schema_version: 1
terraform:
  aws:
    region: eu-central-1
splunk_defaults:
  splunk_env_name: splk
splunk_hosts:
  - name: idx1
    roles: [indexer]
  - name: idx2
    roles: [indexer]
"""


def _cup_deploy_session(tmp_path, body, monkeypatch):
    from spa.api import LocalSpaSession
    from spa_testutil import seed_baseconfig_dir, seed_software_dir

    paths = _paths(tmp_path, body)
    paths = replace(
        paths,
        software_dir=seed_software_dir(tmp_path),
        baseconfig_dir=seed_baseconfig_dir(tmp_path),
    )
    (paths.terraform_state_dir).mkdir(parents=True, exist_ok=True)
    (paths.terraform_state_dir / "terraform.tfstate").write_text(
        '{"resources": [{"type": "aws_instance"}]}',
        encoding="utf-8",
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text(
        'idx1 ansible_host="example.invalid"\nidx2 ansible_host="example.invalid"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("spa.hosts.ping_hosts", lambda *a, **k: {"hosts": []})
    return paths, LocalSpaSession(paths=paths)


def test_prune_cup_auth_profiles_removes_exact_owned_names_only(monkeypatch):
    from spa.cup import prune_cup_auth_profiles

    removed = []
    monkeypatch.setattr("spa.cup.cup_is_installed", lambda: True)
    monkeypatch.setattr(
        "spa.cup.remove_cup_profile",
        lambda name: removed.append(name) or None,
    )
    rows = prune_cup_auth_profiles(
        SELECTION_CONFIG,
        "lab",
        existing={"spa-lab-sh1", "spa-lab-2-sh1", "hand-made", "other-lab-sh2"},
    )
    assert set(removed) == {"spa-lab-sh1", "other-lab-sh2"}
    assert "spa-lab-2-sh1" not in removed
    assert "hand-made" not in removed
    assert {row["login"] for row in rows} == {"spa-lab-sh1", "other-lab-sh2"}
    assert all(row["status"] == "removed" for row in rows)
    assert all("token" not in row for row in rows)


def test_deploy_succeeds_without_cup_when_connect_not_true(tmp_path, monkeypatch):
    from spa.api import CommandResult

    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    monkeypatch.setattr("spa.playbooks.resolve", lambda *a, **k: "deploy_site.yml")
    monkeypatch.setattr("spa.playbooks.run_playbook", lambda *a, **k: 0)
    paths, session = _cup_deploy_session(tmp_path, DEPLOY_NO_CUP_CONFIG, monkeypatch)
    called = []

    def fake_connect(self, confirm=False, agent=False, limit_hosts=None):
        called.append((confirm, agent))
        return CommandResult(ok=True, data={"hosts": []})

    monkeypatch.setattr("spa.api.LocalSpaSession.cup_connect", fake_connect)
    result = session.deploy(confirm=True)
    assert result.ok
    assert called == []
    assert paths.terraform_state_dir.exists()


def test_deploy_fails_connect_true_when_cup_missing(tmp_path, monkeypatch):
    from spa.cup import CUP_MISSING_ERROR

    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    ran = []
    monkeypatch.setattr(
        "spa.playbooks.run_playbook", lambda *a, **k: ran.append("playbook") or 0
    )
    _paths_for_env, session = _cup_deploy_session(
        tmp_path, DEPLOY_CUP_CONFIG, monkeypatch
    )
    result = session.deploy(confirm=True)
    assert result.ok is False
    assert result.code == 1
    assert result.error == CUP_MISSING_ERROR
    assert ran == []


def test_deploy_runs_cup_connect_after_site_when_hosts_selected(tmp_path, monkeypatch):
    from spa.api import CommandResult

    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    order = []
    monkeypatch.setattr("spa.playbooks.resolve", lambda *a, **k: "deploy_site.yml")
    monkeypatch.setattr(
        "spa.playbooks.run_playbook",
        lambda *a, **k: order.append("deploy_site") or 0,
    )
    paths, session = _cup_deploy_session(tmp_path, DEPLOY_CUP_CONFIG, monkeypatch)

    def fake_connect(self, confirm=False, agent=False, limit_hosts=None):
        order.append(("cup_connect", confirm, agent))
        return CommandResult(
            ok=True,
            data={
                "hosts": [
                    {
                        "host": "idx1",
                        "login": "spa-lab-idx1",
                        "user": "admin",
                        "status": "created",
                    }
                ]
            },
        )

    monkeypatch.setattr("spa.api.LocalSpaSession.cup_connect", fake_connect)
    result = session.deploy(confirm=True, agent=True)
    assert result.ok
    assert order == ["deploy_site", ("cup_connect", True, True)]
    assert result.data["cup"]["hosts"][0]["login"] == "spa-lab-idx1"
    assert result.data["cup"]["hosts"][0]["status"] == "created"
    assert "token" not in result.data["cup"]["hosts"][0]
    assert CUP_CONNECT_SENTINEL not in __import__("json").dumps(result.to_dict())
    assert (result.data.get("next") or [{}])[0].get("id") == "hosts.linkpage"
    assert paths.terraform_state_dir.exists()


def test_deploy_skips_cup_connect_when_site_fails(tmp_path, monkeypatch):
    from spa.api import CommandResult

    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    monkeypatch.setattr("spa.playbooks.resolve", lambda *a, **k: "deploy_site.yml")
    monkeypatch.setattr("spa.playbooks.run_playbook", lambda *a, **k: 1)
    _paths_for_env, session = _cup_deploy_session(
        tmp_path, DEPLOY_CUP_CONFIG, monkeypatch
    )
    called = []

    def fake_connect(self, confirm=False, agent=False, limit_hosts=None):
        called.append(True)
        return CommandResult(ok=True, data={"hosts": []})

    monkeypatch.setattr("spa.api.LocalSpaSession.cup_connect", fake_connect)
    result = session.deploy(confirm=True)
    assert result.ok is False
    assert called == []
    assert "cup" not in (result.data or {})


def test_deploy_failed_cup_connect_is_not_ok_hosts_stay(tmp_path, monkeypatch):
    from spa.api import CommandResult

    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    monkeypatch.setattr("spa.playbooks.resolve", lambda *a, **k: "deploy_site.yml")
    monkeypatch.setattr("spa.playbooks.run_playbook", lambda *a, **k: 0)
    paths, session = _cup_deploy_session(tmp_path, DEPLOY_CUP_CONFIG, monkeypatch)

    def fake_connect(self, confirm=False, agent=False, limit_hosts=None):
        return CommandResult(
            ok=False,
            error="cup connect failed (idx1: mint failed)",
            code=1,
            data={
                "hosts": [
                    {
                        "host": "idx1",
                        "login": "spa-lab-idx1",
                        "status": "failed",
                        "reason": "mint failed",
                    }
                ]
            },
        )

    monkeypatch.setattr("spa.api.LocalSpaSession.cup_connect", fake_connect)
    result = session.deploy(confirm=True)
    assert result.ok is False
    assert result.code == 1
    assert "mint failed" in (result.error or "")
    assert result.data["cup"]["hosts"][0]["status"] == "failed"
    assert not (result.data or {}).get("next")
    assert paths.terraform_state_dir.exists()
    assert (paths.inventory_dir / "hosts").is_file()


def test_destroy_prunes_owned_profiles_when_connect_true(tmp_path, monkeypatch):
    monkeypatch.setattr("spa.executil.venv_required_error", lambda _paths: None)
    monkeypatch.setattr("spa.api.apply_paths_env", lambda *a, **k: {})
    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    existing = {"spa-lab-idx1", "spa-lab-2-idx1", "hand-made", "spa-lab-idx2"}
    removed = []
    monkeypatch.setattr("spa.cup.list_cup_auth_profiles", lambda: set(existing))
    monkeypatch.setattr(
        "spa.cup.remove_cup_profile",
        lambda name: removed.append(name) or None,
    )

    class FakeProvider:
        name = "test"
        creates_hosts = False

        def destroy(self, extra, **kwargs):
            del extra, kwargs
            return 0

    monkeypatch.setattr("spa.providers.get_provider", lambda _paths: FakeProvider())
    dest = write_min_env(tmp_path / "lab")
    (dest / "config" / "splunk_config.yml").write_text(DEPLOY_CUP_CONFIG, encoding="utf-8")
    monkeypatch.setenv("SPA_HOME", str(PROJECT_ROOT))
    monkeypatch.setenv("SPA_ENV_DIR", str(dest))
    from spa.api import open_session

    result = open_session(start_dir=str(dest)).destroy(confirm=True)
    assert result.ok, result.error
    assert set(removed) == {"spa-lab-idx1", "spa-lab-idx2"}
    assert "spa-lab-2-idx1" not in removed
    assert "hand-made" not in removed
    logins = {row["login"] for row in result.data["cup"]["hosts"]}
    assert logins == {"spa-lab-idx1", "spa-lab-idx2"}
    assert all(row["status"] == "removed" for row in result.data["cup"]["hosts"])


def test_destroy_succeeds_without_cup_when_connect_not_true(tmp_path, monkeypatch):
    monkeypatch.setattr("spa.executil.venv_required_error", lambda _paths: None)
    monkeypatch.setattr("spa.api.apply_paths_env", lambda *a, **k: {})
    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    removed = []
    monkeypatch.setattr(
        "spa.cup.remove_cup_profile",
        lambda name: removed.append(name) or None,
    )

    class FakeProvider:
        name = "test"
        creates_hosts = False

        def destroy(self, extra, **kwargs):
            del extra, kwargs
            return 0

    monkeypatch.setattr("spa.providers.get_provider", lambda _paths: FakeProvider())
    dest = write_min_env(tmp_path / "lab")
    (dest / "config" / "splunk_config.yml").write_text(
        DEPLOY_NO_CUP_CONFIG, encoding="utf-8"
    )
    monkeypatch.setenv("SPA_HOME", str(PROJECT_ROOT))
    monkeypatch.setenv("SPA_ENV_DIR", str(dest))
    from spa.api import open_session

    result = open_session(start_dir=str(dest)).destroy(confirm=True)
    assert result.ok, result.error
    assert removed == []
    assert "cup" not in (result.data or {})


def test_destroy_succeeds_without_cup_when_connect_true(tmp_path, monkeypatch):
    monkeypatch.setattr("spa.executil.venv_required_error", lambda _paths: None)
    monkeypatch.setattr("spa.api.apply_paths_env", lambda *a, **k: {})
    monkeypatch.setattr("spa.cup.shutil.which", _no_cup)
    removed = []
    monkeypatch.setattr(
        "spa.cup.remove_cup_profile",
        lambda name: removed.append(name) or None,
    )

    class FakeProvider:
        name = "test"
        creates_hosts = False

        def destroy(self, extra, **kwargs):
            del extra, kwargs
            return 0

    monkeypatch.setattr("spa.providers.get_provider", lambda _paths: FakeProvider())
    dest = write_min_env(tmp_path / "lab")
    (dest / "config" / "splunk_config.yml").write_text(DEPLOY_CUP_CONFIG, encoding="utf-8")
    monkeypatch.setenv("SPA_HOME", str(PROJECT_ROOT))
    monkeypatch.setenv("SPA_ENV_DIR", str(dest))
    from spa.api import open_session

    result = open_session(start_dir=str(dest)).destroy(confirm=True)
    assert result.ok, result.error
    assert removed == []



def test_cup_connect_tasks_that_touch_the_token_use_no_log():
    import re

    secret = re.compile(r"\bcup_token\b")
    _plays, tasks = _cup_connect_plays_and_tasks()
    touching = [
        (task, no_log)
        for task, no_log in tasks
        if "block" not in task
        and secret.search(str({k: v for k, v in task.items() if k not in ("name", "when")}))
    ]
    assert touching, "expected tasks that reference the minted token"
    for task, no_log in touching:
        assert no_log is True, task.get("name")


def test_cup_connect_mint_play_ignores_unreachable_hosts():
    plays, _tasks = _cup_connect_plays_and_tasks()
    mint = [play for play in plays if play.get("hosts") == "cup_mint"]
    assert len(mint) == 1
    assert mint[0].get("ignore_unreachable") is True


def test_deploy_hosts_limit_reaches_cup_connect(tmp_path, monkeypatch):
    from spa.api import CommandResult

    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    monkeypatch.setattr("spa.playbooks.resolve", lambda *a, **k: "deploy_site.yml")
    monkeypatch.setattr("spa.playbooks.run_playbook", lambda *a, **k: 0)
    paths, session = _cup_deploy_session(tmp_path, DEPLOY_CUP_CONFIG, monkeypatch)
    monkeypatch.setattr(
        "spa.api.LocalSpaSession._resolve_hosts", lambda self, hosts: list(hosts or []) or None
    )
    seen = {}

    def fake_run(self, name, extra=None, confirm=False, agent=False, **_k):
        seen["name"] = name
        seen["extra"] = extra
        return CommandResult(ok=True, data={"custom_stats": {"cup_connect_hosts": []}})

    monkeypatch.setattr("spa.api.LocalSpaSession.run", fake_run)
    result = session.deploy(hosts=["idx1"], confirm=True, agent=True)
    assert result.ok, result.error
    assert seen["name"] == "cup_connect"
    assert seen["extra"][0] == "-e"
    assert __import__("json").loads(seen["extra"][1]) == {"cup_limit_hosts": ["idx1"]}
    assert "--limit" not in seen["extra"]
