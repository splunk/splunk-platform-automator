"""Local tests for live-deployment compose (topology × provider × suite hook)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from deployment_compose import (
    ComposeError,
    compose_deployment_config,
    load_suite,
)
from deployment_provider import ProviderHookError, ami_identity_from_payload

pytestmark = pytest.mark.local

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEPLOYMENT_ROOT = PROJECT_ROOT / "tests" / "deployment"

RESERVED_OS_PACKAGES = {"acl", "polkit", "policykit-1", "polkitd", "pkexec"}

MOCK_AMIS = {
    "ubuntu": {"ami_id": "ami-0aa11bb22cc33dd01", "suggested_ssh_username": "ubuntu"},
    "rhel": {"ami_id": "ami-0aa11bb22cc33dd02", "suggested_ssh_username": "ec2-user"},
    "amazon_linux": {
        "ami_id": "ami-0aa11bb22cc33dd03",
        "suggested_ssh_username": "ec2-user",
    },
    "debian": {"ami_id": "ami-0aa11bb22cc33dd04", "suggested_ssh_username": "admin"},
}

AWS_EXTRA_VOLUMES = [
    {"device_name": "/dev/xvdb", "volume_size": 8, "mount": "/splunkdata/hot"},
    {
        "device_name": "/dev/xvdc",
        "volume_size": 8,
        "mount": "/splunkdata/cold",
        "filesystem": "ext4",
    },
]
CCM_EBS_STORAGE = {
    "ebs_count": 2,
    "ebs_size": 50,
    "volumes": [
        {"mount": "/splunkdata/hot"},
        {"mount": "/splunkdata/cold", "filesystem": "ext4"},
    ],
}
INDEXER_VOLUMES = {
    "hot": {"path": "/splunkdata/hot", "maxVolumeDataSizeMB": 4096},
    "cold": {"path": "/splunkdata/cold"},
}
VOLUME_DEFAULTS = {
    "VolumeDataSize_Free_MB": 1024,
    "homePath": "hot",
    "coldPath": "cold",
}


def _ami_resolver(os_key: str, region: str) -> dict:
    assert region == "eu-central-1"
    return dict(MOCK_AMIS[os_key])


def _write_layout(root: Path) -> Path:
    tests_root = root / "tests"
    topo = tests_root / "deployment" / "topologies"
    prov = tests_root / "deployment" / "providers"
    suites = tests_root / "deployment" / "suites"
    for path in (topo, prov, suites):
        path.mkdir(parents=True)

    (topo / "lab.yml").write_text(
        "plugin: splunk-platform-automator\n"
        "general:\n"
        "  url_locale: en-US\n"
        "splunk_defaults:\n"
        "  splunk_admin_password: \"{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}\"\n"
        "splunk_app_deployment:\n"
        "  apps: []\n"
        "os:\n"
        "  set_hostname: true\n"
        "splunk_hosts:\n"
        "  - name: shidx\n"
        "    roles: [indexer, search_head]\n"
        "  - name: uf\n"
        "    roles: [universal_forwarder]\n",
        encoding="utf-8",
    )
    (prov / "aws.yml").write_text(
        "terraform:\n"
        "  aws:\n"
        "    region: eu-central-1\n"
        "    key_name: aws_key\n"
        "    instance_type: t3.2xlarge\n"
        "general:\n"
        "  url_locale: en-GB\n",
        encoding="utf-8",
    )
    (suites / "aws.yml").write_text(
        "provider: aws\n"
        "pytest_mark: aws\n"
        "topologies:\n"
        "  - id: lab\n"
        "    os: ubuntu\n"
                "    extra_ufs:\n"
                "      uf-rhel: rhel\n",
        encoding="utf-8",
    )
    return tests_root


def test_compose_merges_provider_first_topology_wins_then_aws_identity(tmp_path):
    tests_root = _write_layout(tmp_path)
    calls = []

    def resolver(os_key, region):
        calls.append(os_key)
        return _ami_resolver(os_key, region)

    composed = compose_deployment_config(
        tests_root,
        suite_id="aws",
        topology_id="lab",
        ami_resolver=resolver,
    )

    assert composed["plugin"] == "splunk-platform-automator"
    assert composed["schema_version"] == 1
    assert composed["general"]["url_locale"] == "en-US"
    assert composed["os"]["set_hostname"] is True
    assert "packages" not in composed.get("os", {})
    assert composed["splunk_app_deployment"] == {"apps": []}
    aws = composed["terraform"]["aws"]
    assert aws["region"] == "eu-central-1"
    assert aws["instance_type"] == "t3.2xlarge"
    assert aws["ami_id"] == MOCK_AMIS["ubuntu"]["ami_id"]
    assert aws["ssh_username"] == "ubuntu"
    names = [host["name"] for host in composed["splunk_hosts"]]
    assert names == ["shidx", "uf", "uf-rhel"]
    extra = composed["splunk_hosts"][2]
    assert extra["roles"] == ["universal_forwarder"]
    assert extra["terraform"]["aws"]["ami_id"] == MOCK_AMIS["rhel"]["ami_id"]
    assert extra["terraform"]["aws"]["ssh_username"] == "ec2-user"
    assert "packages" not in (extra.get("os") or {})
    assert sorted(set(calls)) == ["rhel", "ubuntu"]


def test_compose_rejects_provider_roots_on_topologies(tmp_path):
    tests_root = _write_layout(tmp_path)
    topo = tests_root / "deployment" / "topologies" / "lab.yml"
    data = yaml.safe_load(topo.read_text(encoding="utf-8"))
    data["terraform"] = {"aws": {"region": "us-east-1"}}
    topo.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ComposeError, match="must not contain terraform"):
        compose_deployment_config(
            tests_root,
            suite_id="aws",
            topology_id="lab",
            ami_resolver=_ami_resolver,
        )


def test_compose_rejects_hosts_on_provider_files(tmp_path):
    tests_root = _write_layout(tmp_path)
    prov = tests_root / "deployment" / "providers" / "aws.yml"
    data = yaml.safe_load(prov.read_text(encoding="utf-8"))
    data["splunk_hosts"] = [{"name": "stolen", "roles": ["indexer"]}]
    prov.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ComposeError, match="must not contain splunk_hosts"):
        compose_deployment_config(
            tests_root,
            suite_id="aws",
            topology_id="lab",
            ami_resolver=_ami_resolver,
        )


def test_aws_hook_uses_os_all_when_several_guests_are_needed(tmp_path, monkeypatch):
    tests_root = _write_layout(tmp_path)
    recorded = []

    def fake_latest_ami(*, os_key, region):
        recorded.append(os_key)
        assert region == "eu-central-1"
        if os_key == "all":
            return {
                "ok": True,
                "recommended_amis": {
                    key: {"ok": True, "item": value} for key, value in MOCK_AMIS.items()
                },
            }
        return {"ok": True, "item": MOCK_AMIS[os_key]}

    monkeypatch.setattr(
        "deployment_provider.fetch_latest_ami_payload", fake_latest_ami
    )
    compose_deployment_config(tests_root, suite_id="aws", topology_id="lab")
    assert recorded == ["all"]


def test_suite_instance_type_aws_writes_omit_leaves_default_ccm_rejects(tmp_path):
    tests_root = _write_layout(tmp_path)

    omitted = compose_deployment_config(
        tests_root,
        suite_id="aws",
        topology_id="lab",
        ami_resolver=_ami_resolver,
    )
    assert omitted["terraform"]["aws"]["instance_type"] == "t3.2xlarge"

    suites = tests_root / "deployment" / "suites" / "aws.yml"
    data = yaml.safe_load(suites.read_text(encoding="utf-8"))
    data["topologies"][0]["instance_type"] = "t3.small"
    suites.write_text(yaml.safe_dump(data), encoding="utf-8")

    written = compose_deployment_config(
        tests_root,
        suite_id="aws",
        topology_id="lab",
        ami_resolver=_ami_resolver,
    )
    assert written["terraform"]["aws"]["instance_type"] == "t3.small"
    extra = written["splunk_hosts"][2]
    assert extra["name"] == "uf-rhel"
    assert "instance_type" not in extra.get("terraform", {}).get("aws", {})

    (tests_root / "deployment" / "providers" / "ccm.yml").write_text(
        "ccm:\n  instance_type: c5a.4xlarge\n  disk_storage: 100\n",
        encoding="utf-8",
    )
    (tests_root / "deployment" / "suites" / "ccm.yml").write_text(
        "provider: ccm\n"
        "pytest_mark: aws\n"
        "topologies:\n"
        "  - id: lab\n"
        "    os: rhel\n"
        "    instance_type: t3.small\n",
        encoding="utf-8",
    )
    with pytest.raises(ProviderHookError, match="instance_type"):
        compose_deployment_config(
            tests_root,
            suite_id="ccm",
            topology_id="lab",
            os_resolver=_os_resolver,
        )


def test_suite_topology_alias_loads_named_yaml(tmp_path):
    tests_root = _write_layout(tmp_path)
    suites = tests_root / "deployment" / "suites" / "aws.yml"
    data = yaml.safe_load(suites.read_text(encoding="utf-8"))
    data["topologies"].append(
        {"id": "lab_rhel", "topology": "lab", "os": "rhel"}
    )
    suites.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    composed = compose_deployment_config(
        tests_root,
        suite_id="aws",
        topology_id="lab_rhel",
        ami_resolver=_ami_resolver,
    )
    aws = composed["terraform"]["aws"]
    assert aws["ami_id"] == MOCK_AMIS["rhel"]["ami_id"]
    assert aws["ssh_username"] == MOCK_AMIS["rhel"]["suggested_ssh_username"]
    names = [host["name"] for host in composed["splunk_hosts"]]
    assert names == ["shidx", "uf"]


def test_suite_topology_alias_rejects_nested_path(tmp_path):
    tests_root = _write_layout(tmp_path)
    suites = tests_root / "deployment" / "suites" / "aws.yml"
    data = yaml.safe_load(suites.read_text(encoding="utf-8"))
    data["topologies"][0]["topology"] = "../providers/aws"
    suites.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(ComposeError, match="invalid topology"):
        compose_deployment_config(
            tests_root,
            suite_id="aws",
            topology_id="lab",
            ami_resolver=_ami_resolver,
        )


def test_composed_aws_topologies_match_schema(tmp_path):
    plugin_dir = str(PROJECT_ROOT / "ansible" / "plugins" / "inventory")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    from schema import validate_config_file

    for topology_id in (
        "2idx_sh_ds_hf_uf",
        "cm_2idxc_3shc_ds",
        "single_node",
        "single_node_itsi",
        "2site_idxc_shc_mc_ds_sh_hf_uf_itsi_apps",
        "required_packages",
    ):
        composed = compose_deployment_config(
            PROJECT_ROOT / "tests",
            suite_id="aws",
            topology_id=topology_id,
            ami_resolver=_ami_resolver,
        )
        staged = tmp_path / ("%s.yml" % topology_id)
        staged.write_text(yaml.safe_dump(composed, sort_keys=False), encoding="utf-8")
        validate_config_file(str(staged))
        packages = (composed.get("os") or {}).get("packages") or []
        assert not RESERVED_OS_PACKAGES.intersection(packages)
        for host in composed.get("splunk_hosts") or []:
            host_packages = (host.get("os") or {}).get("packages") or []
            assert not RESERVED_OS_PACKAGES.intersection(host_packages)


def test_aws_single_node_itsi_compose_has_premium_app_and_java21():
    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="aws",
        topology_id="single_node_itsi",
        ami_resolver=_ami_resolver,
    )
    apps = (composed.get("splunk_app_deployment") or {}).get("apps") or []
    itsi_apps = [
        app
        for app in apps
        if isinstance(app, dict) and str(app.get("premium_app") or "").lower() == "itsi"
    ]
    assert len(itsi_apps) == 1
    assert itsi_apps[0]["app_id"] == 1841
    assert not any(
        str(app.get("premium_app") or "").lower() == "es" for app in apps if isinstance(app, dict)
    )
    licenses = composed["splunk_defaults"]["splunk_license_file"]
    if isinstance(licenses, str):
        licenses = [licenses]
    assert "Splunk_Enterprise.lic" in licenses
    assert "Splunk_ITSI.lic" in licenses
    hosts = composed.get("splunk_hosts") or []
    assert len(hosts) == 1
    host = hosts[0]
    assert host["name"] == "shidx"
    assert set(host["roles"]) == {"indexer", "search_head", "license_manager"}
    packages = (host.get("os") or {}).get("packages") or []
    assert "java-21-openjdk" in packages


def test_aws_suite_file_lists_six_topologies_and_os_map():
    suite = load_suite(DEPLOYMENT_ROOT, "aws")
    assert suite["provider"] == "aws"
    assert suite["pytest_mark"] == "aws"
    ids = [row["id"] for row in suite["topologies"]]
    assert ids == [
        "2idx_sh_ds_hf_uf",
        "cm_2idxc_3shc_ds",
        "single_node",
        "single_node_itsi",
        "2site_idxc_shc_mc_ds_sh_hf_uf_itsi_apps",
        "required_packages",
    ]
    by_id = {row["id"]: row for row in suite["topologies"]}
    assert by_id["2idx_sh_ds_hf_uf"]["os"] == "amazon_linux"
    assert by_id["2idx_sh_ds_hf_uf"]["extra_ufs"] == {
        "uf-ubuntu": "ubuntu",
        "uf-rhel": "rhel",
    }
    assert by_id["cm_2idxc_3shc_ds"]["os"] == "rhel"
    assert by_id["single_node"]["os"] == "rhel"
    assert by_id["single_node"]["additional_volumes"] == AWS_EXTRA_VOLUMES
    assert by_id["single_node_itsi"]["os"] == "rhel"
    assert by_id["2site_idxc_shc_mc_ds_sh_hf_uf_itsi_apps"]["os"] == "rhel"
    assert by_id["required_packages"]["os"] == "rhel"
    assert by_id["required_packages"]["instance_type"] == "t3.small"
    assert by_id["required_packages"]["extra_ufs"] == {
        "pkg-ubuntu": "ubuntu",
        "pkg-al": "amazon_linux",
        "pkg-debian": "debian",
    }
    assert "extra_ufs" not in by_id["single_node"]
    assert "extra_ufs" not in by_id["single_node_itsi"]
    assert "extra_ufs" not in by_id["2site_idxc_shc_mc_ds_sh_hf_uf_itsi_apps"]
    assert (DEPLOYMENT_ROOT / "topologies" / "single_node.yml").is_file()


def test_aws_required_packages_compose_includes_additional_volumes():
    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="aws",
        topology_id="required_packages",
        ami_resolver=_ami_resolver,
    )
    vols = ((composed.get("terraform") or {}).get("aws") or {}).get("additional_volumes")
    assert vols == AWS_EXTRA_VOLUMES
    other = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="aws",
        topology_id="single_node_itsi",
        ami_resolver=_ami_resolver,
    )
    assert not ((other.get("terraform") or {}).get("aws") or {}).get("additional_volumes")


def test_aws_single_node_compose_includes_extra_disks_and_indexer_volumes():
    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="aws",
        topology_id="single_node",
        ami_resolver=_ami_resolver,
    )
    vols = ((composed.get("terraform") or {}).get("aws") or {}).get("additional_volumes")
    assert vols == AWS_EXTRA_VOLUMES
    defaults = composed.get("splunk_defaults") or {}
    assert defaults.get("splunk_indexer_volumes") == INDEXER_VOLUMES
    assert defaults.get("splunk_volume_defaults") == VOLUME_DEFAULTS
    hosts = composed.get("splunk_hosts") or []
    assert len(hosts) == 1
    assert set(hosts[0]["roles"]) == {"indexer", "search_head"}


def test_live_topologies_are_provider_free_and_aws_provider_has_no_ami():
    forbidden = ("terraform", "ccm", "virtualbox", "aws")
    for path in sorted((DEPLOYMENT_ROOT / "topologies").glob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        present = [key for key in forbidden if data.get(key)]
        assert not present, "%s must not contain %s" % (path.name, ", ".join(present))
    provider = yaml.safe_load(
        (DEPLOYMENT_ROOT / "providers" / "aws.yml").read_text(encoding="utf-8")
    )
    aws = (provider.get("terraform") or {}).get("aws") or {}
    assert "ami_id" not in aws
    assert "ssh_username" not in aws


def test_ami_identity_reads_items_when_rhel_omits_item():
    payload = {
        "ok": True,
        "data": {
            "ok": True,
            "os": "rhel",
            "items": [MOCK_AMIS["rhel"]],
        },
    }
    ident = ami_identity_from_payload(payload, "rhel")
    assert ident["ami_id"] == MOCK_AMIS["rhel"]["ami_id"]
    assert ident["suggested_ssh_username"] == "ec2-user"


def test_mocked_latest_ami_json_shape_matches_spa_agent_envelope():
    envelope = {
        "ok": True,
        "schema_version": 1,
        "data": {
            "ok": True,
            "region": "eu-central-1",
            "item": MOCK_AMIS["ubuntu"],
        },
    }
    assert json.loads(json.dumps(envelope))["data"]["item"]["ami_id"].startswith("ami-")


def test_aws_deployment_collection_parametrizes_suite_topology_ids():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT / "lib") + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-m",
            "aws",
            str(PROJECT_ROOT / "tests" / "test_deployment.py"),
            "--deployment-suite",
            "aws",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        env=env,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    for topology_id in (
        "2idx_sh_ds_hf_uf",
        "cm_2idxc_3shc_ds",
        "single_node",
        "single_node_itsi",
        "2site_idxc_shc_mc_ds_sh_hf_uf_itsi_apps",
        "required_packages",
    ):
        assert topology_id in out
    assert "[single_node]" in out
    assert "test_15_verify_extra_disks" in out
    assert "2site-idxc_shc_mc_ds_hf_uf" not in out
    assert "NO_CONFIGS_FOUND" not in out


ES_TOPOLOGY_IDS = (
    "single_node_es",
    "cm_2idxc_3shc_ds_es_sh",
    "cm_2idxc_sh_3shc_es_ds",
)

PKG_CCM_ROWS = (
    ("required_packages_rhel", "rhel", "rhel_9"),
    ("required_packages_ubuntu", "ubuntu", "ubuntu_24.04"),
    ("required_packages_amazon_linux", "amazon_linux", "amazon_linux_2023"),
)
PKG_CCM_IDS = tuple(row[0] for row in PKG_CCM_ROWS)

MOCK_CCM_OS = (
    "amazon_linux_2",
    "ubuntu_24.04",
    "rhel_9",
    "ubuntu_22.04",
    "windows_2022",
    "rhel_8",
    "amazon_linux_2023",
)


def _os_resolver(os_key: str) -> str:
    from deployment_provider import operating_system_for_family

    return operating_system_for_family(os_key, MOCK_CCM_OS)


def test_ccm_suite_file_lists_es_topologies():
    suite = load_suite(DEPLOYMENT_ROOT, "ccm")
    assert suite["provider"] == "ccm"
    assert suite["pytest_mark"] == "aws"
    ids = [row["id"] for row in suite["topologies"]]
    assert ids == list(ES_TOPOLOGY_IDS) + list(PKG_CCM_IDS)
    by_id = {row["id"]: row for row in suite["topologies"]}
    for topology_id in ES_TOPOLOGY_IDS:
        assert by_id[topology_id]["os"] == "rhel"
        assert "extra_ufs" not in by_id[topology_id]
        assert "topology" not in by_id[topology_id]
    for topology_id, os_key, _os_id in PKG_CCM_ROWS:
        row = by_id[topology_id]
        assert row["os"] == os_key
        assert row["topology"] == "required_packages"
        assert "extra_ufs" not in row
        assert "instance_type" not in row
        assert row["ebs_storage"] == CCM_EBS_STORAGE
    assert by_id["single_node_es"]["ebs_storage"] == CCM_EBS_STORAGE
    for topology_id in ES_TOPOLOGY_IDS:
        if topology_id == "single_node_es":
            continue
        assert "ebs_storage" not in by_id[topology_id]


def test_ccm_hook_is_registered_and_os_family_matches_survey_ids():
    from deployment_provider import PROVIDERS, operating_system_for_family

    assert "ccm" in PROVIDERS
    assert operating_system_for_family("rhel", MOCK_CCM_OS) == "rhel_9"
    assert operating_system_for_family("ubuntu", MOCK_CCM_OS) == "ubuntu_24.04"
    assert operating_system_for_family("amazon_linux", MOCK_CCM_OS) == "amazon_linux_2023"
    with pytest.raises(ProviderHookError, match="operating_system"):
        operating_system_for_family("debian", MOCK_CCM_OS)


def test_composed_es_topologies_match_schema_with_ccm(tmp_path):
    plugin_dir = str(PROJECT_ROOT / "ansible" / "plugins" / "inventory")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    from schema import validate_config_file

    for topology_id in ES_TOPOLOGY_IDS:
        composed = compose_deployment_config(
            PROJECT_ROOT / "tests",
            suite_id="ccm",
            topology_id=topology_id,
            os_resolver=_os_resolver,
        )
        assert "terraform" not in composed
        ccm = composed["ccm"]
        assert ccm["operating_system"] == "rhel_9"
        assert ccm["ssh_username"] == "splunker"
        assert ccm["instance_type"] == "c5a.4xlarge"
        assert ccm["disk_storage"] == 100
        assert ccm["ttl_days"] == 2
        assert ccm["operation_hours"] == "manual"
        apps = (composed.get("splunk_app_deployment") or {}).get("apps") or []
        es_apps = [
            app
            for app in apps
            if isinstance(app, dict) and str(app.get("premium_app") or "").lower() == "es"
        ]
        assert len(es_apps) == 1
        assert es_apps[0]["app_id"] == 263
        companion_ids = {833, 742, 1620, 5709, 7523}
        companion = [
            app
            for app in apps
            if isinstance(app, dict) and app.get("app_id") in companion_ids
        ]
        assert {app["app_id"] for app in companion} == companion_ids
        for app in companion:
            assert app.get("target_roles") == ["search_head"]
            if topology_id == "cm_2idxc_3shc_ds_es_sh":
                assert app.get("hosts_whitelist") == ["es"]
            elif topology_id == "cm_2idxc_sh_3shc_es_ds":
                assert app.get("shc_whitelist") == ["shc_es"]
        assert not any(
            "cim" in str(app.get("name") or "").lower()
            or str(app.get("app_id")) in ("1603", "1621")
            for app in apps
        )
        licenses = composed["splunk_defaults"]["splunk_license_file"]
        if isinstance(licenses, str):
            licenses = [licenses]
        assert "Splunk_Enterprise.lic" in licenses
        assert "Splunk_ES.lic" in licenses
        staged = tmp_path / ("%s.yml" % topology_id)
        staged.write_text(yaml.safe_dump(composed, sort_keys=False), encoding="utf-8")
        validate_config_file(str(staged))
        packages = (composed.get("os") or {}).get("packages") or []
        assert not RESERVED_OS_PACKAGES.intersection(packages)


def test_composed_required_packages_ccm_one_host_per_os_family(tmp_path):
    plugin_dir = str(PROJECT_ROOT / "ansible" / "plugins" / "inventory")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    from schema import validate_config_file

    for topology_id, _os_key, os_id in PKG_CCM_ROWS:
        composed = compose_deployment_config(
            PROJECT_ROOT / "tests",
            suite_id="ccm",
            topology_id=topology_id,
            os_resolver=_os_resolver,
        )
        assert "terraform" not in composed
        ccm = composed["ccm"]
        assert ccm["operating_system"] == os_id
        assert ccm["ssh_username"] == "splunker"
        assert ccm["instance_type"] == "c5a.4xlarge"
        hosts = composed.get("splunk_hosts") or []
        assert len(hosts) == 1
        assert hosts[0]["name"] == "pkg"
        assert hosts[0]["roles"] == ["universal_forwarder"]
        packages = (composed.get("os") or {}).get("packages") or []
        assert packages == ["sysstat"]
        assert not RESERVED_OS_PACKAGES.intersection(packages)
        staged = tmp_path / ("%s.yml" % topology_id)
        staged.write_text(yaml.safe_dump(composed, sort_keys=False), encoding="utf-8")
        validate_config_file(str(staged))


def test_ccm_required_packages_rhel_compose_includes_ebs_storage():
    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="ccm",
        topology_id="required_packages_rhel",
        os_resolver=_os_resolver,
    )
    ebs = (composed.get("ccm") or {}).get("ebs_storage")
    assert ebs == CCM_EBS_STORAGE


def test_ccm_single_node_es_compose_includes_extra_disks_and_indexer_volumes():
    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="ccm",
        topology_id="single_node_es",
        os_resolver=_os_resolver,
    )
    assert (composed.get("ccm") or {}).get("ebs_storage") == CCM_EBS_STORAGE
    defaults = composed.get("splunk_defaults") or {}
    assert defaults.get("splunk_indexer_volumes") == INDEXER_VOLUMES
    assert defaults.get("splunk_volume_defaults") == VOLUME_DEFAULTS


def test_ccm_hook_never_writes_terraform_aws():
    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="ccm",
        topology_id="single_node_es",
        os_resolver=_os_resolver,
    )
    assert "terraform" not in composed
    assert composed.get("ccm", {}).get("operating_system") == "rhel_9"


def test_ccm_rejects_extra_ufs(tmp_path):
    tests_root = _write_layout(tmp_path)
    suites = tests_root / "deployment" / "suites"
    (tests_root / "deployment" / "providers" / "ccm.yml").write_text(
        "ccm:\n  instance_type: c5a.4xlarge\n  disk_storage: 100\n",
        encoding="utf-8",
    )
    (suites / "ccm.yml").write_text(
        "provider: ccm\n"
        "pytest_mark: aws\n"
        "topologies:\n"
        "  - id: lab\n"
        "    os: rhel\n"
        "    extra_ufs:\n"
        "      uf-ubuntu: ubuntu\n",
        encoding="utf-8",
    )
    with pytest.raises(ProviderHookError, match="extra_ufs"):
        compose_deployment_config(
            tests_root,
            suite_id="ccm",
            topology_id="lab",
            os_resolver=_os_resolver,
        )


def test_workspace_manager_sets_ccm_name_and_skips_aws_tags():
    import re

    plugin_dir = str(PROJECT_ROOT / "ansible" / "plugins" / "inventory")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    from schema import CCM_NAME_PATTERN
    from conftest import WorkspaceManager

    manager = WorkspaceManager(
        "single_node_es",
        "master",
        str(PROJECT_ROOT),
        suite_id="ccm",
        os_resolver=_os_resolver,
    )
    manager.setup()
    try:
        terraform_aws = os.path.join(manager.env_dir, "terraform", "aws")
        assert not os.path.isdir(terraform_aws)
        ccm = manager.config_data["ccm"]
        name = ccm["name"]
        assert name.startswith("spa-test-single_node_es-")
        assert "spa-test-es-" not in name.replace("spa-test-single_node_es-", "", 1)
        assert re.fullmatch(CCM_NAME_PATTERN, name)
        assert 5 <= len(name) <= 100
        assert name == manager.splunk_env_id
        assert os.path.basename(manager.env_dir) == manager.splunk_env_id
        assert os.path.basename(manager.env_dir) != "env"
        assert "terraform" not in manager.config_data
        tags = ((manager.config_data.get("terraform") or {}).get("aws") or {}).get("tags") or {}
        assert "SplunkEnvID" not in tags
    finally:
        manager.cleanup()


def test_workspace_manager_aws_still_writes_tags():
    from conftest import WorkspaceManager

    manager = WorkspaceManager(
        "2idx_sh_ds_hf_uf",
        "master",
        str(PROJECT_ROOT),
        suite_id="aws",
        ami_resolver=_ami_resolver,
    )
    manager.setup()
    try:
        terraform_aws = os.path.join(manager.env_dir, "terraform", "aws")
        assert os.path.isdir(terraform_aws)
        aws = manager.config_data["terraform"]["aws"]
        assert aws["tags"]["SplunkEnvID"] == manager.splunk_env_id
        assert aws["tags"]["TestConfig"] == "2idx_sh_ds_hf_uf"
        assert aws["tags"]["Env"] == "SPA Test 2idx_sh_ds_hf_uf"
        assert "2idx_sh_ds_hf_uf" in manager.splunk_env_id
        assert manager.splunk_env_id.startswith("test-2idx_sh_ds_hf_uf-")
        assert not manager.splunk_env_id.startswith("spa-test-")
        assert os.path.basename(manager.env_dir) == manager.splunk_env_id
        assert os.path.basename(manager.env_dir) != "env"
        assert aws["tags"]["SPADirName"] == "{{ spa_env_dir | basename }}"
    finally:
        manager.cleanup()


def test_ccm_provider_file_has_no_hosts_or_operating_system():
    provider = yaml.safe_load(
        (DEPLOYMENT_ROOT / "providers" / "ccm.yml").read_text(encoding="utf-8")
    )
    assert "splunk_hosts" not in provider
    ccm = provider["ccm"]
    assert "operating_system" not in ccm
    assert "ssh_username" not in ccm
    assert "name" not in ccm
    assert ccm["key_name"]
    assert ccm["ssh_private_key_file"]
    assert "lookup(" not in str(ccm.get("ssh_private_key_file") or "")


def test_ccm_deployment_collection_parametrizes_es_topology_ids():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT / "lib") + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-m",
            "aws",
            str(PROJECT_ROOT / "tests" / "test_deployment.py"),
            "--deployment-suite",
            "ccm",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        env=env,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    for topology_id in list(ES_TOPOLOGY_IDS) + list(PKG_CCM_IDS):
        assert topology_id in out
    assert "single_node]" not in out and "single_node[" not in out
    assert "NO_CONFIGS_FOUND" not in out
    assert "test_09_wait_for_hec" in out
    assert "test_12_wait_for_kvstore" in out
    assert "test_13_verify_itsi" in out
    assert "test_14_verify_es" in out
    assert "test_15_verify_extra_disks" in out


def test_ccm_runner_and_umbrella_skip_without_token():
    helper = (PROJECT_ROOT / "tests" / "run_deployment_common.sh").read_text(
        encoding="utf-8"
    )
    aws_script = (PROJECT_ROOT / "tests" / "run_deployment_aws_tests.sh").read_text(
        encoding="utf-8"
    )
    ccm_script = (PROJECT_ROOT / "tests" / "run_deployment_ccm_tests.sh").read_text(
        encoding="utf-8"
    )
    vbox_script = (PROJECT_ROOT / "tests" / "run_deployment_vbox_tests.sh").read_text(
        encoding="utf-8"
    )
    umbrella = (PROJECT_ROOT / "tests" / "run_deployment_tests.sh").read_text(
        encoding="utf-8"
    )
    assert "suite_topology_count" in helper
    assert "sweep_live_aws_test_instances" not in helper
    assert "sweep_live_aws_test_instances" not in aws_script
    assert "sweep_live_aws_test_instances" not in umbrella
    for script, name in (
        (aws_script, "aws"),
        (ccm_script, "ccm"),
        (vbox_script, "virtualbox"),
        (umbrella, "umbrella"),
    ):
        assert 'source "$SCRIPT_DIR/run_deployment_common.sh"' in script, name
        assert "apply_suite_worker_defaults" in script, name
    assert "CCM_TOKEN" in ccm_script
    assert "--deployment-suite ccm" in ccm_script
    assert "--deployment-suite virtualbox" in vbox_script
    assert 'source "$SCRIPT_DIR/run_venv.sh" --' in aws_script
    assert 'source "$SCRIPT_DIR/run_venv.sh" --' in ccm_script
    assert 'source "$SCRIPT_DIR/run_venv.sh" --' in vbox_script
    assert umbrella.count('source "$SCRIPT_DIR/run_venv.sh"') == 1
    assert "CCM_TOKEN" in umbrella
    assert "SPA_DEPLOYMENT_VBOX" not in umbrella
    assert "SPA_DEPLOYMENT_VBOX" not in vbox_script
    assert "Skipping virtualbox suite" not in umbrella
    assert "command -v vagrant" in umbrella
    assert "command -v vagrant" in vbox_script
    assert "skip" in umbrella.lower() or "Skipping" in umbrella
    assert "trap" in umbrella and "INT" in umbrella and "TERM" in umbrella
    assert 'wait "$' in umbrella


def test_virtualbox_suite_file_lists_only_required_packages():
    suite = load_suite(DEPLOYMENT_ROOT, "virtualbox")
    assert suite["provider"] == "virtualbox"
    assert suite["pytest_mark"] == "aws"
    ids = [row["id"] for row in suite["topologies"]]
    assert ids == ["required_packages"]
    row = suite["topologies"][0]
    assert row["os"] == "ubuntu"
    assert "extra_ufs" not in row
    assert "instance_type" not in row
    assert row["additional_disks"] == [
        {"size": 8, "mount": "/splunkdata/hot"},
        {"size": 8, "mount": "/splunkdata/cold", "filesystem": "ext4"},
    ]


def test_virtualbox_required_packages_compose_includes_additional_disks():
    from deployment_provider import controller_splunk_architecture

    composed = compose_deployment_config(
        PROJECT_ROOT / "tests",
        suite_id="virtualbox",
        topology_id="required_packages",
    )
    disks = ((composed.get("virtualbox") or {}).get("additional_disks"))
    assert disks == [
        {"size": 8, "mount": "/splunkdata/hot"},
        {"size": 8, "mount": "/splunkdata/cold", "filesystem": "ext4"},
    ]
    assert composed["virtualbox"]["box"] == "bento/ubuntu-24.04"
    assert "terraform" not in composed
    assert "ccm" not in composed
    defaults = (composed.get("splunk_defaults") or {})
    assert defaults.get("splunk_architecture") == controller_splunk_architecture()
    hosts = composed.get("splunk_hosts") or []
    assert len(hosts) == 1
    assert hosts[0]["name"] == "pkg"


def test_virtualbox_provider_file_sets_bento_box_and_has_no_hosts():
    provider = yaml.safe_load(
        (DEPLOYMENT_ROOT / "providers" / "virtualbox.yml").read_text(encoding="utf-8")
    )
    assert "splunk_hosts" not in provider
    assert provider["virtualbox"]["box"] == "bento/ubuntu-24.04"
    assert "additional_disks" not in provider["virtualbox"]
    shipped = yaml.safe_load(
        (PROJECT_ROOT / "defaults" / "virtualbox.yml").read_text(encoding="utf-8")
    )
    assert shipped["virtualbox"]["box"] == "almalinux/8"


def test_workspace_manager_virtualbox_uses_vagrant_state_not_aws_tags():
    from conftest import WorkspaceManager

    manager = WorkspaceManager(
        "required_packages",
        "master",
        str(PROJECT_ROOT),
        suite_id="virtualbox",
    )
    manager.setup()
    try:
        terraform_aws = os.path.join(manager.env_dir, "terraform", "aws")
        assert not os.path.isdir(terraform_aws)
        vagrant_dir = os.path.join(manager.env_dir, ".vagrant")
        assert os.path.isdir(vagrant_dir)
        assert "terraform" not in manager.config_data
        tags = ((manager.config_data.get("terraform") or {}).get("aws") or {}).get("tags") or {}
        assert "SplunkEnvID" not in tags
        assert os.path.basename(manager.env_dir) == manager.splunk_env_id
        assert os.path.basename(manager.env_dir) != "env"
        assert manager.config_data["virtualbox"]["box"] == "bento/ubuntu-24.04"
        assert manager.config_data["virtualbox"]["additional_disks"][0]["mount"] == (
            "/splunkdata/hot"
        )
        assert not manager.splunk_env_id.startswith("spa-test-es-")
    finally:
        manager.cleanup()



