"""Splunk installer catalog and Software directory listing.

The catalog file is $SPA_SOFTWARE_DIR/splunk-software.yml (spa-owned, no secrets).
GA rows store version and build only. Filename is computed from version, build,
architecture, and product.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urljoin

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
DOTTED_VERSION = re.compile(r"^\d+(\.\d+)*$")
BUILD_PATTERN = re.compile(r"^[0-9a-f]{12}$")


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
    http: Any = None,
) -> Dict[str, Any]:
    """Resolve GA identity and GET each product tarball into Software (top level)."""
    arch = (architecture or DEFAULT_ARCHITECTURE).strip() or DEFAULT_ARCHITECTURE
    products: Sequence[str] = (product,) if product else PRODUCTS
    wanted_version = str(version or "latest").strip() or "latest"
    wanted_build = str(build or "").strip()
    root = Path(software_dir)
    items: List[Dict[str, str]] = []
    for prod in products:
        if wanted_build and DOTTED_VERSION.fullmatch(wanted_version):
            identity: Optional[Dict[str, str]] = {
                "version": wanted_version,
                "build": wanted_build,
                "product": prod,
                "architecture": arch,
                "source": "pin",
            }
        else:
            identity = resolve_ga(
                root, product=prod, version=wanted_version, architecture=arch
            )
        if identity is None:
            raise SoftwareError(
                "No GA identity for %s version %s architecture %s. %s"
                % (prod, wanted_version, arch, REGISTER_HINT)
            )
        filename = package_filename(
            prod, identity["version"], identity["build"], identity["architecture"]
        )
        dest = root / filename
        url = ga_download_url(
            prod, identity["version"], identity["build"], identity["architecture"]
        )
        download(url, dest, http=http)
        items.append(
            {
                "product": prod,
                "version": identity["version"],
                "build": identity["build"],
                "architecture": identity["architecture"],
                "filename": filename,
                "path": str(dest),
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
    version: str,
    build: str,
    *,
    config_path: Optional[Path] = None,
    spa_home: Optional[Path] = None,
) -> Dict[str, Any]:
    """In-window GA → catalog upsert. Older GA → pin splunk_version+splunk_build."""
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
        return "Pinned splunk_version=%s splunk_build=%s in splunk_config.yml.\n" % (
            version,
            build,
        )
    return "Registered %s build %s in the software catalog.\n" % (version, build)
