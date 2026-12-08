#!/usr/bin/env python3
"""Discover guest block devices for SPA extra attached disks.

Runs on the guest with the Python standard library only.
Minimum guest interpreter: Python 3.6 (AlmaLinux 8 / RHEL 8).

Controller tests call assign_disks() with an injected guest state. The
live path collects that state on the guest, then assigns config items.

Nitro mapping uses nvme id-ctrl --raw-binary (VS field at offset 3072)
and nvme id-ctrl --vendor-specific (long option). Do not pass -v or -V:
nvme-cli 1.x used -v for vendor-specific; 2.x moved that to -V and made
-v verbose. Amazon Linux ebsnvme-id is an additional path when present.

CCM unused-EBS NVMe order: sort by NVMe Identify Controller vendor mapping
name when present (CCM attaches EBS; Nitro VS field is the same AWS field).
Fall back to NVMe node order, skipping root, when mapping names are absent.
Live CCM guests have not confirmed the VS field in this slice.
VirtualBox /dev/disk/by-path attach order is slice 4.
"""
import json
import os
import re
import sys

# Identify Controller vendor-specific field starts at byte 3072 (NVMe spec).
_ID_CTRL_VS_OFFSET = 3072
_ID_CTRL_VS_LEN = 32
_XVD_RE = re.compile(r"(?:/dev/)?(xvd[a-z]+|sd[a-z]+)\b")
_UUID_SRC_RE = re.compile(r"^UUID=", re.IGNORECASE)


def _base_name(path):
    if not path:
        return ""
    text = str(path).strip()
    if text.startswith("/dev/"):
        text = text[5:]
    return text


def _dev_path(name):
    if not name:
        return ""
    text = str(name).strip()
    if text.startswith("/dev/"):
        return text
    return "/dev/" + text


def normalize_mapping_name(name):
    """EC2 mapping / kernel name to a comparable /dev/xvdX form.

    Accept /dev/xvdX and the /dev/sdX -> /dev/xvdX Xen rename.
    """
    text = _dev_path(name)
    if not text:
        return ""
    base = _base_name(text)
    if base.startswith("sd") and len(base) >= 3:
        return "/dev/xvd" + base[2:]
    if base.startswith("xvd"):
        return "/dev/" + base
    return text


def mapping_aliases(name):
    """Names that identify the same EC2 mapping (xvdb, /dev/xvdb, /dev/sdb)."""
    mapped = normalize_mapping_name(name)
    if not mapped:
        return set()
    base = _base_name(mapped)
    aliases = {mapped, base, "/dev/" + base}
    if base.startswith("xvd") and len(base) >= 4:
        sd = "sd" + base[3:]
        aliases.update({sd, "/dev/" + sd})
    return aliases


def parse_id_ctrl_raw(blob):
    """Return the AWS mapping name from Identify Controller raw bytes."""
    if not blob or len(blob) < _ID_CTRL_VS_OFFSET + 1:
        return None
    vs = blob[_ID_CTRL_VS_OFFSET:_ID_CTRL_VS_OFFSET + _ID_CTRL_VS_LEN]
    try:
        text = vs.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    except (AttributeError, TypeError, UnicodeDecodeError):
        return None
    return text or None


def parse_id_ctrl_vendor_text(text):
    """Parse nvme id-ctrl --vendor-specific stdout for a mapping name."""
    if not text:
        return None
    match = _XVD_RE.search(text)
    if not match:
        return None
    return normalize_mapping_name(match.group(0))


def parse_ebsnvme_id(text):
    """Parse Amazon Linux ebsnvme-id stdout for a mapping name."""
    if not text:
        return None
    for line in str(text).splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if "volume id" in lower or stripped.startswith("NVMe"):
            continue
        match = _XVD_RE.search(stripped)
        if match:
            return normalize_mapping_name(match.group(0))
        if lower.startswith("aws_ec2_nvme_device_name="):
            return normalize_mapping_name(stripped.split("=", 1)[1])
    return None


def _disk_by_path(state, path):
    path = _dev_path(path)
    for disk in state.get("disks") or []:
        if disk.get("path") == path:
            return disk
    return None


def _is_root_disk(disk, state):
    path = disk.get("path") if isinstance(disk, dict) else disk
    root = state.get("root_disk")
    if not path or not root:
        return False
    return _base_name(path) == _base_name(root)


def _fstab_for_mount(state, mount):
    for row in state.get("fstab") or []:
        if row.get("mount") == mount:
            return row
    return None


def _mount_for_path(state, mount):
    for row in state.get("mounts") or []:
        if row.get("mount") == mount:
            return row
    return None


def _fstab_uuid(entry):
    src = (entry or {}).get("src") or ""
    if _UUID_SRC_RE.match(src):
        return src.split("=", 1)[1].strip()
    return ""


def _nvme_path_for_mapping(state, device_name):
    """Resolve an AWS mapping name to a Nitro NVMe node. None on Xen."""
    aliases = mapping_aliases(device_name)
    maps = state.get("nvme_maps") or {}
    for nvme_path, mapping in maps.items():
        if not str(nvme_path).startswith("/dev/nvme"):
            continue
        if mapping_aliases(mapping) & aliases:
            return nvme_path
        if nvme_path in aliases:
            return nvme_path
    links = state.get("udev_links") or {}
    for link_name, target in links.items():
        if mapping_aliases(link_name) & aliases:
            if str(target).startswith("/dev/nvme"):
                return target
    return None


def _xen_path_for_mapping(state, device_name):
    """When there are no NVMe EBS nodes, the mapping name is the kernel device."""
    has_nvme = False
    for disk in state.get("disks") or []:
        if str(disk.get("path") or "").startswith("/dev/nvme"):
            has_nvme = True
            break
    if has_nvme:
        return None
    aliases = mapping_aliases(device_name)
    for disk in state.get("disks") or []:
        path = disk.get("path") or ""
        if mapping_aliases(path) & aliases:
            return path
    mapped = normalize_mapping_name(device_name)
    disk = _disk_by_path(state, mapped)
    if disk:
        return disk.get("path")
    return None


def match_aws_device(device_name, state):
    """Match an EC2 block-device mapping name to a whole disk that is not root.

    Nitro: NVMe vendor mapping or udev symlink to the NVMe node. Never treat
    /dev/xvdb as the mkfs target when NVMe EBS nodes exist.
    Xen: /dev/xvdX (or /dev/sdX rename) is the kernel device.
    """
    if not device_name:
        return None
    nvme = _nvme_path_for_mapping(state, device_name)
    if nvme:
        disk = _disk_by_path(state, nvme)
        if disk and not _is_root_disk(disk, state):
            return disk.get("path")
        return None
    xen = _xen_path_for_mapping(state, device_name)
    if xen:
        disk = _disk_by_path(state, xen)
        if disk and not _is_root_disk(disk, state):
            return disk.get("path")
    return None


def _nvme_node_key(path):
    match = re.search(r"nvme(\d+)n(\d+)", path or "")
    if match:
        return (int(match.group(1)), int(match.group(2)))
    return (1 << 30, 0)


def unused_ebs_nvme_disks(state, used=None):
    """Unused EBS NVMe whole disks in stable order, skipping root.

    Prefer mapping-name sort when extra disks expose the NVMe vendor mapping
    (same AWS identity field CCM EBS volumes inherit). Otherwise NVMe node
    order. Do not rank disks by size.
    """
    used = set(used or [])
    maps = state.get("nvme_maps") or {}
    candidates = []
    for disk in state.get("disks") or []:
        path = disk.get("path") or ""
        if not path.startswith("/dev/nvme"):
            continue
        if _is_root_disk(disk, state):
            continue
        if _dev_path(path) in used:
            continue
        candidates.append(disk)

    extra_maps = [maps.get(disk.get("path")) for disk in candidates if maps.get(disk.get("path"))]
    if extra_maps:
        def mapping_key(disk):
            mapping = maps.get(disk.get("path") or "") or ""
            if mapping:
                return (0, normalize_mapping_name(mapping))
            return (1, _nvme_node_key(disk.get("path") or ""))

        candidates.sort(key=mapping_key)
    else:
        candidates.sort(key=lambda disk: _nvme_node_key(disk.get("path") or ""))
    return candidates


def _item_filesystem(item):
    fstype = (item or {}).get("filesystem")
    if fstype:
        return fstype
    return "xfs"


def _item_result(item, device, status, existing_fstype="", uuid=""):
    return {
        "mount": item.get("mount"),
        "filesystem": _item_filesystem(item),
        "device": device or "",
        "status": status,
        "existing_fstype": existing_fstype or "",
        "uuid": uuid or "",
    }


def assign_disks(items, state, hostname=""):
    """Assign extra-disk items to guest whole disks. Pure function for tests.

    Return shape is {ok, error, disks}. Do not name the list key items:
    Jinja treats dict.items as the items() method, not a JSON field.

    An item whose mount is already in fstab by UUID and currently mounted is
    done. Unmatched items with device_name match AWS identity. Items without
    device_name (CCM volumes in count order) take unused EBS NVMe disks in
    mapping-name order, or NVMe node order when mapping names are absent.
    Disks that already have a filesystem are assigned without reformatting.
    If fewer candidate disks remain than unmatched items, fail naming the
    host and missing mounts.
    """
    items = list(items or [])
    state = state or {}
    host = hostname or state.get("hostname") or "host"
    assigned = []
    unmatched = []
    used = set()

    for item in items:
        mount = item.get("mount")
        fstab = _fstab_for_mount(state, mount)
        mounted = _mount_for_path(state, mount)
        uuid = _fstab_uuid(fstab) if fstab else ""
        if fstab and uuid and mounted:
            device = mounted.get("src") or mounted.get("device") or ""
            assigned.append(
                _item_result(
                    item,
                    device,
                    "mounted",
                    existing_fstype=mounted.get("fstype") or "",
                    uuid=uuid,
                )
            )
            if device:
                used.add(_dev_path(device))
                parent = _base_name(device)
                if parent.endswith("p1") or parent[-1:].isdigit():
                    # nvme0n1p1 -> nvme0n1; xvdb1 -> xvdb
                    pass
                used.add(_dev_path(parent))
            continue
        unmatched.append(item)

    missing = []
    ccm_queue = None
    for item in unmatched:
        device_name = item.get("device_name")
        path = match_aws_device(device_name, state) if device_name else None
        disk = _disk_by_path(state, path) if path else None
        if device_name:
            if not disk or _dev_path(path) in used or _is_root_disk(disk, state):
                missing.append(item.get("mount") or device_name or "?")
                continue
        else:
            if ccm_queue is None:
                ccm_queue = unused_ebs_nvme_disks(state, used)
            disk = None
            while ccm_queue:
                cand = ccm_queue.pop(0)
                cand_path = cand.get("path") or ""
                if _dev_path(cand_path) in used or _is_root_disk(cand, state):
                    continue
                disk = cand
                path = cand_path
                break
            if not disk:
                missing.append(item.get("mount") or "?")
                continue
        used.add(_dev_path(path))
        assigned.append(
            _item_result(
                item,
                path,
                "ready",
                existing_fstype=disk.get("fstype") or "",
                uuid=disk.get("uuid") or "",
            )
        )

    if missing:
        return {
            "ok": False,
            "error": "%s: not enough unused disks for mounts: %s"
            % (host, ", ".join(missing)),
            "disks": assigned,
        }
    return {"ok": True, "error": "", "disks": assigned}


def collect_guest_state(run=None):
    """Build guest state from the live system. Standard library only."""
    runner = run or _run
    state = {
        "root_disk": "",
        "disks": [],
        "nvme_maps": {},
        "udev_links": {},
        "fstab": [],
        "mounts": [],
        "hostname": os.uname()[1] if hasattr(os, "uname") else "",
    }
    state["mounts"] = _read_proc_mounts()
    state["fstab"] = _read_fstab()
    state["root_disk"] = _root_disk_from_mounts(state["mounts"])
    state["disks"] = _list_disks(runner)
    state["udev_links"] = _udev_mapping_links()
    state["nvme_maps"] = _collect_nvme_maps(state["disks"], runner, state["udev_links"])
    return state


def _run(argv):
    import subprocess

    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True
        )
        out, err = proc.communicate()
    except OSError:
        return 127, "", ""
    return proc.returncode, out or "", err or ""


def _read_proc_mounts():
    rows = []
    try:
        handle = open("/proc/mounts", "r")
    except OSError:
        return rows
    try:
        for line in handle:
            parts = line.split()
            if len(parts) < 3:
                continue
            rows.append({"src": parts[0], "mount": parts[1], "fstype": parts[2]})
    finally:
        handle.close()
    return rows


def _read_fstab():
    rows = []
    try:
        handle = open("/etc/fstab", "r")
    except OSError:
        return rows
    try:
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) < 4:
                continue
            rows.append(
                {
                    "src": parts[0],
                    "mount": parts[1],
                    "fstype": parts[2],
                    "opts": parts[3],
                }
            )
    finally:
        handle.close()
    return rows


def _root_disk_from_mounts(mounts):
    src = ""
    for row in mounts:
        if row.get("mount") == "/":
            src = row.get("src") or ""
            break
    if not src:
        return ""
    base = _base_name(src)
    if base.startswith("nvme") and "p" in base:
        return "/dev/" + base.split("p")[0]
    if base.startswith("xvd") or base.startswith("sd"):
        stripped = base.rstrip("0123456789")
        return "/dev/" + stripped
    return _dev_path(src)


def _list_disks(run):
    rc, out, _err = run(
        ["lsblk", "-dn", "-o", "NAME,TYPE,FSTYPE,UUID,SERIAL"]
    )
    disks = []
    if rc != 0:
        return disks
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name, kind = parts[0], parts[1]
        if kind != "disk":
            continue
        fstype = parts[2] if len(parts) > 2 and parts[2] != "-" else ""
        uuid = parts[3] if len(parts) > 3 and parts[3] != "-" else ""
        serial = parts[4] if len(parts) > 4 and parts[4] != "-" else ""
        # lsblk with empty FSTYPE shifts columns. Re-read via -P when unsure.
        disks.append(
            {
                "path": _dev_path(name),
                "fstype": fstype if fstype not in ("disk",) else "",
                "uuid": uuid,
                "serial": serial,
            }
        )
    rc2, out2, _err2 = run(["lsblk", "-P", "-dn", "-o", "NAME,TYPE,FSTYPE,UUID,SERIAL"])
    if rc2 == 0 and out2.strip():
        parsed = []
        for line in out2.splitlines():
            fields = {}
            for match in re.finditer(r'(\w+)="([^"]*)"', line):
                fields[match.group(1)] = match.group(2)
            if fields.get("TYPE") != "disk":
                continue
            parsed.append(
                {
                    "path": _dev_path(fields.get("NAME")),
                    "fstype": fields.get("FSTYPE") or "",
                    "uuid": fields.get("UUID") or "",
                    "serial": fields.get("SERIAL") or "",
                }
            )
        if parsed:
            return parsed
    return disks


def _udev_mapping_links():
    links = {}
    try:
        names = os.listdir("/dev")
    except OSError:
        return links
    for name in names:
        if not (name.startswith("xvd") or name.startswith("sd")):
            continue
        path = "/dev/" + name
        try:
            if os.path.islink(path):
                target = os.path.realpath(path)
                links[path] = target
        except OSError:
            continue
    return links


def _collect_nvme_maps(disks, run, udev_links):
    maps = {}
    for disk in disks:
        path = disk.get("path") or ""
        if not path.startswith("/dev/nvme") or not path.endswith("n1"):
            continue
        mapping = collect_nvme_mapping(path, run_text=run)
        if mapping:
            maps[path] = mapping
    for link_name, target in (udev_links or {}).items():
        if str(target).startswith("/dev/nvme") and target not in maps:
            maps[target] = link_name
    return maps


def _run_bytes(argv):
    import subprocess

    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = proc.communicate()
    except OSError:
        return 127, b"", b""
    return proc.returncode, out or b"", err or b""


def collect_nvme_mapping(path, run_text=None, run_bytes=None):
    """Resolve one NVMe node's AWS mapping name using documented long options."""
    text_run = run_text or _run
    bytes_run = run_bytes or _run_bytes
    rc, out, _err = text_run(["ebsnvme-id", path])
    if rc == 0:
        mapping = parse_ebsnvme_id(out)
        if mapping:
            return mapping
    rc, blob, _err = bytes_run(["nvme", "id-ctrl", "--raw-binary", path])
    if rc == 0:
        mapping = parse_id_ctrl_raw(blob)
        if mapping:
            return mapping
    rc, out, _err = text_run(["nvme", "id-ctrl", "--vendor-specific", path])
    if rc == 0:
        mapping = parse_id_ctrl_vendor_text(out)
        if mapping:
            return mapping
    return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in ("-",):
        handle = open(argv[0], "r")
        try:
            items = json.load(handle)
        finally:
            handle.close()
    else:
        items = json.load(sys.stdin)
    state = collect_guest_state()
    result = assign_disks(items, state, hostname=state.get("hostname") or "")
    json.dump(result, sys.stdout)
    sys.stdout.write("\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
