"""Splunk installer catalog and Software directory listing.

The catalog file is $SPA_SOFTWARE_DIR/splunk-software.yml (spa-owned, no secrets).
GA rows store version, build, and architecture (omitted architecture reads as amd64).
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlencode, urljoin, urlparse

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore

CATALOG_FILENAME = "splunk-software.yml"
PRERELEASE_DIRNAME = "prerelease"
PRODUCTS = ("splunk", "splunkforwarder")
DEFAULT_ARCHITECTURE = "amd64"
SCHEMA_VERSION = 1
DOWNLOAD_BASE_URL = "https://download.splunk.com"
PUBLIC_ENTERPRISE_URL = "https://www.splunk.com/en_us/download/splunk-enterprise.html"
PUBLIC_PREVIOUS_URL = "https://www.splunk.com/en_us/download/previous-releases.html"
HTTP_USER_AGENT = "curl/8.11.1"
SPLUNK_HTTP_HOSTS = frozenset({"www.splunk.com", "download.splunk.com"})
HISTORY_UNAVAILABLE_NOTE = "historical listing is unavailable from splunk.com"
UNREACHABLE_NOTE = "splunk.com was unreachable; listing catalog and disk"
UNREACHABLE_EMPTY = (
    "splunk.com unreachable and no catalog; spa software refresh --yes when online"
)
TERMS_URL = "https://www.splunk.com/en_us/legal/splunk-general-terms.html"
REGISTER_YES_HELP = (
    "Confirm this mutation and accept the Splunk General Terms (%s) "
    "for the software being downloaded" % TERMS_URL
)
REGISTER_HINT = "spa software register --version V --build B --yes"
REFRESH_HINT = "spa software refresh --yes"
DOWNLOAD_HINT = "spa software download --yes"
CDN_PRODUCT_SEGMENT = {"splunk": "splunk", "splunkforwarder": "universalforwarder"}
GA_TARBALL = re.compile(
    r"^(splunk|splunkforwarder)-(\d+(?:\.\d+)*)-([0-9a-f]{12})-linux-"
    r"(amd64|x86_64|arm64)\.tgz$"
)
ANY_TARBALL = re.compile(
    r"^(splunkforwarderbeta|splunkbeta|splunkforwarder|splunk)-"
    r"(\d+(?:\.\d+)*)-([0-9a-f]{12})-linux-(amd64|x86_64|arm64)\.tgz$"
)
DOTTED_VERSION = re.compile(r"^\d+(\.\d+)*$")
BUILD_PATTERN = re.compile(r"^[0-9a-f]{12}$")
FETCHER_URL_ENV = "SPA_FETCHER_URL"
FETCHER_UNREACHABLE = (
    "fetcher at SPA_FETCHER_URL did not answer; pin --version and --build"
)
FETCHER_NO_BUILD = (
    "fetcher at SPA_FETCHER_URL found no build for those parameters"
)
ARCHIVE_NOT_PUBLIC = (
    "No public GA archive %s. Daily builds need SPA_FETCHER_URL"
)
def archive_operand_error(action: str) -> str:
    return (
        "spa software %s ARCHIVE needs a linux tarball basename from spa software search.\n"
        "Example: spa software %s splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz --yes"
        % (action, action)
    )


def archive_flag_conflict_error(action: str) -> str:
    return (
        "spa software %s ARCHIVE does not take --version, --build, --product, "
        "--architecture, --channel, or --source.\n"
        "Example: spa software %s splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz --yes"
        % (action, action)
    )


ARCHIVE_OPERAND = archive_operand_error("download")
ARCHIVE_FLAG_CONFLICT = archive_flag_conflict_error("download")
CHANNELS = ("ga", "beta", "daily")
SOURCES = ("fetcher", "splunk.com")
FETCHER_ONLY_FLAGS = frozenset({"--channel", "--source"})
HISTORY_MERGE_NOTE = "history unavailable; merged current latest only"
RUN_EXTRA_VARS_NAME = ".spa-software-extra.yml"
INSTALL_CAUSE_LATEST_UPLOAD_MISSING = "latest-upload-missing"
INSTALL_CAUSE_LATEST_NO_CATALOG = "latest-no-catalog"
INSTALL_CAUSE_PIN_UPLOAD_MISSING = "pin-upload-missing"
INSTALL_CAUSE_PIN_CDN_UNAVAILABLE = "pin-cdn-unavailable"
INSTALL_CAUSE_NONGA_NOT_CCM = "nonga-host-download-not-ccm"
INSTALL_CAUSE_NONGA_UPLOAD_MISSING = "nonga-upload-missing"
INSTALL_CAUSE_NONGA_FETCHER = "nonga-ccm-fetcher"


class SoftwareError(Exception):
    """Runtime failure reading the software catalog (exit 1)."""


def package_prefix(product: str, channel: str = "ga") -> str:
    if channel == "beta":
        return "splunkbeta" if product == "splunk" else "splunkforwarderbeta"
    return product


def package_filename(
    product: str,
    version: str,
    build: str,
    architecture: str,
    channel: str = "ga",
) -> str:
    """Tarball basename for channel: GA/daily use product; beta uses splunkbeta/splunkforwarderbeta."""
    return "%s-%s-%s-linux-%s.tgz" % (
        package_prefix(product, channel),
        version,
        build,
        architecture,
    )


def fetcher_url() -> Optional[str]:
    value = (os.environ.get(FETCHER_URL_ENV) or "").strip()
    return value.rstrip("/") if value else None


def fetcher_is_configured() -> bool:
    return bool(fetcher_url())


def missing_identity_hint() -> str:
    return "%s or %s" % (REGISTER_HINT, REFRESH_HINT)


def disable_host_download_hint(product: str) -> str:
    return "spa config set splunk_defaults.splunk_download.%s false" % product


def install_unavailable(
    product: str,
    version: str,
    architecture: str,
    *,
    cause: str,
    channel: str = "ga",
    provider: Optional[str] = None,
    software_dir: Any = None,
    filename: Optional[str] = None,
) -> str:
    """Operator-facing sentence when the configured version cannot be installed.

    Slice 8 reuses these sentences for register notes. Never tells a CCM operator
    to disable host download for beta/daily.
    """
    directory = str(software_dir) if software_dir else "Software"
    if cause == INSTALL_CAUSE_LATEST_UPLOAD_MISSING:
        return (
            "No archive for %s version %s architecture %s in %s. %s"
            % (product, version, architecture, directory, DOWNLOAD_HINT)
        )
    if cause == INSTALL_CAUSE_LATEST_NO_CATALOG:
        return (
            "No catalog for %s version %s architecture %s. %s"
            % (product, version, architecture, REFRESH_HINT)
        )
    if cause == INSTALL_CAUSE_PIN_UPLOAD_MISSING:
        name = filename or package_filename(product, version, "unknown", architecture)
        return (
            "No archive %s for %s version %s architecture %s in %s. %s"
            % (name, product, version, architecture, directory, DOWNLOAD_HINT)
        )
    if cause == INSTALL_CAUSE_PIN_CDN_UNAVAILABLE:
        if architecture == "arm64":
            return (
                "%s %s architecture arm64 is not available to download from the public CDN. %s"
                % (product, version, disable_host_download_hint(product))
            )
        return (
            "%s %s architecture %s is not available to download. %s"
            % (product, version, architecture, disable_host_download_hint(product))
        )
    if cause == INSTALL_CAUSE_NONGA_NOT_CCM:
        where = provider or "this provider"
        return (
            "%s channel %s host download is not supported on %s. %s"
            % (product, channel, where, disable_host_download_hint(product))
        )
    if cause == INSTALL_CAUSE_NONGA_UPLOAD_MISSING:
        folder = str(Path(directory) / PRERELEASE_DIRNAME)
        return (
            "No prerelease archive for %s channel %s in %s. spa software download --channel %s --yes"
            % (product, channel, folder, channel)
        )
    if cause == INSTALL_CAUSE_NONGA_FETCHER:
        if not fetcher_is_configured():
            return (
                "SPA_FETCHER_URL is not set. Beta/daily host download on CCM needs SPA_FETCHER_URL."
            )
        return FETCHER_UNREACHABLE
    return "Cannot install %s version %s architecture %s." % (
        product,
        version,
        architecture,
    )


def fetcher_live_schema(commands: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """COMMAND_SCHEMA rows advertised in live schema/help/completion."""
    rows = [dict(row) for row in commands]
    if fetcher_is_configured():
        return rows
    out: List[Dict[str, Any]] = []
    for row in rows:
        name = str(row.get("name") or "")
        entry = dict(row)
        if name.startswith("software ") and "flags" in row:
            flags = [
                dict(flag)
                for flag in (row.get("flags") or [])
                if flag.get("long") not in FETCHER_ONLY_FLAGS
                or (name == "software search" and flag.get("long") == "--channel")
            ]
            if flags:
                entry["flags"] = flags
            else:
                entry.pop("flags", None)
        out.append(entry)
    return out


def plat_pkg(architecture: str) -> str:
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    if arch in ("amd64", "x86_64"):
        return "linux-amd64.tgz"
    if arch == "arm64":
        return "linux-arm64.tgz"
    return "linux-%s.tgz" % arch


def fetcher_product(product: str, channel: str) -> str:
    if channel == "beta":
        return "splunkbeta" if product == "splunk" else "splunkforwarderbeta"
    return product


def catalog_path(software_dir: Path) -> Path:
    return Path(software_dir) / CATALOG_FILENAME


def empty_catalog() -> Dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "versions": []}


def _row_architecture(row: Dict[str, Any]) -> str:
    arch = str(row.get("architecture") or "").strip()
    if arch in ("amd64", "x86_64", "arm64"):
        return arch
    return DEFAULT_ARCHITECTURE


def _catalog_identity(version: str, build: str, architecture: Any = None) -> Dict[str, str]:
    return {
        "version": str(version).strip(),
        "build": str(build).strip(),
        "architecture": _row_architecture({"architecture": architecture}),
    }


def _upsert_catalog_identity(
    rows: List[Dict[str, str]], version: str, build: str, architecture: str
) -> None:
    ident = _catalog_identity(version, build, architecture)
    for row in rows:
        if row["version"] == ident["version"] and _row_architecture(row) == ident["architecture"]:
            row["build"] = ident["build"]
            row["architecture"] = ident["architecture"]
            return
    rows.append(ident)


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
        rows.append(_catalog_identity(version, build, entry.get("architecture")))
    catalog: Dict[str, Any] = {
        "schema_version": int(loaded.get("schema_version") or SCHEMA_VERSION),
        "versions": rows,
    }
    if loaded.get("updated"):
        catalog["updated"] = str(loaded["updated"])
    return catalog


def list_prerelease(
    software_dir: Path, architecture: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Tarballs in Software/prerelease/ (non-recursive), optionally by architecture."""
    folder = Path(software_dir) / PRERELEASE_DIRNAME
    if not folder.is_dir():
        return []
    try:
        paths = [
            path
            for path in folder.iterdir()
            if path.is_file() and path.name.endswith(".tgz")
        ]
    except OSError:
        return []
    items: List[Dict[str, Any]] = []
    for path in sorted(paths, key=lambda entry: entry.name):
        if architecture:
            parsed = parse_any_tarball(path.name)
            if not parsed or parsed.get("architecture") != architecture:
                continue
        items.append(
            {"kind": "prerelease", "filename": path.name, "status": "present"}
        )
    return items


def list_software(
    software_dir: Path,
    architecture: Optional[str] = None,
    product: Optional[str] = None,
) -> Dict[str, Any]:
    """GA catalog rows with on-disk status, plus prerelease files matching architecture."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    products: Sequence[str] = (product,) if product else PRODUCTS
    root = Path(software_dir)
    exists = root.is_dir()
    catalog = read_catalog(root) if exists else empty_catalog()
    items: List[Dict[str, Any]] = []
    for row in catalog.get("versions") or []:
        row_arch = _row_architecture(row)
        if row_arch != arch:
            continue
        for prod in products:
            filename = package_filename(prod, row["version"], row["build"], row_arch)
            present = exists and (root / filename).is_file()
            items.append(
                {
                    "kind": "ga",
                    "version": row["version"],
                    "build": row["build"],
                    "product": prod,
                    "architecture": row_arch,
                    "filename": filename,
                    "status": "present" if present else "missing",
                }
            )
    if exists:
        items.extend(list_prerelease(root, architecture=arch))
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


def write_catalog(software_dir: Path, catalog: Dict[str, Any]) -> None:
    """Write splunk-software.yml with version, build, and architecture (no filename, no URL)."""
    if yaml is None:
        raise SoftwareError("PyYAML is required to write %s" % CATALOG_FILENAME)
    root = Path(software_dir)
    root.mkdir(parents=True, exist_ok=True)
    rows = []
    for entry in catalog.get("versions") or []:
        if not isinstance(entry, dict):
            continue
        version = str(entry.get("version") or "").strip()
        build = str(entry.get("build") or "").strip()
        if not version or not build:
            raise SoftwareError("%s versions need version and build" % CATALOG_FILENAME)
        rows.append(_catalog_identity(version, build, entry.get("architecture")))
    payload: Dict[str, Any] = {
        "schema_version": int(catalog.get("schema_version") or SCHEMA_VERSION),
        "updated": str(
            catalog.get("updated")
            or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        ),
        "versions": rows,
    }
    path = catalog_path(root)
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )


def _version_sort_key(text: str) -> tuple:
    parts = []
    for piece in str(text).split("."):
        if piece.isdigit():
            parts.append(int(piece))
        else:
            break
    return tuple(parts)


def version_major(version: str) -> Optional[int]:
    head = str(version).split(".", 1)[0]
    if head.isdigit():
        return int(head)
    return None


def archive_basename(value: str) -> str:
    text = str(value or "").strip()
    if "://" in text:
        return Path(urlparse(text).path).name
    return Path(text).name


def parse_ga_tarball(name: str) -> Optional[Dict[str, str]]:
    match = GA_TARBALL.fullmatch(name)
    if not match:
        return None
    return {
        "product": match.group(1),
        "version": match.group(2),
        "build": match.group(3),
        "architecture": match.group(4),
        "filename": name,
    }


DATA_FILENAME = re.compile(r'data-filename="([^"]+)"')


def parse_ga_download_html(html: str) -> List[Dict[str, str]]:
    """Parse data-filename linux tgz rows from a splunk.com download page."""
    found: List[Dict[str, str]] = []
    seen = set()
    for name in DATA_FILENAME.findall(html or ""):
        parsed = parse_ga_tarball(name)
        if not parsed:
            continue
        key = (parsed["product"], parsed["version"], parsed["build"], parsed["architecture"])
        if key in seen:
            continue
        seen.add(key)
        found.append(parsed)
    return found


def _decode_body(body: Any) -> str:
    if isinstance(body, str):
        return body
    return (body or b"").decode("utf-8", "replace")


def _http_headers(url: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    headers = dict(extra or {})
    host = (urlparse(url).hostname or "").lower()
    if host in SPLUNK_HTTP_HOSTS:
        headers.setdefault("User-Agent", HTTP_USER_AGENT)
    return headers


def get_html(url: str, http: Any = None) -> Optional[str]:
    """GET html with the curl User-Agent. None on timeout, OSError, or non-200."""
    client = http or _UrllibHttp()
    headers = _http_headers(url)
    current = url
    try:
        for _ in range(10):
            try:
                result = client.request("GET", current, headers)
            except OSError:
                return None
            status = int(getattr(result, "status", 0) or 0)
            if status in (301, 302, 303, 307, 308):
                location = _header(result.headers, "Location")
                if not location:
                    return None
                current = urljoin(current, location)
                continue
            if status not in (200, 206):
                return None
            return _decode_body(getattr(result, "body", b"") or b"")
    except OSError:
        return None
    return None


def version_matches(wanted: Optional[str], version: str, latest: Optional[str]) -> bool:
    """Match latest, a prefix (10.6 / 10.6.x), an exact pin, or the refresh window when omitted."""
    text = (wanted or "").strip()
    if not text:
        return in_window(version, latest)
    if text.lower() == "latest":
        return bool(latest) and version == latest
    if text.lower().endswith(".x"):
        text = text[:-2]
    wanted_parts = _version_sort_key(text)
    version_parts = _version_sort_key(version)
    if not wanted_parts:
        return False
    return version_parts[: len(wanted_parts)] == wanted_parts


def _ga_identities(rows: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    """Version+build only. Search must not use this to stamp architecture onto listed rows."""
    by_version: Dict[str, Dict[str, str]] = {}
    for row in rows:
        version = str(row.get("version") or "").strip()
        build = str(row.get("build") or "").strip()
        if not version or not build:
            continue
        existing = by_version.get(version)
        if existing is None or (
            row.get("product") == "splunk" and existing.get("product") != "splunk"
        ):
            by_version[version] = {
                "version": version,
                "build": build,
                "product": str(row.get("product") or "splunk"),
            }
    return list(by_version.values())


def _listed_enterprise_identities(
    rows: Sequence[Dict[str, str]], architecture: str
) -> List[Dict[str, str]]:
    """Version+build from listed Enterprise data-filename rows for this architecture."""
    found: List[Dict[str, str]] = []
    seen = set()
    for row in _listed_catalog_identities(rows):
        if row["architecture"] != architecture:
            continue
        key = (row["version"], row["build"])
        if key in seen:
            continue
        seen.add(key)
        found.append({"version": row["version"], "build": row["build"]})
    return found


def _listed_catalog_identities(rows: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    """Version+build+architecture from listed Enterprise data-filename rows."""
    found: List[Dict[str, str]] = []
    seen = set()
    for row in rows:
        if str(row.get("product") or "") != "splunk":
            continue
        version = str(row.get("version") or "").strip()
        build = str(row.get("build") or "").strip()
        architecture = _row_architecture(row)
        if not version or not build:
            continue
        key = (version, architecture)
        if key in seen:
            continue
        seen.add(key)
        found.append(_catalog_identity(version, build, architecture))
    return found


def _listed_ga_search_items(
    software_dir: Path,
    rows: Sequence[Dict[str, str]],
    *,
    products: Sequence[str],
    architecture: str,
    version: Optional[str],
    latest: Optional[str],
) -> List[Dict[str, str]]:
    """Search rows from listed data-filename identities. Pairs UF from listed Enterprise."""
    matching = [
        ident
        for ident in _listed_enterprise_identities(rows, architecture)
        if version_matches(version, ident["version"], latest)
    ]
    return _search_rows(
        matching,
        products,
        architecture,
        channel="ga",
        default_source="splunk.com",
        software_dir=software_dir,
    )


def _highest_identity(rows: Sequence[Dict[str, str]]) -> Optional[str]:
    highest = _highest_row(rows)
    return None if highest is None else highest["version"]


def _highest_row(rows: Sequence[Dict[str, str]]) -> Optional[Dict[str, str]]:
    if not rows:
        return None
    return max(rows, key=lambda row: _version_sort_key(row["version"]))


def _ga_search_row(
    software_dir: Path,
    *,
    product: str,
    version: str,
    build: str,
    architecture: str,
    source: str,
    channel: str = "ga",
) -> Dict[str, str]:
    filename = package_filename(product, version, build, architecture, channel=channel)
    row: Dict[str, str] = {
        "product": product,
        "version": version,
        "build": build,
        "architecture": architecture,
        "filename": filename,
        "source": source,
        "channel": channel,
        "status": _tarball_status(software_dir, filename, channel),
    }
    return row


def _latest_ga_search_items(
    software_dir: Path,
    *,
    products: Sequence[str],
    architecture: str,
    public: Dict[str, Any],
) -> List[Dict[str, str]]:
    catalog_latest = _highest_row(
        [
            row
            for row in list(read_catalog(software_dir).get("versions") or [])
            if _row_architecture(row) == architecture
        ]
    )
    remote_latest = None
    if public.get("ok"):
        remote_latest = _highest_row(
            _listed_enterprise_identities(
                list(public.get("current") or []), architecture
            )
        )
    items: List[Dict[str, str]] = []
    for prod in products:
        if catalog_latest is not None:
            items.append(
                _ga_search_row(
                    software_dir,
                    product=prod,
                    version=catalog_latest["version"],
                    build=catalog_latest["build"],
                    architecture=architecture,
                    source="catalog",
                )
            )
        if remote_latest is not None:
            items.append(
                _ga_search_row(
                    software_dir,
                    product=prod,
                    version=remote_latest["version"],
                    build=remote_latest["build"],
                    architecture=architecture,
                    source="remote",
                )
            )
        disk_latest = _highest_row(
            list_ga_tarballs(
                software_dir, product=prod, architecture=architecture
            )
        )
        if disk_latest is not None:
            items.append(
                _ga_search_row(
                    software_dir,
                    product=prod,
                    version=disk_latest["version"],
                    build=disk_latest["build"],
                    architecture=architecture,
                    source="disk",
                )
            )
    return items


def fetch_public_ga(http: Any = None) -> Dict[str, Any]:
    """Live splunk.com current page plus previous-releases. Never GETs a tarball."""
    current_html = get_html(PUBLIC_ENTERPRISE_URL, http)
    if current_html is None:
        return {
            "ok": False,
            "current": [],
            "history": [],
            "notes": [UNREACHABLE_NOTE],
        }
    current = parse_ga_download_html(current_html)
    # A 200 page with no linux tgz rows is the same failure as an unreachable page.
    if not current:
        return {
            "ok": False,
            "current": [],
            "history": [],
            "notes": [UNREACHABLE_NOTE],
        }
    notes: List[str] = []
    history_html = get_html(PUBLIC_PREVIOUS_URL, http)
    if history_html is None:
        notes.append(HISTORY_UNAVAILABLE_NOTE)
        history: List[Dict[str, str]] = []
    else:
        history = parse_ga_download_html(history_html)
        # Zero linux tgz rows is not a complete history (challenge page or markup change).
        if not history:
            notes.append(HISTORY_UNAVAILABLE_NOTE)
    return {"ok": True, "current": current, "history": history, "notes": notes}


def _local_ga_identities(
    software_dir: Path,
    product: Optional[str],
    architecture: str,
) -> List[Dict[str, str]]:
    by_version: Dict[str, Dict[str, str]] = {}
    for row in read_catalog(software_dir).get("versions") or []:
        if _row_architecture(row) != architecture:
            continue
        by_version[str(row["version"])] = {
            "version": str(row["version"]),
            "build": str(row["build"]),
            "source": "catalog",
        }
    for tarball in list_ga_tarballs(
        software_dir, product=product, architecture=architecture
    ):
        version = tarball["version"]
        if version not in by_version:
            by_version[version] = {
                "version": version,
                "build": tarball["build"],
                "source": "disk",
            }
    return list(by_version.values())


def _tarball_present(software_dir: Path, filename: str, channel: str) -> bool:
    root = Path(software_dir)
    if channel in ("beta", "daily"):
        return (root / PRERELEASE_DIRNAME / filename).is_file()
    return (root / filename).is_file()


def _tarball_status(software_dir: Path, filename: str, channel: str) -> str:
    return "present" if _tarball_present(software_dir, filename, channel) else "missing"


def _prerelease_tarballs(
    software_dir: Path,
    *,
    product: Optional[str],
    architecture: str,
    channel: str,
) -> List[Dict[str, str]]:
    folder = Path(software_dir) / PRERELEASE_DIRNAME
    if not folder.is_dir():
        return []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    found: List[Dict[str, str]] = []
    for entry in entries:
        if not entry.is_file():
            continue
        parsed = parse_any_tarball(entry.name)
        if not parsed:
            continue
        if product and parsed["product"] != product:
            continue
        if architecture and parsed["architecture"] != architecture:
            continue
        if channel == "beta" and parsed["channel"] != "beta":
            continue
        if channel == "daily" and parsed["channel"] == "beta":
            continue
        row = dict(parsed)
        row["channel"] = channel
        found.append(row)
    return found


def _downloaded_search_items(
    software_dir: Path,
    *,
    version: Optional[str],
    architecture: str,
    product: Optional[str],
    channel: str,
) -> List[Dict[str, str]]:
    wanted = None if version is None else str(version).strip()
    if channel == "ga":
        tarballs = list_ga_tarballs(
            software_dir, product=product, architecture=architecture
        )
    else:
        tarballs = _prerelease_tarballs(
            software_dir,
            product=product,
            architecture=architecture,
            channel=channel,
        )
    latest = _highest_identity(tarballs)
    matching = [
        row for row in tarballs if version_matches(wanted, row["version"], latest)
    ]
    items: List[Dict[str, str]] = []
    ordered = sorted(
        matching, key=lambda row: _version_sort_key(row["version"]), reverse=True
    )
    for tarball in ordered:
        row: Dict[str, str] = {
            "product": tarball["product"],
            "version": tarball["version"],
            "build": tarball["build"],
            "architecture": tarball.get("architecture") or architecture,
            "filename": tarball["filename"],
            "source": "disk",
            "channel": channel,
            "status": "present",
        }
        items.append(row)
    return items


def _search_rows(
    idents: Sequence[Dict[str, str]],
    products: Sequence[str],
    architecture: str,
    *,
    channel: str,
    default_source: str,
    software_dir: Optional[Path] = None,
) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    ordered = sorted(
        idents, key=lambda row: _version_sort_key(row["version"]), reverse=True
    )
    for ident in ordered:
        for prod in products:
            filename = package_filename(
                prod, ident["version"], ident["build"], architecture, channel=channel
            )
            source = ident.get("source") or default_source
            row: Dict[str, str] = {
                "product": prod,
                "version": ident["version"],
                "build": ident["build"],
                "architecture": architecture,
                "filename": filename,
                "source": source,
                "channel": channel,
            }
            if software_dir is not None:
                row["status"] = _tarball_status(software_dir, filename, channel)
            items.append(row)
    return items


def list_ga_tarballs(
    software_dir: Path,
    product: Optional[str] = None,
    architecture: Optional[str] = None,
) -> List[Dict[str, str]]:
    root = Path(software_dir)
    if not root.is_dir():
        return []
    found: List[Dict[str, str]] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.is_file():
            continue
        parsed = parse_ga_tarball(entry.name)
        if not parsed:
            continue
        if product and parsed["product"] != product:
            continue
        if architecture and parsed["architecture"] != architecture:
            continue
        found.append(parsed)
    return found


def highest_version(software_dir: Path, product: Optional[str] = None, architecture: Optional[str] = None) -> Optional[str]:
    versions = [row["version"] for row in read_catalog(software_dir).get("versions") or []]
    for tarball in list_ga_tarballs(software_dir, product=product, architecture=architecture):
        versions.append(tarball["version"])
    if not versions:
        return None
    return max(versions, key=_version_sort_key)


def in_window(version: str, highest: Optional[str]) -> bool:
    """True when version's major is at least highest major − 1, or the catalog is empty."""
    if not highest:
        return True
    wanted = version_major(version)
    ceiling = version_major(highest)
    if wanted is None or ceiling is None:
        return True
    return wanted >= ceiling - 1


def resolve_ga(
    software_dir: Path,
    product: str,
    version: str,
    architecture: str,
    splunk_build: Optional[str] = None,
) -> Optional[Dict[str, str]]:
    """Resolve GA version+build from pin, catalog, or a matching top-level tarball."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    pinned = (splunk_build or "").strip()
    if pinned:
        if not DOTTED_VERSION.fullmatch(str(version or "").strip()):
            raise SoftwareError("splunk_build requires a dotted splunk_version")
        if not BUILD_PATTERN.fullmatch(pinned):
            raise SoftwareError("splunk_build must be twelve lowercase hex characters")
        return {
            "version": str(version).strip(),
            "build": pinned,
            "product": product,
            "architecture": arch,
            "source": "pin",
        }
    catalog_rows = list(read_catalog(software_dir).get("versions") or [])
    if version == "latest":
        candidates: List[tuple] = []
        for row in catalog_rows:
            candidates.append((row["version"], row["build"], "catalog"))
        for tarball in list_ga_tarballs(software_dir, product=product, architecture=arch):
            candidates.append((tarball["version"], tarball["build"], "disk"))
        if not candidates:
            return None
        version_str, build, source = max(
            candidates,
            key=lambda item: (_version_sort_key(item[0]), 1 if item[2] == "catalog" else 0),
        )
        return {
            "version": version_str,
            "build": build,
            "product": product,
            "architecture": arch,
            "source": source,
        }
    wanted = str(version or "").strip()
    for row in catalog_rows:
        if row["version"] == wanted:
            return {
                "version": row["version"],
                "build": row["build"],
                "product": product,
                "architecture": arch,
                "source": "catalog",
            }
    for tarball in list_ga_tarballs(software_dir, product=product, architecture=arch):
        if tarball["version"] == wanted:
            return {
                "version": tarball["version"],
                "build": tarball["build"],
                "product": product,
                "architecture": arch,
                "source": "disk",
            }
    return None


def newest_prerelease_filename(
    folder: Path,
    product: str,
    channel: str,
    architecture: str,
    version: str = "latest",
) -> Optional[str]:
    """Newest matching prerelease tarball by version sort, not alphabetical filename order."""
    root = Path(folder)
    if not root.is_dir():
        return None
    try:
        entries = list(root.iterdir())
    except OSError:
        return None
    matches: List[Dict[str, str]] = []
    for entry in entries:
        if not entry.is_file():
            continue
        parsed = parse_any_tarball(entry.name)
        if not parsed or parsed["product"] != product:
            continue
        if channel == "beta" and parsed["channel"] != "beta":
            continue
        if channel == "daily" and parsed["channel"] == "beta":
            continue
        if version != "latest" and parsed["version"] != version:
            continue
        if architecture and parsed["architecture"] != architecture:
            continue
        matches.append(parsed)
    if not matches:
        return None
    return max(matches, key=lambda row: _version_sort_key(row["version"]))["filename"]


def install_identities(
    software_dir: Path,
    config: Dict[str, Any],
    provider: Optional[str] = None,
    architecture_override: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Resolve the installer identity each required product will install.

    Upload + latest is the newest matching tarball on disk. Host download + latest
    is the newest catalog row. Dotted pins are pin, then catalog, then disk.
    ``provider`` is passed in; this function does not detect it.
    """
    from spa.preflight import product_host_download, required_installer_specs

    directory = Path(software_dir)
    found: List[Dict[str, str]] = []
    for spec in required_installer_specs(config):
        product = spec["arch_type"]
        if product == "windowsforwarder":
            continue
        version = spec["version"]
        arch = architecture_override or spec["architecture"]
        channel = spec.get("channel") or "ga"
        host_download = product_host_download(config, product)
        mode = "host-download" if host_download else "upload"
        if channel in ("beta", "daily"):
            if host_download and provider == "ccm":
                found.append(
                    {
                        "product": product,
                        "version": version,
                        "build": spec.get("build") or "",
                        "architecture": arch,
                        "channel": channel,
                        "source": "fetcher",
                        "mode": "host-download",
                        "requested_version": version,
                        "requested_build": spec.get("build") or "",
                    }
                )
                continue
            filename = newest_prerelease_filename(
                directory / PRERELEASE_DIRNAME,
                product,
                channel,
                arch,
                version=version,
            )
            if not filename:
                continue
            parsed = parse_any_tarball(filename)
            if not parsed:
                continue
            found.append(
                {
                    "product": product,
                    "version": parsed["version"],
                    "build": parsed["build"],
                    "architecture": parsed["architecture"],
                    "channel": channel,
                    "source": "prerelease",
                    "mode": "upload",
                    "requested_version": version,
                    "requested_build": spec.get("build") or "",
                }
            )
            continue
        if version == "latest":
            if host_download:
                highest = _highest_row(list(read_catalog(directory).get("versions") or []))
                if highest is None:
                    continue
                found.append(
                    {
                        "product": product,
                        "version": highest["version"],
                        "build": highest["build"],
                        "architecture": arch,
                        "channel": "ga",
                        "source": "catalog",
                        "mode": mode,
                        "requested_version": version,
                        "requested_build": spec.get("build") or "",
                    }
                )
                continue
            tarballs = list_ga_tarballs(
                directory, product=product, architecture=arch
            )
            if not tarballs:
                continue
            best = max(tarballs, key=lambda row: _version_sort_key(row["version"]))
            found.append(
                {
                    "product": product,
                    "version": best["version"],
                    "build": best["build"],
                    "architecture": arch,
                    "channel": "ga",
                    "source": "disk",
                    "mode": mode,
                    "requested_version": version,
                    "requested_build": spec.get("build") or "",
                }
            )
            continue
        identity = resolve_ga(
            directory,
            product=product,
            version=version,
            architecture=arch,
            splunk_build=spec.get("build"),
        )
        if identity is None:
            continue
        found.append(
            {
                "product": product,
                "version": identity["version"],
                "build": identity["build"],
                "architecture": identity["architecture"],
                "channel": "ga",
                "source": identity.get("source") or "catalog",
                "mode": mode,
                "requested_version": version,
                "requested_build": spec.get("build") or "",
            }
        )
    return found


def install_plan_notes(rows: Sequence[Dict[str, str]]) -> List[str]:
    """Human lines for the identity deploy will install on new hosts."""
    notes: List[str] = []
    for row in rows:
        notes.append(
            "Will install %s %s (%s, %s). Existing hosts keep the installed version."
            % (row["product"], row["version"], row["source"], row["mode"])
        )
    return notes


def software_plan(rows: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    """Agent envelope: product, version, build, source, and upload vs host download."""
    plan: List[Dict[str, str]] = []
    for row in rows:
        plan.append(
            {
                "product": row["product"],
                "version": row["version"],
                "build": row.get("build") or "",
                "source": row["source"],
                "mode": row["mode"],
            }
        )
    return plan


def ga_download_url(product: str, version: str, build: str, architecture: str) -> str:
    filename = package_filename(product, version, build, architecture)
    segment = CDN_PRODUCT_SEGMENT.get(product) or "splunk"
    return "%s/products/%s/releases/%s/linux/%s" % (
        DOWNLOAD_BASE_URL,
        segment,
        version,
        filename,
    )


@dataclass
class HeadResult:
    status: int
    url: str
    headers: Dict[str, str]
    body: bytes = b""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class _UrllibHttp:
    def request(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        dest: Optional[str] = None,
    ) -> HeadResult:
        headers = _http_headers(url, headers)
        request = urllib.request.Request(url, method=method, headers=headers)
        opener = urllib.request.build_opener(_NoRedirect)
        timeout = 30 if method == "HEAD" or dest is None else 3600
        try:
            with opener.open(request, timeout=timeout) as response:
                body = b""
                if dest:
                    with open(dest, "wb") as handle:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            handle.write(chunk)
                elif method == "GET":
                    body = response.read()
                return HeadResult(
                    status=int(getattr(response, "status", 200) or 200),
                    url=str(getattr(response, "geturl", lambda: url)()),
                    headers={str(key): str(value) for key, value in response.headers.items()},
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            return HeadResult(
                status=int(exc.code),
                url=url,
                headers={str(key): str(value) for key, value in (exc.headers or {}).items()},
            )


def _header(headers: Dict[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value)
    return ""


def head(url: str, http: Any = None) -> HeadResult:
    """HEAD url, following redirects. Fallback GET Range: bytes=0-0 if HEAD is refused."""
    client = http or _UrllibHttp()
    current = url
    method = "HEAD"
    extra: Optional[Dict[str, str]] = None
    for _ in range(10):
        headers = _http_headers(current, extra)
        try:
            result = client.request(method, current, headers)
        except OSError as exc:
            raise SoftwareError("HEAD of %s failed: %s" % (current, exc)) from exc
        if result.status in (301, 302, 303, 307, 308):
            location = _header(result.headers, "Location")
            if not location:
                return result
            current = urljoin(current, location)
            continue
        if method == "HEAD" and result.status in (405, 501):
            method = "GET"
            extra = {"Range": "bytes=0-0"}
            continue
        return result
    raise SoftwareError("HEAD of %s exceeded redirect limit" % url)


def download(url: str, dest: Path, http: Any = None) -> None:
    """GET url into dest, following redirects. Writes dest's exact basename."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    client = http or _UrllibHttp()
    current = url
    try:
        for _ in range(10):
            headers = _http_headers(current)
            try:
                result = client.request("GET", current, headers, dest=str(tmp))
            except TypeError:
                result = client.request("GET", current, headers)
            except OSError as exc:
                raise SoftwareError("GET of %s failed: %s" % (current, exc)) from exc
            if result.status in (301, 302, 303, 307, 308):
                location = _header(result.headers, "Location")
                if not location:
                    raise SoftwareError("GET of %s redirected without Location" % current)
                if tmp.exists():
                    tmp.unlink()
                current = urljoin(current, location)
                continue
            if result.status not in (200, 206):
                raise SoftwareError(
                    "GET of %s failed with status %s" % (current, result.status)
                )
            body = getattr(result, "body", b"") or b""
            if body:
                tmp.write_bytes(body)
            if not tmp.is_file():
                raise SoftwareError("GET of %s returned no body" % current)
            tmp.replace(dest)
            return
        raise SoftwareError("GET of %s exceeded redirect limit" % url)
    finally:
        if tmp.exists():
            tmp.unlink()


def _catalog_has_identity(
    software_dir: Path, version: str, build: str, architecture: str
) -> bool:
    arch = _row_architecture({"architecture": architecture})
    for row in read_catalog(software_dir).get("versions") or []:
        if (
            str(row.get("version") or "") == version
            and str(row.get("build") or "") == build
            and _row_architecture(row) == arch
        ):
            return True
    return False


def resolve_archive_identity(
    software_dir: Path,
    archive: str,
    http: Any = None,
    *,
    check_disk: bool = False,
    action: str = "download",
) -> Dict[str, str]:
    """Parse ARCHIVE and decide ga, beta, or daily. Does not GET a tarball."""
    name = archive_basename(archive)
    parsed = parse_any_tarball(name)
    if not parsed:
        raise SoftwareError(archive_operand_error(action))
    root = Path(software_dir)
    if parsed["channel"] == "beta":
        return parsed
    if check_disk:
        if (root / name).is_file():
            parsed["channel"] = "ga"
            parsed["source"] = "disk"
            return parsed
        if (root / PRERELEASE_DIRNAME / name).is_file():
            parsed["channel"] = "daily"
            parsed["source"] = "disk"
            return parsed
    if _catalog_has_identity(
        root, parsed["version"], parsed["build"], parsed["architecture"]
    ):
        parsed["channel"] = "ga"
        parsed["source"] = "catalog"
        return parsed
    kind, err = _probe_ga_cdn_head(
        parsed["product"],
        parsed["version"],
        parsed["build"],
        parsed["architecture"],
        http=http,
    )
    if kind == "ok":
        parsed["channel"] = "ga"
        parsed["source"] = "remote"
        return parsed
    if kind == "error":
        raise SoftwareError(err or "HEAD of public GA archive failed")
    parsed["channel"] = "daily"
    parsed["source"] = "fetcher"
    return parsed


def _download_item(
    *,
    product: str,
    version: str,
    build: str,
    architecture: str,
    filename: str,
    dest: Path,
    channel: str,
) -> Dict[str, str]:
    return {
        "product": product,
        "version": version,
        "build": build,
        "architecture": architecture,
        "filename": filename,
        "path": str(dest),
        "channel": channel,
    }


def _download_archive(
    software_dir: Path,
    archive: str,
    http: Any = None,
) -> Dict[str, Any]:
    """GET one linux tarball. Catalog or CDN HEAD is public GA; otherwise daily fetcher."""
    parsed = resolve_archive_identity(software_dir, archive, http, action="download")
    root = Path(software_dir)
    name = parsed["filename"]
    product = parsed["product"]
    version = parsed["version"]
    build = parsed["build"]
    arch = parsed["architecture"]
    channel = parsed["channel"]
    if channel == "beta":
        if not fetcher_is_configured():
            raise SoftwareError(FETCHER_UNREACHABLE)
        fetched = fetch_build(
            product,
            channel="beta",
            architecture=arch,
            version=version,
            build=build,
            http=http,
        )
        if fetched.get("filename") != name:
            raise SoftwareError(FETCHER_NO_BUILD)
        dest = root / PRERELEASE_DIRNAME / name
        download(fetched["artifact_url"], dest, http=http)
        return {
            "software_dir": str(root),
            "items": [
                _download_item(
                    product=product,
                    version=version,
                    build=build,
                    architecture=arch,
                    filename=name,
                    dest=dest,
                    channel="beta",
                )
            ],
        }
    if channel == "ga":
        dest = root / name
        kind, err = _probe_ga_cdn_head(product, version, build, arch, http=http)
        if kind == "ok":
            download(ga_download_url(product, version, build, arch), dest, http=http)
            return {
                "software_dir": str(root),
                "items": [
                    _download_item(
                        product=product,
                        version=version,
                        build=build,
                        architecture=arch,
                        filename=name,
                        dest=dest,
                        channel="ga",
                    )
                ],
            }
        if kind == "error":
            raise SoftwareError(err or "HEAD of public GA archive failed")
        if not fetcher_is_configured():
            raise SoftwareError(ARCHIVE_NOT_PUBLIC % name)
    if not fetcher_is_configured():
        raise SoftwareError(ARCHIVE_NOT_PUBLIC % name)
    fetched = fetch_build(
        product,
        channel="daily",
        architecture=arch,
        version=version,
        build=build,
        http=http,
    )
    if fetched.get("filename") != name:
        raise SoftwareError(FETCHER_NO_BUILD)
    dest = root / PRERELEASE_DIRNAME / name
    download(fetched["artifact_url"], dest, http=http)
    return {
        "software_dir": str(root),
        "items": [
            _download_item(
                product=product,
                version=version,
                build=build,
                architecture=arch,
                filename=name,
                dest=dest,
                channel="daily",
            )
        ],
    }


def config_tarball_architecture(config_path: Optional[Path] = None) -> str:
    """splunk_defaults.splunk_architecture from an env config, else amd64."""
    if config_path is None:
        return DEFAULT_ARCHITECTURE
    path = Path(config_path)
    if not path.is_file():
        return DEFAULT_ARCHITECTURE
    arch = str(_authored_defaults(path).get("splunk_architecture") or "").strip()
    if arch in ("amd64", "x86_64", "arm64"):
        return arch
    return DEFAULT_ARCHITECTURE


def download_software(
    software_dir: Path,
    *,
    version: Optional[str] = None,
    build: Optional[str] = None,
    architecture: Optional[str] = None,
    product: Optional[str] = None,
    channel: Optional[str] = None,
    source: Optional[str] = None,
    archive: Optional[str] = None,
    config_path: Optional[Path] = None,
    http: Any = None,
) -> Dict[str, Any]:
    """Resolve identity and GET each product tarball into Software (GA top level, non-GA prerelease/)."""
    if archive:
        return _download_archive(software_dir, archive, http=http)
    arch = (architecture or "").strip() or config_tarball_architecture(config_path)
    products: Sequence[str] = (product,) if product else PRODUCTS
    wanted_version = str(version or "latest").strip() or "latest"
    wanted_build = str(build or "").strip()
    ch = (channel or "ga").strip() or "ga"
    root = Path(software_dir)
    items: List[Dict[str, str]] = []
    for prod in products:
        identity = resolve(
            root,
            product=prod,
            version=wanted_version,
            architecture=arch,
            splunk_build=wanted_build or None,
            channel=ch,
            source=source,
            http=http,
        )
        if identity is None:
            raise SoftwareError(
                "No GA identity for %s version %s architecture %s. %s"
                % (prod, wanted_version, arch, missing_identity_hint())
            )
        filename = identity.get("filename") or package_filename(
            prod,
            identity["version"],
            identity["build"],
            identity.get("architecture") or arch,
            channel=ch,
        )
        artifact = identity.get("artifact_url") or ""
        if ch in ("beta", "daily"):
            dest = root / PRERELEASE_DIRNAME / filename
            url = artifact
            if not url:
                raise SoftwareError(FETCHER_UNREACHABLE)
        else:
            dest = root / filename
            url = identity.get("url") or ga_download_url(
                prod, identity["version"], identity["build"], identity.get("architecture") or arch
            )
            kind, err = _probe_ga_cdn_head(
                prod,
                identity["version"],
                identity["build"],
                identity.get("architecture") or arch,
                http=http,
            )
            if kind != "ok":
                raise SoftwareError(
                    err
                    or install_unavailable(
                        prod,
                        identity["version"],
                        identity.get("architecture") or arch,
                        cause=INSTALL_CAUSE_PIN_CDN_UNAVAILABLE,
                    )
                )
        download(url, dest, http=http)
        items.append(
            {
                "product": prod,
                "version": identity["version"],
                "build": identity["build"],
                "architecture": identity.get("architecture") or arch,
                "filename": filename,
                "path": str(dest),
                "channel": ch,
            }
        )
    return {"software_dir": str(root), "items": items}


def format_software_download_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    lines: List[str] = []
    for row in data.get("items") or []:
        if isinstance(row, dict) and row.get("filename"):
            lines.append("Downloaded %s" % row["filename"])
    if not lines:
        return "Downloaded software.\n"
    return "\n".join(lines) + "\n"


def _probe_ga_cdn_head(
    product: str,
    version: str,
    build: str,
    architecture: str,
    http: Any = None,
) -> Tuple[str, Optional[str]]:
    """HEAD the public CDN URL. ('ok', None), ('not_public', sentence), or ('error', text)."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    url = ga_download_url(product, version, build, arch)
    try:
        result = head(url, http=http)
    except SoftwareError as exc:
        return "error", str(exc)
    if result.status in (200, 206):
        return "ok", None
    if result.status in (403, 404):
        return (
            "not_public",
            install_unavailable(
                product, version, arch, cause=INSTALL_CAUSE_PIN_CDN_UNAVAILABLE
            ),
        )
    return "error", "HEAD of %s failed with status %s" % (url, result.status)


def validate_ga_head(
    product: str,
    version: str,
    build: str,
    architecture: str,
    http: Any = None,
) -> Optional[str]:
    """None when the CDN object is available. Error text otherwise. Never writes a file."""
    kind, err = _probe_ga_cdn_head(product, version, build, architecture, http=http)
    if kind == "ok":
        return None
    return err


def _require_version_build(version: str, build: str) -> None:
    if not DOTTED_VERSION.fullmatch(str(version or "").strip()):
        raise SoftwareError("spa software register needs a dotted --version (not latest)")
    if not BUILD_PATTERN.fullmatch(str(build or "").strip()):
        raise SoftwareError("spa software register --build must be twelve lowercase hex characters")


def _is_latest_version(version: str) -> bool:
    return str(version or "").strip().lower() == "latest"


def _authored_defaults(config_path: Path) -> Dict[str, Any]:
    if yaml is None:
        return {}
    loaded = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    defaults = loaded.get("splunk_defaults") if isinstance(loaded, dict) else None
    return defaults if isinstance(defaults, dict) else {}


def _version_overlays(config: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    for env in config.get("splunk_environments") or []:
        if not isinstance(env, dict):
            continue
        version = str(env.get("splunk_version") or "").strip()
        if not version:
            continue
        name = str(env.get("splunk_env_name") or "environment")
        found.append("%s=%s" % (name, version))
    for host in config.get("splunk_hosts") or []:
        if not isinstance(host, dict):
            continue
        version = str(host.get("splunk_version") or "").strip()
        if not version:
            continue
        name = str(host.get("name") or "host")
        found.append("%s=%s" % (name, version))
    return found


def _register_download_notes(data: Dict[str, Any], config_path: Path) -> None:
    """notes/next only when host-download + channel cannot deploy. Never calls the network."""
    from spa.next_steps import item
    from spa.preflight import load_config_mapping, product_host_download, required_installer_specs
    from spa.providers import provider_from_config

    try:
        config = load_config_mapping(config_path)
    except Exception:
        return
    if not isinstance(config, dict):
        return
    provider = provider_from_config(config)
    notes: List[str] = []
    nxt: List[Dict[str, Any]] = []
    seen = set()
    for spec in required_installer_specs(config):
        product = spec.get("arch_type") or ""
        if product in seen or product == "windowsforwarder":
            continue
        channel = spec.get("channel") or "ga"
        if channel not in ("beta", "daily"):
            continue
        if not product_host_download(config, product):
            continue
        seen.add(product)
        version = spec.get("version") or "latest"
        arch = spec.get("architecture") or DEFAULT_ARCHITECTURE
        if provider != "ccm":
            sentence = install_unavailable(
                product,
                version,
                arch,
                cause=INSTALL_CAUSE_NONGA_NOT_CCM,
                channel=channel,
                provider=provider or "this provider",
            )
            notes.append(sentence)
            nxt.append(
                item(
                    "splunk_defaults.splunk_download.%s" % product,
                    sentence,
                    disable_host_download_hint(product),
                )
            )
            continue
        if fetcher_is_configured():
            continue
        sentence = install_unavailable(
            product,
            version,
            arch,
            cause=INSTALL_CAUSE_NONGA_FETCHER,
            channel=channel,
        )
        notes.append(sentence)
        nxt.append(item("spa.fetcher.url", sentence))
    if notes:
        data["notes"] = notes
    if nxt:
        data["next"] = nxt


def _register_latest(
    config_path: Optional[Path],
    spa_home: Optional[Path],
    channel: Optional[str] = None,
) -> Dict[str, Any]:
    if config_path is None or not Path(config_path).is_file():
        raise SoftwareError(
            "spa software register --version latest needs a splunk_config.yml environment."
        )
    if spa_home is None:
        raise SoftwareError("spa software register --version latest needs SPA_HOME")
    from spa.config_edit import ConfigEditError, config_mutate
    from spa.preflight import load_config_mapping

    path = Path(config_path)
    home = Path(spa_home)
    ch = (channel or "").strip()
    authored = _authored_defaults(path)
    unset_build = "splunk_build" in authored
    unset_channel = ch not in CHANNELS and "splunk_channel" in authored

    def mutate(document: Dict[str, Any], warnings: List[str]) -> None:
        defaults = document.get("splunk_defaults")
        if not isinstance(defaults, dict):
            raise ConfigEditError("splunk_defaults must be a mapping")
        defaults.pop("splunk_build", None)
        defaults["splunk_version"] = "latest"
        if ch in CHANNELS:
            defaults["splunk_channel"] = ch
        else:
            defaults.pop("splunk_channel", None)

    try:
        edited = config_mutate(path, home, mutate, validate=True, command="software register")
    except ConfigEditError as exc:
        raise SoftwareError(str(exc)) from exc
    if not edited.get("ready", True):
        raise SoftwareError("spa software register --version latest was not applied")
    data: Dict[str, Any] = {
        "destination": "config",
        "version": "latest",
        "pinned": ["splunk_defaults.splunk_version"],
    }
    if ch in CHANNELS:
        data["pinned"].append("splunk_defaults.splunk_channel")
    unset = []
    if unset_build:
        unset.append("splunk_defaults.splunk_build")
    if unset_channel:
        unset.append("splunk_defaults.splunk_channel")
    if unset:
        data["unset"] = unset
    try:
        config = load_config_mapping(path)
    except Exception:
        config = {}
    if isinstance(config, dict):
        defaults = config.get("splunk_defaults") if isinstance(config.get("splunk_defaults"), dict) else {}
        data["channel"] = str(defaults.get("splunk_channel") or "ga")
        overlays = _version_overlays(config)
        if overlays:
            data["overlays"] = overlays
    _register_download_notes(data, path)
    return data


def _pin_ga_config(
    config_path: Optional[Path],
    spa_home: Optional[Path],
    *,
    version: Optional[str] = None,
    architecture: Optional[str] = None,
    channel: Optional[str] = None,
    missing: str = "",
) -> Dict[str, List[str]]:
    """Pin GA identity in config. Unsets splunk_build and splunk_channel unless pinned."""
    path = Path(config_path) if config_path is not None else None
    if path is None or not path.is_file():
        if missing:
            raise SoftwareError(missing)
        return {"pinned": [], "unset": []}
    authored = _authored_defaults(path)
    unset_build = "splunk_build" in authored
    pin_channel = bool((channel or "").strip())
    unset_channel = (not pin_channel) and "splunk_channel" in authored
    pins: Dict[str, str] = {}
    if version:
        pins["splunk_version"] = version
    if architecture:
        pins["splunk_architecture"] = architecture
    if pin_channel:
        pins["splunk_channel"] = channel.strip()
    if not pins and not unset_build and not unset_channel:
        return {"pinned": [], "unset": []}
    if spa_home is None:
        raise SoftwareError("GA register needs SPA_HOME")
    from spa.config_edit import ConfigEditError, config_mutate

    def mutate(document: Dict[str, Any], warnings: List[str]) -> None:
        defaults = document.get("splunk_defaults")
        if not isinstance(defaults, dict):
            raise ConfigEditError("splunk_defaults must be a mapping")
        defaults.pop("splunk_build", None)
        if not pin_channel:
            defaults.pop("splunk_channel", None)
        defaults.update(pins)

    try:
        edited = config_mutate(
            path, Path(spa_home), mutate, validate=True, command="software register"
        )
    except ConfigEditError as exc:
        raise SoftwareError(str(exc)) from exc
    if not edited.get("ready", True):
        raise SoftwareError("spa software register was not applied")
    result: Dict[str, List[str]] = {
        "pinned": ["splunk_defaults.%s" % key for key in pins],
        "unset": [],
    }
    if unset_build:
        result["unset"].append("splunk_defaults.splunk_build")
    if unset_channel:
        result["unset"].append("splunk_defaults.splunk_channel")
    return result


def _register_archive(
    software_dir: Path,
    archive: str,
    *,
    config_path: Optional[Path],
    spa_home: Optional[Path],
    http: Any = None,
) -> Dict[str, Any]:
    """Pin install identity from ARCHIVE. In-window GA also upserts the catalog."""
    identity = resolve_archive_identity(
        software_dir, archive, http, check_disk=True, action="register"
    )
    version = identity["version"]
    build = identity["build"]
    channel = identity["channel"]
    arch = identity["architecture"]
    catalog_written = False
    if channel == "ga" and in_window(version, highest_version(software_dir)):
        catalog = read_catalog(software_dir)
        rows = list(catalog.get("versions") or [])
        _upsert_catalog_identity(rows, version, build, arch)
        catalog["versions"] = rows
        catalog["updated"] = datetime.now(timezone.utc).astimezone().isoformat(
            timespec="seconds"
        )
        write_catalog(software_dir, catalog)
        catalog_written = True
    if channel == "ga":
        edit = _pin_ga_config(
            config_path,
            spa_home,
            version=version,
            missing="ARCHIVE pin needs a splunk_config.yml environment. %s" % REGISTER_HINT,
        )
        data: Dict[str, Any] = {
            "destination": "catalog" if catalog_written else "config",
            "version": version,
            "build": build,
            "architecture": arch,
            "channel": channel,
            "pinned": edit["pinned"],
        }
        if edit["unset"]:
            data["unset"] = edit["unset"]
        if catalog_written:
            data["catalog"] = True
            data["software_dir"] = str(software_dir)
        if config_path is not None:
            _register_download_notes(data, Path(config_path))
        return data
    if config_path is None or not Path(config_path).is_file():
        raise SoftwareError(
            "ARCHIVE pin needs a splunk_config.yml environment. %s" % REGISTER_HINT
        )
    if spa_home is None:
        raise SoftwareError("ARCHIVE pin needs SPA_HOME")
    from spa.config_edit import ConfigEditError, config_merge

    fragment = (
        "splunk_defaults:\n"
        "  splunk_version: %s\n"
        "  splunk_build: %s\n"
        "  splunk_architecture: %s\n"
        "  splunk_channel: %s\n"
        % (version, build, arch, channel)
    )
    try:
        config_merge(
            Path(config_path),
            Path(spa_home),
            "-",
            stdin_text=fragment,
            validate=True,
        )
    except ConfigEditError as exc:
        raise SoftwareError(str(exc)) from exc
    data = {
        "destination": "catalog" if catalog_written else "config",
        "version": version,
        "build": build,
        "architecture": arch,
        "channel": channel,
        "pinned": [
            "splunk_defaults.splunk_version",
            "splunk_defaults.splunk_build",
            "splunk_defaults.splunk_architecture",
            "splunk_defaults.splunk_channel",
        ],
    }
    if catalog_written:
        data["catalog"] = True
        data["software_dir"] = str(software_dir)
    _register_download_notes(data, Path(config_path))
    return data


def register_software(
    software_dir: Path,
    version: str = "",
    build: str = "",
    *,
    config_path: Optional[Path] = None,
    spa_home: Optional[Path] = None,
    channel: Optional[str] = None,
    architecture: Optional[str] = None,
    source: Optional[str] = None,
    archive: Optional[str] = None,
    http: Any = None,
) -> Dict[str, Any]:
    """In-window GA → catalog upsert. Older GA → pin splunk_version.

    GA register never writes splunk_build and unsets it when present.
    GA unsets splunk_channel unless --channel is set (effective channel is GA).
    GA does not write default architecture or channel unless those flags are set.
    --version latest sets splunk_version and unsets splunk_build in one edit.
    --channel sets splunk_channel, including with --version latest.
    ARCHIVE infers version, build, channel, and architecture. GA pins version;
    beta/daily also pin build, architecture, and channel.
    """
    if archive:
        return _register_archive(
            software_dir,
            archive,
            config_path=config_path,
            spa_home=spa_home,
            http=http,
        )
    if _is_latest_version(version):
        if str(build or "").strip():
            raise SoftwareError(
                "spa software register --version latest does not take --build"
            )
        return _register_latest(config_path, spa_home, channel=channel)
    ch = (channel or "").strip()
    if ch in ("beta", "daily"):
        if config_path is None or not Path(config_path).is_file():
            raise SoftwareError(
                "Channel pin needs a splunk_config.yml environment. %s" % REGISTER_HINT
            )
        if spa_home is None:
            raise SoftwareError("Channel pin needs SPA_HOME")
        from spa.config_edit import ConfigEditError, config_merge

        fragment = "splunk_defaults:\n  splunk_channel: %s\n" % ch
        if version and build:
            _require_version_build(version, build)
            fragment += "  splunk_version: %s\n  splunk_build: %s\n" % (
                version.strip(),
                build.strip(),
            )
        try:
            config_merge(
                Path(config_path),
                Path(spa_home),
                "-",
                stdin_text=fragment,
                validate=True,
            )
        except ConfigEditError as exc:
            raise SoftwareError(str(exc)) from exc
        data: Dict[str, Any] = {
            "destination": "config",
            "channel": ch,
            "pinned": ["splunk_defaults.splunk_channel"],
        }
        if version and build:
            data["version"] = version.strip()
            data["build"] = build.strip()
            data["pinned"] = [
                "splunk_defaults.splunk_channel",
                "splunk_defaults.splunk_version",
                "splunk_defaults.splunk_build",
            ]
        _register_download_notes(data, Path(config_path))
        return data
    _require_version_build(version, build)
    version = version.strip()
    build = build.strip()
    root = Path(software_dir)
    ceiling = highest_version(root)
    if in_window(version, ceiling):
        catalog = read_catalog(root)
        rows = list(catalog.get("versions") or [])
        _upsert_catalog_identity(
            rows,
            version,
            build,
            (architecture or "").strip() or DEFAULT_ARCHITECTURE,
        )
        catalog["versions"] = rows
        catalog["updated"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        write_catalog(root, catalog)
        data = {
            "destination": "catalog",
            "version": version,
            "build": build,
            "software_dir": str(root),
        }
        edit = _pin_ga_config(
            config_path,
            spa_home,
            architecture=(architecture or "").strip() or None,
            channel=(channel or "").strip() or None,
        )
        if edit["pinned"]:
            data["pinned"] = edit["pinned"]
        if edit["unset"]:
            data["unset"] = edit["unset"]
        return data
    edit = _pin_ga_config(
        config_path,
        spa_home,
        version=version,
        architecture=(architecture or "").strip() or None,
        channel=(channel or "").strip() or None,
        missing="Older GA pin needs a splunk_config.yml environment. %s" % REGISTER_HINT,
    )
    data = {
        "destination": "config",
        "version": version,
        "build": build,
        "pinned": edit["pinned"],
    }
    arch = (architecture or "").strip()
    ch = (channel or "").strip()
    if arch:
        data["architecture"] = arch
    if ch:
        data["channel"] = ch
    if edit["unset"]:
        data["unset"] = edit["unset"]
    if config_path is not None:
        _register_download_notes(data, Path(config_path))
    return data


def format_software_register_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    version = data.get("version")
    build = data.get("build")
    pinned = [str(item) for item in (data.get("pinned") or [])]
    unset = set(str(item) for item in (data.get("unset") or []))
    unset_build = "splunk_defaults.splunk_build" in unset
    pin_build = "splunk_defaults.splunk_build" in pinned
    unset_names = []
    if unset_build:
        unset_names.append("splunk_build")
    if "splunk_defaults.splunk_channel" in unset:
        unset_names.append("splunk_channel")
    extra = " (unsets %s)" % " and ".join(unset_names) if unset_names else ""
    pin_parts = []
    if "splunk_defaults.splunk_channel" in pinned:
        pin_parts.append("splunk_channel=%s" % data.get("channel"))
    if "splunk_defaults.splunk_version" in pinned:
        pin_parts.append("splunk_version=%s" % version)
    if pin_build:
        pin_parts.append("splunk_build=%s" % build)
    if "splunk_defaults.splunk_architecture" in pinned:
        pin_parts.append("splunk_architecture=%s" % data.get("architecture"))
    pins = " ".join(pin_parts)
    if pinned and data.get("catalog") and version and version != "latest":
        return (
            "Registered %s build %s in the software catalog and pinned "
            "%s in splunk_config.yml%s.\n"
            % (version, build, pins, extra)
        )
    if data.get("destination") == "config":
        if version == "latest":
            if "splunk_defaults.splunk_channel" in unset:
                lines = [
                    "Set splunk_version=latest in splunk_config.yml (unsets splunk_build and resets splunk_channel to default GA)."
                ]
            else:
                lines = ["Set splunk_version=latest in splunk_config.yml (unsets splunk_build)."]
            channel = data.get("channel")
            if channel:
                lines.append("Effective channel: %s." % channel)
            overlays = data.get("overlays") or []
            if overlays:
                lines.append(
                    "Host or env splunk_version overlays still win: %s."
                    % ", ".join(str(item) for item in overlays)
                )
            return "\n".join(lines) + "\n"
        if pins:
            return "Pinned %s in splunk_config.yml%s.\n" % (pins, extra)
        return "Pinned splunk_version=%s in splunk_config.yml%s.\n" % (version, extra)
    if extra:
        return "Registered %s build %s in the software catalog%s.\n" % (
            version,
            build,
            extra,
        )
    return "Registered %s build %s in the software catalog.\n" % (version, build)


def parse_any_tarball(name: str) -> Optional[Dict[str, str]]:
    match = ANY_TARBALL.fullmatch(name)
    if not match:
        return None
    prefix = match.group(1)
    if prefix in ("splunkbeta", "splunkforwarderbeta"):
        channel = "beta"
        product = "splunk" if prefix == "splunkbeta" else "splunkforwarder"
    else:
        channel = "ga"
        product = prefix
    return {
        "product": product,
        "channel": channel,
        "version": match.group(2),
        "build": match.group(3),
        "architecture": match.group(4),
        "filename": name,
    }


def _daily_series_branch(version: Optional[str]) -> Optional[str]:
    """latest → develop; 10.6 / 10.6.x → sustain/splunk-M.N; exact pins → no branch."""
    text = (version or "").strip()
    if not text or text.lower() == "latest":
        return "develop"
    if text.lower().endswith(".x"):
        text = text[:-2]
    pieces = [part for part in text.split(".") if part]
    if len(pieces) == 2 and all(part.isdigit() for part in pieces):
        return "sustain/splunk-%s.%s" % (pieces[0], pieces[1])
    return None


def _fetch_build_query(
    product: str,
    channel: str,
    architecture: str,
    version: Optional[str] = None,
    build: Optional[str] = None,
) -> str:
    ch = (channel or "ga").strip() or "ga"
    params: Dict[str, str] = {
        "product": product if ch == "daily" else fetcher_product(product, ch),
        "plat_pkg": plat_pkg(architecture),
    }
    wanted = (version or "").strip()
    if ch == "daily":
        branch = _daily_series_branch(wanted)
        if branch:
            params["branch"] = branch
        elif wanted and wanted.lower() != "latest" and not build:
            # Exact daily pins with a sha 404 if version= is AND-ed; sha is enough.
            params["version"] = wanted
        if build:
            params["sha"] = build
        params["unreleased"] = "on"
    else:
        if wanted and wanted.lower() != "latest":
            params["version"] = wanted
        if build:
            params["sha"] = build
    params["deliver_as"] = "url"
    return urlencode(params)


def fetch_build(
    product: str,
    channel: str = "ga",
    architecture: str = DEFAULT_ARCHITECTURE,
    version: Optional[str] = None,
    build: Optional[str] = None,
    http: Any = None,
) -> Dict[str, str]:
    """Lookup-only GET of fetch_build?deliver_as=url. Never persists the artifact URL."""
    base = fetcher_url()
    if not base:
        raise SoftwareError(FETCHER_UNREACHABLE)
    query = _fetch_build_query(product, channel, architecture, version, build)
    url = "%s/fetch_build?%s" % (base, query)
    client = http or _UrllibHttp()
    try:
        result = client.request("GET", url)
    except OSError as exc:
        raise SoftwareError(FETCHER_UNREACHABLE) from exc
    status = int(getattr(result, "status", 0) or 0)
    if status not in (200, 206):
        if status == 404:
            raise SoftwareError(FETCHER_NO_BUILD)
        raise SoftwareError(FETCHER_UNREACHABLE)
    body = getattr(result, "body", b"") or b""
    if isinstance(body, str):
        text = body
    else:
        text = body.decode("utf-8", "replace")
    artifact = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not artifact:
        raise SoftwareError(FETCHER_UNREACHABLE)
    filename = Path(urlparse(artifact).path).name
    parsed = parse_any_tarball(filename)
    if not parsed:
        raise SoftwareError(FETCHER_UNREACHABLE)
    return {
        "version": parsed["version"],
        "build": parsed["build"],
        "filename": filename,
        "artifact_url": artifact,
        "product": product,
        "architecture": parsed["architecture"],
        "channel": channel,
        "source": "fetcher",
    }


def fetcher_reachable(http: Any = None) -> bool:
    base = fetcher_url()
    if not base:
        return False
    client = http or _UrllibHttp()
    url = "%s/fetch_build?deliver_as=url" % base
    try:
        result = client.request("GET", url)
    except OSError:
        return False
    return int(getattr(result, "status", 0) or 0) in (200, 206)


def auth_check(http: Any = None) -> Dict[str, Any]:
    """SPA_FETCHER_URL set / not set; if set, reachable / not. Never the value."""
    configured = fetcher_is_configured()
    status = "set" if configured else "not set"
    data: Dict[str, Any] = {
        FETCHER_URL_ENV: status,
        "fetcher_url": status,
    }
    if configured:
        data["reachable"] = fetcher_reachable(http=http)
    return data


def format_software_auth_check_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    status = data.get(FETCHER_URL_ENV) or data.get("fetcher_url") or "not set"
    lines = ["SPA_FETCHER_URL: %s" % status]
    if status == "set":
        lines.append(
            "fetcher: %s" % ("reachable" if data.get("reachable") else "not reachable")
        )
    return "\n".join(lines) + "\n"


def resolve(
    software_dir: Path,
    product: str,
    version: str = "latest",
    architecture: str = DEFAULT_ARCHITECTURE,
    splunk_build: Optional[str] = None,
    channel: str = "ga",
    source: Optional[str] = None,
    http: Any = None,
) -> Optional[Dict[str, str]]:
    """Resolve identity. Channel beta/daily never reads the catalog.

    Beta/daily ask the fetcher when SPA_FETCHER_URL is set. GA uses catalog ∪ disk.
    GA search lists splunk.com and does not call resolve.
    """
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    ch = (channel or "ga").strip() or "ga"
    src = (source or "").strip()
    wanted = str(version or "latest").strip() or "latest"
    pin = (splunk_build or "").strip()
    if src == "splunk.com" and (wanted == "latest" or not pin):
        raise SoftwareError("--source splunk.com needs --version and --build")
    use_fetcher = fetcher_is_configured() and src != "splunk.com"
    if pin:
        identity = resolve_ga(
            software_dir,
            product=product,
            version=wanted,
            architecture=arch,
            splunk_build=pin,
        )
        if identity is None:
            return None
        identity = dict(identity)
        identity["channel"] = ch
        if ch in ("beta", "daily") and use_fetcher:
            fetched = fetch_build(
                product,
                channel=ch,
                architecture=arch,
                version=identity["version"],
                build=identity["build"],
                http=http,
            )
            identity["filename"] = fetched["filename"]
            identity["artifact_url"] = fetched["artifact_url"]
            identity["source"] = "fetcher"
        else:
            identity["filename"] = package_filename(
                product, identity["version"], identity["build"], arch, channel=ch
            )
            if ch == "ga":
                identity["url"] = ga_download_url(
                    product, identity["version"], identity["build"], arch
                )
        return identity
    if ch in ("beta", "daily"):
        if not use_fetcher:
            raise SoftwareError(FETCHER_UNREACHABLE)
        fetched = fetch_build(
            product,
            channel=ch,
            architecture=arch,
            version=None if wanted == "latest" else wanted,
            http=http,
        )
        return fetched
    identity = resolve_ga(
        software_dir, product=product, version=wanted, architecture=arch
    )
    if identity is None:
        return None
    identity = dict(identity)
    identity["channel"] = "ga"
    identity["filename"] = package_filename(
        product, identity["version"], identity["build"], arch, channel="ga"
    )
    identity["url"] = ga_download_url(
        product, identity["version"], identity["build"], arch
    )
    return identity


def search_software(
    software_dir: Path,
    *,
    version: Optional[str] = None,
    build: Optional[str] = None,
    architecture: Optional[str] = None,
    product: Optional[str] = None,
    channel: Optional[str] = None,
    source: Optional[str] = None,
    downloaded: bool = False,
    http: Any = None,
) -> Dict[str, Any]:
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    products: Sequence[str] = (product,) if product else PRODUCTS
    ch = (channel or "ga").strip() or "ga"
    items: List[Dict[str, str]] = []
    notes: List[str] = []
    if downloaded:
        items = _downloaded_search_items(
            software_dir,
            version=version,
            architecture=arch,
            product=product,
            channel=ch,
        )
        payload: Dict[str, Any] = {"software_dir": str(software_dir), "items": items}
        if len(items) == 1:
            payload.update(items[0])
        return payload
    if ch == "ga":
        public = fetch_public_ga(http)
        notes.extend(str(note) for note in (public.get("notes") or []) if note)
        wanted = None if version is None else str(version).strip()
        if wanted and wanted.lower() == "latest":
            items = _latest_ga_search_items(
                software_dir,
                products=products,
                architecture=arch,
                public=public,
            )
            if not items and not public.get("ok"):
                raise SoftwareError(UNREACHABLE_EMPTY)
        elif public.get("ok"):
            listed = list(public.get("current") or []) + list(public.get("history") or [])
            latest = _highest_identity(
                _listed_enterprise_identities(list(public.get("current") or []), arch)
            )
            items = _listed_ga_search_items(
                software_dir,
                listed,
                products=products,
                architecture=arch,
                version=wanted,
                latest=latest,
            )
        else:
            local = _local_ga_identities(
                software_dir, product=product, architecture=arch
            )
            latest = _highest_identity(local)
            matching = [
                ident
                for ident in local
                if version_matches(wanted, ident["version"], latest)
            ]
            items = _search_rows(
                matching,
                products,
                arch,
                channel="ga",
                default_source="catalog",
                software_dir=software_dir,
            )
            if not items:
                raise SoftwareError(UNREACHABLE_EMPTY)
    else:
        for prod in products:
            identity = resolve(
                software_dir,
                product=prod,
                version=str(version or "latest").strip() or "latest",
                architecture=arch,
                splunk_build=build,
                channel=ch,
                source=source,
                http=http,
            )
            if identity is None:
                raise SoftwareError(
                    "No identity for %s version %s architecture %s. %s"
                    % (prod, version or "latest", arch, missing_identity_hint())
                )
            filename = identity.get("filename") or package_filename(
                prod, identity["version"], identity["build"], arch, channel=ch
            )
            row: Dict[str, str] = {
                "product": prod,
                "version": identity["version"],
                "build": identity["build"],
                "architecture": identity.get("architecture") or arch,
                "filename": filename,
                "source": identity.get("source") or "catalog",
                "channel": ch,
                "status": _tarball_status(software_dir, filename, ch),
            }
            items.append(row)
    payload: Dict[str, Any] = {"software_dir": str(software_dir), "items": items}
    if notes:
        payload["notes"] = notes
    if len(items) == 1:
        payload.update(items[0])
    return payload


def format_software_search_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    lines: List[str] = []
    for row in data.get("items") or []:
        if not isinstance(row, dict):
            continue
        filename = row.get("filename") or ""
        parts = [filename, str(row.get("version") or "")]
        source = str(row.get("source") or "")
        if source:
            parts.append(source)
        status = str(row.get("status") or "")
        if status:
            parts.append(status)
        lines.append("  ".join(part for part in parts if part))
    return ("\n".join(lines) + "\n") if lines else "No matching software.\n"


def _versions_from_config(config: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    defaults = config.get("splunk_defaults") if isinstance(config.get("splunk_defaults"), dict) else {}
    version = str(defaults.get("splunk_version") or "").strip()
    if version and version != "latest" and DOTTED_VERSION.fullmatch(version):
        found.append(version)
    for env in config.get("splunk_environments") or []:
        if not isinstance(env, dict):
            continue
        version = str(env.get("splunk_version") or "").strip()
        if version and version != "latest" and DOTTED_VERSION.fullmatch(version):
            found.append(version)
    for host in config.get("splunk_hosts") or []:
        if not isinstance(host, dict):
            continue
        version = str(host.get("splunk_version") or "").strip()
        if version and version != "latest" and DOTTED_VERSION.fullmatch(version):
            found.append(version)
    return found


def collect_referenced_versions() -> Dict[str, Any]:
    from spa.preflight import load_config_mapping
    from spa.registry import list_environments

    referenced: List[str] = []
    warnings: List[str] = []
    skip_prune = False
    for row in list_environments():
        name = str(row.get("name") or "")
        path = Path(row.get("path") or "")
        config_file = path / "config" / "splunk_config.yml"
        try:
            if not config_file.is_file():
                raise OSError("missing config")
            cfg = load_config_mapping(config_file)
        except Exception:
            skip_prune = True
            warnings.append(
                "skipping prune: could not read environment %s" % (name or path)
            )
            return {"versions": referenced, "warnings": warnings, "skip_prune": True}
        referenced.extend(_versions_from_config(cfg if isinstance(cfg, dict) else {}))
    return {
        "versions": referenced,
        "warnings": warnings,
        "skip_prune": skip_prune,
    }


def _tarball_on_disk(software_dir: Path, version: str) -> bool:
    for tarball in list_ga_tarballs(software_dir):
        if tarball["version"] == version:
            return True
    return False


def prune_catalog(
    software_dir: Path, catalog: Dict[str, Any]
) -> Dict[str, Any]:
    rows = list(catalog.get("versions") or [])
    highest = highest_version(software_dir)
    refs = collect_referenced_versions()
    if refs.get("skip_prune"):
        return {
            "versions": rows,
            "kept_referenced": [],
            "pruned": [],
            "warnings": list(refs.get("warnings") or []),
        }
    referenced = set(refs.get("versions") or [])
    kept: List[Dict[str, str]] = []
    kept_referenced: List[str] = []
    pruned: List[str] = []
    for row in rows:
        version = str(row.get("version") or "")
        keep = in_window(version, highest) or version in referenced or _tarball_on_disk(
            software_dir, version
        )
        if keep:
            kept.append(row)
            if version in referenced and not in_window(version, highest):
                kept_referenced.append(version)
        else:
            pruned.append(version)
    return {
        "versions": kept,
        "kept_referenced": kept_referenced,
        "pruned": pruned,
        "warnings": [],
    }


def refresh_catalog(software_dir: Path, http: Any = None) -> Dict[str, Any]:
    fetched = fetch_public_ga(http)
    current = _listed_catalog_identities(fetched.get("current") or [])
    if not fetched.get("ok") or not current:
        raise SoftwareError(UNREACHABLE_EMPTY)
    latest = max(current, key=lambda row: _version_sort_key(row["version"]))
    catalog = read_catalog(software_dir)
    existing = [
        _catalog_identity(row["version"], row.get("build") or "", row.get("architecture"))
        for row in (catalog.get("versions") or [])
        if isinstance(row, dict) and row.get("version")
    ]
    notes: List[str] = []
    if HISTORY_UNAVAILABLE_NOTE in (fetched.get("notes") or []):
        by_key = {
            (row["version"], _row_architecture(row)): dict(row) for row in existing
        }
        by_key[(latest["version"], latest["architecture"])] = dict(latest)
        catalog["versions"] = list(by_key.values())
        notes.append(HISTORY_MERGE_NOTE)
    else:
        public = _listed_catalog_identities(
            list(fetched.get("current") or []) + list(fetched.get("history") or [])
        )
        window = [
            ident
            for ident in public
            if in_window(ident["version"], latest["version"])
        ]
        window_keys = {(row["version"], row["architecture"]) for row in window}
        window_versions = {row["version"] for row in window}
        extra_arch = [
            row
            for row in existing
            if (row["version"], _row_architecture(row)) not in window_keys
            and row["version"] in window_versions
        ]
        kept_outside = [
            row
            for row in existing
            if row["version"] not in window_versions
            and not in_window(row["version"], latest["version"])
        ]
        catalog["versions"] = window + extra_arch + kept_outside
    write_catalog(software_dir, catalog)
    pruned = prune_catalog(software_dir, catalog)
    catalog["versions"] = pruned["versions"]
    write_catalog(software_dir, catalog)
    payload: Dict[str, Any] = {
        "version": latest["version"],
        "build": latest["build"],
        "count": len(pruned.get("versions") or []),
        "kept_referenced": pruned.get("kept_referenced") or [],
        "pruned": pruned.get("pruned") or [],
        "warnings": pruned.get("warnings") or [],
        "software_dir": str(software_dir),
    }
    if notes:
        payload["notes"] = notes
    return payload


def format_software_refresh_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    count = data.get("count")
    latest = "Refreshed catalog to %s build %s" % (data.get("version"), data.get("build"))
    if count:
        latest += " (%s GA versions)" % count
    lines = [latest + "."]
    for version in data.get("kept_referenced") or []:
        lines.append("Kept %s because an environment still references it." % version)
    for warning in data.get("warnings") or []:
        lines.append(str(warning))
    return "\n".join(lines) + "\n"


def write_run_extra_vars(
    env_dir: Path,
    basenames: Dict[str, Optional[str]],
    ga_identities: Optional[Dict[str, Dict[str, str]]] = None,
    prerelease_urls: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    if yaml is None:
        raise SoftwareError("PyYAML is required to write run extra-vars")
    root = Path(env_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / RUN_EXTRA_VARS_NAME
    mapping = {
        key: value
        for key, value in basenames.items()
        if value
    }
    payload: Dict[str, Any] = {"spa_software_prerelease_basenames": mapping}
    if ga_identities is not None:
        cleaned: Dict[str, Dict[str, Dict[str, str]]] = {}
        for product, by_arch in ga_identities.items():
            if not isinstance(by_arch, dict):
                continue
            arch_map: Dict[str, Dict[str, str]] = {}
            for architecture, ident in by_arch.items():
                if not isinstance(ident, dict):
                    continue
                version = str(ident.get("version") or "").strip()
                build = str(ident.get("build") or "").strip()
                if version and build:
                    arch_map[str(architecture)] = {"version": version, "build": build}
            if arch_map:
                cleaned[str(product)] = arch_map
        payload["spa_software_ga_identities"] = cleaned
    if prerelease_urls:
        payload["spa_software_prerelease_urls"] = {
            key: value for key, value in prerelease_urls.items() if value
        }
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return {"path": str(path)}


def cleanup_run_extra_vars(path: Any) -> None:
    if not path:
        return
    target = Path(path)
    try:
        if target.is_file():
            target.unlink()
    except OSError:
        return


def prerelease_guest_urls_for_config(
    software_dir: Path,
    config: Dict[str, Any],
    provider: Optional[str] = None,
    http: Any = None,
    hosts: Optional[Sequence[str]] = None,
) -> Dict[str, Dict[str, str]]:
    """One fetch_build per product at deploy or upgrade run time for CCM host-download beta/daily.

    Never called at validate. Never persists the URL outside the run extra-vars file.
    """
    from spa.preflight import product_host_download, required_installer_specs

    if provider != "ccm":
        return {}
    found: Dict[str, Dict[str, str]] = {}
    for spec in required_installer_specs(config, hosts=hosts):
        product = spec["arch_type"]
        channel = spec.get("channel") or "ga"
        if product == "windowsforwarder" or channel not in ("beta", "daily"):
            continue
        if not product_host_download(config, product):
            continue
        version = spec["version"]
        fetched = fetch_build(
            product,
            channel=channel,
            architecture=spec["architecture"],
            version=None if version == "latest" else version,
            build=spec.get("build") or None,
            http=http,
        )
        found[product] = {
            "url": fetched["artifact_url"],
            "filename": fetched["filename"],
        }
    return found


def prerelease_basenames_for_config(
    software_dir: Path, config: Dict[str, Any]
) -> Dict[str, str]:
    from spa.preflight import required_installer_specs

    found: Dict[str, str] = {}
    folder = Path(software_dir) / PRERELEASE_DIRNAME
    for spec in required_installer_specs(config):
        product = spec["arch_type"]
        channel = spec.get("channel") or "ga"
        if product == "windowsforwarder" or channel not in ("beta", "daily"):
            continue
        arch = spec["architecture"]
        version = spec["version"]
        build = spec.get("build") or ""
        if build and version != "latest":
            name = package_filename(product, version, build, arch, channel=channel)
        else:
            name = newest_prerelease_filename(
                folder, product, channel, arch, version=version
            ) or ""
            if not name:
                continue
        if (folder / name).is_file():
            found[product] = name
    return found


def unpinned_prerelease_products(
    config: Dict[str, Any],
    provider: Optional[str] = None,
    hosts: Optional[Sequence[str]] = None,
) -> Tuple[Tuple[str, str], ...]:
    """CCM host-download beta/daily products whose version is latest or that lack splunk_build.

    Never calls the fetcher.
    """
    from spa.preflight import product_host_download, required_installer_specs

    if provider != "ccm":
        return ()
    found: List[Tuple[str, str]] = []
    seen = set()
    for spec in required_installer_specs(config, hosts=hosts):
        product = spec["arch_type"]
        channel = spec.get("channel") or "ga"
        if product == "windowsforwarder" or channel not in ("beta", "daily"):
            continue
        if not product_host_download(config, product):
            continue
        if product in seen:
            continue
        version = spec.get("version") or "latest"
        if version == "latest" or not spec.get("build"):
            seen.add(product)
            found.append((product, channel))
    return tuple(found)


def unpinned_prerelease_note(products: Sequence[Tuple[str, str]]) -> str:
    """One operator note naming products and channels only. Never includes a URL."""
    labels = ["%s %s" % (product, channel) for product, channel in products]
    if not labels:
        return ""
    if len(labels) == 1:
        named = labels[0]
        verb = "is"
    else:
        named = " and ".join(labels)
        verb = "are"
    return (
        "%s %s not pinned; set splunk_version and splunk_build with spa config "
        "before the next upgrade run so every host gets the same build."
        % (named, verb)
    )


def _config_channel(config: Dict[str, Any]) -> str:
    defaults = config.get("splunk_defaults") if isinstance(config.get("splunk_defaults"), dict) else {}
    channel = str(defaults.get("splunk_channel") or "ga").strip() or "ga"
    return channel
