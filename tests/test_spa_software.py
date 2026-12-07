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
    """GA catalog rows store version, build, and architecture; list computes the filename."""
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
    assert catalog["versions"] == [
        {
            "version": "10.6.2.5",
            "build": "b07ce3b48d58",
            "architecture": "amd64",
        }
    ]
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


def test_list_architecture_arm64_empty_when_only_amd64_present(tmp_path):
    """--architecture arm64 does not stamp linux-arm64 names or list amd64 prerelease files."""
    software = tmp_path / "Software"
    _write_catalog(software)
    (software / _GA_ENTERPRISE).write_bytes(b"dummy")
    prerelease = software / "prerelease"
    prerelease.mkdir()
    (prerelease / _PRERELEASE).write_bytes(b"dummy")
    human = run_spa(
        [
            "--no-agent",
            "software",
            "list",
            "--architecture",
            "arm64",
            "--software-dir",
            str(software),
        ]
    )
    agent = run_spa(
        [
            "--agent",
            "software",
            "list",
            "--architecture",
            "arm64",
            "--software-dir",
            str(software),
        ]
    )
    assert human.returncode == 0, human.stderr
    assert agent.returncode == 0, agent.stderr
    assert "No software packages found." in human.stdout
    assert "linux-arm64" not in human.stdout
    assert "linux-amd64" not in human.stdout
    assert "prerelease:" not in human.stdout
    assert _PRERELEASE not in human.stdout
    body = json.loads(agent.stdout)
    assert body["ok"] is True
    assert body["data"]["items"] == []


def test_list_architecture_arm64_catalog_row_only_when_present(tmp_path):
    """arm64 list shows a catalog identity recorded as arm64; missing when the tarball is absent."""
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\n"
        'updated: "2026-12-03T18:00:00+01:00"\n'
        "versions:\n"
        '  - version: "10.6.2.5"\n'
        "    build: b07ce3b48d58\n"
        "    architecture: arm64\n",
        encoding="utf-8",
    )
    arm = "splunk-10.6.2.5-b07ce3b48d58-linux-arm64.tgz"
    missing = run_spa(
        [
            "--agent",
            "software",
            "list",
            "--architecture",
            "arm64",
            "--software-dir",
            str(software),
            "--product",
            "splunk",
        ]
    )
    assert missing.returncode == 0, missing.stderr
    missing_items = json.loads(missing.stdout)["data"]["items"]
    assert missing_items[0]["filename"] == arm
    assert missing_items[0]["status"] == "missing"
    (software / arm).write_bytes(b"dummy")
    agent = run_spa(
        [
            "--agent",
            "software",
            "list",
            "--architecture",
            "arm64",
            "--software-dir",
            str(software),
            "--product",
            "splunk",
        ]
    )
    assert agent.returncode == 0, agent.stderr
    items = json.loads(agent.stdout)["data"]["items"]
    assert items == [
        {
            "kind": "ga",
            "version": "10.6.2.5",
            "build": "b07ce3b48d58",
            "product": "splunk",
            "architecture": "arm64",
            "filename": arm,
            "status": "present",
        }
    ]
    assert not any(row.get("status") == "missing" for row in items)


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

    def __init__(self, responses, default=None):
        self.responses = dict(responses)
        self.default = default
        self.calls = []

    def request(self, method, url, headers=None, dest=None):
        from spa.software import HeadResult

        self.calls.append((method, url, headers, dest))
        value = self.responses.get((method, url), self.responses.get(url))
        if value is None:
            value = self.default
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
        elif value is None:
            raise AssertionError("no fake response for %s %s" % (method, url))
        else:
            raise AssertionError("no fake response for %s %s" % (method, url))
        if dest is not None and body:
            Path(dest).write_bytes(body)
        return result


_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "splunk_download"
_PUBLIC_ENTERPRISE = "https://www.splunk.com/en_us/download/splunk-enterprise.html"
_PUBLIC_PREVIOUS = "https://www.splunk.com/en_us/download/previous-releases.html"


def _fixture_html(name):
    return (_FIXTURES / name).read_bytes()


def _public_http(overrides=None, default=None):
    responses = {
        _PUBLIC_ENTERPRISE: {
            "status": 200,
            "body": _fixture_html("splunk-enterprise.html"),
        },
        _PUBLIC_PREVIOUS: {
            "status": 200,
            "body": _fixture_html("previous-releases.html"),
        },
    }
    if overrides:
        responses.update(overrides)
    return FakeHttp(responses, default=default)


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


def _register_config(
    *,
    provider="external",
    version="10.6.2.5",
    build="b07ce3b48d58",
    channel="ga",
    host_download=False,
    host_version=None,
    architecture="amd64",
):
    if provider == "aws":
        provider_yaml = "terraform:\n  aws:\n    region: eu-central-1\n"
    elif provider == "ccm":
        provider_yaml = "ccm:\n  instance_type: t3a.medium\n"
    else:
        provider_yaml = "external: {}\n"
    host = "  - name: idx1\n    roles: [indexer]\n"
    if host_version:
        host = (
            "  - name: idx1\n    roles: [indexer]\n    splunk_version: %s\n"
            % host_version
        )
    build_line = "  splunk_build: %s\n" % build if build else ""
    arch_line = "  splunk_architecture: %s\n" % architecture if architecture else ""
    channel_line = "  splunk_channel: %s\n" % channel if channel else ""
    return (
        "plugin: splunk-platform-automator\n"
        "schema_version: 1\n"
        "%s"
        "splunk_defaults:\n"
        '  splunk_admin_password: "x"\n'
        "  splunk_version: %s\n"
        "%s"
        "%s"
        "%s"
        "  splunk_download:\n"
        "    splunk: %s\n"
        "    splunkforwarder: false\n"
        "splunk_hosts:\n"
        "%s"
        % (
            provider_yaml,
            version,
            build_line,
            arch_line,
            channel_line,
            "true" if host_download else "false",
            host,
        )
    )


def test_software_register_in_window_upserts_catalog(tmp_path):
    """In-window GA upserts catalog version+build and unsets existing splunk_build."""
    import yaml

    dest, software, env = _software_env(tmp_path)
    (dest / "config" / "splunk_config.yml").write_text(
        _register_config(version="9.4.0", build="aaaaaaaaaaaa"),
        encoding="utf-8",
    )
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
    assert "architecture: amd64" in catalog
    assert "filename" not in catalog
    assert "http" not in catalog
    assert "url" not in catalog
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert "splunk_build" not in defaults
    assert "splunk_channel" not in defaults
    assert defaults["splunk_version"] == "9.4.0"
    assert "splunk_defaults.splunk_build" in (data.get("unset") or [])
    assert "splunk_defaults.splunk_channel" in (data.get("unset") or [])
    assert "splunk_defaults.splunk_build" not in (data.get("pinned") or [])
    assert _TERMS_URL not in result.stdout


def test_software_register_older_ga_pins_config(tmp_path, monkeypatch):
    """Older than latest major-1 pins splunk_version, unsets splunk_build, skips catalog."""
    import yaml

    dest, software, env = _software_env(tmp_path, _CATALOG)
    (dest / "config" / "splunk_config.yml").write_text(
        _register_config(
            version="10.6.2.5",
            build="b07ce3b48d58",
            architecture="",
            channel="daily",
        ),
        encoding="utf-8",
    )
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
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_version"] == "8.2.11"
    assert "splunk_build" not in defaults
    assert "splunk_architecture" not in defaults
    assert "splunk_channel" not in defaults
    assert data["pinned"] == ["splunk_defaults.splunk_version"]
    assert "splunk_defaults.splunk_build" in (data.get("unset") or [])
    assert "splunk_defaults.splunk_channel" in (data.get("unset") or [])

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    extra_env = dict(env)
    extra_env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    extras = run_spa_inprocess(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "8.2.11",
            "--build",
            "abcdef012345",
            "--architecture",
            "arm64",
            "--channel",
            "ga",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=extra_env,
    )
    assert extras.returncode == 0, extras.stderr
    extra_data = json.loads(extras.stdout)["data"]
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_architecture"] == "arm64"
    assert defaults["splunk_channel"] == "ga"
    assert "splunk_defaults.splunk_architecture" in extra_data["pinned"]
    assert "splunk_defaults.splunk_channel" in extra_data["pinned"]
    assert _FETCHER_FAKE not in extras.stdout + extras.stderr


def test_software_register_archive_pins_install_identity(tmp_path, monkeypatch):
    """ARCHIVE GA pins version only; beta/daily also pin channel, architecture, and build."""
    import yaml

    from spa.software import ga_download_url, register_software

    dest, software, env = _software_env(tmp_path, _CATALOG)
    (dest / "config" / "splunk_config.yml").write_text(
        _register_config(
            version="9.4.0",
            build="aaaaaaaaaaaa",
            architecture="",
            channel="",
        ),
        encoding="utf-8",
    )
    data = register_software(
        software,
        archive=_GA_ENTERPRISE,
        config_path=dest / "config" / "splunk_config.yml",
        spa_home=PROJECT_ROOT,
        http=FakeHttp({}),
    )
    assert data["version"] == "10.6.2.5"
    assert data["build"] == "b07ce3b48d58"
    assert data["channel"] == "ga"
    assert data["architecture"] == "amd64"
    catalog = (software / "splunk-software.yml").read_text(encoding="utf-8")
    assert "10.6.2.5" in catalog
    assert "b07ce3b48d58" in catalog
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_version"] == "10.6.2.5"
    assert "splunk_build" not in defaults
    assert "splunk_architecture" not in defaults
    assert "splunk_channel" not in defaults
    assert data["pinned"] == ["splunk_defaults.splunk_version"]
    assert "splunk_defaults.splunk_build" not in (data.get("pinned") or [])
    assert "splunk_defaults.splunk_build" in (data.get("unset") or [])

    daily_name = "splunk-10.4.7-b44d456358bf-linux-amd64.tgz"
    daily_cdn = ga_download_url("splunk", "10.4.7", "b44d456358bf", "amd64")
    daily = register_software(
        software,
        archive=daily_name,
        config_path=dest / "config" / "splunk_config.yml",
        spa_home=PROJECT_ROOT,
        http=FakeHttp({("HEAD", daily_cdn): {"status": 404, "body": b""}}),
    )
    assert daily["channel"] == "daily"
    assert daily["version"] == "10.4.7"
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_channel"] == "daily"
    assert defaults["splunk_version"] == "10.4.7"
    assert defaults["splunk_build"] == "b44d456358bf"
    catalog = (software / "splunk-software.yml").read_text(encoding="utf-8")
    assert "10.4.7" not in catalog

    ga_after_daily = register_software(
        software,
        archive=_GA_ENTERPRISE,
        config_path=dest / "config" / "splunk_config.yml",
        spa_home=PROJECT_ROOT,
        http=FakeHttp({}),
    )
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_version"] == "10.6.2.5"
    assert "splunk_channel" not in defaults
    assert "splunk_build" not in defaults
    assert "splunk_defaults.splunk_channel" in (ga_after_daily.get("unset") or [])

    beta_name = "splunkbeta-10.10.0.0-3cb10ea87088-linux-arm64.tgz"
    beta = register_software(
        software,
        archive=beta_name,
        config_path=dest / "config" / "splunk_config.yml",
        spa_home=PROJECT_ROOT,
        http=FakeHttp({}),
    )
    assert beta["channel"] == "beta"
    assert beta["architecture"] == "arm64"
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_channel"] == "beta"
    assert defaults["splunk_architecture"] == "arm64"
    assert defaults["splunk_version"] == "10.10.0.0"

    monkeypatch.setattr("spa.software._UrllibHttp", lambda: FakeHttp({}))
    cli = run_spa_inprocess(
        [
            "--agent",
            "software",
            "register",
            _GA_ENTERPRISE,
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert cli.returncode == 0, cli.stderr
    body = json.loads(cli.stdout)
    assert body["ok"] is True
    assert body["data"]["version"] == "10.6.2.5"

    rejected = run_spa(
        [
            "--agent",
            "software",
            "register",
            "not-a-tarball.tgz",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert rejected.returncode == 2, rejected.stdout
    assert "ARCHIVE" in json.loads(rejected.stdout)["error"]

    conflict = run_spa(
        [
            "--agent",
            "software",
            "register",
            _GA_ENTERPRISE,
            "--version",
            "10.6.2.5",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert conflict.returncode == 2, conflict.stdout
    assert "--version" in json.loads(conflict.stdout)["error"]


def test_software_register_latest_sets_version_and_unsets_build(tmp_path, monkeypatch):
    """register --version latest resets to GA default: set latest, unset build, and clear channel pin."""
    import yaml

    from spa.software import catalog_path

    _block_network(monkeypatch)
    dest, software, env = _software_env(tmp_path, _CATALOG)
    (dest / "config" / "splunk_config.yml").write_text(
        _register_config(channel="beta", host_version="9.4.0"),
        encoding="utf-8",
    )
    before_catalog = catalog_path(software).read_bytes()
    result = run_spa_inprocess(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "latest",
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
    assert data["version"] == "latest"
    assert "build" not in data or data.get("build") in (None, "")
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_version"] == "latest"
    assert "splunk_build" not in defaults
    assert "splunk_channel" not in defaults
    assert data["channel"] == "ga"
    assert "splunk_defaults.splunk_channel" in (data.get("unset") or [])
    assert loaded["splunk_hosts"][0]["splunk_version"] == "9.4.0"
    assert catalog_path(software).read_bytes() == before_catalog
    blob = result.stdout + result.stderr
    assert '"channel":"ga"' in blob
    assert '"splunk_channel":"beta"' not in blob
    assert "9.4.0" in blob or "idx1" in blob
    assert _FETCHER_FAKE not in blob
    assert _TERMS_URL not in result.stdout


def test_software_register_latest_keeps_build_when_edit_fails(tmp_path, monkeypatch):
    """A failed latest edit leaves splunk_build and splunk_version unchanged."""
    from spa.config_edit import ConfigEditError

    dest, software, env = _software_env(tmp_path, _CATALOG)
    config_path = dest / "config" / "splunk_config.yml"
    config_path.write_text(
        _register_config(version="10.6.2.5", build="b07ce3b48d58"),
        encoding="utf-8",
    )
    before = config_path.read_bytes()
    original = __import__("spa.config_edit", fromlist=["_validate"])._validate

    def _reject_latest(temp_path, spa_home, before_path=None):
        text = Path(temp_path).read_text(encoding="utf-8")
        if "latest" in text:
            raise ConfigEditError("schema rejected latest")
        return original(temp_path, spa_home, before_path=before_path)

    monkeypatch.setattr("spa.config_edit._validate", _reject_latest)
    result = run_spa_inprocess(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "latest",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 1, result.stderr
    assert "schema rejected latest" in (result.stdout + result.stderr)
    assert config_path.read_bytes() == before


def test_software_register_latest_channel_sets_splunk_channel(tmp_path, monkeypatch):
    """register --version latest --channel daily sets splunk_channel and unsets splunk_build."""
    import yaml

    _block_network(monkeypatch)
    dest, software, env = _software_env(tmp_path, _CATALOG)
    (dest / "config" / "splunk_config.yml").write_text(
        _register_config(channel="ga", build="b07ce3b48d58"),
        encoding="utf-8",
    )
    env = dict(env)
    env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    result = run_spa_inprocess(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "latest",
            "--channel",
            "daily",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 0, result.stderr
    loaded = yaml.safe_load((dest / "config" / "splunk_config.yml").read_text(encoding="utf-8"))
    defaults = loaded["splunk_defaults"]
    assert defaults["splunk_version"] == "latest"
    assert defaults["splunk_channel"] == "daily"
    assert "splunk_build" not in defaults
    blob = result.stdout + result.stderr
    assert _FETCHER_FAKE not in blob
    assert "fetcher.example.invalid" not in blob


def test_software_register_latest_rejects_build():
    """--build with --version latest is usage 2."""
    human = run_spa_inprocess(
        [
            "--no-agent",
            "software",
            "register",
            "--version",
            "latest",
            "--build",
            "b07ce3b48d58",
            "--yes",
        ]
    )
    assert human.returncode == 2, human.stderr
    assert "latest" in human.stderr
    assert "--build" in human.stderr
    agent = run_spa_inprocess(
        [
            "--agent",
            "software",
            "register",
            "--version",
            "latest",
            "--build",
            "b07ce3b48d58",
            "--yes",
        ]
    )
    assert agent.returncode == 2, agent.stdout
    body = json.loads(agent.stdout)
    assert body["ok"] is False
    assert "data" not in body
    assert "latest" in body["error"]
    assert "--build" in body["error"]


@pytest.mark.parametrize(
    "provider,version,build,channel,expect_hint",
    [
        ("aws", "latest", None, None, False),
        ("ccm", "latest", None, None, False),
        ("aws", "8.2.11", "abcdef012345", "beta", True),
    ],
)
def test_software_register_download_hint(
    tmp_path, monkeypatch, provider, version, build, channel, expect_hint
):
    """AWS beta pin + host download hints to disable download; GA without --channel resets channel; CCM with fetcher does not hint."""
    from spa.software import disable_host_download_hint, install_unavailable

    _block_network(monkeypatch)
    dest, software, env = _software_env(tmp_path, _CATALOG)
    (dest / "config" / "splunk_config.yml").write_text(
        _register_config(provider=provider, channel="beta", host_download=True),
        encoding="utf-8",
    )
    env = dict(env)
    if provider == "ccm" or channel:
        monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
        env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    argv = ["--agent", "software", "register", "--version", version]
    if build:
        argv.extend(["--build", build])
    if channel:
        argv.extend(["--channel", channel])
    argv.extend(["--software-dir", str(software), "--yes"])
    result = run_spa_inprocess(argv, extra_env=env)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    data = payload["data"]
    assert data["destination"] == "config"
    notes = data.get("notes") or []
    nxt = data.get("next") or []
    hint = disable_host_download_hint("splunk")
    expected = install_unavailable(
        "splunk",
        version,
        "amd64",
        cause="nonga-host-download-not-ccm",
        channel="beta",
        provider=provider,
    )
    if expect_hint:
        assert expected in notes
        assert hint in " ".join(str(note) for note in notes)
        assert nxt
        assert hint in json.dumps(nxt)
        human = run_spa_inprocess(["--no-agent"] + argv[1:], extra_env=env)
        assert human.returncode == 0, human.stderr
        assert "Note:" in human.stderr
        assert hint in human.stderr
    else:
        assert expected not in notes
        assert hint not in " ".join(str(note) for note in notes)
        assert hint not in json.dumps(nxt)
        assert not notes
        assert not nxt
    assert _FETCHER_FAKE not in result.stdout + result.stderr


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
    assert "spa config set splunk_defaults.splunk_download.splunk false" in err
    forbidden = validate_ga_head(
        "splunk",
        "10.6.2.5",
        "b07ce3b48d58",
        "amd64",
        http=FakeHttp({url: HeadResult(status=403, url=url, headers={})}),
    )
    assert forbidden is not None
    assert "not available to download" in forbidden
    assert "spa config set splunk_defaults.splunk_download.splunk false" in forbidden
    uf = ga_download_url("splunkforwarder", "10.6.2.5", "b07ce3b48d58", "amd64")
    assert "/products/universalforwarder/" in uf
    assert uf.endswith("splunkforwarder-10.6.2.5-b07ce3b48d58-linux-amd64.tgz")
    arm_url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "arm64")
    arm = validate_ga_head(
        "splunk",
        "10.6.2.5",
        "b07ce3b48d58",
        "arm64",
        http=FakeHttp({("HEAD", arm_url): HeadResult(status=404, url=arm_url, headers={})}),
    )
    assert arm is not None
    assert "arm64" in arm
    assert "not available to download" in arm
    assert "spa config set splunk_defaults.splunk_download.splunk false" in arm
    arm_ok = validate_ga_head(
        "splunk",
        "10.6.2.5",
        "b07ce3b48d58",
        "arm64",
        http=FakeHttp(
            {("HEAD", arm_url): HeadResult(status=200, url=arm_url, headers={})}
        ),
    )
    assert arm_ok is None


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
    from spa.software import HTTP_USER_AGENT, download, ga_download_url, package_filename

    filename = package_filename("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    payload = b"exact-tarball-bytes"
    dest = tmp_path / filename
    http = FakeHttp({url: {"status": 200, "body": payload}})
    download(url, dest, http=http)
    assert dest.is_file()
    assert dest.name == filename
    assert dest.read_bytes() == payload
    assert HTTP_USER_AGENT.startswith("curl/")
    assert any(
        (headers or {}).get("User-Agent") == HTTP_USER_AGENT
        for _method, _url, headers, _dest in http.calls
    )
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
_FETCHER_SURFACE = ("--channel", "--source")
_FETCHER_MISS = {"status": 404, "body": b"No builds found for those parameters"}


def _fetcher_queries(http):
    from urllib.parse import parse_qs, urlparse

    queries = []
    for _method, url, *_rest in http.calls:
        if "/fetch_build?" not in url:
            continue
        queries.append(parse_qs(urlparse(url).query))
    return queries


def _ga_fetch_url(version=None, product="splunk"):
    from spa.software import _fetch_build_query

    return "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query(product, "ga", "amd64", version),
    )


def _ga_artifact(version, build, product="splunk"):
    from spa.software import package_filename

    return "https://cdn.example.invalid/%s" % package_filename(
        product, version, build, "amd64"
    )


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
            ("HEAD", cdn): {"status": 200, "body": b""},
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
    """SPA_FETCHER_URL unset keeps refresh and search --channel; download/register omit --channel/--source."""
    from spa.completion import complete

    _block_network(monkeypatch)
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)

    unset_schema = run_spa_inprocess(["agent", "schema"])
    assert unset_schema.returncode == 0, unset_schema.stderr
    unset_body = json.loads(unset_schema.stdout)
    unset_names = {row["name"] for row in unset_body["data"]["commands"]}
    assert "software refresh" in unset_names
    unset_by_name = {row["name"]: row for row in unset_body["data"]["commands"]}
    refresh_yes = next(
        flag
        for flag in unset_by_name["software refresh"]["flags"]
        if flag["long"] == "--yes"
    )
    assert "Splunk General Terms" in refresh_yes["help"]
    for command in ("software register", "software download"):
        flags = {flag["long"] for flag in unset_by_name[command].get("flags") or []}
        assert "--channel" not in flags
        assert "--source" not in flags
    search_flags = {
        flag["long"] for flag in unset_by_name["software search"].get("flags") or []
    }
    assert "--channel" in search_flags
    assert "--downloaded" in search_flags
    assert "--source" not in search_flags
    unset_help = run_spa_inprocess(["--no-agent", "software", "--help"])
    assert unset_help.returncode == 0, unset_help.stderr
    assert "refresh" in unset_help.stdout
    for token in _FETCHER_SURFACE:
        assert token not in unset_help.stdout
    register_help = run_spa_inprocess(["--no-agent", "software", "register", "--help"])
    assert "--channel" not in register_help.stdout
    assert "--source" not in register_help.stdout
    search_help = run_spa_inprocess(["--no-agent", "software", "search", "--help"])
    assert "--channel" in search_help.stdout
    assert "--downloaded" in search_help.stdout
    unset_actions = complete(["spa", "software", ""], 2)
    assert "refresh" in unset_actions
    unset_flags = complete(["spa", "software", "download", "--"], 3)
    assert "--channel" not in unset_flags
    assert "--source" not in unset_flags
    search_complete = complete(["spa", "software", "search", "--"], 3)
    assert "--channel" in search_complete
    assert "--downloaded" in search_complete
    assert "--source" not in search_complete

    unconfirmed = run_spa_inprocess(["--no-agent", "software", "refresh"])
    assert unconfirmed.returncode == 2
    assert "invalid choice" not in unconfirmed.stderr
    assert "-y/--yes" in unconfirmed.stderr
    channel = run_spa_inprocess(
        ["--no-agent", "software", "download", "--channel", "beta", "--yes"]
    )
    assert channel.returncode == 2
    daily = run_spa_inprocess(
        ["--no-agent", "software", "search", "--channel", "daily"]
    )
    assert daily.returncode == 2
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
    """Public-list refresh prunes unreferenced old majors; unreadable env skips pruning."""
    from spa.software import read_catalog, refresh_catalog

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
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
    http = _public_http()
    result = refresh_catalog(software, http=http)
    versions = [row["version"] for row in read_catalog(software)["versions"]]
    assert "10.6.2.5" in versions
    assert "9.4.1" in versions
    assert "9.4.0" not in versions
    assert "8.2.11" in versions
    assert "7.3.0" not in versions
    kept = " ".join(result.get("kept_referenced") or [])
    assert "8.2.11" in kept
    called = [url for _method, url, *_rest in http.calls]
    assert all("fetch_build" not in url for url in called)
    assert not any(url.endswith(".tgz") for url in called)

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
    skipped = refresh_catalog(software, http=_public_http())
    skipped_versions = [row["version"] for row in read_catalog(software)["versions"]]
    assert "8.2.11" in skipped_versions
    assert "7.3.0" in skipped_versions
    warning = " ".join(skipped.get("warnings") or [])
    assert "broken" in warning


def test_refresh_catalog_stores_listed_architecture(tmp_path):
    """refresh writes architecture from listed Enterprise data-filename rows."""
    from spa.software import read_catalog, refresh_catalog

    software = tmp_path / "Software"
    software.mkdir()
    refresh_catalog(software, http=_public_http())
    rows = read_catalog(software)["versions"]
    latest = next(row for row in rows if row["version"] == "10.6.2.5")
    assert latest["build"] == "b07ce3b48d58"
    assert latest["architecture"] == "amd64"
    text = (software / "splunk-software.yml").read_text(encoding="utf-8")
    assert "architecture: amd64" in text
    encoded = json.dumps(read_catalog(software))
    assert "filename" not in encoded
    assert "http" not in encoded
    assert "url" not in encoded


def test_refresh_catalog_keeps_extra_architecture_for_listed_version(tmp_path):
    """Refresh keeps an extra architecture for a version that is still on the public list."""
    from spa.software import read_catalog, refresh_catalog

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\nversions:\n"
        '  - version: "10.6.2.5"\n    build: b07ce3b48d58\n    architecture: arm64\n',
        encoding="utf-8",
    )
    refresh_catalog(software, http=_public_http())
    rows = read_catalog(software)["versions"]
    latest = [row for row in rows if row["version"] == "10.6.2.5"]
    assert {
        "version": "10.6.2.5",
        "build": "b07ce3b48d58",
        "architecture": "amd64",
    } in latest
    assert {
        "version": "10.6.2.5",
        "build": "b07ce3b48d58",
        "architecture": "arm64",
    } in latest


def test_refresh_catalog_keeps_window_ga_and_drops_unreleased(tmp_path, monkeypatch):
    """Refresh writes the public current + previous-major window; drops in-window rows not on the list."""
    from spa.software import read_catalog, refresh_catalog

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\nversions:\n"
        '  - version: "10.10.0.0"\n    build: 84872d280838\n',
        encoding="utf-8",
    )
    http = _public_http()
    result = refresh_catalog(software, http=http)
    catalog = read_catalog(software)
    versions = [row["version"] for row in catalog["versions"]]
    encoded = json.dumps(catalog)
    assert "10.6.2.5" in versions
    assert "10.6.1.1" in versions
    assert "9.4.1" in versions
    assert "10.10.0.0" not in versions
    assert result["version"] == "10.6.2.5"
    assert result["build"] == "b07ce3b48d58"
    assert result["count"] == len(versions)
    assert "filename" not in encoded
    assert "http" not in encoded
    assert "url" not in encoded
    called = [url for _method, url, *_rest in http.calls]
    assert _PUBLIC_ENTERPRISE in called
    assert _PUBLIC_PREVIOUS in called
    assert all("fetch_build" not in url for url in called)
    assert _FETCHER_FAKE not in "".join(called)
    assert not any(url.endswith(".tgz") for url in called)
    from spa.software import HTTP_USER_AGENT

    assert HTTP_USER_AGENT.startswith("curl/")
    assert any(
        (headers or {}).get("User-Agent") == HTTP_USER_AGENT
        for _method, _url, headers, _dest in http.calls
    )


def test_refresh_degraded_history_keeps_in_window_rows(tmp_path, monkeypatch):
    """Previous-releases 403 merges current latest and keeps every existing in-window row."""
    from spa.software import read_catalog, refresh_catalog

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\nversions:\n"
        '  - version: "10.6.1.1"\n    build: b2ae2962645c\n'
        '  - version: "10.4.6"\n    build: 9074c80013a8\n',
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
        "  splunk_version: 10.6.1.1\n"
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
    http = _public_http({_PUBLIC_PREVIOUS: {"status": 403, "body": b"denied"}})
    result = refresh_catalog(software, http=http)
    versions = [row["version"] for row in read_catalog(software)["versions"]]
    assert "10.6.2.5" in versions
    assert "10.6.1.1" in versions
    assert "10.4.6" in versions
    assert result["version"] == "10.6.2.5"
    assert result["build"] == "b07ce3b48d58"
    notes = result.get("notes") or []
    assert "history unavailable; merged current latest only" in notes
    called = [url for _method, url, *_rest in http.calls]
    assert _PUBLIC_PREVIOUS in called
    assert not any(url.endswith(".tgz") for url in called)


def test_refresh_main_page_unreachable_leaves_catalog_untouched(tmp_path, monkeypatch):
    """Main Enterprise page unreachable is exit 1 and the catalog file is byte-identical."""
    from spa.software import SoftwareError, catalog_path, refresh_catalog

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    software = tmp_path / "Software"
    software.mkdir()
    original = (
        "schema_version: 1\nupdated: \"2026-12-03T18:00:00+01:00\"\nversions:\n"
        '  - version: "10.6.2.5"\n    build: b07ce3b48d58\n'
    )
    path = catalog_path(software)
    path.write_text(original, encoding="utf-8")
    before = path.read_bytes()
    http = _public_http(
        {_PUBLIC_ENTERPRISE: OSError("network down")},
        default=OSError("network down"),
    )
    with pytest.raises(SoftwareError) as caught:
        refresh_catalog(software, http=http)
    assert "splunk.com unreachable" in str(caught.value)
    assert path.read_bytes() == before


def test_empty_history_page_merges_and_search_notes(tmp_path, monkeypatch):
    """A 200 previous-releases page with no linux tgz rows merges and search reports it."""
    from spa.software import HISTORY_MERGE_NOTE, HISTORY_UNAVAILABLE_NOTE, read_catalog, refresh_catalog, search_software

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-empty"))
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        "schema_version: 1\nversions:\n"
        '  - version: "10.6.1.1"\n    build: b2ae2962645c\n',
        encoding="utf-8",
    )
    http = _public_http({_PUBLIC_PREVIOUS: {"status": 200, "body": b"<html>challenge</html>"}})
    result = refresh_catalog(software, http=http)
    versions = [row["version"] for row in read_catalog(software)["versions"]]
    assert "10.6.2.5" in versions
    assert "10.6.1.1" in versions
    assert HISTORY_MERGE_NOTE in (result.get("notes") or [])
    found = search_software(software, version="10.6", http=http)
    assert HISTORY_UNAVAILABLE_NOTE in (found.get("notes") or [])
    assert any(row["version"] == "10.6.2.5" for row in found["items"])


def test_empty_enterprise_page_falls_back_like_unreachable(tmp_path, monkeypatch):
    """A 200 Enterprise page with no linux tgz rows uses catalog ∪ disk, or exits 1."""
    from spa.software import UNREACHABLE_NOTE, SoftwareError, catalog_path, refresh_catalog, search_software

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-empty-current"))
    software = tmp_path / "Software"
    software.mkdir()
    original = (
        "schema_version: 1\nversions:\n"
        '  - version: "10.6.2.5"\n    build: b07ce3b48d58\n'
    )
    path = catalog_path(software)
    path.write_text(original, encoding="utf-8")
    before = path.read_bytes()
    empty = {"status": 200, "body": b"<html>no downloads</html>"}
    http = _public_http({_PUBLIC_ENTERPRISE: empty})
    found = search_software(software, http=http)
    assert UNREACHABLE_NOTE in (found.get("notes") or [])
    assert found["items"]
    assert all(row["source"] in ("catalog", "disk") for row in found["items"])
    assert any(row["version"] == "10.6.2.5" for row in found["items"])
    with pytest.raises(SoftwareError) as caught:
        refresh_catalog(software, http=_public_http({_PUBLIC_ENTERPRISE: empty}))
    assert "splunk.com unreachable" in str(caught.value)
    assert path.read_bytes() == before
    bare = tmp_path / "empty-software"
    bare.mkdir()
    with pytest.raises(SoftwareError) as empty_caught:
        search_software(bare, http=_public_http({_PUBLIC_ENTERPRISE: empty}))
    assert "splunk.com unreachable" in str(empty_caught.value)


def test_search_asks_fetcher_for_latest_ga_beta_and_daily(tmp_path, monkeypatch):
    """GA search lists splunk.com; beta/daily still use the fetcher when SPA_FETCHER_URL is set."""
    from spa.software import _fetch_build_query, search_software

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    beta_name = "splunkbeta-10.10.0.0-3cb10ea87088-linux-amd64.tgz"
    daily_name = "splunk-10.10.0.0-3cb10ea87088-linux-amd64.tgz"
    http = _public_http(
        {
            "%s/fetch_build?%s"
            % (_FETCHER_FAKE, _fetch_build_query("splunk", "beta", "amd64")): {
                "status": 200,
                "body": ("https://artifact.example.invalid/%s" % beta_name).encode(),
            },
            "%s/fetch_build?%s"
            % (_FETCHER_FAKE, _fetch_build_query("splunk", "daily", "amd64")): {
                "status": 200,
                "body": ("https://artifact.example.invalid/%s" % daily_name).encode(),
            },
        }
    )
    ga = search_software(software, product="splunk", version="latest", http=http)
    assert ga["version"] == "10.6.2.5"
    assert ga["build"] == "b07ce3b48d58"
    assert "url" not in ga
    assert all("fetch_build" not in url for _method, url, *_rest in http.calls)
    beta = search_software(software, product="splunk", channel="beta", http=http)
    assert beta["filename"] == beta_name
    assert (beta.get("url") or "").startswith("http") is False
    daily = search_software(software, product="splunk", channel="daily", http=http)
    assert daily["version"] == "10.10.0.0"
    assert daily["filename"] == daily_name
    daily_q = _fetcher_queries(http)[-1]
    assert daily_q.get("product") == ["splunk"]
    assert daily_q.get("branch") == ["develop"]
    assert "version" not in daily_q
    beta_q = _fetcher_queries(http)[0]
    assert beta_q.get("product") == ["splunkbeta"]
    assert "branch" not in beta_q


def test_daily_search_maps_series_to_fetcher_branch(tmp_path, monkeypatch):
    """daily --version 10.8/10.6.x ask sustain/splunk-M.N once; latest is develop; 9.4.1 sends version=."""
    from spa.software import search_software

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    daily_name = "splunk-10.8.0-aabbccddeeff-linux-amd64.tgz"
    artifact = "https://artifact.example.invalid/package/%s" % daily_name

    def _search(version=None):
        http = FakeHttp(
            {},
            default={"status": 200, "body": artifact.encode()},
        )
        data = search_software(
            software,
            product="splunk",
            channel="daily",
            version=version,
            http=http,
        )
        queries = _fetcher_queries(http)
        assert len(http.calls) == 1
        assert len(queries) == 1
        return queries[0], data, http

    latest_q, latest, _http = _search(None)
    assert latest_q.get("product") == ["splunk"]
    assert latest_q.get("branch") == ["develop"]
    assert "version" not in latest_q
    assert latest_q.get("unreleased") == ["on"]
    assert latest_q.get("product") != ["splunkbeta"]

    q108, data_108, _http = _search("10.8")
    assert q108.get("product") == ["splunk"]
    assert q108.get("branch") == ["sustain/splunk-10.8"]
    assert "version" not in q108
    assert q108.get("unreleased") == ["on"]
    assert q108.get("product") != ["splunkbeta"]

    q106, _data_106, _http = _search("10.6")
    q106x, _data_106x, _http = _search("10.6.x")
    assert q106 == q106x
    assert q106.get("branch") == ["sustain/splunk-10.6"]
    assert "version" not in q106

    qpin, pin, _http = _search("9.4.1")
    assert qpin.get("product") == ["splunk"]
    assert qpin.get("version") == ["9.4.1"]
    assert "branch" not in qpin
    assert qpin.get("unreleased") == ["on"]

    _dest, software_cli, env = _software_env(tmp_path / "cli")
    env = dict(env)
    env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    http_cli = FakeHttp({}, default={"status": 200, "body": artifact.encode()})
    monkeypatch.setattr("spa.software._UrllibHttp", lambda: http_cli)
    human = run_spa_inprocess(
        [
            "--no-agent",
            "software",
            "search",
            "--channel",
            "daily",
            "--version",
            "10.8",
            "--product",
            "splunk",
            "--software-dir",
            str(software_cli),
        ],
        extra_env=env,
    )
    agent = run_spa_inprocess(
        [
            "--agent",
            "software",
            "search",
            "--channel",
            "daily",
            "--version",
            "10.8",
            "--product",
            "splunk",
            "--software-dir",
            str(software_cli),
        ],
        extra_env=env,
    )
    assert human.returncode == 0, human.stderr
    assert agent.returncode == 0, agent.stderr
    agent_body = json.loads(agent.stdout)
    blobs = [
        json.dumps(latest),
        json.dumps(data_108),
        json.dumps(pin),
        json.dumps(agent_body),
        human.stdout,
        agent.stdout,
        human.stderr,
        agent.stderr,
    ]
    for blob in blobs:
        assert "artifact.example.invalid" not in blob
        assert "artifact_url" not in blob
        assert _FETCHER_FAKE not in blob
    assert daily_name in human.stdout
    assert agent_body["data"]["filename"] == daily_name
    cli_queries = _fetcher_queries(http_cli)
    assert len(cli_queries) == 2
    for query in cli_queries:
        assert query.get("product") == ["splunk"]
        assert query.get("branch") == ["sustain/splunk-10.8"]
        assert "version" not in query


def test_daily_download_pin_omits_version_on_fetcher_lookup(tmp_path, monkeypatch):
    """Daily --version and --build send sha only; the fetcher 404s when version= is AND-ed."""
    from spa.software import _fetch_build_query, download_software, package_filename

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    filename = package_filename(
        "splunk", "10.4.7", "b44d456358bf", "amd64", channel="daily"
    )
    artifact = "https://artifact.example.invalid/%s" % filename
    lookup = "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query("splunk", "daily", "amd64", "10.4.7", "b44d456358bf"),
    )
    http = FakeHttp(
        {
            lookup: {"status": 200, "body": artifact.encode()},
            ("GET", artifact): {"status": 200, "body": b"daily-pin"},
        }
    )
    data = download_software(
        software,
        product="splunk",
        architecture="amd64",
        version="10.4.7",
        build="b44d456358bf",
        channel="daily",
        http=http,
    )
    queries = _fetcher_queries(http)
    assert len(queries) == 1
    assert queries[0].get("sha") == ["b44d456358bf"]
    assert queries[0].get("unreleased") == ["on"]
    assert "version" not in queries[0]
    dest = software / "prerelease" / filename
    assert dest.is_file()
    assert dest.read_bytes() == b"daily-pin"
    assert data["items"][0]["filename"] == filename


def test_download_archive_picks_ga_cdn_or_daily(tmp_path, monkeypatch):
    """ARCHIVE: catalog or CDN HEAD → public GET; otherwise daily fetcher. No --channel."""
    from spa.software import (
        FETCHER_NO_BUILD,
        SoftwareError,
        _fetch_build_query,
        download_software,
        ga_download_url,
        package_filename,
    )

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(_CATALOG, encoding="utf-8")
    cdn = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    catalog_http = FakeHttp(
        {
            ("HEAD", cdn): {"status": 200, "body": b""},
            ("GET", cdn): {"status": 200, "body": b"from-catalog"},
        }
    )
    catalog = download_software(software, archive=_GA_ENTERPRISE, http=catalog_http)
    assert (software / _GA_ENTERPRISE).read_bytes() == b"from-catalog"
    assert catalog["items"][0]["channel"] == "ga"
    assert catalog["items"][0]["product"] == "splunk"
    assert all("fetch_build" not in url for _method, url, *_rest in catalog_http.calls)
    methods = [(call[0], call[1]) for call in catalog_http.calls]
    assert ("HEAD", cdn) in methods
    assert ("GET", cdn) in methods
    assert methods.index(("HEAD", cdn)) < methods.index(("GET", cdn))

    daily_name = package_filename(
        "splunk", "10.4.7", "b44d456358bf", "amd64", channel="daily"
    )
    daily_cdn = ga_download_url("splunk", "10.4.7", "b44d456358bf", "amd64")
    artifact = "https://artifact.example.invalid/%s" % daily_name
    lookup = "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query("splunk", "daily", "amd64", "10.4.7", "b44d456358bf"),
    )
    daily_http = FakeHttp(
        {
            ("HEAD", daily_cdn): {"status": 404, "body": b""},
            lookup: {"status": 200, "body": artifact.encode()},
            ("GET", artifact): {"status": 200, "body": b"from-daily"},
        }
    )
    daily = download_software(software, archive=daily_name, http=daily_http)
    dest = software / "prerelease" / daily_name
    assert dest.is_file()
    assert dest.read_bytes() == b"from-daily"
    assert daily["items"][0]["channel"] == "daily"
    queries = _fetcher_queries(daily_http)
    assert queries[0].get("sha") == ["b44d456358bf"]
    assert "version" not in queries[0]

    beta_name = "splunkbeta-10.10.0.0-3cb10ea87088-linux-amd64.tgz"
    beta_lookup = "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query("splunk", "beta", "amd64", "10.10.0.0", "3cb10ea87088"),
    )
    beta_artifact = "https://artifact.example.invalid/%s" % beta_name
    beta_http = FakeHttp(
        {
            beta_lookup: {"status": 200, "body": beta_artifact.encode()},
            ("GET", beta_artifact): {"status": 200, "body": b"from-beta"},
        }
    )
    beta = download_software(software, archive=beta_name, http=beta_http)
    assert (software / "prerelease" / beta_name).read_bytes() == b"from-beta"
    assert beta["items"][0]["channel"] == "beta"
    assert all(
        "download.splunk.com" not in url for _method, url, *_rest in beta_http.calls
    )

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    missing = tmp_path / "bare"
    missing.mkdir()
    with pytest.raises(SoftwareError) as caught:
        download_software(
            missing,
            archive=daily_name,
            http=FakeHttp({("HEAD", daily_cdn): {"status": 404, "body": b""}}),
        )
    assert "SPA_FETCHER_URL" in str(caught.value)
    assert FETCHER_NO_BUILD not in str(caught.value)


def test_download_archive_catalog_arm64_heads_then_not_public_or_daily(
    tmp_path, monkeypatch
):
    """ARCHIVE arm64 catalog identity HEADs the CDN; 404 is not-public or daily fallback, never GET."""
    from spa.software import (
        ARCHIVE_NOT_PUBLIC,
        SoftwareError,
        download_software,
        ga_download_url,
        package_filename,
        _fetch_build_query,
    )

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(_CATALOG, encoding="utf-8")
    arm_name = package_filename("splunk", "10.6.2.5", "b07ce3b48d58", "arm64")
    cdn = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "arm64")
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    missing = FakeHttp({("HEAD", cdn): {"status": 404, "body": b""}})
    with pytest.raises(SoftwareError) as caught:
        download_software(software, archive=arm_name, http=missing)
    assert str(caught.value) == ARCHIVE_NOT_PUBLIC % arm_name
    assert [("HEAD", cdn)] == [(call[0], call[1]) for call in missing.calls]

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    artifact = "https://artifact.example.invalid/%s" % arm_name
    lookup = "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query("splunk", "daily", "arm64", "10.6.2.5", "b07ce3b48d58"),
    )
    daily_http = FakeHttp(
        {
            ("HEAD", cdn): {"status": 404, "body": b""},
            lookup: {"status": 200, "body": artifact.encode()},
            ("GET", artifact): {"status": 200, "body": b"from-daily-arm"},
        }
    )
    daily = download_software(software, archive=arm_name, http=daily_http)
    dest = software / "prerelease" / arm_name
    assert dest.is_file()
    assert dest.read_bytes() == b"from-daily-arm"
    assert daily["items"][0]["channel"] == "daily"
    assert ("GET", cdn) not in [(call[0], call[1]) for call in daily_http.calls]


@pytest.mark.parametrize(
    "head_value",
    [{"status": 503, "body": b""}, OSError("timed out")],
)
def test_download_archive_catalog_head_error_does_not_fallback(
    tmp_path, monkeypatch, head_value
):
    """Catalog ARCHIVE HEAD 5xx or transport error surfaces; no fetcher and no GET."""
    from spa.software import SoftwareError, download_software, ga_download_url

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(_CATALOG, encoding="utf-8")
    cdn = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    http = FakeHttp({("HEAD", cdn): head_value})
    with pytest.raises(SoftwareError) as caught:
        download_software(software, archive=_GA_ENTERPRISE, http=http)
    message = str(caught.value)
    if isinstance(head_value, dict):
        assert "503" in message
    else:
        assert "timed out" in message
    assert [(call[0], call[1]) for call in http.calls] == [("HEAD", cdn)]
    assert not any("fetch_build" in (call[1] or "") for call in http.calls)


def test_nameless_download_architecture_arm64_heads_404(tmp_path, monkeypatch):
    """Nameless download --architecture arm64 HEADs the constructed CDN URL and does not GET."""
    from spa.software import SoftwareError, download_software, ga_download_url

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(_CATALOG, encoding="utf-8")
    cdn = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "arm64")
    http = FakeHttp({("HEAD", cdn): {"status": 404, "body": b""}})
    with pytest.raises(SoftwareError) as caught:
        download_software(
            software, product="splunk", architecture="arm64", http=http
        )
    assert "not available to download" in str(caught.value)
    assert "arm64" in str(caught.value)
    assert [(call[0], call[1]) for call in http.calls] == [("HEAD", cdn)]


def test_nameless_download_omitted_architecture_uses_env(tmp_path, monkeypatch):
    """Nameless download without --architecture HEADs the env splunk_architecture CDN URL."""
    from spa.software import ga_download_url

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    dest, software, env = _software_env(tmp_path, _CATALOG)
    (dest / "config" / "splunk_config.yml").write_text(
        _MIN_CONFIG.replace("splunk_architecture: amd64", "splunk_architecture: arm64"),
        encoding="utf-8",
    )
    arm_url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "arm64")
    amd_url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    http = FakeHttp({("HEAD", arm_url): {"status": 404, "body": b""}})
    monkeypatch.setattr("spa.software._UrllibHttp", lambda: http)
    result = run_spa_inprocess(
        [
            "--agent",
            "software",
            "download",
            "--product",
            "splunk",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 1, result.stdout
    error = json.loads(result.stdout)["error"]
    assert "arm64" in error
    assert "not available to download" in error
    methods = [(call[0], call[1]) for call in http.calls]
    assert ("HEAD", arm_url) in methods
    assert ("HEAD", amd_url) not in methods
    assert not any(call[0] == "GET" for call in http.calls)


def test_register_catalog_identity_makes_no_http_call(tmp_path):
    """register of a catalog identity not on disk makes no HTTP call and pins channel ga."""
    from spa.software import register_software

    dest, software, _env = _software_env(tmp_path, _CATALOG)
    http = FakeHttp({}, default=OSError("register must not call the network"))
    data = register_software(
        software,
        archive=_GA_ENTERPRISE,
        config_path=dest / "config" / "splunk_config.yml",
        spa_home=PROJECT_ROOT,
        http=http,
    )
    assert http.calls == []
    assert data["channel"] == "ga"
    assert data["version"] == "10.6.2.5"
    from spa.software import read_catalog

    catalog_rows = read_catalog(software)["versions"]
    assert catalog_rows == [
        {
            "version": "10.6.2.5",
            "build": "b07ce3b48d58",
            "architecture": "amd64",
        }
    ]


def test_software_download_archive_command(tmp_path, monkeypatch):
    """download ARCHIVE --yes uses the search basename; spa picks public GA."""
    from spa.software import ga_download_url

    _dest, software, env = _software_env(tmp_path, _CATALOG)
    url = ga_download_url("splunk", "10.6.2.5", "b07ce3b48d58", "amd64")
    monkeypatch.setattr(
        "spa.software._UrllibHttp",
        lambda: FakeHttp(
            {
                ("HEAD", url): {"status": 200, "body": b""},
                ("GET", url): {"status": 200, "body": b"cli-archive"},
            }
        ),
    )
    result = run_spa_inprocess(
        [
            "--agent",
            "software",
            "download",
            _GA_ENTERPRISE,
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["ok"] is True
    assert body["data"]["items"][0]["filename"] == _GA_ENTERPRISE
    assert (software / _GA_ENTERPRISE).read_bytes() == b"cli-archive"

    rejected = run_spa(
        [
            "--agent",
            "software",
            "download",
            "not-a-tarball.tgz",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert rejected.returncode == 2, rejected.stdout
    error = json.loads(rejected.stdout)
    assert error["ok"] is False
    assert "ARCHIVE" in error["error"]
    assert "spa software search" in error["error"]

    conflict = run_spa(
        [
            "--agent",
            "software",
            "download",
            _GA_ENTERPRISE,
            "--version",
            "10.6.2.5",
            "--software-dir",
            str(software),
            "--yes",
        ],
        extra_env=env,
    )
    assert conflict.returncode == 2, conflict.stdout
    assert "--version" in json.loads(conflict.stdout)["error"]


def test_public_download_fixtures_parse():
    """Captured splunk.com fixtures parse data-filename linux tgz rows."""
    from spa.software import parse_ga_download_html

    enterprise = parse_ga_download_html(
        _fixture_html("splunk-enterprise.html").decode("utf-8")
    )
    previous = parse_ga_download_html(
        _fixture_html("previous-releases.html").decode("utf-8")
    )
    assert any(
        row["version"] == "10.6.2.5"
        and row["build"] == "b07ce3b48d58"
        and row["product"] == "splunk"
        and row["filename"].endswith("-linux-amd64.tgz")
        for row in enterprise
    )
    previous_versions = {row["version"] for row in previous}
    assert "10.6.1.1" in previous_versions
    assert "9.4.1" in previous_versions
    assert all(row["filename"].endswith(".tgz") for row in enterprise + previous)


def test_search_version_prefix_lists_public_ga(tmp_path, monkeypatch):
    """search --version 10.6 (default ga) lists public 10.6.x only and never calls the fetcher."""
    from spa.software import search_software

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    software = tmp_path / "Software"
    software.mkdir()
    http = _public_http()
    defaulted = search_software(
        software, product="splunk", version="10.6", http=http
    )
    explicit = search_software(
        software, product="splunk", channel="ga", version="10.6", http=http
    )
    versions = [row["version"] for row in defaulted["items"]]
    assert versions == ["10.6.2.5", "10.6.1.1"]
    assert defaulted["items"] == explicit["items"]
    assert "version" not in defaulted
    for row in defaulted["items"]:
        assert row["build"]
        assert "url" not in row
        assert row["source"] == "splunk.com"
        assert row["channel"] == "ga"
    catalog_before = list(software.iterdir())
    assert catalog_before == []
    called = [url for _method, url, *_rest in http.calls]
    assert all("fetch_build" not in url for url in called)
    assert _FETCHER_FAKE not in "".join(called)
    assert _PUBLIC_ENTERPRISE in called
    assert _PUBLIC_PREVIOUS in called
    assert not any(url.endswith(".tgz") for url in called)
    from spa.software import HTTP_USER_AGENT

    assert HTTP_USER_AGENT.startswith("curl/")
    assert any(
        (headers or {}).get("User-Agent") == HTTP_USER_AGENT
        for _method, _url, headers, _dest in http.calls
    )


def test_search_previous_releases_403_keeps_current_latest(tmp_path):
    """Previous-releases 403 keeps the current-page latest and sets a note."""
    from spa.software import search_software

    software = tmp_path / "Software"
    software.mkdir()
    http = _public_http({_PUBLIC_PREVIOUS: {"status": 403, "body": b"denied"}})
    data = search_software(
        software, product="splunk", version="latest", http=http
    )
    assert data["version"] == "10.6.2.5"
    assert data["build"] == "b07ce3b48d58"
    notes = data.get("notes") or []
    assert notes
    assert any("historical" in str(note).lower() for note in notes)


def test_search_unmatched_prefix_is_empty_success(tmp_path):
    """A prefix that matches nothing returns empty items, no error, plus the history note."""
    from spa.software import search_software

    software = tmp_path / "Software"
    software.mkdir()
    http = _public_http({_PUBLIC_PREVIOUS: {"status": 403, "body": b"denied"}})
    data = search_software(
        software, product="splunk", version="8.1", http=http
    )
    assert data["items"] == []
    assert "version" not in data
    notes = data.get("notes") or []
    assert notes
    assert any("historical" in str(note).lower() for note in notes)


@pytest.mark.parametrize("version", [None, "10.6", "latest"])
def test_search_architecture_arm64_public_ga_is_empty(tmp_path, version):
    """Public GA search for arm64 is empty when the listing has only amd64 data-filename rows."""
    from spa.software import search_software

    software = tmp_path / "Software"
    software.mkdir()
    http = _public_http()
    kwargs = {"product": "splunk", "architecture": "arm64", "http": http}
    if version is not None:
        kwargs["version"] = version
    data = search_software(software, **kwargs)
    assert data["items"] == []
    assert "version" not in data
    assert not any(
        "linux-arm64" in str(row.get("filename") or "")
        for row in data.get("items") or []
    )
    called = [url for _method, url, *_rest in http.calls]
    assert _PUBLIC_ENTERPRISE in called
    assert _PUBLIC_PREVIOUS in called
    assert not any(url.endswith(".tgz") for url in called)


def test_search_version_latest_architecture_arm64_returns_disk_row(tmp_path):
    """latest + arm64 includes an on-disk tarball; catalog only when the catalog records arm64."""
    from spa.software import search_software

    catalog_build = "abcdef012345"
    disk_name = "splunk-10.6.1.1-cccccccc0001-linux-arm64.tgz"
    catalog_arm = "splunk-9.4.1-%s-linux-arm64.tgz" % catalog_build
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "9.4.1"\n    build: %s\n'
        % catalog_build,
        encoding="utf-8",
    )
    (software / disk_name).write_bytes(b"disk")
    http = _public_http()
    data = search_software(
        software, product="splunk", version="latest", architecture="arm64", http=http
    )
    by_source = {row["source"]: row for row in data["items"]}
    assert "remote" not in by_source
    assert by_source["disk"]["filename"] == disk_name
    assert "catalog" not in by_source

    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "9.4.1"\n    build: %s\n    architecture: arm64\n'
        % catalog_build,
        encoding="utf-8",
    )
    (software / catalog_arm).write_bytes(b"catalog-arm")
    with_catalog = search_software(
        software, product="splunk", version="latest", architecture="arm64", http=http
    )
    sources = {row["source"]: row for row in with_catalog["items"]}
    assert sources["catalog"]["filename"] == catalog_arm
    assert sources["catalog"]["status"] == "present"
    assert sources["disk"]["filename"] == disk_name


def test_search_main_page_unreachable_falls_back_to_catalog(tmp_path):
    """Main Enterprise page unreachable falls back to catalog ∪ disk with a note."""
    from spa.software import search_software

    software = tmp_path / "Software"
    _write_catalog(software)
    http = _public_http(
        {_PUBLIC_ENTERPRISE: OSError("network down")},
        default=OSError("network down"),
    )
    data = search_software(
        software, product="splunk", version="10.6.2.5", http=http
    )
    assert data["version"] == "10.6.2.5"
    assert data["build"] == "b07ce3b48d58"
    assert data["source"] == "catalog"
    notes = data.get("notes") or []
    assert notes
    assert any("unreachable" in str(note).lower() for note in notes)


def test_search_main_page_unreachable_empty_catalog_exits_1(tmp_path):
    """Main page unreachable with an empty catalog is an error."""
    from spa.software import SoftwareError, search_software

    software = tmp_path / "Software"
    software.mkdir()
    http = _public_http(
        {_PUBLIC_ENTERPRISE: OSError("network down")},
        default=OSError("network down"),
    )
    with pytest.raises(SoftwareError) as caught:
        search_software(software, product="splunk", http=http)
    message = str(caught.value)
    assert "splunk.com unreachable and no catalog" in message
    assert "spa software refresh --yes" in message


def test_search_downloaded_lists_disk_only_without_public_get(tmp_path, monkeypatch):
    """--downloaded lists controller tarballs (including uncatalogued GA); no public GET."""
    from spa.software import search_software

    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    software = tmp_path / "Software"
    _write_catalog(software)
    uncatalogued = "splunk-9.4.1-aaaaaaaa0001-linux-amd64.tgz"
    older = "splunk-8.2.11-bbbbbbbb0001-linux-amd64.tgz"
    daily_name = "splunk-10.10.0.0-578a0ab3e9b8-linux-amd64.tgz"
    (software / uncatalogued).write_bytes(b"ga")
    (software / older).write_bytes(b"old")
    prerelease = software / "prerelease"
    prerelease.mkdir()
    (prerelease / _PRERELEASE).write_bytes(b"beta")
    (prerelease / daily_name).write_bytes(b"daily")
    http = _public_http(
        {_PUBLIC_ENTERPRISE: OSError("must-not-get")},
        default=OSError("must-not-get"),
    )

    data = search_software(
        software, product="splunk", downloaded=True, http=http
    )
    names = [row["filename"] for row in data["items"]]
    assert names == [uncatalogued, older]
    assert _GA_ENTERPRISE not in names
    assert _PRERELEASE not in names
    assert daily_name not in names
    for row in data["items"]:
        assert row["source"] == "disk"
        assert row["status"] == "present"
        assert row["channel"] == "ga"
    assert http.calls == []

    prefixed = search_software(
        software, product="splunk", version="9.4", downloaded=True, http=http
    )
    assert [row["filename"] for row in prefixed["items"]] == [uncatalogued]
    latest = search_software(
        software, product="splunk", version="latest", downloaded=True, http=http
    )
    assert [row["filename"] for row in latest["items"]] == [uncatalogued]
    beta = search_software(
        software,
        product="splunk",
        channel="beta",
        downloaded=True,
        http=http,
    )
    assert [row["filename"] for row in beta["items"]] == [_PRERELEASE]
    assert beta["items"][0]["channel"] == "beta"
    daily = search_software(
        software,
        product="splunk",
        channel="daily",
        downloaded=True,
        http=http,
    )
    assert [row["filename"] for row in daily["items"]] == [daily_name]
    assert daily["items"][0]["channel"] == "daily"
    assert http.calls == []

    listed = run_spa_inprocess(
        [
            "--agent",
            "software",
            "list",
            "--software-dir",
            str(software),
            "--product",
            "splunk",
        ]
    )
    assert listed.returncode == 0, listed.stderr
    listed_names = {
        row["filename"] for row in json.loads(listed.stdout)["data"]["items"]
    }
    assert uncatalogued not in listed_names
    assert _GA_ENTERPRISE in listed_names

    _dest, software_cli, env = _software_env(tmp_path / "cli")
    (software_cli / uncatalogued).write_bytes(b"ga")
    http_cli = FakeHttp({}, default=OSError("must-not-get"))
    monkeypatch.setattr("spa.software._UrllibHttp", lambda: http_cli)
    human = run_spa_inprocess(
        [
            "--no-agent",
            "software",
            "search",
            "--downloaded",
            "--product",
            "splunk",
            "--software-dir",
            str(software_cli),
        ],
        extra_env=env,
    )
    agent = run_spa_inprocess(
        [
            "--agent",
            "software",
            "search",
            "--downloaded",
            "--product",
            "splunk",
            "--software-dir",
            str(software_cli),
        ],
        extra_env=env,
    )
    assert human.returncode == 0, human.stderr
    assert agent.returncode == 0, agent.stderr
    assert uncatalogued in human.stdout
    agent_body = json.loads(agent.stdout)
    assert agent_body["data"]["filename"] == uncatalogued
    assert agent_body["data"]["source"] == "disk"
    assert http_cli.calls == []


def test_search_remote_rows_include_on_disk_status(tmp_path):
    """Remote search rows include status present|missing for the exact linux tarball."""
    from spa.software import search_software

    software = tmp_path / "Software"
    software.mkdir()
    (software / _GA_ENTERPRISE).write_bytes(b"ga")
    http = _public_http()
    data = search_software(
        software, product="splunk", version="10.6", http=http
    )
    by_version = {row["version"]: row for row in data["items"]}
    assert by_version["10.6.2.5"]["status"] == "present"
    assert by_version["10.6.2.5"]["filename"] == _GA_ENTERPRISE
    assert by_version["10.6.1.1"]["status"] == "missing"
    called = [url for _method, url, *_rest in http.calls]
    assert _PUBLIC_ENTERPRISE in called


def test_search_version_latest_compares_catalog_remote_and_disk(tmp_path):
    """GA --version latest returns catalog, remote, and disk sources; omits empty ones."""
    from spa.software import format_software_search_text, search_software

    catalog_build = "abcdef012345"
    disk_name = "splunk-10.6.1.1-cccccccc0001-linux-amd64.tgz"
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "9.4.1"\n    build: %s\n'
        % catalog_build,
        encoding="utf-8",
    )
    (software / disk_name).write_bytes(b"disk")
    http = _public_http()
    data = search_software(
        software, product="splunk", version="latest", http=http
    )
    assert "version" not in data
    by_source = {row["source"]: row for row in data["items"]}
    assert set(by_source) == {"catalog", "remote", "disk"}
    assert by_source["catalog"]["version"] == "9.4.1"
    assert by_source["catalog"]["build"] == catalog_build
    assert by_source["remote"]["version"] == "10.6.2.5"
    assert by_source["remote"]["build"] == "b07ce3b48d58"
    assert by_source["disk"]["version"] == "10.6.1.1"
    assert by_source["disk"]["filename"] == disk_name
    assert [row["source"] for row in data["items"]] == ["catalog", "remote", "disk"]
    text = format_software_search_text(data)
    assert "catalog" in text
    assert "remote" in text
    assert "disk" in text
    assert "download.splunk.com" not in text

    empty = tmp_path / "empty"
    empty.mkdir()
    remote_only = search_software(
        empty, product="splunk", version="latest", http=_public_http()
    )
    assert [row["source"] for row in remote_only["items"]] == ["remote"]
    assert remote_only["version"] == "10.6.2.5"

    catalog_only_dir = tmp_path / "catalog-only"
    catalog_only_dir.mkdir()
    (catalog_only_dir / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "9.4.1"\n    build: %s\n'
        % catalog_build,
        encoding="utf-8",
    )
    down = _public_http(
        {_PUBLIC_ENTERPRISE: OSError("network down")},
        default=OSError("network down"),
    )
    catalog_only = search_software(
        catalog_only_dir, product="splunk", version="latest", http=down
    )
    assert [row["source"] for row in catalog_only["items"]] == ["catalog"]
    assert catalog_only["version"] == "9.4.1"
    notes = catalog_only.get("notes") or []
    assert any("unreachable" in str(note).lower() for note in notes)

    disk_only_dir = tmp_path / "disk-only"
    disk_only_dir.mkdir()
    (disk_only_dir / disk_name).write_bytes(b"disk")
    disk_only = search_software(
        disk_only_dir, product="splunk", version="latest", http=down
    )
    assert [row["source"] for row in disk_only["items"]] == ["disk"]
    assert disk_only["filename"] == disk_name


def _nonga_config(provider_yaml, host_download=True, channel="beta"):
    return """
%s
splunk_defaults:
  splunk_version: 10.10.0.0
  splunk_architecture: amd64
  splunk_channel: %s
  splunk_download:
    splunk: %s
    splunkforwarder: false
splunk_hosts:
  - name: idx1
    roles: [indexer]
""" % (provider_yaml, channel, "true" if host_download else "false")


@pytest.mark.parametrize(
    "provider_yaml,provider_name",
    [
        ("terraform:\n  aws:\n    region: eu-central-1\n", "aws"),
        ("virtualbox: {}\n", "virtualbox"),
        ("external: {}\n", "external"),
    ],
)
def test_aws_beta_host_download_is_validate_error(
    tmp_path, monkeypatch, provider_yaml, provider_name
):
    """AWS/VirtualBox/external: splunk_download true + beta/daily is ok:false."""
    from spa.preflight import check_controller_data

    software = tmp_path / "Software"
    _write_catalog(software)
    prerelease = software / "prerelease"
    prerelease.mkdir()
    (prerelease / _PRERELEASE).write_bytes(b"dummy")
    config = _nonga_config(provider_yaml, host_download=True)
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.software.fetcher_reachable", lambda http=None: True)
    state = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert state.ok is False
    assert state.reason
    assert "spa config set splunk_defaults.splunk_download.splunk false" in state.reason
    assert provider_name in state.reason
    assert "beta/daily always upload" not in (state.reason or "")
    notes = " ".join(getattr(state, "notes", ()) or ())
    assert "beta/daily always upload" not in notes


def test_ccm_beta_host_download_ok_without_prerelease(tmp_path, monkeypatch):
    """CCM: splunk_download true + beta/daily is ok when the fetcher is set; no tarball."""
    from spa.preflight import check_controller_data

    calls = []

    def _tracked(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("validate must not resolve a fetcher artifact URL")

    software = tmp_path / "Software"
    _write_catalog(software)
    config = _nonga_config("ccm:\n  instance_type: t3a.medium\n", host_download=True)
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.software.fetcher_reachable", lambda http=None: True)
    monkeypatch.setattr("spa.software.fetch_build", _tracked)
    state = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert state.ok is True
    assert calls == []
    assert not (software / "prerelease").exists()
    notes = " ".join(getattr(state, "notes", ()) or ())
    assert "beta/daily always upload" not in notes


def test_ccm_beta_host_download_fails_without_fetcher(tmp_path, monkeypatch):
    """CCM host-download beta/daily fails when SPA_FETCHER_URL is unset or unreachable."""
    from spa.preflight import check_controller_data
    from spa.software import FETCHER_UNREACHABLE

    software = tmp_path / "Software"
    _write_catalog(software)
    config = _nonga_config("ccm:\n  instance_type: t3a.medium\n", host_download=True)
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    unset = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert unset.ok is False
    assert "SPA_FETCHER_URL" in (unset.reason or "")
    assert "splunk_defaults.splunk_download.splunk false" not in (unset.reason or "")

    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.software.fetcher_reachable", lambda http=None: False)
    down = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert down.ok is False
    assert FETCHER_UNREACHABLE in (down.reason or "")
    assert "splunk_defaults.splunk_download.splunk false" not in (down.reason or "")


def test_nonga_upload_missing_prerelease_names_download(tmp_path, monkeypatch):
    """Beta/daily upload without a prerelease file names spa software download --channel."""
    from spa.preflight import check_controller_data

    software = tmp_path / "Software"
    _write_catalog(software)
    config = _nonga_config(
        "terraform:\n  aws:\n    region: eu-central-1\n", host_download=False
    )
    monkeypatch.delenv("SPA_FETCHER_URL", raising=False)
    state = check_controller_data(_preflight_paths(tmp_path, config, software))
    assert state.ok is False
    assert "prerelease" in state.reason
    assert "spa software download --channel beta --yes" in state.reason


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


def test_search_prints_filename_not_cdn(tmp_path, monkeypatch):
    """search prints filename, version, and source; it does not print a CDN URL."""
    _dest, software, env = _software_env(tmp_path, _CATALOG)
    monkeypatch.setattr("spa.software._UrllibHttp", _public_http)
    ga = run_spa_inprocess(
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
    assert "url" not in ga_body["data"]
    encoded = json.dumps(ga_body)
    assert "download.splunk.com" not in encoded
    human = run_spa_inprocess(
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
    assert "10.6.2.5" in human.stdout
    assert "splunk.com" in human.stdout
    assert "download.splunk.com" not in human.stdout
    assert "http://" not in human.stdout.lower()
    assert "https://" not in human.stdout.lower()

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


def _install_config(host_download=False, version="latest", channel="ga"):
    return {
        "splunk_defaults": {
            "splunk_version": version,
            "splunk_architecture": "amd64",
            "splunk_channel": channel,
            "splunk_download": {"splunk": host_download},
        },
        "splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}],
    }


def test_install_latest_upload_uses_disk_not_newer_catalog(tmp_path):
    """Upload + latest uses the newest on-disk tarball; a newer catalog row is ignored."""
    from spa.preflight import software_archive_error
    from spa.software import install_identities

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "10.6.2.5"\n    build: b07ce3b48d58\n',
        encoding="utf-8",
    )
    (software / "splunk-9.3.2-000000000000-linux-amd64.tgz").write_bytes(b"dummy")
    config = _install_config(host_download=False)
    rows = install_identities(software, config)
    assert [(row["product"], row["version"], row["build"], row["source"], row["mode"]) for row in rows] == [
        ("splunk", "9.3.2", "000000000000", "disk", "upload"),
    ]
    assert software_archive_error(software, config) is None


def test_install_latest_host_download_uses_catalog(tmp_path, monkeypatch):
    """Host download + latest uses the newest catalog row; a disk tarball is optional."""
    from spa.preflight import software_archive_error
    from spa.software import install_identities

    monkeypatch.setattr("spa.software.validate_ga_head", lambda *args, **kwargs: None)
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "10.6.2.5"\n    build: b07ce3b48d58\n',
        encoding="utf-8",
    )
    (software / "splunk-9.3.2-000000000000-linux-amd64.tgz").write_bytes(b"dummy")
    config = _install_config(host_download=True)
    rows = install_identities(software, config)
    assert [(row["product"], row["version"], row["build"], row["source"], row["mode"]) for row in rows] == [
        ("splunk", "10.6.2.5", "b07ce3b48d58", "catalog", "host-download"),
    ]
    assert software_archive_error(software, config) is None


def test_install_latest_upload_succeeds_without_catalog(tmp_path):
    """Upload + latest with a disk tarball does not require a catalog."""
    from spa.preflight import software_archive_error
    from spa.software import install_identities

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-9.3.2-000000000000-linux-amd64.tgz").write_bytes(b"dummy")
    config = _install_config(host_download=False)
    rows = install_identities(software, config)
    assert rows[0]["version"] == "9.3.2"
    assert rows[0]["source"] == "disk"
    assert software_archive_error(software, config) is None


def test_install_latest_host_download_fails_without_catalog(tmp_path):
    """Host download + latest with no catalog fails even when a disk tarball exists."""
    from spa.preflight import software_archive_error
    from spa.software import install_identities

    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-9.3.2-000000000000-linux-amd64.tgz").write_bytes(b"dummy")
    config = _install_config(host_download=True)
    assert install_identities(software, config) == []
    error = software_archive_error(software, config)
    assert error is not None
    assert "splunk" in error
    assert "spa software refresh --yes" in error


_LATEST_UPLOAD_NOTE = (
    "Will install splunk 9.3.2 (disk, upload). Existing hosts keep the installed version."
)
_LATEST_UPLOAD_CONFIG = """
plugin: splunk-platform-automator
schema_version: 1
terraform:
  aws:
    region: eu-central-1
splunk_defaults:
  splunk_version: latest
  splunk_architecture: amd64
  splunk_admin_password: unused
splunk_hosts:
  - name: idx1
    roles: [indexer]
"""


def _latest_upload_paths(tmp_path):
    software = tmp_path / "Software"
    software.mkdir()
    (software / "splunk-software.yml").write_text(
        'schema_version: 1\nversions:\n  - version: "10.6.2.5"\n    build: b07ce3b48d58\n',
        encoding="utf-8",
    )
    (software / "splunk-9.3.2-000000000000-linux-amd64.tgz").write_bytes(b"dummy")
    return _preflight_paths(tmp_path, _LATEST_UPLOAD_CONFIG, software)


def _stub_deploy_playbook(monkeypatch, on_playbook=None):
    monkeypatch.setattr("spa.playbooks.resolve", lambda *a, **k: "deploy_site.yml")
    monkeypatch.setattr("spa.hosts.ping_hosts", lambda *a, **k: {"hosts": []})

    def _run(*args, **kwargs):
        if on_playbook is not None:
            on_playbook()
        return 0

    monkeypatch.setattr("spa.playbooks.run_playbook", _run)


def test_validate_latest_upload_note_names_disk_version(tmp_path):
    """Upload + latest validate note names the on-disk version, not a newer catalog row."""
    from spa.api import CommandResult
    from spa.preflight import check_controller_data
    from spa.validate import format_validate_text, validate_env

    paths = _latest_upload_paths(tmp_path)
    state = check_controller_data(paths)
    assert state.ok is True
    assert _LATEST_UPLOAD_NOTE in state.notes
    assert not any("10.6.2.5" in note for note in state.notes)

    result = validate_env(paths)
    notes = list((result.data or {}).get("notes") or [])
    assert _LATEST_UPLOAD_NOTE in notes
    assert "10.6.2.5" not in " ".join(notes)
    report = format_validate_text(
        CommandResult(ok=True, data={"config_file": "cfg", "steps": [], "notes": notes})
    )
    assert "=== Validation complete ===" in report
    assert _LATEST_UPLOAD_NOTE not in report
    human = run_spa_inprocess(["--no-agent", "validate"], extra_env=paths.export_env())
    assert human.returncode == 0, human.stderr
    assert "=== Validation complete ===" in human.stdout
    assert _LATEST_UPLOAD_NOTE not in human.stdout
    assert "Note: %s" % _LATEST_UPLOAD_NOTE in human.stderr


def test_deploy_confirm_details_include_install_plan(tmp_path, monkeypatch, capsys):
    """Interactive deploy prints the planned install identity above Proceed?"""
    from spa.api import LocalSpaSession

    prompted = []
    _stub_deploy_playbook(monkeypatch)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": prompted.append(prompt) or "n")
    paths = _latest_upload_paths(tmp_path)
    paths.terraform_state_dir.mkdir(parents=True, exist_ok=True)
    (paths.terraform_state_dir / "terraform.tfstate").write_text(
        '{"resources": [{"type": "aws_instance"}]}'
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    result = LocalSpaSession(paths=paths).deploy(confirm=False)
    assert result.ok is False
    assert prompted
    stderr = capsys.readouterr().err
    assert _LATEST_UPLOAD_NOTE in stderr
    assert "Proceed?" in prompted[0]


def test_deploy_yes_prints_install_note_before_playbook(tmp_path, monkeypatch, capsys):
    """--yes prints Note: with the on-disk identity before the playbook and does not prompt."""
    from spa.api import LocalSpaSession

    prompted = []
    before_playbook = []
    rendered_install_note = "Note: %s" % _LATEST_UPLOAD_NOTE

    def _on_playbook():
        before_playbook.append(capsys.readouterr().err)

    _stub_deploy_playbook(monkeypatch, on_playbook=_on_playbook)
    monkeypatch.setattr("builtins.input", lambda prompt="": prompted.append(prompt) or "n")
    paths = _latest_upload_paths(tmp_path)
    paths.terraform_state_dir.mkdir(parents=True, exist_ok=True)
    (paths.terraform_state_dir / "terraform.tfstate").write_text(
        '{"resources": [{"type": "aws_instance"}]}'
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    session = LocalSpaSession(paths=paths)
    human = session.deploy(confirm=True)
    assert human.ok
    assert prompted == []
    assert before_playbook
    assert rendered_install_note in before_playbook[0]
    assert "Proceed?" not in before_playbook[0]
    final_stderr = capsys.readouterr().err
    assert rendered_install_note not in final_stderr

    agent = session.deploy(confirm=True, agent=True)
    assert agent.ok
    notes = list((agent.data or {}).get("notes") or [])
    assert _LATEST_UPLOAD_NOTE not in notes
    plan = list((agent.data or {}).get("software_plan") or [])
    assert plan
    assert plan[0]["product"] == "splunk"
    assert plan[0]["version"] == "9.3.2"
    assert plan[0]["source"] == "disk"
    assert plan[0]["mode"] == "upload"


def test_deploy_keeps_runtime_notes_without_replaying_plan(tmp_path, monkeypatch):
    """Successful deploy keeps runtime notes already on the result, but not plan notes."""
    from spa.api import LocalSpaSession
    from spa.runlog import RunLog

    _stub_deploy_playbook(monkeypatch)
    original = RunLog.envelope_fields

    def _fields(self):
        payload = original(self)
        payload["notes"] = ["run kept this note", "runtime note from playbook"]
        return payload

    monkeypatch.setattr(RunLog, "envelope_fields", _fields)
    paths = _latest_upload_paths(tmp_path)
    paths.terraform_state_dir.mkdir(parents=True, exist_ok=True)
    (paths.terraform_state_dir / "terraform.tfstate").write_text(
        '{"resources": [{"type": "aws_instance"}]}'
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    result = LocalSpaSession(paths=paths).deploy(confirm=True, agent=True)
    assert result.ok
    notes = list((result.data or {}).get("notes") or [])
    assert notes[0] == "run kept this note"
    assert _LATEST_UPLOAD_NOTE not in notes


def test_prerelease_basenames_pick_newest_by_version(tmp_path):
    """Beta/daily latest picks the newest matching prerelease by version, not alphabetical order."""
    from spa.software import prerelease_basenames_for_config

    software = tmp_path / "Software"
    folder = software / "prerelease"
    folder.mkdir(parents=True)
    older = "splunkbeta-10.1.0-aaaaaaaaaaaa-linux-amd64.tgz"
    newer = "splunkbeta-10.2.0-bbbbbbbbbbbb-linux-amd64.tgz"
    (folder / older).write_bytes(b"old")
    (folder / newer).write_bytes(b"new")
    found = prerelease_basenames_for_config(
        software, _install_config(version="latest", channel="beta")
    )
    assert found["splunk"] == newer


def test_latest_default_and_host_pin_resolve_independently(tmp_path):
    """Defaults latest and a host dotted pin each check their own tarball.

    Extra-vars carry only the latest identity, and Ansible applies it only when
    that host's splunk_version is latest.
    """
    import yaml

    from spa.playbooks import _software_extra_vars_path
    from spa.preflight import software_archive_error
    from spa.software import install_identities

    software = tmp_path / "Software"
    software.mkdir()
    latest_name = "splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz"
    pin_name = "splunk-9.4.1-e3bdab203ac8-linux-amd64.tgz"
    (software / latest_name).write_bytes(b"new")
    (software / pin_name).write_bytes(b"old")
    config_text = """
external: {}
splunk_defaults:
  splunk_version: latest
  splunk_architecture: amd64
  splunk_download:
    splunk: false
splunk_hosts:
  - name: idx1
    roles: [indexer]
  - name: idx2
    roles: [indexer]
    splunk_version: 9.4.1
    splunk_build: e3bdab203ac8
"""
    config = yaml.safe_load(config_text)
    rows = install_identities(software, config, provider="external")
    by_requested = {
        (row["product"], row["requested_version"]): (row["version"], row["build"])
        for row in rows
    }
    assert by_requested[("splunk", "latest")] == ("10.6.2.5", "b07ce3b48d58")
    assert by_requested[("splunk", "9.4.1")] == ("9.4.1", "e3bdab203ac8")
    assert software_archive_error(software, config, provider="external") is None
    paths = _preflight_paths(tmp_path / "env", config_text, software)
    extra = _software_extra_vars_path(paths)
    assert extra
    payload = yaml.safe_load(Path(extra).read_text(encoding="utf-8"))
    assert payload["spa_software_ga_identities"]["splunk"] == {
        "amd64": {"version": "10.6.2.5", "build": "b07ce3b48d58"}
    }
    assert "9.4.1" not in Path(extra).read_text(encoding="utf-8")
    task = (
        PROJECT_ROOT
        / "ansible"
        / "roles"
        / "splunk_software"
        / "tasks"
        / "find_target_version.yml"
    ).read_text(encoding="utf-8")
    assert "(splunk_version | default('latest')) == 'latest'" in task
    assert "splunk_architecture | default('amd64')" in task

    (software / pin_name).unlink()
    missing_pin = software_archive_error(software, config, provider="external")
    assert missing_pin
    assert "version 9.4.1" in missing_pin
    assert pin_name in missing_pin
    assert "version latest" not in missing_pin


def test_software_extra_vars_are_run_scoped_basenames(tmp_path):
    """Run-scoped extra-vars under SPA_ENV_DIR carry the exact non-GA basename, no URL, then delete."""
    import yaml

    from spa.software import cleanup_run_extra_vars, write_run_extra_vars

    env_dir = tmp_path / "env"
    env_dir.mkdir()
    basename = "splunkbeta-10.2.12-e3b58b814ffe-linux-amd64.tgz"
    payload = write_run_extra_vars(
        env_dir,
        {"splunk": basename, "splunkforwarder": None},
        ga_identities={
            "splunk": {"amd64": {"version": "10.6.2.5", "build": "b07ce3b48d58"}}
        },
    )
    path = Path(payload["path"])
    assert path.is_file()
    assert path.parent == env_dir
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert data["spa_software_prerelease_basenames"]["splunk"] == basename
    assert data["spa_software_ga_identities"]["splunk"]["amd64"] == {
        "version": "10.6.2.5",
        "build": "b07ce3b48d58",
    }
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


def test_provider_from_config_maps_loaded_config():
    """Loaded config maps to aws | ccm | virtualbox | external without a second scan."""
    from spa.providers import provider_from_config

    assert provider_from_config({"terraform": {"aws": {"region": "eu"}}}) == "aws"
    assert provider_from_config({"ccm": {"instance_type": "t3a.medium"}}) == "ccm"
    assert provider_from_config({"virtualbox": {}}) == "virtualbox"
    assert provider_from_config({"external": {}}) == "external"
    assert provider_from_config({}) is None
    assert provider_from_config({"terraform": {"aws": {}}, "ccm": {}}) is None
    assert provider_from_config({"terraform": {"aws": {}, "gcp": {}}}) is None


def test_install_unavailable_names_operator_fixes():
    """Shared sentences name download, refresh, or disable-download. Slice 8 reuses them."""
    from spa.software import disable_host_download_hint, install_unavailable

    latest_upload = install_unavailable(
        "splunk", "latest", "amd64", cause="latest-upload-missing", software_dir="/sw"
    )
    assert "spa software download --yes" in latest_upload
    latest_catalog = install_unavailable(
        "splunk", "latest", "amd64", cause="latest-no-catalog"
    )
    assert "spa software refresh --yes" in latest_catalog
    pin_missing = install_unavailable(
        "splunk",
        "10.6.2.5",
        "amd64",
        cause="pin-upload-missing",
        software_dir="/sw",
        filename="splunk-10.6.2.5-b07ce3b48d58-linux-amd64.tgz",
    )
    assert "spa software download --yes" in pin_missing
    cdn = install_unavailable(
        "splunk", "10.6.2.5", "amd64", cause="pin-cdn-unavailable"
    )
    assert "spa config set splunk_defaults.splunk_download.splunk false" in cdn
    not_ccm = install_unavailable(
        "splunk",
        "latest",
        "amd64",
        cause="nonga-host-download-not-ccm",
        channel="beta",
        provider="aws",
    )
    assert disable_host_download_hint("splunk") in not_ccm
    assert "aws" in not_ccm
    missing_pre = install_unavailable(
        "splunk",
        "latest",
        "amd64",
        cause="nonga-upload-missing",
        channel="daily",
        software_dir="/sw",
    )
    assert "spa software download --channel daily --yes" in missing_pre
    ccm_fetcher = install_unavailable(
        "splunk", "latest", "amd64", cause="nonga-ccm-fetcher", channel="beta"
    )
    assert "SPA_FETCHER_URL" in ccm_fetcher
    assert "splunk_defaults.splunk_download" not in ccm_fetcher


def test_write_run_extra_vars_holds_prerelease_urls(tmp_path):
    """Run-scoped extra-vars may hold guest artifact URLs; cleanup deletes the file."""
    import yaml

    from spa.software import cleanup_run_extra_vars, write_run_extra_vars

    env_dir = tmp_path / "env"
    env_dir.mkdir()
    basename = "splunkbeta-10.2.12-e3b58b814ffe-linux-amd64.tgz"
    artifact = "https://artifact.example.invalid/package/%s" % basename
    payload = write_run_extra_vars(
        env_dir,
        {"splunk": basename},
        prerelease_urls={"splunk": artifact},
    )
    path = Path(payload["path"])
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["spa_software_prerelease_urls"]["splunk"] == artifact
    assert data["spa_software_prerelease_basenames"]["splunk"] == basename
    cleanup_run_extra_vars(path)
    assert not path.exists()


def test_ccm_prerelease_urls_are_removed_after_failed_run(tmp_path, monkeypatch):
    """Deploy-time extra-vars hold the CCM URL, then the file is deleted after a failed run."""
    import yaml
    from io import StringIO

    from spa.playbooks import run_playbook
    from spa.runlog import RunLog
    from spa.software import RUN_EXTRA_VARS_NAME, _fetch_build_query

    dest, software, env = _software_env(tmp_path, _CATALOG)
    config = _nonga_config("ccm:\n  instance_type: t3a.medium\n", host_download=True)
    (dest / "config" / "splunk_config.yml").write_text(config, encoding="utf-8")
    basename = "splunkbeta-10.2.12-e3b58b814ffe-linux-amd64.tgz"
    artifact = "https://artifact.example.invalid/package/%s" % basename
    lookup = "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query("splunk", "beta", "amd64", "10.10.0.0"),
    )
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    env = dict(env)
    env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    monkeypatch.setattr(
        "spa.software._UrllibHttp",
        lambda: FakeHttp({lookup: {"status": 200, "body": artifact.encode()}}),
    )
    capture = tmp_path / "captured-extra.yml"
    fake = tmp_path / "ansible-playbook"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, shutil, sys\n"
        "capture = os.environ['SPA_TEST_CAPTURE_EXTRA']\n"
        "for i, arg in enumerate(sys.argv):\n"
        "    if arg == '-e' and i + 1 < len(sys.argv) and sys.argv[i + 1].startswith('@'):\n"
        "        shutil.copy(sys.argv[i + 1][1:], capture)\n"
        "        break\n"
        "else:\n"
        "    sys.stderr.write('missing -e @file\\n')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("SPA_TEST_CAPTURE_EXTRA", str(capture))
    monkeypatch.setattr("spa.playbooks.tool_path", lambda _paths, name: str(fake))
    paths = resolve_spa_paths(environ={**env, "SPA_ENV_DIR": str(dest)})
    paths = replace(paths, software_dir=software, spa_env_dir=dest)
    stderr = StringIO()
    playbook = PROJECT_ROOT / "ansible" / "splunk_install.yml"
    log = RunLog(
        paths,
        "deploy",
        str(playbook),
        agent=True,
        heartbeat_seconds=0,
        stream=stderr,
    )
    rc = run_playbook(
        playbook,
        paths,
        command="deploy",
        agent=True,
        run_log=log,
        resolve_guest_urls=True,
    )
    log.finish(rc)
    assert rc == 1
    extra_path = dest / RUN_EXTRA_VARS_NAME
    assert not extra_path.exists()
    assert capture.is_file()
    captured = yaml.safe_load(capture.read_text(encoding="utf-8"))
    assert captured["spa_software_prerelease_urls"]["splunk"] == artifact
    blob = stderr.getvalue() + json.dumps(log.envelope_fields())
    if log.jsonl_path.is_file():
        blob += log.jsonl_path.read_text(encoding="utf-8")
    assert artifact not in blob
    assert _FETCHER_FAKE not in blob
    assert "artifact.example.invalid" not in blob


def test_run_upgrade_splunk_resolves_guest_urls_and_cleans_up(tmp_path, monkeypatch):
    """spa run upgrade_splunk resolves CCM guest URLs only for that opted-in playbook."""
    import yaml

    from spa.api import LocalSpaSession
    from spa.software import RUN_EXTRA_VARS_NAME, _fetch_build_query

    dest, software, env = _software_env(tmp_path, _CATALOG)
    config = _nonga_config("ccm:\n  instance_type: t3a.medium\n", host_download=True)
    (dest / "config" / "splunk_config.yml").write_text(config, encoding="utf-8")
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    env["SPA_FETCHER_URL"] = _FETCHER_FAKE
    basename = "splunkbeta-10.2.12-e3b58b814ffe-linux-amd64.tgz"
    artifact = "https://artifact.example.invalid/package/%s" % basename
    lookup = "%s/fetch_build?%s" % (
        _FETCHER_FAKE,
        _fetch_build_query("splunk", "beta", "amd64", "10.10.0.0"),
    )
    monkeypatch.setattr(
        "spa.software._UrllibHttp",
        lambda: FakeHttp({lookup: {"status": 200, "body": artifact.encode()}}),
    )
    capture = tmp_path / "captured-extra.yml"
    fake = tmp_path / "ansible-playbook"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, shutil, sys\n"
        "capture = os.environ['SPA_TEST_CAPTURE_EXTRA']\n"
        "for i, arg in enumerate(sys.argv):\n"
        "    if arg == '-e' and i + 1 < len(sys.argv) and sys.argv[i + 1].startswith('@'):\n"
        "        shutil.copy(sys.argv[i + 1][1:], capture)\n"
        "        break\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("SPA_TEST_CAPTURE_EXTRA", str(capture))
    monkeypatch.setattr("spa.playbooks.tool_path", lambda _paths, name: str(fake))
    paths = resolve_spa_paths(environ={**env, "SPA_ENV_DIR": str(dest)})
    paths = replace(paths, software_dir=software, spa_env_dir=dest)
    (paths.spa_env_dir / "ccm").mkdir()
    (paths.spa_env_dir / "ccm" / "state.json").write_text(
        '{"deployment_id": "dep-1"}\n', encoding="utf-8"
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    result = LocalSpaSession(paths=paths).run("upgrade_splunk", confirm=True, agent=True)
    assert result.ok is True
    assert result.code == 0
    assert capture.is_file()
    captured = yaml.safe_load(capture.read_text(encoding="utf-8"))
    assert captured["spa_software_prerelease_urls"]["splunk"] == artifact
    assert not (paths.spa_env_dir / RUN_EXTRA_VARS_NAME).exists()
    data = result.data or {}
    blob = json.dumps(data)
    log_path = data.get("log")
    assert log_path, "envelope should carry the run log path"
    assert Path(log_path).is_file(), "run log file must exist"
    blob += Path(log_path).read_text(encoding="utf-8")
    assert artifact not in blob
    assert _FETCHER_FAKE not in blob
    assert "artifact.example.invalid" not in blob


def test_run_splunk_cli_does_not_call_fetcher(tmp_path, monkeypatch):
    """spa run splunk_cli leaves CCM guest URL resolution disabled."""
    from spa.api import LocalSpaSession

    dest, software, env = _software_env(tmp_path, _CATALOG)
    config = _nonga_config("ccm:\n  instance_type: t3a.medium\n", host_download=True)
    (dest / "config" / "splunk_config.yml").write_text(config, encoding="utf-8")
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    calls = []

    def _tracked(*_args, **_kwargs):
        calls.append(1)
        raise AssertionError("splunk_cli must not call fetch_build")

    monkeypatch.setattr("spa.software.fetch_build", _tracked)
    fake = tmp_path / "ansible-playbook"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setattr("spa.playbooks.tool_path", lambda _paths, name: str(fake))
    paths = resolve_spa_paths(environ={**env, "SPA_ENV_DIR": str(dest), "SPA_FETCHER_URL": _FETCHER_FAKE})
    paths = replace(paths, software_dir=software, spa_env_dir=dest)
    (paths.spa_env_dir / "ccm").mkdir()
    (paths.spa_env_dir / "ccm" / "state.json").write_text(
        '{"deployment_id": "dep-1"}\n', encoding="utf-8"
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    result = LocalSpaSession(paths=paths).run("splunk_cli", confirm=True, agent=True)
    assert result.ok is True
    assert result.code == 0
    assert calls == []


def test_deploy_fetcher_failure_is_command_error(tmp_path, monkeypatch):
    """CCM deploy turns a fetcher failure into exit 1 with no URL, and deletes extra-vars."""
    from spa.api import LocalSpaSession
    from spa.software import FETCHER_UNREACHABLE, RUN_EXTRA_VARS_NAME

    software = tmp_path / "Software"
    _write_catalog(software)
    config = """
plugin: splunk-platform-automator
schema_version: 1
ccm:
  instance_type: t3a.medium
splunk_defaults:
  splunk_admin_password: "x"
  splunk_version: latest
  splunk_architecture: amd64
  splunk_channel: beta
  splunk_download:
    splunk: true
    splunkforwarder: false
splunk_hosts:
  - name: idx1
    roles: [indexer]
"""
    paths = _preflight_paths(tmp_path, config, software)
    (paths.spa_env_dir / "ccm").mkdir()
    (paths.spa_env_dir / "ccm" / "state.json").write_text(
        '{"deployment_id": "dep-1"}\n', encoding="utf-8"
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    monkeypatch.delenv("CCM_TOKEN", raising=False)
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.hosts.ping_hosts", lambda *a, **k: {"hosts": []})
    monkeypatch.setattr("spa.software.fetcher_reachable", lambda http=None: True)

    def _fail(*_args, **_kwargs):
        from spa.software import SoftwareError

        raise SoftwareError(FETCHER_UNREACHABLE)

    monkeypatch.setattr("spa.software.fetch_build", _fail)
    result = LocalSpaSession(paths=paths).deploy(confirm=True, agent=True)
    assert result.ok is False
    assert result.code == 1
    error = result.error or ""
    assert FETCHER_UNREACHABLE in error
    blob = error + json.dumps(result.data or {})
    assert _FETCHER_FAKE not in blob
    assert "http://" not in blob
    assert "https://" not in blob
    assert not (paths.spa_env_dir / RUN_EXTRA_VARS_NAME).exists()


def test_run_upgrade_splunk_fetcher_failure_is_command_error(tmp_path, monkeypatch):
    """spa run upgrade_splunk turns a fetcher failure into exit 1 with no URL."""
    from spa.api import LocalSpaSession
    from spa.software import FETCHER_UNREACHABLE, RUN_EXTRA_VARS_NAME

    software = tmp_path / "Software"
    _write_catalog(software)
    config = """
plugin: splunk-platform-automator
schema_version: 1
ccm:
  instance_type: t3a.medium
splunk_defaults:
  splunk_admin_password: "x"
  splunk_version: latest
  splunk_architecture: amd64
  splunk_channel: beta
  splunk_download:
    splunk: true
    splunkforwarder: false
splunk_hosts:
  - name: idx1
    roles: [indexer]
"""
    paths = _preflight_paths(tmp_path, config, software)
    (paths.spa_env_dir / "ccm").mkdir()
    (paths.spa_env_dir / "ccm" / "state.json").write_text(
        '{"deployment_id": "dep-1"}\n', encoding="utf-8"
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text('idx1 ansible_host="example.invalid"\n')
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)

    def _fail(*_args, **_kwargs):
        from spa.software import SoftwareError

        raise SoftwareError(FETCHER_UNREACHABLE)

    monkeypatch.setattr("spa.software.fetch_build", _fail)
    result = LocalSpaSession(paths=paths).run("upgrade_splunk", confirm=True, agent=True)
    assert result.ok is False
    assert result.code == 1
    error = result.error or ""
    assert FETCHER_UNREACHABLE in error
    blob = error + json.dumps(result.data or {})
    assert _FETCHER_FAKE not in blob
    assert "http://" not in blob
    assert "https://" not in blob
    assert not (paths.spa_env_dir / RUN_EXTRA_VARS_NAME).exists()


_BOTH_PRODUCTS_INVENTORY = {
    "_meta": {"hostvars": {"idx1": {}, "uf1": {}}},
    "role_indexer": {"hosts": ["idx1"]},
    "role_universal_forwarder": {"hosts": ["uf1"]},
}


def _both_products_config(channel="beta", version="10.10.0.0", build=None):
    build_line = "  splunk_build: %s\n" % build if build else ""
    return """
plugin: splunk-platform-automator
schema_version: 1
ccm:
  instance_type: t3a.medium
splunk_defaults:
  splunk_admin_password: "x"
  splunk_version: %s
%s  splunk_architecture: amd64
  splunk_channel: %s
  splunk_download:
    splunk: true
    splunkforwarder: true
splunk_hosts:
  - name: idx1
    roles: [indexer]
  - name: uf1
    roles: [universal_forwarder]
""" % (version, build_line, channel)


def _stub_ansible_ok(tmp_path, monkeypatch):
    fake = tmp_path / "ansible-playbook"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setattr("spa.playbooks.tool_path", lambda _paths, name: str(fake))


def _track_fetch_build(monkeypatch):
    called = []

    def _tracked(product, *args, **kwargs):
        called.append(product)
        return {
            "artifact_url": "https://artifact.example.invalid/%s.tgz" % product,
            "filename": "%s-dummy.tgz" % product,
        }

    monkeypatch.setattr("spa.software.fetch_build", _tracked)
    return called


def _ccm_session_paths(tmp_path, monkeypatch, config, *, ping=False):
    from spa.api import LocalSpaSession

    software = tmp_path / "Software"
    _write_catalog(software)
    paths = _preflight_paths(tmp_path, config, software)
    (paths.spa_env_dir / "ccm").mkdir()
    (paths.spa_env_dir / "ccm" / "state.json").write_text(
        '{"deployment_id": "dep-1"}\n', encoding="utf-8"
    )
    paths.inventory_dir.mkdir(parents=True, exist_ok=True)
    (paths.inventory_dir / "hosts").write_text(
        'idx1 ansible_host="example.invalid"\n'
        'uf1 ansible_host="example.invalid"\n'
    )
    monkeypatch.delenv("CCM_TOKEN", raising=False)
    monkeypatch.setenv("SPA_FETCHER_URL", _FETCHER_FAKE)
    monkeypatch.setattr("spa.software.fetcher_reachable", lambda http=None: True)
    monkeypatch.setattr(
        "spa.shell.get_inventory_data", lambda: _BOTH_PRODUCTS_INVENTORY
    )
    if ping:
        monkeypatch.setattr("spa.hosts.ping_hosts", lambda *a, **k: {"hosts": []})
    _stub_ansible_ok(tmp_path, monkeypatch)
    return LocalSpaSession(paths=paths), paths


def test_required_installer_specs_without_hosts_unchanged():
    """required_installer_specs(config) with no hosts is the config-wide set."""
    from spa.preflight import required_installer_specs

    config = {
        "splunk_defaults": {"splunk_version": "10.1.0", "splunk_architecture": "amd64"},
        "splunk_hosts": [
            {"name": "sh1", "roles": ["search_head"]},
            {"name": "idx1", "roles": ["indexer"]},
            {
                "name": "uf1",
                "roles": ["universal_forwarder"],
                "splunk_architecture": "arm64",
            },
            {"name": "ldap1", "roles": ["ldap_server"]},
        ],
    }
    expected = (
        {
            "arch_type": "splunk",
            "version": "10.1.0",
            "architecture": "amd64",
            "channel": "ga",
        },
        {
            "arch_type": "splunkforwarder",
            "version": "10.1.0",
            "architecture": "arm64",
            "channel": "ga",
        },
    )
    assert required_installer_specs(config) == expected
    assert required_installer_specs(config, hosts=None) == expected


def test_upgrade_splunk_host_scope_narrows_fetch_build(tmp_path, monkeypatch):
    """upgrade_splunk --hosts indexer fetches splunk only; all hosts or --limit fetch both."""
    session, _paths = _ccm_session_paths(
        tmp_path, monkeypatch, _both_products_config(), ping=False
    )
    called = _track_fetch_build(monkeypatch)

    limited = session.run(
        "upgrade_splunk", hosts=["indexer"], confirm=True, agent=True
    )
    assert limited.ok is True
    assert called == ["splunk"]

    called.clear()
    full = session.run("upgrade_splunk", confirm=True, agent=True)
    assert full.ok is True
    assert called == ["splunk", "splunkforwarder"]

    called.clear()
    ansible_limit = session.run(
        "upgrade_splunk", extra=["--limit", "idx1"], confirm=True, agent=True
    )
    assert ansible_limit.ok is True
    assert called == ["splunk", "splunkforwarder"]

    called.clear()
    hosts_and_limit = session.run(
        "upgrade_splunk",
        hosts=["indexer"],
        extra=["--limit", "uf1"],
        confirm=True,
        agent=True,
    )
    assert hosts_and_limit.ok is True
    assert called == ["splunk", "splunkforwarder"]


def test_deploy_hosts_narrows_fetch_build(tmp_path, monkeypatch):
    """deploy --hosts indexer fetches splunk only; all hosts fetch both products."""
    session, _paths = _ccm_session_paths(
        tmp_path, monkeypatch, _both_products_config(), ping=True
    )
    called = _track_fetch_build(monkeypatch)

    limited = session.deploy(hosts=["indexer"], confirm=True, agent=True)
    assert limited.ok is True
    assert called == ["splunk"]

    called.clear()
    full = session.deploy(confirm=True, agent=True)
    assert full.ok is True
    assert called == ["splunk", "splunkforwarder"]


_UNPINNED_DAILY_NOTE = (
    "splunk daily is not pinned; set splunk_version and splunk_build with spa config "
    "before the next upgrade run so every host gets the same build."
)


def test_unpinned_daily_upgrade_note_not_on_pinned_or_deploy(tmp_path, monkeypatch):
    """Unpinned daily upgrade notes the product/channel; pinned and deploy do not."""
    unpinned = (
        "plugin: splunk-platform-automator\n"
        "schema_version: 1\n"
        + _nonga_config(
            "ccm:\n  instance_type: t3a.medium\n", host_download=True, channel="daily"
        ).replace("splunk_version: 10.10.0.0", "splunk_version: latest")
    )
    session, paths = _ccm_session_paths(tmp_path, monkeypatch, unpinned, ping=True)
    _track_fetch_build(monkeypatch)

    success = session.run("upgrade_splunk", confirm=True, agent=True)
    assert success.ok is True
    success_notes = list((success.data or {}).get("notes") or [])
    assert _UNPINNED_DAILY_NOTE in success_notes
    blob = " ".join(success_notes) + json.dumps(success.data or {})
    assert "http" not in blob
    assert "https" not in blob
    assert _FETCHER_FAKE not in blob
    assert "artifact.example.invalid" not in blob

    def _fail(*_args, **_kwargs):
        from spa.software import SoftwareError

        raise SoftwareError("fetcher at SPA_FETCHER_URL did not answer; pin --version and --build")

    monkeypatch.setattr("spa.software.fetch_build", _fail)
    failed = session.run("upgrade_splunk", confirm=True, agent=True)
    assert failed.ok is False
    failed_notes = list((failed.data or {}).get("notes") or [])
    assert _UNPINNED_DAILY_NOTE in failed_notes
    assert "http://" not in (failed.error or "")
    assert "https://" not in json.dumps(failed.data or {})

    pinned = (
        "plugin: splunk-platform-automator\n"
        "schema_version: 1\n"
        + _nonga_config(
            "ccm:\n  instance_type: t3a.medium\n", host_download=True, channel="daily"
        )
    )
    pinned = pinned.replace("splunk_version: 10.10.0.0", "splunk_version: 10.4.7")
    pinned = pinned.replace(
        "  splunk_architecture: amd64\n",
        "  splunk_architecture: amd64\n  splunk_build: b44d456358bf\n",
    )
    paths.config_file.write_text(pinned, encoding="utf-8")
    _track_fetch_build(monkeypatch)
    pinned_result = session.run("upgrade_splunk", confirm=True, agent=True)
    assert pinned_result.ok is True
    pinned_notes = list((pinned_result.data or {}).get("notes") or [])
    assert _UNPINNED_DAILY_NOTE not in pinned_notes
    assert not any("not pinned" in note for note in pinned_notes)

    paths.config_file.write_text(unpinned, encoding="utf-8")
    _track_fetch_build(monkeypatch)
    deployed = session.deploy(confirm=True, agent=True)
    assert deployed.ok is True
    deploy_notes = list((deployed.data or {}).get("notes") or [])
    assert _UNPINNED_DAILY_NOTE not in deploy_notes
    assert not any("not pinned" in note for note in deploy_notes)


def test_prerelease_guest_get_url_uses_no_log():
    """get_url that reads spa_software_prerelease_urls must not log the artifact URL."""
    import yaml

    path = PROJECT_ROOT / "ansible" / "roles" / "splunk_software" / "tasks" / "upload_and_extract.yml"
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    matching = []
    for task in loaded or []:
        if not isinstance(task, dict):
            continue
        get_url = task.get("get_url") or task.get("ansible.builtin.get_url")
        if not isinstance(get_url, dict):
            continue
        url = str(get_url.get("url") or "")
        if "spa_software_prerelease_urls" in url:
            matching.append(task)
    assert matching, "guest prerelease get_url is missing"
    for task in matching:
        assert task.get("no_log") is True, task.get("name")
    defaults = (
        PROJECT_ROOT / "ansible" / "roles" / "splunk_software" / "defaults" / "main.yml"
    ).read_text(encoding="utf-8")
    assert "spa_software_prerelease_urls" not in defaults


def test_find_target_version_reports_resolved_software_source():
    """Resolved software logging reports version/build/source without claiming every path is local."""
    import yaml

    path = PROJECT_ROOT / "ansible" / "roles" / "splunk_software" / "tasks" / "find_target_version.yml"
    text = path.read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)

    classify = next(
        task
        for task in loaded
        if task.get("name") == "Classify resolved splunk software source"
    )
    report = next(
        task
        for task in loaded
        if task.get("name") == "Report resolved splunk software source"
    )

    facts = classify["ansible.builtin.set_fact"]
    assert "guest-download-splunk-com" in facts["splunk_archive_source"]
    assert "guest-prerelease-download" in facts["splunk_archive_source"]
    assert "controller-local-file" in facts["splunk_archive_source"]
    assert "controller-prerelease-file" in facts["splunk_archive_source"]

    msg = report["ansible.builtin.debug"]["msg"]
    assert msg["version"] == "{{ splunk_target_version }}"
    assert msg["build"] == "{{ splunk_target_build }}"
    assert msg["source"] == "{{ splunk_archive_source }}"
    assert msg["artifact"] == "{{ splunk_archive_basename }}"
    assert "splunk_archive_source in ['guest-download-splunk-com', 'guest-prerelease-download']" in msg["location"]
    assert "downloaded on guest" in msg["location"]
    assert "Using Splunk archive:" not in text
