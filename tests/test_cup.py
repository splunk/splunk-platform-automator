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
    "splunk_defaults": {"splunk_env_name": "lab"},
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

    rows = selected_cup_hosts(SELECTION_CONFIG)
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

    names = prune_profile_names(SELECTION_CONFIG)
    assert names == {"spa-lab-sh1", "spa-lab-idx1", "other-lab-sh2"}
    assert "spa-lab-uf1" not in names
    existing = {"spa-lab-sh1", "spa-lab-2-sh1", "other-lab-sh2", "hand-made"}
    assert prune_set(SELECTION_CONFIG, existing) == {"spa-lab-sh1", "other-lab-sh2"}
    assert "spa-lab-2-sh1" not in prune_set(SELECTION_CONFIG, existing)


def test_host_only_connect_selects_without_root_cup_block():
    from spa.cup import selected_cup_hosts

    config = {
        "splunk_defaults": {"splunk_env_name": "lab"},
        "splunk_hosts": [
            {"name": "sh1", "roles": ["search_head"], "cup": {"connect": True}},
            {"name": "idx1", "roles": ["indexer"]},
        ],
    }
    rows = selected_cup_hosts(config)
    assert [row["host"] for row in rows] == ["sh1"]
    assert rows[0]["login"] == "spa-lab-sh1"


def test_env_name_falls_back_to_env_dir_basename():
    from spa.cup import cup_env_name

    assert cup_env_name({"splunk_defaults": {"splunk_env_name": "lab"}}) == "lab"
    assert cup_env_name({}, env_dir="/tmp/my-lab") == "my-lab"


def test_cup_list_data_absent_when_cup_missing_and_present_from_auth_list():
    from spa.cup import CUP_NOT_INSTALLED, cup_list_data, format_cup_list_text

    missing = cup_list_data(SELECTION_CONFIG, profiles=None, installed=False)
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
        SELECTION_CONFIG, profiles={"spa-lab-sh1", "spa-lab-2-sh1"}, installed=True
    )
    assert present["cup_installed"] is True
    assert "reason" not in present
    listed = {row["host"]: row for row in present["hosts"]}
    assert listed["sh1"]["profile"] == "present"
    assert listed["idx1"]["profile"] == "absent"
    assert listed["sh2"]["profile"] == "absent"


LIST_CONFIG = """\
plugin: splunk-platform-automator
schema_version: 1
splunk_defaults:
  splunk_env_name: lab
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
    dest = write_min_env(tmp_path / "env")
    (dest / "config" / "splunk_config.yml").write_text(LIST_CONFIG, encoding="utf-8")
    env = {"SPA_HOME": str(PROJECT_ROOT), "SPA_ENV_DIR": str(dest)}
    human = run_spa_inprocess(["--no-agent", "cup", "list"], extra_env=env)
    assert human.returncode == 0, human.stderr
    assert "cup: not installed" in human.stdout
    assert "spa-lab-sh1" in human.stdout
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
    dest = write_min_env(tmp_path / "env")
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
