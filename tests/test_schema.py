"""
Unit tests for Splunk Platform Automator configuration schema validation.

Tests the Pydantic schema models defined in ansible/plugins/inventory/schema.py.
"""

import pytest
import sys
import os

pytestmark = pytest.mark.local

# Add the inventory plugin directory to the path so we can import the schema
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'ansible', 'plugins', 'inventory'))

from schema import (
    SplunkConfig,
    SplunkHost,
    AllowedRole,
    CcmConfig,
    validate_config as _schema_validate,
    validate_config_file,
    ConfigValidationError,
    GeneralConfig,
    IdxClusterConfig,
    ShClusterConfig,
)


def validate_config(config):
    """Schema entry point for existing cases. Supplies the required admin password."""
    if not isinstance(config, dict):
        return _schema_validate(config)
    data = dict(config)
    defaults = data.get("splunk_defaults")
    defaults = dict(defaults) if isinstance(defaults, dict) else {}
    defaults.setdefault(
        "splunk_admin_password",
        "{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}",
    )
    data["splunk_defaults"] = defaults
    return _schema_validate(data)


def _library_config(*apps):
    """Valid config with ITSI installed, followed by the given app entries."""
    return {
        "plugin": "splunk-platform-automator",
        "os": {"packages": ["java-21-openjdk"]},
        "splunk_hosts": [
            {"name": "h1", "roles": ["search_head"]},
            {"name": "idx1", "roles": ["indexer"]},
            {"name": "lm", "roles": ["license_manager"]},
        ],
        "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
        "splunk_app_deployment": {
            "apps": [
                {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                *apps,
            ]
        },
    }


def _library_entry(**overrides):
    """Content Library 5391 entry as the operator writes it (splunkbase, app_id 5391)."""
    entry = {
        "name": "DA-ITSI-ContentLibrary",
        "source": "splunkbase",
        "app_id": 5391,
        "itsi_content_pack": True,
        "content_pack_apps": [
            {
                "name": "DA-ITSI-CP-nix",
                "content_pack_install": True,
                "content_pack_api": {"install_all": True, "enabled": False},
                "customizations": {
                    "run_playbook_after_restart": "ansible/apps_playbooks/DA-ITSI-CP-nix_configure.yml",
                    "force_run_playbook_after_restart": False,
                },
            }
        ],
    }
    entry.update(overrides)
    return entry


def _idxc_shc_hosts(*, deployment_server=True, universal_forwarder=True, standalone_search_head=False):
    """IDXC + SHC lab used by app-routing uniqueness tests (acme-lab shape)."""
    hosts = [
        {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
        {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
        {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
        {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
        {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
    ]
    if standalone_search_head:
        hosts.append({"name": "sh-standalone", "roles": ["search_head"]})
    if deployment_server:
        hosts.append({"name": "ds", "roles": ["deployment_server"]})
    if universal_forwarder:
        hosts.append({"name": "uf1", "roles": ["universal_forwarder"]})
    return hosts


def _idxc_shc_sections():
    return {
        "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
        "splunk_shclusters": [{"shc_name": "shc1", "shc_password": "secret"}],
    }


def _ta_nix(target_roles, **overrides):
    app = {
        "name": "Splunk_TA_nix",
        "source": "splunkbase",
        "app_id": 833,
        "version": "latest",
        "target_roles": list(target_roles),
    }
    app.update(overrides)
    return app


class TestContentLibrary5391Rules:
    """Content Library 5391 entries: identity by app_id or local folder name, and a closed key set."""

    def test_5391_with_local_source_is_rejected(self):
        """app_id 5391 identifies the Splunkbase library, so a local source with that app_id must raise."""
        entry = _library_entry(source="local", path="content_packs.spl")
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "app_id 5391" in str(exc_info.value)

    def test_5391_without_itsi_content_pack_flag_is_rejected(self):
        """app_id 5391 must set itsi_content_pack: true; without it the entry is not a content pack."""
        entry = _library_entry()
        del entry["itsi_content_pack"]
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "itsi_content_pack" in str(exc_info.value)

    def test_library_entry_rejects_unknown_top_level_key(self):
        """The Content Library entry takes only its documented keys; anything else must raise."""
        entry = _library_entry(foo_bar=True)
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "foo_bar" in str(exc_info.value)

    def test_library_accepts_update_mode(self):
        """update_mode is honored by the apps_itsi_content_pack role, so the library entry must accept it."""
        entry = _library_entry(update_mode="clean")
        result = validate_config(_library_config(entry))
        assert result.splunk_app_deployment.apps[1]["update_mode"] == "clean"

    def test_install_all_apps_must_be_bool(self):
        """install_all_apps is a bool; the string "true" must not be treated as install-all alongside named packs."""
        entry = _library_entry(install_all_apps="true")
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "install_all_apps" in str(exc_info.value)

    def test_install_all_with_empty_pack_list_is_rejected(self):
        """install_all_apps: true with content_pack_apps present (even empty) breaks the either/or rule."""
        entry = _library_entry(install_all_apps=True, content_pack_apps=[])
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "install_all_apps" in msg
        assert "content_pack_apps" in msg

    def test_content_pack_install_null_is_rejected(self):
        """A null content_pack_install is not omitted: the role would read it as false and skip the pack."""
        entry = _library_entry()
        entry["content_pack_apps"][0]["content_pack_install"] = None
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "content_pack_install" in str(exc_info.value)

    def test_force_flag_null_is_rejected(self):
        """force_run_playbook_after_restart must be a bool when present, including null."""
        entry = _library_entry()
        entry["content_pack_apps"][0]["customizations"]["force_run_playbook_after_restart"] = None
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "force_run_playbook_after_restart" in str(exc_info.value)

    @pytest.mark.parametrize(
        "entry",
        [
            {"name": "DA-ITSI-ContentLibrary", "source": "splunkbase", "app_id": 1234, "target_roles": ["search_head"]},
            {"name": "DA-ITSI-ContentLibrary", "source": "local", "path": "content_packs.spl", "target_roles": ["search_head"]},
        ],
        ids=("splunkbase", "local"),
    )
    def test_folder_name_is_rejected_without_itsi_flag(self, entry):
        """The reserved folder name cannot be used without itsi_content_pack."""
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "DA-ITSI-ContentLibrary" in msg
        if entry.get("source") == "splunkbase":
            assert "5391" in msg

    def test_local_library_rejects_app_id(self):
        """app_id is for Splunkbase; a local library entry must not set it."""
        entry = _library_entry(source="local", path="content_packs.spl", app_id=1234)
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "app_id" in str(exc_info.value)

    def test_local_library_path_must_be_non_empty_string(self):
        """path, when set on a local library, is a non-empty string naming the archive."""
        entry = _library_entry(source="local", path="")
        del entry["app_id"]
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "path" in str(exc_info.value)

    def test_pack_name_with_trailing_space_counts_as_duplicate(self):
        """Pack names are compared without surrounding whitespace."""
        entry = _library_entry()
        entry["content_pack_apps"].append({"name": "DA-ITSI-CP-nix "})
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "duplicate" in str(exc_info.value).lower()

    def test_pack_repeating_library_name_with_trailing_space_is_rejected(self):
        """A pack that repeats the library name is rejected even with surrounding whitespace."""
        entry = _library_entry()
        entry["content_pack_apps"].append({"name": "DA-ITSI-ContentLibrary "})
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "repeats" in str(exc_info.value)

    def test_pack_item_that_is_not_an_object_is_rejected(self):
        """Guard: a content_pack_apps item given as a string is reported by the generic content-pack checks."""
        entry = _library_entry()
        entry["content_pack_apps"] = ["DA-ITSI-CP-nix"]
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "object" in str(exc_info.value)

    def test_library_source_defaults_to_splunkbase(self):
        """Guard: an entry without source is Splunkbase, so app_id 5391 still identifies the library."""
        entry = _library_entry()
        del entry["source"]
        result = validate_config(_library_config(entry))
        assert result.splunk_app_deployment.apps[1]["app_id"] == 5391

    def test_install_all_apps_is_a_known_catalog_key(self):
        """install_all_apps must be a catalog key so spa config explain and set can resolve it."""
        from spa.catalog import app_entry_field_detail

        detail = app_entry_field_detail("install_all_apps")
        assert detail is not None
        assert detail["type"] == "boolean"

    def test_force_flags_are_omit_safe_false(self):
        """Force flags publish omit-safe false so spa config set/merge drop an explicit false."""
        from spa.catalog import app_entry_field_detail

        for path in (
            "customizations.force_local_configs",
            "customizations.force_run_playbook",
            "customizations.force_run_playbook_after_restart",
            "content_pack_apps[].customizations.force_run_playbook_after_restart",
        ):
            detail = app_entry_field_detail(path)
            assert detail is not None, path
            assert detail["type"] == "boolean", path
            assert detail["default"] is False, path

    def test_library_rejects_both_install_policies(self):
        """content_pack_apps and install_all_apps: true are mutually exclusive."""
        entry = _library_entry(install_all_apps=True)
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "install_all_apps" in msg
        assert "content_pack_apps" in msg

    def test_library_pack_item_rejects_unknown_key(self):
        """Each content_pack_apps item takes only name, content_pack_install, content_pack_api, customizations."""
        entry = _library_entry()
        entry["content_pack_apps"][0]["extra"] = True
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "extra" in str(exc_info.value)

    def test_library_does_not_list_itself_as_a_pack(self):
        """The library folder is the top-level name; listing it inside content_pack_apps must raise."""
        entry = _library_entry()
        entry["content_pack_apps"].append({"name": "DA-ITSI-ContentLibrary"})
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "DA-ITSI-ContentLibrary" in msg
        assert "library" in msg.lower()

    def test_library_rejects_duplicate_pack_names(self):
        """Each pack appears once in content_pack_apps."""
        entry = _library_entry()
        entry["content_pack_apps"].append({"name": "DA-ITSI-CP-nix"})
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "duplicate" in str(exc_info.value).lower()

    def test_library_pack_api_rejects_unknown_key_when_install_flag_omitted(self):
        """content_pack_install defaults to true, so content_pack_api keys are checked even when the flag is omitted."""
        entry = _library_entry()
        entry["content_pack_apps"] = [
            {"name": "DA-ITSI-CP-nix", "content_pack_api": {"install_all_apps": True}},
        ]
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "content_pack_api" in msg
        assert "install_all_apps" in msg

    def test_library_pack_api_value_types_are_checked(self):
        """content_pack_api values are typed: enabled is a bool, so the string "yes" must raise."""
        entry = _library_entry()
        entry["content_pack_apps"] = [
            {"name": "DA-ITSI-CP-nix", "content_pack_api": {"enabled": "yes"}},
        ]
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "enabled" in msg
        assert "bool" in msg.lower()

    def test_library_customizations_reject_unknown_key(self):
        """A typo such as force_run_playbook_after_restrt must raise, not be silently ignored."""
        entry = _library_entry()
        entry["content_pack_apps"][0]["customizations"] = {
            "run_playbook_after_restart": "ansible/apps_playbooks/DA-ITSI-CP-nix_configure.yml",
            "force_run_playbook_after_restrt": False,
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "force_run_playbook_after_restrt" in str(exc_info.value)

    def test_library_force_flag_must_be_bool(self):
        """force_run_playbook_after_restart is a bool; the string "no" is truthy and must raise."""
        entry = _library_entry()
        entry["content_pack_apps"][0]["customizations"]["force_run_playbook_after_restart"] = "no"
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "force_run_playbook_after_restart" in msg
        assert "bool" in msg.lower()

    def test_library_content_pack_install_must_be_bool(self):
        """content_pack_install is a bool; a string such as "no" would be truthy and must raise."""
        entry = _library_entry()
        entry["content_pack_apps"][0]["content_pack_install"] = "no"
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        msg = str(exc_info.value)
        assert "content_pack_install" in msg
        assert "bool" in msg.lower()

    def test_configure_playbook_accepts_enabled_false(self):
        """Schema does not require content_pack_api.enabled: true for a configure playbook."""
        omitted = _library_entry()
        del omitted["content_pack_apps"][0]["content_pack_api"]
        result = validate_config(_library_config(omitted))
        pack = result.splunk_app_deployment.apps[1]["content_pack_apps"][0]
        assert "content_pack_api" not in pack or pack.get("content_pack_api") is None

        disabled = _library_entry()
        disabled["content_pack_apps"][0]["content_pack_api"] = {
            "install_all": True,
            "enabled": False,
        }
        result = validate_config(_library_config(disabled))
        pack = result.splunk_app_deployment.apps[1]["content_pack_apps"][0]
        assert pack["content_pack_api"]["enabled"] is False

    def test_operator_library_example_is_accepted(self):
        """Guard: the library entry exactly as the operator writes it stays valid (passes before and after the change)."""
        entry = _library_entry(
            version="2.5.0",
            content_pack_apps=[
                {
                    "name": "DA-ITSI-CP-monitoring-alerting",
                    "content_pack_install": True,
                    "content_pack_api": {
                        "install_all": True,
                        "enabled": False,
                        "saved_search_action": "disable",
                        "backfill": False,
                        "resolution": "overwrite",
                        "prefix": "",
                    },
                    "customizations": {
                        "run_playbook_after_restart": "ansible/apps_playbooks/DA-ITSI-CP-monitoring-alerting_configure.yml",
                        "force_run_playbook_after_restart": False,
                    },
                },
                {
                    "name": "DA-ITSI-CP-nix",
                    "content_pack_install": True,
                    "content_pack_api": {"install_all": True, "enabled": False},
                    "customizations": {
                        "run_playbook_after_restart": "ansible/apps_playbooks/DA-ITSI-CP-nix_configure.yml",
                        "force_run_playbook_after_restart": False,
                    },
                },
            ],
        )
        result = validate_config(_library_config(entry))
        assert result.splunk_app_deployment.apps[1]["app_id"] == 5391

    def test_local_library_without_path_uses_default_location(self):
        """Guard: path is optional for a local library; without it the default repo location applies."""
        entry = _library_entry(source="local")
        del entry["app_id"]
        result = validate_config(_library_config(entry))
        assert result.splunk_app_deployment.apps[1]["source"] == "local"

    def test_splunkbase_library_rejects_path(self):
        """path points at a local archive; a Splunkbase library downloads from Splunkbase and must not set it."""
        entry = _library_entry(path="content_packs.spl")
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "path" in str(exc_info.value)

    def test_library_folder_name_on_another_splunkbase_app_is_rejected(self):
        """DA-ITSI-ContentLibrary is reserved for Content Library 5391 (Splunkbase) or a local library archive."""
        entry = _library_entry(app_id=1234)
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(_library_config(entry))
        assert "DA-ITSI-ContentLibrary" in str(exc_info.value)
        assert "5391" in str(exc_info.value)


class TestValidConfigurations:
    """Test valid configuration scenarios."""

    def test_minimal_valid_config(self):
        """Test minimal valid configuration with just required fields."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": ["indexer"]}
            ]
        }
        result = validate_config(config)
        assert result.plugin == "splunk-platform-automator"
        assert len(result.splunk_hosts) == 1
        assert result.splunk_hosts[0].name == "idx1"

    def test_admin_password_is_required(self):
        """splunk_defaults.splunk_admin_password must be present and non-empty."""
        from schema import validate_config as schema_validate

        missing = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
        }
        with pytest.raises(ConfigValidationError, match="splunk_admin_password"):
            schema_validate(missing)
        blank = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_admin_password": "   "},
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
        }
        with pytest.raises(ConfigValidationError, match="splunk_admin_password"):
            schema_validate(blank)
        present = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {
                "splunk_admin_password": "{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}",
            },
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
        }
        result = schema_validate(present)
        assert "lookup('env', 'SPLUNK_ADMIN_PASSWORD')" in result.splunk_defaults.splunk_admin_password
        literal = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_admin_password": "kept-literal"},
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
        }
        result = schema_validate(literal)
        assert result.splunk_defaults.splunk_admin_password == "kept-literal"

    def test_host_with_list(self):
        """Test host definition using list syntax."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"list": ["idx1", "idx2", "idx3"], "roles": ["indexer"]}
            ]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].list == ["idx1", "idx2", "idx3"]

    def test_host_with_iter(self):
        """Test host definition using iter syntax."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "iter": {"prefix": "idx", "numbers": "1..5"},
                    "roles": ["indexer"]
                }
            ]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].iter.prefix == "idx"
        assert result.splunk_hosts[0].iter.numbers == "1..5"

    def test_iter_numbers_equal_range_on_indexer_valid(self):
        """A one-host site uses 3..3; that inclusive equal range must validate."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"iter": {"prefix": "idx", "numbers": "3..3"}, "roles": ["indexer"]}
            ],
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].iter.numbers == "3..3"

    def test_iter_numbers_ascending_range_valid(self):
        """Ascending ranges such as 1..2 stay valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"iter": {"prefix": "idx", "numbers": "1..2"}, "roles": ["indexer"]}
            ],
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].iter.numbers == "1..2"

    def test_host_name_allows_hyphen_and_fqdn(self):
        hyphen = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [{"name": "uf-ubuntu", "roles": ["universal_forwarder"]}],
            }
        )
        assert hyphen.splunk_hosts[0].name == "uf-ubuntu"
        fqdn = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [
                    {"name": "sh1.lab.example.com", "roles": ["search_head"]}
                ],
            }
        )
        assert fqdn.splunk_hosts[0].name == "sh1.lab.example.com"
        listed = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [
                    {
                        "list": ["uf-rhel", "hf1.lab.example.com"],
                        "roles": ["universal_forwarder"],
                    }
                ],
            }
        )
        assert listed.splunk_hosts[0].list == ["uf-rhel", "hf1.lab.example.com"]
        iterated = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [
                    {
                        "iter": {"prefix": "uf-", "numbers": "1..2"},
                        "roles": ["universal_forwarder"],
                    }
                ],
            }
        )
        assert iterated.splunk_hosts[0].iter.prefix == "uf-"

    @pytest.mark.parametrize(
        "host",
        [
            {"name": "uf_ubuntu", "roles": ["universal_forwarder"]},
            {"list": ["idx1", "uf_rhel"], "roles": ["universal_forwarder"]},
            {"iter": {"prefix": "uf_", "numbers": "1..2"}, "roles": ["universal_forwarder"]},
        ],
        ids=("name", "list", "iter"),
    )
    def test_host_identifier_rejects_underscore(self, host):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [host],
        }
        with pytest.raises(ConfigValidationError, match="not a valid Linux hostname"):
            validate_config(config)

    def test_all_roles_valid(self):
        """Test that all allowed roles are accepted."""
        all_roles = [
            "cluster_manager", "deployer", "deployment_server",
            "heavy_forwarder", "indexer", "license_manager",
            "monitoring_console", "search_head", "universal_forwarder",
            "universal_forwarder_windows", "ldap_server",
        ]
        hosts = []
        for i, role in enumerate(all_roles):
            # Use iter for search_head to create 3 hosts (SHC minimum when deployer exists)
            if role == "search_head":
                host = {"iter": {"numbers": "1..3"}, "roles": [role], "shcluster": "shc1"}
            # Use iter for indexer to create 2 hosts (IDXC minimum when cluster_manager exists)
            elif role == "indexer":
                host = {"iter": {"numbers": "1..2"}, "roles": [role], "idxcluster": "idxc1"}
            else:
                host = {"name": "host-%s" % i, "roles": [role]}
            # cluster_manager requires idxcluster
            if role == "cluster_manager":
                host["idxcluster"] = "idxc1"
            # deployer requires shcluster
            if role == "deployer":
                host["shcluster"] = "shc1"
            hosts.append(host)
        
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_license_file": "Splunk.License"},
            "splunk_hosts": hosts,
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        }
        result = validate_config(config)
        assert len(result.splunk_hosts) == len(all_roles)

    def test_site_with_indexer(self):
        """Test that site is allowed with indexer role."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": ["indexer"], "site": "site1"}
            ]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].site == "site1"

    def test_site_with_search_head(self):
        """Test that site is allowed with search_head role."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"], "site": "site1"}
            ]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].site == "site1"

    def test_site_with_cluster_manager(self):
        """Test that site is allowed with cluster_manager role."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "cm1",
                    "roles": ["cluster_manager"],
                    "site": "site0",
                    "idxcluster": "idxc1"
                },
                {"iter": {"numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"}
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].site == "site0"

    def test_cluster_manager_with_idxcluster(self):
        """Test that cluster_manager with idxcluster is valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "cm",
                    "roles": ["cluster_manager"],
                    "idxcluster": "idxc1"
                },
                {"iter": {"numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"}
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].idxcluster == "idxc1"

    def test_full_config_with_all_sections(self):
        """Test configuration with all optional sections."""
        config = {
            "plugin": "splunk-platform-automator",
            "general": {"url_locale": "en-GB"},
            "os": {"set_hostname": True, "packages": ["vim", "wget"]},
            "terraform": {
                "aws": {
                    "region": "eu-central-1",
                    "instance_type": "t3.large"
                }
            },
            "splunk_defaults": {
                "splunk_version": "9.1.0",
                "splunk_admin_password": "changeme"
            },
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_password": "secret"}
            ],
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_password": "secret"}
            ],
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ]
        }
        result = validate_config(config)
        assert result.general.url_locale == "en-GB"
        assert result.splunk_defaults.splunk_version == "9.1.0"

    def test_indexer_volume_without_properties(self):
        """A volume with no properties gets the default path at deploy time (SmartStore examples)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {
                "splunk_indexer_volumes": {
                    "hot": None,
                    "s2volume": {
                        "path": "s3://bucket/subfolder",
                        "storageType": "remote",
                    },
                }
            },
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}]
        }
        result = validate_config(config)
        volumes = result.splunk_defaults.splunk_indexer_volumes
        assert volumes["hot"] is None
        assert volumes["s2volume"].path == "s3://bucket/subfolder"

    def test_url_locale_with_underscore(self):
        """Test url_locale accepts underscore separator."""
        config = {
            "plugin": "splunk-platform-automator",
            "general": {"url_locale": "en_US"},
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}]
        }
        result = validate_config(config)
        assert result.general.url_locale == "en_US"


class TestInvalidConfigurations:
    """Test invalid configuration scenarios that should raise errors."""

    def test_missing_plugin(self):
        """Test that missing plugin field raises error."""
        config = {
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "plugin" in str(exc_info.value).lower()

    def test_wrong_plugin_name(self):
        """Test that wrong plugin name raises error."""
        config = {
            "plugin": "wrong-plugin",
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "plugin" in str(exc_info.value).lower()

    def test_missing_splunk_hosts(self):
        """Test that missing splunk_hosts raises error."""
        config = {
            "plugin": "splunk-platform-automator"
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "splunk_hosts" in str(exc_info.value).lower()

    def test_empty_splunk_hosts(self):
        """Test that empty splunk_hosts list raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": []
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "splunk_hosts" in str(exc_info.value).lower()

    def test_invalid_role(self):
        """Test that invalid role name raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": ["invalid_role"]}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "roles" in str(exc_info.value).lower() or "invalid_role" in str(exc_info.value).lower()

    def test_missing_roles(self):
        """A host may omit roles; missing roles coerce to [] on every provider."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1"}  # Missing roles
            ]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].roles == []

    def test_empty_roles(self):
        """An empty roles list coerces to [] and validates."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": []}
            ]
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].roles == []

    def test_helper_only_ldap_server_host_validates(self):
        """A host with only ldap_server is valid; that role is not Splunk software."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ldap1", "roles": ["ldap_server"]}
            ]
        }
        result = validate_config(config)
        assert [role.value for role in result.splunk_hosts[0].roles] == ["ldap_server"]

    def test_host_with_no_identifier(self):
        """Test that host without name/list/iter raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"roles": ["indexer"]}  # Missing name, list, or iter
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "name" in str(exc_info.value).lower() or "list" in str(exc_info.value).lower() or "iter" in str(exc_info.value).lower()

    def test_host_with_multiple_identifiers(self):
        """Test that host with both name and list raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "list": ["idx2", "idx3"], "roles": ["indexer"]}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "name" in str(exc_info.value).lower() or "list" in str(exc_info.value).lower() or "multiple" in str(exc_info.value).lower()

    def test_site_on_disallowed_role(self):
        """Test that site on deployer role raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds1", "roles": ["deployer"], "shcluster": "shc1", "site": "site1"}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "site" in str(exc_info.value).lower()

    def test_site_on_universal_forwarder(self):
        """Test that site on universal_forwarder role raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "uf1", "roles": ["universal_forwarder"], "site": "site1"}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "site" in str(exc_info.value).lower()

    def test_cluster_manager_without_idxcluster(self):
        """Test that cluster_manager without idxcluster raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"]}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "idxcluster" in str(exc_info.value).lower()

    def test_deployer_without_shcluster(self):
        """Test that deployer without shcluster raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"]}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "shcluster" in str(exc_info.value).lower()

    def test_invalid_url_locale_format(self):
        """Test that invalid url_locale format raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "general": {"url_locale": "english"},
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "url_locale" in str(exc_info.value).lower() or "pattern" in str(exc_info.value).lower()

    def test_invalid_key_in_general(self):
        """Test that unknown key in general section raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "general": {"unknown_key": "value"},
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "unknown_key" in str(exc_info.value).lower() or "extra" in str(exc_info.value).lower()

    def test_invalid_iter_numbers_format(self):
        """Test that invalid iter numbers format raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "iter": {"prefix": "idx", "numbers": "1-5"},  # Should be 1..5
                    "roles": ["indexer"]
                }
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "numbers" in str(exc_info.value).lower() or "pattern" in str(exc_info.value).lower()

    def test_iter_numbers_start_greater_than_end_on_indexer_raises(self):
        """Inverted indexer iter.numbers 5..2 must name the field and both numbers."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"iter": {"prefix": "idx", "numbers": "5..2"}, "roles": ["indexer"]}
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        lower = msg.lower()
        assert "numbers" in lower
        assert "5" in msg and "2" in msg

    def test_iter_numbers_start_greater_than_end_on_search_head_raises(self):
        """The same start<=end rule applies to SHC iter rows (10..3)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {
                    "iter": {"prefix": "sh", "numbers": "10..3"},
                    "roles": ["search_head"],
                    "shcluster": "shc1",
                },
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_password": "secret"}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        lower = msg.lower()
        assert "numbers" in lower
        assert "10" in msg and "3" in msg

    def test_negative_memory(self):
        """Test that negative memory value raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "virtualbox": {"memory": -512},
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "memory" in str(exc_info.value).lower()


def _vbox_config(**vbox):
    return {
        "plugin": "splunk-platform-automator",
        "virtualbox": vbox,
        "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
    }


class TestVirtualBoxDiskSize:
    """virtualbox.root_disk_size and additional_disks. Omit keeps the box disk."""

    def test_root_disk_size_rejects_below_8(self):
        with pytest.raises(ConfigValidationError, match="root_disk_size"):
            validate_config(_vbox_config(root_disk_size=7))

    def test_root_disk_size_accepts_omit_and_50(self):
        omitted = validate_config(_vbox_config(memory=512))
        assert omitted.virtualbox.root_disk_size is None
        set_50 = validate_config(_vbox_config(root_disk_size=50))
        assert set_50.virtualbox.root_disk_size == 50

    def test_per_host_root_disk_size_accepts_100(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "idx1",
                    "roles": ["indexer"],
                    "virtualbox": {"root_disk_size": 100},
                }
            ],
        }
        result = validate_config(config)
        assert result.splunk_hosts[0].virtualbox.root_disk_size == 100
        too_small = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "idx1",
                    "roles": ["indexer"],
                    "virtualbox": {"root_disk_size": 7},
                }
            ],
        }
        with pytest.raises(ConfigValidationError, match="root_disk_size"):
            validate_config(too_small)

    def test_additional_disks_item_rejects_missing_size_or_below_8(self):
        with pytest.raises(ConfigValidationError, match="size"):
            validate_config(_vbox_config(additional_disks=[{"mount": "/splunkdata/hot"}]))
        with pytest.raises(ConfigValidationError, match="size"):
            validate_config(
                _vbox_config(additional_disks=[{"size": 7, "mount": "/splunkdata/hot"}])
            )

    def test_additional_disks_rejects_size_only_without_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(_vbox_config(additional_disks=[{"size": 100}]))

    def test_additional_disks_rejects_a_fourth_disk(self):
        with pytest.raises(ConfigValidationError, match="additional_disks"):
            validate_config(
                _vbox_config(
                    additional_disks=[
                        {"size": 8, "mount": "/splunkdata/a"},
                        {"size": 8, "mount": "/splunkdata/b"},
                        {"size": 8, "mount": "/splunkdata/c"},
                        {"size": 8, "mount": "/splunkdata/d"},
                    ]
                )
            )

    def test_additional_disks_accepts_size_and_mount_omitting_filesystem(self):
        result = validate_config(
            _vbox_config(
                additional_disks=[
                    {"size": 100, "mount": "/splunkdata/hot"},
                    {"size": 50, "mount": "/splunkdata/cold"},
                ]
            )
        )
        disks = result.virtualbox.additional_disks
        assert [disk.size for disk in disks] == [100, 50]
        assert [disk.mount for disk in disks] == ["/splunkdata/hot", "/splunkdata/cold"]
        assert disks[0].filesystem is None
        assert disks[1].filesystem is None

    def test_additional_disks_item_rejects_unknown_key(self):
        with pytest.raises(ConfigValidationError, match="mountpoint"):
            validate_config(
                _vbox_config(
                    additional_disks=[
                        {
                            "size": 100,
                            "mount": "/splunkdata/hot",
                            "mountpoint": "/splunkdata/hot",
                        }
                    ]
                )
            )

    def test_additional_disks_rejects_relative_or_root_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _vbox_config(
                    additional_disks=[{"size": 100, "mount": "splunkdata/hot"}]
                )
            )
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _vbox_config(additional_disks=[{"size": 100, "mount": "/"}])
            )

    def test_additional_disks_rejects_duplicate_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _vbox_config(
                    additional_disks=[
                        {"size": 100, "mount": "/splunkdata/hot"},
                        {"size": 50, "mount": "/splunkdata/hot"},
                    ]
                )
            )

    def test_additional_disks_accepts_ext4_filesystem(self):
        result = validate_config(
            _vbox_config(
                additional_disks=[
                    {
                        "size": 8,
                        "mount": "/splunkdata/cold",
                        "filesystem": "ext4",
                    }
                ]
            )
        )
        assert result.virtualbox.additional_disks[0].filesystem == "ext4"


def _ccm_config(**ccm):
    return {
        "plugin": "splunk-platform-automator",
        "ccm": ccm,
        "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
    }


class TestCcmConfig:
    """Corporate Cloud Manager root block. Not a per-host override in v1."""

    def test_disk_storage_rejects_values_outside_the_closed_set(self):
        with pytest.raises(ConfigValidationError, match="disk_storage"):
            validate_config(_ccm_config(disk_storage=75))

    def test_ttl_days_rejects_over_30(self):
        with pytest.raises(ConfigValidationError, match="ttl_days"):
            validate_config(_ccm_config(ttl_days=31))

    def test_ebs_size_rejects_values_outside_50_100_300(self):
        with pytest.raises(ConfigValidationError, match="ebs_size"):
            validate_config(_ccm_config(ebs_storage={"ebs_count": 1, "ebs_size": 200}))

    def test_ebs_count_rejects_over_3(self):
        with pytest.raises(ConfigValidationError, match="ebs_count"):
            validate_config(_ccm_config(ebs_storage={"ebs_count": 4, "ebs_size": 50}))

    def test_example_shaped_block_validates(self):
        result = validate_config(
            _ccm_config(
                instance_type="t3a.medium",
                disk_storage=50,
                operating_system="rhel_9",
                key_name="CCM-Key",
                ssh_private_key_file="~/.ssh/CCM-Key.pem",
                ssh_username="ec2-user",
                timezone="UTC",
                ttl_days=7,
                operation_hours="manual",
                business_purpose="DeveloperInstance",
            )
        )
        assert result.ccm.disk_storage == 50
        assert result.ccm.ttl_days == 7
        assert "ccm" not in SplunkHost.model_fields

    def test_ssh_username_is_splunker_for_every_os_flavor(self):
        text = CcmConfig.model_fields["ssh_username"].description
        assert "Every CCM OS flavor uses splunker" in text
        assert "not the AWS AMI user" in text

    def test_instance_type_is_one_type_for_every_host(self):
        text = CcmConfig.model_fields["instance_type"].description
        assert "every host" in text.lower()
        assert "no per-host instance type" in text.lower()


_CCM_EXTRA_VOLUMES = [
    {"mount": "/splunkdata/hot"},
    {"mount": "/splunkdata/cold", "filesystem": "ext4"},
]


class TestCcmEbsStorageVolumes:
    """ccm.ebs_storage.volumes: guest mount/filesystem in ebs_count order."""

    def test_volumes_accepts_count_order_list(self):
        result = validate_config(
            _ccm_config(
                ebs_storage={
                    "ebs_count": 2,
                    "ebs_size": 100,
                    "volumes": _CCM_EXTRA_VOLUMES,
                }
            )
        )
        vols = result.ccm.ebs_storage.volumes
        assert len(vols) == 2
        assert vols[0].mount == "/splunkdata/hot"
        assert vols[0].filesystem is None
        assert vols[1].mount == "/splunkdata/cold"
        assert vols[1].filesystem == "ext4"

    def test_omitting_volumes_still_valid(self):
        result = validate_config(
            _ccm_config(ebs_storage={"ebs_count": 2, "ebs_size": 50})
        )
        assert result.ccm.ebs_storage.volumes is None

    def test_volumes_length_must_equal_ebs_count(self):
        with pytest.raises(ConfigValidationError, match="volumes"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 2,
                        "ebs_size": 50,
                        "volumes": [{"mount": "/splunkdata/hot"}],
                    }
                )
            )
        with pytest.raises(ConfigValidationError, match="volumes"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 1,
                        "ebs_size": 50,
                        "volumes": list(_CCM_EXTRA_VOLUMES),
                    }
                )
            )
        with pytest.raises(ConfigValidationError, match="volumes"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_size": 50,
                        "volumes": [{"mount": "/splunkdata/hot"}],
                    }
                )
            )

    def test_volumes_item_rejects_missing_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 1,
                        "ebs_size": 50,
                        "volumes": [{"filesystem": "xfs"}],
                    }
                )
            )

    def test_volumes_rejects_duplicate_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 2,
                        "ebs_size": 50,
                        "volumes": [
                            {"mount": "/splunkdata/hot"},
                            {"mount": "/splunkdata/hot"},
                        ],
                    }
                )
            )

    def test_volumes_rejects_filesystem_outside_xfs_ext4(self):
        with pytest.raises(ConfigValidationError, match="filesystem"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 1,
                        "ebs_size": 50,
                        "volumes": [
                            {"mount": "/splunkdata/hot", "filesystem": "btrfs"}
                        ],
                    }
                )
            )

    def test_volumes_item_rejects_unknown_key(self):
        with pytest.raises(ConfigValidationError, match="device_name"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 1,
                        "ebs_size": 50,
                        "volumes": [
                            {"mount": "/splunkdata/hot", "device_name": "/dev/xvdb"}
                        ],
                    }
                )
            )

    def test_volumes_rejects_relative_or_root_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 1,
                        "ebs_size": 50,
                        "volumes": [{"mount": "splunkdata/hot"}],
                    }
                )
            )
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 1,
                        "ebs_size": 50,
                        "volumes": [{"mount": "/"}],
                    }
                )
            )

    def test_volumes_rejects_a_fourth_item(self):
        with pytest.raises(ConfigValidationError, match="volumes"):
            validate_config(
                _ccm_config(
                    ebs_storage={
                        "ebs_count": 3,
                        "ebs_size": 50,
                        "volumes": [
                            {"mount": "/splunkdata/a"},
                            {"mount": "/splunkdata/b"},
                            {"mount": "/splunkdata/c"},
                            {"mount": "/splunkdata/d"},
                        ],
                    }
                )
            )


class TestClusterConfigurations:
    """Test indexer and search head cluster configurations."""

    def test_valid_idxcluster_config(self):
        """Test valid indexer cluster configuration."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_idxclusters": [
                {
                    "idxc_name": "idxc1",
                    "idxc_password": "secret",
                    "idxc_replication_port": 9887
                }
            ],
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"}
            ]
        }
        result = validate_config(config)
        assert len(result.splunk_idxclusters) == 1
        assert result.splunk_idxclusters[0].idxc_name == "idxc1"

    def test_valid_shcluster_config(self):
        """Test valid search head cluster configuration."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_shclusters": [
                {
                    "shc_name": "shc1",
                    "shc_password": "secret",
                    "shc_replication_port": 9887
                }
            ],
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"}
            ]
        }
        result = validate_config(config)
        assert len(result.splunk_shclusters) == 1
        assert result.splunk_shclusters[0].shc_name == "shc1"

    def test_shc_iter_one_host_site_range_valid(self):
        """SHC members may use a length-1 inclusive range (3..3) alongside 1..2."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_password": "secret", "shc_replication_port": 9887}
            ],
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {
                    "iter": {"prefix": "sh", "numbers": "1..2"},
                    "roles": ["search_head"],
                    "shcluster": "shc1",
                },
                {
                    "iter": {"prefix": "sh", "numbers": "3..3"},
                    "roles": ["search_head"],
                    "shcluster": "shc1",
                },
            ],
        }
        result = validate_config(config)
        numbers = [h.iter.numbers for h in result.splunk_hosts if h.iter]
        assert numbers == ["1..2", "3..3"]

    def test_invalid_replication_port(self):
        """Test that invalid port number raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_replication_port": 70000}  # > 65535
            ],
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"}
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "port" in str(exc_info.value).lower() or "65535" in str(exc_info.value)

    def test_cluster_manager_requires_idxcluster_on_indexers(self):
        """Test that at least 2 indexers must have idxcluster when cluster_manager exists."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                # Only 1 IDXC member - not enough
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "2" in str(exc_info.value) and "idxcluster" in str(exc_info.value).lower()

    def test_idxc_members_require_cluster_manager_raises(self):
        """Indexers with idxcluster set require a cluster_manager role."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "cluster_manager" in msg and "idxcluster" in msg

    def test_host_idxcluster_requires_persisted_cluster_section(self):
        """Final validation rejects a cluster identity not persisted by the editor."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"}
            ]
            # No splunk_idxclusters
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "splunk_idxclusters" in str(exc_info.value).lower()

    def test_host_idxcluster_name_must_match_splunk_idxclusters_raises(self):
        """Host idxcluster value must appear in splunk_idxclusters."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc_other"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc_other"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc_other"}
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "splunk_idxclusters" in msg and "idxc_other" in str(exc_info.value)

    def test_deployer_requires_minimum_search_heads(self):
        """Test that deployer with fewer than 3 search heads raises error."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"name": "sh1", "roles": ["search_head"], "shcluster": "shc1"},
            ],
            "splunk_shclusters": [{"shc_name": "shc1"}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "3" in str(exc_info.value) and "search head" in str(exc_info.value).lower()

    def test_deployer_requires_shcluster_on_search_heads(self):
        """Test that at least 3 search heads must have shcluster when deployer exists."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"name": "sh1", "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "sh2", "roles": ["search_head"], "shcluster": "shc1"},
                # Only 2 SHC members - not enough
            ]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        # Either validator may trigger - both require at least 3
        assert "3" in str(exc_info.value)

    def test_shc_members_require_deployer_raises(self):
        """Search heads with shcluster set require a deployer role."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "sh2", "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "sh3", "roles": ["search_head"], "shcluster": "shc1"},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "deployer" in msg and "shcluster" in msg

    def test_host_shcluster_requires_persisted_cluster_section(self):
        """Final validation rejects a cluster identity not persisted by the editor."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"}
            ]
            # No splunk_shclusters - or name mismatch
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "splunk_shclusters" in str(exc_info.value).lower()

    def test_host_shcluster_name_must_match_splunk_shclusters_raises(self):
        """Host shcluster value must appear in splunk_shclusters."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc_other"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc_other"}
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}]
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "splunk_shclusters" in msg and "shc_other" in str(exc_info.value)

    def test_deployer_shcluster_must_match_defined_shc_when_multiple_shcs_raises(self):
        """Deployer shcluster must be one of the shc_name values in splunk_shclusters; required when multiple SHCs exist."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc_wrong"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "4..6"}, "roles": ["search_head"], "shcluster": "shc2"},
            ],
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_password": "p1", "shc_replication_port": 9887},
                {"shc_name": "shc2", "shc_password": "p2", "shc_replication_port": 9888},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        # Either validator may fire: deployer-specific or generic shcluster-not-defined
        assert "shcluster" in msg.lower()
        assert "shc_wrong" in msg
        assert "shc1" in msg and "shc2" in msg

    def test_deployer_shcluster_matches_defined_shc_passes(self):
        """Deployer with shcluster set to a defined shc_name validates when multiple SHCs are defined."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds", "roles": ["deployment_server", "deployer"], "shcluster": "shc1"},
                {"name": "ds2", "roles": ["deployer"], "shcluster": "shc2"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "4..6"}, "roles": ["search_head"], "shcluster": "shc2"},
            ],
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_password": "p1", "shc_replication_port": 9887},
                {"shc_name": "shc2", "shc_password": "p2", "shc_replication_port": 9888},
            ],
        }
        result = validate_config(config)
        assert result.splunk_shclusters is not None
        assert len(result.splunk_shclusters) == 2
        deployer_hosts = [h for h in result.splunk_hosts if getattr(h, "roles") and "deployer" in [r.value for r in h.roles]]
        assert len(deployer_hosts) == 2
        shclusters = {h.shcluster for h in deployer_hosts}
        assert shclusters == {"shc1", "shc2"}

    def test_each_shc_requires_deployer_when_multiple_shcs_raises(self):
        """When multiple SHCs are defined, each must have a deployer; config with only one deployer fails."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds", "roles": ["deployment_server", "deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "4..6"}, "roles": ["search_head"], "shcluster": "shc2"},
            ],
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_password": "p1", "shc_replication_port": 9887},
                {"shc_name": "shc2", "shc_password": "p2", "shc_replication_port": 9888},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "shc2" in msg or "without a deployer" in msg.lower()
        assert "deployer" in msg.lower()

    def test_itsi_requires_search_head_indexer_license_manager_raises(self):
        """When ITSI is in app deployment, environment must have search_head, indexer, and license_manager."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                # no license_manager
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "itsi" in msg or "license_manager" in msg
        assert "license_manager" in msg or "missing" in msg

    def test_itsi_requires_search_head_indexer_license_manager_passes(self):
        """ITSI in app deployment with search_head, indexer, and license_manager present validates."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is not None
        assert len(result.splunk_app_deployment.apps) == 1
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "itsi"

    def test_itsi_single_indexer_layer_raises_when_multiple_idxc(self):
        """ITSI for install with two indexer clusters must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
                {"name": "cm1", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "cm2", "roles": ["cluster_manager"], "idxcluster": "idxc2"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx1b", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc2"},
                {"name": "idx2b", "roles": ["indexer"], "idxcluster": "idxc2"},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_password": "x", "idxc_replication_port": 9887},
                {"idxc_name": "idxc2", "idxc_password": "x", "idxc_replication_port": 9888},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "ITSI" in msg or "indexer" in msg
        assert "one indexer layer" in msg or "cannot cope" in msg or "2 indexer cluster" in msg

    def test_itsi_single_indexer_layer_raises_when_idxc_plus_standalone(self):
        """ITSI for install with one IDXC and one standalone indexer must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx-standalone", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_password": "x", "idxc_replication_port": 9887},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "ITSI" in msg or "indexer" in msg
        assert "1 indexer cluster" in msg or "1 standalone" in msg or "one indexer layer" in msg

    def test_itsi_single_indexer_layer_passes_one_idxc(self):
        """ITSI for install with exactly one indexer cluster and no standalone indexers passes."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "lm", "roles": ["license_manager"]},
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_password": "x", "idxc_replication_port": 9887},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is not None

    def test_itsi_single_indexer_layer_passes_one_standalone(self):
        """ITSI for install with no IDXC and exactly one standalone indexer passes."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is not None

    def test_itsi_single_indexer_layer_skipped_when_itsi_absent(self):
        """When ITSI has state absent, single-indexer-layer check is skipped (removal scenario)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx-standalone", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_password": "x", "idxc_replication_port": 9887},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "Splunk IT Service Intelligence",
                        "source": "splunkbase",
                        "app_id": 1841,
                        "premium_app": "itsi",
                        "state": "absent",
                    }
                ]
            },
        }
        # Should not raise (validator skips when ITSI is absent)
        result = validate_config(config)
        assert result.splunk_app_deployment is not None

    def test_license_manager_without_license_file_is_valid(self):
        """A license_manager host is valid without splunk_license_file (trial until files are added)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "lm", "roles": ["license_manager"]}
            ]
        }
        result = validate_config(config)
        assert any(
            AllowedRole.license_manager in host.roles for host in result.splunk_hosts
        )

    def test_license_file_requires_license_manager(self):
        """Test that splunk_license_file requires license_manager role."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_license_file": "Splunk_Enterprise.lic"},
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1"}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "license_manager" in str(exc_info.value)

    def test_license_file_and_license_manager_passes(self):
        """splunk_license_file with license_manager role validates."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_license_file": "Splunk_Enterprise.lic"},
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager", "license_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1"}],
        }
        result = validate_config(config)
        assert result.splunk_defaults.splunk_license_file == "Splunk_Enterprise.lic"


class TestMultiRoleHosts:
    """Test hosts with multiple roles."""

    def test_host_with_multiple_roles(self):
        """Test host with indexer and search_head roles."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "shidx", "roles": ["indexer", "search_head"]}
            ]
        }
        result = validate_config(config)
        assert AllowedRole.indexer in result.splunk_hosts[0].roles
        assert AllowedRole.search_head in result.splunk_hosts[0].roles

    def test_duplicate_role_on_one_host_is_rejected(self):
        """The same AllowedRole may appear at most once on one host."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "cm",
                    "roles": ["cluster_manager", "cluster_manager"],
                    "idxcluster": "idxc1",
                },
                {"iter": {"numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        message = str(exc_info.value)
        assert "splunk_hosts -> 0 -> roles" in message
        assert "cluster_manager" in message

    def test_duplicate_role_among_distinct_roles_is_rejected(self):
        """CM+DS+MC stays valid; repeating cluster_manager does not.

        A Python dict cannot carry YAML quote style, so mixed quoting
        of the same role name is this same duplicate after load.
        """
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "cm",
                    "roles": [
                        "cluster_manager",
                        "deployment_server",
                        "monitoring_console",
                        "cluster_manager",
                    ],
                    "idxcluster": "idxc1",
                },
                {"iter": {"numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        message = str(exc_info.value)
        assert "splunk_hosts -> 0 -> roles" in message
        assert "cluster_manager" in message

    def test_deployment_server_and_deployer(self):
        """Test deployment_server and deployer on same host."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds", "roles": ["deployment_server", "deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"}
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}]
        }
        result = validate_config(config)
        assert len(result.splunk_hosts[0].roles) == 2

    def test_second_deployer_for_the_same_shc_is_rejected(self):
        """One search-head cluster has one deployer. Two names concatenate in inventory."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["deployer"], "shcluster": "shc1"},
                {"name": "lm", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        message = str(exc_info.value)
        assert "shc1" in message
        assert "cm" in message and "lm" in message

    def test_deployers_for_different_shcs_are_allowed(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep1", "roles": ["deployer"], "shcluster": "shc1"},
                {"name": "dep2", "roles": ["deployer"], "shcluster": "shc2"},
                {"iter": {"prefix": "a", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"iter": {"prefix": "b", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc2"},
            ],
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_secret": "secret"},
                {"shc_name": "shc2", "shc_secret": "secret"},
            ],
        }
        result = validate_config(config)
        deployers = [host.name for host in result.splunk_hosts if AllowedRole.deployer in host.roles]
        assert deployers == ["dep1", "dep2"]

    def test_second_deployment_server_is_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["deployment_server"]},
                {"name": "lm", "roles": ["deployment_server"]},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        message = str(exc_info.value)
        assert "deployment_server" in message
        assert "cm" in message and "lm" in message

    def test_deployment_servers_in_different_environments_are_allowed(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_environments": [
                {"splunk_env_name": "splk1"},
                {"splunk_env_name": "splk2"},
            ],
            "splunk_hosts": [
                {"name": "ds1", "splunk_env": "splk1", "roles": ["deployment_server"]},
                {"name": "ds2", "splunk_env": "splk2", "roles": ["deployment_server"]},
            ],
        }
        result = validate_config(config)
        assert len(result.splunk_hosts) == 2

    def test_second_license_manager_is_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_hosts": [
                {"name": "cm", "roles": ["license_manager"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        message = str(exc_info.value)
        assert "license_manager" in message
        assert "cm" in message and "lm" in message

    def test_generated_range_counts_as_multiple_license_managers(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_hosts": [
                {"iter": {"prefix": "lm", "numbers": "1..2"}, "roles": ["license_manager"]},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "license_manager" in str(exc_info.value)

    def test_second_monitoring_console_is_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["monitoring_console"]},
                {"name": "mc", "roles": ["monitoring_console"]},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        message = str(exc_info.value)
        assert "monitoring_console" in message
        assert "cm" in message and "mc" in message

    def test_generated_range_counts_as_multiple_monitoring_consoles(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"iter": {"prefix": "mc", "numbers": "1..2"}, "roles": ["monitoring_console"]},
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "monitoring_console" in str(exc_info.value)

    def test_monitoring_consoles_in_different_environments_are_allowed(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_environments": [
                {"splunk_env_name": "splk1"},
                {"splunk_env_name": "splk2"},
            ],
            "splunk_hosts": [
                {"name": "mc1", "splunk_env": "splk1", "roles": ["monitoring_console"]},
                {"name": "mc2", "splunk_env": "splk2", "roles": ["monitoring_console"]},
            ],
        }
        result = validate_config(config)
        assert len(result.splunk_hosts) == 2


_MIN_YAML = (
    "plugin: splunk-platform-automator\n"
    "splunk_defaults:\n"
    "  splunk_admin_password: \"{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}\"\n"
)


class TestQuotedYamlSource:
    """Quote style is only visible on the YAML source, not a Python dict."""

    def test_double_quoted_mapping_key_is_rejected(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            "  - name: sh1\n"
            "    roles: [search_head]\n"
            '    "site": site1\n'
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config_file(str(cfg))
        message = str(exc_info.value)
        assert "site" in message
        assert "quote" in message.lower() or "quoted" in message.lower()

    def test_double_quoted_block_role_name_is_rejected(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            "  - name: idx1\n"
            "    roles:\n"
            '      - "indexer"\n'
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config_file(str(cfg))
        message = str(exc_info.value)
        assert "indexer" in message
        assert "roles" in message
        assert "quote" in message.lower() or "quoted" in message.lower()

    def test_double_quoted_flow_role_name_is_rejected(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            "  - name: idx1\n"
            '    roles: ["indexer"]\n'
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config_file(str(cfg))
        message = str(exc_info.value)
        assert "indexer" in message
        assert "roles" in message
        assert "quote" in message.lower() or "quoted" in message.lower()

    def test_double_quoted_scalar_values_are_allowed(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            '  - name: "idx1"\n'
            "    roles: [indexer]\n"
            '    cname: "idx1.example.invalid"\n'
        )
        result = validate_config_file(str(cfg))
        assert result.splunk_hosts[0].name == "idx1"
        assert result.splunk_hosts[0].cname == "idx1.example.invalid"

    def test_unquoted_flow_and_block_roles_are_allowed(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            "  - name: idx1\n"
            "    roles: [indexer]\n"
            "  - name: sh1\n"
            "    roles:\n"
            "      - search_head\n"
        )
        result = validate_config_file(str(cfg))
        assert [host.name for host in result.splunk_hosts] == ["idx1", "sh1"]

    def test_double_quoted_key_required_by_yaml_is_allowed(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            "  - name: idx1\n"
            "    roles: [indexer]\n"
            "custom:\n"
            '  "script://./bin/vmstat_metric.sh":\n'
            "    disabled: 0\n"
        )
        result = validate_config_file(str(cfg))
        assert result.splunk_hosts[0].name == "idx1"

    def test_single_quoted_keys_and_roles_are_allowed(self, tmp_path):
        cfg = tmp_path / "splunk_config.yml"
        cfg.write_text(
            _MIN_YAML
            + "splunk_hosts:\n"
            "  - 'name': idx1\n"
            "    roles:\n"
            "      - 'indexer'\n"
        )
        result = validate_config_file(str(cfg))
        assert result.splunk_hosts[0].name == "idx1"
        assert AllowedRole.indexer in result.splunk_hosts[0].roles


class TestAppDeploymentConfig:
    """Schema validation for splunk_app_deployment section."""

    def test_valid_splunk_app_deployment_with_apps(self):
        """Valid splunk_app_deployment with apps list is accepted."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk_TA_nix", "source": "splunkbase", "app_id": "352", "target_roles": ["search_head", "indexer"]}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is not None
        assert len(result.splunk_app_deployment.apps) == 1
        assert result.splunk_app_deployment.apps[0]["name"] == "Splunk_TA_nix"

    def test_splunk_app_deployment_optional(self):
        """Config without splunk_app_deployment is valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is None

    def test_splunk_app_deployment_empty_apps(self):
        """splunk_app_deployment with empty apps list is valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {"apps": []},
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is not None
        assert result.splunk_app_deployment.apps == []

    # --- premium_app ---
    def test_premium_app_itsi_valid_without_target_roles(self):
        """Premium app (premium_app: itsi) without target_roles is valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "h1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk IT Service Intelligence", "source": "splunkbase", "app_id": 1841, "version": "4.21.1", "premium_app": "itsi"}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "itsi"
        assert "target_roles" not in result.splunk_app_deployment.apps[0] or result.splunk_app_deployment.apps[0].get("target_roles") is None

    def test_premium_app_with_target_roles_raises(self):
        """premium_app set with target_roles must raise (target_roles not allowed on premium apps)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "target_roles": ["search_head"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "target_roles" in msg and "premium_app" in msg

    def test_premium_app_invalid_value_raises(self):
        """premium_app must be one of allowed values (e.g. itsi)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "App", "source": "splunkbase", "app_id": 123, "premium_app": "other"}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "premium_app" in str(exc_info.value).lower()

    def _es_app(self, **fields):
        app = {
            "name": "Splunk Enterprise Security",
            "source": "splunkbase",
            "app_id": 263,
            "premium_app": "es",
        }
        app.update(fields)
        return app

    def _es_base(self, hosts, apps, **extra):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {"splunk_license_file": ["Enterprise.lic"]},
            "splunk_hosts": hosts,
            "splunk_app_deployment": {"apps": apps},
        }
        config.update(extra)
        return config

    def test_premium_app_es_valid_without_target_roles(self):
        """premium_app: es without target_roles is valid."""
        config = self._es_base(
            [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app()],
        )
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "es"
        assert result.splunk_app_deployment.apps[0].get("target_roles") in (None, [])

    def test_premium_app_es_with_target_roles_raises(self):
        """premium_app: es with target_roles must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [self._es_app(target_roles=["search_head"])]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "target_roles" in msg and "premium_app" in msg

    def test_app_id_263_without_premium_app_es_raises_migration_hint(self):
        """app_id 263 with target_roles and no premium_app: es must hint spa config."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "SplunkEnterpriseSecuritySuite",
                        "source": "splunkbase",
                        "app_id": 263,
                        "target_roles": ["search_head"],
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium_app: es" in msg or "premium_app" in msg and "es" in msg
        assert "target_roles" in msg
        assert "spa config" in msg

    # --- itsi_content_pack ---
    def test_itsi_content_pack_valid_with_itsi_installed(self):
        """Valid itsi_content_pack entry with ITSI app (premium_app: itsi, state: installed) is accepted."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "version": "2.4.0",
                        "source": "local",
                        "path": "content_packs.spl",
                        "content_pack_apps": [
                            {"name": "DA-ITSI-CP-monitoring-alerting", "content_pack_install": True, "content_pack_api": {"install_all": True}},
                            {"name": "DA-ITSI-CP-splunk-observability"},
                        ],
                    },
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2
        cp = result.splunk_app_deployment.apps[1]
        assert cp.get("itsi_content_pack") is True
        assert cp.get("content_pack_apps")[0]["name"] == "DA-ITSI-CP-monitoring-alerting"

    def test_itsi_content_pack_without_itsi_raises(self):
        """itsi_content_pack without another app with premium_app: itsi and state: installed must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "version": "2.4.0",
                        "source": "local",
                        "path": "content_packs.spl",
                        "content_pack_apps": [{"name": "DA-ITSI-CP-monitoring-alerting"}],
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "itsi_content_pack" in str(exc_info.value).lower() or "itsi" in str(exc_info.value).lower()

    def test_itsi_content_pack_top_level_content_pack_install_raises(self):
        """itsi_content_pack with top-level content_pack_install must raise (multi-app and single-app)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "version": "2.4.0",
                        "source": "local",
                        "path": "content_packs.spl",
                        "content_pack_install": True,
                        "content_pack_apps": [{"name": "DA-ITSI-CP-monitoring-alerting"}],
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "content_pack_install" in str(exc_info.value).lower()

    def test_itsi_content_pack_single_app_valid_with_itsi_installed(self):
        """Single-app itsi_content_pack (no content_pack_apps) with top-level content_pack_api is accepted."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-CP-CUST-ATLAS-AWS-EBS",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "splunkbase",
                        "app_id": 7294,
                        "content_pack_api": {"install_all": True, "enabled": True},
                    },
                ]
            },
        }
        result = validate_config(config)
        cp = result.splunk_app_deployment.apps[1]
        assert cp.get("itsi_content_pack") is True
        assert cp.get("content_pack_api", {}).get("enabled") is True
        assert "content_pack_apps" not in cp or cp.get("content_pack_apps") is None

    def test_single_app_configure_playbook_accepts_omitted_enabled(self):
        """Single-app configure playbooks do not require content_pack_api.enabled: true."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-CP-CUST-ATLAS-AWS-EBS",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "splunkbase",
                        "app_id": 7294,
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                        },
                    },
                ]
            },
        }
        result = validate_config(config)
        assert "content_pack_api" not in result.splunk_app_deployment.apps[1]
        config["splunk_app_deployment"]["apps"][1]["content_pack_api"] = {
            "install_all": True,
            "enabled": False,
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[1]["content_pack_api"]["enabled"] is False

    def test_single_app_force_flag_must_be_bool(self):
        """Single-app customizations.force_run_playbook_after_restart is a bool; 'no' must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-CP-CUST-ATLAS-AWS-EBS",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "splunkbase",
                        "app_id": 7294,
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                            "force_run_playbook_after_restart": "no",
                        },
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "force_run_playbook_after_restart" in msg
        assert "bool" in msg.lower()

    def test_single_app_customizations_reject_unknown_key(self):
        """Single-app pack customizations use the same closed key set as library items."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-CP-CUST-ATLAS-AWS-EBS",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "splunkbase",
                        "app_id": 7294,
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                            "force_run_playbook_after_restrt": False,
                        },
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "force_run_playbook_after_restrt" in str(exc_info.value)

    def test_itsi_content_pack_single_app_top_level_content_pack_install_raises(self):
        """Single-app itsi_content_pack with top-level content_pack_install must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-CP-CUST-ATLAS-AWS-EBS",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "splunkbase",
                        "app_id": 7294,
                        "content_pack_install": True,
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "content_pack_install" in str(exc_info.value).lower()

    def test_itsi_content_pack_library_app_raises(self):
        """library_app is not allowed; use top-level name for the library folder."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-CP-CUST-ATLAS-AWS-EBS",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "splunkbase",
                        "app_id": 7294,
                        "library_app": "DA-ITSI-ContentLibrary",
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "library_app" in str(exc_info.value).lower()

    def test_itsi_content_pack_library_name_without_content_pack_apps_raises(self):
        """A local entry named DA-ITSI-ContentLibrary is the library; it needs content_pack_apps or install_all_apps."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "version": "2.4.0",
                        "source": "local",
                        "path": "content_packs.spl",
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "content_pack_apps" in str(exc_info.value)
        assert "install_all_apps" in str(exc_info.value)

    def test_itsi_content_pack_content_pack_apps_name_only_valid(self):
        """content_pack_apps item with only name (content_pack_install omitted) is accepted."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "h1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "source": "local",
                        "path": "content_packs.spl",
                        "content_pack_apps": [
                            {"name": "DA-ITSI-CP-monitoring-alerting"},
                            {"name": "DA-ITSI-CP-nix", "content_pack_install": False},
                        ],
                    },
                ]
            },
        }
        result = validate_config(config)
        cp_apps = result.splunk_app_deployment.apps[1]["content_pack_apps"]
        assert cp_apps[0]["name"] == "DA-ITSI-CP-monitoring-alerting"
        assert "content_pack_install" not in cp_apps[0]
        assert cp_apps[1]["content_pack_install"] is False

    def test_itsi_content_pack_item_missing_name_raises(self):
        """content_pack_apps item without name must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "installed",
                        "version": "2.4.0",
                        "source": "local",
                        "path": "content_packs.spl",
                        "content_pack_apps": [{"content_pack_install": True}],
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "name" in str(exc_info.value).lower()

    def test_itsi_content_pack_state_must_match_itsi_app_state_raises(self):
        """itsi_content_pack state must match the ITSI app state (both installed or both absent)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "state": "installed"},
                    {
                        "name": "DA-ITSI-ContentLibrary",
                        "itsi_content_pack": True,
                        "state": "absent",
                        "version": "2.4.0",
                        "source": "local",
                        "path": "content_packs.spl",
                        "content_pack_apps": [{"name": "DA-ITSI-CP-foo"}],
                    },
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "itsi_content_pack" in msg or "state" in msg
        assert "match" in msg or "same" in msg

    # --- state ---
    def test_app_state_installed_absent_valid(self):
        """state: installed and state: absent are valid."""
        for state in ("installed", "absent"):
            config = {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
                "splunk_app_deployment": {
                    "apps": [{"name": "MyApp", "source": "local", "state": state, "target_roles": ["indexer"]}]
                },
            }
            result = validate_config(config)
            assert result.splunk_app_deployment.apps[0].get("state") == state

    def test_app_state_invalid_raises(self):
        """state must be installed or absent."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "local", "state": "remove", "target_roles": ["indexer"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "state" in str(exc_info.value).lower()

    # --- version ---
    def test_app_version_latest_and_number_valid(self):
        """version: latest and dotted version number are valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "A", "source": "splunkbase", "app_id": 1, "version": "latest", "target_roles": ["indexer"]},
                    {"name": "B", "source": "splunkbase", "app_id": 2, "version": "4.21.1", "target_roles": ["indexer"]},
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["version"] == "latest"
        assert result.splunk_app_deployment.apps[1]["version"] == "4.21.1"

    def test_app_version_invalid_raises(self):
        """version must be latest or a version number."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "splunkbase", "app_id": 352, "version": "dev", "target_roles": ["indexer"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "version" in str(exc_info.value).lower()

    # --- app_id (splunkbase) ---
    def test_splunkbase_app_without_app_id_raises(self):
        """When source is splunkbase, app_id is required."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "splunkbase", "target_roles": ["indexer"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "app_id" in str(exc_info.value).lower()

    def test_splunkbase_app_id_must_be_number_raises(self):
        """When source is splunkbase, app_id must be a number."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "splunkbase", "app_id": "not-a-number", "target_roles": ["indexer"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "app_id" in str(exc_info.value).lower()

    def test_app_target_roles_invalid_role_raises(self):
        """target_roles must contain only allowed role values."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["search_head", "invalid_role"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "target_roles" in msg and "invalid" in msg

    def test_app_target_roles_rejects_helper_role(self):
        """Helper roles such as ldap_server do not receive Splunk apps."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["ldap_server"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "target_roles" in msg
        assert "ldap_server" in msg

    def test_app_deployment_target_invalid_value_raises(self):
        """deployment_target must be 'direct' or 'auto'."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "local", "deployment_target": "server", "target_roles": ["search_head"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "deployment_target" in msg

    # --- customizations ---
    def test_customizations_valid_structure(self):
        """Valid customizations (remove, local_configs, run_playbook, extra_vars) accepted."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "Splunk_TA_nix",
                        "source": "splunkbase",
                        "app_id": 833,
                        "target_roles": ["search_head"],
                        "customizations": {
                            "remove": ["default/indexes.conf"],
                            "local_configs": {"inputs.conf": {"tcp://5514": {"disabled": 0}}},
                            "run_playbook": "ansible/apps_playbooks/foo.yml",
                            "extra_vars": {"key": "value"},
                        },
                    }
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["customizations"]["remove"] == ["default/indexes.conf"]

    def test_customizations_not_dict_raises(self):
        """customizations must be a dict."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"], "customizations": ["remove"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "customizations" in str(exc_info.value).lower()

    def test_app_missing_name_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"source": "local", "target_roles": ["search_head"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "name" in str(exc_info.value).lower()

    def test_app_invalid_source_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "invalid", "target_roles": ["search_head"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "source" in str(exc_info.value).lower()

    def test_omitted_source_defaults_to_splunkbase_and_requires_app_id(self):
        """CFG-APP-002: omitted source has Splunkbase validation semantics."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "target_roles": ["indexer"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        err_msg = str(exc_info.value).lower()
        assert "app_id" in err_msg and "splunkbase" in err_msg

    def test_customizations_remove_not_list_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{
                    "name": "MyApp",
                    "source": "local",
                    "target_roles": ["indexer"],
                    "customizations": {"remove": "default/inputs.conf"},
                }]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        err_msg = str(exc_info.value).lower()
        assert "customizations" in err_msg and "remove" in err_msg

    def test_customizations_local_configs_sections_must_be_dict_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{
                    "name": "MyApp",
                    "source": "local",
                    "target_roles": ["indexer"],
                    "customizations": {"local_configs": {"inputs.conf": "not-a-dict"}},
                }]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "local_configs" in str(exc_info.value).lower()

    def test_customizations_extra_vars_not_dict_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{
                    "name": "MyApp",
                    "source": "local",
                    "target_roles": ["indexer"],
                    "customizations": {
                        "run_playbook": "ansible/foo.yml",
                        "extra_vars": ["a"],
                    },
                }]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "extra_vars" in str(exc_info.value).lower()

    def test_customizations_run_playbook_and_run_role_both_raises(self):
        """Only one of run_playbook or run_role per entry."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "target_roles": ["indexer"],
                        "customizations": {"run_playbook": "ansible/foo.yml", "run_role": "my.role"},
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "run_playbook" in msg and "run_role" in msg

    def test_customizations_update_indexes_must_be_bool_raises(self):
        """customizations.update_indexes must be true or false when set."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "target_roles": ["indexer"],
                        "customizations": {"update_indexes": "yes"},
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "update_indexes" in msg

    @pytest.mark.parametrize(
        "flag",
        (
            "force_local_configs",
            "force_run_playbook",
            "force_run_playbook_after_restart",
        ),
    )
    def test_customizations_force_flags_must_be_bool(self, flag):
        """Force flags on a normal app are bools; a string such as 'no' must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "target_roles": ["search_head"],
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                            flag: "no",
                        },
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert flag in msg
        assert "bool" in msg.lower()

    def test_customizations_reject_unknown_key(self):
        """A typo such as force_run_playbook_after_restrt must raise, not be silently ignored."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "target_roles": ["search_head"],
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                            "force_run_playbook_after_restrt": False,
                        },
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "force_run_playbook_after_restrt" in str(exc_info.value)

    # --- splunk_app_deployment direct vars ---
    def test_splunk_app_deployment_direct_vars_valid(self):
        """Top-level target_download, temp_dir, download_timeout etc. validated when present."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "target_download": False,
                "cache_downloads": True,
                "deploymentclient_check": False,
                "temp_dir": "/tmp/splunk_apps",
                "download_timeout": 120,
                "retry_count": 3,
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment is not None
        assert result.splunk_app_deployment.deploymentclient_check is False

    def test_splunk_app_deployment_deploymentclient_check_not_bool_raises(self):
        """deploymentclient_check must be boolean when present."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "deploymentclient_check": "maybe",
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "deploymentclient_check" in str(exc_info.value).lower()

    def test_splunk_app_deployment_target_download_not_bool_raises(self):
        """target_download must be boolean when present."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "target_download": "maybe",
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "target_download" in str(exc_info.value).lower()

    def test_splunk_app_deployment_temp_dir_empty_raises(self):
        """temp_dir must be non-empty string when present."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "temp_dir": "   ",
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "temp_dir" in str(exc_info.value).lower()

    def test_splunk_app_deployment_download_timeout_positive_raises(self):
        """download_timeout must be positive integer when present."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "download_timeout": 0,
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "download_timeout" in str(exc_info.value).lower()

    # --- update_mode (global and per-app) ---
    def test_splunk_app_deployment_update_mode_valid(self):
        """Global update_mode accepts 'clean' and 'merge'."""
        for mode in ("clean", "merge"):
            config = {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
                "splunk_app_deployment": {
                    "update_mode": mode,
                    "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
                },
            }
            result = validate_config(config)
            assert result.splunk_app_deployment.update_mode == mode

    def test_splunk_app_deployment_update_mode_invalid_raises(self):
        """Global update_mode rejects invalid values."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "update_mode": "overwrite",
                "apps": [{"name": "MyApp", "source": "local", "target_roles": ["indexer"]}],
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "update_mode" in str(exc_info.value).lower()

    def test_app_update_mode_valid(self):
        """Per-app update_mode accepts 'clean' and 'merge'."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "A", "source": "local", "update_mode": "clean", "target_roles": ["indexer"]},
                    {"name": "B", "source": "local", "update_mode": "merge", "target_roles": ["indexer"]},
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["update_mode"] == "clean"
        assert result.splunk_app_deployment.apps[1]["update_mode"] == "merge"

    def test_app_update_mode_invalid_raises(self):
        """Per-app update_mode rejects invalid values."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "h1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [{"name": "MyApp", "source": "local", "update_mode": "replace", "target_roles": ["indexer"]}]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "update_mode" in str(exc_info.value).lower()

    # --- Duplicate app (same name + same deployment target key) ---
    def test_duplicate_app_same_name_same_target_roles_raises(self):
        """Two apps with same name and same target_roles must raise (duplicate deployment target)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "ds", "roles": ["deployment_server"]}, {"name": "sh1", "roles": ["search_head"]}, {"name": "idx1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk_TA_nix", "source": "splunkbase", "app_id": 833, "version": "latest", "target_roles": ["search_head", "indexer"]},
                    {"name": "Splunk_TA_nix", "source": "splunkbase", "app_id": 833, "version": "latest", "target_roles": ["search_head", "indexer"]},
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "duplicate" in msg and "splunk_ta_nix" in msg

    def test_same_app_name_twice_via_deployment_server_raises(self):
        """Same app name twice when both are managed by the same deployment server must raise (target_roles do not help)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "ds", "roles": ["deployment_server"]}, {"name": "sh1", "roles": ["search_head"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Splunk_TA_nix", "source": "splunkbase", "app_id": 833, "version": "latest", "target_roles": ["search_head", "indexer"]},
                    {"name": "Splunk_TA_nix", "source": "splunkbase", "app_id": 833, "version": "latest", "target_roles": ["universal_forwarder"], "customizations": {"local_configs": {"inputs.conf": {}}}},
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "duplicate" in msg and ("deployment server" in msg or "splunk_ta_nix" in msg)

    def test_duplicate_app_same_name_same_target_roles_direct_raises(self):
        """Two apps with same name, same target_roles, and deployment_target direct = duplicate."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "deployment_target": "direct", "target_roles": ["search_head"]},
                    {"name": "MyApp", "source": "local", "deployment_target": "direct", "target_roles": ["search_head"]},
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "duplicate" in str(exc_info.value).lower()

    def test_same_app_name_one_direct_one_auto_allowed(self):
        """Same app name with different deployment_target (direct vs auto) is allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}, {"name": "ds", "roles": ["deployment_server"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "deployment_target": "direct", "target_roles": ["search_head"]},
                    {"name": "MyApp", "source": "local", "deployment_target": "auto", "target_roles": ["search_head"]},
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2

    def test_duplicate_serverclass_explicit_raises(self):
        """Two apps with the same explicit serverclass name must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "ds", "roles": ["deployment_server"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "AppA", "source": "local", "target_roles": ["universal_forwarder"], "serverclass": "shared_class"},
                    {"name": "AppB", "source": "local", "target_roles": ["universal_forwarder"], "serverclass": "shared_class"},
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "duplicate" in msg and "serverclass" in msg and "shared_class" in str(exc_info.value)

    def test_duplicate_serverclass_default_and_explicit_raises(self):
        """App with default serverclass app_Foo and another with explicit serverclass app_Foo must raise."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "ds", "roles": ["deployment_server"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Foo", "source": "local", "target_roles": ["universal_forwarder"]},
                    {"name": "Bar", "source": "local", "target_roles": ["universal_forwarder"], "serverclass": "app_Foo"},
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "duplicate" in msg and "serverclass" in msg and "app_foo" in msg

    def test_different_serverclass_allowed(self):
        """Two apps with different serverclass names (explicit or default) are allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "ds", "roles": ["deployment_server"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "AppA", "source": "local", "target_roles": ["universal_forwarder"], "serverclass": "class_one"},
                    {"name": "AppB", "source": "local", "target_roles": ["universal_forwarder"], "serverclass": "class_two"},
                    {"name": "AppC", "source": "local", "target_roles": ["universal_forwarder"]},
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 3

    def test_clustered_indexer_search_head_and_uf_same_app_valid(self):
        """Acme-lab: IDXC+SHC indexer/SH copy of Splunk_TA_nix does not collide with the UF serverclass."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": _idxc_shc_hosts(),
            **_idxc_shc_sections(),
            "splunk_app_deployment": {
                "apps": [
                    _ta_nix(["indexer", "search_head"]),
                    _ta_nix(["universal_forwarder"]),
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2

    def test_idxc_indexer_only_and_uf_same_app_valid(self):
        """Indexer-only is never DS-eligible, so it does not collide with a UF serverclass in an IDXC lab."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "ds", "roles": ["deployment_server"]},
                {"name": "uf1", "roles": ["universal_forwarder"]},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    _ta_nix(["indexer"]),
                    _ta_nix(["universal_forwarder"]),
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2

    def test_no_ds_clustered_indexer_search_head_and_uf_same_app_valid(self):
        """Without a deployment server, clustered indexer/SH plus UF copies share no serverclass."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": _idxc_shc_hosts(deployment_server=False),
            **_idxc_shc_sections(),
            "splunk_app_deployment": {
                "apps": [
                    _ta_nix(["indexer", "search_head"]),
                    _ta_nix(["universal_forwarder"]),
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2

    def test_no_ds_standalone_and_uf_same_app_valid(self):
        """Without a DS, standalone indexer/SH plus UF are all direct; default class is not a collision."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "uf1", "roles": ["universal_forwarder"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    _ta_nix(["indexer", "search_head"]),
                    _ta_nix(["universal_forwarder"]),
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2

    def test_standalone_search_head_and_uf_same_default_serverclass_raises(self):
        """With a DS, standalone SH and UF are both clients; the same default serverclass must fail."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds", "roles": ["deployment_server"]},
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "uf1", "roles": ["universal_forwarder"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "Foo", "source": "local", "target_roles": ["search_head"]},
                    {"name": "Foo", "source": "local", "target_roles": ["universal_forwarder"]},
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "duplicate" in msg and "serverclass" in msg and "app_foo" in msg

    def test_same_app_name_ds_distinct_serverclass_allowed(self):
        """SH vs UF copies of the same app are allowed when they use distinct serverclass names."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds", "roles": ["deployment_server"]},
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "uf1", "roles": ["universal_forwarder"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    _ta_nix(["search_head"]),
                    _ta_nix(
                        ["universal_forwarder"],
                        serverclass="app_Splunk_TA_nix_uf",
                        target_path="/opt/splunk/etc/deployment-apps/Splunk_TA_nix_uf",
                    ),
                ]
            },
        }
        result = validate_config(config)
        assert len(result.splunk_app_deployment.apps) == 2

    def test_premium_app_single_standalone_sh_no_target_filter_required(self):
        """Single standalone search head: premium app without shc/hosts filters is allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "itsi"

    def test_premium_app_multiple_standalone_sh_requires_target_filter_raises(self):
        """Multiple standalone search heads: premium app must set shc_whitelist, hosts_whitelist, or other target filter."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "sh2", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium" in msg
        assert "shc_whitelist" in msg or "hosts_whitelist" in msg or "targeting" in msg

    def test_premium_app_multiple_standalone_sh_with_hosts_whitelist_allowed(self):
        """Multiple standalone search heads: premium app with hosts_whitelist set is allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "sh2", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "hosts_whitelist": ["sh1"]}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "itsi"
        assert result.splunk_app_deployment.apps[0].get("hosts_whitelist") == ["sh1"]

    def test_premium_app_shc_and_standalone_sh_requires_target_filter_raises(self):
        """SHC and standalone search head: premium app must set shc_whitelist or hosts_whitelist (no blacklists)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi"}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium" in msg
        assert "shc_whitelist" in msg or "hosts_whitelist" in msg or "targeting" in msg

    def test_premium_app_shc_and_standalone_sh_with_shc_whitelist_allowed(self):
        """SHC and standalone search head: premium app with shc_whitelist set is allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "shc_whitelist": ["shc1"]}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "itsi"
        assert result.splunk_app_deployment.apps[0].get("shc_whitelist") == ["shc1"]

    def test_premium_app_idxc_whitelist_not_allowed_raises(self):
        """Premium apps may only use hosts_whitelist and shc_whitelist (no blacklists); idxc_* is not allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_idxclusters": [{"idxc_name": "idxc1"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "idxc_whitelist": ["idxc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        # Either premium-app filter error (idxc_* not allowed) or ITSI single-indexer-layer error (idxc + standalone not allowed)
        assert "premium" in msg or "one indexer layer" in msg or "indexer layer" in msg
        assert "idxc_whitelist" in msg or "indexer" in msg

    def test_premium_app_sc_whitelist_not_allowed_raises(self):
        """Premium apps may not use sc_whitelist or sc_blacklist; only hosts_* and shc_* filters allowed."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "ds1", "roles": ["deployment_server"]},
                {"name": "uf1", "roles": ["universal_forwarder"]},
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "sc_whitelist": ["*"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium" in msg
        assert "sc_whitelist" in msg
        assert "hosts_whitelist" in msg or "shc_whitelist" in msg

    def test_premium_app_hosts_blacklist_not_allowed_raises(self):
        """Premium apps may only use hosts_whitelist and shc_whitelist; hosts_blacklist is not allowed (no blacklists)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "hosts_blacklist": ["sh1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium" in msg
        assert "no blacklists" in msg
        assert "hosts_blacklist" in msg

    def test_premium_app_shc_blacklist_not_allowed_raises(self):
        """Premium apps may only use hosts_whitelist and shc_whitelist; shc_blacklist is not allowed (no blacklists)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "shc_blacklist": ["shc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium" in msg
        assert "no blacklists" in msg
        assert "shc_blacklist" in msg

    def test_premium_app_both_hosts_whitelist_and_shc_whitelist_not_allowed_raises(self):
        """Premium apps may use hosts_whitelist OR shc_whitelist, not both."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "ITSI", "source": "splunkbase", "app_id": 1841, "premium_app": "itsi", "hosts_whitelist": ["standalone-sh"], "shc_whitelist": ["shc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "premium" in msg
        assert "not both" in msg
        assert "hosts_whitelist" in msg
        assert "shc_whitelist" in msg

    def test_itsi_must_target_shc_or_standalone_not_both_raises(self):
        """ITSI effective target set must not contain both SHC members and standalone search heads."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            "splunk_defaults": {"splunk_license_file": ["Splunk_Enterprise.lic"]},
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "ITSI",
                        "source": "splunkbase",
                        "app_id": 1841,
                        "premium_app": "itsi",
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "itsi" in msg
        assert "not both" in msg or "either" in msg or ("shc" in msg and "standalone" in msg)

    def _itsi_base(self, hosts, apps, **extra):
        config = {
            "plugin": "splunk-platform-automator",
            "os": {"packages": ["java-21-openjdk"]},
            "splunk_defaults": {"splunk_license_file": ["Enterprise.lic"]},
            "splunk_hosts": hosts,
            "splunk_app_deployment": {"apps": apps},
        }
        config.update(extra)
        return config

    def _installed_itsi(self, **fields):
        app = {"name": "ITSI", "app_id": 1841, "premium_app": "itsi"}
        app.update(fields)
        return app

    def test_itsi_one_shc_without_filter_passes(self):
        """CFG-APP-009."""
        config = self._itsi_base(
            [
                {"name": "cm", "roles": ["cluster_manager", "deployer", "license_manager"], "idxcluster": "idxc1", "shcluster": "shc1"},
                {"iter": {"prefix": "idx", "numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
            ],
            [self._installed_itsi()],
            splunk_idxclusters=[{"idxc_name": "idxc1", "idxc_password": "idxc-secret"}],
            splunk_shclusters=[{"shc_name": "shc1", "shc_password": "shc-secret"}],
        )
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("shc_whitelist") in (None, [])

    def test_itsi_multiple_shc_without_filter_raises(self):
        """CFG-APP-009."""
        config = self._itsi_base(
            [
                {"name": "dep1", "roles": ["deployer", "license_manager"], "shcluster": "shc1"},
                {"name": "dep2", "roles": ["deployer"], "shcluster": "shc2"},
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"iter": {"prefix": "idx", "numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "4..6"}, "roles": ["search_head"], "shcluster": "shc2"},
            ],
            [self._installed_itsi()],
            splunk_idxclusters=[{"idxc_name": "idxc1", "idxc_password": "idxc-secret"}],
            splunk_shclusters=[
                {"shc_name": "shc1", "shc_password": "shc-secret"},
                {"shc_name": "shc2", "shc_password": "shc-secret-2"},
            ],
        )
        with pytest.raises(ConfigValidationError, match="exactly one"):
            validate_config(config)

    def test_itsi_one_selected_shc_passes_and_many_selected_shcs_raise(self):
        """CFG-APP-009."""
        hosts = [
            {"name": "dep1", "roles": ["deployer", "license_manager"], "shcluster": "shc1"},
            {"name": "dep2", "roles": ["deployer"], "shcluster": "shc2"},
            {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
            {"iter": {"prefix": "idx", "numbers": "1..2"}, "roles": ["indexer"], "idxcluster": "idxc1"},
            {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
            {"iter": {"prefix": "sh", "numbers": "4..6"}, "roles": ["search_head"], "shcluster": "shc2"},
        ]
        clusters = {
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "idxc-secret"}],
            "splunk_shclusters": [
                {"shc_name": "shc1", "shc_password": "shc-secret"},
                {"shc_name": "shc2", "shc_password": "shc-secret-2"},
            ],
        }
        selected = self._itsi_base(hosts, [self._installed_itsi(shc_whitelist=["shc1"])], **clusters)
        assert validate_config(selected).splunk_app_deployment.apps[0]["shc_whitelist"] == ["shc1"]
        both = self._itsi_base(hosts, [self._installed_itsi(shc_whitelist=["shc1", "shc2"])], **clusters)
        with pytest.raises(ConfigValidationError, match="exactly one"):
            validate_config(both)

    def test_itsi_many_selected_standalone_search_heads_raise(self):
        """CFG-APP-009."""
        config = self._itsi_base(
            [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "sh2", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._installed_itsi(hosts_whitelist=["sh1", "sh2"])],
        )
        with pytest.raises(ConfigValidationError, match="exactly one"):
            validate_config(config)

    def test_absent_itsi_ignores_ambiguous_search_tier(self):
        """CFG-APP-009."""
        config = self._itsi_base(
            [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "sh2", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._installed_itsi(state="absent")],
        )
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["state"] == "absent"

    def test_es_requires_search_head_indexer_license_manager_raises(self):
        """ES in app deployment needs search_head, indexer, and license_manager."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "idx", "roles": ["indexer"]},
            ],
            "splunk_app_deployment": {"apps": [self._es_app()]},
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "Enterprise Security (ES)" in msg
        assert "ITSI" not in msg
        assert "license_manager" in msg.lower() or "missing" in msg.lower()

    def test_es_two_standalone_search_heads_in_hosts_whitelist_raise(self):
        """ES hosts_whitelist must name exactly one standalone search head."""
        config = self._es_base(
            [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "sh2", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app(hosts_whitelist=["sh1", "sh2"])],
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "exactly one" in msg
        assert "ES must" in msg
        assert "ITSI" not in msg

    def test_es_shc_and_standalone_effective_tier_raises(self):
        """ES with no filter on a mixed SHC + standalone topology is an invalid search tier."""
        config = self._es_base(
            [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app()],
            splunk_shclusters=[{"shc_name": "shc1", "shc_secret": "secret"}],
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "ITSI" not in msg
        lowered = msg.lower()
        assert "shc" in lowered and "standalone" in lowered

    def test_es_two_idxc_raise(self):
        """ES for install with two indexer clusters must raise."""
        config = self._es_base(
            [
                {"name": "sh", "roles": ["search_head"]},
                {"name": "lm", "roles": ["license_manager"]},
                {"name": "cm1", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "cm2", "roles": ["cluster_manager"], "idxcluster": "idxc2"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx1b", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc2"},
                {"name": "idx2b", "roles": ["indexer"], "idxcluster": "idxc2"},
            ],
            [self._es_app()],
            splunk_idxclusters=[
                {"idxc_name": "idxc1", "idxc_password": "x", "idxc_replication_port": 9887},
                {"idxc_name": "idxc2", "idxc_password": "x", "idxc_replication_port": 9888},
            ],
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        assert "Enterprise Security (ES)" in msg
        assert "ITSI" not in msg
        assert "one indexer layer" in msg or "cannot cope" in msg or "2 indexer cluster" in msg

    def test_es_stretched_shc_raises(self):
        """ES on an SHC whose search-head members span more than one site must raise."""
        config = self._es_base(
            [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc_es"},
                {"iter": {"prefix": "es", "numbers": "1..2"}, "roles": ["search_head"], "shcluster": "shc_es", "site": "site1"},
                {"name": "es3", "roles": ["search_head"], "shcluster": "shc_es", "site": "site2"},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app(shc_whitelist=["shc_es"])],
            splunk_shclusters=[{"shc_name": "shc_es", "shc_site": "site0", "shc_secret": "secret"}],
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        lowered = msg.lower()
        assert "stretch" in lowered
        assert "Enterprise Security (ES)" in msg
        assert "ITSI" not in msg

    def test_es_stretched_shc_mixed_unset_and_site_raises(self):
        """Mix of unset and siteN search-head members is stretched and fails."""
        config = self._es_base(
            [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc_es"},
                {"name": "es1", "roles": ["search_head"], "shcluster": "shc_es"},
                {"name": "es2", "roles": ["search_head"], "shcluster": "shc_es", "site": "site1"},
                {"name": "es3", "roles": ["search_head"], "shcluster": "shc_es"},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app(shc_whitelist=["shc_es"])],
            splunk_shclusters=[{"shc_name": "shc_es", "shc_secret": "secret"}],
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value)
        lowered = msg.lower()
        assert "stretch" in lowered
        assert "Enterprise Security (ES)" in msg
        assert "ITSI" not in msg

    def test_es_shc_deployer_without_site_is_ignored(self):
        """A deployer with no site does not make a single-site SHC look stretched."""
        config = self._es_base(
            [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc_es"},
                {"iter": {"prefix": "es", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc_es", "site": "site1"},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app(shc_whitelist=["shc_es"])],
            splunk_shclusters=[{"shc_name": "shc_es", "shc_site": "site0", "shc_secret": "secret"}],
        )
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("premium_app") == "es"

    def test_es_ssl_enablement_auto_on_shc_raises(self):
        """ssl_enablement: auto is invalid when ES targets an SHC."""
        config = self._es_base(
            [
                {"name": "dep", "roles": ["deployer"], "shcluster": "shc_es"},
                {"iter": {"prefix": "es", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc_es"},
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "lm", "roles": ["license_manager"]},
            ],
            [self._es_app(shc_whitelist=["shc_es"], ssl_enablement="auto")],
            splunk_shclusters=[{"shc_name": "shc_es", "shc_secret": "secret"}],
        )
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "ssl_enablement" in msg
        assert "auto" in msg
        assert "shc" in msg or "search head cluster" in msg


class TestTargetFilterOptions:
    """Tests for app deployment target filter options (hosts_whitelist, shc_whitelist, sc_whitelist, etc.)."""

    def test_app_shc_whitelist_requires_target_roles_search_head_raises(self):
        """Normal app with shc_whitelist must have search_head in target_roles."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "deployer1", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["indexer"], "shc_whitelist": ["shc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "shc_whitelist" in msg and "search_head" in msg

    def test_app_idxc_whitelist_requires_target_roles_indexer_raises(self):
        """Normal app with idxc_whitelist must have indexer in target_roles."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
            "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head"], "idxc_whitelist": ["idxc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "idxc_whitelist" in msg and "indexer" in msg

    def test_app_with_hosts_whitelist_and_shc_whitelist_valid(self):
        """App with hosts_whitelist (non-cluster hosts) and shc_whitelist (valid SHC name) validates.
        target_roles must include all roles of hosts in hosts_whitelist (search_head + indexer)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "deployer1", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head", "indexer"], "shc_whitelist": ["shc1"], "hosts_whitelist": ["standalone-sh", "idx1"]}
                ]
            },
        }
        result = validate_config(config)
        app = result.splunk_app_deployment.apps[0]
        assert app.get("shc_whitelist") == ["shc1"]
        assert app.get("hosts_whitelist") == ["standalone-sh", "idx1"]

    def test_app_shc_whitelist_invalid_raises(self):
        """shc_whitelist must contain only names from splunk_shclusters."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "deployer1", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head"], "shc_whitelist": ["shc_other"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "shc_whitelist" in msg or "splunk_shclusters" in msg

    def test_app_shc_whitelist_requires_splunk_shclusters_raises(self):
        """shc_whitelist or shc_blacklist requires splunk_shclusters to be defined."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head"], "shc_whitelist": ["shc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "shc_whitelist" in msg or "shc_blacklist" in msg
        assert "splunk_shclusters" in msg

    def test_app_idxc_whitelist_requires_splunk_idxclusters_raises(self):
        """idxc_whitelist or idxc_blacklist requires splunk_idxclusters to be defined."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "idx1", "roles": ["indexer"]},
                {"name": "idx2", "roles": ["indexer"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["indexer"], "idxc_whitelist": ["idxc1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "idxc_whitelist" in msg or "idxc_blacklist" in msg
        assert "splunk_idxclusters" in msg

    def test_app_sc_whitelist_valid(self):
        """App with sc_whitelist (serverclass patterns) validates."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "ds1", "roles": ["deployment_server"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["universal_forwarder"], "sc_whitelist": ["*"]}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("sc_whitelist") == ["*"]

    def test_direct_deployment_sc_whitelist_not_allowed_raises(self):
        """When deployment_target is direct, sc_whitelist must not be set (deployment server is ignored)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "deployment_target": "direct", "target_roles": ["search_head"], "sc_whitelist": ["*"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "sc_whitelist" in msg
        assert "direct" in msg
        assert "deployment_target" in msg

    def test_direct_deployment_sc_blacklist_not_allowed_raises(self):
        """When deployment_target is direct, sc_blacklist must not be set (deployment server is ignored)."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "sh1", "roles": ["search_head"]}, {"name": "uf1", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "deployment_target": "direct", "target_roles": ["search_head"], "sc_blacklist": ["some_serverclass"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "sc_blacklist" in msg
        assert "direct" in msg
        assert "deployment_target" in msg

    def test_app_hosts_whitelist_must_exist_in_inventory_raises(self):
        """hosts_whitelist must contain only host names from splunk_hosts."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head"], "hosts_whitelist": ["sh1", "unknown_host"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "hosts_whitelist" in msg
        assert "splunk_hosts" in msg or "unknown host" in msg

    def test_app_hosts_blacklist_must_exist_in_inventory_raises(self):
        """hosts_blacklist must contain only host names from splunk_hosts."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "uf1", "roles": ["universal_forwarder"]}, {"name": "uf2", "roles": ["universal_forwarder"]}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["universal_forwarder"], "hosts_blacklist": ["nonexistent"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "hosts_blacklist" in msg
        assert "splunk_hosts" in msg or "unknown host" in msg

    def test_app_hosts_whitelist_valid_when_hosts_exist(self):
        """hosts_whitelist with host names that exist in splunk_hosts validates."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head"], "hosts_whitelist": ["standalone-sh"]}
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0].get("hosts_whitelist") == ["standalone-sh"]

    def test_app_hosts_whitelist_cluster_member_raises(self):
        """hosts_whitelist and hosts_blacklist must not contain SHC or IDXC members."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "deployer1", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {
                "apps": [
                    {"name": "MyApp", "source": "local", "target_roles": ["search_head"], "hosts_whitelist": ["sh1"]}
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "hosts_whitelist" in msg or "hosts_blacklist" in msg
        assert "cluster" in msg
        assert "shc_whitelist" in msg or "idxc_whitelist" in msg


class TestNoDirectDeployToShcMembers:
    """validate_no_direct_deploy_to_shc_members: direct + search_head when SHC exists."""

    def _shc_config(self, apps):
        return {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "deployer1", "roles": ["deployer"], "shcluster": "shc1"},
                {"iter": {"prefix": "sh", "numbers": "1..3"}, "roles": ["search_head"], "shcluster": "shc1"},
                {"name": "standalone-sh", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_shclusters": [{"shc_name": "shc1", "shc_secret": "secret"}],
            "splunk_app_deployment": {"apps": apps},
        }

    def test_direct_to_search_head_with_shc_raises(self):
        config = self._shc_config([
            {
                "name": "MyApp",
                "source": "local",
                "path": "MyApp.tgz",
                "target_roles": ["search_head"],
                "deployment_target": "direct",
            }
        ])
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "direct" in msg
        assert "search_head" in msg or "shc" in msg

    def test_direct_with_hosts_whitelist_allowed(self):
        config = self._shc_config([
            {
                "name": "MyApp",
                "source": "local",
                "path": "MyApp.tgz",
                "target_roles": ["search_head"],
                "deployment_target": "direct",
                "hosts_whitelist": ["standalone-sh"],
            }
        ])
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["deployment_target"] == "direct"

    def test_direct_with_empty_effective_shc_allowed(self):
        """shc_blacklist of all SHCs leaves only standalone SHs — direct is allowed."""
        config = self._shc_config([
            {
                "name": "MyApp",
                "source": "local",
                "path": "MyApp.tgz",
                "target_roles": ["search_head"],
                "deployment_target": "direct",
                "shc_blacklist": ["shc1"],
            }
        ])
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["deployment_target"] == "direct"

    def test_auto_target_to_search_head_with_shc_valid(self):
        config = self._shc_config([
            {
                "name": "MyApp",
                "source": "local",
                "path": "MyApp.tgz",
                "target_roles": ["search_head"],
            }
        ])
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["name"] == "MyApp"


class TestRunPlaybookAfterRestart:
    """customizations.run_playbook_after_restart is forbidden for CM-routed apps."""

    def test_indexer_only_without_direct_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "path": "MyApp.tgz",
                        "target_roles": ["indexer"],
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                        },
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        msg = str(exc_info.value).lower()
        assert "run_playbook_after_restart" in msg
        assert "cluster manager" in msg or "direct" in msg

    def test_direct_indexer_allowed(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "path": "MyApp.tgz",
                        "target_roles": ["indexer"],
                        "deployment_target": "direct",
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                        },
                    }
                ]
            },
        }
        result = validate_config(config)
        assert result.splunk_app_deployment.apps[0]["customizations"]["run_playbook_after_restart"]

    def test_search_head_target_allowed(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {"name": "sh1", "roles": ["search_head"]},
                {"name": "idx1", "roles": ["indexer"]},
            ],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "path": "MyApp.tgz",
                        "target_roles": ["search_head"],
                        "customizations": {
                            "run_playbook_after_restart": "ansible/apps_playbooks/example.yml",
                        },
                    }
                ]
            },
        }
        result = validate_config(config)
        assert "search_head" in result.splunk_app_deployment.apps[0]["target_roles"]

    def test_empty_run_playbook_after_restart_raises(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
            "splunk_app_deployment": {
                "apps": [
                    {
                        "name": "MyApp",
                        "source": "local",
                        "path": "MyApp.tgz",
                        "target_roles": ["indexer"],
                        "deployment_target": "direct",
                        "customizations": {"run_playbook_after_restart": "  "},
                    }
                ]
            },
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "run_playbook_after_restart" in str(exc_info.value).lower()


class TestSchemaOwnedTypes:
    """SPA/Splunk-owned closed sets and identifier syntax; cloud offerings stay open."""

    def _host(self, **overrides):
        host = {"name": "idx1", "roles": ["indexer"]}
        host.update(overrides)
        return {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [host],
        }

    def test_declared_orphans_and_future_volume_type_accepted(self):
        config = self._host()
        config["splunk_defaults"] = {
            "splunk_user": "splunksvc",
            "splunk_group": "splunksvc",
        }
        config["terraform"] = {
            "aws": {
                "ssh_username": "ubuntu",
                "root_volume_type": "io2",
            }
        }
        result = validate_config(config)
        assert result.splunk_defaults.splunk_user == "splunksvc"
        assert result.splunk_defaults.splunk_group == "splunksvc"
        assert result.terraform.aws.ssh_username == "ubuntu"
        assert result.terraform.aws.root_volume_type == "io2"

        config["terraform"]["aws"]["root_volume_type"] = "gp99-future"
        result = validate_config(config)
        assert result.terraform.aws.root_volume_type == "gp99-future"

    def test_invalid_update_mode_rejected(self):
        config = self._host()
        config["splunk_app_deployment"] = {"update_mode": "overwrite"}
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        text = str(exc_info.value).lower()
        assert "update_mode" in text
        assert "clean" in text or "merge" in text

    def test_invalid_idxc_site_rf_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_idxclusters": [
                {"idxc_name": "idxc1", "idxc_site_rf": "2"}
            ],
            "splunk_hosts": [
                {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                {"name": "idx1", "roles": ["indexer"], "idxcluster": "idxc1"},
                {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
            ],
        }
        with pytest.raises(ConfigValidationError):
            validate_config(config)

        config["splunk_idxclusters"][0]["idxc_site_rf"] = "origin:2, total:3"
        result = validate_config(config)
        assert result.splunk_idxclusters[0].idxc_site_rf == "origin:2, total:3"

    def test_invalid_host_site_rejected(self):
        config = self._host(site="east")
        with pytest.raises(ConfigValidationError):
            validate_config(config)
        result = validate_config(self._host(site="site1"))
        assert result.splunk_hosts[0].site == "site1"

    def test_invalid_host_architecture_rejected(self):
        config = self._host(splunk_architecture="ppc64")
        with pytest.raises(ConfigValidationError):
            validate_config(config)
        result = validate_config(self._host(splunk_architecture="arm64"))
        assert result.splunk_hosts[0].splunk_architecture == "arm64"

    def test_splunk_build_pattern_on_defaults_env_and_host(self):
        """splunk_build is omit-safe and must be twelve lowercase hex characters."""
        from spa.catalog import schema_key_details

        schema = schema_key_details()
        for path in (
            "splunk_defaults.splunk_build",
            "splunk_environments[].splunk_build",
            "splunk_hosts[].splunk_build",
        ):
            assert schema[path]["constraints"]["pattern"] == r"^[0-9a-f]{12}$"
            assert schema[path].get("required") is False

        config = self._host()
        config["splunk_defaults"] = {"splunk_build": "b07ce3b48d58"}
        result = validate_config(config)
        assert result.splunk_defaults.splunk_build == "b07ce3b48d58"

        config["splunk_defaults"]["splunk_build"] = "B07CE3B48D58"
        with pytest.raises(ConfigValidationError):
            validate_config(config)
        config["splunk_defaults"]["splunk_build"] = "short"
        with pytest.raises(ConfigValidationError):
            validate_config(config)

        env_config = self._host()
        env_config["splunk_environments"] = [
            {"splunk_env_name": "lab", "splunk_build": "abcdef012345"}
        ]
        env_result = validate_config(env_config)
        assert env_result.splunk_environments[0].splunk_build == "abcdef012345"

        host_result = validate_config(self._host(splunk_build="aaaaaaaaaaaa"))
        assert host_result.splunk_hosts[0].splunk_build == "aaaaaaaaaaaa"

    def test_splunk_channel_omit_safe_ga_beta_daily(self):
        """splunk_channel is ga|beta|daily, omit-safe, default ga."""
        from spa.catalog import schema_key_details

        schema = schema_key_details()
        for path in (
            "splunk_defaults.splunk_channel",
            "splunk_environments[].splunk_channel",
            "splunk_hosts[].splunk_channel",
        ):
            assert schema[path].get("required") is False
            allowed = schema[path].get("allowed") or []
            assert set(allowed) == {"ga", "beta", "daily"}

        config = self._host()
        result = validate_config(config)
        assert getattr(result.splunk_defaults, "splunk_channel", None) in (None, "ga")

        config["splunk_defaults"] = {"splunk_channel": "beta"}
        beta = validate_config(config)
        assert beta.splunk_defaults.splunk_channel == "beta"

        config["splunk_defaults"]["splunk_channel"] = "nightly"
        with pytest.raises(ConfigValidationError):
            validate_config(config)

        env_config = self._host()
        env_config["splunk_environments"] = [
            {"splunk_env_name": "lab", "splunk_channel": "daily"}
        ]
        env_result = validate_config(env_config)
        assert env_result.splunk_environments[0].splunk_channel == "daily"

        host_result = validate_config(self._host(splunk_channel="ga"))
        assert host_result.splunk_hosts[0].splunk_channel == "ga"

    def test_universal_forwarder_windows_still_validates_splunk_download(self):
        """Windows UF still reads splunk_download; that key path remains valid."""
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_defaults": {
                "splunk_download": {"splunk": False, "splunkforwarder": True},
            },
            "splunk_hosts": [
                {"name": "ufwin1", "roles": ["universal_forwarder_windows"]},
            ],
        }
        result = validate_config(config)
        assert result.splunk_defaults.splunk_download.splunkforwarder is True
        assert result.splunk_hosts[0].roles[0].value == "universal_forwarder_windows"


def _aws_config(**aws):
    return {
        "plugin": "splunk-platform-automator",
        "terraform": {"aws": aws},
        "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
    }


_AWS_EXTRA_VOLUME = {
    "device_name": "/dev/xvdb",
    "volume_size": 100,
    "mount": "/splunkdata/hot",
}


class TestTerraformAwsAdditionalVolumes:
    """terraform.aws.additional_volumes: attach fields plus schema-only mount/filesystem."""

    def test_additional_volumes_accepts_required_fields(self):
        result = validate_config(_aws_config(additional_volumes=[_AWS_EXTRA_VOLUME]))
        vols = result.terraform.aws.additional_volumes
        assert len(vols) == 1
        assert vols[0].device_name == "/dev/xvdb"
        assert vols[0].volume_size == 100
        assert vols[0].mount == "/splunkdata/hot"

    def test_additional_volumes_omitted_filesystem_stays_none(self):
        result = validate_config(_aws_config(additional_volumes=[_AWS_EXTRA_VOLUME]))
        assert result.terraform.aws.additional_volumes[0].filesystem is None
        assert result.terraform.aws.additional_volumes[0].volume_type is None
        assert result.terraform.aws.additional_volumes[0].encrypted is None
        assert result.terraform.aws.additional_volumes[0].delete_on_termination is None

    def test_additional_volumes_accepts_optional_attach_fields(self):
        result = validate_config(
            _aws_config(
                additional_volumes=[
                    {
                        **_AWS_EXTRA_VOLUME,
                        "volume_type": "gp3",
                        "encrypted": True,
                        "delete_on_termination": False,
                    }
                ]
            )
        )
        vol = result.terraform.aws.additional_volumes[0]
        assert vol.volume_type == "gp3"
        assert vol.encrypted is True
        assert vol.delete_on_termination is False

    def test_additional_volumes_per_host_override(self):
        host_volume = {
            "device_name": "/dev/xvdc",
            "volume_size": 50,
            "mount": "/splunkdata/cold",
        }
        config = {
            "plugin": "splunk-platform-automator",
            "terraform": {"aws": {"additional_volumes": [_AWS_EXTRA_VOLUME]}},
            "splunk_hosts": [
                {
                    "name": "idx1",
                    "roles": ["indexer"],
                    "terraform": {"aws": {"additional_volumes": [host_volume]}},
                }
            ],
        }
        result = validate_config(config)
        global_vols = result.terraform.aws.additional_volumes
        host_vols = result.splunk_hosts[0].terraform.aws.additional_volumes
        assert global_vols[0].mount == "/splunkdata/hot"
        assert host_vols[0].device_name == "/dev/xvdc"
        assert host_vols[0].volume_size == 50
        assert host_vols[0].mount == "/splunkdata/cold"

    def test_additional_volumes_item_rejects_missing_required_fields(self):
        with pytest.raises(ConfigValidationError, match="device_name"):
            validate_config(
                _aws_config(
                    additional_volumes=[{"volume_size": 100, "mount": "/splunkdata/hot"}]
                )
            )
        with pytest.raises(ConfigValidationError, match="volume_size"):
            validate_config(
                _aws_config(
                    additional_volumes=[{"device_name": "/dev/xvdb", "mount": "/splunkdata/hot"}]
                )
            )
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _aws_config(
                    additional_volumes=[{"device_name": "/dev/xvdb", "volume_size": 100}]
                )
            )

    def test_additional_volumes_rejects_volume_size_below_8(self):
        with pytest.raises(ConfigValidationError, match="volume_size"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 7,
                            "mount": "/splunkdata/hot",
                        }
                    ]
                )
            )

    def test_additional_volumes_item_rejects_unknown_key(self):
        with pytest.raises(ConfigValidationError, match="mountpoint"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 100,
                            "mount": "/splunkdata/hot",
                            "mountpoint": "/splunkdata/hot",
                        }
                    ]
                )
            )

    def test_additional_volumes_rejects_relative_or_root_mount(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 100,
                            "mount": "splunkdata/hot",
                        }
                    ]
                )
            )
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 100,
                            "mount": "/",
                        }
                    ]
                )
            )

    def test_additional_volumes_rejects_duplicate_mount_or_device_name(self):
        with pytest.raises(ConfigValidationError, match="mount"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 100,
                            "mount": "/splunkdata/hot",
                        },
                        {
                            "device_name": "/dev/xvdc",
                            "volume_size": 50,
                            "mount": "/splunkdata/hot",
                        },
                    ]
                )
            )
        with pytest.raises(ConfigValidationError, match="device_name"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 100,
                            "mount": "/splunkdata/hot",
                        },
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 50,
                            "mount": "/splunkdata/cold",
                        },
                    ]
                )
            )

    def test_additional_volumes_rejects_root_device_name(self):
        with pytest.raises(ConfigValidationError, match="device_name"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/sda1",
                            "volume_size": 100,
                            "mount": "/splunkdata/hot",
                        }
                    ]
                )
            )
        with pytest.raises(ConfigValidationError, match="device_name"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvda",
                            "volume_size": 100,
                            "mount": "/splunkdata/hot",
                        }
                    ]
                )
            )

    def test_additional_volumes_rejects_filesystem_outside_xfs_ext4(self):
        with pytest.raises(ConfigValidationError, match="filesystem"):
            validate_config(
                _aws_config(
                    additional_volumes=[
                        {
                            "device_name": "/dev/xvdb",
                            "volume_size": 100,
                            "mount": "/splunkdata/hot",
                            "filesystem": "btrfs",
                        }
                    ]
                )
            )
        result = validate_config(
            _aws_config(
                additional_volumes=[
                    {
                        "device_name": "/dev/xvdb",
                        "volume_size": 100,
                        "mount": "/splunkdata/hot",
                        "filesystem": "ext4",
                    }
                ]
            )
        )
        assert result.terraform.aws.additional_volumes[0].filesystem == "ext4"


class TestTerraformAwsUnknownKeys:
    """terraform.aws holds only known keys. A misspelled key such as ami must not pass silently."""

    def test_unknown_key_under_terraform_aws_is_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "terraform": {"aws": {"region": "eu-central-1", "ami": "ami-016793dd57ccbf03f"}},
            "splunk_hosts": [{"name": "shidx", "roles": ["indexer", "search_head"]}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        assert "ami" in str(exc_info.value)

    def test_known_terraform_aws_keys_are_still_accepted(self):
        config = {
            "plugin": "splunk-platform-automator",
            "terraform": {"aws": {"region": "eu-central-1", "ami_id": "ami-016793dd57ccbf03f"}},
            "splunk_hosts": [{"name": "shidx", "roles": ["indexer", "search_head"]}],
        }
        validate_config(config)


class TestDeprecatedAwsBlock:
    """A top-level or per-host aws key is rejected. terraform.aws stays valid."""

    def test_top_level_aws_is_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "aws": {"region": "eu-central-1"},
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        text = str(exc_info.value)
        assert "The aws block is deprecated and has been replaced by terraform.aws." in text

    def test_deprecated_aws_is_reported_when_the_admin_password_is_missing(self):
        config = {
            "plugin": "splunk-platform-automator",
            "aws": {"region": "eu-central-1"},
            "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            _schema_validate(config)
        text = str(exc_info.value)
        assert "The aws block is deprecated and has been replaced by terraform.aws." in text

    def test_host_aws_is_rejected(self):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": [
                {
                    "name": "idx1",
                    "roles": ["indexer"],
                    "aws": {"instance_type": "t3.medium"},
                }
            ],
        }
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(config)
        text = str(exc_info.value)
        assert "The aws block is deprecated and has been replaced by terraform.aws." in text
        assert "splunk_hosts -> 0" in text

    def test_terraform_aws_is_accepted(self):
        config = {
            "plugin": "splunk-platform-automator",
            "terraform": {"aws": {"region": "eu-central-1"}},
            "splunk_hosts": [
                {
                    "name": "idx1",
                    "roles": ["indexer"],
                    "terraform": {"aws": {"instance_type": "t3.medium"}},
                }
            ],
        }
        result = validate_config(config)
        assert result.terraform.aws.region == "eu-central-1"
        assert result.splunk_hosts[0].terraform.aws.instance_type == "t3.medium"

    def test_inventory_plugin_documents_only_the_plugin_option(self):
        plugin = os.path.join(
            os.path.dirname(__file__),
            "..",
            "ansible",
            "plugins",
            "inventory",
            "splunk-platform-automator.py",
        )
        text = open(plugin, encoding="utf-8").read()
        start = text.index("DOCUMENTATION = r'''") + len("DOCUMENTATION = r'''")
        documentation = text[start:text.index("'''", start)]
        import yaml
        parsed = yaml.safe_load(documentation)
        assert list(parsed["options"]) == ["plugin"]


_HEC_O11Y_TOKEN = "{{ lookup('env', 'SPLUNK_HEC_O11Y_TOKEN') }}"
_HEC_ITSI_TOKEN = "{{ lookup('env', 'SPLUNK_HEC_ITSI_TOKEN') }}"


def _hec_o11y_row(**overrides):
    row = {
        "hec_name": "o11y",
        "inputs": {
            "o11y_alerts": {
                "token": _HEC_O11Y_TOKEN,
                "index": "o11y_alerts",
                "indexes": "o11y_alerts",
            },
            "itsi_events": {
                "token": _HEC_ITSI_TOKEN,
                "index": "itsi_tracked_alerts",
                "indexes": "itsi_tracked_alerts,itsi_notable_audit",
            },
        },
    }
    row.update(overrides)
    return row


class TestHecConfig:
    """Top-level splunk_hec identity list and host hec pointer."""

    def test_omitting_splunk_hec_is_valid(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
            }
        )
        assert not result.splunk_hec

    def test_valid_document_with_lookup_tokens(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [_hec_o11y_row()],
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
            }
        )
        assert result.splunk_hec[0].hec_name == "o11y"
        assert result.splunk_hosts[0].hec == "o11y"
        assert "o11y_alerts" in result.splunk_hec[0].inputs
        assert "itsi_events" in result.splunk_hec[0].inputs

    def test_unknown_hec_name_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row()],
                    "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "missing"}],
                }
            )
        assert "missing" in str(exc_info.value)
        assert "splunk_hec" in str(exc_info.value)

    def test_hec_on_universal_forwarder_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row()],
                    "splunk_hosts": [
                        {"name": "uf1", "roles": ["universal_forwarder"], "hec": "o11y"}
                    ],
                }
            )
        assert "hec" in str(exc_info.value).lower()
        assert "universal_forwarder" in str(exc_info.value)

    def test_hec_list_on_host_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row(), _hec_o11y_row(hec_name="syslog")],
                    "splunk_hosts": [
                        {"name": "idx1", "roles": ["indexer"], "hec": ["o11y", "syslog"]}
                    ],
                }
            )
        assert "hec" in str(exc_info.value).lower()

    def test_two_inputs_in_one_row_are_accepted(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [_hec_o11y_row()],
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
            }
        )
        assert set(result.splunk_hec[0].inputs) == {"o11y_alerts", "itsi_events"}

    def test_empty_inputs_on_a_referenced_row_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [{"hec_name": "o11y", "inputs": {}}],
                    "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
                }
            )
        assert "inputs" in str(exc_info.value).lower()

    def test_empty_inputs_on_an_unreferenced_row_is_valid(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [{"hec_name": "o11y"}],
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
            }
        )
        assert result.splunk_hec[0].hec_name == "o11y"

    def test_mixed_hec_names_in_one_idxcluster_are_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row(), _hec_o11y_row(hec_name="syslog")],
                    "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
                    "splunk_hosts": [
                        {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                        {
                            "name": "idx1",
                            "roles": ["indexer"],
                            "idxcluster": "idxc1",
                            "hec": "o11y",
                        },
                        {
                            "name": "idx2",
                            "roles": ["indexer"],
                            "idxcluster": "idxc1",
                            "hec": "syslog",
                        },
                    ],
                }
            )
        text = str(exc_info.value)
        assert "idxc1" in text
        assert "hec" in text.lower()

    def test_partial_hec_opt_in_inside_one_idxcluster_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row()],
                    "splunk_idxclusters": [{"idxc_name": "idxc1", "idxc_password": "secret"}],
                    "splunk_hosts": [
                        {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
                        {
                            "name": "idx1",
                            "roles": ["indexer"],
                            "idxcluster": "idxc1",
                            "hec": "o11y",
                        },
                        {"name": "idx2", "roles": ["indexer"], "idxcluster": "idxc1"},
                    ],
                }
            )
        text = str(exc_info.value)
        assert "idxc1" in text
        assert "idx2" in text
        assert "hec" in text.lower()

    def test_partial_hec_opt_in_inside_one_shcluster_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row()],
                    "splunk_shclusters": [{"shc_name": "shc1", "shc_password": "secret"}],
                    "splunk_hosts": [
                        {"name": "dep", "roles": ["deployer"], "shcluster": "shc1"},
                        {
                            "name": "sh1",
                            "roles": ["search_head"],
                            "shcluster": "shc1",
                            "hec": "o11y",
                        },
                        {"name": "sh2", "roles": ["search_head"], "shcluster": "shc1"},
                        {"name": "sh3", "roles": ["search_head"], "shcluster": "shc1"},
                    ],
                }
            )
        text = str(exc_info.value)
        assert "shc1" in text
        assert "sh2" in text
        assert "hec" in text.lower()

    def test_omitting_http_is_valid(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [_hec_o11y_row()],
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
            }
        )
        assert result.splunk_hec[0].http is None

    def test_extra_spec_keys_are_accepted(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [
                    _hec_o11y_row(
                        http={"port": 8088, "serverCert": "/opt/splunk/etc/auth/server.pem"},
                        inputs={
                            "o11y_alerts": {
                                "token": _HEC_O11Y_TOKEN,
                                "index": "o11y_alerts",
                                "useACK": True,
                            }
                        },
                    )
                ],
                "splunk_hosts": [{"name": "hf1", "roles": ["heavy_forwarder"], "hec": "o11y"}],
            }
        )
        dumped = result.splunk_hec[0].model_dump()
        assert dumped["http"]["serverCert"] == "/opt/splunk/etc/auth/server.pem"
        assert dumped["inputs"]["o11y_alerts"]["useACK"] is True

    def test_http_port_must_be_an_int(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [_hec_o11y_row(http={"port": "abc"})],
                    "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
                }
            )
        assert "port" in str(exc_info.value).lower()

    def test_omitting_token_is_valid(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [
                    {
                        "hec_name": "o11y",
                        "inputs": {"o11y_alerts": {"index": "o11y_alerts"}},
                    }
                ],
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
            }
        )
        assert result.splunk_hec[0].inputs["o11y_alerts"].token is None

    def test_missing_index_is_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                {
                    "plugin": "splunk-platform-automator",
                    "splunk_hec": [
                        {
                            "hec_name": "o11y",
                            "inputs": {"o11y_alerts": {"token": _HEC_O11Y_TOKEN}},
                        }
                    ],
                    "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
                }
            )
        assert "index" in str(exc_info.value)

    def test_omitting_indexes_is_valid(self):
        result = validate_config(
            {
                "plugin": "splunk-platform-automator",
                "splunk_hec": [
                    {
                        "hec_name": "o11y",
                        "inputs": {"o11y_alerts": {"index": "o11y_alerts"}},
                    }
                ],
                "splunk_hosts": [{"name": "idx1", "roles": ["indexer"], "hec": "o11y"}],
            }
        )
        assert result.splunk_hec[0].inputs["o11y_alerts"].indexes is None

    @staticmethod
    def _two_indexers(ds: bool, syslog_infix=None):
        syslog = _hec_o11y_row(hec_name="syslog")
        if syslog_infix:
            syslog["app_infix"] = syslog_infix
        hosts = [
            {"name": "idx1", "roles": ["indexer"], "hec": "o11y"},
            {"name": "idx2", "roles": ["indexer"], "hec": "syslog"},
        ]
        if ds:
            hosts.insert(0, {"name": "ds", "roles": ["deployment_server"]})
        return {
            "plugin": "splunk-platform-automator",
            "splunk_hec": [_hec_o11y_row(), syslog],
            "splunk_hosts": hosts,
        }

    def test_two_hec_names_sharing_one_ds_app_name_are_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._two_indexers(ds=True))
        text = str(exc_info.value)
        assert "_idx_hec_inputs" in text
        assert "o11y" in text and "syslog" in text
        assert "app_infix" in text

    def test_app_infix_collision_with_role_default_is_rejected_under_ds(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._two_indexers(ds=True, syslog_infix="idx"))
        assert "_idx_hec_inputs" in str(exc_info.value)

    def test_distinct_app_infix_avoids_ds_app_name_collision(self):
        result = validate_config(self._two_indexers(ds=True, syslog_infix="syslog"))
        assert {row.hec_name for row in result.splunk_hec} == {"o11y", "syslog"}

    def test_two_hec_names_sharing_one_app_name_without_ds_are_valid(self):
        result = validate_config(self._two_indexers(ds=False))
        assert {host.hec for host in result.splunk_hosts} == {"o11y", "syslog"}

    def test_clustered_peers_are_not_ds_clients_for_hec_app_names(self):
        config = self._two_indexers(ds=True)
        config["splunk_idxclusters"] = [{"idxc_name": "idxc1", "idxc_password": "secret"}]
        config["splunk_hosts"] = [
            {"name": "ds", "roles": ["deployment_server"]},
            {"name": "cm", "roles": ["cluster_manager"], "idxcluster": "idxc1"},
            {"list": ["idx1", "idx3"], "roles": ["indexer"], "idxcluster": "idxc1", "hec": "o11y"},
            {"name": "idx2", "roles": ["indexer"], "hec": "syslog"},
        ]
        result = validate_config(config)
        assert {host.hec for host in result.splunk_hosts if host.hec} == {"o11y", "syslog"}


class TestInstallRequiredPackages:
    """os.install_required_packages is omit-safe true; reserved names are schema-gated."""

    def _config(self, os=None, hosts=None, defaults=None):
        config = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": hosts or [{"name": "idx1", "roles": ["indexer"]}],
        }
        if os is not None:
            config["os"] = os
        if defaults is not None:
            config["splunk_defaults"] = defaults
        return config

    def test_omitted_flag_stays_unset_and_rejects_reserved_names(self):
        result = validate_config(self._config())
        assert result.os is None or result.os.install_required_packages is None
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._config(os={"packages": ["acl", "polkit"]}))
        msg = str(exc_info.value)
        assert "acl" in msg
        assert "polkit" in msg
        assert "spa config set os.packages '[]' --yes" in msg
        assert "spa config set os.install_required_packages false --yes" in msg

    def test_explicit_true_rejects_reserved_names_and_keeps_extras(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    os={
                        "install_required_packages": True,
                        "packages": ["vim", "policykit-1"],
                    }
                )
            )
        msg = str(exc_info.value)
        assert "policykit-1" in msg
        assert "spa config set os.packages '[\"vim\"]' --yes" in msg
        assert "spa config set os.install_required_packages false --yes" in msg

    def test_per_host_reserved_names_rejected_when_flag_on(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    hosts=[
                        {
                            "name": "idx1",
                            "roles": ["indexer"],
                            "os": {"packages": ["polkitd", "pkexec", "sysstat"]},
                        }
                    ]
                )
            )
        msg = str(exc_info.value)
        assert "polkitd" in msg
        assert "pkexec" in msg
        assert (
            "spa config set 'splunk_hosts[name=idx1].os.packages' '[\"sysstat\"]' --yes"
            in msg
        )
        assert "spa config set os.install_required_packages false --yes" in msg

        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    hosts=[
                        {
                            "list": ["uf1", "uf2"],
                            "roles": ["universal_forwarder"],
                            "os": {"packages": ["acl", "sysstat"]},
                        }
                    ]
                )
            )
        msg = str(exc_info.value)
        assert "splunk_hosts[]" not in msg
        assert "uf1, uf2" in msg
        assert "spa config merge --file FILE.yml --yes" in msg
        assert "spa config set os.install_required_packages false --yes" in msg

    def test_reserved_names_allowed_when_flag_off(self):
        result = validate_config(
            self._config(
                os={
                    "install_required_packages": False,
                    "packages": ["acl", "polkit", "policykit-1", "polkitd", "pkexec"],
                }
            )
        )
        assert result.os.install_required_packages is False
        assert result.os.packages == [
            "acl",
            "polkit",
            "policykit-1",
            "polkitd",
            "pkexec",
        ]

    def test_per_host_override_wins(self):
        result = validate_config(
            self._config(
                os={"packages": ["sysstat"]},
                hosts=[
                    {
                        "name": "uf1",
                        "roles": ["universal_forwarder"],
                        "os": {
                            "install_required_packages": False,
                            "packages": ["acl", "polkit"],
                        },
                    }
                ],
            )
        )
        assert result.splunk_hosts[0].os.install_required_packages is False
        assert result.splunk_hosts[0].os.packages == ["acl", "polkit"]

        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    os={
                        "install_required_packages": False,
                        "packages": ["acl", "polkit"],
                    },
                    hosts=[
                        {
                            "name": "idx1",
                            "roles": ["indexer"],
                            "os": {
                                "install_required_packages": True,
                                "packages": ["polkit"],
                            },
                        }
                    ],
                )
            )
        msg = str(exc_info.value)
        assert "polkit" in msg
        assert "splunk_hosts[name=idx1].os.packages" in msg

    def test_policykit_names_rejected_when_use_policykit_false(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    os={"packages": ["polkit"]},
                    defaults={"splunk_use_policykit": False},
                )
            )
        assert "polkit" in str(exc_info.value)


class TestCupConfig:
    """Nested cup: at root and under splunk_hosts[].cup. Issue 62."""

    def _config(self, *, cup=None, hosts=None, **extra):
        data = {
            "plugin": "splunk-platform-automator",
            "splunk_hosts": hosts
            or [{"name": "sh1", "roles": ["search_head"]}],
        }
        if cup is not None:
            data["cup"] = cup
        data.update(extra)
        return data

    def test_defaults_when_cup_omitted(self):
        from spa.cup import cup_is_selected, resolve_cup

        result = validate_config(self._config())
        assert result.cup is None
        assert result.splunk_hosts[0].cup is None
        resolved = resolve_cup(None, None)
        assert resolved == {
            "connect": False,
            "user": "admin",
            "token_expire": 999,
            "insecure": True,
            "name_prefix": "spa",
        }
        assert cup_is_selected(["search_head"], resolved) is False

    def test_pydantic_accepts_connect_true_without_cup_binary(self, monkeypatch):
        monkeypatch.setattr("shutil.which", lambda name, **_kw: None)
        result = validate_config(self._config(cup={"connect": True}))
        assert result.cup.connect is True

    def test_omitted_host_key_is_none_so_root_can_inherit(self):
        result = validate_config(
            self._config(
                cup={
                    "connect": True,
                    "user": "ops",
                    "token_expire": 30,
                    "insecure": False,
                    "name_prefix": "lab",
                },
                hosts=[
                    {
                        "name": "sh1",
                        "roles": ["search_head"],
                        "cup": {"user": "cup_reader"},
                    }
                ],
            )
        )
        assert result.splunk_hosts[0].cup.user == "cup_reader"
        assert result.splunk_hosts[0].cup.connect is None
        assert result.splunk_hosts[0].cup.token_expire is None
        assert result.splunk_hosts[0].cup.insecure is None
        assert result.splunk_hosts[0].cup.name_prefix is None
        assert result.cup.token_expire == 30

    def test_host_user_override_still_inherits_other_root_keys(self):
        from spa.cup import resolve_cup

        root = {
            "connect": True,
            "user": "ops",
            "token_expire": 30,
            "insecure": False,
            "name_prefix": "lab",
        }
        resolved = resolve_cup(root, {"user": "cup_reader"})
        assert resolved["user"] == "cup_reader"
        assert resolved["connect"] is True
        assert resolved["token_expire"] == 30
        assert resolved["insecure"] is False
        assert resolved["name_prefix"] == "lab"

    @pytest.mark.parametrize(
        "key, host_value, root_value",
        [
            ("connect", True, False),
            ("user", "cup_reader", "admin"),
            ("token_expire", 7, 999),
            ("insecure", False, True),
            ("name_prefix", "lab", "spa"),
        ],
    )
    def test_host_key_overrides_root(self, key, host_value, root_value):
        from spa.cup import resolve_cup

        resolved = resolve_cup({key: root_value}, {key: host_value})
        assert resolved[key] == host_value

    def test_global_connect_skips_universal_forwarder(self):
        from spa.cup import cup_is_selected, resolve_cup

        validate_config(
            self._config(
                cup={"connect": True},
                hosts=[
                    {"name": "sh1", "roles": ["search_head"]},
                    {"name": "uf1", "roles": ["universal_forwarder"]},
                ],
            )
        )
        resolved = resolve_cup({"connect": True}, None)
        assert cup_is_selected(["search_head"], resolved) is True
        assert cup_is_selected(["universal_forwarder"], resolved) is False
        assert cup_is_selected(["universal_forwarder_windows"], resolved) is False
        assert cup_is_selected(["ldap_server"], resolved) is False

    @pytest.mark.parametrize(
        "role",
        ["universal_forwarder", "universal_forwarder_windows", "ldap_server"],
    )
    def test_host_cup_rejected_on_forbidden_role(self, role):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    hosts=[
                        {
                            "name": "h1",
                            "roles": [role],
                            "cup": {"connect": False},
                        }
                    ]
                )
            )
        text = str(exc_info.value)
        assert "cup" in text.lower()
        assert role in text

    def test_extra_cup_key_forbidden_at_root_and_host(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._config(cup={"connect": False, "rotate_days": 7}))
        assert "rotate_days" in str(exc_info.value)
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(
                self._config(
                    hosts=[
                        {
                            "name": "sh1",
                            "roles": ["search_head"],
                            "cup": {"port": 8089},
                        }
                    ]
                )
            )
        assert "port" in str(exc_info.value)

    def test_token_expire_below_one_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._config(cup={"token_expire": 0}))
        assert "token_expire" in str(exc_info.value).lower()

    def test_empty_user_rejected(self):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._config(cup={"user": ""}))
        assert "user" in str(exc_info.value).lower()

    @pytest.mark.parametrize("name_prefix", [" spa", "-spa", "spa lab"])
    def test_invalid_name_prefix_rejected(self, name_prefix):
        with pytest.raises(ConfigValidationError) as exc_info:
            validate_config(self._config(cup={"name_prefix": name_prefix}))
        assert "name_prefix" in str(exc_info.value).lower()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
