"""Resolve and run Ansible playbooks for `spa run` / provision / deploy / destroy."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import subprocess

import yaml

from spa.executil import apply_paths_env, tool_path
from spa.paths import SpaPaths, load_spa_yml, resolve_spa_paths

METADATA_SCHEMA = 1
CATEGORIES = frozenset({"deployment", "operations", "upgrade", "verification", "infrastructure"})
RISKS = frozenset({"read-only", "mutating", "destructive"})

# Custom playbooks in $SPA_ENV_DIR/ancustom need no .spa.yml entry.
DEFAULT_ENV_PLAYBOOK_DIR = "ancustom"

# 2.x / pre-3.0 stems → 3.0 names. Catalog lists the new stem only.
LEGACY_STEMS = {
    "start_splunk": "splunk_start",
    "stop_splunk": "splunk_stop",
    "restart_splunk": "splunk_restart",
    "run_splunk_command": "splunk_cli",
    "call_splunk_rest": "splunk_rest",
    "install_splunk": "splunk_install",
    "remove_splunk": "splunk_remove",
    "enable_splunkweb": "splunk_web_enable",
    "disable_stop_splunkweb": "splunk_web_disable",
    "add_splunk_license": "splunk_license",
    "backup_splunk_etc": "splunk_backup_etc",
    "cleanup_backup_dir": "splunk_backup_cleanup",
    "update_splunk_certs_web": "splunk_certs_web",
    "update_splunk_certs_inputs": "splunk_certs_inputs",
    "setup_splunk_roles": "splunk_setup_roles",
    "setup_splunk_conf": "splunk_setup_conf",
    "upgrade_splunk_shc_rolling": "upgrade_shc_rolling",
    "upgrade_splunk_idxc_rolling": "upgrade_idxc_rolling",
    "upgrade_splunk_dist_env": "upgrade_distributed",
    "provision_terraform_aws": "aws_provision",
    "destroy_terraform_aws": "aws_destroy",
    "wait_for_terraform_aws_hosts": "aws_wait_hosts",
    "deploy_splunk_apps": "splunk_apps_deploy",
    "remove_splunk_apps": "splunk_apps_remove",
    "run_apps_playbook": "splunk_apps_playbook_run",
    "install_ssh_keys": "ssh_keys",
    "test_ansible_prereqs": "ansible_check",
}


class PlaybookError(Exception):
    pass


class MetadataError(PlaybookError):
    """The # spa-run: comment block is missing required fields or invalid."""


def _safe_under(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _yml(path: Path) -> Optional[Path]:
    for suffix in (".yml", ".yaml"):
        probe = path if path.suffix in {".yml", ".yaml"} else path.with_suffix(suffix)
        if probe.is_file():
            return probe
    if path.is_file():
        return path
    return None


def list_framework_stems(home: Path) -> List[Tuple[str, str, Path]]:
    """Return (stem, source, path) for ansible/*.yml and verification/*.yml."""
    items: List[Tuple[str, str, Path]] = []
    ansible_dir = home / "ansible"
    if ansible_dir.is_dir():
        for path in sorted(ansible_dir.glob("*.yml")):
            items.append((path.stem, "ansible", path))
        ver = ansible_dir / "verification"
        if ver.is_dir():
            for path in sorted(ver.glob("*.yml")):
                items.append(("verification/" + path.stem, "verification", path))
    return items


def configured_playbook_dirs(
    env_dir: Path, extra_dirs: Optional[List[str]] = None
) -> List[Tuple[str, Path]]:
    """(name, folder) for the default folder, every `.spa.yml` entry, plus extras."""
    dirs = list(extra_dirs or [])
    if (env_dir / DEFAULT_ENV_PLAYBOOK_DIR).is_dir():
        dirs.append(DEFAULT_ENV_PLAYBOOK_DIR)
    yml = env_dir / ".spa.yml"
    if yml.is_file():
        configured = load_spa_yml(yml).get("playbook_dirs") or []
        if isinstance(configured, str):
            configured = [configured]
        dirs += [str(item) for item in configured]
    resolved: List[Tuple[str, Path]] = []
    seen = set()
    for name in dirs:
        name = name.strip().strip("/")
        if not name or name in seen:
            continue
        seen.add(name)
        resolved.append((name, (env_dir / name).resolve()))
    return resolved


def custom_playbook_dir_state(env_dir: Path) -> List[Dict[str, Any]]:
    """Report each configured custom playbook folder, usable or not.

    `spa run list` skips an unusable folder silently, so `spa validate` is
    where a typo in `playbook_dirs` has to become visible.
    """
    rows: List[Dict[str, Any]] = []
    for name, folder in configured_playbook_dirs(env_dir):
        row: Dict[str, Any] = {"dir": name, "path": str(folder), "ok": False}
        if not _safe_under(env_dir, folder):
            row["reason"] = "outside the environment directory"
        elif not folder.is_dir():
            row["reason"] = "directory not found"
        else:
            row["ok"] = True
            row["playbooks"] = len(list(folder.glob("*.yml")))
        rows.append(row)
    return rows


def list_env_stems(env_dir: Path, extra_dirs: Optional[List[str]] = None) -> List[Tuple[str, str, Path]]:
    items: List[Tuple[str, str, Path]] = []
    for name, folder in configured_playbook_dirs(env_dir, extra_dirs):
        if not _safe_under(env_dir, folder) or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.yml")):
            items.append((name + "/" + path.stem, "env", path))
    return items


def _stem_of(raw: str) -> str:
    name = Path(raw.strip()).name
    if name.endswith(".yml") or name.endswith(".yaml"):
        return Path(name).stem
    return name


def rewrite_legacy_name(raw: str) -> Tuple[str, Optional[str]]:
    """Map a pre-3.0 stem or ansible/<old>.yml path to the current name."""
    stripped = raw.strip()
    stem = _stem_of(stripped)
    new_stem = LEGACY_STEMS.get(stem)
    if not new_stem:
        return stripped, None
    path = Path(stripped)
    suffix = path.suffix if path.suffix in {".yml", ".yaml"} else ""
    if len(path.parts) > 1:
        rewritten = str(path.with_name(new_stem + (suffix or path.suffix)))
        if not suffix and not path.suffix:
            rewritten = str(Path(*path.parts[:-1]) / new_stem)
        return rewritten, stem
    return new_stem + suffix, stem


def parse_playbook_metadata(path: Path) -> Optional[Dict[str, Any]]:
    """Parse the leading # spa-run: YAML comment. None if the block is absent."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise MetadataError("Cannot read %s: %s" % (path, exc)) from exc
    block = _spa_run_comment_yaml(text)
    if block is None:
        return None
    try:
        loaded = yaml.safe_load(block)
    except yaml.YAMLError as exc:
        raise MetadataError("Invalid spa-run metadata in %s: %s" % (path, exc)) from exc
    if not isinstance(loaded, dict) or "spa-run" not in loaded:
        raise MetadataError("spa-run metadata in %s must be a mapping under spa-run:" % path)
    data = loaded["spa-run"]
    if not isinstance(data, dict):
        raise MetadataError("spa-run metadata in %s must be a mapping" % path)
    return _validate_metadata(data, path)


def _spa_run_comment_yaml(text: str) -> Optional[str]:
    lines = text.splitlines()
    index = 0
    if lines and lines[0].strip() == "---":
        index = 1
    body: List[str] = []
    in_block = False
    for line in lines[index:]:
        if line.strip() == "":
            if in_block:
                body.append("")
            continue
        if not line.lstrip().startswith("#"):
            break
        rest = line.lstrip()[1:]
        if rest.startswith(" "):
            rest = rest[1:]
        if not in_block:
            if rest.strip().startswith("spa-run:"):
                in_block = True
                body.append("spa-run:")
                after = rest.split("spa-run:", 1)[1]
                if after.strip():
                    body.append(after)
            continue
        if rest.startswith(" ") or rest.startswith("\t") or rest.strip() == "":
            body.append(rest)
            continue
        break
    if not in_block:
        return None
    return "\n".join(body)


def _validate_metadata(data: Dict[str, Any], path: Path) -> Dict[str, Any]:
    schema = data.get("schema")
    if schema != METADATA_SCHEMA:
        raise MetadataError(
            "%s: spa-run schema must be %s, got %r" % (path, METADATA_SCHEMA, schema)
        )
    summary = data.get("summary")
    description = data.get("description")
    category = data.get("category")
    risk = data.get("risk")
    if not isinstance(summary, str) or not summary.strip():
        raise MetadataError("%s: spa-run.summary is required" % path)
    if not isinstance(description, str) or not description.strip():
        raise MetadataError("%s: spa-run.description is required" % path)
    if category not in CATEGORIES:
        raise MetadataError(
            "%s: spa-run.category must be one of %s" % (path, ", ".join(sorted(CATEGORIES)))
        )
    if risk not in RISKS:
        raise MetadataError("%s: spa-run.risk must be one of %s" % (path, ", ".join(sorted(RISKS))))
    out: Dict[str, Any] = {
        "schema": schema,
        "summary": summary.strip(),
        "description": description.strip(),
        "category": category,
        "risk": risk,
        "requires_provisioned": False,
        "resolve_guest_urls": False,
    }
    provisioned = data.get("requires_provisioned")
    if provisioned is not None:
        if provisioned not in (True, False):
            raise MetadataError(
                "%s: spa-run.requires_provisioned must be a boolean" % path
            )
        out["requires_provisioned"] = provisioned
    resolve_guest_urls = data.get("resolve_guest_urls")
    if resolve_guest_urls is not None:
        if resolve_guest_urls not in (True, False):
            raise MetadataError(
                "%s: spa-run.resolve_guest_urls must be a boolean" % path
            )
        out["resolve_guest_urls"] = resolve_guest_urls
    requires = data.get("requires")
    if requires is not None:
        if not isinstance(requires, list) or not all(isinstance(item, str) for item in requires):
            raise MetadataError("%s: spa-run.requires must be a list of strings" % path)
        out["requires"] = requires
    inputs = data.get("inputs")
    if inputs is not None:
        if not isinstance(inputs, list):
            raise MetadataError("%s: spa-run.inputs must be a list" % path)
        out["inputs"] = inputs
    examples = data.get("examples")
    if examples is not None:
        if not isinstance(examples, list) or not all(isinstance(item, str) for item in examples):
            raise MetadataError("%s: spa-run.examples must be a list of strings" % path)
        out["examples"] = examples
    related_dir = data.get("related_dir")
    if related_dir is not None:
        if not isinstance(related_dir, str) or not related_dir.strip():
            raise MetadataError("%s: spa-run.related_dir must be a non-empty string" % path)
        out["related_dir"] = related_dir.strip()
    requires_binary = data.get("requires_binary")
    if requires_binary is not None:
        if not isinstance(requires_binary, str) or not requires_binary.strip():
            raise MetadataError(
                "%s: spa-run.requires_binary must be a non-empty string" % path
            )
        out["requires_binary"] = requires_binary.strip()
    return out


def required_binary_error(meta: Optional[Dict[str, Any]]) -> Optional[str]:
    """Error when spa-run.requires_binary is set and that binary is not on PATH."""
    binary = (meta or {}).get("requires_binary")
    if not binary:
        return None
    if str(binary) == "cup":
        from spa.cup import CUP_NOT_INSTALLED, cup_is_installed

        if cup_is_installed():
            return None
        return CUP_NOT_INSTALLED
    if shutil.which(str(binary)):
        return None
    return "%s not installed" % binary


def _row_from_stem(stem: str, source: str, path: Path, require_meta: bool) -> Dict[str, Any]:
    from spa.confirm import requires_confirmation

    row: Dict[str, Any] = {"name": stem, "source": source, "path": str(path)}
    meta = parse_playbook_metadata(path)
    if meta is None:
        row["metadata"] = None
        row["missing"] = True
        row["requires_confirmation"] = True
        row["requires_provisioned"] = False
        row["resolve_guest_urls"] = False
        if require_meta:
            raise MetadataError("Missing # spa-run: metadata in %s" % path)
        return row
    row["missing"] = False
    row["metadata"] = meta
    row["summary"] = meta["summary"]
    row["category"] = meta["category"]
    row["risk"] = meta["risk"]
    row["requires_confirmation"] = requires_confirmation(
        risk=meta["risk"], missing_metadata=False
    )
    row["requires_provisioned"] = bool(meta.get("requires_provisioned"))
    row["resolve_guest_urls"] = bool(meta.get("resolve_guest_urls"))
    return row


def catalog(paths: SpaPaths, extra_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    extra = [extra_dir] if extra_dir else None
    rows = []
    for stem, source, path in list_framework_stems(paths.spa_home):
        rows.append(_row_from_stem(stem, source, path, require_meta=True))
    for stem, source, path in list_env_stems(paths.spa_env_dir, extra):
        rows.append(_row_from_stem(stem, source, path, require_meta=False))
    return rows


def describe(
    name: str,
    paths: Optional[SpaPaths] = None,
    extra_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve a playbook and return metadata without running Ansible."""
    paths = paths or resolve_spa_paths()
    path, renamed_from, canonical = resolve_named(name, paths, extra_dir=extra_dir)
    source = "env"
    try:
        path.resolve().relative_to((paths.spa_home / "ansible" / "verification").resolve())
        source = "verification"
    except ValueError:
        try:
            path.resolve().relative_to((paths.spa_home / "ansible").resolve())
            source = "ansible"
        except ValueError:
            source = "env"
    require = source in {"ansible", "verification"}
    row = _row_from_stem(canonical, source, path, require_meta=require)
    if renamed_from:
        row["renamed_from"] = renamed_from
        row["use"] = canonical
    related_dir = ((row.get("metadata") or {}).get("related_dir") or "").strip()
    if related_dir == "apps_playbooks":
        from spa.app_playbooks import list_app_playbooks

        row["related_playbooks"] = list_app_playbooks(paths.spa_home)
    return row


def resolve_named(
    name: str,
    paths: Optional[SpaPaths] = None,
    extra_dir: Optional[str] = None,
) -> Tuple[Path, Optional[str], str]:
    """Return (path, legacy_stem_or_None, canonical_stem)."""
    paths = paths or resolve_spa_paths()
    rewritten, renamed_from = rewrite_legacy_name(name)
    found = _resolve_path(rewritten, paths, extra_dir=extra_dir)
    return found, renamed_from, _catalog_name(found, paths)


def _catalog_name(path: Path, paths: SpaPaths) -> str:
    ansible = (paths.spa_home / "ansible").resolve()
    resolved = path.resolve()
    try:
        rel = resolved.relative_to(ansible)
    except ValueError:
        try:
            rel = resolved.relative_to(paths.spa_env_dir.resolve())
            return str(rel.with_suffix(""))
        except ValueError:
            return path.stem
    if rel.parent.name == "verification" or str(rel).startswith("verification/"):
        return "verification/" + rel.stem
    return rel.stem


def resolve(name: str, paths: Optional[SpaPaths] = None, extra_dir: Optional[str] = None) -> Path:
    found, _renamed, _canonical = resolve_named(name, paths, extra_dir=extra_dir)
    return found


def _resolve_path(name: str, paths: SpaPaths, extra_dir: Optional[str] = None) -> Path:
    raw = name.strip()
    if raw.endswith(".yml") or raw.endswith(".yaml"):
        stem_path = Path(raw)
    else:
        stem_path = Path(raw)

    if stem_path.is_absolute():
        found = _yml(stem_path)
        if found:
            home_ansible = (paths.spa_home / "ansible").resolve()
            if _safe_under(home_ansible, found) or _safe_under(paths.spa_env_dir, found):
                return found
        raise PlaybookError("Playbook not allowed or not found: %s" % name)

    parts = Path(raw).parts
    if parts and parts[0] == "ansible":
        found = _yml(paths.spa_home / raw)
        if found and _safe_under(paths.spa_home / "ansible", found):
            return found
        raise PlaybookError("Unknown playbook: %s" % name)

    if parts and parts[0] == "verification":
        found = _yml(paths.spa_home / "ansible" / Path(*parts))
        if found:
            return found
        raise PlaybookError("Unknown playbook: %s" % name)

    if extra_dir and "/" not in raw and raw not in (".", ".."):
        found = _yml(paths.spa_env_dir / extra_dir / Path(raw).name)
        if found and _safe_under(paths.spa_env_dir, found):
            return found

    if "/" in raw:
        if ".." in parts:
            raise PlaybookError("Path escape is not allowed: %s" % name)
        found = _yml(paths.spa_env_dir / raw)
        if found and _safe_under(paths.spa_env_dir, found):
            return found
        raise PlaybookError("Unknown playbook: %s" % name)

    found = _yml(paths.spa_home / "ansible" / Path(raw).name)
    if found and found.parent == (paths.spa_home / "ansible"):
        return found
    raise PlaybookError("Unknown playbook: %s" % name)


def _software_extra_vars_path(
    paths: SpaPaths,
    *,
    resolve_guest_urls: bool = False,
    hosts: Optional[Sequence[str]] = None,
) -> Optional[str]:
    """Write run-scoped identities and non-GA basenames under SPA_ENV_DIR.

    CCM guest URLs are resolved for deploy and for playbooks with
    spa-run.resolve_guest_urls: true.
    GA identities are only for requested version latest, keyed by architecture.
    """
    from spa.preflight import load_config_mapping
    from spa.providers import provider_from_config
    from spa.software import (
        SoftwareError,
        install_identities,
        prerelease_basenames_for_config,
        prerelease_guest_urls_for_config,
        write_run_extra_vars,
    )

    config_file = Path(paths.config_file)
    if not config_file.is_file():
        return None
    try:
        cfg = load_config_mapping(config_file)
    except Exception:
        return None
    provider = provider_from_config(cfg)
    names = prerelease_basenames_for_config(Path(paths.software_dir), cfg)
    ga: Dict[str, Dict[str, Dict[str, str]]] = {}
    try:
        for row in install_identities(Path(paths.software_dir), cfg, provider=provider):
            if (row.get("channel") or "ga") != "ga":
                continue
            if (row.get("requested_version") or "") != "latest":
                continue
            product = str(row.get("product") or "")
            architecture = str(row.get("architecture") or "amd64")
            version = str(row.get("version") or "")
            build = str(row.get("build") or "")
            if not product or not version or not build:
                continue
            ga.setdefault(product, {})[architecture] = {
                "version": version,
                "build": build,
            }
    except SoftwareError:
        ga = {}
    urls: Dict[str, Dict[str, str]] = {}
    if resolve_guest_urls:
        urls = prerelease_guest_urls_for_config(
            Path(paths.software_dir), cfg, provider=provider, hosts=hosts
        )
    url_map = {product: row["url"] for product, row in urls.items() if row.get("url")}
    for product, row in urls.items():
        filename = row.get("filename")
        if filename and product not in names:
            names[product] = filename
    if not names and not ga and not url_map:
        return None
    return write_run_extra_vars(
        Path(paths.spa_env_dir),
        names,
        ga_identities=ga,
        prerelease_urls=url_map or None,
    )["path"]


def run_playbook(
    playbook: Path,
    paths: SpaPaths,
    extra: Optional[List[str]] = None,
    on_progress: Optional[Callable[[Dict[str, str]], None]] = None,
    command: str = "run",
    agent: bool = False,
    ansible_output: bool = False,
    native_output: bool = False,
    verbosity: int = 0,
    timestamps: bool = False,
    color: bool = False,
    run_log: Optional[Any] = None,
    *,
    resolve_guest_urls: bool = False,
    hosts: Optional[Sequence[str]] = None,
) -> int:
    apply_paths_env(paths)
    from spa.runlog import CALLBACK_EVENT_PREFIX, RunLog, redact
    from spa.software import cleanup_run_extra_vars

    extra_vars_path = None
    try:
        extra_vars_path = _software_extra_vars_path(
            paths, resolve_guest_urls=resolve_guest_urls, hosts=hosts
        )
        extra_args = list(extra or [])
        if extra_vars_path:
            extra_args.extend(["-e", "@%s" % extra_vars_path])
        cmd = [tool_path(paths, "ansible-playbook"), str(playbook)]
        if extra_args:
            cmd.extend(extra_args)
        if verbosity:
            cmd.append("-" + ("v" * verbosity))
        log = run_log or RunLog(
            paths,
            command=command,
            playbook=str(playbook),
            agent=agent,
            ansible_output=ansible_output,
            native_output=native_output,
            verbosity=verbosity,
            timestamps=timestamps,
            color=color,
        )
        native = bool(ansible_output or native_output or verbosity) and not agent
        # Only -v is the byte-for-byte debugging view; --ansible-output stays masked.
        native_raw = bool(native_output or verbosity)
        log.native_output = native
        log.timestamps = bool(timestamps) and not agent
        log.force_color = bool(color) and not agent
        env = os.environ.copy()
        # Keep structured events in the aggregate spa_jsonl callback.  The default
        # stdout callback remains available for a human-requested native live view.
        env["ANSIBLE_STDOUT_CALLBACK"] = "default"
        # The callback writes to stderr while Ansible's native formatter writes to
        # stdout. Both share one pipe below; disable Python buffering so pipe order
        # reflects the order in which Ansible produced the two streams.
        env["PYTHONUNBUFFERED"] = "1"
        enabled_callbacks = [
            item.strip()
            for item in env.get("ANSIBLE_CALLBACKS_ENABLED", "").split(",")
            if item.strip()
        ]
        if "spa_jsonl" not in enabled_callbacks:
            enabled_callbacks.append("spa_jsonl")
        env["ANSIBLE_CALLBACKS_ENABLED"] = ",".join(enabled_callbacks)
        # Ansible writes into a pipe, so it only colors when told to. Keep its color for
        # the native human stream and off when only JSONL/compact progress consume it.
        env["ANSIBLE_FORCE_COLOR"] = (
            "1" if native and getattr(log, "wants_color", False) else "0"
        )
        if not ansible_output:
            env["ANSIBLE_DISPLAY_SKIPPED_HOSTS"] = "false"
        callback_dir = str(paths.spa_home / "ansible" / "plugins" / "callback")
        existing = env.get("ANSIBLE_CALLBACK_PLUGINS", "")
        if callback_dir not in existing.split(os.pathsep):
            env["ANSIBLE_CALLBACK_PLUGINS"] = (
                callback_dir + (os.pathsep + existing if existing else "")
            )
        log.start_heartbeat()
        proc = subprocess.Popen(
            cmd,
            cwd=str(paths.spa_home),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if line.startswith(CALLBACK_EVENT_PREFIX):
                    callback_line = line[len(CALLBACK_EVENT_PREFIX) :]
                    log.consume_callback_line(callback_line)
                    if on_progress:
                        on_progress(
                            {
                                "type": "line",
                                "stream": "stderr",
                                "line": callback_line.rstrip("\n"),
                            }
                        )
                    continue
                stored = log.consume_ansible_output(line)
                if native:
                    log.emit_native_output(
                        line if native_raw else redact(line),
                        event_time=str(stored.get("time") or ""),
                    )
            rc = proc.wait()
        except KeyboardInterrupt:
            _reap_playbook_process(proc)
            if run_log is None:
                log.finish(130)
            return 130
        if run_log is None:
            log.finish(rc)
        return rc
    finally:
        cleanup_run_extra_vars(extra_vars_path)


def _reap_playbook_process(proc: subprocess.Popen) -> None:
    """Close the pipe and wait/terminate/kill ansible-playbook after Ctrl-C."""
    if proc.stdout is not None:
        proc.stdout.close()
    try:
        proc.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        proc.terminate()
    try:
        proc.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        proc.kill()
    proc.wait()
