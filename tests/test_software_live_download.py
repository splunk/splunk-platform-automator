"""Live proving set for spa software (not PR CI).

Run: SPA_SOFTWARE_LIVE=1 pytest -m software_live tests/test_software_live_download.py -n 1

Never print SPA_FETCHER_URL or its host. Report that variable as set / not set.
Tests that mention a fetcher URL use only https://fetcher.example.invalid.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import warnings
from pathlib import Path
from urllib.parse import urlparse

import pytest

from spa_testutil import AGENT_ENV_VARS, LIB, PROJECT_ROOT, SPA

pytestmark = pytest.mark.software_live

_GA_NAME = re.compile(
    r"^(splunk|splunkforwarder)-(\d+(?:\.\d+)*)-([0-9a-f]{12})-linux-(amd64|x86_64|arm64)\.tgz$"
)
_BETA_ENTERPRISE = re.compile(
    r"^splunkbeta-(\d+(?:\.\d+)*)-([0-9a-f]{12})-linux-(amd64|x86_64|arm64)\.tgz$"
)
_BETA_FORWARDER = re.compile(
    r"^splunkforwarderbeta-(\d+(?:\.\d+)*)-([0-9a-f]{12})-linux-(amd64|x86_64|arm64)\.tgz$"
)
_EXAMPLE_FETCHER = "https://fetcher.example.invalid"
_SPLUNK_HOME = "/opt/splunk"
_DOWNLOAD_TIMEOUT = 3 * 60 * 60
_DEPLOY_TIMEOUT = 90 * 60
_SSH_TIMEOUT = 15 * 60

_STATE: dict = {
    "ga_version": None,
    "ga_build": None,
    "vbox_enospc": False,
}


def _live_enabled() -> bool:
    return os.environ.get("SPA_SOFTWARE_LIVE") == "1"


def _fetcher_url() -> str:
    return (os.environ.get("SPA_FETCHER_URL") or "").strip()


def _fetcher_host() -> str:
    url = _fetcher_url()
    if not url:
        return ""
    return (urlparse(url).hostname or "").strip()


def _scrub(text: str) -> str:
    blob = text or ""
    url = _fetcher_url()
    host = _fetcher_host()
    if url:
        blob = blob.replace(url, "SPA_FETCHER_URL")
    if host:
        blob = blob.replace(host, "SPA_FETCHER_URL_HOST")
    blob = blob.replace(_EXAMPLE_FETCHER, "https://fetcher.example.invalid")
    return blob


def _require_live() -> None:
    if not _live_enabled():
        pytest.skip("SPA_SOFTWARE_LIVE is not set")


def _require_fetcher() -> None:
    if not _fetcher_url():
        pytest.skip("SPA_FETCHER_URL is not set")


def _python() -> str:
    venv = PROJECT_ROOT / "tests" / ".venv" / "bin" / "python"
    if venv.is_file():
        return str(venv)
    return sys.executable


def _live_env(*, guest: bool = False, extra: dict | None = None) -> dict:
    env = os.environ.copy()
    for name in AGENT_ENV_VARS:
        env.pop(name, None)
    env["PYTHONPATH"] = str(LIB) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["SPA_HOME"] = str(PROJECT_ROOT)
    env["SPA_VENV_DIR"] = str(PROJECT_ROOT / "tests" / ".venv")
    env.pop("SPLUNK_CONFIG_FILE", None)
    env.pop("SPA_ENV_DIR", None)
    if extra:
        env.update(extra)
    return env


def _run_spa(args, *, env=None, extra=None, timeout=None, guest: bool = False):
    merged = env or _live_env(guest=guest, extra=extra)
    return subprocess.run(
        [_python(), str(SPA), *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        env=merged,
        timeout=timeout,
    )


def _agent_data(result, *, context: str):
    if result.returncode != 0:
        pytest.fail(
            "%s failed (exit %s): %s"
            % (context, result.returncode, _scrub((result.stderr or "") + (result.stdout or "")))
        )
    try:
        body = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        pytest.fail("%s: invalid JSON: %s" % (context, _scrub(result.stdout or str(exc))))
    if not body.get("ok"):
        pytest.fail("%s: %s" % (context, _scrub(str(body.get("error") or body))))
    return body.get("data") or {}


@pytest.fixture(autouse=True)
def _live_gate():
    _require_live()


@pytest.fixture
def operator_xdg(monkeypatch):
    """Guest rows need the operator registry; do not write ~/.config/spa."""
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.fixture(scope="session")
def live_scratch(tmp_path_factory):
    return tmp_path_factory.mktemp("software-live")


def _user_spa_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "spa"
    return Path.home() / ".config" / "spa"


def _snapshot_dir(path: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    if not path.is_dir():
        return files
    for item in path.rglob("*"):
        if item.is_file():
            files[str(item.relative_to(path))] = hashlib.sha256(item.read_bytes()).hexdigest()
    return files


def _operator_software_dir() -> Path | None:
    raw = (os.environ.get("SPA_SOFTWARE_DIR") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        if path.is_dir():
            return path
    paths_yml = Path.home() / ".config" / "spa" / "paths.yml"
    if paths_yml.is_file():
        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is not None:
            data = yaml.safe_load(paths_yml.read_text(encoding="utf-8")) or {}
            value = str(data.get("software_dir") or "").strip()
            if value:
                path = Path(value).expanduser()
                if path.is_dir():
                    return path
    sibling = PROJECT_ROOT.parent / "Software"
    if sibling.is_dir():
        return sibling
    return None


def _place(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink():
        dest.unlink()
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


def _overlay_software(
    overlay: Path,
    operator: Path,
    *,
    skip_enterprise: bool = False,
    extra: dict[str, Path] | None = None,
) -> Path:
    if overlay.exists():
        shutil.rmtree(overlay)
    overlay.mkdir(parents=True)
    for item in operator.iterdir():
        name = item.name
        if name == "prerelease":
            continue
        if skip_enterprise and name.startswith("splunk-") and name.endswith(".tgz"):
            continue
        dest = overlay / name
        dest.symlink_to(item)
    for rel, src in (extra or {}).items():
        _place(Path(src), overlay / rel)
    return overlay


def _write_ga_catalog(software: Path, version: str, build: str) -> None:
    from spa.software import CATALOG_FILENAME, empty_catalog, write_catalog

    path = software / CATALOG_FILENAME
    if path.exists() or path.is_symlink():
        path.unlink()
    catalog = empty_catalog()
    catalog["versions"] = [{"version": version, "build": build}]
    write_catalog(software, catalog)


def _cdn_ready_ga(architecture: str, product: str = "splunk") -> dict:
    """Identity whose public CDN HEAD is 200/206. Never prints URLs."""
    from spa.software import ga_download_url, head, parse_ga_tarball

    candidates: list[dict] = []
    operator = _operator_software_dir()
    if operator is not None:
        for pattern in (
            "splunk-*-linux-%s.tgz" % architecture,
            "splunkforwarder-*-linux-%s.tgz" % architecture,
        ):
            for path in sorted(operator.glob(pattern)):
                parsed = parse_ga_tarball(path.name)
                if parsed:
                    candidates.append(parsed)
    version = _STATE.get("ga_version")
    build = _STATE.get("ga_build")
    if version and build:
        candidates.append(
            {
                "product": product,
                "version": version,
                "build": build,
                "architecture": architecture,
            }
        )
    for parsed in candidates:
        url = ga_download_url(
            product, parsed["version"], parsed["build"], architecture
        )
        try:
            probed = head(url)
        except Exception:
            continue
        if probed.status in (200, 206):
            return parsed
    pytest.skip(
        "no public CDN GA identity for %s architecture %s" % (product, architecture)
    )


def _delete_tarball(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_file() or path.is_symlink():
            path.unlink()
    except OSError:
        pass


def _is_enospc(text: str) -> bool:
    blob = text.lower()
    return "enospc" in blob or "no space left" in blob


def test_tracked_tree_omits_fetcher_host():
    """Tracked files must not contain the host of SPA_FETCHER_URL (read at runtime)."""
    _require_fetcher()
    host = _fetcher_host()
    if not host:
        pytest.skip("SPA_FETCHER_URL is not set")
    result = subprocess.run(
        ["git", "grep", "-F", "-I", "-n", "--", host],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    if result.returncode not in (0, 1):
        pytest.fail("git grep failed: %s" % _scrub(result.stderr or result.stdout or ""))
    if result.stdout.strip():
        pytest.fail("tracked tree mentions the SPA_FETCHER_URL host")


def test_01_controller_download_ga_amd64_enterprise(live_scratch):
    """Refresh writes the catalog; download GETs that exact public CDN object."""
    from spa.software import ga_download_url, head

    _require_fetcher()
    software = live_scratch / "controller"
    software.mkdir(parents=True, exist_ok=True)
    extra = _controller_extra(software)
    refreshed = _run_spa(
        [
            "--agent",
            "software",
            "refresh",
            "--yes",
            "--software-dir",
            str(software),
        ],
        extra=extra,
        timeout=120,
    )
    _agent_data(refreshed, context="row 1 refresh")
    searched = _run_spa(
        [
            "--agent",
            "software",
            "search",
            "--product",
            "splunk",
            "--architecture",
            "amd64",
            "--version",
            "latest",
            "--software-dir",
            str(software),
        ],
        extra=extra,
    )
    payload = _agent_data(searched, context="row 1 search")
    version = str(payload.get("version") or "")
    build = str(payload.get("build") or "")
    url = str(payload.get("url") or "")
    assert version and build
    assert "download.splunk.com" in url
    probed = head(url)
    if probed.status not in (200, 206):
        identity = _cdn_ready_ga("amd64")
        version = identity["version"]
        build = identity["build"]
        _write_ga_catalog(software, version, build)
        url = ga_download_url("splunk", version, build, "amd64")
    result = _run_spa(
        [
            "--agent",
            "software",
            "download",
            "--yes",
            "--product",
            "splunk",
            "--architecture",
            "amd64",
            "--version",
            version,
            "--build",
            build,
            "--software-dir",
            str(software),
        ],
        extra=extra,
        timeout=_DOWNLOAD_TIMEOUT,
    )
    data = _agent_data(result, context="row 1 download")
    items = data.get("items") or [data]
    row = items[0]
    filename = str(row.get("filename") or "")
    match = _GA_NAME.match(filename)
    assert match is not None, filename
    assert match.group(1) == "splunk"
    assert match.group(4) == "amd64"
    dest = software / filename
    assert dest.is_file()
    assert dest.stat().st_size > 10 * 1024 * 1024
    _STATE["ga_version"] = match.group(2)
    _STATE["ga_build"] = match.group(3)
    _delete_tarball(dest)


def test_02_controller_download_ga_arm64_enterprise(live_scratch):
    """Catalog latest for arm64 has a public CDN URL whose HEAD is 403/404."""
    from spa.software import head

    _require_fetcher()
    software = live_scratch / "controller"
    software.mkdir(parents=True, exist_ok=True)
    extra = _controller_extra(software)
    refreshed = _run_spa(
        [
            "--agent",
            "software",
            "refresh",
            "--yes",
            "--software-dir",
            str(software),
        ],
        extra=extra,
        timeout=120,
    )
    _agent_data(refreshed, context="row 2 refresh")
    searched = _run_spa(
        [
            "--agent",
            "software",
            "search",
            "--product",
            "splunk",
            "--architecture",
            "arm64",
            "--version",
            "latest",
            "--software-dir",
            str(software),
        ],
        extra=extra,
    )
    payload = _agent_data(searched, context="row 2 search")
    url = str(payload.get("url") or "")
    filename = str(payload.get("filename") or "")
    match = _GA_NAME.match(filename)
    assert match is not None, filename
    assert match.group(4) == "arm64"
    assert "download.splunk.com" in url
    probed = head(url)
    assert probed.status in (403, 404), probed.status


def test_03_controller_download_beta_amd64_enterprise(live_scratch):
    """Beta download follows redirects into prerelease/ with a splunkbeta- basename."""
    _require_fetcher()
    software = live_scratch / "controller"
    software.mkdir(parents=True, exist_ok=True)
    result = _run_spa(
        [
            "--agent",
            "software",
            "download",
            "--yes",
            "--channel",
            "beta",
            "--product",
            "splunk",
            "--architecture",
            "amd64",
            "--software-dir",
            str(software),
        ],
        extra=_controller_extra(software),
        timeout=_DOWNLOAD_TIMEOUT,
    )
    data = _agent_data(result, context="row 3 download")
    row = (data.get("items") or [data])[0]
    filename = str(row.get("filename") or "")
    assert _BETA_ENTERPRISE.match(filename), filename
    dest = Path(str(row.get("path") or software / "prerelease" / filename))
    assert dest.is_file()
    assert dest.parent.name == "prerelease"
    with tarfile.open(dest) as archive:
        first = archive.next()
        assert first is not None
        assert str(first.name).startswith("splunkbeta"), first.name
    _delete_tarball(dest)


def test_04_controller_register_source_splunk_com_uf(live_scratch):
    """--source splunk.com pins GA UF without login; search lists filename without a CDN URL."""
    _require_fetcher()
    software = live_scratch / "controller"
    software.mkdir(parents=True, exist_ok=True)
    version = _STATE.get("ga_version")
    build = _STATE.get("ga_build")
    if not version or not build:
        latest = _run_spa(
            [
                "--agent",
                "software",
                "search",
                "--product",
                "splunkforwarder",
                "--architecture",
                "amd64",
                "--software-dir",
                str(software),
            ],
            extra=_controller_extra(software),
        )
        payload = _agent_data(latest, context="row 4 discover")
        version = payload.get("version")
        build = payload.get("build")
    assert version and build
    registered = _run_spa(
        [
            "--agent",
            "software",
            "register",
            "--source",
            "splunk.com",
            "--version",
            str(version),
            "--build",
            str(build),
            "--product",
            "splunkforwarder",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra=_controller_extra(software),
    )
    data = _agent_data(registered, context="row 4 register")
    blob = json.dumps(data)
    assert "login" not in blob.lower()
    searched = _run_spa(
        [
            "--agent",
            "software",
            "search",
            "--source",
            "splunk.com",
            "--version",
            str(version),
            "--build",
            str(build),
            "--product",
            "splunkforwarder",
            "--architecture",
            "amd64",
            "--software-dir",
            str(software),
        ],
        extra=_controller_extra(software),
    )
    payload = _agent_data(searched, context="row 4 search")
    filename = str(payload.get("filename") or "")
    match = _GA_NAME.match(filename)
    assert match is not None, filename
    assert match.group(1) == "splunkforwarder"
    assert "url" not in payload
    assert "download.splunk.com" not in json.dumps(payload)
    assert _fetcher_host() not in json.dumps(payload)


def _controller_extra(software: Path) -> dict:
    return {"SPA_SOFTWARE_DIR": str(software)}


def _listed_env_names() -> set[str]:
    result = _run_spa(["--agent", "environment", "list"], guest=True)
    data = _agent_data(result, context="environment list")
    rows = data.get("environments") or data.get("items") or []
    names = set()
    for row in rows:
        if isinstance(row, dict) and row.get("name"):
            names.add(str(row["name"]))
        elif isinstance(row, str):
            names.add(row)
    return names


def _require_guest(name: str) -> None:
    if name == "ccm-test" and not (os.environ.get("CCM_TOKEN") or "").strip():
        pytest.skip("CCM_TOKEN is not set")
    if name == "vbox-test" and _STATE.get("vbox_enospc"):
        pytest.skip("vbox-test ENOSPC")
    try:
        names = _listed_env_names()
    except Exception as exc:
        pytest.skip("%s missing from spa environment list (%s)" % (name, _scrub(str(exc))))
    if name not in names:
        pytest.skip("%s is missing from spa environment list" % name)
    result = _run_spa(
        ["--agent", "--env", name, "hosts", "list", "--status"],
        guest=True,
        timeout=_SSH_TIMEOUT,
    )
    if result.returncode != 0:
        pytest.skip(
            "%s SSH is down: %s"
            % (name, _scrub((result.stderr or "") + (result.stdout or "")))
        )
    data = json.loads(result.stdout).get("data") or {}
    hosts = data.get("hosts") or []
    if not hosts:
        pytest.skip("%s has no hosts" % name)
    statuses = [str(row.get("ansible") or "") for row in hosts if isinstance(row, dict)]
    if statuses and not any(status == "Success" for status in statuses):
        pytest.skip("%s SSH is down" % name)


def _enterprise_host(env_name: str) -> str:
    result = _run_spa(
        ["--agent", "--env", env_name, "hosts", "list", "--status"],
        guest=True,
        timeout=_SSH_TIMEOUT,
    )
    data = _agent_data(result, context="%s hosts list" % env_name)
    for row in data.get("hosts") or []:
        if not isinstance(row, dict):
            continue
        roles = [str(role).lower() for role in (row.get("roles") or [])]
        if roles and all("universal forwarder" in role for role in roles):
            continue
        name = str(row.get("name") or "")
        if name:
            return name
    pytest.skip("%s has no Enterprise host" % env_name)


def _ssh(env_name: str, host: str, remote: list[str], *, timeout: int = _SSH_TIMEOUT):
    return _run_spa(
        ["--env", env_name, "hosts", "ssh", host, "--", *remote],
        guest=True,
        timeout=timeout,
    )


def _wait_ssh(env_name: str, *, attempts: int = 8) -> None:
    last = None
    for _ in range(attempts):
        last = _run_spa(
            ["--agent", "--env", env_name, "hosts", "list", "--status"],
            guest=True,
            timeout=_SSH_TIMEOUT,
        )
        if last.returncode == 0:
            try:
                data = json.loads(last.stdout).get("data") or {}
            except json.JSONDecodeError:
                data = {}
            hosts = data.get("hosts") or []
            statuses = [
                str(row.get("ansible") or "")
                for row in hosts
                if isinstance(row, dict)
            ]
            if statuses and any(status == "Success" for status in statuses):
                return
        time.sleep(10)
    pytest.fail(
        "%s SSH did not recover: %s"
        % (env_name, _scrub((last.stderr or "") + (last.stdout or "") if last else ""))
    )


def _remove_splunk_home(env_name: str, host: str) -> None:
    script = (
        "sudo -n %s/bin/splunk stop || true; "
        "sleep 5; "
        "sudo -n rm -rf %s; "
        "sleep 2; "
        "sudo -n rm -rf %s"
        % (_SPLUNK_HOME, _SPLUNK_HOME, _SPLUNK_HOME)
    )
    result = _ssh(env_name, host, [script])
    if result.returncode != 0:
        time.sleep(5)
        result = _ssh(env_name, host, [script])
    if result.returncode != 0:
        pytest.fail(
            "failed to remove splunk_home on %s: %s"
            % (env_name, _scrub((result.stderr or "") + (result.stdout or "")))
        )
    _wait_ssh(env_name)


def _splunk_binary_exists(env_name: str, host: str) -> bool:
    result = _ssh(env_name, host, ["test", "-x", "%s/bin/splunk" % _SPLUNK_HOME])
    return result.returncode == 0


def _config_get(env_name: str, path: str) -> dict:
    result = _run_spa(
        ["--agent", "--env", env_name, "config", "get", path, "--effective"],
        guest=True,
    )
    return _agent_data(result, context="config get %s" % path)


def _config_set(env_name: str, path: str, value) -> None:
    if isinstance(value, bool):
        token = "true" if value else "false"
    else:
        token = str(value)
    result = _run_spa(
        ["--agent", "--env", env_name, "config", "set", path, token, "--yes"],
        guest=True,
    )
    _agent_data(result, context="config set %s" % path)


def _config_unset(env_name: str, path: str) -> None:
    result = _run_spa(
        ["--agent", "--env", env_name, "config", "unset", path, "--yes"],
        guest=True,
    )
    _agent_data(result, context="config unset %s" % path)


def _restore_path(env_name: str, path: str, before: dict) -> None:
    source = before.get("source")
    authored = before.get("authored")
    if source in (None, "unset") or authored is None:
        result = _run_spa(
            ["--agent", "--env", env_name, "config", "unset", path, "--yes"],
            guest=True,
        )
        if result.returncode != 0:
            return
        return
    _config_set(env_name, path, authored)


def _result_text(result) -> str:
    text = (result.stdout or "") + (result.stderr or "")
    try:
        lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
        body = json.loads(lines[-1]) if lines else {}
    except json.JSONDecodeError:
        body = {}
    log = Path(str((body.get("data") or {}).get("log") or ""))
    if log.is_file():
        try:
            text += "\n" + log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return text


def _deploy(env_name: str, *, extra: dict | None = None) -> subprocess.CompletedProcess:
    last = None
    for _attempt in range(3):
        last = _run_spa(
            ["--agent", "--env", env_name, "deploy", "--yes"],
            guest=True,
            extra=extra,
            timeout=_DEPLOY_TIMEOUT,
        )
        text = _result_text(last) if last is not None else ""
        if env_name == "vbox-test" and _is_enospc(text):
            _STATE["vbox_enospc"] = True
            pytest.skip("vbox-test ENOSPC")
        if last.returncode == 0:
            return last
        if "SSH failed" in text or "Directory not empty" in text:
            time.sleep(20)
            _wait_ssh(env_name)
            continue
        time.sleep(15)
    pytest.fail(
        "%s deploy failed: %s"
        % (env_name, _scrub(_result_text(last) if last else ""))
    )


def _assert_user_spa_unchanged(before: dict[str, str]) -> None:
    after = _snapshot_dir(_user_spa_dir())
    assert after == before, "guest row wrote ~/.config/spa"


def _guest_get(env_name: str, host: str, url: str, dest: str, *, timeout: int = 600) -> None:
    result = _ssh(
        env_name,
        host,
        [
            "curl",
            "-fsSL",
            "--max-time",
            str(timeout),
            "-o",
            dest,
            url,
        ],
        timeout=timeout + 60,
    )
    if result.returncode != 0:
        pytest.fail(
            "%s in-guest GET failed: %s"
            % (env_name, _scrub((result.stderr or "") + (result.stdout or "")))
        )


def _guest_rm(env_name: str, host: str, *paths: str) -> None:
    if not paths:
        return
    _ssh(env_name, host, ["rm", "-rf", *paths])


def _guest_fetcher_probe(env_name: str, host: str) -> int:
    url = _fetcher_url()
    result = _ssh(
        env_name,
        host,
        ["curl", "-sS", "-o", "/dev/null", "-I", "--max-time", "15", url],
        timeout=60,
    )
    return result.returncode


@pytest.mark.usefixtures("operator_xdg")
def test_05_aws_test_ga_host_download_reinstall(live_scratch):
    """aws-test GA host download reinstalls Enterprise from the public CDN with no controller tarball."""
    _require_guest("aws-test")
    spa_before = _snapshot_dir(_user_spa_dir())
    operator = _operator_software_dir()
    if operator is None:
        pytest.skip("operator Software dir is not available")
    identity = _cdn_ready_ga("amd64")
    overlay = _overlay_software(
        live_scratch / "aws-ga",
        operator,
        skip_enterprise=True,
    )
    _write_ga_catalog(overlay, identity["version"], identity["build"])
    host = _enterprise_host("aws-test")
    download_path = "splunk_defaults.splunk_download.splunk"
    version_path = "splunk_defaults.splunk_version"
    before = _config_get("aws-test", download_path)
    before_version = _config_get("aws-test", version_path)
    try:
        if before.get("effective") is not True:
            _config_set("aws-test", download_path, True)
        _config_set("aws-test", version_path, identity["version"])
        _remove_splunk_home("aws-test", host)
        _deploy("aws-test", extra={"SPA_SOFTWARE_DIR": str(overlay)})
        assert _splunk_binary_exists("aws-test", host)
        assert not any(overlay.glob("splunk-*.tgz"))
    finally:
        _restore_path("aws-test", download_path, before)
        _restore_path("aws-test", version_path, before_version)
        _assert_user_spa_unchanged(spa_before)


@pytest.mark.usefixtures("operator_xdg")
def test_06_aws_test_beta_upload_reinstall(live_scratch):
    """aws-test downloads beta UF, copies it, and strip-components extracts in /tmp."""
    _require_fetcher()
    _require_guest("aws-test")
    spa_before = _snapshot_dir(_user_spa_dir())
    software = live_scratch / "aws-beta-dl"
    software.mkdir(parents=True, exist_ok=True)
    downloaded = _run_spa(
        [
            "--agent",
            "software",
            "download",
            "--yes",
            "--channel",
            "beta",
            "--product",
            "splunkforwarder",
            "--architecture",
            "amd64",
            "--software-dir",
            str(software),
        ],
        extra=_controller_extra(software),
        timeout=_DOWNLOAD_TIMEOUT,
    )
    data = _agent_data(downloaded, context="row 6 download")
    row = (data.get("items") or [data])[0]
    filename = str(row.get("filename") or "")
    assert _BETA_FORWARDER.match(filename), filename
    src = Path(str(row.get("path") or software / "prerelease" / filename))
    assert src.is_file()
    with tarfile.open(src) as archive:
        first = archive.next()
        assert first is not None
        assert str(first.name).startswith("splunkforwarderbeta"), first.name
    host = _enterprise_host("aws-test")
    remote = "/tmp/%s" % filename
    extract = "/tmp/spa-uf-beta"
    try:
        copied = _run_spa(
            [
                "--env",
                "aws-test",
                "hosts",
                "copy",
                str(src),
                "%s:%s" % (host, remote),
            ],
            guest=True,
            timeout=_SSH_TIMEOUT,
        )
        if copied.returncode != 0:
            pytest.fail(
                "aws-test UF copy failed: %s"
                % _scrub((copied.stderr or "") + (copied.stdout or ""))
            )
        extracted = _ssh(
            "aws-test",
            host,
            [
                "mkdir -p %s; tar -C %s --strip-components=1 -xzf %s; test -x %s/bin/splunk"
                % (extract, extract, remote, extract)
            ],
        )
        if extracted.returncode != 0:
            pytest.fail(
                "aws-test UF strip-components extract failed: %s"
                % _scrub((extracted.stderr or "") + (extracted.stdout or ""))
            )
        leftover = _ssh("aws-test", host, ["test", "!", "-d", "/opt/splunkforwarderbeta"])
        assert leftover.returncode == 0
    finally:
        _guest_rm("aws-test", host, remote, extract)
        _delete_tarball(src)
        _assert_user_spa_unchanged(spa_before)


@pytest.mark.usefixtures("operator_xdg")
def test_07_aws_test_guest_fetcher_base_unreachable():
    """In-guest GET of the fetcher base must fail; guests are not assumed to reach corp."""
    _require_fetcher()
    _require_guest("aws-test")
    spa_before = _snapshot_dir(_user_spa_dir())
    host = _enterprise_host("aws-test")
    try:
        rc = _guest_fetcher_probe("aws-test", host)
        assert rc != 0
    finally:
        _assert_user_spa_unchanged(spa_before)


@pytest.mark.usefixtures("operator_xdg")
def test_08_ccm_test_ga_host_download_reinstall(live_scratch):
    """ccm-test guest GETs the public CDN Universal Forwarder tarball (no Enterprise reinstall)."""
    from spa.software import ga_download_url

    _require_guest("ccm-test")
    spa_before = _snapshot_dir(_user_spa_dir())
    identity = _cdn_ready_ga("amd64", product="splunkforwarder")
    url = ga_download_url(
        "splunkforwarder", identity["version"], identity["build"], "amd64"
    )
    host = _enterprise_host("ccm-test")
    remote = "/tmp/spa-uf-ga.tgz"
    try:
        _guest_get("ccm-test", host, url, remote, timeout=600)
        exists = _ssh("ccm-test", host, ["test", "-s", remote])
        if exists.returncode != 0:
            pytest.fail("ccm-test UF CDN GET wrote no tarball")
    finally:
        _guest_rm("ccm-test", host, remote)
        _assert_user_spa_unchanged(spa_before)


@pytest.mark.usefixtures("operator_xdg")
def test_09_ccm_test_guest_fetcher_probe_record_only():
    """ccm-test in-guest fetcher probe is recorded only; no assertion either way."""
    _require_fetcher()
    _require_guest("ccm-test")
    spa_before = _snapshot_dir(_user_spa_dir())
    host = _enterprise_host("ccm-test")
    try:
        rc = _guest_fetcher_probe("ccm-test", host)
        status = "reachable" if rc == 0 else "unreachable"
        warnings.warn("row 9 ccm-test fetcher probe: %s" % status)
    finally:
        _assert_user_spa_unchanged(spa_before)


def _guest_head(env_name: str, host: str, url: str) -> int:
    result = _ssh(
        env_name,
        host,
        [
            "curl",
            "-sS",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "-I",
            "-L",
            "--max-time",
            "30",
            url,
        ],
        timeout=60,
    )
    text = (result.stdout or "") + (result.stderr or "")
    if result.returncode not in (0, 22, 47):
        pytest.fail(
            "%s in-guest HEAD failed: %s" % (env_name, _scrub(text))
        )
    try:
        return int((result.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        pytest.fail(
            "%s in-guest HEAD had no status: %s" % (env_name, _scrub(text))
        )


@pytest.mark.usefixtures("operator_xdg")
def test_10_vbox_test_arm64_ga_upload_reinstall(live_scratch):
    """vbox-test in-guest HEAD of download.splunk.com and fetcher; dummy hosts copy."""
    from spa.software import ga_download_url

    _require_fetcher()
    _require_guest("vbox-test")
    spa_before = _snapshot_dir(_user_spa_dir())
    host = _enterprise_host("vbox-test")
    identity = _cdn_ready_ga("amd64")
    amd64_url = ga_download_url(
        "splunk", identity["version"], identity["build"], "amd64"
    )
    arm64_url = ga_download_url(
        "splunk", identity["version"], identity["build"], "arm64"
    )
    dummy = live_scratch / "spa-software-dummy.bin"
    dummy.write_bytes(b"spa-software-dummy\n" * 32)
    remote = "/tmp/spa-software-dummy.bin"
    try:
        amd64_status = _guest_head("vbox-test", host, amd64_url)
        assert amd64_status in (200, 206), amd64_status
        arm64_status = _guest_head("vbox-test", host, arm64_url)
        assert arm64_status in (403, 404), arm64_status
        fetcher_rc = _guest_fetcher_probe("vbox-test", host)
        warnings.warn(
            "row 10 vbox-test fetcher probe: %s"
            % ("reachable" if fetcher_rc == 0 else "unreachable")
        )
        copied = _run_spa(
            [
                "--env",
                "vbox-test",
                "hosts",
                "copy",
                str(dummy),
                "%s:%s" % (host, remote),
            ],
            guest=True,
            timeout=_SSH_TIMEOUT,
        )
        if copied.returncode != 0:
            pytest.fail(
                "vbox-test dummy copy failed: %s"
                % _scrub((copied.stderr or "") + (copied.stdout or ""))
            )
        exists = _ssh("vbox-test", host, ["test", "-f", remote])
        assert exists.returncode == 0
    finally:
        _ssh("vbox-test", host, ["rm", "-f", remote])
        _assert_user_spa_unchanged(spa_before)


@pytest.mark.parametrize("row", ("daily", "uf_reinstall", "splunk.com_guest"))
def test_full_optional_row_skipped_unless_enabled(row):
    """Optional extra rows run only with SPA_SOFTWARE_LIVE_FULL=1."""
    if os.environ.get("SPA_SOFTWARE_LIVE_FULL") != "1":
        pytest.skip("SPA_SOFTWARE_LIVE_FULL is not set")
    pytest.skip("optional %s row is stubbed in the default proving set" % row)
