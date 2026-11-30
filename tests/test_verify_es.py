"""Static contract for ansible/verification/verify_es.yml (premium_app: es health)."""

from __future__ import annotations

import importlib.util
import tarfile
from pathlib import Path

import pytest
import yaml

from spa.playbooks import parse_playbook_metadata
from spa_testutil import PROJECT_ROOT

pytestmark = [pytest.mark.local]


PLAYBOOK = PROJECT_ROOT / "ansible/verification/verify_es.yml"


def _walk_tasks(node, ancestors_no_log=False):
    if isinstance(node, list):
        for item in node:
            yield from _walk_tasks(item, ancestors_no_log)
        return
    if not isinstance(node, dict):
        return
    no_log = ancestors_no_log or node.get("no_log") is True
    yield node, no_log
    for key in ("block", "rescue", "always"):
        yield from _walk_tasks(node.get(key) or [], no_log)


def _plays_and_tasks():
    plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8")) or []
    tasks = []
    for play in plays:
        if isinstance(play, dict):
            tasks.extend(_walk_tasks(play.get("tasks") or []))
    return plays, tasks


def _uri_spec(task):
    return task.get("ansible.builtin.uri") or task.get("uri")


def _task_sends_credentials(task, spec):
    blob = yaml.dump(task)
    if spec is None:
        return "password" in blob and ("user:" in blob or "user" in str(task))
    if spec.get("user") or spec.get("password"):
        return True
    headers = spec.get("headers") or {}
    return any("authorization" in str(key).lower() for key in headers)


def _is_correlation_task(task):
    blob = yaml.dump(task).lower()
    name = str(task.get("name", "")).lower()
    return "correlation" in name or "correlationsearch" in blob


def _is_license_task(task, spec):
    name = str(task.get("name", "")).lower()
    url = str((spec or {}).get("url", "")).lower()
    return "licenser" in url or "licenser" in name


class TestVerifyEsPlaybook:
    """Standing static checks for the read-only ES health playbook."""

    def test_playbook_exists_with_read_only_header(self):
        assert PLAYBOOK.is_file()
        meta = parse_playbook_metadata(PLAYBOOK)
        assert meta is not None
        assert meta["schema"] == 1
        assert meta["category"] == "verification"
        assert meta["risk"] == "read-only"
        assert meta["requires_provisioned"] is True
        description = (meta.get("description") or "").lower()
        assert "install" in description
        assert "running" in description
        assert "upgrade" in description
        examples = meta.get("examples") or []
        assert examples
        joined = "\n".join(examples)
        assert "-v" not in joined
        assert "--yes" not in joined
        assert "fail_on_mismatch=true" in joined

    def test_skips_when_no_installed_premium_app_es(self):
        _plays, tasks = _plays_and_tasks()
        end_play = [
            task
            for task, _no_log in tasks
            if (task.get("ansible.builtin.meta") or task.get("meta")) == "end_play"
        ]
        assert end_play, "expected meta: end_play when no installed premium_app: es"
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "premium_app" in text
        assert "es" in text

    def test_uri_tasks_that_send_credentials_have_no_log(self):
        _plays, tasks = _plays_and_tasks()
        uri_tasks = [
            (task, _uri_spec(task), no_log)
            for task, no_log in tasks
            if _uri_spec(task) is not None
        ]
        assert uri_tasks, "expected uri tasks for REST checks"
        credentialed = [
            (task, spec, no_log)
            for task, spec, no_log in uri_tasks
            if _task_sends_credentials(task, spec)
        ]
        assert credentialed, "expected uri tasks that send user/password"
        for task, _spec, no_log in credentialed:
            assert no_log is True, task.get("name")

    def test_no_auth_flag_on_command_lines(self):
        _plays, tasks = _plays_and_tasks()
        for task, no_log in tasks:
            blob = yaml.dump(task)
            if "-auth" in blob:
                assert no_log is True, task.get("name")
        includes = [
            task.get("ansible.builtin.include_role") or task.get("include_role")
            for task, _no_log in tasks
        ]
        assert not any(
            inc
            and (
                (isinstance(inc, dict) and inc.get("tasks_from") == "splunk_rest")
                or "splunk_rest" in str(inc)
            )
            for inc in includes
        ), "splunk_rest helper has no no_log; use uri with no_log or command with no_log"

    def test_license_check_never_registers_or_prints_response_body(self):
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "licenser" in text
        _plays, tasks = _plays_and_tasks()
        license_tasks = [
            (task, spec, no_log)
            for task, no_log in tasks
            for spec in [_uri_spec(task)]
            if _is_license_task(task, spec)
        ]
        assert license_tasks, "expected an ES license check"
        debug_blobs = [
            yaml.dump(task)
            for task, _no_log in tasks
            if task.get("ansible.builtin.debug") or task.get("debug")
        ]
        license_registers = []
        for task, spec, no_log in license_tasks:
            assert no_log is True, task.get("name")
            dump = yaml.dump(task)
            assert "ansible.builtin.debug" not in dump
            register = task.get("register")
            if register:
                license_registers.append(str(register))
                assert str(register).startswith("_"), register
        fail_tasks = [
            task
            for task, _no_log in tasks
            if task.get("ansible.builtin.fail") or task.get("fail")
        ]
        printed = "\n".join(debug_blobs + [yaml.dump(task) for task in fail_tasks])
        for register in license_registers:
            assert register not in printed
        # Summary / exported fact is present/absent only.
        assert "present" in text and "absent" in text
        fail_msgs = " ".join(
            str((task.get("ansible.builtin.fail") or task.get("fail") or {}).get("msg", ""))
            for task in fail_tasks
        )
        assert "<?xml" not in fail_msgs
        assert "license.xml" not in text.lower()

    def test_failing_checks_respect_fail_on_mismatch_info_checks_never_fail(self):
        """Failing set is 1-7, 9, 10; info set is 8, 11, 12."""
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "fail_on_mismatch" in text
        assert "Checks 1-7, 9, 10 reported no mismatches" in text
        assert "Checks 1-7 reported no mismatches" not in text
        _plays, tasks = _plays_and_tasks()
        fail_tasks = [
            task
            for task, _no_log in tasks
            if task.get("ansible.builtin.fail") or task.get("fail")
        ]
        assert fail_tasks, "expected a fail task gated on fail_on_mismatch"
        assert any("fail_on_mismatch" in str(task.get("when")) for task in fail_tasks)
        corr = [task for task, _no_log in tasks if _is_correlation_task(task)]
        assert corr, "expected informational correlation-search check"
        info_names = ("correlation", "messages", "splunkbase_newer")
        info_tasks = [
            task
            for task, _no_log in tasks
            if any(name in str(task.get("name", "")).lower() or name in yaml.dump(task).lower() for name in info_names)
            and (task.get("ansible.builtin.set_fact") or task.get("ansible.builtin.uri") or task.get("uri"))
        ]
        assert info_tasks
        for task in info_tasks:
            dump = yaml.dump(task)
            assert "ansible.builtin.fail" not in dump
            assert "ansible.builtin.assert" not in dump
            spec = _uri_spec(task)
            if spec is not None:
                assert task.get("failed_when") is False or "failed_when: false" in dump
        for task in fail_tasks:
            when = str(task.get("when"))
            dump = yaml.dump(task)
            assert "correlation" not in when.lower()
            assert "check 8" not in dump.lower()
            assert "check 11" not in dump.lower()
            assert "check 12" not in dump.lower()


def _load_inventory_mod():
    path = PROJECT_ROOT / "ansible/verification/list_es_archive_inventory.py"
    spec = importlib.util.spec_from_file_location("list_es_archive_inventory", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestListEsArchiveInventory:
    """Nested ES 8.x wrapper layout: SA-/DA- live under SplunkEnterpriseSecuritySuite."""

    def test_nested_install_dir_and_inner_spl(self, tmp_path: Path):
        install = tmp_path / "tree" / "SplunkEnterpriseSecuritySuite" / "install"
        sa = install / "SA-ThreatIntelligence" / "default"
        sa.mkdir(parents=True)
        (sa / "app.conf").write_text("[launcher]\nversion=1.0\n", encoding="utf-8")
        (sa / "indexes.conf").write_text("[threat]\nhomePath = volume:hot/threat\n", encoding="utf-8")
        inner_root = tmp_path / "inner" / "DA-ESS-AccessProtection" / "default"
        inner_root.mkdir(parents=True)
        (inner_root / "app.conf").write_text("[launcher]\nversion=1.0\n", encoding="utf-8")
        inner_spl = tmp_path / "DA-ESS-AccessProtection.spl"
        with tarfile.open(inner_spl, "w:gz") as handle:
            handle.add(inner_root.parent.parent, arcname="DA-ESS-AccessProtection")
        wrapper = tmp_path / "tree" / "SplunkEnterpriseSecuritySuite" / "install"
        wrapper.mkdir(parents=True, exist_ok=True)
        dest_inner = wrapper / "DA-ESS-AccessProtection.spl"
        dest_inner.write_bytes(inner_spl.read_bytes())
        archive = tmp_path / "es.spl"
        tree = tmp_path / "tree"
        with tarfile.open(archive, "w:gz") as handle:
            handle.add(tree / "SplunkEnterpriseSecuritySuite", arcname="SplunkEnterpriseSecuritySuite")

        mod = _load_inventory_mod()
        result = mod.inventory_from_archive(str(archive))
        assert "SA-ThreatIntelligence" in result["apps"]
        assert "DA-ESS-AccessProtection" in result["apps"]
        assert "threat" in result["indexes"]
        assert "SplunkEnterpriseSecuritySuite" not in result["apps"]
        assert "SA-ThreatIntelligence" in result["all_apps"]
        assert "DA-ESS-AccessProtection" in result["all_apps"]

    def test_versioned_nested_spl_names_canonicalize_to_installed_folders(self, tmp_path: Path):
        """ES 8.8 nested .spl stems include -8.8.0-build; installed apps do not."""
        install = tmp_path / "tree" / "SplunkEnterpriseSecuritySuite" / "install"
        install.mkdir(parents=True)
        inner_root = tmp_path / "inner" / "SA-NetworkProtection" / "default"
        inner_root.mkdir(parents=True)
        (inner_root / "app.conf").write_text("[launcher]\nversion=1.0\n", encoding="utf-8")
        inner_spl = tmp_path / "SA-NetworkProtection-8.8.0-306069.spl"
        with tarfile.open(inner_spl, "w:gz") as handle:
            handle.add(inner_root.parent.parent, arcname="SA-NetworkProtection")
        dest_inner = install / "SA-NetworkProtection-8.8.0-306069.spl"
        dest_inner.write_bytes(inner_spl.read_bytes())
        tim_root = tmp_path / "inner_tim" / "DA-ESS-TIM" / "default"
        tim_root.mkdir(parents=True)
        (tim_root / "app.conf").write_text("[launcher]\nversion=1.0\n", encoding="utf-8")
        tim_spl = tmp_path / "DA-ESS-TIM_8.8.0-1201.spl"
        with tarfile.open(tim_spl, "w:gz") as handle:
            handle.add(tim_root.parent.parent, arcname="DA-ESS-TIM")
        (install / "DA-ESS-TIM_8.8.0-1201.spl").write_bytes(tim_spl.read_bytes())
        archive = tmp_path / "es.spl"
        tree = tmp_path / "tree"
        with tarfile.open(archive, "w:gz") as handle:
            handle.add(tree / "SplunkEnterpriseSecuritySuite", arcname="SplunkEnterpriseSecuritySuite")

        mod = _load_inventory_mod()
        result = mod.inventory_from_archive(str(archive))
        assert "SA-NetworkProtection" in result["apps"]
        assert "DA-ESS-TIM" in result["apps"]
        assert "SA-NetworkProtection-8.8.0-306069" not in result["apps"]
        assert "DA-ESS-TIM_8.8.0-1201" not in result["apps"]

    def test_merged_indexes_conf_includes_nested_spl(self, tmp_path: Path):
        install = tmp_path / "tree" / "SplunkEnterpriseSecuritySuite" / "install"
        install.mkdir(parents=True)
        inner_root = tmp_path / "inner" / "SA-NetworkProtection" / "default"
        inner_root.mkdir(parents=True)
        (inner_root / "app.conf").write_text("[launcher]\nversion=1.0\n", encoding="utf-8")
        (inner_root / "indexes.conf").write_text("[network]\nhomePath = volume:hot/network\n", encoding="utf-8")
        inner_spl = tmp_path / "SA-NetworkProtection-8.8.0-306069.spl"
        with tarfile.open(inner_spl, "w:gz") as handle:
            handle.add(inner_root.parent.parent, arcname="SA-NetworkProtection")
        (install / "SA-NetworkProtection-8.8.0-306069.spl").write_bytes(inner_spl.read_bytes())
        archive = tmp_path / "es.spl"
        with tarfile.open(archive, "w:gz") as handle:
            handle.add(tmp_path / "tree" / "SplunkEnterpriseSecuritySuite", arcname="SplunkEnterpriseSecuritySuite")
        dest = tmp_path / "merged" / "indexes.conf"
        dest.parent.mkdir()
        mod = _load_inventory_mod()
        written = mod.write_merged_indexes_conf(str(archive), str(dest))
        assert dest.is_file()
        text = dest.read_text(encoding="utf-8")
        assert "[network]" in text
        assert "network" in written["indexes"]

    def test_all_apps_includes_nested_non_sa_da(self, tmp_path: Path):
        """Deployer verify needs CIM/MLTK/etc., not only SA-/DA- suite apps."""
        install = tmp_path / "tree" / "SplunkEnterpriseSecuritySuite" / "install"
        install.mkdir(parents=True)
        suite_default = tmp_path / "tree" / "SplunkEnterpriseSecuritySuite" / "default"
        suite_default.mkdir(parents=True)
        (suite_default / "app.conf").write_text("[launcher]\nversion=8.8.0\n", encoding="utf-8")
        inner_root = tmp_path / "inner" / "Splunk_SA_CIM" / "default"
        inner_root.mkdir(parents=True)
        (inner_root / "app.conf").write_text("[launcher]\nversion=5.0\n", encoding="utf-8")
        inner_spl = tmp_path / "Splunk_SA_CIM.spl"
        with tarfile.open(inner_spl, "w:gz") as handle:
            handle.add(inner_root.parent.parent, arcname="Splunk_SA_CIM")
        (install / "Splunk_SA_CIM.spl").write_bytes(inner_spl.read_bytes())
        archive = tmp_path / "es.spl"
        with tarfile.open(archive, "w:gz") as handle:
            handle.add(
                tmp_path / "tree" / "SplunkEnterpriseSecuritySuite",
                arcname="SplunkEnterpriseSecuritySuite",
            )
        mod = _load_inventory_mod()
        result = mod.inventory_from_archive(str(archive))
        assert "Splunk_SA_CIM" in result["all_apps"]
        assert "SplunkEnterpriseSecuritySuite" in result["all_apps"]
        assert "Splunk_SA_CIM" not in result["apps"]

    def test_missing_archive_returns_empty(self, tmp_path: Path):
        mod = _load_inventory_mod()
        result = mod.inventory_from_archive(str(tmp_path / "nope.spl"))
        assert result == {"apps": [], "indexes": [], "all_apps": []}


def _load_scanner_mod():
    path = PROJECT_ROOT / "ansible/verification/scan_es_installer_log.py"
    spec = importlib.util.spec_from_file_location("scan_es_installer_log", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestScanEsInstallerLog:
    """Standing unit checks for last-session essinstaller2.log ERROR counting."""

    def test_scanner_module_loads(self):
        assert (PROJECT_ROOT / "ansible/verification/scan_es_installer_log.py").is_file()
        mod = _load_scanner_mod()
        assert callable(mod.scan_installer_log)

    @pytest.mark.parametrize(
        "case,log_text,stamp_text,want_count,want_scope,want_status",
        [
            (
                "error_only_before_stamp",
                "2026-01-01 10:00:00,001 ERROR old failure auth=secret\n"
                "2026-01-01 12:00:00,001 INFO later ok\n",
                "2026-01-01 11:00:00",
                0,
                "since_stamp",
                "ok",
            ),
            (
                "error_after_stamp",
                "2026-01-01 10:00:00,001 ERROR old failure\n"
                "2026-01-01 12:00:00.002 ERROR new failure admin:hunter2\n",
                "2026-01-01 11:00:00",
                1,
                "since_stamp",
                "ok",
            ),
            (
                "traceback_continuation_inherits_time",
                "2026-01-01 12:00:00,001 INFO start\n"
                "Traceback (most recent call last):\n"
                "  File essinstall.py, line 1\n"
                "ERROR boom\n",
                "2026-01-01 11:00:00",
                1,
                "since_stamp",
                "ok",
            ),
            (
                "stamp_missing_whole_file",
                "2026-01-01 10:00:00 ERROR old\n2026-01-01 12:00:00 ERROR new\n",
                None,
                2,
                "whole_file",
                "ok",
            ),
            (
                "no_parseable_timestamps_whole_file",
                "installer failed\nERROR no clock\n",
                "2026-01-01 11:00:00",
                1,
                "whole_file",
                "ok",
            ),
            (
                "missing_log",
                None,
                "2026-01-01 11:00:00",
                0,
                "",
                "MISSING",
            ),
        ],
        ids=[
            "error_only_before_stamp",
            "error_after_stamp",
            "traceback_continuation_inherits_time",
            "stamp_missing_whole_file",
            "no_parseable_timestamps_whole_file",
            "missing_log",
        ],
    )
    def test_counts_errors_since_stamp(
        self,
        tmp_path: Path,
        case: str,
        log_text: str | None,
        stamp_text: str | None,
        want_count: int,
        want_scope: str,
        want_status: str,
    ):
        log_path = tmp_path / "essinstaller2.log"
        since_path = tmp_path / "es_essinstall_started"
        if log_text is not None:
            log_path.write_text(log_text, encoding="utf-8")
        if stamp_text is not None:
            since_path.write_text(stamp_text + "\n", encoding="utf-8")
        mod = _load_scanner_mod()
        result = mod.scan_installer_log(
            str(log_path),
            str(since_path) if stamp_text is not None else str(tmp_path / "missing_stamp"),
        )
        assert result["status"] == want_status, case
        assert result["count"] == want_count, case
        assert result["scope"] == want_scope, case
        last = result.get("last_error") or ""
        assert "auth=" not in last.lower() or "***" in last
        assert "admin:hunter2" not in last
        if "admin:" in last.lower():
            assert "admin:***" in last
