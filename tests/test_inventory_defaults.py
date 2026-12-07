"""Inventory defaults loading."""

import importlib.util
from types import SimpleNamespace

import pytest

from spa_testutil import PROJECT_ROOT

pytestmark = pytest.mark.local

_PLUGIN = PROJECT_ROOT / "ansible" / "plugins" / "inventory" / "splunk-platform-automator.py"


def _inventory_module():
    spec = importlib.util.spec_from_file_location("spa_inventory_plugin", _PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.InventoryModule


class _RecordingInventory:
    """Minimal inventory stand-in for calling InventoryModule group helpers."""

    def __init__(self):
        self.groups = {}

    def add_group(self, name):
        self.groups.setdefault(name, [])

    def add_host(self, host, group=None):
        self.groups.setdefault("all", [])
        if host not in self.groups["all"]:
            self.groups["all"].append(host)
        if group and group != "all":
            self.groups.setdefault(group, [])
            if host not in self.groups[group]:
                self.groups[group].append(host)


def test_no_roles_host_is_in_all_not_splunk_software_uf_is_in_both():
    inventory = _inventory_module()
    plugin = inventory.__new__(inventory)
    plugin.inventory = _RecordingInventory()
    plugin.inventory.add_host("os1")
    plugin.inventory.add_host("uf1")
    plugin._add_role_groups({"universal_forwarder": ["uf1"]})
    assert "os1" in plugin.inventory.groups["all"]
    assert "uf1" in plugin.inventory.groups["all"]
    assert "os1" not in plugin.inventory.groups.get("splunk_software", [])
    assert "uf1" in plugin.inventory.groups["splunk_software"]


def test_relative_auth_dir_is_published_as_env_auth(tmp_path):
    env = tmp_path / "env"
    home = tmp_path / "home"
    env.mkdir()
    home.mkdir()
    inventory = _inventory_module()
    plugin = inventory.__new__(inventory)
    plugin.spa_paths = SimpleNamespace(spa_home=home, spa_env_dir=env)
    plugin.groups = {
        "all": {
            "splunk_auth_dir": "../auth",
            "splunk_secret_share": {"splunk": True, "splunkforwarder": False},
        }
    }
    resolved = plugin._ensure_splunk_auth_dir(str(env))
    assert resolved == str(env / "auth")
    assert plugin.groups["all"]["splunk_auth_dir"] == resolved
    assert (env / "auth").is_dir()
    assert not (home / "auth").exists()


def test_absolute_auth_dir_is_left_unchanged(tmp_path):
    env = tmp_path / "env"
    custom = tmp_path / "custom-auth"
    env.mkdir()
    custom.mkdir()
    inventory = _inventory_module()
    plugin = inventory.__new__(inventory)
    plugin.spa_paths = SimpleNamespace(spa_home=tmp_path / "home", spa_env_dir=env)
    plugin.groups = {
        "all": {
            "splunk_auth_dir": str(custom),
            "splunk_secret_share": {"splunk": True, "splunkforwarder": False},
        }
    }
    resolved = plugin._ensure_splunk_auth_dir(str(env))
    assert resolved == str(custom)
    assert plugin.groups["all"]["splunk_auth_dir"] == str(custom)


def test_populate_defaults_skips_a_file_whose_stem_is_not_a_root_key(tmp_path):
    defaults = tmp_path / "defaults"
    defaults.mkdir()
    (defaults / "aws.yml").write_text(
        "terraform:\n  aws:\n    region: eu-central-1\n",
        encoding="utf-8",
    )
    (defaults / "general.yml").write_text(
        "general:\n  linkpage_title: Lab\n",
        encoding="utf-8",
    )
    inventory = _inventory_module()
    plugin = inventory.__new__(inventory)
    plugin.spa_paths = SimpleNamespace(spa_home=tmp_path)
    plugin._populate_defaults()
    assert "aws" not in plugin.defaults
    assert plugin.defaults["general"]["linkpage_title"] == "Lab"
