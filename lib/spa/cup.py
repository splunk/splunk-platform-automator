"""Cup config resolution and the connect PATH gate.

SPA core stays usable with no cup binary. Do not import a cup Python package.
"""

from __future__ import annotations

import shutil
from typing import Any, Dict, Iterable, Mapping, Optional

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
