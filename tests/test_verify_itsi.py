"""Static contract for ansible/verification/verify_itsi.yml (premium_app: itsi health)."""

from __future__ import annotations

import yaml

from spa.paths import resolve_spa_paths
from spa.playbooks import catalog, parse_playbook_metadata
from spa_testutil import PROJECT_ROOT

import pytest

pytestmark = [pytest.mark.local]


PLAYBOOK = PROJECT_ROOT / "ansible/verification/verify_itsi.yml"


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


def _is_license_task(task, spec):
    name = str(task.get("name", "")).lower()
    url = str((spec or {}).get("url", "")).lower()
    return "licenser" in url or "licenser" in name


def _is_info_check_task(task):
    blob = yaml.dump(task).lower()
    name = str(task.get("name", "")).lower()
    markers = (
        "itoa",
        "kv collection",
        "kv_collection",
        "event_grouping_dispatch",
        "last dispatch",
        "da-itsi",
        "da_itsi",
        "documented-index",
        "documented_index",
        "splunkbase_newer",
        "splunkbase newer",
    )
    return any(marker in name or marker in blob for marker in markers)


class TestVerifyItsiPlaybook:
    """Standing static checks for the read-only ITSI health playbook."""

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
        assert "verification/verify_itsi" in joined

    def test_catalog_lists_verification_verify_itsi(self):
        names = {row["name"] for row in catalog(resolve_spa_paths(start_dir=str(PROJECT_ROOT)))}
        assert "verification/verify_itsi" in names

    def test_skips_when_no_installed_premium_app_itsi(self):
        _plays, tasks = _plays_and_tasks()
        end_play = [
            task
            for task, _no_log in tasks
            if (task.get("ansible.builtin.meta") or task.get("meta")) == "end_play"
        ]
        assert end_play, "expected meta: end_play when no installed premium_app: itsi"
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "premium_app" in text
        assert "itsi" in text.lower()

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
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "kvstore-status" not in text
        assert "kvstore/status" in text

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
        assert license_tasks, "expected an ITSI license check"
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
        assert "present" in text and "absent" in text
        fail_msgs = " ".join(
            str((task.get("ansible.builtin.fail") or task.get("fail") or {}).get("msg", ""))
            for task in fail_tasks
        )
        assert "<?xml" not in fail_msgs
        assert "license.xml" not in text.lower()

    def test_deployed_version_pin_play_runs_before_archive_resolve_and_only_overrides_latest(self):
        plays, tasks = _plays_and_tasks()
        play_names = [str(play.get("name", "")) for play in plays if isinstance(play, dict)]
        pin_idxs = [
            idx
            for idx, name in enumerate(play_names)
            if "pin" in name.lower() and "archive" in name.lower()
        ]
        assert pin_idxs, "expected a dedicated pin-archive-version play"
        resolve_idxs = []
        for idx, play in enumerate(plays):
            if not isinstance(play, dict):
                continue
            for task, _no_log in _walk_tasks(play.get("tasks") or []):
                inc = task.get("ansible.builtin.include_role") or task.get("include_role") or {}
                tasks_from = inc.get("tasks_from") if isinstance(inc, dict) else ""
                if "verify_resolve_itsi_archive_names" in str(tasks_from):
                    resolve_idxs.append(idx)
        assert resolve_idxs, "expected include of verify_resolve_itsi_archive_names.yml"
        assert max(pin_idxs) < min(resolve_idxs)
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "_row not in ['', 'latest']" in text
        assert "verify_resolve_itsi_archive_names.yml" in text
        pin_play = plays[pin_idxs[0]]
        pin_blob = yaml.dump(pin_play)
        assert "latest" in pin_blob
        assert "verify_resolve_itsi_archive_names" not in pin_blob

    def test_checks_11_12_use_merged_conf_rest_not_sa_itoa_local_files(self):
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "configs/conf-itsi_service_analyzer" in text
        assert "configs/conf-alert_actions" in text
        assert "SA-ITOA/local" not in text
        assert "SA-ITOA/local/" not in text

    def test_migration_and_itoa_count_404_are_na_or_info_not_mismatch(self):
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "migration/info" in text
        assert "itoa_interface/service/count" in text
        assert "itoa_interface/entity/count" in text
        _plays, tasks = _plays_and_tasks()
        migration_facts = [
            task
            for task, _no_log in tasks
            if "migration" in str(task.get("name", "")).lower()
            and (task.get("ansible.builtin.set_fact") or task.get("set_fact"))
        ]
        assert migration_facts, "expected a migration finding"
        migration_dump = "\n".join(yaml.dump(task) for task in migration_facts)
        assert "404" in migration_dump
        assert "'na'" in migration_dump or '"na"' in migration_dump or " na" in migration_dump
        assert "mismatch" in migration_dump
        itoa_facts = [
            task
            for task, _no_log in tasks
            if "itoa" in str(task.get("name", "")).lower()
            and "count" in str(task.get("name", "")).lower()
            and (task.get("ansible.builtin.set_fact") or task.get("set_fact"))
        ]
        assert itoa_facts, "expected informational ITOA count findings"
        itoa_dump = "\n".join(yaml.dump(task) for task in itoa_facts)
        assert "404" in itoa_dump
        assert "lookup=unavailable" in itoa_dump
        assert "info" in itoa_dump
        for task in itoa_facts:
            dump = yaml.dump(task)
            status_line = dump.lower()
            assert "status: mismatch" not in status_line
            assert "'mismatch'" not in dump or "lookup=unavailable" in dump

    def test_failing_checks_respect_fail_on_mismatch_info_checks_never_fail(self):
        """Failing set is 1-14; informational checks never fail."""
        text = PLAYBOOK.read_text(encoding="utf-8")
        assert "fail_on_mismatch" in text
        assert "Checks 1-14 reported no mismatches" in text
        _plays, tasks = _plays_and_tasks()
        fail_tasks = [
            task
            for task, _no_log in tasks
            if task.get("ansible.builtin.fail") or task.get("fail")
        ]
        assert fail_tasks, "expected a fail task gated on fail_on_mismatch"
        assert any("fail_on_mismatch" in str(task.get("when")) for task in fail_tasks)
        info_tasks = [
            task
            for task, _no_log in tasks
            if _is_info_check_task(task)
            and (
                task.get("ansible.builtin.set_fact")
                or task.get("set_fact")
                or task.get("ansible.builtin.uri")
                or task.get("uri")
            )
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
            dump = yaml.dump(task).lower()
            when = str(task.get("when")).lower()
            assert "itoa" not in when
            assert "splunkbase_newer" not in dump
            assert "documented" not in dump
            assert "check 15" not in dump

    def test_no_delete_or_non_get_against_itsi_migration_status(self):
        _plays, tasks = _plays_and_tasks()
        for task, _no_log in tasks:
            spec = _uri_spec(task)
            blob = yaml.dump(task).lower()
            method = ""
            url = ""
            if spec is not None:
                method = str(spec.get("method") or "GET").upper()
                url = str(spec.get("url") or "")
                assert method != "DELETE", task.get("name")
            if "itsi_migration_status" in blob or "itsi_migration_status" in url.lower():
                assert method in ("", "GET"), task.get("name")
            if "migration/info" in blob or "migration/info" in url.lower():
                assert method in ("", "GET"), task.get("name")
            if "itoa_interface" in blob or "itoa_interface" in url.lower():
                assert method in ("", "GET"), task.get("name")
