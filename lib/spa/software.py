"""Splunk installer catalog and Software directory listing.

The catalog file is $SPA_SOFTWARE_DIR/splunk-software.yml (spa-owned, no secrets).
GA rows store version and build only. Filename is computed from version, build,
architecture, and product.
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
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
TERMS_URL = "https://www.splunk.com/en_us/legal/splunk-general-terms.html"
REGISTER_YES_HELP = (
    "Confirm this mutation and accept the Splunk General Terms (%s) "
    "for the software being downloaded" % TERMS_URL
)
REGISTER_HINT = "spa software register --version V --build B --yes"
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
CHANNELS = ("ga", "beta", "daily")
SOURCES = ("fetcher", "splunk.com")
FETCHER_ONLY_COMMANDS = frozenset({"software refresh"})
FETCHER_ONLY_FLAGS = frozenset({"--channel", "--source"})
NONGA_UPLOAD_WARNING = "beta/daily always upload"
RUN_EXTRA_VARS_NAME = ".spa-software-extra.yml"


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


def fetcher_live_schema(commands: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """COMMAND_SCHEMA rows advertised in live schema/help/completion."""
    rows = [dict(row) for row in commands]
    if fetcher_is_configured():
        return rows
    out: List[Dict[str, Any]] = []
    for row in rows:
        name = str(row.get("name") or "")
        if name in FETCHER_ONLY_COMMANDS:
            continue
        entry = dict(row)
        if name.startswith("software ") and "flags" in row:
            flags = [
                dict(flag)
                for flag in (row.get("flags") or [])
                if flag.get("long") not in FETCHER_ONLY_FLAGS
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


def write_catalog(software_dir: Path, catalog: Dict[str, Any]) -> None:
    """Write splunk-software.yml with version+build rows only (no filename, no URL)."""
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
        rows.append({"version": version, "build": build})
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
        request = urllib.request.Request(url, method=method, headers=headers or {})
        opener = urllib.request.build_opener(_NoRedirect)
        timeout = 30 if method == "HEAD" else 3600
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
    headers: Optional[Dict[str, str]] = None
    for _ in range(10):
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
            headers = {"Range": "bytes=0-0"}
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
            try:
                result = client.request("GET", current, dest=str(tmp))
            except TypeError:
                result = client.request("GET", current)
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


def download_software(
    software_dir: Path,
    *,
    version: Optional[str] = None,
    build: Optional[str] = None,
    architecture: Optional[str] = None,
    product: Optional[str] = None,
    channel: Optional[str] = None,
    source: Optional[str] = None,
    http: Any = None,
) -> Dict[str, Any]:
    """Resolve identity and GET each product tarball into Software (GA top level, non-GA prerelease/)."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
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
                % (prod, wanted_version, arch, REGISTER_HINT)
            )
        filename = identity.get("filename") or package_filename(
            prod,
            identity["version"],
            identity["build"],
            identity.get("architecture") or arch,
            channel=ch,
        )
        if ch in ("beta", "daily"):
            dest = root / PRERELEASE_DIRNAME / filename
            url = identity.get("artifact_url") or ""
            if not url:
                raise SoftwareError(FETCHER_UNREACHABLE)
        else:
            dest = root / filename
            url = identity.get("url") or ga_download_url(
                prod, identity["version"], identity["build"], identity.get("architecture") or arch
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


def validate_ga_head(
    product: str,
    version: str,
    build: str,
    architecture: str,
    http: Any = None,
) -> Optional[str]:
    """None when the CDN object is available. Error text otherwise. Never writes a file."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    if arch == "arm64":
        return (
            "%s %s architecture arm64 is not available to download from the public CDN. "
            "Use upload with a controller-downloaded arm64 tarball "
            "(set splunk_download.%s false)."
            % (product, version, product)
        )
    url = ga_download_url(product, version, build, arch)
    try:
        result = head(url, http=http)
    except SoftwareError as exc:
        return str(exc)
    if result.status in (200, 206):
        return None
    if result.status in (403, 404) or result.status >= 400:
        return (
            "%s %s architecture %s is not available to download"
            % (product, version, arch)
        )
    return None


def _require_version_build(version: str, build: str) -> None:
    if not DOTTED_VERSION.fullmatch(str(version or "").strip()):
        raise SoftwareError("spa software register needs a dotted --version (not latest)")
    if not BUILD_PATTERN.fullmatch(str(build or "").strip()):
        raise SoftwareError("spa software register --build must be twelve lowercase hex characters")


def register_software(
    software_dir: Path,
    version: str = "",
    build: str = "",
    *,
    config_path: Optional[Path] = None,
    spa_home: Optional[Path] = None,
    channel: Optional[str] = None,
    source: Optional[str] = None,
) -> Dict[str, Any]:
    """In-window GA → catalog upsert. Older GA → pin splunk_version+splunk_build.

    --channel beta|daily sets splunk_channel; with --version/--build it also pins.
    """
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
        return data
    _require_version_build(version, build)
    version = version.strip()
    build = build.strip()
    root = Path(software_dir)
    ceiling = highest_version(root)
    if in_window(version, ceiling):
        catalog = read_catalog(root)
        rows = list(catalog.get("versions") or [])
        replaced = False
        for row in rows:
            if row["version"] == version:
                row["build"] = build
                replaced = True
                break
        if not replaced:
            rows.append({"version": version, "build": build})
        catalog["versions"] = rows
        catalog["updated"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        write_catalog(root, catalog)
        return {
            "destination": "catalog",
            "version": version,
            "build": build,
            "software_dir": str(root),
        }
    if config_path is None or not Path(config_path).is_file():
        raise SoftwareError(
            "Older GA pin needs a splunk_config.yml environment. %s" % REGISTER_HINT
        )
    if spa_home is None:
        raise SoftwareError("Older GA pin needs SPA_HOME")
    from spa.config_edit import ConfigEditError, config_merge

    fragment = "splunk_defaults:\n  splunk_version: %s\n  splunk_build: %s\n" % (
        version,
        build,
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
    return {
        "destination": "config",
        "version": version,
        "build": build,
        "pinned": ["splunk_defaults.splunk_version", "splunk_defaults.splunk_build"],
    }


def format_software_register_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    version = data.get("version")
    build = data.get("build")
    if data.get("destination") == "config":
        channel = data.get("channel")
        if channel and not version:
            return "Pinned splunk_channel=%s in splunk_config.yml.\n" % channel
        if channel:
            return (
                "Pinned splunk_channel=%s splunk_version=%s splunk_build=%s in splunk_config.yml.\n"
                % (channel, version, build)
            )
        return "Pinned splunk_version=%s splunk_build=%s in splunk_config.yml.\n" % (
            version,
            build,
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


def _fetch_build_query(
    product: str,
    channel: str,
    architecture: str,
    version: Optional[str] = None,
    build: Optional[str] = None,
) -> str:
    params: Dict[str, str] = {
        "product": fetcher_product(product, channel),
        "plat_pkg": plat_pkg(architecture),
    }
    if version and version != "latest":
        params["version"] = version
    if build:
        params["sha"] = build
    if channel == "daily":
        params["branch"] = "develop"
        params["unreleased"] = "on"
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
    """Resolve identity. Channel beta/daily never reads the catalog."""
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
    if identity is None and use_fetcher and wanted == "latest":
        fetched = fetch_build(product, channel="ga", architecture=arch, http=http)
        return {
            "version": fetched["version"],
            "build": fetched["build"],
            "product": product,
            "architecture": arch,
            "filename": package_filename(
                product, fetched["version"], fetched["build"], arch, channel="ga"
            ),
            "url": ga_download_url(
                product, fetched["version"], fetched["build"], arch
            ),
            "source": "fetcher",
            "channel": "ga",
        }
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
    http: Any = None,
) -> Dict[str, Any]:
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    products: Sequence[str] = (product,) if product else PRODUCTS
    ch = (channel or "ga").strip() or "ga"
    items: List[Dict[str, str]] = []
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
                % (prod, version or "latest", arch, REGISTER_HINT)
            )
        row: Dict[str, str] = {
            "product": prod,
            "version": identity["version"],
            "build": identity["build"],
            "architecture": identity.get("architecture") or arch,
            "filename": identity.get("filename")
            or package_filename(
                prod, identity["version"], identity["build"], arch, channel=ch
            ),
            "source": identity.get("source") or "catalog",
            "channel": ch,
        }
        if ch == "ga":
            row["url"] = identity.get("url") or ga_download_url(
                prod, identity["version"], identity["build"], arch
            )
        items.append(row)
    payload: Dict[str, Any] = {"software_dir": str(software_dir), "items": items}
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
        url = row.get("url") or ""
        if url and str(url).startswith("http"):
            lines.append("%s  %s  %s" % (filename, row.get("version"), url))
        else:
            lines.append(
                "%s  %s  %s" % (filename, row.get("version"), row.get("source") or "")
            )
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
    if not fetcher_is_configured():
        raise SoftwareError(FETCHER_UNREACHABLE)
    fetched = fetch_build("splunk", channel="ga", http=http)
    catalog = read_catalog(software_dir)
    rows = list(catalog.get("versions") or [])
    replaced = False
    for row in rows:
        if row["version"] == fetched["version"]:
            row["build"] = fetched["build"]
            replaced = True
            break
    if not replaced:
        rows.append({"version": fetched["version"], "build": fetched["build"]})
    catalog["versions"] = rows
    write_catalog(software_dir, catalog)
    pruned = prune_catalog(software_dir, catalog)
    catalog["versions"] = pruned["versions"]
    write_catalog(software_dir, catalog)
    return {
        "version": fetched["version"],
        "build": fetched["build"],
        "kept_referenced": pruned.get("kept_referenced") or [],
        "pruned": pruned.get("pruned") or [],
        "warnings": pruned.get("warnings") or [],
        "software_dir": str(software_dir),
    }


def format_software_refresh_text(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data) + "\n"
    lines = [
        "Refreshed catalog to %s build %s." % (data.get("version"), data.get("build"))
    ]
    for version in data.get("kept_referenced") or []:
        lines.append("Kept %s because an environment still references it." % version)
    for warning in data.get("warnings") or []:
        lines.append(str(warning))
    return "\n".join(lines) + "\n"


def write_run_extra_vars(env_dir: Path, basenames: Dict[str, Optional[str]]) -> Dict[str, str]:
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
    payload = {"spa_software_prerelease_basenames": mapping}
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
            name = ""
            if folder.is_dir():
                for entry in sorted(folder.iterdir()):
                    if not entry.is_file():
                        continue
                    parsed = parse_any_tarball(entry.name)
                    if not parsed or parsed["product"] != product:
                        continue
                    if channel == "beta" and parsed["channel"] != "beta":
                        continue
                    if channel == "daily" and parsed["channel"] == "beta":
                        continue
                    name = entry.name
                    break
            if not name:
                continue
        if (folder / name).is_file():
            found[product] = name
    return found


def _config_channel(config: Dict[str, Any]) -> str:
    defaults = config.get("splunk_defaults") if isinstance(config.get("splunk_defaults"), dict) else {}
    channel = str(defaults.get("splunk_channel") or "ga").strip() or "ga"
    return channel
