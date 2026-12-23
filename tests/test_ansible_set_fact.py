"""ansible-core 2.19+ does not resolve sibling keys in the same set_fact."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.local

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_ROOT = PROJECT_ROOT / "ansible"
_IDENT = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")


class _Loader(yaml.SafeLoader):
    pass


def _unknown(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return node.value
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return None


_Loader.add_multi_constructor("!", _unknown)


def _sibling_set_fact_refs(node, path: Path, found: list[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _sibling_set_fact_refs(item, path, found)
        return
    if not isinstance(node, dict):
        return
    action = None
    for key in node:
        if str(key).endswith("set_fact") or str(key) == "set_fact":
            action = node[key]
            break
    if isinstance(action, dict):
        keys = {k for k in action if not str(k).startswith("__")}
        for key, value in action.items():
            text = value if isinstance(value, str) else yaml.dump(value)
            hits = sorted(set(_IDENT.findall(text or "")) & (keys - {key}))
            if hits:
                name = node.get("name", "")
                found.append(f"{path.relative_to(PROJECT_ROOT)} {name!r} key={key} refs={hits}")
    for value in node.values():
        _sibling_set_fact_refs(value, path, found)


def test_set_fact_does_not_reference_sibling_keys():
    """Same-task set_fact siblings are undefined on ansible-core 2.19+ (CCM verify_app_deployment)."""
    found: list[str] = []
    for path in sorted(ANSIBLE_ROOT.rglob("*.yml")):
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)
        _sibling_set_fact_refs(data, path, found)
    assert found == [], "set_fact values must not reference keys set in the same task:\n  " + "\n  ".join(
        found
    )
