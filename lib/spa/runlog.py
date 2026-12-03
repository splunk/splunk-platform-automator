"""Per-environment JSONL run transcripts, redaction, and compact progress.

Transcripts live under ``$SPA_ENV_DIR/logs/`` (not XDG state). Clocks are local
wall time with a numeric UTC offset (never naive, never ``Z``-only).
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, TextIO

from spa.paths import SpaPaths
from spa.tfchanges import compact_tf_host_bits, format_tf_replay, load_tf_plan_json

HEARTBEAT_SECONDS = 20
META_SUFFIX = ".meta.json"
JSONL_SUFFIX = ".jsonl"

# Ordered only for provision/destroy (Terraform steps). Deploy/run groups are
# event-driven names and are not a fixed-length catalog.
PROVISION_PHASES: List[Dict[str, str]] = [
    {"id": "tf_init", "title": "Terraform init"},
    {"id": "tf_plan", "title": "Terraform plan"},
    {"id": "tf_apply", "title": "Terraform apply"},
    {"id": "wait_ssh", "title": "Wait for SSH"},
]

CCM_PHASES: List[Dict[str, str]] = [
    {"id": "ccm_create", "title": "CCM create"},
    {"id": "ccm_ready", "title": "CCM wait for ready"},
    {"id": "wait_ssh", "title": "Wait for SSH"},
]

TF_CHANGE_PHASES = {"tf_plan", "tf_apply"}

POWER_PHASES: List[Dict[str, str]] = [
    {"id": "power", "title": "Instance power"},
]

# Vagrant walks one machine at a time and prints no fixed step list, so its
# groups are event-driven per machine instead of an ordered catalog.
VAGRANT_GROUP = "vagrant"
VAGRANT_HOST_GROUP_PREFIX = "vm:"

# Events replayed as the provider's own text instead of Ansible play/task banners.
PROVIDER_SOURCE = "provider"

# Ansible's own stderr notes ("[WARNING]: ...") belong to no play or group.
NOTE_KIND = "note"

GROUP_TITLES: Dict[str, str] = {
    "host_check": "Host check",
    "preflight": "Preflight / readiness",
    "os": "OS and host prep",
    "linkpage": "Host link page",
    "binary": "Splunk install",
    "role_deployment_server": "Deployment server",
    "role_license_manager": "License manager",
    "role_cluster_manager": "Cluster manager",
    "role_indexer": "Indexers",
    "role_deployer": "Deployer",
    "role_search_head": "Search heads",
    "role_monitoring_console": "Monitoring console",
    "role_heavy_forwarder": "Heavy forwarders",
    "role_universal_forwarder": "Universal forwarders",
    "baseconfig": "Baseconfig apps",
    "conf": "Extra Splunk conf",
    "other_roles": "Helper roles (LDAP)",
    "apps": "App deployment",
    "apps_precheck": "App deployment · App preflight",
    "apps_clients": "App deployment · Deployment-client detection",
    "apps_ds": "App deployment · Deployment Server apps",
    "apps_cm": "App deployment · Cluster Manager apps",
    "apps_shc": "App deployment · Search Head Cluster apps",
    "apps_direct": "App deployment · Direct host apps",
    "apps_premium_itsi": "App deployment · Premium apps (ITSI)",
    "apps_premium_es": "App deployment · Premium apps (ES)",
    "apps_content_packs": "App deployment · Content packs",
    "apps_cp_api": "App deployment · Content pack API",
    "apps_post_restart": "App deployment · Post-restart playbooks",
    "apps_summary": "App deployment · App summary",
    "apps_remove": "Remove apps",
    "upgrade_splunk": "Upgrade Splunk",
    "upgrade_distributed_cm": "Upgrade cluster manager",
    "upgrade_distributed_sh": "Upgrade search heads",
    "upgrade_idxc_begin": "Indexer rolling upgrade · Begin",
    "upgrade_idxc_peers": "Indexer rolling upgrade · Peers",
    "upgrade_idxc_end": "Indexer rolling upgrade · End",
    "upgrade_shc_begin": "Search head rolling upgrade · Begin",
    "upgrade_shc_members": "Search head rolling upgrade · Members",
    "upgrade_shc_end": "Search head rolling upgrade · End",
    "tf_init": "Terraform init",
    "tf_plan": "Terraform plan",
    "tf_apply": "Terraform apply",
    "wait_ssh": "Wait for SSH",
    "ccm_create": "CCM create",
    "ccm_ready": "CCM wait for ready",
    "power": "Instance power",
    VAGRANT_GROUP: "Vagrant",
    "cup_connect": "Cup connect",
}

PLAYBOOK_GROUP = {
    "preflight_deploy": "preflight",
    "setup_common": "os",
    "create_linkpage": "linkpage",
    "splunk_install": "binary",
    "splunk_setup_conf": "conf",
    "setup_other_roles": "other_roles",
    "splunk_apps_deploy": "apps",
    "splunk_apps_remove": "apps_remove",
    "aws_provision": "tf_init",
    "aws_destroy": "tf_apply",
    "aws_wait_hosts": "wait_ssh",
    "upgrade_splunk": "upgrade_splunk",
    "cup_connect": "cup_connect",
}

ROLE_PLAY_GROUP = (
    ("deployment server", "role_deployment_server"),
    ("license manager", "role_license_manager"),
    ("cluster manager", "role_cluster_manager"),
    ("cluster master", "role_cluster_manager"),
    ("indexer", "role_indexer"),
    ("deployer", "role_deployer"),
    ("search head", "role_search_head"),
    ("monitoring console", "role_monitoring_console"),
    ("heavy forwarder", "role_heavy_forwarder"),
    ("universal forwarder", "role_universal_forwarder"),
)

ROLE_NAME_GROUP = {
    "deployment_server": "role_deployment_server",
    "license_manager": "role_license_manager",
    "cluster_manager": "role_cluster_manager",
    "cluster_master": "role_cluster_manager",
    "indexer": "role_indexer",
    "deployer": "role_deployer",
    "search_head": "role_search_head",
    "monitoring_console": "role_monitoring_console",
    "heavy_forwarder": "role_heavy_forwarder",
    "universal_forwarder": "role_universal_forwarder",
    "universal_forwarder_windows": "role_universal_forwarder",
}

# Kept for tests / callers that still import the old names.
DEPLOY_PHASES: List[Dict[str, str]] = [
    {"id": key, "title": GROUP_TITLES[key]}
    for key in (
        "preflight",
        "os",
        "linkpage",
        "binary",
        "role_deployment_server",
        "role_license_manager",
        "role_cluster_manager",
        "role_indexer",
        "role_deployer",
        "role_search_head",
        "role_monitoring_console",
        "role_heavy_forwarder",
        "role_universal_forwarder",
        "baseconfig",
        "conf",
        "other_roles",
        "apps",
    )
]
PLAYBOOK_PHASE = dict(PLAYBOOK_GROUP)
PLAY_NAME_PHASE = tuple(ROLE_PLAY_GROUP)

CALLBACK_EVENT_PREFIX = "SPA_JSONL_EVENT="
_REDACT = "***"
_SECRET_STATUS = frozenset({"not", "set", "true", "false", "none", "null", "unset"})
_SECRET_LINE = re.compile(
    r"(?i)((?:password|passwd|secret|token|api[_-]?key|access[_-]?key|"
    r"secret[_-]?access[_-]?key|vault[_-]?password|authorization|bearer)"
    r"\s*[=:]\s*)(\S+)"
)
_AWS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_AWS_SECRET = re.compile(r"(?i)(aws_secret_access_key\s*[=:]\s*)(\S+)")
_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE|RSA PRIVATE KEY)"
    r"-----.*?-----END [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE|RSA PRIVATE KEY)-----",
    re.DOTALL,
)
_VAULT = re.compile(r"\$ANSIBLE_VAULT;[^\n]+(?:\n[0-9a-fA-F]+)+")
_LICENSE_XML = re.compile(r"(?is)<license\b[^>]*>.*?</license>")
_BEARER = re.compile(r"(?i)\b(bearer\s+)([a-z0-9._\-]+)")
_SPLUNK_CLI_SECRET = re.compile(
    r"(?i)(-(?:auth|remotePassword|password|secret)\s+)(?:'[^']*'|\"[^\"]*\"|\S+)"
)
_UPGRADE_VERSION = re.compile(
    r"^Upgrade (?P<product>\S+) from version '(?P<from>[^']+)' "
    r"to version '(?P<to>[^']+)'$"
)
_UPGRADE_CURRENT = re.compile(
    r"^Installed version '(?P<from>[^']+)' is equal to upgrade version "
    r"'(?P<to>[^']+)' -> nothing to upgrade$"
)


def now_local(clock: Optional[Callable[[], datetime]] = None) -> datetime:
    """Controller-local time with an explicit offset (honors TZ)."""
    if clock is not None:
        stamp = clock()
        if stamp.tzinfo is None:
            return stamp.astimezone()
        return stamp
    return datetime.now().astimezone()


def format_event_time(stamp: Optional[datetime] = None) -> str:
    """ISO-8601 with milliseconds and numeric offset, never Z."""
    local = stamp if stamp is not None else now_local()
    if local.tzinfo is None:
        local = local.astimezone()
    offset = local.utcoffset()
    if offset is None:
        offset = timedelta(0)
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    base = local.replace(tzinfo=None, microsecond=(local.microsecond // 1000) * 1000)
    return "%s.%03d%s%02d:%02d" % (
        base.strftime("%Y-%m-%dT%H:%M:%S"),
        local.microsecond // 1000,
        sign,
        hours,
        minutes,
    )


def run_script_token(playbook: str) -> str:
    """Filename token for the playbook that was run."""
    stem = Path(str(playbook or "")).stem
    return re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")


def format_run_id_stamp(stamp: Optional[datetime] = None) -> str:
    """Filename-safe local stamp: 2026-09-17T170200+0200."""
    local = stamp if stamp is not None else now_local()
    if local.tzinfo is None:
        local = local.astimezone()
    offset = local.utcoffset()
    if offset is None:
        offset = timedelta(0)
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return "%s%s%02d%02d" % (local.strftime("%Y-%m-%dT%H%M%S"), sign, hours, minutes)


def transcript_clock(event_time: str) -> str:
    """Clock portion of a stored event time, including milliseconds."""
    text = str(event_time or "")
    if "T" in text:
        return text.split("T", 1)[1]
    return text


def paint_ansible_line(text: str) -> str:
    """Color one plain Ansible line. The stored transcript stays uncolored."""
    body = text.lstrip()
    if body.startswith("PLAY [") or body.startswith("TASK ["):
        color = "cyan"
    elif body.startswith("ok:"):
        color = "green"
    elif body.startswith("changed:"):
        color = "yellow"
    elif body.startswith(("fatal:", "failed:", "ERROR!")):
        color = "red"
    else:
        return text
    return _paint(text, color, True)


def format_headline_time(stamp: Optional[datetime] = None) -> str:
    local = stamp if stamp is not None else now_local()
    if local.tzinfo is None:
        local = local.astimezone()
    offset = local.utcoffset() or timedelta(0)
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return "%s%s%02d:%02d" % (local.strftime("%H:%M:%S"), sign, hours, minutes)


def redact(value: Any) -> Any:
    """Strip secrets from strings nested in JSON-able structures."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        return {str(key): redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    text = str(value)
    text = _PEM.sub("-----BEGIN [REDACTED]-----", text)
    text = _VAULT.sub("$ANSIBLE_VAULT;[REDACTED]", text)
    text = _LICENSE_XML.sub("<license>[REDACTED]</license>", text)
    text = _AWS_KEY.sub(_REDACT, text)
    text = _AWS_SECRET.sub(r"\1" + _REDACT, text)
    text = _BEARER.sub(r"\1" + _REDACT, text)
    text = _SPLUNK_CLI_SECRET.sub(r"\1" + _REDACT, text)
    def _keep_status_or_redact(match: re.Match[str]) -> str:
        value = match.group(2)
        if value.lower().strip(".,;:") in _SECRET_STATUS:
            return match.group(0)
        return match.group(1) + _REDACT

    text = _SECRET_LINE.sub(_keep_status_or_redact, text)
    return text


def logs_dir(paths: SpaPaths) -> Path:
    return Path(paths.spa_env_dir) / "logs"


class LifecycleInProgress(Exception):
    """A provision, deploy, or destroy process holds the environment lock."""


_LIFECYCLE_COMMANDS = frozenset({"provision", "deploy", "destroy"})


def claim_lifecycle_lock(paths: SpaPaths, command: str):
    """Hold provision, deploy, or destroy until the returned file is closed.

    The lock is the open file. Aborting or killing the process releases it.
    The file may stay behind. A log with an empty end time does not hold it.
    """
    if command not in _LIFECYCLE_COMMANDS:
        raise ValueError(command)
    folder = logs_dir(paths)
    folder.mkdir(parents=True, exist_ok=True)
    handle = (folder / ".lifecycle.lock").open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.seek(0)
        text = handle.read().strip()
        handle.close()
        running = text.split()[0] if text else ""
        if running not in _LIFECYCLE_COMMANDS:
            running = "command"
        raise LifecycleInProgress("A %s is already running." % running)
    handle.seek(0)
    handle.truncate()
    handle.write(command + "\n")
    handle.flush()
    return handle


def _stem(path: str) -> str:
    if not path:
        return ""
    return Path(str(path)).stem.lower().replace("-", "_")


def _capitalize_phrase(text: str) -> str:
    """Capitalize the first letter of a compact-line phrase. Host names stay as written."""
    text = str(text or "")
    if not text:
        return text
    return text[:1].upper() + text[1:]


def group_title(phase_id: Optional[str]) -> str:
    if not phase_id:
        return ""
    if phase_id.startswith("upgrade_step:"):
        return "Upgrade Splunk · " + _capitalize_phrase(phase_id[len("upgrade_step:") :])
    if phase_id.startswith("upgrade_distributed_cm:"):
        return "Upgrade cluster manager · " + _capitalize_phrase(
            phase_id[len("upgrade_distributed_cm:") :]
        )
    for prefix, title in (
        ("upgrade_idxc_peers:", "Indexer rolling upgrade"),
        ("upgrade_shc_members:", "Search head rolling upgrade"),
        ("upgrade_distributed_sh:", "Upgrade search heads"),
        ("upgrade_splunk:", "Upgrade Splunk"),
    ):
        if phase_id.startswith(prefix):
            rest = phase_id[len(prefix) :]
            host, sep, step = rest.partition(":")
            if sep and step:
                return "%s · %s · %s" % (title, host, _capitalize_phrase(step))
            return "%s · %s" % (title, rest)
    if phase_id in GROUP_TITLES:
        return GROUP_TITLES[phase_id]
    if phase_id.startswith("play:"):
        return _capitalize_phrase(phase_id[5:])
    if phase_id.startswith(VAGRANT_HOST_GROUP_PREFIX):
        return "VM " + phase_id[len(VAGRANT_HOST_GROUP_PREFIX) :]
    text = str(phase_id).replace("_", " ").replace("-", " ")
    return text[:1].upper() + text[1:] if text else str(phase_id)


def compact_task_title(task: str) -> str:
    text = str(task or "").strip()
    if text.lower().startswith("call "):
        text = text[5:].strip()
    return text.replace("_", " ").replace("-", " ")


def _task_leaf(task: str) -> str:
    """Drop a leading ``role : `` so version matching sees the task name."""
    text = str(task or "").strip()
    marker = " : "
    if marker in text:
        text = text.split(marker, 1)[1].strip()
    return text


_UPGRADE_PROCEDURE_STEMS = frozenset(
    {
        "upgrade",
        "upgrade_software",
        "upgrade_idxc_rolling_upgrade",
        "upgrade_shc_rolling_upgrade",
    }
)


def host_only_upgrade_phase(phase_id: Optional[str]) -> bool:
    """A rolling host line with no include step.

    The parent line is ``... · host · Step``. `` · `` is three characters and the
    normal gap before the counters is two, so one extra space puts ``Tasks``
    under that step word.
    """
    if not phase_id:
        return False
    for prefix in (
        "upgrade_idxc_peers:",
        "upgrade_shc_members:",
        "upgrade_distributed_sh:",
        "upgrade_splunk:",
    ):
        if phase_id.startswith(prefix):
            rest = phase_id[len(prefix) :]
            return bool(rest) and ":" not in rest
    return False


def upgrade_step_phase(phase_id: Optional[str]) -> bool:
    """True when a phase id is one include step, not a host-only rolling line."""
    if not phase_id:
        return False
    if phase_id.startswith("upgrade_step:") or phase_id.startswith("upgrade_distributed_cm:"):
        return True
    for prefix in ("upgrade_idxc_peers:", "upgrade_shc_members:", "upgrade_distributed_sh:"):
        if phase_id.startswith(prefix) and ":" in phase_id[len(prefix) :]:
            return True
    return False


def upgrade_version_fields(task: str, msg: Any) -> Dict[str, Any]:
    text = str(msg or "").strip()
    leaf = _task_leaf(task)
    match = None
    current = False
    if leaf == "Display upgrade version info":
        match = _UPGRADE_VERSION.match(text)
    elif "not upgrading" in leaf.lower():
        match = _UPGRADE_CURRENT.match(text)
        current = bool(match)
    if match is None:
        return {}
    fields: Dict[str, Any] = {
        "upgrade_product": match.groupdict().get("product") or "splunk",
        "upgrade_from": match.group("from"),
        "upgrade_to": match.group("to"),
    }
    if current:
        fields["upgrade_current"] = True
    return fields


def phases_for_command(command: str, provider: str = "") -> List[Dict[str, str]]:
    if command in {"provision", "destroy"}:
        # Terraform runs a known sequence; Vagrant does not. CCM is HTTP poll.
        if provider == "virtualbox":
            return []
        if provider == "ccm":
            return list(CCM_PHASES) if command == "provision" else []
        return list(PROVISION_PHASES)
    if command in {"suspend", "resume"}:
        return list(POWER_PHASES)
    return []


def map_phase(
    *,
    command: str,
    playbook: str = "",
    play: str = "",
    task: str = "",
    role: str = "",
    tags: Optional[Sequence[str]] = None,
    parent_playbook: str = "",
    play_file: str = "",
    task_file: str = "",
    role_path: str = "",
    provider: str = "",
    host: str = "",
    kind: str = "",
) -> Optional[str]:
    """Map Ansible (or provider) context to a stable named group id."""
    origin = _stem(play_file) or _stem(playbook)
    entry = _stem(parent_playbook) or _stem(playbook)
    role_l = (role or "").lower()
    role_path_l = (role_path or "").replace("\\", "/").lower()
    task_file_l = (task_file or "").replace("\\", "/").lower()
    task_l = (task or "").lower()
    play_l = (play or "").lower()
    tagset = {str(item).lower() for item in (tags or [])}

    if command in {"provision", "destroy"}:
        if provider == "virtualbox":
            # Vagrant lines already carry the machine group they belong to.
            return None
        if provider == "ccm":
            return None
        mapped = PLAYBOOK_GROUP.get(origin) or PLAYBOOK_GROUP.get(entry)
        return _provision_phase_from_task(task or play, mapped)
    if command in {"suspend", "resume"}:
        return "power"
    if command == "validate":
        return None

    verification = _verification_stem(parent_playbook, playbook, play_file)
    if verification:
        return verification

    overlay = _overlay_group(role_l, role_path_l, task_file_l, task_l, tagset)
    if overlay:
        return overlay

    if origin in {"splunk_apps_deploy", "splunk_apps_remove"}:
        apps = _apps_play_group(play_l, origin)
        if apps:
            return apps

    if origin == "splunk_setup_roles":
        return _role_from_play(play_l) or ROLE_NAME_GROUP.get(role_l) or "role_deployment_server"

    if origin.startswith("upgrade_") or entry.startswith("upgrade_"):
        return _upgrade_group(
            origin or entry,
            play_l,
            task_file_l,
            task_l,
            task=task,
            host=str(host or ""),
            kind=str(kind or ""),
        )

    if origin in PLAYBOOK_GROUP:
        return PLAYBOOK_GROUP[origin]

    role_group = _role_from_play(play_l) or ROLE_NAME_GROUP.get(role_l)
    if role_group:
        return role_group
    apps = _apps_play_group(play_l, origin)
    if apps:
        return apps

    if play:
        return "play:" + play
    if origin:
        return origin
    if task_l:
        return "run"
    return None


def _verification_stem(*paths: str) -> Optional[str]:
    """Playbook stem when spa run is a verification playbook, else None."""
    for item in paths:
        text = str(item or "").replace("\\", "/").lower()
        if not text:
            continue
        if "/verification/" in text or text.startswith("verification/"):
            return _stem(item)
    return None


def _overlay_group(
    role_l: str,
    role_path_l: str,
    task_file_l: str,
    task_l: str,
    tagset: set,
) -> Optional[str]:
    blob = " ".join((role_l, role_path_l, task_file_l, task_l))
    if "cp_api_install" in blob:
        return "apps_cp_api"
    if "apps_itsi_content_pack" in blob or "process_direct_app_apply_content_pack" in blob:
        return "apps_content_packs"
    if (
        "apps_itsi" in role_l
        or "/apps_itsi/" in role_path_l
        or "process_direct_app_apply_itsi" in blob
        or "itsi_install" in blob
        or "verify_premium_app" in blob
    ) and "content_pack" not in blob:
        return "apps_premium_itsi"
    if (
        "apps_es" in role_l
        or "/apps_es/" in role_path_l
        or "process_direct_app_apply_es" in blob
        or "es_install" in blob
        or "verify_premium_es" in blob
    ):
        return "apps_premium_es"
    if (
        "splunk_baseconfig" in tagset
        or "baseconfig_app" in role_l
        or "baseconfig_app" in role_path_l
        or "org_" in task_l
    ):
        return "baseconfig"
    return None


def _apps_play_group(play_l: str, origin: str) -> Optional[str]:
    if origin == "splunk_apps_remove":
        return "apps_remove"
    if "pre-deployment" in play_l:
        return "apps_precheck"
    if "deployment client" in play_l:
        return "apps_clients"
    if "deploy apps to deployment server" in play_l:
        return "apps_ds"
    if "deploy apps to cluster manager" in play_l:
        return "apps_cm"
    if "deploy apps to deployer" in play_l:
        return "apps_shc"
    if "directly to hosts" in play_l:
        return "apps_direct"
    if "post-restart" in play_l:
        return "apps_post_restart"
    if play_l == "deployment summary" or play_l.endswith("deployment summary"):
        return "apps_summary"
    if origin == "splunk_apps_deploy":
        return "apps"
    return None


def _role_from_play(play_l: str) -> Optional[str]:
    for needle, phase in ROLE_PLAY_GROUP:
        if needle in play_l:
            return phase
    return None


def _upgrade_step_id(phase: str, task_file_l: str, task: str, host: str) -> Optional[str]:
    """Phase for one task on the upgrade procedure file.

    Nested files stay on the open step because they are not in this set.
    Parallel upgrade_splunk shares one line; rolling plays keep the host.
    """
    if _stem(task_file_l) not in _UPGRADE_PROCEDURE_STEMS:
        return None
    label = compact_task_title(_task_leaf(task)) or "upgrade"
    if phase == "upgrade_splunk":
        return "upgrade_step:" + label
    if phase == "upgrade_distributed_cm":
        return phase + ":" + label
    if host:
        return "%s:%s:%s" % (phase, host, label)
    return None


def _upgrade_group(
    origin: str,
    play_l: str,
    task_file_l: str,
    task_l: str,
    *,
    task: str = "",
    host: str = "",
    kind: str = "",
) -> Optional[str]:
    blob = play_l + " " + task_file_l
    phase: str
    if origin == "upgrade_distributed":
        if "search" in play_l:
            phase = "upgrade_distributed_sh"
        else:
            phase = "upgrade_distributed_cm"
    elif origin == "upgrade_idxc_rolling":
        if "begin" in blob:
            return "upgrade_idxc_begin"
        if "end" in blob:
            return "upgrade_idxc_end"
        phase = "upgrade_idxc_peers"
    elif origin == "upgrade_shc_rolling":
        if "begin" in blob:
            return "upgrade_shc_begin"
        if "end" in blob:
            return "upgrade_shc_end"
        phase = "upgrade_shc_members"
    else:
        phase = "upgrade_splunk"
    step = _upgrade_step_id(phase, task_file_l, task or task_l, host)
    if step:
        return step
    host_split_phases = {
        "upgrade_idxc_peers",
        "upgrade_shc_members",
        "upgrade_distributed_sh",
        "upgrade_splunk",
    }
    if kind in {"play_start", "task_start"} and phase in host_split_phases:
        return None
    if phase == "upgrade_splunk":
        if not kind:
            return phase
        if "display upgrade version info" in task_l:
            label = compact_task_title(_task_leaf(task or task_l)) or "Display upgrade version info"
            return "upgrade_step:" + label
        return None
    if host and phase in host_split_phases:
        return "%s:%s" % (phase, host)
    return phase


def _provision_phase_from_task(task: str, fallback: Optional[str] = None) -> str:
    lower = (task or "").lower()
    if "wait" in lower or "ssh" in lower:
        return "wait_ssh"
    if "plan" in lower:
        return "tf_plan"
    if "apply" in lower or "destroy" in lower or "present" in lower:
        return "tf_apply"
    if "init" in lower or "link terraform" in lower or "tfvars" in lower:
        return "tf_init"
    return fallback or "tf_init"


def _phase_catalog(command: str, playbook: str, provider: str = "") -> List[Dict[str, str]]:
    return phases_for_command(command, provider)


# Vagrant prefixes machine output with "==> name:" and indents continuation
# lines ("    name: SSH address: ..."). Anything else is a run-wide message.
_VAGRANT_MACHINE_LINE = re.compile(r"^(?:==>|\s{2,})\s*(?P<host>[^\s:]+):\s*(?P<text>.*)$")
_VAGRANT_BRINGING_UP = re.compile(r"^Bringing machine '(?P<host>[^']+)' up\b")
# Plugins such as vagrant-vbguest label their own lines "[machine] ...".
_VAGRANT_PLUGIN_LINE = re.compile(r"^\[(?P<host>[^\]\s]+)\]\s*(?P<text>.*)$")
# Box downloads rewrite a percentage line with \r; each rewrite reaches us as
# its own line, and keeping them would count download ticks as steps.
_VAGRANT_TRANSIENT_LINE = re.compile(r"^progress:\s*\d+%", re.IGNORECASE)
# Vagrant's own notices use these names where a machine name would be.
_VAGRANT_PSEUDO_HOSTS = frozenset({"vagrant", "default"})
_VAGRANT_FAILURE_PATTERNS = (
    re.compile(r"^error\b", re.IGNORECASE),
    re.compile(r"^fatal\b", re.IGNORECASE),
    re.compile(r"there was an error", re.IGNORECASE),
    re.compile(r"vagrant failed to", re.IGNORECASE),
    re.compile(r"could not be found", re.IGNORECASE),
    re.compile(r"timed out", re.IGNORECASE),
    re.compile(r"non-zero exit status", re.IGNORECASE),
    re.compile(r"^stderr:", re.IGNORECASE),
)


def vagrant_failure_line(text: str) -> bool:
    return any(pattern.search(text) for pattern in _VAGRANT_FAILURE_PATTERNS)


def vagrant_event(line: str) -> Optional[Dict[str, Any]]:
    """Turn one ``vagrant up``/``destroy`` output line into a run event.

    Machine-prefixed lines open a group per machine; run-wide lines (box
    downloads, plugin notices) fold into whichever group is already open.
    """
    raw = line.rstrip("\n")
    if not raw.strip():
        return None
    host = ""
    text = raw.strip()
    machine = _VAGRANT_MACHINE_LINE.match(raw) or _VAGRANT_PLUGIN_LINE.match(text)
    if machine:
        host = machine.group("host")
        text = machine.group("text").strip()
    else:
        bringing = _VAGRANT_BRINGING_UP.match(text)
        if bringing:
            host = bringing.group("host")
    if host in _VAGRANT_PSEUDO_HOSTS:
        host = ""
    if not text or _VAGRANT_TRANSIENT_LINE.match(text):
        return None
    failed = vagrant_failure_line(text)
    event: Dict[str, Any] = {
        "source": PROVIDER_SOURCE,
        "task": text,
        "msg": text,
        "status": "failed" if failed else "ok",
        # Counting every Vagrant line as a host result would report a result
        # per printed line; steps are tasks, and only failures name a host.
        "kind": "host_result" if failed else "task_start",
    }
    if host:
        event["phase"] = VAGRANT_HOST_GROUP_PREFIX + host
        if failed:
            event["host"] = host
    return event


# Providers that stream their own CLI output instead of Ansible callback JSONL.
PROVIDER_LINE_EVENTS: Dict[str, Callable[[str], Optional[Dict[str, Any]]]] = {
    "virtualbox": vagrant_event,
}

# Group for provider output printed before (or outside of) any machine.
PROVIDER_BASE_GROUP: Dict[str, str] = {"virtualbox": VAGRANT_GROUP}


_ANSI = {
    "cyan": "\033[36m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "dim": "\033[2m",
    "reset": "\033[0m",
}


def want_color(stream: Optional[TextIO] = None, *, agent: bool = False) -> bool:
    if agent:
        return False
    if (os.environ.get("NO_COLOR") or "").strip():
        return False
    if (os.environ.get("ANSIBLE_NOCOLOR") or "").strip():
        return False
    if (os.environ.get("TERM") or "") == "dumb":
        return False
    target = stream if stream is not None else sys.stderr
    return bool(getattr(target, "isatty", lambda: False)())


def want_live_cr(stream: Optional[TextIO] = None, *, agent: bool = False) -> bool:
    if agent:
        return False
    target = stream if stream is not None else sys.stderr
    return bool(getattr(target, "isatty", lambda: False)())


def _paint(text: str, color: str, enabled: bool) -> str:
    if not enabled or not color:
        return text
    return "%s%s%s" % (_ANSI.get(color, ""), text, _ANSI["reset"])


# Colors plus cursor/erase controls: Vagrant clears the line while it rewrites
# download progress, and a bare "\033[K" would otherwise land in the log.
_ANSI_RE = re.compile(r"\033\[[0-9;?]*[a-zA-Z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return "%ss" % total
    return "%dm%02ds" % (total // 60, total % 60)


_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
_RUNNING_HOST = re.compile(r"^\s*-\s+(\S+):\s+running\b")


def _managed_config_hosts(paths: SpaPaths) -> List[str]:
    """Managed host names from splunk_config.yml. External hosts are skipped."""
    import yaml

    path = paths.config_file
    if not path.is_file():
        return []
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(document, dict):
        return []
    from spa.providers.classify import classify_hostnames

    managed, _external = classify_hostnames(document)
    return [name for name in managed if name not in _LOCAL_HOSTS]

_ROLE_SENTENCES = {
    "role_deployment_server": "Configuring the deployment server.",
    "role_license_manager": "Configuring the license manager.",
    "role_cluster_manager": "Configuring the cluster manager.",
    "role_indexer": "Configuring indexers.",
    "role_deployer": "Configuring the deployer.",
    "role_search_head": "Configuring search heads.",
    "role_monitoring_console": "Configuring the monitoring console.",
    "role_heavy_forwarder": "Configuring heavy forwarders.",
    "role_universal_forwarder": "Configuring universal forwarders.",
}

# Printed when the role's own tasks finish with nothing changed.
# Opening checks (splunk_common, "Start role tasks") do not count.
_ALREADY_ROLE_SENTENCES = {
    "role_deployment_server": "The deployment server is already configured.",
    "role_license_manager": "The license manager is already configured.",
    "role_cluster_manager": "The cluster manager is already configured.",
    "role_indexer": "The indexers are already configured.",
    "role_deployer": "The deployer is already configured.",
    "role_search_head": "The search heads are already configured.",
    "role_monitoring_console": "The monitoring console is already configured.",
    "role_heavy_forwarder": "The heavy forwarders are already configured.",
    "role_universal_forwarder": "The universal forwarders are already configured.",
}

# These phases sit inside a role play. Leaving for one of them does not
# mean the role is finished.
_ROLE_PAUSE_PHASES = frozenset(
    {
        "baseconfig",
        "apps_premium_itsi",
        "apps_premium_es",
        "apps_content_packs",
        "apps_cp_api",
    }
)

_PHASE_SENTENCES = {
    "ccm_create": "Creating the CCM lab.",
    "ccm_ready": "Waiting for CCM instances.",
    "conf": "Configuring Splunk.",
    "other_roles": "Configuring helper roles.",
    "baseconfig": "Installing baseconfig apps.",
    "apps_ds": "Installing deployment server apps.",
    "apps_cm": "Installing cluster manager apps.",
    "apps_shc": "Installing search head cluster apps.",
    "apps_premium_itsi": "Installing ITSI.",
    "apps_premium_es": "Installing Enterprise Security.",
    "apps_content_packs": "Installing content packs.",
    "apps_cp_api": "Installing content packs.",
    "apps": "Installing apps.",
    "apps_remove": "Removing apps.",
}

_RUN_PLAYBOOK_SENTENCES = {
    "splunk_start": "Starting Splunk on %s.",
    "splunk_stop": "Stopping Splunk on %s.",
    "splunk_restart": "Restarting Splunk on %s.",
    "splunk_remove": "Removing Splunk on %s.",
    "splunk_license": "Installing the license on %s.",
    "splunk_certs_web": "Installing certificates on %s.",
    "splunk_certs_inputs": "Installing certificates on %s.",
    "splunk_backup_etc": "Backing up %s.",
    "splunk_backup_cleanup": "Cleaning up backups on %s.",
}

# Short bookkeeping. A phase_start here is not an agent sentence.
_SILENT_PHASES = frozenset(
    {
        "preflight",
        "linkpage",
        "apps_precheck",
        "apps_clients",
        "apps_post_restart",
        "apps_summary",
        "host_check",
        "tf_init",
        "tf_plan",
        "wait_ssh",
        "power",
    }
)


def _role_body_task(task: str) -> bool:
    """True for a role's own task. Shared checks and the role banner are not it."""
    text = task.lower()
    if not text.strip():
        return False
    if "splunk_common" in text:
        return False
    if "start role tasks" in text:
        return False
    return True


def _running_host_names(event: Mapping[str, Any]) -> List[str]:
    """Host names from a readiness message. Addresses in that message stay out."""
    msg = event.get("msg")
    lines = msg if isinstance(msg, list) else str(msg or "").splitlines()
    names: List[str] = []
    for line in lines:
        match = _RUNNING_HOST.match(str(line))
        if match:
            names.append(match.group(1))
    return names


def _event_host(event: Mapping[str, Any]) -> str:
    host = str(event.get("host") or "").strip()
    if host in _LOCAL_HOSTS:
        return ""
    return host


def _event_phase(event: Mapping[str, Any]) -> str:
    return str(event.get("phase") or event.get("phase_id") or "")


def _event_task(event: Mapping[str, Any]) -> str:
    return str(event.get("task") or "")


def _playbook_stem(playbook: str) -> str:
    return Path(str(playbook or "")).stem


def _upgrade_host(phase: str, prefix: str, host: str) -> str:
    if host:
        return host
    rest = phase[len(prefix) :]
    name, _sep, _step = rest.partition(":")
    return name


def _upgrade_sentence(phase: str, host: str) -> Optional[str]:
    if phase.startswith("upgrade_idxc_peers:"):
        target = _upgrade_host(phase, "upgrade_idxc_peers:", host)
        if target:
            return "Upgrading indexer %s." % target
    if phase.startswith("upgrade_shc_members:"):
        target = _upgrade_host(phase, "upgrade_shc_members:", host)
        if target:
            return "Upgrading search head %s." % target
    if phase.startswith("upgrade_distributed_sh:"):
        target = _upgrade_host(phase, "upgrade_distributed_sh:", host)
        if target:
            return "Upgrading search head %s." % target
    if phase == "upgrade_distributed_cm" or phase.startswith("upgrade_distributed_cm:"):
        return "Upgrading the cluster manager."
    if phase == "upgrade_splunk" or phase.startswith("upgrade_step:") or phase.startswith("upgrade_splunk:"):
        if host:
            return "Upgrading Splunk on %s." % host
    return None


def _infer_kind(raw: Dict[str, Any], status: str) -> str:
    kind = str(raw.get("kind") or "")
    if kind:
        return kind
    if status in {"phase_start", "phase_end", "heartbeat", "tf_changes"}:
        return status
    if raw.get("recap"):
        return "recap"
    if raw.get("host"):
        return "host_result"
    if raw.get("play") and not raw.get("task"):
        return "play_start"
    return "task_start"


def _display_ansible_line(event: Dict[str, Any], *, timestamps: bool, color: bool) -> str:
    text = str(event.get("text") or "")
    shown = paint_ansible_line(text) if color and text.strip() else text
    if timestamps and text.strip() and event.get("time"):
        shown = "%s  %s" % (transcript_clock(str(event["time"])), shown)
    return shown


def render_replay_text(
    events: Sequence[Dict[str, Any]],
    *,
    timestamps: bool = False,
    color: bool = False,
) -> str:
    """Reconstruct Ansible-style (and Terraform) text from JSONL objects."""
    native = [
        event for event in events if str(event.get("kind") or "") == "ansible_output"
    ]
    if native:
        return "".join(
            _display_ansible_line(event, timestamps=timestamps, color=color) + "\n"
            for event in native
        )

    chunks: List[str] = []
    last_task = None
    for event in events:
        kind = str(event.get("kind") or _infer_kind(event, str(event.get("status") or "")))
        if event.get("source") == PROVIDER_SOURCE or kind == NOTE_KIND:
            # Vagrant lines and Ansible warnings are already readable text.
            text = str(event.get("msg") or event.get("task") or "").strip()
            if text:
                chunks.append(text)
            continue
        if kind == "tf_changes":
            summary = event.get("tf_summary") or {
                "hosts": event.get("hosts") or [],
                "other": event.get("other") or [],
            }
            chunks.append(format_tf_replay(summary).rstrip("\n"))
            continue
        if kind == "play_start":
            play = event.get("play") or "play"
            last_task = None
            chunks.append("PLAY [%s] %s" % (play, "*" * max(10, 60 - len(str(play)))))
            continue
        if kind == "task_start" and not event.get("handler"):
            task = event.get("task") or ""
            if task and task != last_task:
                last_task = task
                chunks.append("TASK [%s] %s" % (task, "*" * max(10, 60 - len(str(task)))))
            continue
        if kind == "host_result":
            host = event.get("host") or ""
            status = str(event.get("status") or "ok")
            if event.get("handler") or not host:
                continue
            if status == "changed":
                chunks.append("changed: [%s]" % host)
            elif status == "failed":
                chunks.append("fatal: [%s]: FAILED! => %s" % (host, event.get("msg") or ""))
            elif status == "unreachable":
                chunks.append("fatal: [%s]: UNREACHABLE! => %s" % (host, event.get("msg") or ""))
            elif status == "skipped":
                chunks.append("skipping: [%s]" % host)
            else:
                chunks.append("ok: [%s]" % host)
            continue
        if kind == "recap":
            chunks.append("PLAY RECAP %s" % ("*" * 60))
            recap = event.get("recap") or {}
            if isinstance(recap, dict):
                for host, stats in recap.items():
                    if not isinstance(stats, dict):
                        chunks.append("%s" % host)
                        continue
                    chunks.append(
                        "%-26s : ok=%-4s changed=%-4s unreachable=%-4s failed=%-4s"
                        % (
                            host,
                            stats.get("ok", 0),
                            stats.get("changed", 0),
                            stats.get("unreachable", 0),
                            stats.get("failures", stats.get("failed", 0)),
                        )
                    )
            continue
    if not chunks:
        return ""
    return "\n".join(chunks) + "\n"


def replay_jsonl(path: Path, *, timestamps: bool = False, color: bool = False) -> str:
    if not path.is_file():
        return ""
    events: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            events.append(row)
    return render_replay_text(events, timestamps=timestamps, color=color)


class RunLog:
    """Write JSONL + sidecar and fan out human/agent stderr progress."""

    def __init__(
        self,
        paths: SpaPaths,
        command: str,
        playbook: str = "",
        *,
        agent: bool = False,
        ansible_output: bool = False,
        native_output: bool = False,
        verbosity: int = 0,
        timestamps: bool = False,
        color: bool = False,
        provider: str = "",
        clock: Optional[Callable[[], datetime]] = None,
        stream: Optional[TextIO] = None,
        heartbeat_seconds: int = HEARTBEAT_SECONDS,
    ) -> None:
        self.paths = paths
        self.command = command
        self.playbook = playbook
        self.agent = agent
        self.provider = provider
        self.ansible_output = ansible_output
        self.verbosity = int(verbosity)
        self.timestamps = bool(timestamps) and not agent
        self.force_color = bool(color) and not agent
        self._clock = clock
        self._stream = stream if stream is not None else sys.stderr
        self.heartbeat_seconds = heartbeat_seconds
        self.spa_env = Path(paths.spa_env_dir).name
        started = now_local(clock)
        self.started_at = started
        suffix = command
        script = run_script_token(playbook)
        if script and script != command:
            suffix = "%s-%s" % (command, script)
        self.run_id = "%s-%s" % (format_run_id_stamp(started), suffix)
        folder = logs_dir(paths)
        folder.mkdir(parents=True, exist_ok=True)
        self.jsonl_path = folder / (self.run_id + JSONL_SUFFIX)
        self.meta_path = folder / (self.run_id + META_SUFFIX)
        self._handle = self.jsonl_path.open("a", encoding="utf-8")
        self.catalog = _phase_catalog(command, playbook, provider)
        self._current_phase: Optional[str] = None
        self._phase_index: Optional[int] = None
        self._phase_title: Optional[str] = None
        self._phase_started: Optional[datetime] = None
        self._lock = threading.Lock()
        self._stop_heartbeat = threading.Event()
        self._hb_thread: Optional[threading.Thread] = None
        self._last_failure: Dict[str, Any] = {}
        self.rc: Optional[int] = None
        self._color = want_color(self._stream, agent=agent)
        # Ansible's own stdout callback is streamed to the human, so the JSONL
        # replay must not print the same run a second time.
        self.native_output = bool(native_output) and not agent
        self._live_cr = want_live_cr(self._stream, agent=agent) and not ansible_output
        self._live_open = False
        self._live_width = 0
        self._tasks: set = set()
        self._host_check_summary = ""
        self._hosts: set = set()
        self._results = 0
        self._changed = 0
        self._skipped = 0
        self._failed = 0
        self._tf_bits = ""
        self._tf_terse = ""
        self._tf_summary: Optional[Dict[str, Any]] = None
        self._tf_attached = False
        self._replay_play = None
        self._replay_task = None
        self._ansible_sequence = 0
        self._current_host = ""
        self._current_task = ""
        self._upgrade_product = ""
        self._upgrade_from = ""
        self._upgrade_to = ""
        self._upgrade_current = False
        self._last_phase_sentence: Optional[str] = None
        self._sentences_said: set = set()
        self._open_role: Optional[str] = None
        self._role_outcome: Dict[str, Dict[str, Any]] = {}
        self._up_event: Optional[int] = None
        self._up_queue: List[str] = []
        self._phase_hosts_said: set = set()
        self._pending_summary_host = ""
        self._custom_stats: Optional[Dict[str, Any]] = None
        self._write_meta(rc=None, ended=None)

    @property
    def wants_color(self) -> bool:
        """True when the human stream can take ANSI (drives Ansible's own color)."""
        if self.agent:
            return False
        if (os.environ.get("NO_COLOR") or "").strip():
            return False
        if (os.environ.get("ANSIBLE_NOCOLOR") or "").strip():
            return False
        if (os.environ.get("TERM") or "") == "dumb":
            return False
        return self._color or self.force_color

    @property
    def saw_failure(self) -> bool:
        """True once any event in this run was reported as failed."""
        return self._failed > 0

    def envelope_fields(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "log": str(self.jsonl_path),
            "run_id": self.run_id,
        }
        if self._last_failure.get("phase"):
            payload["phase"] = self._last_failure.get("phase")
        if self._last_failure.get("host"):
            payload["host"] = self._last_failure["host"]
        if self._last_failure.get("task"):
            payload["task"] = self._last_failure["task"]
        if self._custom_stats:
            payload["custom_stats"] = self._custom_stats
        return payload

    def counters(self) -> Dict[str, Any]:
        return {
            "tasks": len(self._tasks),
            "hosts": len(self._hosts),
            "results": self._results,
            "changed": self._changed,
            "skipped": self._skipped,
            "failed": self._failed,
        }

    def start_heartbeat(self) -> None:
        if self.heartbeat_seconds <= 0 or self._hb_thread is not None:
            return

        def _loop() -> None:
            while not self._stop_heartbeat.wait(self.heartbeat_seconds):
                with self._lock:
                    phase = self._current_phase
                    index = self._phase_index
                    counts = self.counters()
                if not phase:
                    continue
                self.emit(
                    {
                        "status": "heartbeat",
                        "kind": "heartbeat",
                        "phase": phase,
                        "phase_id": phase,
                        "phase_index": index,
                        "tasks": counts["tasks"],
                        "hosts": counts["hosts"],
                        "changed": counts["changed"],
                    }
                )

        self._hb_thread = threading.Thread(target=_loop, name="spa-run-heartbeat", daemon=True)
        self._hb_thread.start()

    def emit_host_check(self, rows: Sequence[Dict[str, Any]]) -> None:
        """Record the pre-playbook SSH and sudo check in this run's transcript."""
        if rows and all(row.get("ok") for row in rows):
            self._host_check_summary = "SSH ok, sudo ok"
            arches = [str(row.get("architecture") or "") for row in rows]
            if arches and all(arches) and len(set(arches)) == 1:
                self._host_check_summary = "SSH ok, sudo ok, architecture %s" % arches[0]
        for row in rows:
            task = "SSH and passwordless sudo"
            if row.get("ok"):
                status = "ok"
                message = "SSH ok, sudo ok"
                if row.get("architecture"):
                    message = "%s, architecture %s" % (message, row["architecture"])
            elif row.get("expected_architecture") and row.get("ssh") and row.get("become") is True:
                status = "failed"
                task = "Architecture"
                actual = row.get("architecture")
                if not actual:
                    message = "architecture was not reported"
                else:
                    message = "config %s, host %s" % (row["expected_architecture"], actual)
            elif row.get("ssh") and row.get("become") is False:
                status = "failed"
                message = "SSH ok, sudo failed"
            else:
                status = "unreachable" if not row.get("ssh") else "failed"
                message = "SSH failed"
            detail = str(row.get("message") or "").strip()
            if detail and detail not in message and task != "Architecture":
                message = "%s. %s" % (message, detail)
            self.emit(
                {
                    "phase": "host_check",
                    "kind": "host_result",
                    "status": status,
                    "host": row.get("name") or "",
                    "task": task,
                    "msg": message,
                }
            )

    def emit(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            event = redact(self._normalize(raw))
            if event.get("kind") == "recap" and isinstance(event.get("custom_stats"), dict):
                self._custom_stats = event["custom_stats"]
            line = json.dumps(event, default=str, ensure_ascii=False)
            self._handle.write(line + "\n")
            self._handle.flush()
        self._render(event)
        return event

    def consume_callback_line(self, line: str) -> None:
        # Ansible may color its own output; the JSONL store stays escape-free.
        text = _strip_ansi(line.rstrip("\n"))
        if not text:
            return
        payload: Dict[str, Any]
        if text.startswith("{"):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError:
                payload = self._note_payload(text)
            else:
                payload = loaded if isinstance(loaded, dict) else {"status": "ok", "msg": text}
        else:
            payload = self._note_payload(text)
        self.emit(payload)
        if self._looks_like_tf_plan_done(payload):
            self.attach_tf_plan()

    def consume_ansible_output(self, line: str) -> Dict[str, Any]:
        """Store one native Ansible callback line for exact later replay."""
        self._ansible_sequence += 1
        text = _strip_ansi(line.rstrip("\n"))
        return self.emit(
            {
                "kind": "ansible_output",
                "source": "ansible",
                "status": "failed" if text.startswith("ERROR!") else "ok",
                "text": text,
                "sequence": self._ansible_sequence,
            }
        )

    @staticmethod
    def _note_payload(text: str) -> Dict[str, Any]:
        """Ansible text on stderr: a warning to keep, or a hard error to show."""
        payload: Dict[str, Any] = {
            "status": "ok",
            "kind": NOTE_KIND,
            "msg": text,
            "raw": True,
        }
        if text.startswith("ERROR!"):
            payload["status"] = "failed"
        return payload

    def consume_provider_line(self, line: str) -> None:
        """Feed one provider CLI line (Vagrant today) through its own dialect.

        Providers that drive Ansible keep emitting callback JSONL, so anything
        without a dialect falls back to the callback reader.
        """
        dialect = PROVIDER_LINE_EVENTS.get(self.provider)
        if dialect is None:
            self.consume_callback_line(line)
            return
        event = dialect(_strip_ansi(line.rstrip("\n")))
        if event is None:
            return
        self.emit(event)

    def emit_native_output(self, line: str, event_time: str = "") -> None:
        """Write one raw native Ansible line to the human stream only.

        Unredacted on purpose: `spa … -v` is the debugging view, and Ansible's own
        output is reproduced byte for byte, secrets included. The local JSONL
        transcript stores an ANSI-free, redacted copy.
        A requested timestamp is a display prefix taken from the stored event.
        """
        if self.agent:
            return
        text = line if line.endswith("\n") else line + "\n"
        if self.timestamps and event_time and text.strip():
            text = "%s  %s" % (transcript_clock(event_time), text)
        self._stream.write(text)
        self._stream.flush()

    def attach_tf_plan(self, summary: Optional[Dict[str, Any]] = None) -> None:
        """Fold allowlisted Terraform host diffs into the current phase line."""
        if self._tf_attached and summary is None:
            return
        if summary is None:
            summary = self._load_tf_summary()
        if not summary or not (summary.get("hosts") or summary.get("other")):
            return
        self._tf_attached = True
        self._tf_summary = summary
        self._tf_bits = compact_tf_host_bits(summary)
        self._tf_terse = compact_tf_host_bits(summary, names=False)
        self.emit(
            {
                "kind": "tf_changes",
                "status": "tf_changes",
                "phase": self._current_phase or "tf_plan",
                "tf_summary": summary,
                "hosts": [row.get("host") for row in (summary.get("hosts") or [])],
                "msg": self._tf_bits,
            }
        )

    def _load_tf_summary(self) -> Optional[Dict[str, Any]]:
        plan_path = Path(self.paths.spa_env_dir) / "terraform" / "aws" / "tfplan"
        if not plan_path.is_file():
            return None
        try:
            from spa.executil import ToolNotFound, tool_path

            terraform = tool_path(self.paths, "terraform")
        except (OSError, ToolNotFound):
            return None
        try:
            result = subprocess.run(
                [terraform, "show", "-json", str(plan_path)],
                capture_output=True,
                text=True,
                check=False,
                cwd=str(plan_path.parent),
            )
        except OSError:
            return None
        if result.returncode != 0 or not (result.stdout or "").strip():
            return None
        try:
            return load_tf_plan_json(result.stdout)
        except (ValueError, json.JSONDecodeError):
            return None

    @staticmethod
    def _looks_like_tf_plan_done(payload: Dict[str, Any]) -> bool:
        task = str(payload.get("task") or "").lower()
        status = str(payload.get("status") or "")
        if status not in {"ok", "changed"}:
            return False
        return "terraform plan" in task or task.endswith("tfplan")

    def finish(self, rc: int) -> None:
        self._stop_heartbeat.set()
        if self._hb_thread is not None:
            self._hb_thread.join(timeout=1)
        ended = now_local(self._clock)
        if self._open_role:
            self._close_role(self._open_role)
        if self._current_phase:
            self.emit(
                {
                    "status": "phase_end",
                    "kind": "phase_end",
                    "phase": self._current_phase,
                    "phase_id": self._current_phase,
                    "ok": rc == 0,
                    "tasks": len(self._tasks),
                    "hosts": len(self._hosts),
                    "results": self._results,
                    "changed": self._changed,
                    "skipped": self._skipped,
                }
            )
        self.rc = rc
        self._write_meta(rc=rc, ended=ended)
        self._handle.close()

    def _reset_phase_stats(self) -> None:
        self._tasks = set()
        self._hosts = set()
        self._results = 0
        self._changed = 0
        self._skipped = 0
        self._failed = 0
        self._current_host = ""
        self._current_task = ""
        # The from/to pair belongs on the version step. Later includes start clean.
        self._upgrade_product = ""
        self._upgrade_from = ""
        self._upgrade_to = ""
        self._upgrade_current = False
        self._phase_started = now_local(self._clock)

    def _progress_payload(self, event: Dict[str, Any], status: str) -> Dict[str, Any]:
        elapsed = 0.0
        if self._phase_started is not None:
            elapsed = (now_local(self._clock) - self._phase_started).total_seconds()
        payload: Dict[str, Any] = {
            "type": "progress",
            "phase": event.get("phase") or self._current_phase,
            "phase_title": event.get("phase_title") or self._phase_title,
            "phase_index": event.get("phase_index") if event.get("phase_index") is not None else self._phase_index,
            "phase_count": event.get("phase_count") or (len(self.catalog) or None),
            "status": status,
            "tasks": len(self._tasks),
            "hosts": len(self._hosts),
            "results": self._results,
            "changed": self._changed,
            "skipped": self._skipped,
            "elapsed": format_elapsed(elapsed),
        }
        if self._tf_bits:
            payload["tf"] = self._tf_bits
            payload["hosts_changed"] = [
                row.get("host") for row in ((self._tf_summary or {}).get("hosts") or [])
            ]
            payload["actions"] = [
                row.get("action") for row in ((self._tf_summary or {}).get("hosts") or [])
            ]
        if self._current_host:
            payload["host"] = self._current_host
        if self._current_task:
            payload["task"] = self._current_task
        return payload

    def _normalize(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        stamp = now_local(self._clock)
        playbook = str(raw.get("playbook") or self.playbook or "")
        play = str(raw.get("play") or "")
        task = str(raw.get("task") or raw.get("task_name") or "")
        role = str(raw.get("role") or "")
        tags = raw.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        status = str(raw.get("status") or "ok")
        kind = _infer_kind(raw, status)
        note = kind in {NOTE_KIND, "ansible_output"}
        phase = raw.get("phase") or raw.get("phase_id")
        held = False
        if note:
            # Native output and warnings are not steps: they must not open or close a group.
            phase = phase or self._current_phase
        elif phase != "host_check" and (not phase or status not in {"heartbeat", "phase_end"}):
            mapped = map_phase(
                command=self.command,
                playbook=playbook,
                play=play,
                task=task,
                role=role,
                tags=tags,
                parent_playbook=self.playbook,
                play_file=str(raw.get("play_file") or ""),
                task_file=str(raw.get("task_file") or ""),
                role_path=str(raw.get("role_path") or ""),
                provider=self.provider,
                host=str(raw.get("host") or ""),
                kind=kind,
            )
            if (
                mapped
                and upgrade_step_phase(mapped)
                and mapped != self._current_phase
                and not (kind == "host_result" and status != "skipped")
            ):
                # An include opens on its first real result. An all-skipped
                # include, and every task_start, stays off the compact line.
                held = True
                mapped = None
            if mapped:
                phase = mapped
        if not phase and not note:
            # Provider output without a group of its own belongs to the open one.
            phase = self._current_phase or PROVIDER_BASE_GROUP.get(self.provider)
        if not note and status not in {"heartbeat", "phase_end"}:
            self._maybe_phase_change(str(phase) if phase else None, stamp)
        if held:
            phase = self._current_phase
        elif kind in {"host_start", "host_result"} and raw.get("host"):
            host = str(raw.get("host"))
            if host not in {"localhost", "127.0.0.1"}:
                self._current_host = host
            if task:
                self._current_task = compact_task_title(task)
        version_fields = upgrade_version_fields(task, raw.get("msg"))
        if version_fields:
            self._upgrade_product = str(version_fields["upgrade_product"])
            self._upgrade_from = str(version_fields["upgrade_from"])
            self._upgrade_to = str(version_fields["upgrade_to"])
            self._upgrade_current = bool(version_fields.get("upgrade_current"))
        if not held and kind == "task_start" and task:
            self._tasks.add(task)
        if not held and kind == "host_result" and raw.get("host"):
            if str(raw.get("host")) not in {"localhost", "127.0.0.1"}:
                self._hosts.add(str(raw.get("host")))
            if task:
                self._tasks.add(task)
            self._results += 1
            if status == "changed":
                self._changed += 1
            if phase in _ALREADY_ROLE_SENTENCES:
                outcome = self._role_outcome.setdefault(
                    str(phase), {"changed": 0, "body": False}
                )
                if _role_body_task(task) and status in {"ok", "changed"}:
                    outcome["body"] = True
                if status == "changed":
                    outcome["changed"] += 1
            if status == "skipped":
                self._skipped += 1
        # A provider CLI can fail without naming a host (bad Vagrantfile,
        # missing plugin), and that still has to show up as a failed phase.
        if status in {"failed", "unreachable"}:
            self._failed += 1
        title = group_title(str(phase)) if phase else None
        index = None
        count = len(self.catalog) or None
        if phase:
            for i, row in enumerate(self.catalog, start=1):
                if row["id"] == phase:
                    title = row["title"]
                    index = i
                    break
        event: Dict[str, Any] = {
            "time": format_event_time(stamp),
            "run_id": self.run_id,
            "spa_env": self.spa_env,
            "command": self.command,
            "playbook": Path(playbook).stem if playbook else Path(self.playbook).stem,
            "play_file": _stem(str(raw.get("play_file") or "")) or None,
            "task_file": str(raw.get("task_file") or "") or None,
            "kind": kind,
            "source": raw.get("source") or None,
            "text": raw.get("text") if kind == "ansible_output" else None,
            "sequence": raw.get("sequence") if kind == "ansible_output" else None,
            "phase": phase,
            "phase_id": phase,
            "phase_title": title,
            "phase_index": index if index is not None else self._phase_index,
            "phase_count": count,
            "ok": raw.get("ok"),
            "play": play or None,
            "task": task or None,
            "role": role or None,
            "host": raw.get("host") or None,
            "status": status,
            "duration_ms": raw.get("duration_ms"),
            "msg": raw.get("msg") or raw.get("task_name") or task or "",
            "handler": bool(raw.get("handler")),
            "task_uuid": raw.get("task_uuid") or None,
            "recap": raw.get("recap") if raw.get("recap") else None,
            "custom_stats": raw.get("custom_stats") if raw.get("custom_stats") else None,
            "tf_summary": raw.get("tf_summary") if raw.get("tf_summary") else None,
            "tasks": raw.get("tasks", len(self._tasks)),
            "hosts_n": len(self._hosts),
            "changed": raw.get("changed", self._changed),
            **version_fields,
        }
        if status in {"failed", "unreachable"}:
            self._last_failure = {
                "phase": phase,
                "host": event.get("host"),
                "task": event.get("task"),
            }
        normalized = {
            key: value for key, value in event.items() if value is not None and value != ""
        }
        if kind == "ansible_output":
            normalized["text"] = str(raw.get("text") or "")
        return normalized

    def _catalog_index(self, phase: Optional[str]) -> Optional[int]:
        for i, row in enumerate(self.catalog, start=1):
            if row["id"] == phase:
                return i
        return None

    def _consider_role_progress(self, previous: Optional[str], nxt: Optional[str]) -> None:
        """Close a role when its play moves on. Baseconfig between tasks does not."""
        if not nxt or nxt == previous:
            return
        if previous in _ALREADY_ROLE_SENTENCES and nxt not in _ROLE_PAUSE_PHASES:
            self._close_role(previous)
        elif (
            nxt in _ALREADY_ROLE_SENTENCES
            and self._open_role
            and self._open_role != nxt
            and previous in _ROLE_PAUSE_PHASES
        ):
            self._close_role(self._open_role)
        if nxt in _ALREADY_ROLE_SENTENCES:
            self._open_role = str(nxt)
        elif nxt not in _ROLE_PAUSE_PHASES and self._open_role and self._open_role != nxt:
            self._close_role(self._open_role)

    def _close_role(self, phase: Optional[str]) -> None:
        if not phase or phase not in _ALREADY_ROLE_SENTENCES:
            return
        if self._open_role == phase:
            self._open_role = None
        outcome = self._role_outcome.get(phase)
        if not outcome or outcome.get("closed"):
            return
        outcome["closed"] = True
        if not self.agent or self._failed:
            return
        if not outcome.get("body") or outcome.get("changed", 0):
            return
        sentence = _ALREADY_ROLE_SENTENCES[phase]
        if sentence in self._sentences_said:
            return
        self._sentences_said.add(sentence)
        self._last_phase_sentence = sentence
        self._write_stderr(sentence)

    def _maybe_phase_change(self, phase: Optional[str], stamp: datetime) -> None:
        if not phase or phase == self._current_phase:
            return
        # Terraform provision/destroy catalogs are ordered; late setup tasks can
        # map back to an earlier id and should fold into the open phase.
        candidate = self._catalog_index(phase)
        if (
            self.command in {"provision", "destroy"}
            and candidate is not None
            and self._phase_index is not None
            and candidate <= self._phase_index
        ):
            return
        previous = self._current_phase
        self._consider_role_progress(previous, phase)
        if previous:
            self._write_phase_marker(
                "phase_end",
                previous,
                stamp,
                extra={
                    "ok": True,
                    "phase_title": self._phase_title,
                    "phase_index": self._phase_index,
                    "phase_count": len(self.catalog) or None,
                    "tasks": len(self._tasks),
                    "hosts": len(self._hosts),
                    "results": self._results,
                    "changed": self._changed,
                    "skipped": self._skipped,
                },
            )
        self._current_phase = phase
        self._phase_index = candidate
        self._phase_title = group_title(phase)
        self._reset_phase_stats()
        self._write_phase_marker(
            "phase_start",
            phase,
            stamp,
            extra={
                "phase_title": self._phase_title,
                "phase_index": self._phase_index,
                "phase_count": len(self.catalog) or None,
            },
        )

    def _write_phase_marker(
        self, status: str, phase: str, stamp: datetime, extra: Optional[Dict[str, Any]] = None
    ) -> None:
        event: Dict[str, Any] = {
            "time": format_event_time(stamp),
            "run_id": self.run_id,
            "spa_env": self.spa_env,
            "command": self.command,
            "kind": status,
            "playbook": Path(self.playbook).stem if self.playbook else None,
            "phase": phase,
            "phase_id": phase,
            "status": status,
        }
        if extra:
            event.update(extra)
        line = json.dumps({k: v for k, v in event.items() if v is not None}, default=str)
        self._handle.write(line + "\n")
        self._handle.flush()
        self._render(event)

    def _phase_line_text(self, *, final: bool, failed_run: bool = False, width: Optional[int] = None) -> str:
        prefix = format_headline_time(self._phase_started or now_local(self._clock))
        title = self._phase_title or group_title(self._current_phase)
        head = "%s  %s" % (self.command.capitalize(), title)
        if self._upgrade_from and self._upgrade_to:
            version = "%s → %s" % (self._upgrade_from, self._upgrade_to)
            if self._upgrade_current:
                version += " (current)"
            head += "  " + version
        if not final:
            detail = " · ".join(
                part
                for part in (
                    self._current_host,
                    _capitalize_phrase(self._current_task),
                )
                if part
            )
            if detail:
                head += " · " + detail
        # "tasks" counts distinct task names, "changed"/"skipped" count task-host
        # results, so changed is shown against the result total to keep the unit
        # obvious (changed 131/625 means 131 of 625 results changed something).
        changed = "changed %s/%s" % (self._changed, self._results) if self._changed else ""
        skipped = "skipped %s" % self._skipped if self._skipped else ""
        failed = "failed %s" % self._failed if self._failed else ""
        counters: List[str] = []
        if (self._current_phase or "") == "host_check" and self._host_check_summary:
            counters.append(self._host_check_summary)
        if self._tasks:
            counters.append("Tasks %s" % len(self._tasks))
        if self._hosts:
            counters.append("hosts %s" % len(self._hosts))
        counters.extend(part for part in (changed, skipped, failed) if part)
        leaner: List[List[str]] = [
            [part for part in counters if part != skipped],
            [part for part in (changed, failed) if part],
        ]
        tf = self._tf_bits if (self._current_phase or "") in TF_CHANGE_PHASES else ""
        if tf:
            # What Terraform changes beats localhost task bookkeeping.
            counters = [failed] if failed else []
            leaner = []
        tail: List[str] = []
        if self._phase_started is not None:
            tail.append(format_elapsed((now_local(self._clock) - self._phase_started).total_seconds()))
        if final:
            tail.append(self._phase_outcome(failed_run=failed_run))

        def assemble(shown_counters: Sequence[str], shown_tf: str, shown_prefix: str = prefix, shown_head: str = head) -> str:
            left = "  ".join(str(p) for p in (shown_prefix, shown_head) if p)
            right_parts = [str(p) for p in (*shown_counters, shown_tf, *tail) if p]
            right = "  ".join(right_parts)
            if not right:
                return left
            if not left:
                return right
            # Host-only rolling work sits under the step word of the line above.
            gap = "   " if shown_counters and host_only_upgrade_phase(self._current_phase) else "  "
            return left + gap + right

        text = assemble(counters, tf)
        if width is None or len(text) <= width:
            return text
        # Elapsed time and status carry the most meaning, so shrink the middle
        # (Terraform details first, then counters) instead of cutting the tail.
        if tf:
            for variant in (self._tf_terse, ""):
                if variant == tf:
                    continue
                text = assemble(counters, variant)
                if len(text) <= width:
                    return text
            room = width - len(assemble(counters, "")) - 2
            if room >= 12:
                return assemble(counters, tf[: room - 1] + "\u2026")
        for lean in leaner:
            if lean == counters:
                continue
            candidate = assemble(lean, "")
            if len(candidate) <= width:
                return candidate
        short_head = title
        for candidate in (
            assemble([], ""),
            assemble([], "", shown_prefix=""),
            assemble([], "", shown_prefix="", shown_head=short_head),
        ):
            if len(candidate) <= width:
                return candidate
        text = assemble([], "", shown_prefix="", shown_head=short_head)
        return text[: max(0, width - 1)] + "\u2026"

    def _phase_outcome(self, *, failed_run: bool = False) -> str:
        if failed_run or self._failed:
            return "failed"
        if self._changed or (
            self._tf_bits and (self._current_phase or "") in TF_CHANGE_PHASES
        ):
            return "changed"
        return "ok"

    def _phase_line_color(self, *, final: bool, failed_run: bool = False) -> str:
        if not final:
            return "cyan"
        outcome = self._phase_outcome(failed_run=failed_run)
        if outcome == "failed":
            return "red"
        if outcome == "changed":
            return "yellow"
        return "green"

    def _emit_phase_line(self, *, final: bool, failed_run: bool = False) -> None:
        color = self._phase_line_color(final=final, failed_run=failed_run)
        if self._live_cr:
            # A line wider than the terminal wraps, and \r then only rewrites
            # the last visual row, smearing fragments across the screen.
            limit = self._terminal_width() - 1
            text = self._phase_line_text(final=final, failed_run=failed_run, width=limit)
            self._write_live(text, color, finalize=final)
            return
        text = self._phase_line_text(final=final, failed_run=failed_run)
        if final or not self._live_open:
            self._write_stderr(_paint(text, color, self._color))

    def _terminal_width(self) -> int:
        try:
            return max(20, shutil.get_terminal_size(fallback=(100, 24)).columns)
        except Exception:  # pragma: no cover - defensive
            return 100

    def _write_live(self, text: str, color: str = "", *, finalize: bool) -> None:
        stream = self._stream
        if self._live_cr:
            limit = self._terminal_width() - 1
            plain = _strip_ansi(text)
            if len(plain) > limit:
                plain = plain[: max(0, limit - 1)] + "\u2026"
            painted = _paint(plain, color, self._color)
            pad = max(0, min(self._live_width, limit) - len(plain))
            if finalize:
                stream.write("\r" + painted + (" " * pad) + "\n")
                self._live_open = False
                self._live_width = 0
            else:
                stream.write("\r" + painted + (" " * pad))
                self._live_open = True
                self._live_width = max(self._live_width, len(plain))
            stream.flush()
            return
        if finalize or not self._live_open:
            painted = _paint(text, color, self._color)
            stream.write(painted if painted.endswith("\n") else painted + "\n")
            stream.flush()
            self._live_open = not finalize

    def _break_live(self) -> None:
        if self._live_cr and self._live_open:
            self._stream.write("\n")
            self._stream.flush()
            self._live_open = False
            self._live_width = 0

    def phase_sentence(self, event: Mapping[str, Any]) -> Optional[str]:
        """One agent stderr sentence, or None when this event changes nothing."""
        status = str(event.get("status") or "")
        if status in {"heartbeat", "failed", "unreachable"}:
            return None
        self._pending_summary_host = ""
        sentence = self._milestone_sentence(event)
        if not sentence or sentence in self._sentences_said:
            return None
        self._sentences_said.add(sentence)
        if self._pending_summary_host:
            self._phase_hosts_said.add(self._pending_summary_host)
        else:
            host = _event_host(event)
            if host:
                self._phase_hosts_said.add(host)
        self._last_phase_sentence = sentence
        return sentence

    def _milestone_sentence(self, event: Mapping[str, Any]) -> Optional[str]:
        command = str(event.get("command") or self.command)
        phase = _event_phase(event)
        task = _event_task(event).lower()
        host = _event_host(event)
        status = str(event.get("status") or "")
        kind = str(event.get("kind") or "")
        start = status in {"running", "phase_start"} or kind in {
            "host_start",
            "task_start",
            "phase_start",
        }
        if command == "provision" and start and "terraform plan" in task:
            return "Planning the infrastructure."
        if status in {"ok", "changed"} and "instance readiness" in task:
            target = self._next_running_host(event)
            if target:
                return "%s is up." % target
        if command == "destroy" or "destroy terraform" in task:
            if start and (phase == "tf_apply" or "destroy" in task):
                target = host or self._next_destroy_host()
                if target:
                    return "Destroying %s." % target
            return None
        if command == "provision" and start and "destroy" not in task:
            if phase == "tf_apply" or "apply" in task:
                target = host or self._next_summary_host("create")
                if target:
                    return "Creating %s." % target
        if status in {"ok", "changed"} and host:
            if phase == "wait_ssh" or ("ssh" in task and "wait" in task):
                return "%s is up." % host
        if (
            phase == "os"
            and status == "phase_end"
            and event.get("ok") is not False
            and not self._failed
        ):
            if event.get("changed") == 0:
                return "Hosts are already prepared."
            return "Host is prepared."
        if host and "splunk archive" in task and not start:
            if status == "ok" and "extract" in task:
                return "Splunk is already extracted on %s." % host
            if status == "ok" and ("download" in task or "upload" in task):
                return "Splunk is already downloaded on %s." % host
        if start and host and "splunk archive" in task:
            if "extract" in task:
                return "Extracting Splunk on %s." % host
            if "download" in task or "upload" in task:
                return "Downloading Splunk on %s." % host
        if phase in _ROLE_SENTENCES:
            if not host:
                return None
            return _ROLE_SENTENCES[phase]
        if phase in _PHASE_SENTENCES:
            return _PHASE_SENTENCES[phase]
        if phase == "apps_direct" and host:
            return "Installing apps on %s." % host
        upgrade = _upgrade_sentence(phase, host)
        if upgrade:
            return upgrade
        playbook = _playbook_stem(str(event.get("playbook") or self.playbook or ""))
        template = _RUN_PLAYBOOK_SENTENCES.get(playbook)
        if template:
            if host:
                return template % host
            return None
        if (
            command == "run"
            and status == "phase_start"
            and phase not in _SILENT_PHASES
            and phase not in _ROLE_SENTENCES
            and phase not in _PHASE_SENTENCES
        ):
            title = str(event.get("phase_title") or group_title(phase) or "").strip()
            if title:
                return "Running %s." % title
        return None

    def _next_running_host(self, event: Mapping[str, Any]) -> str:
        if self._up_event != id(event):
            self._up_event = id(event)
            self._up_queue = _running_host_names(event)
        while self._up_queue:
            name = self._up_queue.pop(0)
            if not name or name in _LOCAL_HOSTS:
                continue
            if ("%s is up." % name) in self._sentences_said:
                continue
            self._pending_summary_host = name
            return name
        return ""

    def _write_phase_sentences(self, event: Mapping[str, Any]) -> None:
        while True:
            sentence = self.phase_sentence(event)
            if not sentence:
                return
            self._write_stderr(sentence)

    def _next_destroy_host(self) -> str:
        """Next host Terraform destroy will remove.

        A plan summary wins when it lists deletes. Otherwise the names are
        the inventory, then the managed hosts in the config. The destroy
        task itself runs on localhost.
        """
        summary = self._tf_summary or {}
        if any(
            str(row.get("action") or "") == "delete" for row in (summary.get("hosts") or [])
        ):
            return self._next_summary_host("delete")
        for name in self._configured_destroy_hosts():
            if name not in self._phase_hosts_said:
                self._pending_summary_host = name
                return name
        return ""

    def _configured_destroy_hosts(self) -> List[str]:
        cached = getattr(self, "_destroy_targets", None)
        if cached is not None:
            return cached
        from spa.providers import inventory_hostnames_from_file

        names = [
            name
            for name in inventory_hostnames_from_file(self.paths)
            if name not in _LOCAL_HOSTS
        ]
        if not names:
            names = _managed_config_hosts(self.paths)
        self._destroy_targets = names
        return names

    def _next_summary_host(self, action: str) -> str:
        summary = self._tf_summary or {}
        for row in summary.get("hosts") or []:
            if str(row.get("action") or "") != action:
                continue
            host = str(row.get("host") or "")
            if host and host not in self._phase_hosts_said:
                self._pending_summary_host = host
                return host
        return ""

    def _render(self, event: Dict[str, Any]) -> None:
        status = event.get("status")
        kind = str(event.get("kind") or status or "")
        if self.agent:
            if status == "heartbeat":
                last = self._last_phase_sentence
                if last:
                    still = still_sentence(last)
                    if still:
                        self._write_stderr(still)
                return
            self._write_phase_sentences(event)
            if status == "phase_end":
                if event.get("ok") is False or self._failed:
                    self._write_stderr(
                        json.dumps(self._progress_payload(event, "failed"), default=str)
                    )
                return
            elif status == "tf_changes":
                return
            elif status in {"failed", "unreachable"}:
                payload = {
                    "type": "progress",
                    "phase": event.get("phase"),
                    "status": "failed",
                    "host": event.get("host"),
                    "task": event.get("task"),
                }
                self._write_stderr(json.dumps(payload, default=str))
            return
        if self.ansible_output:
            if not self.native_output:
                self._render_ansible_live(event, kind)
            return
        if status == "phase_start":
            self._emit_phase_line(final=False)
            return
        if status == "heartbeat":
            if self._live_cr:
                self._emit_phase_line(final=False)
            return
        if status == "phase_end":
            self._emit_phase_line(final=True, failed_run=event.get("ok") is False)
            return
        if status == "tf_changes":
            if self._live_cr:
                self._emit_phase_line(final=False)
            return
        if status in {"failed", "unreachable"}:
            self._break_live()
            # A provider line is its own task and message; print it once.
            parts: List[str] = []
            for part in (
                event.get("host"),
                event.get("task"),
                event.get("msg"),
                event.get("text"),
            ):
                text = str(part or "").strip()
                if text and text not in parts:
                    parts.append(text)
            self._write_stderr(_paint("  ".join(["failed", *parts]), "red", self._color))
            if self._current_phase and self._live_cr:
                self._emit_phase_line(final=False)
            return
        if kind == NOTE_KIND:
            # Kept in the transcript; Ansible warnings are noise on the live line.
            return
        if kind in {"task_start", "play_start", "recap"} or event.get("handler"):
            return
        if status == "skipped":
            if self._live_cr:
                self._emit_phase_line(final=False)
            return
        if kind in {"host_start", "host_result"} and self._live_cr:
            self._emit_phase_line(final=False)

    def _render_ansible_live(self, event: Dict[str, Any], kind: str) -> None:
        if kind == "tf_changes":
            summary = event.get("tf_summary") or self._tf_summary
            if summary:
                self._write_stderr(format_tf_replay(summary).rstrip("\n"))
            return
        text = render_replay_text(
            [event], timestamps=self.timestamps, color=self.force_color
        ).rstrip("\n")
        if text:
            self._write_stderr(text)

    def _write_stderr(self, text: str) -> None:
        stream = self._stream
        stream.write(text if text.endswith("\n") else text + "\n")
        stream.flush()

    def _write_meta(self, rc: Optional[int], ended: Optional[datetime]) -> None:
        duration = None
        if ended is not None:
            duration = int((ended - self.started_at).total_seconds() * 1000)
        payload = {
            "run_id": self.run_id,
            "command": self.command,
            "playbook": self.playbook,
            "spa_env": self.spa_env,
            "start": format_event_time(self.started_at),
            "end": format_event_time(ended) if ended is not None else None,
            "duration_ms": duration,
            "rc": rc,
            "verbosity": self.verbosity,
            "log": str(self.jsonl_path),
        }
        self.meta_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def list_runs(paths: SpaPaths) -> List[Dict[str, Any]]:
    folder = logs_dir(paths)
    if not folder.is_dir():
        return []
    rows: List[Dict[str, Any]] = []
    for meta in sorted(folder.glob("*" + META_SUFFIX)):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            data.setdefault("run_id", meta.name[: -len(META_SUFFIX)])
            rows.append(data)
    rows.sort(key=lambda row: str(row.get("start") or row.get("run_id") or ""), reverse=True)
    return rows


def load_run(paths: SpaPaths, run_id: str) -> Optional[Dict[str, Any]]:
    folder = logs_dir(paths)
    meta = folder / (run_id + META_SUFFIX)
    jsonl = folder / (run_id + JSONL_SUFFIX)
    if not meta.is_file() and not jsonl.is_file():
        matches = [row for row in list_runs(paths) if str(row.get("run_id", "")).startswith(run_id)]
        if len(matches) == 1:
            run_id = str(matches[0]["run_id"])
            meta = folder / (run_id + META_SUFFIX)
            jsonl = folder / (run_id + JSONL_SUFFIX)
        else:
            return None
    payload: Dict[str, Any] = {}
    if meta.is_file():
        try:
            loaded = json.loads(meta.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass
    payload["run_id"] = payload.get("run_id") or run_id
    payload["log"] = str(jsonl if jsonl.is_file() else payload.get("log") or jsonl)
    return payload


def read_jsonl(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def still_sentence(sentence: str) -> str:
    """Repeat the last agent phase sentence as a heartbeat, e.g. Still downloading Splunk on cm."""
    text = str(sentence or "").strip()
    if not text:
        return ""
    if text.endswith("."):
        body, suffix = text[:-1], "."
    else:
        body, suffix = text, ""
    return "Still %s%s" % (body[:1].lower() + body[1:], suffix)


def _run_started_at(row: Mapping[str, Any]) -> Optional[datetime]:
    raw = row.get("start")
    if not raw:
        return None
    try:
        started = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if started.tzinfo is None:
        return started.astimezone()
    return started


def wait_for_new_run(
    paths: SpaPaths,
    since: datetime,
    *,
    idle_passes: int = -1,
    sleep_s: float = 0.2,
) -> Optional[Dict[str, Any]]:
    """Return the newest run whose meta start is after *since*, or None after idle_passes."""
    if since.tzinfo is None:
        since = since.astimezone()
    idle = 0
    while True:
        for row in list_runs(paths):
            started = _run_started_at(row)
            if started is not None and started > since:
                return row
        idle += 1
        if idle_passes >= 0 and idle >= idle_passes:
            return None
        time.sleep(sleep_s)


def follow_jsonl(
    path: Path,
    *,
    idle_passes: int = 3,
    sleep_s: float = 0.2,
    stream: Optional[TextIO] = None,
    ansible_output: bool = False,
    timestamps: bool = False,
    color: bool = False,
) -> int:
    """Print new JSONL lines. Stops after idle_passes with no growth (tests); infinite if idle_passes < 0."""
    out = stream if stream is not None else sys.stdout
    offset = 0
    idle = 0
    leftover = ""
    structured_events: List[Dict[str, Any]] = []
    native_seen = False
    legacy_rendered = False

    def run_finished() -> bool:
        if not path.name.endswith(JSONL_SUFFIX):
            return False
        meta = path.with_name(path.name[: -len(JSONL_SUFFIX)] + META_SUFFIX)
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return isinstance(payload, dict) and payload.get("rc") is not None

    try:
        while True:
            if path.is_file():
                with path.open("r", encoding="utf-8") as handle:
                    handle.seek(offset)
                    chunk = handle.read()
                    offset = handle.tell()
                if chunk:
                    if ansible_output:
                        leftover += chunk
                        lines = leftover.split("\n")
                        leftover = lines[-1]
                        events = []
                        for line in lines[:-1]:
                            text = line.strip()
                            if not text.startswith("{"):
                                continue
                            try:
                                row = json.loads(text)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(row, dict):
                                events.append(row)
                        structured_events.extend(
                            row for row in events if row.get("kind") != "ansible_output"
                        )
                        native_events = [
                            row for row in events if row.get("kind") == "ansible_output"
                        ]
                        if native_events:
                            if not native_seen:
                                structured_events.clear()
                            native_seen = True
                        rendered = (
                            render_replay_text(
                                native_events, timestamps=timestamps, color=color
                            )
                            if native_events
                            else ""
                        )
                        if rendered:
                            out.write(rendered)
                            out.flush()
                    else:
                        out.write(chunk)
                        out.flush()
                    idle = 0
                else:
                    idle += 1
            else:
                idle += 1
            should_render_legacy = (
                ansible_output
                and not native_seen
                and not legacy_rendered
                and structured_events
                and (
                    run_finished()
                    or (idle_passes >= 0 and idle >= idle_passes)
                )
            )
            if should_render_legacy:
                rendered = render_replay_text(
                    structured_events, timestamps=timestamps, color=color
                )
                if rendered:
                    out.write(rendered)
                    out.flush()
                legacy_rendered = True
                structured_events.clear()
            if idle_passes >= 0 and idle >= idle_passes:
                return 0
            time.sleep(sleep_s)
    except KeyboardInterrupt:
        return 130
