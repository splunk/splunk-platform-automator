"""Splunk installer catalog and Software directory listing.

The catalog file is $SPA_SOFTWARE_DIR/splunk-software.yml (spa-owned, no secrets).
GA rows store version and build only. Filename is computed from version, build,
architecture, and product.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore

CATALOG_FILENAME = "splunk-software.yml"
PRERELEASE_DIRNAME = "prerelease"
PRODUCTS = ("splunk", "splunkforwarder")
DEFAULT_ARCHITECTURE = "amd64"
SCHEMA_VERSION = 1


class SoftwareError(Exception):
    """Runtime failure reading the software catalog (exit 1)."""


def package_filename(product: str, version: str, build: str, architecture: str) -> str:
    """GA tarball basename: {product}-{version}-{build}-linux-{architecture}.tgz."""
    return "%s-%s-%s-linux-%s.tgz" % (product, version, build, architecture)


def catalog_path(software_dir: Path) -> Path:
    return Path(software_dir) / CATALOG_FILENAME


def empty_catalog() -> Dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "versions": []}


def read_catalog(software_dir: Path) -> Dict[str, Any]:
    """Parse splunk-software.yml. Missing file is an empty GA catalog."""
    path = catalog_path(software_dir)
    if not path.is_file():
        return empty_catalog()
    if yaml is None:
        raise SoftwareError("PyYAML is required to read %s" % path.name)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SoftwareError("Could not parse %s: %s" % (path.name, exc)) from exc
    if not isinstance(loaded, dict):
        raise SoftwareError("%s must be a mapping" % path.name)
    versions = loaded.get("versions") or []
    if not isinstance(versions, list):
        raise SoftwareError("%s versions must be a list" % path.name)
    rows = []
    for entry in versions:
        if not isinstance(entry, dict):
            raise SoftwareError("%s versions entries must be mappings" % path.name)
        version = str(entry.get("version") or "").strip()
        build = str(entry.get("build") or "").strip()
        if not version or not build:
            raise SoftwareError("%s versions need version and build" % path.name)
        rows.append({"version": version, "build": build})
    catalog: Dict[str, Any] = {
        "schema_version": int(loaded.get("schema_version") or SCHEMA_VERSION),
        "versions": rows,
    }
    if loaded.get("updated"):
        catalog["updated"] = str(loaded["updated"])
    return catalog


def list_prerelease(software_dir: Path) -> List[Dict[str, Any]]:
    """Tarballs in Software/prerelease/ (non-recursive)."""
    folder = Path(software_dir) / PRERELEASE_DIRNAME
    if not folder.is_dir():
        return []
    try:
        names = sorted(
            path.name
            for path in folder.iterdir()
            if path.is_file() and path.name.endswith(".tgz")
        )
    except OSError:
        return []
    return [
        {"kind": "prerelease", "filename": name, "status": "present"} for name in names
    ]


def list_software(
    software_dir: Path,
    architecture: Optional[str] = None,
    product: Optional[str] = None,
) -> Dict[str, Any]:
    """GA catalog rows with computed filenames and on-disk status, plus prerelease files."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    products: Sequence[str] = (product,) if product else PRODUCTS
    root = Path(software_dir)
    exists = root.is_dir()
    catalog = read_catalog(root) if exists else empty_catalog()
    items: List[Dict[str, Any]] = []
    for row in catalog.get("versions") or []:
        for prod in products:
            filename = package_filename(prod, row["version"], row["build"], arch)
            present = exists and (root / filename).is_file()
            items.append(
                {
                    "kind": "ga",
                    "version": row["version"],
                    "build": row["build"],
                    "product": prod,
                    "architecture": arch,
                    "filename": filename,
                    "status": "present" if present else "missing",
                }
            )
    if exists:
        items.extend(list_prerelease(root))
    return {
        "software_dir": str(root),
        "software_dir_exists": exists,
        "architecture": arch,
        "product": product,
        "catalog": catalog,
        "items": items,
    }


def format_software_list_text(data: Any) -> str:
    """Human stdout. JSON mode prints the payload and does not call this."""
    if not isinstance(data, dict):
        return str(data) + "\n"
    lines: List[str] = []
    software = data.get("software_dir")
    if software:
        state = "present" if data.get("software_dir_exists") else "missing"
        lines.append("Software: %s (%s)" % (software, state))
    items = data.get("items") or []
    ga = [row for row in items if isinstance(row, dict) and row.get("kind") == "ga"]
    pre = [
        row for row in items if isinstance(row, dict) and row.get("kind") == "prerelease"
    ]
    for row in ga:
        lines.append("%s  %s" % (row.get("filename"), row.get("status")))
    if pre:
        lines.append("prerelease:")
        for row in pre:
            lines.append("  %s" % row.get("filename"))
    if not ga and not pre:
        lines.append("No software packages found.")
    return "\n".join(lines) + "\n"
