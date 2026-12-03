"""Human bash and zsh completion. Agents are refused."""

import json
import os
import stat
import subprocess
import sys

import pytest

from spa.completion import complete, words_from_line
from spa_testutil import PROJECT_ROOT, SPA, run_spa, run_spa_inprocess, write_min_env

pytestmark = [pytest.mark.local, pytest.mark.cli]


_DIR_FLAGS = (
    "--start-dir",
    "--software-dir",
    "--baseconfig-dir",
    "--env-dir",
    "--apps-dir",
)
_FILE_FLAGS = ("--file", "--value-file", "--resolve-file")


def test_completion_zsh_prints_a_callback_and_not_the_schema():
    result = run_spa(["completion", "zsh"])
    assert result.returncode == 0, result.stderr
    # zsh CURRENT is 1-based; the callback index is 0-based, same as bash COMP_CWORD.
    assert 'spa --no-agent completion -- "$((CURRENT - 1))" "${words[@]}"' in result.stdout
    assert "compdef _spa spa" in result.stdout
    assert '[[ "${funcstack[1]-}" == _spa ]]' in result.stdout
    assert "compadd -Q" not in result.stdout
    assert "_files -/" in result.stdout
    assert "hosts ssh" not in result.stdout
    assert "COMMAND_SCHEMA" not in result.stdout
    assert "splunk_hosts" not in result.stdout


def test_completion_zsh_script_falls_back_to_paths():
    script = run_spa(["completion", "zsh"]).stdout
    for flag in _DIR_FLAGS:
        assert flag in script
    for flag in _FILE_FLAGS:
        assert flag in script
    assert "--from" in script
    assert "init" in script
    assert any(
        "_files" in line and "-/" not in line for line in script.splitlines()
    )
    assert "-*" in script
    assert "_files -/" in script
    assert "compadd -Q" not in script


def test_completion_bash_script_completes_paths():
    script = run_spa(["completion", "bash"]).stdout
    for flag in _DIR_FLAGS:
        assert flag in script
    for flag in _FILE_FLAGS:
        assert flag in script
    assert "--from" in script
    assert "init" in script
    assert "compgen -d" in script
    assert "compgen -f" in script
    assert "-o default" in script


def test_completion_zsh_eval_does_not_call_compadd(tmp_path):
    """Sourcing the function registers completion. It does not run compadd."""
    zsh = "/bin/zsh"
    if not os.path.exists(zsh):
        pytest.skip("zsh is not installed")
    result = run_spa(["completion", "zsh"])
    script = tmp_path / "spa.zsh"
    script.write_text(result.stdout, encoding="utf-8")
    loaded = subprocess.run(
        [zsh, "-f", "-c", "autoload -Uz compinit; compinit -u; source %s; echo OK" % script],
        capture_output=True,
        text=True,
    )
    assert loaded.returncode == 0, loaded.stderr
    assert "can only be called from completion function" not in loaded.stderr
    assert "OK" in loaded.stdout


def test_completion_zsh_without_compinit_does_not_error(tmp_path):
    zsh = "/bin/zsh"
    if not os.path.exists(zsh):
        pytest.skip("zsh is not installed")
    result = run_spa(["completion", "zsh"])
    script = tmp_path / "spa.zsh"
    script.write_text(result.stdout, encoding="utf-8")
    loaded = subprocess.run(
        [zsh, "-f", "-c", "source %s; echo OK" % script],
        capture_output=True,
        text=True,
    )
    assert loaded.returncode == 0, loaded.stderr
    assert "command not found: compdef" not in loaded.stderr
    assert "OK" in loaded.stdout


def test_completion_bash_prints_a_callback():
    result = run_spa(["completion", "bash"])
    assert result.returncode == 0, result.stderr
    assert 'spa --no-agent completion -- line "$COMP_POINT" "$COMP_LINE"' in result.stdout
    assert "compgen -d" in result.stdout
    assert "${COMP_WORDS[@]}" not in result.stdout
    assert "hosts ssh" not in result.stdout


def test_agent_completion_is_refused():
    result = run_spa(["completion", "zsh"], extra_env={"CURSOR_AGENT": "1"})
    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "data" not in payload
    assert "spa agent schema" in payload["error"]


def test_completion_help_is_the_install_page():
    result = run_spa_inprocess(["--no-agent", "completion", "--help"])
    assert result.returncode == 0
    assert 'eval "$(spa --no-agent completion zsh)"' in result.stdout
    assert "~/.zsh/completions/_spa" in result.stdout
    assert "compinit" in result.stdout
    assert "bash-completion 2" in result.stdout
    assert "does not edit" in result.stdout


def test_bare_completion_names_the_shells():
    result = run_spa(["completion"])
    assert result.returncode == 2
    assert "spa completion bash" in result.stderr
    assert "spa completion zsh" in result.stderr


def test_unknown_shell_names_the_shells():
    result = run_spa(["completion", "fish"])
    assert result.returncode == 2
    assert "bash" in result.stderr and "zsh" in result.stderr


def test_bare_completion_is_an_agent_usage_error():
    result = run_spa(["--agent", "completion"])
    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "data" not in payload
    assert "spa completion zsh" in payload["error"]
    assert "spa agent schema" in payload["error"]


def test_unknown_shell_in_agent_mode_names_the_schema():
    result = run_spa(["--agent", "completion", "fish"])
    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "data" not in payload
    assert "spa agent schema" in payload["error"]
    assert "spa completion zsh" in payload["error"]


def test_no_agent_completion_prints_when_an_agent_is_detected():
    result = run_spa(["--no-agent", "completion", "zsh"], extra_env={"CURSOR_AGENT": "1"})
    assert result.returncode == 0, result.stderr
    assert "compdef _spa spa" in result.stdout


def test_completion_offers_canonical_names_only():
    names = complete(["spa", ""], 1)
    assert "environment" in names
    assert "shell" in names
    assert "hosts" in names
    assert "completion" in names
    for alias in ("env", "sh", "cfg", "h", "feat", "features", "pro"):
        assert alias not in names
    assert "provider" in names
    assert "aws" not in names


def test_completion_omits_cup_when_not_installed(monkeypatch):
    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: None if name == "cup" else __import__("shutil").which(name),
    )
    names = complete(["spa", ""], 1)
    assert "cup" not in names


def test_completion_offers_cup_when_installed(monkeypatch):
    monkeypatch.setattr(
        "spa.cup.shutil.which",
        lambda name, **_k: "/usr/bin/cup" if name == "cup" else __import__("shutil").which(name),
    )
    names = complete(["spa", ""], 1)
    assert "cup" in names
    actions = complete(["spa", "cup", ""], 2)
    assert "list" in actions
    assert "connect" in actions


def test_completion_offers_provider_when_ccm_token_is_set(monkeypatch):
    monkeypatch.setenv("CCM_TOKEN", "test-ccm-pat-value")
    names = complete(["spa", ""], 1)
    assert "provider" in names
    assert "pro" not in names
    actions = complete(["spa", "provider", "ccm", ""], 3)
    assert "check-auth" in actions
    assert "survey" in actions
    hours = complete(["spa", "provider", "ccm", "operation-hours", "set", ""], 5)
    assert "manual" in hours
    assert "business_hours" in hours


def test_typed_alias_still_completes_the_canonical_subcommand():
    assert "explain" in complete(["spa", "cfg", ""], 2)
    assert "exp" not in complete(["spa", "config", ""], 2)


def test_aws_named_actions_are_offered_under_provider():
    children = complete(["spa", "provider", ""], 2)
    assert "aws" in children
    assert "ccm" in children
    actions = complete(["spa", "provider", "aws", ""], 3)
    for name in ("check-auth", "latest-ami", "describe-ami", "validate", "survey", "regions"):
        assert name in actions
    flags = complete(["spa", "provider", "aws", "latest-ami", "--"], 4)
    assert "--os" in flags
    assert "--region" in flags
    assert "--details" not in flags
    validate = complete(["spa", "provider", "aws", "validate", "--"], 4)
    assert "--details" in validate
    assert "--os" not in validate
    assert "check-auth" not in complete(["spa", "aws", ""], 2)


def test_flags_belong_to_the_command_being_typed():
    deploy = complete(["spa", "deploy", "--"], 2)
    assert "--hosts" in deploy
    assert "--markdown" not in deploy
    setting = complete(["spa", "config", "set", "--"], 3)
    assert "--yes" in setting
    assert "--hosts" not in setting


def test_doctor_provider_flag_is_completable():
    flags = complete(["spa", "doctor", "--"], 2)
    assert "--provider" in flags
    assert "--ccm" not in flags
    assert "--aws" not in flags
    assert "--virtualbox" not in flags
    names = complete(["spa", "doctor", "--provider", ""], 3)
    assert "ccm" in names
    assert "aws" in names
    assert "virtualbox" in names
    assert "external" in names


def test_provider_and_search_choices_come_from_the_schema():
    assert "virtualbox" in complete(["spa", "init", "--provider", "v"], 3)
    assert "aws" in complete(["spa", "environment", "set", "--provider", ""], 4)


def test_init_provider_tab_lists_shipped_providers():
    names = complete(["spa", "init", "--provider", ""], 3)
    assert "aws" in names
    assert "virtualbox" in names
    assert "external" in names
    assert "ccm" in names
    assert "external" in complete(["spa", "environment", "init", "--provider", ""], 4)
    assert "external" in complete(["spa", "environment", "set", "--provider", ""], 4)
    kinds = complete(["spa", "apps", "search", "--kind", ""], 4)
    assert "ta" in kinds
    assert "premium_itsi" in kinds
    assert "app" in complete(["spa", "apps", "search", "--type", ""], 4)


def test_callback_prints_canonical_names():
    result = run_spa(["--no-agent", "completion", "--", "1", "spa", ""])
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "environment" in lines
    assert "env" not in lines


def test_prefix_completes_the_current_config_token():
    found = complete(["spa", "config", "set", "splunk_def"], 3)
    assert "splunk_defaults" in found
    assert all("[]" not in item for item in found)


def test_exact_node_and_trailing_dot_offer_children():
    exact = complete(["spa", "config", "explain", "splunk_defaults"], 3)
    dotted = complete(["spa", "config", "explain", "splunk_defaults."], 3)
    assert "splunk_defaults.splunk_version" in exact
    assert "splunk_defaults.splunk_version" in dotted
    assert "splunk_defaults" not in exact
    assert all("[]" not in item for item in exact + dotted)


def test_per_host_path_keeps_the_real_selector():
    config = {"splunk_hosts": [{"name": "idx1", "roles": ["indexer"]}]}
    found = complete(["spa", "config", "get", "splunk_hosts[name=idx1]."], 3, config=config)
    assert "splunk_hosts[name=idx1].roles" in found
    assert all("[]" not in item for item in found)


def test_secret_values_and_env_names_are_not_offered():
    assert complete(["spa", "config", "set", "splunk_defaults.splunk_admin_password", ""], 4) == []
    assert complete(["spa", "config", "set", "--from-env", ""], 4) == []


def test_config_keys_takes_no_path():
    assert complete(["spa", "config", "keys", "splunk"], 3) == []


def test_hosts_and_roles_come_from_config_only(monkeypatch):
    def fail_run(*_args, **_kwargs):
        raise AssertionError("completion must not run a subprocess")

    monkeypatch.setattr(subprocess, "run", fail_run)
    config = {
        "splunk_hosts": [
            {"name": "idx1", "roles": ["indexer"]},
            {"iter": {"prefix": "sh", "numbers": "1..2"}, "roles": ["search_head"]},
        ]
    }
    flags = complete(["spa", "deploy", "--hosts", ""], 3, config=config)
    assert "idx1" in flags
    assert "sh1" in flags
    assert "indexer" in flags
    assert "search_head" in flags
    assert "idx1" in complete(["spa", "hosts", "ssh", "id"], 3, config=config)
    assert "idx1" in complete(["spa", "shell", "id"], 2, config=config)
    assert "idx1" in complete(["spa", "--env", "lab", "shell", "id"], 4, config=config)
    deploy_flags = complete(["spa", "--env", "lab", "deploy", "--"], 4, config=config)
    assert "--hosts" in deploy_flags


def test_missing_config_does_not_invent_hosts():
    result = run_spa(["completion", "--", "3", "spa", "deploy", "--hosts", ""])
    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_local_catalogs_complete_without_a_network():
    playbooks = complete(["spa", "run", ""], 2)
    assert "deploy_site" in playbooks
    examples = complete(["spa", "init", "--example", ""], 3)
    assert "single_node" in examples
    assert "list" not in complete(["spa", "run", "deploy_site", ""], 3)


def test_boolean_flags_do_not_consume_the_next_word():
    flags = complete(["spa", "venv", "create", "--environment", "--"], 4)
    assert "--yes" in flags
    packs = complete(["spa", "apps", "add", "--install-all-content-packs", "--"], 4)
    assert "--yes" in packs


def test_positional_choices_are_offered(monkeypatch):
    import spa.agent as agent

    monkeypatch.setattr(
        agent,
        "COMMAND_SCHEMA",
        {"commands": [{"name": "demo", "positionals": [{"name": "KIND", "choices": ["alpha", "beta"]}]}]},
    )
    assert complete(["spa", "demo", "a"], 2) == ["alpha"]


def test_line_mode_keeps_a_selector_in_one_word():
    line = "spa config explain splunk_hosts[name=idx1]."
    words, index = words_from_line(line, len(line))
    assert words[index] == "splunk_hosts[name=idx1]."
    result = run_spa(["completion", "--", "line", str(len(line)), line])
    assert result.returncode == 0
    assert "splunk_hosts[name=idx1].roles" in result.stdout.splitlines()


def test_typed_env_completes_that_environments_hosts(tmp_path):
    xdg = tmp_path / "xdg"
    (xdg / "spa").mkdir(parents=True)

    def make_env(name, host):
        dest = write_min_env(tmp_path / name)
        (dest / "config" / "splunk_config.yml").write_text(
            "splunk_hosts:\n  - name: %s\n    roles: [indexer]\n" % host,
            encoding="utf-8",
        )
        return dest

    default = make_env("default-lab", "from-default")
    other = make_env("other-lab", "from-other")
    (xdg / "spa" / "environments.yml").write_text(
        "default: default-lab\n"
        "environments:\n"
        "  default-lab:\n"
        "    path: %s\n"
        "  other-lab:\n"
        "    path: %s\n" % (default, other),
        encoding="utf-8",
    )
    result = run_spa(
        ["completion", "--", "4", "spa", "--env", "other-lab", "shell", ""],
        extra_env={
            "XDG_CONFIG_HOME": str(xdg),
            "SPA_ENV_DIR": str(default),
            "SPA_HOME": str(PROJECT_ROOT),
        },
    )
    assert result.returncode == 0, result.stderr
    assert "from-other" in result.stdout.splitlines()
    assert "from-default" not in result.stdout.splitlines()


def test_start_dir_is_a_root_flag_and_does_not_offer_commands():
    assert "--start-dir" in complete(["spa", "--"], 1)
    values = complete(["spa", "--start-dir", ""], 2)
    assert values == []
    assert "deploy" not in values


def test_bash_function_completes_a_command_and_a_directory(tmp_path):
    import shutil
    import stat

    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash is not installed")
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    spa = wrapper / "spa"
    spa.write_text(
        "#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, SPA),
        encoding="utf-8",
    )
    spa.chmod(spa.stat().st_mode | stat.S_IEXEC)
    folder = tmp_path / "mydir"
    folder.mkdir()
    script = run_spa(["completion", "bash"]).stdout
    program = """
set -e
source '%s'
line='spa dep'
COMP_LINE="$line"
COMP_POINT=${#line}
COMP_WORDS=(spa dep)
COMP_CWORD=1
_spa_completion
printf '%%s\\n' "${COMPREPLY[@]}"
COMP_LINE='spa --start-dir my'
COMP_POINT=${#COMP_LINE}
COMP_WORDS=(spa --start-dir my)
COMP_CWORD=2
_spa_completion
printf '%%s\\n' "${COMPREPLY[@]}"
""" % (tmp_path / "spa.bash")
    (tmp_path / "spa.bash").write_text(script, encoding="utf-8")
    (tmp_path / "run.bash").write_text(program, encoding="utf-8")
    loaded = subprocess.run(
        [bash, str(tmp_path / "run.bash")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(wrapper) + os.pathsep + os.environ.get("PATH", "")},
    )
    assert loaded.returncode == 0, loaded.stderr
    assert "deploy" in loaded.stdout.splitlines()
    assert "mydir" in loaded.stdout.splitlines()


def _bash_completion_harness(tmp_path):
    import shutil
    import stat

    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash is not installed")
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    spa = wrapper / "spa"
    spa.write_text(
        "#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, SPA),
        encoding="utf-8",
    )
    spa.chmod(spa.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "mydir").mkdir()
    (tmp_path / "myfile").write_text("x\n", encoding="utf-8")
    (tmp_path / "spa.bash").write_text(
        run_spa(["completion", "bash"]).stdout, encoding="utf-8"
    )
    return bash, str(wrapper) + os.pathsep + os.environ.get("PATH", "")


def test_bash_function_completes_directory_and_file_flags(tmp_path):
    bash, path = _bash_completion_harness(tmp_path)
    program = """
set -e
source '%s'
run() {
  COMP_LINE="$1"
  COMP_POINT=${#COMP_LINE}
  eval "COMP_WORDS=($2)"
  COMP_CWORD=$3
  COMPREPLY=()
  _spa_completion
  printf 'LINE %%s\\n' "$1"
  printf '%%s\\n' "${COMPREPLY[@]}"
}
run 'spa --software-dir my' 'spa --software-dir my' 2
run 'spa --baseconfig-dir my' 'spa --baseconfig-dir my' 2
run 'spa --apps-dir my' 'spa --apps-dir my' 2
run 'spa --env-dir my' 'spa --env-dir my' 2
run 'spa init --from my' 'spa init --from my' 3
run 'spa config merge --file my' 'spa config merge --file my' 4
run 'spa init my' 'spa init my' 2
run 'spa init ' 'spa init ""' 2
""" % (tmp_path / "spa.bash")
    (tmp_path / "run.bash").write_text(program, encoding="utf-8")
    loaded = subprocess.run(
        [bash, str(tmp_path / "run.bash")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": path},
    )
    assert loaded.returncode == 0, loaded.stderr
    chunks = loaded.stdout.split("LINE ")
    by_line = {block.split("\n", 1)[0]: block for block in chunks if block}
    software = by_line["spa --software-dir my"]
    assert "mydir" in software
    assert "myfile" not in software
    baseconfig = by_line["spa --baseconfig-dir my"]
    assert "mydir" in baseconfig
    assert "myfile" not in baseconfig
    apps = by_line["spa --apps-dir my"]
    assert "mydir" in apps
    assert "myfile" not in apps
    env_dir = by_line["spa --env-dir my"]
    assert "mydir" in env_dir
    assert "myfile" not in env_dir
    from_dir = by_line["spa init --from my"]
    assert "mydir" in from_dir
    assert "myfile" not in from_dir
    merge = by_line["spa config merge --file my"]
    assert "myfile" in merge
    init_dest = by_line["spa init my"]
    assert "mydir" in init_dest
    init_bare = by_line["spa init "]
    assert "list" in init_bare.splitlines()


def test_completion_zsh_function_falls_back_to_files(tmp_path):
    zsh = "/bin/zsh"
    if not os.path.exists(zsh):
        pytest.skip("zsh is not installed")
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    spa = wrapper / "spa"
    spa.write_text(
        "#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, SPA),
        encoding="utf-8",
    )
    spa.chmod(spa.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "spa.zsh").write_text(
        run_spa(["completion", "zsh"]).stdout, encoding="utf-8"
    )
    program = r"""
_files() {
  if [[ $1 == -/ ]]; then
    print -r -- SENTINEL_DIRS
  else
    print -r -- SENTINEL_FILES
  fi
}
compadd() {
  if [[ $1 == -a && -n $2 ]]; then
    print -r -- "SPA:${(j:|:)${(P)2}}"
  fi
}
source ./spa.zsh
print -r -- CASE_FILE
words=(spa config merge --file '')
CURRENT=5
_spa
print -r -- CASE_COPY
words=(spa hosts copy '')
CURRENT=4
_spa
print -r -- CASE_INIT
words=(spa init '')
CURRENT=3
_spa
print -r -- CASE_FLAG
words=(spa deploy --xyz)
CURRENT=3
_spa
"""
    (tmp_path / "run.zsh").write_text(program, encoding="utf-8")
    loaded = subprocess.run(
        [zsh, "-f", str(tmp_path / "run.zsh")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(wrapper) + os.pathsep + os.environ.get("PATH", "")},
    )
    assert loaded.returncode == 0, loaded.stderr
    chunks = loaded.stdout.split("CASE_")
    by_case = {block.split("\n", 1)[0]: block for block in chunks if block}
    assert "SENTINEL_FILES" in by_case["FILE"]
    assert "SENTINEL_DIRS" not in by_case["FILE"]
    assert "SENTINEL_FILES" in by_case["COPY"]
    assert "SENTINEL_DIRS" in by_case["INIT"]
    assert "list" in by_case["INIT"]
    assert "SENTINEL_FILES" not in by_case["FLAG"]
    assert "SENTINEL_DIRS" not in by_case["FLAG"]


def test_reset_paths_is_boolean_not_a_directory_flag():
    from spa.completion import _BASH, _BOOLEAN, _ZSH

    assert "--reset-paths" in _BOOLEAN
    for script in (
        _BASH,
        _ZSH,
        run_spa(["completion", "bash"]).stdout,
        run_spa(["completion", "zsh"]).stdout,
    ):
        dir_lines = [
            line
            for line in script.splitlines()
            if "--software-dir" in line and "--apps-dir" in line
        ]
        assert dir_lines
        for line in dir_lines:
            assert "--reset-paths" not in line


def test_environment_init_dir_flags_take_values():
    from spa.agent import COMMAND_SCHEMA

    by_name = {row["name"]: row for row in COMMAND_SCHEMA["commands"]}
    flags = {flag["long"]: flag for flag in by_name["environment init"]["flags"]}
    for name in ("--software-dir", "--baseconfig-dir", "--apps-dir", "--env-dir"):
        assert flags[name]["takes_value"] is True
        assert "completes_from" not in flags[name]
    assert "--reset-paths" in flags
    assert flags["--reset-paths"].get("takes_value") is not True
    assert "completes_from" not in flags["--reset-paths"]


def test_schema_flag_values_match_command_help():
    """Every flag shown in help takes a value only when completion says it does."""
    import re

    from spa.agent import COMMAND_SCHEMA
    from spa.completion import _takes_value

    def option_takes_value(text, flag):
        for line in text.splitlines():
            if not re.match(r"^  -\S", line):
                continue
            tokens = line.strip().split()
            if flag not in tokens:
                continue
            index = tokens.index(flag)
            if index + 1 >= len(tokens):
                return False
            nxt = tokens[index + 1]
            if nxt.startswith("-"):
                return False
            if nxt.startswith("{") or re.fullmatch(r"[A-Z0-9_.-]+", nxt):
                return True
            return False
        return None

    mismatches = []
    checked = 0
    for row in COMMAND_SCHEMA["commands"]:
        flags = [flag for flag in (row.get("flags") or []) if flag.get("long")]
        if not flags:
            continue
        result = run_spa_inprocess([*str(row["name"]).split(), "--help"])
        text = result.stdout + "\n" + result.stderr
        for flag in flags:
            seen = option_takes_value(text, str(flag["long"]))
            if seen is None:
                continue
            checked += 1
            if seen != _takes_value(flag):
                mismatches.append((row["name"], flag["long"], seen, _takes_value(flag)))
    assert checked > 100
    assert mismatches == []
