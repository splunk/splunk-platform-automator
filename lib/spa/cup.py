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


def cup_hostvars(config: Any, host: Any) -> Dict[str, Any]:
    """Flattened cup_* hostvars from host-over-root inheritance."""
    resolved = resolve_cup(
        _mapping(config).get("cup") if isinstance(config, Mapping) else None,
        _mapping(host).get("cup") if isinstance(host, Mapping) else None,
    )
    return {
        "cup_connect": resolved["connect"],
        "cup_user": resolved["user"],
        "cup_token_expire": resolved["token_expire"],
        "cup_insecure": resolved["insecure"],
        "cup_name_prefix": resolved["name_prefix"],
    }


def cup_connect_is_enabled(config: Any) -> bool:
    """True when any authored cup.connect is true (root or host)."""
    if not isinstance(config, Mapping):
        return False
    cup = config.get("cup")
    if isinstance(cup, Mapping) and cup.get("connect") is True:
        return True
    for host in config.get("splunk_hosts") or []:
        if not isinstance(host, Mapping):
            continue
        host_cup = host.get("cup")
        if isinstance(host_cup, Mapping) and host_cup.get("connect") is True:
            return True
    return False


def require_cup_binary(config: Any) -> Optional[str]:
    """Error string when connect is true and cup is not on PATH. Else None."""
    if not cup_connect_is_enabled(config):
        return None
    if shutil.which("cup"):
        return None
    return CUP_MISSING_ERROR


def cup_is_installed() -> bool:
    """True when the cup binary is on PATH. Never import a cup Python package."""
    return shutil.which("cup") is not None


def cup_env_name(config: Any = None, env_dir: Any = None) -> str:
    """splunk_env_name, else the environment directory basename."""
    mapping = _mapping(config)
    defaults = _mapping(mapping.get("splunk_defaults"))
    name = defaults.get("splunk_env_name")
    if name:
        return str(name)
    if env_dir:
        return Path(str(env_dir)).name
    return "splk"


def cup_profile_name(name_prefix: str, env_name: str, hostname: str) -> str:
    """Dash-joined cup profile name: {name_prefix}-{env}-{host}."""
    return "%s-%s-%s" % (name_prefix, env_name, hostname)


def _host_rows(config: Any) -> List[Mapping[str, Any]]:
    mapping = _mapping(config)
    hosts = mapping.get("splunk_hosts") or []
    return [host for host in hosts if isinstance(host, Mapping)]


def _resolved_for_host(
    config: Any, host: Mapping[str, Any], env_name: Optional[str] = None
) -> Dict[str, Any]:
    mapping = _mapping(config)
    resolved = resolve_cup(mapping.get("cup"), host.get("cup"))
    name = str(host.get("name") or "")
    env = env_name if env_name is not None else cup_env_name(config)
    return {
        "host": name,
        "roles": list(host.get("roles") or []),
        "login": cup_profile_name(str(resolved["name_prefix"]), env, name),
        "user": resolved["user"],
        "token_expire": resolved["token_expire"],
        "insecure": resolved["insecure"],
        "connect": resolved["connect"],
        "name_prefix": resolved["name_prefix"],
    }


def enterprise_cup_hosts(
    config: Any, env_name: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Every Enterprise-role host, selected or not. UF and ldap never appear."""
    rows: List[Dict[str, Any]] = []
    env = env_name if env_name is not None else cup_env_name(config)
    for host in _host_rows(config):
        names = _role_names(host.get("roles"))
        if names & CUP_FORBIDDEN_ROLES:
            continue
        if not (names & CUP_ENTERPRISE_ROLES):
            continue
        rows.append(_resolved_for_host(config, host, env))
    return rows


def selected_cup_hosts(
    config: Any, env_name: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Hosts that should get a cup profile (resolved connect plus Enterprise role)."""
    env = env_name if env_name is not None else cup_env_name(config)
    mapping = _mapping(config)
    rows: List[Dict[str, Any]] = []
    for host in _host_rows(config):
        resolved = resolve_cup(mapping.get("cup"), host.get("cup"))
        if not cup_is_selected(host.get("roles"), resolved):
            continue
        rows.append(_resolved_for_host(config, host, env))
    return rows


def prune_profile_names(config: Any, env_name: Optional[str] = None) -> Set[str]:
    """Exact profile names this config owns. Never glob spa-{env}-*."""
    return {row["login"] for row in enterprise_cup_hosts(config, env_name)}


def prune_set(
    config: Any,
    existing: Iterable[str],
    env_name: Optional[str] = None,
) -> Set[str]:
    """Owned names that already exist in cup auth list. Exact match only."""
    return prune_profile_names(config, env_name) & set(existing)


def live_command_schema(commands: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """COMMAND_SCHEMA rows advertised in live help, completion, and agent --help."""
    rows = [dict(row) for row in commands]
    if cup_is_installed():
        return rows
    return [
        row
        for row in rows
        if row.get("name") not in CUP_COMMAND_NAMES
        and not str(row.get("name") or "").startswith("cup ")
    ]


def cup_list_data(
    config: Any,
    profiles: Optional[Iterable[str]] = None,
    installed: Optional[bool] = None,
    env_name: Optional[str] = None,
    env_dir: Any = None,
) -> Dict[str, Any]:
    """Catalog payload for spa cup list. Never includes a token value."""
    present = set(profiles or ())
    known = profiles is not None
    if installed is None:
        installed = cup_is_installed()
    env = env_name if env_name is not None else cup_env_name(config, env_dir=env_dir)
    hosts: List[Dict[str, Any]] = []
    for row in selected_cup_hosts(config, env_name=env):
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
            lines.append(
                "%s  %s  user=%s  expire=%sd  %s  %s"
                % (
                    str(row.get("host") or "").ljust(width),
                    str(row.get("login") or "").ljust(login_width),
                    row.get("user"),
                    row.get("token_expire"),
                    insecure,
                    row.get("profile") or "absent",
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
