"""Cup config resolution, inventory hostvars, and connect PATH gate. Issue 62."""

from __future__ import annotations

import importlib.util
from dataclasses import replace

import pytest

from spa.paths import resolve_spa_paths
from spa.validate import validate_env
from spa_testutil import PROJECT_ROOT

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
