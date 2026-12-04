"""spa software list/register/download: catalog, resolve, HEAD/GET, and preflight."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from spa.paths import resolve_spa_paths
from spa_testutil import PROJECT_ROOT, min_env_vars, run_spa, run_spa_inprocess, write_min_env

pytestmark = [pytest.mark.local, pytest.mark.cli]

_TERMS_URL = "https://www.splunk.com/en_us/legal/splunk-general-terms.html"
_REGISTER_HINT = "spa software register --version V --build B --yes"
_DOWNLOAD_HINT = "spa software download --yes"

_CATALOG = """\
schema_version: 1
updated: "2026-12-03T18:00:00+01:00"
versions:
  - version: "10.6.2.5"
    build: b07ce3b48d58
"""

_GA_ENTERPRISE = "splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
_GA_FORWARDER = "splunkforwarder-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
_PRERELEASE = "splunkbeta-10.10.0.0-deadbeef0123-linux-amd64.tgz"


def _write_catalog(software):
    software.mkdir()
    (software / "splunk-software.yml").write_text(_CATALOG, encoding="utf-8")


def test_catalog_parse_computes_ga_filename(tmp_path):
    """GA catalog rows store version and build only; list computes the filename."""
    software = tmp_path / "Software"
    _write_catalog(software)
    result = run_spa(
        ["--agent", "software", "list", "--software-dir", str(software), "--product", "splunk"]
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    body = json.loads(result.stdout)
    assert body["ok"] is True
    items = body["data"]["items"]
    ga = [row for row in items if row.get("kind") == "ga"]
    assert ga == [
        {
            "kind": "ga",
            "version": "10.6.2.5",
            "build": "b07ce3b48d58",
            "product": "splunk",
            "architecture": "amd64",
            "filename": _GA_ENTERPRISE,
            "status": "missing",
        }
    ]
    catalog = body["data"]["catalog"]
    assert catalog["schema_version"] == 1
    assert catalog["versions"] == [{"version": "10.6.2.5", "build": "b07ce3b48d58"}]
    encoded = json.dumps(catalog)
    assert "filename" not in encoded
    assert "http" not in encoded
    assert "url" not in encoded


def test_software_list_reports_disk_status_and_prerelease(tmp_path):
    """list is a catalog: GA computed filenames plus on-disk status, and prerelease files."""
    software = tmp_path / "Software"
    _write_catalog(software)
    (software / _GA_ENTERPRISE).write_bytes(b"dummy")
    prerelease = software / "prerelease"
    prerelease.mkdir()
    (prerelease / _PRERELEASE).write_bytes(b"dummy")

    human = run_spa(["--no-agent", "software", "list", "--software-dir", str(software)])
    agent = run_spa(["--agent", "software", "list", "--software-dir", str(software)])
    assert human.returncode == 0, human.stderr
    assert agent.returncode == 0, agent.stderr
    assert not human.stdout.lstrip().startswith("{")
    assert _GA_ENTERPRISE in human.stdout
    assert "present" in human.stdout
    assert _GA_FORWARDER in human.stdout
    assert "missing" in human.stdout
    assert _PRERELEASE in human.stdout
    assert "prerelease" in human.stdout

    body = json.loads(agent.stdout)
    assert body["ok"] is True
    assert body["schema_version"] == 1
    items = body["data"]["items"]
    by_name = {row["filename"]: row for row in items}
    assert by_name[_GA_ENTERPRISE]["kind"] == "ga"
    assert by_name[_GA_ENTERPRISE]["status"] == "present"
    assert by_name[_GA_FORWARDER]["kind"] == "ga"
    assert by_name[_GA_FORWARDER]["status"] == "missing"
    pre = by_name[_PRERELEASE]
    assert pre["kind"] == "prerelease"
    assert pre["status"] == "present"
    assert [row["filename"] for row in items] == [
        _GA_ENTERPRISE,
        _GA_FORWARDER,
        _PRERELEASE,
    ]
    assert agent.stderr == ""
    assert "http" not in human.stdout + agent.stdout


_MIN_CONFIG = """\
plugin: splunk-platform-automator
schema_version: 1
external: {}
splunk_defaults:
  splunk_admin_password: "x"
  splunk_version: latest
  splunk_architecture: amd64
splunk_hosts:
  - name: idx1
    roles: [indexer]
"""


class FakeHttp:
    """Injectable HEAD/GET client. Tests never open a real network socket."""

    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls = []

    def request(self, method, url, headers=None, dest=None):
        from spa.software import HeadResult

        self.calls.append((method, url, headers, dest))
        value = self.responses.get((method, url), self.responses.get(url))
        if isinstance(value, BaseException):
            raise value
        body = b""
        if isinstance(value, HeadResult):
            result = value
            body = getattr(value, "body", b"") or b""
        elif isinstance(value, dict):
            body = value.get("body") or b""
            kwargs = {
                "status": int(value.get("status") or 200),
                "url": str(value.get("url") or url),
                "headers": dict(value.get("headers") or {}),
            }
            try:
                result = HeadResult(body=body, **kwargs)
            except TypeError:
                result = HeadResult(**kwargs)
                result.body = body
        else:
            raise AssertionError("no fake response for %s %s" % (method, url))
        if dest is not None and body:
            Path(dest).write_bytes(body)
        return result


def _software_env(tmp_path, catalog_text=None):
    dest = write_min_env(tmp_path / "env")
    (dest / "config" / "splunk_config.yml").write_text(_MIN_CONFIG, encoding="utf-8")
    software = tmp_path / "Software"
    software.mkdir()
    if catalog_text is not None:
        (software / "splunk-software.yml").write_text(catalog_text, encoding="utf-8")
    env = min_env_vars(dest)
    env["SPA_SOFTWARE_DIR"] = str(software)
    return dest, software, env


def test_software_register_in_window_upserts_catalog(tmp_path):
    """In-window GA (empty catalog counts as in-window) upserts version+build only."""
    _dest, software, env = _software_env(tmp_path)
    missing = run_spa(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "10.6.2.5",
            "--build",
            "b07ce3b48d58",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert missing.returncode == 1, missing.stderr
    body = json.loads(missing.stdout)
    assert body["ok"] is False
    assert "requires -y/--yes" in body["error"]
    assert not (software / "splunk-software.yml").exists()

    human_missing = run_spa(
        [
            "--no-agent",
            "software",
            "register",
            "--version",
            "10.6.2.5",
            "--build",
            "b07ce3b48d58",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert human_missing.returncode == 2
    assert "-y/--yes" in human_missing.stderr
    assert "agent mode" not in human_missing.stderr

    result = run_spa(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "10.6.2.5",
            "--build",
            "b07ce3b48d58",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    data = payload["data"]
    assert data["destination"] == "catalog"
    assert data["version"] == "10.6.2.5"
    assert data["build"] == "b07ce3b48d58"
    catalog = (software / "splunk-software.yml").read_text(encoding="utf-8")
    assert "10.6.2.5" in catalog
    assert "b07ce3b48d58" in catalog
    assert "filename" not in catalog
    assert "http" not in catalog
    assert "url" not in catalog
    config = (_dest / "config" / "splunk_config.yml").read_text(encoding="utf-8")
    assert "splunk_build" not in config
    assert _TERMS_URL not in result.stdout


def test_software_register_older_ga_pins_config(tmp_path):
    """Older than latest major-1 pins splunk_version+splunk_build and skips the catalog."""
    dest, software, env = _software_env(tmp_path, _CATALOG)
    result = run_spa(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "8.2.11",
            "--build",
            "abcdef012345",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    data = payload["data"]
    assert data["destination"] == "config"
    assert data["version"] == "8.2.11"
    assert data["build"] == "abcdef012345"
    catalog = (software / "splunk-software.yml").read_text(encoding="utf-8")
    assert "8.2.11" not in catalog
    assert "abcdef012345" not in catalog
    assert "10.6.2.5" in catalog
    config = (dest / "config" / "splunk_config.yml").read_text(encoding="utf-8")
    assert "splunk_version: 8.2.11" in config
    assert "splunk_build: abcdef012345" in config


def test_highest_version_across_catalog_and_disk(tmp_path):
    """latest is the highest version across catalog rows and top-level GA tarballs."""
    from spa.software import resolve_ga

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "9.4.0"\n    build: cccccc000001\n',
        encoding="utf-8",
    )
    (software / "splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz").write_bytes(b"dummy")
    identity = resolve_ga(
        software, product="splunk", version="latest", architecture="amd64"
    )
    assert identity["version"] == "10.6.2.5"
    assert identity["build"] == "b07ce3b48d58"
    dotted = resolve_ga(
        software, product="splunk", version="9.4.0", architecture="amd64"
    )
    assert dotted["version"] == "9.4.0"
    assert dotted["build"] == "cccccc000001"
    disk_only = resolve_ga(
        software, product="splunk", version="10.6.2.5", architecture="amd64"
    )
    assert disk_only["build"] == "b07ce3b48d58"
    missing = resolve_ga(
        software, product="splunk", version="7.3.0", architecture="amd64"
    )
    assert missing is None


def _preflight_paths(tmp_path, config, software):
    from spa.preflight import BASECONFIG_MARKERS

    for marker in BASECONFIG_MARKERS:
        (software / "ps" / marker).mkdir(parents=True, exist_ok=True)
    config_path = tmp_path / "config" / "splunk_config.yml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(config, encoding="utf-8")
    base = resolve_spa_paths(start_dir=PROJECT_ROOT)
    return replace(
        base,
        spa_env_dir=tmp_path,
        config_file=config_path,
        inventory_dir=tmp_path / "inventory",
        terraform_state_dir=tmp_path / "terraform" / "aws",
        roots_differ=True,
        software_dir=software,
        baseconfig_dir=software,
    )


def test_per_product_preflight_mixed_enterprise_download_uf_upload(tmp_path, monkeypatch):
    """Enterprise can host-download while UF still requires a controller tarball."""
    from spa.preflight import check_controller_data
    from spa.software import HeadResult, ga_download_url

    software = tmp_path / "Software"
    _write_catalog(software)
    monkeypatch.setattr(
        "spa.software.head",
        lambda url, http=None: HeadResult(status=200, url=url, headers={}),
    )
    mixed = """
splunk_defaults:
  splunk_version: 10.6.2.5
  splunk_architecture: amd64
  splunk_download:
    splunk: true
    splunkforwarder: false
splunk_hosts:
  - name: idx1
    roles: [indexer]
  - name: uf1
    roles: [universal_forwarder]
"""
    state = check_controller_data(_preflight_paths(tmp_path, mixed, software))
    assert state.ok is False
    assert "splunkforwarder" in state.reason
    assert _DOWNLOAD_HINT in state.reason
    assert _REGISTER_HINT not in state.reason

    (software / _GA_FORWARDER).write_bytes(b"dummy")
    ok = check_controller_data(_preflight_paths(tmp_path, mixed, software))
    assert ok.ok is True
    expected_url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    assert "download.splunk.com" in expected_url
    assert "universalforwarder" not in expected_url or "splunk/" in expected_url


def test_validate_head_200_and_404():
    """HEAD of the computed CDN URL: 200 is available, 404 is not available to download."""
    from spa.software import HeadResult, ga_download_url, validate_ga_head

    url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    assert url == (
        "https://download.splunk.com/products/splunk/releases/10.6.2.5/linux/"
        "splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
    )
    ok = validate_ga_head(
        "splunk",
        "10.6.2.5",
        "b07ce3b48d58",
        "amd64",
        http=FakeHttp({url: HeadResult(status=200, url=url, headers={"Content-Length": "1"})}),
    )
    assert ok is None
    err = validate_ga_head(
        "splunk",
        "10.6.2.5",
        "b07ce3b48d58",
        "amd64",
        http=FakeHttp({url: HeadResult(status=404, url=url, headers={})}),
    )
    assert err is not None
    assert "10.6.2.5" in err
    assert "splunk" in err
    assert "amd64" in err
    assert "not available to download" in err
    uf = ga_download_url("splunkforwarder", "10.6.2.5", "b07ce3b48d58", "amd64")
    assert "/products/universalforwarder/" in uf
    assert uf.endswith("splunkforwarder-10.6.2.5-b07ce3b48d58-linux-amd64.tgz")
    arm = validate_ga_head("splunk", "10.6.2.5", "b07ce3b48d58", "arm64", http=FakeHttp({}))
    assert arm is not None
    assert "arm64" in arm
    assert "not available to download" in arm
    assert "upload" in arm


def test_head_follows_redirects_and_range_fallback():
    from spa.software import HeadResult, head

    start = "https://download.splunk.com/products/splunk/releases/10.6.2.5/linux/a.tgz"
    dest = "https://download.splunk.com/products/splunk/releases/10.6.2.5/linux/b.tgz"
    http = FakeHttp(
        {
            ("HEAD", start): HeadResult(
                status=302, url=start, headers={"Location": dest}
            ),
            ("HEAD", dest): HeadResult(status=200, url=dest, headers={}),
        }
    )
    result = head(start, http=http)
    assert result.status == 200
    assert result.url == dest
    refused = FakeHttp(
        {
            ("HEAD", start): HeadResult(status=405, url=start, headers={}),
            ("GET", start): HeadResult(status=206, url=start, headers={}),
        }
    )
    ranged = head(start, http=refused)
    assert ranged.status == 206
    assert refused.calls[1][0] == "GET"
    assert refused.calls[1][2]["Range"] == "bytes=0-0"


def test_download_writes_exact_basename(tmp_path):
    """GET writes the computed GA basename; no leftover temp name stays."""
    from spa.software import download, ga_download_url, package_filename

    filename = package_filename("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    payload = b"exact-tarball-bytes"
    dest = tmp_path / filename
    download(url, dest, http=FakeHttp({url: {"status": 200, "body": payload}}))
    assert dest.is_file()
    assert dest.name == filename
    assert dest.read_bytes() == payload
    leftover = [
        path.name
        for path in tmp_path.iterdir()
        if path.is_file() and path.name != filename
    ]
    assert leftover == []


def test_download_follows_302(tmp_path):
    """Shared GET follows one 302 and accepts 206/200 at the redirect target."""
    from spa.software import HeadResult, download

    start = "https://download.splunk.com/products/splunk/releases/10.6.2.5/linux/a.tgz"
    target = "https://download.splunk.com/products/splunk/releases/10.6.2.5/linux/b.tgz"
    payload = b"redirected-bytes"
    dest = tmp_path / "splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
    http = FakeHttp(
        {
            ("GET", start): HeadResult(
                status=302, url=start, headers={"Location": target}
            ),
            ("GET", target): {"status": 206, "body": payload},
        }
    )
    download(start, dest, http=http)
    assert dest.read_bytes() == payload
    assert dest.name == "splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
    assert list(tmp_path.glob("*.part")) == []
    assert http.calls[0][0] == "GET"
    assert http.calls[0][1] == start
    assert http.calls[1][1] == target


def test_software_download_command_requires_yes_and_writes_file(tmp_path, monkeypatch):
    """download is long-running + confirm; --yes is terms acceptance; writes the GA basename."""
    from spa.software import ga_download_url

    _dest, software, env = _software_env(tmp_path, _CATALOG)
    payload = b"cli-tarball-bytes"
    url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    monkeypatch.setattr(
        "spa.software._UrllibHttp",
        lambda: FakeHttp({url: {"status": 200, "body": payload}}),
    )

    missing = run_spa(
        [
            "--agent",
            "software",
            "download",
            "--version",
            "10.6.2.5",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert missing.returncode == 1, missing.stderr
    body = json.loads(missing.stdout)
    assert body["ok"] is False
    assert "requires -y/--yes" in body["error"]
    assert not (software / _GA_ENTERPRISE).exists()

    human_missing = run_spa(
        [
            "--no-agent",
            "software",
            "download",
            "--version",
            "10.6.2.5",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert human_missing.returncode == 2
    assert "-y/--yes" in human_missing.stderr
    assert "agent mode" not in human_missing.stderr

    result = run_spa_inprocess(
        [
            "--agent",
            "software",
            "download",
            "--version",
            "10.6.2.5",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 0, result.stderr
    payload_json = json.loads(result.stdout)
    assert payload_json["ok"] is True
    written = software / _GA_ENTERPRISE
    assert written.is_file()
    assert written.read_bytes() == payload
    catalog = (software / "splunk-software.yml").read_text(encoding="utf-8")
    assert "http" not in catalog
    assert "url" not in catalog
    assert _TERMS_URL not in result.stdout

    empty_dir = tmp_path / "empty-software"
    empty_dir.mkdir()
    unresolved = run_spa(
        [
            "--agent",
            "software",
            "download",
            "--version",
            "10.6.2.5",
            "--product",
            "splunk",
            "--software-dir",
            str(empty_dir),
            "--yes",
        ],
        extra_env=env,
    )
    assert unresolved.returncode == 1, unresolved.stderr
    err = json.loads(unresolved.stdout)
    assert err["ok"] is False
    assert _REGISTER_HINT in err["error"]


def test_doctor_upload_missing_tarball_names_download(tmp_path, monkeypatch):
    """Doctor names download when a resolvable GA identity is missing its upload tarball."""
    from spa import doctor as doctor_mod

    spa_home = tmp_path / "spa_home"
    spa_home.mkdir()
    software = tmp_path / "Software"
    _write_catalog(software)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("SPA_SOFTWARE_DIR", str(software))
    monkeypatch.setenv("SPA_BASECONFIG_DIR", str(tmp_path / "baseconfigs"))
    env = tmp_path / "env"
    env.mkdir()
    (env / "config").mkdir()
    (env / "config" / "splunk_config.yml").write_text(
        "plugin: splunk-platform-automator\n"
        "schema_version: 1\n"
        "external: {}\n"
        "splunk_defaults:\n"
        "  splunk_admin_password: x\n"
        "  splunk_version: 10.6.2.5\n"
        "  splunk_download:\n"
        "    splunk: false\n"
        "    splunkforwarder: false\n"
        "splunk_hosts:\n"
        "  - name: idx1\n"
        "    roles: [indexer]\n",
        encoding="utf-8",
    )
    result = doctor_mod.collect_checks(spa_home=str(spa_home), env_dir=str(env))
    binaries = next(row for row in result.data["checks"] if row["id"] == "software_binaries")
    assert binaries["level"] == "warn"
    assert _DOWNLOAD_HINT in binaries["fix"]
    assert _REGISTER_HINT not in binaries["fix"]


_FETCHER_FAKE = "https://fetcher.example.invalid"
_FETCHER_SURFACE = ("refresh", "--channel", "--source")


def test_download_ga_latest_uses_catalog_then_cdn(tmp_path, monkeypatch):
    """GA latest is catalog ∪ disk; GET is the public CDN only (no fetcher artifact)."""
    from spa.software import SoftwareError, download_software, ga_download_url, package_filename

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    filename = package_filename("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    cdn = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    artifact = "https://artifact.example.invalid/%s" % filename
    lookup = (
        "%s/fetch_build?product=splunk&plat_pkg=linux-amd64.tgz&deliver_as=url"
        % _FETCHER_FAKE
    )
    empty = FakeHttp({lookup: {"status": 200, "body": artifact.encode()}})
    with pytest.raises(SoftwareError) as caught:
        download_software(software, product="splunk", architecture="amd64", http=empty)
    message = str(caught.value)
    assert _REGISTER_HINT in message
    assert "refresh --yes" in message
    assert empty.calls == []

    (software / "splunk-software.yml").write_text(_CATALOG, encoding="utf-8")
    payload = b"ga-from-cdn"
    http = FakeHttp(
        {
            lookup: {"status": 200, "body": artifact.encode()},
            ("GET", cdn): {"status": 200, "body": payload},
            ("GET", artifact): {"status": 200, "body": b"must-not-get"},
        }
    )
    data = download_software(
        software, product="splunk", architecture="amd64", http=http
    )
    dest = software / filename
    assert dest.is_file()
    assert dest.read_bytes() == payload
    assert data["items"][0]["filename"] == filename
    encoded = json.dumps(data)
    assert "artifact.example.invalid" not in encoded
    assert _FETCHER_FAKE not in encoded
    methods = [(call[0], call[1]) for call in http.calls]
    assert ("GET", cdn) in methods
    assert ("GET", artifact) not in methods
    assert lookup not in [call[1] for call in http.calls]


def _block_network(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("fetcher gate must not open a network socket")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    monkeypatch.setattr("urllib.request.OpenerDirector.open", _boom)


def test_fetcher_gate_schema_help_completion_diff(monkeypatch):
    """SPA_FETCHER_URL unset omits refresh/--channel/--source; set shows them. No network."""
    from spa.completion import complete

    _block_network(monkeypatch)
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)

    unset_schema = run_spa_inprocess(["agent", "schema"])
    assert unset_schema.returncode == 0, unset_schema.stderr
    unset_body = json.loads(unset_schema.stdout)
    unset_names = {row["name"] for row in unset_body["data"]["commands"]}
    assert "software refresh" not in unset_names
    unset_by_name = {row["name"]: row for row in unset_body["data"]["commands"]}
    for command in ("software register", "software download", "software search"):
        flags = {flag["long"] for flag in unset_by_name[command].get("flags") or []}
        assert "--channel" not in flags
        assert "--source" not in flags
    unset_help = run_spa_inprocess(["--no-agent", "software", "--help"])
    assert unset_help.returncode == 0, unset_help.stderr
    for token in _FETCHER_SURFACE:
        assert token not in unset_help.stdout
    register_help = run_spa_inprocess(["--no-agent", "software", "register", "--help"])
    assert "--channel" not in register_help.stdout
    assert "--source" not in register_help.stdout
    unset_actions = complete(["spa", "software", ""], 2)
    assert "refresh" not in unset_actions
    unset_flags = complete(["spa", "software", "download", "--"], 3)
    assert "--channel" not in unset_flags
    assert "--source" not in unset_flags

    unknown = run_spa_inprocess(["--no-agent", "software", "refresh", "--yes"])
    assert unknown.returncode == 2
    channel = run_spa_inprocess(
        ["--no-agent", "software", "download", "--channel", "beta", "--yes"]
    )
    assert channel.returncode == 2
    source = run_spa_inprocess(
        ["--no-agent", "software", "register", "--source", "fetcher", "--yes"]
    )
    assert source.returncode == 2

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    set_schema = run_spa_inprocess(
        ["agent", "schema"], extra_env={"SPA_FETCHER_URL": _FETCHER_FAKE}
    )
    assert set_schema.returncode == 0, set_schema.stderr
    set_body = json.loads(set_schema.stdout)
    set_names = {row["name"] for row in set_body["data"]["commands"]}
    assert "software refresh" in set_names
    set_by_name = {row["name"]: row for row in set_body["data"]["commands"]}
    refresh_yes = next(
        flag
        for flag in set_by_name["software refresh"]["flags"]
        if flag["long"] == "--yes"
    )
    assert "Splunk General Terms" in refresh_yes["help"]
    for command in ("software register", "software download", "software search"):
        flags = {flag["long"] for flag in set_by_name[command].get("flags") or []}
        assert "--channel" in flags
        assert "--source" in flags
    set_help = run_spa_inprocess(
        ["--no-agent", "software", "--help"],
        extra_env={"SPA_FETCHER_URL": _FETCHER_FAKE},
    )
    assert set_help.returncode == 0, set_help.stderr
    assert "refresh" in set_help.stdout
    set_actions = complete(["spa", "software", ""], 2)
    assert "refresh" in set_actions
    set_flags = complete(["spa", "software", "download", "--"], 3)
    assert "--channel" in set_flags
    assert "--source" in set_flags
    encoded = json.dumps(set_body)
    assert _FETCHER_FAKE not in encoded
    assert _FETCHER_FAKE not in set_help.stdout


def test_daily_in_prerelease_is_not_picked_as_latest(tmp_path):
    """A daily tarball in prerelease/ is not selected as GA latest."""
    from spa.software import resolve_ga

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "10.6.2.5"\n    build: b07ce3b48d58\n',
        encoding="utf-8",
    )
    prerelease = software / "prerelease"
    prerelease.mkdir()
    (prerelease / "splunk-10.10.0.0-578a0ab3e9b8-linux-amd64.tgz").write_bytes(b"daily")
    identity = resolve_ga(
        software, product="splunk", version="latest", architecture="amd64"
    )
    assert identity["version"] == "10.6.2.5"
    assert identity["build"] == "b07ce3b48d58"


def test_refresh_pruning_keeps_referenced_and_skips_unreadable(tmp_path, monkeypatch):
    """Prune drops stale majors except referenced rows; unreadable env skips all pruning."""
    from spa.software import read_catalog, refresh_catalog

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\nversions:\n"
        '  - version: "10.6.2.5"\n    build: b07ce3b48d58\n'
        '  - version: "9.4.0"\n    build: cccccc000001\n'
        '  - version: "8.2.11"\n    build: abcdef012345\n'
        '  - version: "7.3.0"\n    build: deadbeef0001\n',
        encoding="utf-8",
    )
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    keep_env = tmp_path / "keep-env"
    keep_env.mkdir()
    (keep_env / "config").mkdir()
    (keep_env / "config" / "splunk_config.yml").write_text(
        "plugin: splunk-platform-automator\n"
        "schema_version: 1\n"
        "external: {}\n"
        "splunk_defaults:\n"
        "  splunk_admin_password: x\n"
        "  splunk_version: 8.2.11\n"
        "splunk_hosts:\n"
        "  - name: idx1\n"
        "    roles: [indexer]\n",
        encoding="utf-8",
    )
    spa_dir = xdg / "spa"
    spa_dir.mkdir(parents=True)
    (spa_dir / "environments.yml").write_text(
        "environments:\n  keep-old:\n    path: %s\n" % keep_env,
        encoding="utf-8",
    )
    fetcher_url = (
        "%s/fetch_build?product=splunk&plat_pkg=linux-amd64.tgz&deliver_as=url"
        % _FETCHER_FAKE
    )
    artifact = (
        "https://cdn.example.invalid/splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
    )
    http = FakeHttp({fetcher_url: {"status": 200, "body": artifact.encode()}})
    uf_url = (
        "%s/fetch_build?product=splunkforwarder&plat_pkg=linux-amd64.tgz&deliver_as=url"
        % _FETCHER_FAKE
    )
    http.responses[uf_url] = {
        "status": 200,
        "body": (
            "https://cdn.example.invalid/"
            "splunkforwarder-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
        ).encode(),
    }
    result = refresh_catalog(software, http=http)
    versions = [row["version"] for row in read_catalog(software)["versions"]]
    assert "10.6.2.5" in versions
    assert "9.4.0" in versions
    assert "8.2.11" in versions
    assert "7.3.0" not in versions
    kept = " ".join(result.get("kept_referenced") or [])
    assert "8.2.11" in kept

    broken = tmp_path / "broken-env"
    broken.mkdir()
    (broken / "config").mkdir()
    (broken / "config" / "splunk_config.yml").write_bytes(b"\xff\x00not-yaml")
    (spa_dir / "environments.yml").write_text(
        "environments:\n  keep-old:\n    path: %s\n  broken:\n    path: %s\n"
        % (keep_env, broken),
        encoding="utf-8",
    )
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\nversions:\n"
        '  - version: "10.6.2.5"\n    build: b07ce3b48d58\n'
        '  - version: "9.4.0"\n    build: cccccc000001\n'
        '  - version: "8.2.11"\n    build: abcdef012345\n'
        '  - version: "7.3.0"\n    build: deadbeef0001\n',
        encoding="utf-8",
    )
    skipped = refresh_catalog(software, http=http)
    skipped_versions = [row["version"] for row in read_catalog(software)["versions"]]
    assert "9.4.0" in skipped_versions
    assert "8.2.11" in skipped_versions
    assert "7.3.0" in skipped_versions
    warning = " ".join(skipped.get("warnings") or [])
    assert "broken" in warning


def test_nonga_forces_upload_and_warns(tmp_path, monkeypatch):
    """Beta/daily always upload; validate warns when splunk_download.<product> is true."""
    from spa.preflight import check_controller_data

    software = tmp_path / "Software"
    _write_catalog(software)
    prerelease = software / "prerelease"
    prerelease.mkdir()
    (prerelease / _PRERELEASE).write_bytes(b"dummy")
    config = """
splunk_defaults:
  splunk_version: 10.10.0.0
  splunk_architecture: amd64
  splunk_channel: beta
  splunk_download:
    splunk: true
    splunkforwarder: false
splunk_hosts:
  - name: idx1
    roles: [indexer]
"""
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    unset = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert unset.ok is False
    assert "SPA_FETCHER_URL" in (unset.reason or "")

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.software.fetcher_reachable", lambda http=None: True)
    state = check_controller_data(_preflight_paths(tmp_path, config, software))
    notes = " ".join(getattr(state, "notes", ()) or ())
    assert "beta/daily always upload" in notes
    assert state.ok is True

    missing = tmp_path / "missing-pre"
    missing.mkdir()
    (missing / "config").mkdir()
    software2 = tmp_path / "Software2"
    _write_catalog(software2)
    state_missing = check_controller_data(
        _preflight_paths(missing, config, software2)
    )
    assert state_missing.ok is False
    assert "prerelease" in state_missing.reason or "download --channel" in state_missing.reason


def test_validate_deploy_preflight_does_not_call_fetcher(tmp_path, monkeypatch):
    """spa validate and deploy preflight never refresh the catalog through fetcher."""
    from spa.preflight import check_controller_data

    calls = []

    def _tracked(*_args, **_kwargs):
        calls.append((_args, _kwargs))
        raise AssertionError("preflight must not call fetcher")

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.software.fetch_build", _tracked)
    software = tmp_path / "Software"
    _write_catalog(software)
    (software / _GA_ENTERPRISE).write_bytes(b"dummy")
    (software / _GA_FORWARDER).write_bytes(b"dummy")
    config = """
splunk_defaults:
  splunk_version: 10.6.2.5
  splunk_architecture: amd64
splunk_hosts:
  - name: idx1
    roles: [indexer]
"""
    state = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert state.ok is True
    assert calls == []


def test_auth_check_never_prints_the_value(monkeypatch):
    """spa software auth check reports SPA_FETCHER_URL set / not set and never prints it."""
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    unset = run_spa_inprocess(["--agent", "software", "auth", "check"])
    assert unset.returncode == 0, unset.stderr
    unset_body = json.loads(unset.stdout)
    assert unset_body["ok"] is True
    blob = unset.stdout + unset.stderr + json.dumps(unset_body)
    assert "SPA_FETCHER_URL" in blob
    assert "not set" in blob
    assert _FETCHER_FAKE not in blob

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    http = FakeHttp(
        {
            "%s/fetch_build?deliver_as=url" % _FETCHER_FAKE: {
                "status": 200,
                "body": b"ok",
            }
        }
    )
    monkeypatch.setattr("spa.software._UrllibHttp", lambda: http)
    set_result = run_spa_inprocess(
        ["--agent", "software", "auth", "check"],
        extra_env={"SPA_FETCHER_URL": _FETCHER_FAKE},
    )
    assert set_result.returncode == 0, set_result.stderr
    set_body = json.loads(set_result.stdout)
    assert set_body["ok"] is True
    text = set_result.stdout + set_result.stderr
    assert "set" in text
    assert _FETCHER_FAKE not in text
    assert "fetcher.example.invalid" not in text


def test_search_prints_cdn_for_ga_and_basename_for_nonga(tmp_path, monkeypatch):
    """search prints the public CDN URL for GA and only the basename for fetcher non-GA."""
    _dest, software, env = _software_env(tmp_path, _CATALOG)
    ga = run_spa(
        [
            "--agent",
            "software",
            "search",
            "--version",
            "10.6.2.5",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert ga.returncode == 0, ga.stderr
    ga_body = json.loads(ga.stdout)
    assert ga_body["ok"] is True
    assert ga_body["data"]["filename"] == _GA_ENTERPRISE
    assert "download.splunk.com" in ga_body["data"]["url"]
    human = run_spa(
        [
            "--no-agent",
            "software",
            "search",
            "--version",
            "10.6.2.5",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert _GA_ENTERPRISE in human.stdout
    assert "download.splunk.com" in human.stdout

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    env = dict(env)
    env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    beta_name = "splunkbeta-10.2.12-e3b58b814ffe-linux-amd64.tgz"
    lookup = (
        "%s/fetch_build?product=splunkbeta&plat_pkg=linux-amd64.tgz&deliver_as=url"
        % _FETCHER_FAKE
    )
    artifact = "https://artifact.example.invalid/package/%s" % beta_name
    monkeypatch.setattr(
        "spa.software._UrllibHttp",
        lambda: FakeHttp({lookup: {"status": 200, "body": artifact.encode()}}),
    )
    beta = run_spa_inprocess(
        [
            "--agent",
            "software",
            "search",
            "--channel",
            "beta",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert beta.returncode == 0, beta.stderr
    beta_body = json.loads(beta.stdout)
    assert beta_body["data"]["filename"] == beta_name
    assert beta_body["data"].get("url") in (None, "", beta_name)
    blob = json.dumps(beta_body)
    assert "artifact.example.invalid" not in blob
    assert _FETCHER_FAKE not in blob
    human_beta = run_spa_inprocess(
        [
            "--no-agent",
            "software",
            "search",
            "--channel",
            "beta",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
        ],
        extra_env=env,
    )
    assert beta_name in human_beta.stdout
    assert "artifact.example.invalid" not in human_beta.stdout
    assert "http" not in human_beta.stdout.lower() or "download.splunk.com" not in human_beta.stdout


def test_software_extra_vars_are_run_scoped_basenames(tmp_path):
    """Run-scoped extra-vars under SPA_ENV_DIR carry the exact non-GA basename, no URL, then delete."""
    from spa.software import cleanup_run_extra_vars, write_run_extra_vars

    env_dir = tmp_path / "env"
    env_dir.mkdir()
    basename = "splunkbeta-10.2.12-e3b58b814ffe-linux-amd64.tgz"
    payload = write_run_extra_vars(
        env_dir, {"splunk": basename, "splunkforwarder": None}
    )
    path = Path(payload["path"])
    assert path.is_file()
    assert path.parent == env_dir
    text = path.read_text(encoding="utf-8")
    assert basename in text
    assert "http" not in text
    assert _FETCHER_FAKE not in text
    cleanup_run_extra_vars(path)
    assert not path.exists()


def test_doctor_reports_fetcher_url_set_or_not_set(tmp_path, monkeypatch):
    """Doctor reports SPA_FETCHER_URL as set / not set and never prints the value."""
    from spa import doctor as doctor_mod

    spa_home = tmp_path / "spa_home"
    spa_home.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    unset = doctor_mod.collect_checks(spa_home=str(spa_home), env_dir=str(tmp_path / "env"))
    by_id = {row["id"]: row for row in unset.data["checks"]}
    row = by_id["spa_fetcher_url"]
    assert row["message"] == "SPA_FETCHER_URL: not set"
    assert _FETCHER_FAKE not in json.dumps(unset.data)

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    set_result = doctor_mod.collect_checks(
        spa_home=str(spa_home), env_dir=str(tmp_path / "env")
    )
    set_row = next(
        item for item in set_result.data["checks"] if item["id"] == "spa_fetcher_url"
    )
    assert set_row["message"] == "SPA_FETCHER_URL: set"
    blob = json.dumps(set_result.data)
    assert _FETCHER_FAKE not in blob
    assert "fetcher.example.invalid" not in blob
