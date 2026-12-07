"""Cup config resolution and the connect PATH gate.

SPA core stays usable with no cup binary. Do not import a cup Python package.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set

CUP_KEYS = ("connect", "user", "token_expire", "insecure", "name_prefix")
CUP_DEFAULTS: Dict[str, Any] = {
    "connect": False,
    "user": "admin",
    "token_expire": 999,
    "insecure": True,
    "name_prefix": "spa",
}
CUP_ENTERPRISE_ROLES = frozenset(
    {
        "search_head",
        "indexer",
        "cluster_manager",
        "deployer",
        "deployment_server",
        "heavy_forwarder",
        "license_manager",
        "monitoring_console",
    }
)
CUP_FORBIDDEN_ROLES = frozenset(
    {
        "universal_forwarder",
        "universal_forwarder_windows",
        "ldap_server",
    }
)
CUP_MISSING_ERROR = (
    "cup required for cup.connect: true (not on PATH). "
    "Install cup, or omit/set connect false."
)
CUP_NOT_INSTALLED = "cup not installed"
CUP_COMMAND_NAMES = frozenset({"cup", "cup list", "cup connect"})


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _role_names(roles: Optional[Iterable[Any]]) -> set:
    return {str(getattr(role, "value", role)) for role in roles or []}


def resolve_cup_key(root_cup: Any, host_cup: Any, key: str) -> Any:
    """Host wins when the key is set, else inherit root, else the v1 default."""
    host = _mapping(host_cup)
    if key in host and host[key] is not None:
        return host[key]
    root = _mapping(root_cup)
    if key in root and root[key] is not None:
        return root[key]
    return CUP_DEFAULTS[key]


def resolve_cup(root_cup: Any = None, host_cup: Any = None) -> Dict[str, Any]:
    """Resolved cup.* for one host. Defaults apply here, not on the Pydantic model."""
    return {key: resolve_cup_key(root_cup, host_cup, key) for key in CUP_KEYS}


def cup_is_selected(roles: Optional[Iterable[Any]], resolved: Mapping[str, Any]) -> bool:
    """True when this host should get a cup profile. UF and ldap never auto-select."""
    if not resolved.get("connect"):
        return False
    names = _role_names(roles)
    if names & CUP_FORBIDDEN_ROLES:
        return False
    return bool(names & CUP_ENTERPRISE_ROLES)


def cup_hostvars(config: Any, host: Any, env_name: Optional[str] = None) -> Dict[str, Any]:
    """Flattened cup_* hostvars from host-over-root inheritance.

    cup_login is the finished profile name; the playbook reads it instead of
    rebuilding the name. It is only published when env_name is known.
    """
    resolved = resolve_cup(
        _mapping(config).get("cup") if isinstance(config, Mapping) else None,
        _mapping(host).get("cup") if isinstance(host, Mapping) else None,
    )
    out = {
        "cup_connect": resolved["connect"],
        "cup_user": resolved["user"],
        "cup_token_expire": resolved["token_expire"],
        "cup_insecure": resolved["insecure"],
        "cup_name_prefix": resolved["name_prefix"],
    }
    name = _mapping(host).get("name") if isinstance(host, Mapping) else None
    if env_name and name:
        out["cup_login"] = cup_profile_name(str(resolved["name_prefix"]), env_name, str(name))
    return out


def cup_connect_paths(config: Any) -> Set[str]:
    """Config paths where cup.connect is authored true (root or host)."""
    paths: Set[str] = set()
    if not isinstance(config, Mapping):
        return paths
    cup = config.get("cup")
    if isinstance(cup, Mapping) and cup.get("connect") is True:
        paths.add("cup.connect")
    for host in config.get("splunk_hosts") or []:
        if not isinstance(host, Mapping):
            continue
        host_cup = host.get("cup")
        if isinstance(host_cup, Mapping) and host_cup.get("connect") is True:
            paths.add("splunk_hosts[name=%s].cup.connect" % host.get("name"))
    return paths


def cup_connect_is_enabled(config: Any) -> bool:
    """True when any authored cup.connect is true (root or host)."""
    return bool(cup_connect_paths(config))


def require_cup_binary(config: Any, before: Any = None) -> Optional[str]:
    """Error string when connect is true and cup is not on PATH. Else None.

    With before, only a write that turns on a new connect: true is refused, so
    unrelated writes to a file that already has one still succeed.
    """
    enabled = cup_connect_paths(config)
    if before is not None:
        enabled = enabled - cup_connect_paths(before)
    if not enabled:
        return None
    if shutil.which("cup"):
        return None
    return CUP_MISSING_ERROR


def cup_is_installed() -> bool:
    """True when the cup binary is on PATH. Never import a cup Python package."""
    return shutil.which("cup") is not None


def cup_env_name(env_dir: Any, environ: Optional[Mapping[str, str]] = None) -> str:
    """SPA environment name from spa init (registry), else the env directory basename.

    Never splunk_env_name: it defaults to splk in every env, so profile names
    from different envs would collide and destroy would prune the wrong ones.
    """
    from spa.registry import env_name_for_path

    try:
        registered = env_name_for_path(env_dir, dict(environ) if environ is not None else None)
    except Exception:
        registered = None
    return registered or Path(str(env_dir)).name


def cup_profile_name(name_prefix: str, env_name: str, hostname: str) -> str:
    """Dash-joined cup profile name: {name_prefix}-{env}-{host}."""
    return "%s-%s-%s" % (name_prefix, env_name, hostname)


def _host_rows(config: Any) -> List[Mapping[str, Any]]:
    mapping = _mapping(config)
    hosts = mapping.get("splunk_hosts") or []
    return [host for host in hosts if isinstance(host, Mapping)]


def _resolved_for_host(config: Any, host: Mapping[str, Any], env_name: str) -> Dict[str, Any]:
    mapping = _mapping(config)
    resolved = resolve_cup(mapping.get("cup"), host.get("cup"))
    name = str(host.get("name") or "")
    return {
        "host": name,
        "roles": list(host.get("roles") or []),
        "login": cup_profile_name(str(resolved["name_prefix"]), env_name, name),
        "user": resolved["user"],
        "token_expire": resolved["token_expire"],
        "insecure": resolved["insecure"],
        "connect": resolved["connect"],
        "name_prefix": resolved["name_prefix"],
    }


def enterprise_cup_hosts(config: Any, env_name: str) -> List[Dict[str, Any]]:
    """Every Enterprise-role host, selected or not. UF and ldap never appear."""
    rows: List[Dict[str, Any]] = []
    for host in _host_rows(config):
        names = _role_names(host.get("roles"))
        if names & CUP_FORBIDDEN_ROLES:
            continue
        if not (names & CUP_ENTERPRISE_ROLES):
            continue
        rows.append(_resolved_for_host(config, host, env_name))
    return rows


def selected_cup_hosts(config: Any, env_name: str) -> List[Dict[str, Any]]:
    """Hosts that should get a cup profile (resolved connect plus Enterprise role)."""
    mapping = _mapping(config)
    rows: List[Dict[str, Any]] = []
    for host in _host_rows(config):
        resolved = resolve_cup(mapping.get("cup"), host.get("cup"))
        if not cup_is_selected(host.get("roles"), resolved):
            continue
        rows.append(_resolved_for_host(config, host, env_name))
    return rows


def prune_profile_names(config: Any, env_name: str) -> Set[str]:
    """Exact profile names this config owns. Never glob spa-{env}-*."""
    return {row["login"] for row in enterprise_cup_hosts(config, env_name)}


def prune_set(config: Any, existing: Iterable[str], env_name: str) -> Set[str]:
    """Owned names that already exist in cup auth list. Exact match only."""
    return prune_profile_names(config, env_name) & set(existing)


def live_command_schema(commands: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """COMMAND_SCHEMA rows advertised in live help, completion, and agent --help."""
    rows = [dict(row) for row in commands]
    if not cup_is_installed():
        rows = [
            row
            for row in rows
            if row.get("name") not in CUP_COMMAND_NAMES
            and not str(row.get("name") or "").startswith("cup ")
        ]
    from spa.software import fetcher_live_schema

    return fetcher_live_schema(rows)


def cup_list_data(
    config: Any,
    env_name: str,
    profiles: Optional[Iterable[str]] = None,
    installed: Optional[bool] = None,
) -> Dict[str, Any]:
    """Catalog payload for spa cup list. Never includes a token value."""
    present = set(profiles or ())
    known = profiles is not None
    if installed is None:
        installed = cup_is_installed()
    hosts: List[Dict[str, Any]] = []
    for row in selected_cup_hosts(config, env_name):
        login = row["login"]
        hosts.append(
            {
                "host": row["host"],
                "login": login,
                "user": row["user"],
                "token_expire": row["token_expire"],
                "insecure": row["insecure"],
                "profile": "present" if known and login in present else "absent",
            }
        )
    data: Dict[str, Any] = {"cup_installed": bool(installed), "hosts": hosts}
    if not installed:
        data["reason"] = CUP_NOT_INSTALLED
    return data


CUP_CONNECT_ROW_KEYS = ("host", "login", "user", "status", "reason")
CUP_CONNECT_EXTRA_KEYS = (
    "log",
    "run_id",
    "playbook",
    "path",
    "notes",
    "default_profile",
    "default_restored",
)


def _cup_connect_row(row: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(row, Mapping):
        return None
    cleaned: Dict[str, Any] = {}
    for key in CUP_CONNECT_ROW_KEYS:
        value = row.get(key)
        if value is None or value == "":
            continue
        cleaned[key] = value
    if "host" not in cleaned and "login" not in cleaned:
        return None
    return cleaned


def shape_cup_connect_rows(rows: Any) -> List[Dict[str, Any]]:
    """Public per-host cup connect rows. Never includes a token value."""
    out: List[Dict[str, Any]] = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        cleaned = _cup_connect_row(row)
        if cleaned is not None:
            out.append(cleaned)
    return out


def cup_connect_error(rows: Any) -> Optional[str]:
    """Error string when any row failed. Never includes a token value."""
    failed = [
        row
        for row in shape_cup_connect_rows(rows)
        if row.get("status") == "failed"
    ]
    if not failed:
        return None
    parts = []
    for row in failed:
        name = str(row.get("host") or row.get("login") or "host")
        reason = str(row.get("reason") or "failed")
        parts.append("%s: %s" % (name, reason))
    return "cup connect failed (%s)" % "; ".join(parts)


def _cup_connect_custom_stats(data: Mapping[str, Any]) -> Mapping[str, Any]:
    custom = data.get("custom_stats")
    if not isinstance(custom, Mapping):
        return {}
    run_stats = custom.get("_run")
    if isinstance(run_stats, Mapping):
        return run_stats
    return custom


def cup_connect_rows_from_run(data: Any) -> List[Dict[str, Any]]:
    """Read set_stats cup_connect_hosts from a playbook CommandResult.data."""
    if not isinstance(data, Mapping):
        return []
    custom = _cup_connect_custom_stats(data)
    candidates: List[Any] = []
    if isinstance(custom.get("cup_connect_hosts"), list):
        candidates.append(custom.get("cup_connect_hosts"))
    raw_custom = data.get("custom_stats")
    if isinstance(raw_custom, Mapping):
        if isinstance(raw_custom.get("cup_connect_hosts"), list):
            candidates.append(raw_custom.get("cup_connect_hosts"))
        for value in raw_custom.values():
            if isinstance(value, Mapping) and isinstance(value.get("cup_connect_hosts"), list):
                candidates.append(value.get("cup_connect_hosts"))
    if isinstance(data.get("cup_connect_hosts"), list):
        candidates.append(data.get("cup_connect_hosts"))
    for rows in candidates:
        shaped = shape_cup_connect_rows(rows)
        if shaped:
            return shaped
    return []


def cup_connect_extra_from_run(data: Any) -> Dict[str, Any]:
    """Copy log/run_id and set_stats notes into the public connect payload."""
    extra: Dict[str, Any] = {}
    if not isinstance(data, Mapping):
        return extra
    for key in CUP_CONNECT_EXTRA_KEYS:
        if data.get(key) is not None:
            extra[key] = data[key]
    custom = _cup_connect_custom_stats(data)
    notes = custom.get("cup_connect_notes")
    if notes:
        extra["notes"] = notes
    if "cup_default_restored" in custom:
        extra["default_restored"] = custom.get("cup_default_restored")
    if custom.get("cup_default_profile"):
        extra["default_profile"] = custom.get("cup_default_profile")
    return extra


def shape_cup_connect_result(rows: Any, extra: Any = None) -> Dict[str, Any]:
    """Mutation payload for spa cup connect. Host/login/status/reason only."""
    data: Dict[str, Any] = {"hosts": shape_cup_connect_rows(rows)}
    if isinstance(extra, Mapping):
        for key in CUP_CONNECT_EXTRA_KEYS:
            if extra.get(key) is not None:
                data[key] = extra[key]
    return data


def format_cup_connect_text(data: Any) -> str:
    """Human stdout for spa cup connect. No secrets."""
    if not isinstance(data, dict):
        return str(data) + "\n"
    hosts = data.get("hosts") or []
    if not hosts:
        return "No hosts selected for cup connect.\n"
    lines: List[str] = []
    width = max((len(str(row.get("host") or "")) for row in hosts if isinstance(row, dict)), default=4)
    login_width = max(
        (len(str(row.get("login") or "")) for row in hosts if isinstance(row, dict)),
        default=5,
    )
    for row in hosts:
        if not isinstance(row, dict):
            continue
        reason = str(row.get("reason") or "").strip()
        line = "%s  %s  user=%s  %s" % (
            str(row.get("host") or "").ljust(width),
            str(row.get("login") or "").ljust(login_width),
            row.get("user") or "",
            row.get("status") or "",
        )
        if reason:
            line += "  %s" % reason
        lines.append(line)
    return "\n".join(lines) + "\n"


def format_cup_list_text(data: Any) -> str:
    """Human stdout for spa cup list. No secrets."""
    if not isinstance(data, dict):
        return str(data) + "\n"
    lines: List[str] = []
    if not data.get("cup_installed"):
        lines.append("cup: not installed")
    hosts = data.get("hosts") or []
    if not hosts:
        lines.append("No hosts selected for cup connect.")
    else:
        width = max((len(str(row.get("host") or "")) for row in hosts), default=4)
        login_width = max((len(str(row.get("login") or "")) for row in hosts), default=5)
        for row in hosts:
            if not isinstance(row, dict):
                continue
            insecure = "insecure" if row.get("insecure") else "verify-tls"
            connected = (
                "(connected)" if row.get("profile") == "present" else "(not connected)"
            )
            lines.append(
                "%s  %s  user=%s  expire=%sd  %s  %s"
                % (
                    str(row.get("host") or "").ljust(width),
                    str(row.get("login") or "").ljust(login_width),
                    row.get("user"),
                    row.get("token_expire"),
                    insecure,
                    connected,
                )
            )
    return "\n".join(lines) + "\n"


def list_cup_auth_profiles() -> Optional[Set[str]]:
    """Profile names from `cup auth list`, or None when cup is not installed."""
    import json
    import subprocess

    if not cup_is_installed():
        return None
    try:
        result = subprocess.run(
            ["cup", "--no-agent", "auth", "list", "--output", "json"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return set()
    try:
        payload = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return set()
    if isinstance(payload, dict):
        payload = payload.get("data") or []
    names: Set[str] = set()
    if isinstance(payload, list):
        for row in payload:
            if isinstance(row, Mapping) and row.get("name"):
                names.add(str(row["name"]))
            elif isinstance(row, str):
                names.add(row)
    return names


def remove_cup_profile(name: str) -> Optional[str]:
    """Remove one cup profile by exact name. Never glob. Returns error or None."""
    import subprocess

    profile = str(name or "").strip()
    if not profile:
        return "empty profile name"
    if not cup_is_installed():
        return CUP_NOT_INSTALLED
    try:
        result = subprocess.run(
            ["cup", "--no-agent", "auth", "remove", profile, "--yes", "--no-skills"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        return str(exc)
    if result.returncode == 0:
        return None
    err = (result.stderr or result.stdout or "cup auth remove failed").strip()
    return err.splitlines()[0] if err else "cup auth remove failed"


def prune_cup_auth_profiles(
    config: Any,
    env_name: str,
    existing: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """Remove owned profiles present in cup auth list. Exact names only."""
    present: Iterable[str]
    if existing is None:
        found = list_cup_auth_profiles()
        if found is None:
            return []
        present = found
    else:
        present = existing
    rows: List[Dict[str, Any]] = []
    for name in sorted(prune_set(config, present, env_name)):
        error = remove_cup_profile(name)
        row: Dict[str, Any] = {
            "login": name,
            "status": "removed" if error is None else "failed",
        }
        if error:
            row["reason"] = error
        rows.append(row)
    return rows
