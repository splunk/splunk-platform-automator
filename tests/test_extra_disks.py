"""Extra attached disks: inventory spa_extra_disks and guest discovery helper."""

from __future__ import annotations

import importlib.util

import pytest

from spa_testutil import PROJECT_ROOT

pytestmark = pytest.mark.local

_PLUGIN = PROJECT_ROOT / "ansible" / "plugins" / "inventory" / "splunk-platform-automator.py"
_HELPER = (
    PROJECT_ROOT / "ansible" / "roles" / "common" / "files" / "discover_extra_disks.py"
)

_AWS_VOLS = [
    {"device_name": "/dev/xvdb", "volume_size": 8, "mount": "/splunkdata/hot"},
    {
        "device_name": "/dev/xvdc",
        "volume_size": 8,
        "mount": "/splunkdata/cold",
        "filesystem": "ext4",
    },
]


def _inventory_module():
    spec = importlib.util.spec_from_file_location("spa_inventory_plugin_extra_disks", _PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Inventory:
    def __init__(self):
        self.hosts = {}

    def set_variable(self, host, key, value):
        self.hosts.setdefault(host, {})[key] = value


def test_inventory_publishes_host_additional_volumes_else_global():
    module = _inventory_module()
    inventory = _Inventory()
    global_vols = [_AWS_VOLS[0]]
    host_vols = [_AWS_VOLS[1]]
    config = {
        "terraform": {"aws": {"additional_volumes": global_vols}},
        "splunk_hosts": [
            {"name": "idx1", "roles": ["indexer"]},
            {
                "name": "idx2",
                "roles": ["indexer"],
                "terraform": {"aws": {"additional_volumes": host_vols}},
            },
            {
                "name": "uf1",
                "roles": ["universal_forwarder"],
                "terraform": {"aws": {"ami_id": "ami-abc", "ssh_username": "ubuntu"}},
            },
        ],
    }
    for host in config["splunk_hosts"]:
        module.publish_host_vars(inventory, host["name"], host, config=config)
    assert inventory.hosts["idx1"]["spa_extra_disks"] == global_vols
    assert inventory.hosts["idx2"]["spa_extra_disks"] == host_vols
    assert inventory.hosts["uf1"]["spa_extra_disks"] == global_vols


def test_inventory_spa_extra_disks_empty_without_additional_volumes():
    module = _inventory_module()
    inventory = _Inventory()
    host = {"name": "idx1", "roles": ["indexer"]}
    module.publish_host_vars(inventory, "idx1", host, config={"terraform": {"aws": {}}})
    assert inventory.hosts["idx1"]["spa_extra_disks"] == []


_CCM_VOLS = [
    {"mount": "/splunkdata/hot"},
    {"mount": "/splunkdata/cold", "filesystem": "ext4"},
]


def test_inventory_publishes_ccm_volumes_in_count_order():
    module = _inventory_module()
    inventory = _Inventory()
    config = {
        "ccm": {
            "ebs_storage": {
                "ebs_count": 2,
                "ebs_size": 50,
                "volumes": _CCM_VOLS,
            }
        },
        "splunk_hosts": [{"name": "pkg", "roles": ["universal_forwarder"]}],
    }
    module.publish_host_vars(
        inventory, "pkg", config["splunk_hosts"][0], config=config
    )
    assert inventory.hosts["pkg"]["spa_extra_disks"] == _CCM_VOLS
    assert "ccm" not in inventory.hosts["pkg"]


def test_inventory_aws_additional_volumes_wins_over_ccm():
    module = _inventory_module()
    inventory = _Inventory()
    config = {
        "terraform": {"aws": {"additional_volumes": [_AWS_VOLS[0]]}},
        "ccm": {
            "ebs_storage": {
                "ebs_count": 2,
                "ebs_size": 50,
                "volumes": _CCM_VOLS,
            }
        },
        "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
    }
    module.publish_host_vars(
        inventory, "idx1", config["splunk_hosts"][0], config=config
    )
    assert inventory.hosts["idx1"]["spa_extra_disks"] == [_AWS_VOLS[0]]


def test_inventory_ccm_omit_volumes_is_empty():
    module = _inventory_module()
    inventory = _Inventory()
    config = {
        "ccm": {"ebs_storage": {"ebs_count": 2, "ebs_size": 50}},
        "splunk_hosts": [{"name": "pkg", "roles": ["universal_forwarder"]}],
    }
    module.publish_host_vars(
        inventory, "pkg", config["splunk_hosts"][0], config=config
    )
    assert inventory.hosts["pkg"]["spa_extra_disks"] == []


def _helper():
    spec = importlib.util.spec_from_file_location("spa_discover_extra_disks", _HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _nitro_state(**kwargs):
    state = {
        "root_disk": "/dev/nvme0n1",
        "disks": [
            {
                "path": "/dev/nvme0n1",
                "fstype": "xfs",
                "uuid": "root-uuid",
                "serial": "volroot",
            },
            {
                "path": "/dev/nvme1n1",
                "fstype": "",
                "uuid": "",
                "serial": "volhot",
            },
            {
                "path": "/dev/nvme2n1",
                "fstype": "ext4",
                "uuid": "cold-uuid",
                "serial": "volcold",
            },
        ],
        "nvme_maps": {
            "/dev/nvme0n1": "/dev/xvda",
            "/dev/nvme1n1": "/dev/xvdb",
            "/dev/nvme2n1": "/dev/xvdc",
        },
        "udev_links": {},
        "fstab": [],
        "mounts": [{"src": "/dev/nvme0n1p1", "mount": "/", "fstype": "xfs"}],
    }
    state.update(kwargs)
    return state


def test_helper_empty_disk_vs_already_formatted():
    helper = _helper()
    result = helper.assign_disks(_AWS_VOLS, _nitro_state(), hostname="pkg-ubuntu")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/nvme1n1"
    assert by_mount["/splunkdata/hot"]["filesystem"] == "xfs"
    assert by_mount["/splunkdata/hot"]["existing_fstype"] in ("", None)
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/nvme2n1"
    assert by_mount["/splunkdata/cold"]["existing_fstype"] == "ext4"


def test_helper_nitro_maps_xvdb_to_nvme_not_mapping_node():
    helper = _helper()
    state = _nitro_state()
    state["disks"].append(
        {"path": "/dev/xvdb", "fstype": "", "uuid": "", "serial": ""}
    )
    state["udev_links"] = {"/dev/xvdb": "/dev/nvme1n1"}
    result = helper.assign_disks([_AWS_VOLS[0]], state, hostname="pkg-al")
    assert result["ok"] is True
    row = result["disks"][0]
    assert row["device"] == "/dev/nvme1n1"
    assert row["device"] != "/dev/xvdb"


def test_helper_xen_t2_uses_xvdb_as_real_disk():
    helper = _helper()
    state = {
        "root_disk": "/dev/xvda",
        "disks": [
            {"path": "/dev/xvda", "fstype": "xfs", "uuid": "root-uuid", "serial": "volroot"},
            {"path": "/dev/xvdb", "fstype": "", "uuid": "", "serial": "volhot"},
        ],
        "nvme_maps": {},
        "udev_links": {},
        "fstab": [],
        "mounts": [{"src": "/dev/xvda1", "mount": "/", "fstype": "xfs"}],
    }
    result = helper.assign_disks([_AWS_VOLS[0]], state, hostname="t2-micro")
    assert result["ok"] is True
    assert result["disks"][0]["device"] == "/dev/xvdb"


def test_helper_xen_sdb_renames_to_xvdb():
    helper = _helper()
    state = {
        "root_disk": "/dev/xvda",
        "disks": [
            {"path": "/dev/xvda", "fstype": "xfs", "uuid": "root-uuid", "serial": "volroot"},
            {"path": "/dev/xvdb", "fstype": "", "uuid": "", "serial": "volhot"},
        ],
        "nvme_maps": {},
        "udev_links": {},
        "fstab": [],
        "mounts": [{"src": "/dev/xvda1", "mount": "/", "fstype": "xfs"}],
    }
    item = dict(_AWS_VOLS[0])
    item["device_name"] = "/dev/sdb"
    result = helper.assign_disks([item], state, hostname="t2-micro")
    assert result["ok"] is True
    assert result["disks"][0]["device"] == "/dev/xvdb"


def test_helper_skips_root_disk():
    helper = _helper()
    result = helper.assign_disks(
        [{"device_name": "/dev/xvda", "volume_size": 8, "mount": "/splunkdata/hot"}],
        _nitro_state(),
        hostname="pkg-ubuntu",
    )
    assert result["ok"] is False
    assert "pkg-ubuntu" in result["error"]
    assert "/splunkdata/hot" in result["error"]
    for row in result["disks"]:
        assert row.get("device") != "/dev/nvme0n1"


def test_helper_rerun_keeps_mounted_items_when_nvme_order_changes():
    helper = _helper()
    state = _nitro_state(
        nvme_maps={
            "/dev/nvme0n1": "/dev/xvda",
            "/dev/nvme1n1": "/dev/xvdb",
            "/dev/nvme2n1": "/dev/xvdc",
        },
        fstab=[
            {
                "src": "UUID=hot-uuid",
                "mount": "/splunkdata/hot",
                "fstype": "xfs",
                "opts": "defaults,nofail",
            },
            {
                "src": "UUID=cold-uuid",
                "mount": "/splunkdata/cold",
                "fstype": "ext4",
                "opts": "defaults,nofail",
            },
        ],
        mounts=[
            {"src": "/dev/nvme0n1p1", "mount": "/", "fstype": "xfs"},
            {"src": "/dev/nvme2n1", "mount": "/splunkdata/hot", "fstype": "xfs"},
            {"src": "/dev/nvme1n1", "mount": "/splunkdata/cold", "fstype": "ext4"},
        ],
    )
    result = helper.assign_disks(_AWS_VOLS, state, hostname="pkg-ubuntu")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["status"] == "mounted"
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/nvme2n1"
    assert by_mount["/splunkdata/cold"]["status"] == "mounted"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/nvme1n1"


def test_helper_fewer_disks_than_items_fails():
    helper = _helper()
    state = _nitro_state()
    state["disks"] = [
        {"path": "/dev/nvme0n1", "fstype": "xfs", "uuid": "root-uuid", "serial": "volroot"},
        {"path": "/dev/nvme1n1", "fstype": "", "uuid": "", "serial": "volhot"},
    ]
    state["nvme_maps"] = {
        "/dev/nvme0n1": "/dev/xvda",
        "/dev/nvme1n1": "/dev/xvdb",
    }
    result = helper.assign_disks(_AWS_VOLS, state, hostname="pkg-debian")
    assert result["ok"] is False
    assert "pkg-debian" in result["error"]
    assert "/splunkdata/cold" in result["error"]


def test_helper_parses_id_ctrl_raw_vendor_field():
    helper = _helper()
    blob = bytearray(4096)
    blob[3072:3072 + 10] = b"/dev/xvdb "
    assert helper.parse_id_ctrl_raw(bytes(blob)) == "/dev/xvdb"


def test_helper_parses_id_ctrl_vendor_specific_text():
    helper = _helper()
    text = (
        "vs[]:\n"
        '0000: 2f 64 65 76 2f 78 76 64 62 20 "/dev/xvdb       "\n'
    )
    assert helper.parse_id_ctrl_vendor_text(text) == "/dev/xvdb"


def test_helper_parses_ebsnvme_id():
    helper = _helper()
    text = "NVMe device: /dev/nvme1n1\nVolume ID: vol-abc\nxvdb\n"
    assert helper.parse_ebsnvme_id(text) == "/dev/xvdb"


def test_helper_nvme_id_ctrl_uses_long_options_not_short_v():
    helper = _helper()
    calls = []

    def run_text(argv):
        calls.append(list(argv))
        if argv[:1] == ["ebsnvme-id"]:
            return 127, "", "missing"
        if argv[:3] == ["nvme", "id-ctrl", "--vendor-specific"]:
            return 0, 'vs[]: "/dev/xvdc"\n', ""
        return 127, "", ""

    def run_bytes(argv):
        calls.append(list(argv))
        if argv[:3] == ["nvme", "id-ctrl", "--raw-binary"]:
            blob = bytearray(4096)
            blob[3072:3082] = b"/dev/xvdb "
            return 0, bytes(blob), b""
        return 127, b"", b""

    mapping = helper.collect_nvme_mapping(
        "/dev/nvme1n1", run_text=run_text, run_bytes=run_bytes
    )
    assert mapping == "/dev/xvdb"
    joined = [" ".join(c) for c in calls]
    assert any("--raw-binary" in line or "--vendor-specific" in line for line in joined)
    for argv in calls:
        assert "-v" not in argv
        assert "-V" not in argv


def test_helper_ccm_sorts_unused_nvme_by_mapping_name():
    """CCM volumes in count order map onto unused EBS NVMe sorted by mapping name."""
    helper = _helper()
    state = _nitro_state(
        nvme_maps={
            "/dev/nvme0n1": "/dev/xvda",
            "/dev/nvme1n1": "/dev/xvdc",
            "/dev/nvme2n1": "/dev/xvdb",
        }
    )
    result = helper.assign_disks(_CCM_VOLS, state, hostname="ccm-rhel")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/nvme2n1"
    assert by_mount["/splunkdata/hot"]["filesystem"] == "xfs"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/nvme1n1"
    assert by_mount["/splunkdata/cold"]["filesystem"] == "ext4"


def test_helper_ccm_falls_back_to_nvme_node_order_without_mapping_names():
    helper = _helper()
    state = _nitro_state(nvme_maps={})
    state["disks"] = [
        {"path": "/dev/nvme0n1", "fstype": "xfs", "uuid": "root-uuid", "serial": "volroot"},
        {"path": "/dev/nvme2n1", "fstype": "", "uuid": "", "serial": "volcold"},
        {"path": "/dev/nvme1n1", "fstype": "", "uuid": "", "serial": "volhot"},
    ]
    result = helper.assign_disks(_CCM_VOLS, state, hostname="ccm-ubuntu")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/nvme1n1"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/nvme2n1"


def test_helper_ccm_does_not_identify_extra_disks_by_size():
    helper = _helper()
    state = _nitro_state(
        nvme_maps={
            "/dev/nvme0n1": "/dev/xvda",
            "/dev/nvme1n1": "/dev/xvdc",
            "/dev/nvme2n1": "/dev/xvdb",
        }
    )
    state["disks"][1]["size"] = 50
    state["disks"][2]["size"] = 50
    result = helper.assign_disks(_CCM_VOLS, state, hostname="ccm-al")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/nvme2n1"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/nvme1n1"


def test_helper_ccm_skips_root_and_fails_when_fewer_disks():
    helper = _helper()
    state = _nitro_state()
    state["disks"] = [
        {"path": "/dev/nvme0n1", "fstype": "xfs", "uuid": "root-uuid", "serial": "volroot"},
        {"path": "/dev/nvme1n1", "fstype": "", "uuid": "", "serial": "volhot"},
    ]
    state["nvme_maps"] = {
        "/dev/nvme0n1": "/dev/xvda",
        "/dev/nvme1n1": "/dev/xvdb",
    }
    result = helper.assign_disks(_CCM_VOLS, state, hostname="ccm-rhel")
    assert result["ok"] is False
    assert "ccm-rhel" in result["error"]
    assert "/splunkdata/cold" in result["error"]
    for row in result["disks"]:
        assert row.get("device") != "/dev/nvme0n1"


def test_helper_result_uses_disks_key_not_items():
    """assign_disks must not use JSON key 'items' (Jinja dict.items collision)."""
    helper = _helper()
    ok_result = helper.assign_disks([_AWS_VOLS[0]], _nitro_state(), hostname="pkg-ubuntu")
    assert ok_result["ok"] is True
    assert ok_result["error"] == ""
    assert "items" not in ok_result
    assert isinstance(ok_result["disks"], list)
    assert ok_result["disks"][0]["mount"] == "/splunkdata/hot"
    assert ok_result["disks"][0]["device"] == "/dev/nvme1n1"

    fail_state = _nitro_state()
    fail_state["disks"] = [
        {"path": "/dev/nvme0n1", "fstype": "xfs", "uuid": "root-uuid", "serial": "volroot"},
    ]
    fail_state["nvme_maps"] = {"/dev/nvme0n1": "/dev/xvda"}
    fail_result = helper.assign_disks(_AWS_VOLS, fail_state, hostname="pkg-debian")
    assert fail_result["ok"] is False
    assert "pkg-debian" in fail_result["error"]
    assert "/splunkdata/hot" in fail_result["error"]
    assert "items" not in fail_result
    assert isinstance(fail_result["disks"], list)
