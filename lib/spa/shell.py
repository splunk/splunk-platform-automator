import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone


class ShellError(RuntimeError):
    """Inventory or host lookup failed (library path; CLI still may sys.exit)."""


class ShellArgumentParser(argparse.ArgumentParser):
    """Agent mode prints the spa envelope for usage errors."""

    json_errors = False

    def error(self, message: str) -> None:
        if type(self).json_errors:
            from spa.agent import emit

            emit(False, error=message, as_agent=True)
            self.exit(2)
        self.print_usage(sys.stderr)
        self.exit(2, "%s: error: %s\n" % (self.prog, message))


def apply_spa_env():
    """Export SPA_HOME / SPA_ENV_DIR / ANSIBLE_* so inventory uses the env, not the clone."""
    from spa.executil import apply_paths_env
    from spa.paths import resolve_spa_paths

    apply_paths_env(resolve_spa_paths())



def get_inventory_data():
    """Retrieves inventory data from ansible-inventory."""
    try:
        from spa.executil import tool_path
        from spa.paths import resolve_spa_paths

        inventory_bin = tool_path(resolve_spa_paths(), "ansible-inventory")
        result = subprocess.run(
            [inventory_bin, "--list"],
            capture_output=True,
            text=True,
            check=True,
        )
        output = result.stdout
        # JSON should start with {
        if '{' in output:
             output = output[output.find('{'):]
        return json.loads(output)
    except subprocess.CalledProcessError as e:
        raise ShellError("Error running ansible-inventory: %s" % (e.stderr or e)) from e
    except FileNotFoundError as e:
        raise ShellError("Error: %s not found. Run: spa doctor" % (e.filename or "ansible-inventory")) from e
    except json.JSONDecodeError as e:
        raise ShellError("Error parsing inventory JSON: %s" % e) from e

def get_host_vars(inventory, hostname):
    """Finds variables for a specific host in the inventory."""
    # Check if host exists in _meta (common in dynamic inventory)
    if '_meta' in inventory and 'hostvars' in inventory['_meta']:
        if hostname in inventory['_meta']['hostvars']:
            return inventory['_meta']['hostvars'][hostname]
    
    return {}


def _fact_cache_directory(paths=None) -> str:
    """Directory of Ansible's jsonfile fact cache. Env overrides ansible.cfg."""
    configured = (os.environ.get("ANSIBLE_CACHE_PLUGIN_CONNECTION") or "").strip()
    if configured:
        return configured
    cfg_path = (os.environ.get("ANSIBLE_CONFIG") or "").strip()
    if not cfg_path and paths is not None:
        home = getattr(paths, "spa_home", None)
        if home:
            cfg_path = os.path.join(str(home), "ansible.cfg")
    if cfg_path and os.path.isfile(cfg_path):
        import configparser

        parser = configparser.ConfigParser()
        parser.read(cfg_path)
        if parser.has_option("defaults", "fact_caching_connection"):
            return parser.get("defaults", "fact_caching_connection").strip()
    return "/tmp/ansible_facts"


def _cache_file_is_host(filename: str, hostname: str) -> bool:
    """True for ``hostname`` and Ansible's schema-prefixed ``s1_hostname``."""
    if not hostname or not filename.endswith(hostname):
        return False
    prefix = filename[: -len(hostname)]
    return prefix == "" or prefix.endswith("_")


def drop_discovered_interpreter_cache(hosts, paths=None) -> None:
    """Drop cached ``discovered_interpreter_python`` so the next module rediscovers it.

    Ansible 2.21 stores that fact as ``s<schema>_<hostname>`` under the jsonfile
    cache. A later host with the same inventory name otherwise keeps the old
    interpreter path, and ``ansible`` ping never looks again.
    """
    directory = _fact_cache_directory(paths)
    if not directory or not os.path.isdir(directory):
        return
    for name in hosts or []:
        hostname = str(name)
        try:
            filenames = os.listdir(directory)
        except OSError:
            return
        for filename in filenames:
            if not _cache_file_is_host(filename, hostname):
                continue
            path = os.path.join(directory, filename)
            try:
                with open(path, encoding="utf-8") as handle:
                    text = handle.read()
            except OSError:
                continue
            if "discovered_interpreter_python" not in text:
                continue
            try:
                os.remove(path)
            except OSError:
                continue


def _ansible_message(data):
    """First line of an Ansible result, with key material left out."""
    if not isinstance(data, dict):
        return ""
    for key in ("msg", "module_stderr", "stderr"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        line = value.strip().splitlines()[0].strip()
        if "PRIVATE KEY" in line or "BEGIN " in line:
            return ""
        return line[:200]
    return ""


def _ping_row(name, data, become):
    """One host result. ``become`` is None when this ping did not request sudo."""
    become_value = False if become else None
    message = _ansible_message(data)
    if not isinstance(data, dict):
        return {"name": name, "ok": False, "ssh": False, "become": become_value, "message": ""}
    if data.get("unreachable"):
        return {"name": name, "ok": False, "ssh": False, "become": become_value, "message": message}
    if data.get("failed") or data.get("ping") != "pong":
        return {"name": name, "ok": False, "ssh": True, "become": become_value, "message": message}
    return {
        "name": name,
        "ok": True,
        "ssh": True,
        "become": True if become else None,
        "message": "",
    }


def _ansible_stderr_problem(stderr):
    """Inventory/controller failure from ansible stderr. Host SSH errors stay in --tree files."""
    import re

    text = re.sub(r"\x1b\[[0-9;]*m", "", stderr or "")
    for raw in text.splitlines():
        line = raw.strip()
        if "Failed to parse inventory" in line or "No inventory was parsed" in line:
            if "]: " in line:
                line = line.split("]: ", 1)[1]
            return line[:400]
    return None


def _ansible_tree(hosts, module, module_args=None, become=False, paths=None, run=None):
    """Run one ad-hoc module and return ``({name: result or None}, problem)``."""
    names = [str(host) for host in hosts or []]
    if not names:
        return {}, None

    import shutil
    import tempfile

    from spa.executil import ToolNotFound, tool_path
    from spa.paths import resolve_spa_paths

    try:
        ansible_bin = tool_path(paths or resolve_spa_paths(), "ansible")
    except ToolNotFound as exc:
        return {}, str(exc)

    temp_dir = tempfile.mkdtemp(prefix="spash_ansible_")
    try:
        cmd = [ansible_bin, "all", "--limit", ":".join(names), "-m", module]
        if module_args:
            cmd.extend(["-a", module_args])
        cmd.extend(["--tree", temp_dir])
        if become:
            cmd.extend(["-b", "--become-user", "root"])
        result = None
        try:
            if run is not None:
                run(cmd, temp_dir)
            else:
                result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            return {}, "%s not found. Repair it: spa venv rebuild --shared --yes" % ansible_bin
        parsed = {}
        for name in names:
            filepath = os.path.join(temp_dir, name)
            data = None
            if os.path.isfile(filepath):
                try:
                    with open(filepath, encoding="utf-8") as handle:
                        data = json.load(handle)
                except (json.JSONDecodeError, OSError):
                    data = None
            parsed[name] = data
        if result is not None and not any(
            isinstance(parsed.get(name), dict) for name in names
        ):
            problem = _ansible_stderr_problem(result.stderr or "")
            if problem or result.returncode != 0:
                return {}, problem or ("ansible exited %s" % result.returncode)
        return parsed, None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _architecture_fact(data):
    if not isinstance(data, dict) or data.get("unreachable") or data.get("failed"):
        return None
    facts = data.get("ansible_facts")
    if isinstance(facts, dict) and facts.get("ansible_architecture"):
        return str(facts["ansible_architecture"])
    if data.get("ansible_architecture"):
        return str(data["ansible_architecture"])
    return None


def ansible_ping(hosts, paths=None, become=False, run=None):
    """Ansible ping for these hosts. Captures Ansible output and prints nothing.

    Returns ``(rows, problem)``. ``problem`` is set when Ansible itself cannot
    start. Each row is ``name``, ``ok``, ``ssh``, ``become``, and ``message``.
    """
    names = [str(host) for host in hosts or []]
    parsed, problem = _ansible_tree(names, "ping", become=become, paths=paths, run=run)
    if problem:
        return [], problem
    return [_ping_row(name, parsed.get(name), become) for name in names], None


def ansible_architecture(hosts, paths=None, run=None):
    """Machine ``ansible_architecture`` for these hosts. Does not use become.

    Returns ``({name: architecture or None}, problem)``.
    """
    names = [str(host) for host in hosts or []]
    parsed, problem = _ansible_tree(
        names,
        "setup",
        module_args="filter=ansible_architecture",
        paths=paths,
        run=run,
    )
    if problem:
        return {}, problem
    return {name: _architecture_fact(parsed.get(name)) for name in names}, None


def check_ansible_status(hosts, paths=None):
    """Ansible ping without become, as the words ``spa hosts list --status`` shows."""
    if not hosts:
        return {}
    rows, problem = ansible_ping(hosts, paths=paths, become=False)
    if problem:
        print("Warning: %s" % problem, file=sys.stderr)
        return {}
    status = {}
    for row in rows:
        if row["ok"]:
            status[row["name"]] = "Success"
        elif row["ssh"]:
            status[row["name"]] = "Failed"
        else:
            status[row["name"]] = "Unreachable"
    return status

def get_provider_status(paths=None):
    """Return provider status without coupling shell UX to a cloud SDK."""
    from spa.paths import resolve_spa_paths
    from spa.providers import ProviderError, get_provider

    paths = paths or resolve_spa_paths()
    try:
        provider = get_provider(paths)
    except ProviderError as exc:
        return {"name": None, "hosts": {}, "error": str(exc)}
    status_fn = getattr(provider, "host_status", None)
    if status_fn is None:
        return {
            "name": provider.name,
            "hosts": {},
            "error": "%s provider does not expose host status." % provider.name,
        }
    try:
        hosts = status_fn()
    except ProviderError as exc:
        return {"name": provider.name, "hosts": {}, "error": str(exc)}
    try:
        from spa.providers import load_deployment_config
        from spa.providers.classify import classify_hostnames
        from spa.providers.external import Provider as ExternalProvider

        _managed, external = classify_hostnames(load_deployment_config(paths))
        if external:
            external_provider = ExternalProvider(paths, {})
            for name in external:
                if name not in hosts:
                    hosts[name] = external_provider.host_status(name)
    except Exception:
        pass
    return {"name": provider.name, "hosts": hosts, "error": None}


def _provider_record(host, inventory, provider_hosts):
    host_vars = get_host_vars(inventory, host)
    identifiers = (
        host,
        host_vars.get("ansible_host"),
        host_vars.get("public_dns_name"),
        host_vars.get("public_ip"),
        host_vars.get("private_dns_name"),
        host_vars.get("private_ip"),
        host_vars.get("instance_id"),
    )
    for identifier in identifiers:
        if identifier and str(identifier) in provider_hosts:
            return provider_hosts[str(identifier)]
    return None


def host_report(
    inventory, verbose=False, paths=None, provider_snapshot=None, runtime=True
):
    """Return hosts plus optional provider and Ansible runtime status."""
    hosts = set()
    if "_meta" in inventory and "hostvars" in inventory["_meta"]:
        hosts.update(inventory["_meta"]["hostvars"].keys())
    else:
        for group in inventory:
            if group == "_meta":
                continue
            if "hosts" in inventory[group]:
                hosts.update(inventory[group]["hosts"])

    hosts_sorted = sorted(list(hosts))
    ansible_status = {}
    provider = {"name": None, "hosts": {}, "error": None}
    if verbose and runtime:
        provider = provider_snapshot or get_provider_status(paths)
        provider_hosts = provider.get("hosts") or {}
        hosts_to_ping = []
        for host in hosts_sorted:
            record = _provider_record(host, inventory, provider_hosts)
            if record and record.get("reachable") is False:
                ansible_status[host] = "N/A"
            else:
                hosts_to_ping.append(host)
        if hosts_to_ping:
            ping_results = check_ansible_status(hosts_to_ping, paths=paths)
            ansible_status.update(ping_results)
    elif verbose:
        ansible_status = {host: "unprovisioned" for host in hosts_sorted}

    rows = []
    for host in hosts_sorted:
        roles = []
        for group in inventory:
            if group.startswith("role_"):
                if "hosts" in inventory[group] and host in inventory[group]["hosts"]:
                    role_name = group[5:].replace("_", " ").title()
                    roles.append(role_name)
        roles.sort()
        row = {"name": host, "roles": roles}
        if verbose:
            row["ansible"] = ansible_status.get(host, "N/A")
            if not runtime:
                row["provider_status"] = "unprovisioned"
            else:
                record = _provider_record(host, inventory, provider.get("hosts") or {})
                if record:
                    row["provider"] = provider.get("name")
                    row["provider_status"] = record.get("state")
                    if record.get("ttl"):
                        row["ttl"] = record["ttl"]
        rows.append(row)
    return {
        "provider": provider.get("name"),
        "provider_error": provider.get("error"),
        "hosts": rows,
    }


def host_listing(inventory, verbose=False, paths=None, provider_snapshot=None):
    """Return structured host rows (compatibility wrapper)."""
    return host_report(
        inventory,
        verbose=verbose,
        paths=paths,
        provider_snapshot=provider_snapshot,
    )["hosts"]


def filter_report(report, names):
    """Keep only named hosts in a host_report payload."""
    if not names:
        return report
    wanted = set(names)
    filtered = dict(report)
    filtered["hosts"] = [row for row in report.get("hosts") or [] if row.get("name") in wanted]
    filtered["resolved_hosts"] = list(names)
    return filtered


def format_ttl_local(stamp):
    """Render a CCM UTC ttl stamp in the controller local timezone."""
    raw = str(stamp or "")
    if not raw:
        return raw
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone()
    zone = local.strftime("%Z") or local.strftime("%z")
    text = local.strftime("%A, %d %b %Y at %H:%M")
    if zone:
        return "%s %s" % (text, zone)
    return text


def format_host_status(row):
    """Human suffix for spa hosts list --status."""
    if row.get("ansible") == "unprovisioned" or row.get("provider_status") == "unprovisioned":
        return " - unprovisioned"
    provider_status = ""
    if row.get("provider_status"):
        provider_status = ", %s: %s" % (
            str(row.get("provider") or "provider").upper(),
            row["provider_status"],
        )
    if row.get("ansible") or row.get("provider_status"):
        suffix = " - Ansible: %s%s" % (row.get("ansible", "N/A"), provider_status)
        if row.get("ttl"):
            suffix += ", expires %s" % format_ttl_local(row["ttl"])
        return suffix
    return ""


def list_hosts(inventory, verbose=False, paths=None, names=None):
    """Lists all hosts in the inventory with their roles."""
    report = filter_report(
        host_report(inventory, verbose=verbose, paths=paths),
        names,
    )
    if verbose and report.get("provider"):
        print("Checking %s status..." % report["provider"].upper(), file=sys.stderr)
    if verbose and report.get("provider_error"):
        print("Warning: %s" % report["provider_error"], file=sys.stderr)
    for row in report["hosts"]:
        roles_str = ""
        if row.get("roles"):
            roles_str = " (%s)" % ", ".join(row["roles"])
        extra_info = ""
        if verbose:
            extra_info = format_host_status(row)
        print("%s%s%s" % (row["name"], roles_str, extra_info))

def resolve_connection_details(target_host, inventory):
    """Resolves a target host alias to connection details."""
    host_vars = get_host_vars(inventory, target_host)
    if not host_vars:
        return None

    # Resolve connection details
    # Priority: ansible_host > public_dns_name > target_host
    real_host = host_vars.get('ansible_host') or host_vars.get('public_dns_name') or target_host
    
    # User resolution
    # Priority: ansible_user
    user = host_vars.get('ansible_user')

    # Key resolution
    # Priority: ansible_ssh_private_key_file
    key_file = host_vars.get('ansible_ssh_private_key_file')

    if key_file:
         # Expand user path for key file
         key_file = os.path.expanduser(key_file)
    
    # Proxy (Jump Host)
    ssh_common_args = host_vars.get('ansible_ssh_common_args', '')
    
    return {
        'real_host': real_host,
        'user': user,
        'key_file': key_file,
        'ssh_common_args': ssh_common_args
    }

COPY_EXAMPLES = """Path syntax:
  HOST:PATH   a path on an env host, using the inventory name (idx1:/tmp/)
  PATH        a path on this machine

Examples:
  spa hosts copy app.tgz idx1:/tmp/
  spa hosts copy idx1:/opt/splunk/etc/system/local/server.conf .
  spa hosts copy cm:/opt/splunk/var/log/splunk/splunkd.log ./cm-splunkd.log
  spa hosts copy -r ./myapp idx1:/tmp/
  spa hosts copy -- -p app.tgz idx1:/tmp/         (other scp flags after --)

Names come from spa hosts list; user and SSH key come from the inventory.
One remote host per run; repeat the command for the next host."""


def run_scp(cmd_args, inventory=None):
    """Exec scp, resolving HOST:PATH against inventory. scp flags may lead."""
    if inventory is None:
        inventory = get_inventory_data()
    all_hosts = []
    if '_meta' in inventory and 'hostvars' in inventory['_meta']:
        all_hosts = list(inventory['_meta']['hostvars'].keys())

    scp_cmd = ['scp']
    resolved_details = None
    processed_args = []
    options = []

    for arg in cmd_args:
        # Simple heuristic for remote path: has colon and starts with a known host
        if ':' in arg:
            parts = arg.split(':', 1)
            candidate_host = parts[0]
            path = parts[1]

            if candidate_host in all_hosts:
                if not resolved_details:
                    resolved_details = resolve_connection_details(candidate_host, inventory)

                if resolved_details:
                    # Replace alias with real connection string
                    # user@host:path
                    remote_str = resolved_details['real_host']
                    if resolved_details['user']:
                        remote_str = f"{resolved_details['user']}@{remote_str}"
                    processed_args.append(f"{remote_str}:{path}")
                    continue
        # scp uses getopt: its own flags must come before the paths.
        if arg.startswith('-') and not processed_args:
            options.append(arg)
            continue

        processed_args.append(arg)

    # Build scp command
    if resolved_details:
        if resolved_details['key_file']:
            if os.path.exists(resolved_details['key_file']):
                scp_cmd.extend(['-i', resolved_details['key_file']])
            else:
                print(f"Warning: Private key file '{resolved_details['key_file']}' not found.", file=sys.stderr)

        if resolved_details['ssh_common_args']:
            scp_cmd.extend(resolved_details['ssh_common_args'].split())

    # Add strict host key checking=no for convenience
    scp_cmd.extend(['-o', 'StrictHostKeyChecking=no'])
    scp_cmd.extend(['-o', 'UserKnownHostsFile=/dev/null'])

    scp_cmd.extend(options)
    scp_cmd.extend(processed_args)

    print(f"Copying: {' '.join(scp_cmd)}")
    os.execvp('scp', scp_cmd)


def main(argv=None, as_agent=False):
    apply_spa_env()

    raw = list(sys.argv[1:] if argv is None else argv)
    as_agent = bool(as_agent or "--json" in raw or "--agent" in raw)
    if "--no-agent" in raw:
        as_agent = False
    cleaned = [token for token in raw if token not in {"--json", "--agent", "--no-agent"}]
    ShellArgumentParser.json_errors = as_agent
    try:
        parser = ShellArgumentParser(
            prog="spa shell",
            description="Aliases: sh\n\nSSH using inventory (alias of spa hosts ssh).",
        )
        parser.add_argument("host", nargs='?', help="Inventory hostname to SSH to")
        parser.add_argument("args", nargs=argparse.REMAINDER, help="Additional arguments passed to ssh")
        args = parser.parse_args(cleaned)
    finally:
        ShellArgumentParser.json_errors = False

    if not args.host:
        parser.print_help()
        sys.exit(1)

    try:
        inventory = get_inventory_data()
    except ShellError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    all_hosts = []
    if '_meta' in inventory and 'hostvars' in inventory['_meta']:
        all_hosts = list(inventory['_meta']['hostvars'].keys())

    target_host = args.host
    extra_args = args.args

    if target_host not in all_hosts:
        print(f"Error: Host '{target_host}' not found in inventory.", file=sys.stderr)
        matches = [h for h in all_hosts if target_host in h]
        if matches:
            print(f"Did you mean: {', '.join(matches)}?", file=sys.stderr)
        sys.exit(1)

    details = resolve_connection_details(target_host, inventory)

    ssh_cmd = ['ssh']

    if details['key_file']:
        if os.path.exists(details['key_file']):
            ssh_cmd.extend(['-i', details['key_file']])
        else:
            print(f"Warning: Private key file '{details['key_file']}' not found.", file=sys.stderr)

    if details['user']:
        ssh_cmd.extend(['-l', details['user']])

    if details['ssh_common_args']:
        ssh_cmd.extend(details['ssh_common_args'].split())

    ssh_cmd.extend(['-o', 'StrictHostKeyChecking=no'])
    ssh_cmd.extend(['-o', 'UserKnownHostsFile=/dev/null'])

    ssh_cmd.append(details['real_host'])

    if extra_args:
        ssh_cmd.extend(extra_args)

    as_user = f" as {details['user']}" if details["user"] else ""
    print(f"Connecting to {target_host} ({details['real_host']}){as_user}...")

    os.execvp('ssh', ssh_cmd)

