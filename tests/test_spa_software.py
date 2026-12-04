"""spa software list: catalog parse and on-disk status."""

import json

import pytest

from spa_testutil import run_spa

pytestmark = [pytest.mark.local, pytest.mark.cli]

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
