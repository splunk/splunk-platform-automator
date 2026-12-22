"""Live -v must not leak a planted CLI/uri/no_log sentinel through spa native output."""

from __future__ import annotations

import base64
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path

import pytest
import yaml

from spa.paths import resolve_spa_paths
from spa.playbooks import run_playbook
from spa.runlog import RunLog
from spa_testutil import min_env_vars

pytestmark = [pytest.mark.local, pytest.mark.ansible]

PROJECT = Path(__file__).resolve().parents[1]
WRAPPER_SRC = PROJECT / "ansible" / "roles" / "splunk_software" / "files" / "spa_splunk"
PLAYBOOK = PROJECT / "tests" / "fixtures" / "ansible_secret_sentinel" / "site.yml"
SECRET = "n0L0g88-auth-value"


class _AuthHandler(BaseHTTPRequestHandler):
    expected = ""
    got_auth = False

    def do_GET(self):
        header = self.headers.get("Authorization", "")
        if header == type(self).expected:
            type(self).got_auth = True
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_response(401)
        self.end_headers()

    def log_message(self, format, *args):
        return


def _fail_if_secret_in(text: str, where: str) -> None:
    leaked = SECRET in text
    assert not leaked, "sentinel appeared in %s" % where


def test_live_verbose_native_output_hides_wrapper_uri_and_nolog_sentinel(
    tmp_path, monkeypatch
):
    extra = min_env_vars(tmp_path)
    venv = PROJECT / "tests" / ".venv"
    monkeypatch.setenv("SPA_HOME", extra["SPA_HOME"])
    monkeypatch.setenv("SPA_ENV_DIR", extra["SPA_ENV_DIR"])
    monkeypatch.setenv("SPA_VENV_DIR", str(venv))
    ansible_tmp = tmp_path / "ansible_tmp"
    ansible_tmp.mkdir()
    monkeypatch.setenv("ANSIBLE_LOCAL_TEMP", str(ansible_tmp))
    monkeypatch.setenv("ANSIBLE_REMOTE_TEMP", str(ansible_tmp))
    monkeypatch.setenv("ANSIBLE_HOST_KEY_CHECKING", "False")

    splunk_home = tmp_path / "splunk_home"
    bin_dir = splunk_home / "bin"
    run_dir = splunk_home / "var" / "run"
    bin_dir.mkdir(parents=True)
    run_dir.mkdir(parents=True)
    shutil.copy2(WRAPPER_SRC, bin_dir / "spa_splunk")
    (bin_dir / "spa_splunk").chmod(0o755)
    fake_splunk = bin_dir / "splunk"
    fake_splunk.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "path = os.environ['SPA_TEST_ARGV_FILE']\n"
        "with open(path, 'w', encoding='utf-8') as handle:\n"
        "    json.dump(sys.argv[1:], handle)\n"
        "print(' '.join(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    fake_splunk.chmod(0o755)
    auth_file = run_dir / "spa_cli_auth"
    auth_file.write_text("admin:%s" % SECRET, encoding="utf-8")
    auth_file.chmod(0o600)
    argv_file = run_dir / "spa_test_argv.json"
    secret_dest = run_dir / "secret_result.txt"

    _AuthHandler.expected = "Basic " + base64.b64encode(
        ("admin:%s" % SECRET).encode("utf-8")
    ).decode("ascii")
    _AuthHandler.got_auth = False
    server = HTTPServer(("127.0.0.1", 0), _AuthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    listener_url = "http://127.0.0.1:%s" % server.server_address[1]
    vars_path = tmp_path / "sentinel_vars.yml"
    vars_path.write_text(
        yaml.safe_dump(
            {
                "spa_test_splunk_home": str(splunk_home),
                "spa_test_auth_file": str(auth_file),
                "spa_test_argv_file": str(argv_file),
                "spa_test_secret_dest": str(secret_dest),
                "spa_test_listener_url": listener_url,
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    paths = resolve_spa_paths(environ={**extra, "SPA_VENV_DIR": str(venv)})
    stderr = StringIO()
    log = RunLog(
        paths,
        "run",
        str(PLAYBOOK),
        agent=False,
        ansible_output=True,
        native_output=True,
        verbosity=1,
        heartbeat_seconds=0,
        stream=stderr,
    )
    rc = 1
    try:
        rc = run_playbook(
            PLAYBOOK,
            paths,
            extra=["-i", "localhost,", "-c", "local", "-e", "@%s" % vars_path],
            command="run",
            ansible_output=True,
            native_output=True,
            verbosity=1,
            run_log=log,
        )
    finally:
        log.finish(rc)
        server.shutdown()
        server.server_close()

    live = stderr.getvalue()
    transcript = log.jsonl_path.read_text(encoding="utf-8") if log.jsonl_path.is_file() else ""
    if rc != 0:
        pytest.fail("sentinel playbook failed")
    assert "PLAY [Issue 88 secret sentinel]" in live
    _fail_if_secret_in(live, "live native output")
    _fail_if_secret_in(transcript, "stored JSONL")
    assert "-auth ***" in live
    recorded = json.loads(argv_file.read_text(encoding="utf-8"))
    joined = " ".join(recorded)
    if SECRET not in joined:
        pytest.fail("wrapper did not pass auth file contents to splunk argv")
    assert _AuthHandler.got_auth, "uri task did not send basic auth to the listener"
    assert secret_dest.is_file(), "secret-result copy task did not write dest"
