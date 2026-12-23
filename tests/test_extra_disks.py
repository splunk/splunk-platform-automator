"""Extra attached disks: inventory spa_extra_disks and guest discovery helper."""

from __future__ import annotations

import ast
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


def _inventory_optional_sections():
    tree = ast.parse(_PLUGIN.read_text(encoding="utf-8"))
    sections = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "optional_sections" for t in node.targets)
    ]
    assert sections, "optional_sections not found in inventory plugin"
    return ast.literal_eval(sections[0])


def test_inventory_configfiles_keep_ccm_volumes_for_spa_extra_disks():
    """parse() copies optional_sections into configfiles before publish_host_vars.

    CCM extra-disk mounts live under ccm.ebs_storage.volumes. Dropping ccm from
    that list leaves spa_extra_disks empty, so indexer volume paths like
    /splunkdata/cold are never created.
    """
    optional = _inventory_optional_sections()
    resolved = {
        "plugin": "splunk-platform-automator",
        "splunk_hosts": [{"name": "shidx", "roles": ["indexer", "search_head"]}],
        "ccm": {
            "ebs_storage": {
                "ebs_count": 2,
                "ebs_size": 50,
                "volumes": _CCM_VOLS,
            }
        },
    }
    configfiles = {
        "plugin": resolved["plugin"],
        "splunk_hosts": resolved["splunk_hosts"],
    }
    for section in optional:
        configfiles[section] = resolved.get(section)
    inventory = _Inventory()
    module = _inventory_module()
    module.publish_host_vars(
        inventory, "shidx", resolved["splunk_hosts"][0], config=configfiles
    )
    assert inventory.hosts["shidx"]["spa_extra_disks"] == _CCM_VOLS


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


_VBOX_DISKS = [
    {"size": 8, "mount": "/splunkdata/hot"},
    {"size": 8, "mount": "/splunkdata/cold", "filesystem": "ext4"},
]


def test_inventory_publishes_host_additional_disks_else_global():
    module = _inventory_module()
    inventory = _Inventory()
    global_disks = [_VBOX_DISKS[0]]
    host_disks = [_VBOX_DISKS[1]]
    config = {
        "virtualbox": {"additional_disks": global_disks},
        "splunk_hosts": [
            {"name": "idx1", "roles": ["indexer"]},
            {
                "name": "idx2",
                "roles": ["indexer"],
                "virtualbox": {"additional_disks": host_disks},
            },
            {
                "name": "uf1",
                "roles": ["universal_forwarder"],
                "virtualbox": {"memory": 1024},
            },
        ],
    }
    for host in config["splunk_hosts"]:
        module.publish_host_vars(inventory, host["name"], host, config=config)
    assert inventory.hosts["idx1"]["spa_extra_disks"] == global_disks
    assert inventory.hosts["idx2"]["spa_extra_disks"] == host_disks
    assert inventory.hosts["uf1"]["spa_extra_disks"] == global_disks
    for name in ("idx1", "idx2", "uf1"):
        assert "virtualbox" not in inventory.hosts[name]


def test_inventory_spa_extra_disks_empty_without_additional_disks():
    module = _inventory_module()
    inventory = _Inventory()
    host = {"name": "idx1", "roles": ["indexer"]}
    module.publish_host_vars(inventory, "idx1", host, config={"virtualbox": {"box": "almalinux/8"}})
    assert inventory.hosts["idx1"]["spa_extra_disks"] == []
    assert "virtualbox" not in inventory.hosts["idx1"]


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


def _vbox_state(**kwargs):
    """VirtualBox guest: letter order is not attach order (sdc before sdb by port)."""
    state = {
        "root_disk": "/dev/sda",
        "disks": [
            {"path": "/dev/sda", "fstype": "xfs", "uuid": "root-uuid", "serial": ""},
            {"path": "/dev/sdb", "fstype": "", "uuid": "", "serial": ""},
            {"path": "/dev/sdc", "fstype": "", "uuid": "", "serial": ""},
        ],
        "nvme_maps": {},
        "udev_links": {},
        "by_path": {
            "/dev/disk/by-path/pci-0000:00:0d.0-ata-1.0": "/dev/sda",
            "/dev/disk/by-path/pci-0000:00:0d.0-ata-2.0": "/dev/sdc",
            "/dev/disk/by-path/pci-0000:00:0d.0-ata-3.0": "/dev/sdb",
        },
        "fstab": [],
        "mounts": [{"src": "/dev/sda1", "mount": "/", "fstype": "xfs"}],
    }
    state.update(kwargs)
    return state


def test_helper_vbox_orders_unused_disks_by_path_not_sdx_letter():
    helper = _helper()
    result = helper.assign_disks(_VBOX_DISKS, _vbox_state(), hostname="pkg-vbox")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/sdc"
    assert by_mount["/splunkdata/hot"]["filesystem"] == "xfs"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/sdb"
    assert by_mount["/splunkdata/cold"]["filesystem"] == "ext4"


_VBOX_UUID_SRC = "/dev/disk/by-uuid/11111111-2222-3333-4444-555555555555"


def test_helper_vbox_skips_root_when_slash_is_uuid_symlink():
    """/ on a UUID symlink (Ubuntu 24.04) resolves to the whole root disk."""
    helper = _helper()
    mounts = [{"src": _VBOX_UUID_SRC, "mount": "/", "fstype": "ext4"}]

    def fake_realpath(path):
        if path == _VBOX_UUID_SRC:
            return "/dev/sda2"
        return path

    root = helper._root_disk_from_mounts(mounts, realpath=fake_realpath)
    assert root == "/dev/sda"
    state = _vbox_state(root_disk=root, mounts=mounts)
    unused = [disk["path"] for disk in helper.unused_vbox_disks(state)]
    assert "/dev/sda" not in unused
    result = helper.assign_disks(_VBOX_DISKS, state, hostname="pkg-ubuntu2404")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/sdc"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/sdb"
    for row in result["disks"]:
        assert row.get("device") != "/dev/sda"


def test_helper_vbox_skips_root_when_slash_is_partition():
    """/ on /dev/sda2 skips the whole /dev/sda disk, not only the partition."""
    helper = _helper()
    mounts = [{"src": "/dev/sda2", "mount": "/", "fstype": "ext4"}]
    root = helper._root_disk_from_mounts(mounts)
    assert root == "/dev/sda"
    state = _vbox_state(root_disk=root, mounts=mounts)
    unused = [disk["path"] for disk in helper.unused_vbox_disks(state)]
    assert "/dev/sda" not in unused
    # Skip-root also treats a leftover partition node as the whole disk.
    leftover = _vbox_state(root_disk="/dev/sda2", mounts=mounts)
    leftover_unused = [disk["path"] for disk in helper.unused_vbox_disks(leftover)]
    assert "/dev/sda" not in leftover_unused
    result = helper.assign_disks(_VBOX_DISKS, state, hostname="pkg-ubuntu2404")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/sdc"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/sdb"
    for row in result["disks"]:
        assert row.get("device") != "/dev/sda"


def test_helper_vbox_skips_scsi_alias_with_same_serial_as_root_nvme():
    """Root VDI as NVMe + SCSI (same serial) is not an extra disk; remaining by-path order holds."""
    helper = _helper()
    state = _vbox_state(
        root_disk="/dev/nvme0n1",
        disks=[
            {
                "path": "/dev/nvme0n1",
                "fstype": "ext4",
                "uuid": "root-uuid",
                "serial": "rootser",
            },
            {"path": "/dev/sda", "fstype": "", "uuid": "", "serial": "rootser"},
            {"path": "/dev/sdb", "fstype": "", "uuid": "", "serial": "extraserb"},
            {"path": "/dev/sdc", "fstype": "", "uuid": "", "serial": "extraserc"},
        ],
        mounts=[{"src": "/dev/nvme0n1p1", "mount": "/", "fstype": "ext4"}],
    )
    unused = [disk["path"] for disk in helper.unused_vbox_disks(state)]
    assert "/dev/sda" not in unused
    assert "/dev/nvme0n1" not in unused
    assert unused == ["/dev/sdc", "/dev/sdb"]
    result = helper.assign_disks(_VBOX_DISKS, state, hostname="pkg-ubuntu-arm")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/sdc"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/sdb"
    for row in result["disks"]:
        assert row.get("device") not in ("/dev/sda", "/dev/nvme0n1")


def test_helper_vbox_skips_disk_with_mounted_partition():
    """A disk with a mounted partition is not a candidate even if serials are empty."""
    helper = _helper()
    state = _vbox_state(
        mounts=[
            {"src": "/dev/sda1", "mount": "/", "fstype": "xfs"},
            {"src": "/dev/sdc1", "mount": "/mnt/other", "fstype": "ext4"},
        ]
    )
    unused = [disk["path"] for disk in helper.unused_vbox_disks(state)]
    assert "/dev/sdc" not in unused
    assert "/dev/sda" not in unused
    assert unused == ["/dev/sdb"]
    result = helper.assign_disks([_VBOX_DISKS[0]], state, hostname="pkg-vbox")
    assert result["ok"] is True
    assert result["disks"][0]["device"] == "/dev/sdb"
    assert result["disks"][0]["device"] != "/dev/sdc"


def test_helper_vbox_skips_root_and_fails_when_fewer_disks():
    helper = _helper()
    state = _vbox_state()
    state["disks"] = [
        {"path": "/dev/sda", "fstype": "xfs", "uuid": "root-uuid", "serial": ""},
        {"path": "/dev/sdc", "fstype": "", "uuid": "", "serial": ""},
    ]
    state["by_path"] = {
        "/dev/disk/by-path/pci-0000:00:0d.0-ata-1.0": "/dev/sda",
        "/dev/disk/by-path/pci-0000:00:0d.0-ata-2.0": "/dev/sdc",
    }
    result = helper.assign_disks(_VBOX_DISKS, state, hostname="pkg-vbox")
    assert result["ok"] is False
    assert "pkg-vbox" in result["error"]
    assert "/splunkdata/cold" in result["error"]
    for row in result["disks"]:
        assert row.get("device") != "/dev/sda"


def test_helper_vbox_rerun_keeps_mounted_items_when_by_path_order_changes():
    helper = _helper()
    state = _vbox_state(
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
            {"src": "/dev/sda1", "mount": "/", "fstype": "xfs"},
            {"src": "/dev/sdb", "mount": "/splunkdata/hot", "fstype": "xfs"},
            {"src": "/dev/sdc", "mount": "/splunkdata/cold", "fstype": "ext4"},
        ],
    )
    result = helper.assign_disks(_VBOX_DISKS, state, hostname="pkg-vbox")
    assert result["ok"] is True
    by_mount = {row["mount"]: row for row in result["disks"]}
    assert by_mount["/splunkdata/hot"]["status"] == "mounted"
    assert by_mount["/splunkdata/hot"]["device"] == "/dev/sdb"
    assert by_mount["/splunkdata/cold"]["status"] == "mounted"
    assert by_mount["/splunkdata/cold"]["device"] == "/dev/sdc"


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
