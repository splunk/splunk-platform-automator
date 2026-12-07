# Splunk Platform Automator user guide

SPA installs and configures Splunk Enterprise on AWS, VirtualBox, or existing hosts for testing, training, staging, and production. The operator interface is **`spa`**. Ansible, Terraform, and Vagrant are implementation details, not alternate operator CLIs.

## Start here

Install the framework first ([install guide](install.md)). For a first lab (Software, one provider, `single_node`), follow the [quick start](quick-start.md). When `spa` is already on PATH, upgrade the prefix with `spa self update --yes` ([install guide](install.md#upgrade)); do not re-curl `install.sh` unless `spa` is missing.

If `spa init` fails the host prerequisite check, a dest that did not exist before the command is removed and the command reports that the environment has not been created. Init stays silent when those checks pass and prints only warnings and failures; `spa doctor` still prints the full report.

`spa deploy` creates missing hosts if needed, then runs an Ansible ping with become for the selected hosts after you confirm and before the playbook, then compares `splunk_architecture` with the machine. The expected value is the host override, then that host's `splunk_environments` entry, then `splunk_defaults`, then `amd64`. A failed check fails deploy; it does not recreate hosts. `spa hosts check` is that check on its own. Before `spa run` of a playbook that needs root, run `spa hosts check`. When any Splunk Enterprise host has `cup.connect: true`, a successful deploy then registers cup profiles (`spa cup connect`); a failed cup row fails deploy but leaves the lab up. Re-run `spa cup connect --yes`.

Use `--provider virtualbox` with a topology such as `single_node` for local VMs. Before production, review the deployment-intent work tracked in [ROADMAP #80](../ROADMAP.md); default examples are intentionally permissive.

Splunk staff with CCM access (employee-only) can compose with `--provider ccm`. Public one-liners stay `aws`, `virtualbox`, or `external`; `spa init list` and `spa config explain provider.ccm` name the rest. See [CCM (employee-only)](#ccm-employee-only).

## Understand the paths

```mermaid
flowchart LR
  home["SPA_HOME: framework"]
  env["SPA_ENV_DIR: one environment"]
  assets["Software, Baseconfigs, and Apps"]
  home --> env
  assets --> env
```

`SPA_HOME` is the installed framework or clone: `bin/spa`, playbooks, Terraform modules, and skills. `SPA_ENV_DIR` is one environment created by `spa init`: config, inventory, provider state, and optional `.spa.yml`. The recommended controller workspace (outside `SPA_HOME`) is:

```text
~/Splunk-Platform-Automator/
  Software/      # tarballs + optional .lic
  Apps/          # local Splunk apps
  Baseconfigs/   # extracted PS apps
  Envs/          # name-only spa init parent
```

`spa environment set --create-defaults --yes` creates those folders and writes them to `~/.config/spa/paths.yml`. Name-only `spa init my-lab` then creates `~/Splunk-Platform-Automator/Envs/my-lab`.

`spa` resolves an environment by `--env NAME`, `SPA_ENV_DIR`, walking up from cwd to `.spa.yml`, then the registered default, and applies that environment to the command. Many environments can share one framework install. `spa environment list` shows registered names; use `spa environment set --default NAME` for commands run outside an env, or pass `spa --env NAME`. A directory that already has `config/splunk_config.yml` or `.spa.yml` is an environment: `spa init .` or `spa env init NAME` registers it when needed and says so if it is already registered. `--force` refreshes or converts (config is kept unless you also pass `--example`). Path restamp from `paths.yml` is `spa init --force --reset-paths DEST`. If `.spa.yml` `spa_home` is missing, empty, or not a usable framework, env commands exit 2 until `spa init --force DEST`, which writes the running spa.

For an existing server, `spa init --example TOPOLOGY --provider external ENV`, then `spa hosts register NAME --ssh-host HOST --user USER --key PATH --yes`. Add `--ssh-port PORT` when SSH is not on port 22, and `--ip-addr ADDRESS` when Splunk hosts reach this machine on a different address than SSH. Registration checks SSH and writes the SSH host, user, key, and any `--ip-addr` only in `inventory/hosts`. The config only needs `external:`. `spa validate` checks the config only. `spa deploy --yes` pings with become and compares `splunk_architecture` with the machine before the playbook, using the host override, then `splunk_environments`, then `splunk_defaults`, then `amd64`. `spa hosts check` is that check without deploying. SPA does not create, shut down, or terminate an external machine. In a mixed environment, deploy creates only the managed hosts and names the external hosts it leaves alone.

## Prepare Software

Keep Splunk installers, Professional Services baseconfig apps, and license files **out of** `SPA_HOME`. Create the recommended workspace once, then init by name:

```bash
spa environment set --create-defaults --yes
spa init --example cm_2idxc_sh --provider aws my-lab
cd ~/Splunk-Platform-Automator/Envs/my-lab
```

`spa validate` and `spa deploy` fail if those directories are missing or incomplete. Both report the planned install identity for each required product (version, source, and upload vs host download). Existing hosts keep the installed version; new hosts get that identity. `spa validate` prints those lines as `Note:` after `=== Validation complete ===`. Interactive `spa deploy` shows those lines above `Proceed?`; `--yes` prints them as `Note:` on stderr before the playbook.

1. `spa environment set --create-defaults --yes` creates `~/Splunk-Platform-Automator/Software` (not inside `SPA_HOME`). A custom installer directory is `spa environment set --software-dir DIR`.
2. Download Linux **tgz** installers and put them in Software:
   - [Splunk Enterprise](https://www.splunk.com/en_us/download/splunk-enterprise.html)
   - [Splunk Universal Forwarder](https://www.splunk.com/en_us/download/universal-forwarder.html)
   - Filenames look like `splunk-<version>-<build>-linux-amd64.tgz` and `splunkforwarder-<version>-<build>-linux-amd64.tgz`. The version must match `splunk_version` in config.
   - The GA catalog is `$SPA_SOFTWARE_DIR/splunk-software.yml` (version, build, and architecture; omitted architecture reads as amd64). Write it with `spa software register` or `spa software refresh --yes`. `spa init`, `spa validate`, and `spa deploy` never create or refresh it.
   - If that file is missing and Software has no matching tarball, record an identity before `spa software download` or host-download: `spa software register ARCHIVE --yes` (basename from `spa software search`) or `spa software register --version V --build B --yes`. ARCHIVE infers version, build, channel, and architecture. GA pins `splunk_version` and unsets `splunk_build` and `splunk_channel` so deploy installs that archive (effective channel is GA); architecture and channel are written only when those flags are set; in-window GA also upserts the catalog. Older GA without ARCHIVE pins `splunk_version` and unsets `splunk_build` and `splunk_channel`. `spa software register --version latest --yes` sets `splunk_version` to `latest` and unsets `splunk_build` in one edit (config only; it does not write the catalog). Without `--channel` it also unsets `splunk_channel` so the effective channel is GA; `--channel` sets it. `--build` is invalid with `latest`. Upload (`splunk_download.<product>` false) + `splunk_version: latest` uses the newest matching tarball on disk; the catalog is not required. Host download + `latest` uses the newest catalog row.
   - `spa software refresh --yes` replaces catalog GA rows for the current major and the previous major from the public splunk.com list (version, build, and architecture; not daily/unreleased) and prunes older majors except versions still referenced. Extra architectures for listed versions stay. It never calls the fetcher. If previous-releases is unavailable or returns no linux tgz rows, it merges the current latest and keeps existing catalog rows. If splunk.com is unreachable or the Enterprise page returns no linux tgz rows, it exits 1 and leaves the catalog unchanged. Report `SPA_FETCHER_URL` as **set / not set**; never print the value.
   - `spa software list` shows GA catalog rows. The catalog stores version, build, and architecture (omitted architecture reads as amd64): default amd64 lists those filenames as present or missing; `--architecture arm64` lists catalog rows recorded as arm64 (missing when the tarball is absent). Files in `prerelease/` are listed only when their basename suffix matches `--architecture`. It does not list a GA tarball that is on disk but not in the catalog. Bare `spa software` needs an action (`spa software list`).
   - `spa software download ARCHIVE --yes` HEADs the public CDN URL, then GETs that linux tarball into Software. Copy the basename from `spa software search`. Catalog version+build is not proof the architecture exists. If HEAD is 403/404, spa uses the daily fetcher when `SPA_FETCHER_URL` is set; otherwise it fails with the not-public sentence (no GET). `--channel` is not required. Omit ARCHIVE to pass `--version` / `--build` or let spa resolve them from the catalog and disk (that path also HEADs before GET). `--product` selects Enterprise or Universal Forwarder (omit to download both). Omit `--architecture` to use `splunk_defaults.splunk_architecture` from the env, else amd64.
   - When `splunk_download.splunk` or `splunk_download.splunkforwarder` is true, that product's GA tarball is fetched by the host from the public CDN. A matching file on the controller is not required. When the flag is false, the controller uploads from Software: run `spa software download --yes` if the tarball is missing. beta/daily are different: CCM guests can host-download those channels when `SPA_FETCHER_URL` is **set**; AWS, VirtualBox, and external cannot (upload from `prerelease/`, or `spa validate` fails). The public CDN never serves beta/daily.
   - `spa software search` is online by default: it lists public GA from splunk.com `data-filename` rows (filename, version, build) without downloading a tarball. `--architecture` filters those listed names; it does not stamp a suffix onto every catalog version+build. If the public listing has no row for those options, `items` is empty and the command exits 0. Try `spa software search --channel daily --architecture arm64` when `SPA_FETCHER_URL` is set. Universal Forwarder names are paired from a listed Enterprise version+build+architecture (the Enterprise page is the only page scraped). Matching rows are `items` (top-level `version`/`build` only when exactly one row). Remote rows include `status: present|missing` for the exact linux tarball already on the controller. Omit `--version` to list the current major and previous major. `--version 10.6` or `10.6.x` is a public 10.6.x prefix; an exact pin is `10.6.2.5`. `--channel` defaults to `ga` and is always advertised; on `ga`, `--version 10.6` is that prefix, and `--version latest` compares catalog, remote, and disk (up to three rows per product; a source with nothing to report is omitted; catalog rows match the requested architecture). `--downloaded` lists installer tarballs already on the controller (GA under Software, beta/daily under `prerelease/`, including uncatalogued GA files) with no public GET, and combines with `--version`, `--channel`, and `--product`. On `daily`, `--version 10.6` is the `sustain/splunk-10.6` branch and `latest` is `develop`. `beta`/`daily` need `SPA_FETCHER_URL` (usage 2 without it) unless `--downloaded`. If previous-releases is unavailable or returns no linux tgz rows, search keeps the current latest and prints a `Note:`. If splunk.com is unreachable or the Enterprise page returns no linux tgz rows, search falls back to catalog ∪ disk with a `Note:`. `spa software auth check` reports whether `SPA_FETCHER_URL` is set, never the value.
   - Splunk / Cisco employees: set `SPA_FETCHER_URL` to use the internal fetcher. Do not commit that value.
3. Extract Splunk **Professional Services Best Practices baseconfig apps** into `~/Splunk-Platform-Automator/Baseconfigs` (`Configurations - Base`, `Configurations - Index Replication`). They are not a public Splunk.com download. Splunk / Cisco employees can download them from [http://go/baseconfigs](http://go/baseconfigs). Everyone else: contact Splunk Professional Services. A custom PS tree for every env is `spa environment set --baseconfig-dir DIR`. One env only is `spa init --baseconfig-dir DIR NAME` (add `--force` to refresh an existing env).
4. If you have a Splunk license, copy it into Software with `spa licenses add FILE --yes`, then `spa licenses list`. A newer NFR auto-retargets the canonical symlink (`Splunk_Enterprise.lic` / `Splunk_ITSI.lic` / `Splunk_ES.lic`) and says so; a size-extension add leaves the canonical in place. Leftover superseded NFR files stay until you delete them from Software. Trial-only labs can omit licenses.

```text
~/Splunk-Platform-Automator/Software/splunk-<version>-<build>-linux-amd64.tgz
~/Splunk-Platform-Automator/Software/splunkforwarder-<version>-<build>-linux-amd64.tgz
~/Splunk-Platform-Automator/Software/Splunk_Enterprise.lic
~/Splunk-Platform-Automator/Baseconfigs/Configurations - Base/...
~/Splunk-Platform-Automator/Baseconfigs/Configurations - Index Replication/...
```

### License and terms (`--yes`)

Downloading Splunk software means accepting the [Splunk General Terms](https://www.splunk.com/en_us/legal/splunk-general-terms.html) (and any license that applies to that product). `spa software register`, `spa software download`, and `spa software refresh` require `--yes`. On these commands `--yes` means both "confirm this mutation" and "I accept the Splunk General Terms for the software being downloaded". `spa software list` and `spa software search` need no `--yes`. There is no Splunk.com login gate.

User-level defaults live in `~/.config/spa/paths.yml` (not secrets). `spa environment set --create-defaults --yes` writes all four keys when they are missing. `spa environment set --env-dir DIR` changes the parent for name-only init (omit when it is `~/Splunk-Platform-Automator/Envs`). `spa environment set --software-dir DIR` / `--baseconfig-dir DIR` / `--apps-dir DIR` override the shared installer, PS baseconfig, and local-apps trees for every env. `spa init --software-dir DIR` / `--baseconfig-dir DIR` / `--apps-dir DIR` write that env’s `.spa.yml`. If omitted, init uses existing `.spa.yml` unless `--reset-paths`, then `~/.config/spa/paths.yml` then discovery. Those flags seed `paths.yml` only when the key is still unset; later one-off init options remain specific to that env. `spa init --force` refreshes `.spa.yml`, writes `spa_home` as the running framework, and keeps this env’s Software/baseconfig/apps dirs. `spa init --force --reset-paths` restamps those pointers from `paths.yml` (or discovery) without rewriting `splunk_config.yml`. `spa environment set --default NAME` selects a registered environment. `spa environment set --provider NAME` writes `~/.config/spa/providers.yml` with the default provider for init (aws, virtualbox, or external). Once it is saved, `spa init` uses it when `--provider` is omitted. With no saved default, `spa init` stops and asks for `--provider`. One-off dest (`spa init /my/custom/folder/my-lab` or `--env-dir` + `--name`) does not change the default parent.

Later per-env knobs on `spa environment set --env NAME` will write that env’s `.spa.yml`, not `paths.yml`.

## Configure an environment

`$SPA_ENV_DIR/config/splunk_config.yml` is the source of truth. Start from a composed topology and provider rather than copying a large example:

```bash
spa init list
spa config search cluster
spa config explain splunk_idxclusters.idxc_name
spa validate
```

`spa init list` prints `Next:` for topology, then provider (`ccm` is omitted until `CCM_TOKEN` is set). It does not emit an init command; choose `PARENT/NAME` at the location/name gate, then `spa init --example TOPOLOGY --provider`. After a successful init, follow `remaining` / `Next:` in order (the AWS region, a current AMI and SSH user, apps, licenses). Hardware is already set from the AWS example (`t3.medium`). Region plus `ami_id` without `ssh_username` is not settled: remaining asks for the region (`spa provider aws regions list`), then `spa provider aws latest-ami`, so you can keep the example region and AMI or replace them. Extra `os.packages` are asked only for AWS when `os.install_required_packages` is false; VirtualBox, CCM, and external envs skip them, and the default flag-on path skips them too. Per-host `os.packages` and `terraform.aws.ssh_username` on every host also count as set.

HTTP Event Collector is a top-level `splunk_hec` list. Each host that should listen sets one `hec:` name (indexer, heavy forwarder, or search head), like `idxcluster`. In an indexer cluster or search-head cluster, every member sets the same `hec:`. SPA copies the PS folder `org_all_hec_inputs` and installs it as `{splunk_app_prefix}_{idx|hf|sh|app_infix}_hec_inputs` (for example `splk_idx_hec_inputs`). Deploy updates `local/inputs.conf` in place (PS comments stay) and renames `[http://hec_input]` when the input has another name. Tokens are `lookup('env', 'SPLUNK_HEC_…')`, quoted `!vault`, or omitted (`spa config add` writes a UUID; a hand-edited YAML with no token gets a UUID at deploy if the conf has none). The security group or firewall must allow the HEC port (default 8088). Catalog copy-paste: `spa config explain splunk_hec.hec_name`.

### Start from a confirmed architecture file

A confirmed `splunk.architecture` schema 1 file (from the SVA skill or `examples/architectures/c3.json`) selects the catalog topology and overlays counts, RF/SF, `org_prefix`, and extra roles. Provider is required at init. Hardware sizing, OS, AWS, apps, and licenses stay ordinary `spa config` / `spa apps` questions after the host list exists.

```mermaid
flowchart TD
  file["Confirmed schema 1 file"] --> planCmd["spa architecture plan FILE"]
  planCmd --> provider["Ask provider: aws / virtualbox / external"]
  provider --> gate["Env location + name"]
  gate --> initCmd["spa init --architecture FILE --provider"]
  initCmd --> place["spa config move role"]
  place --> rename["spa config move host"]
  rename --> sizing["Hardware sizing"]
  sizing --> rest["OS, AWS, apps, licenses"]
  rest --> checkCmd["spa architecture check FILE"]
  checkCmd --> validate["spa validate"]
```

```bash
spa architecture plan examples/architectures/c3.json
spa environment init PARENT/NAME --architecture examples/architectures/c3.json --provider aws
spa config move role license_manager --from cm --to lm --yes
spa config move host --prefix acme- --yes
spa config move host --postfix=-lab --yes
spa architecture check examples/architectures/c3.json
spa validate
```

`spa architecture apply FILE --yes` overlays the same deltas onto an environment that already exists. `--architecture` and `--example` are exclusive. Without an architecture file, keep `spa init --example TOPOLOGY --provider`. Init and apply warn when `license_manager` is not written yet (schema pairing with a license file) and when `spa architecture check` would still mismatch; they do not fail for those gaps.

When a setting uses `{{ lookup('env', 'NAME') }}`, export the variable to a non-empty value before `spa validate` or `spa deploy`. `spa init` lists each referenced name as `set` or `not set` and does not stop. A missing value fails with the variable name, for example `SPLUNK_ADMIN_PASSWORD`, and does not print the value. `spa config set PATH --from-env NAME` can record the reference before the variable exists.

The Pydantic schema enforced by `spa validate` owns types and allowed values. The feature catalog owns decision guidance and example snippets; editing commands never apply those snippets. Browse every key in [config.md](config.md) (`spa --no-agent config schema --markdown`). Discover a key with `spa --agent config explain PATH`. `spa --agent config explain PATH` prints the one mutation command for that feature and does not apply it. Author an existing scalar or map with `spa --agent config set PATH VALUE`. Append a new non-app identity, such as a host or cluster, with `spa --agent config add SELECTOR JSON_OBJECT`. Use one `spa --agent config merge --file FILE` transaction for a deliberate multi-setting fragment. Use `spa config topology` and `spa config provider` for layout replacement. App entries stay on `spa apps add`. After every `spa config` or `spa apps` write, inspect `changed` and `ready`: `ok: false` with `ready: false` wrote nothing. Pass `--show-diff` when you need the redacted hunk. Then `spa config get` the identity and confirm `found: true`. Finish with `spa --agent validate` before deploy. Use `spa --agent provider aws regions list`, `latest-ami`, `instance-types list`, and `survey` for live regions, AMIs, instance types, and network values; use `spa licenses list` and `spa validate --check-licenses` for license selection. See the [configuration editing contract](config-editing.md). For a full clustered ITSI example, follow [Build a clustered ITSI config](config-walkthrough.md).

### CCM (employee-only)

Corporate Cloud Manager is a REST portal over AWS for Splunk staff with CCM access. It is not Terraform. Public labs stay `--provider aws`, `virtualbox`, or `external`.

```bash
spa init --example TOPOLOGY --provider ccm ENV
```

`spa config provider ccm` writes the `ccm:` YAML block. `spa provider ccm` is discovery, not that write: size OS, instance type, and disk from `spa provider ccm survey` (or `operating-systems list` / `instance-types list` / `disk-storage list`). Do not hardcode those catalogs.

Auth is `CCM_TOKEN` in the process environment (`lookup('env', 'CCM_TOKEN')`). Mint the PAT and SSH key at [https://ccm.splunkits.io/](https://ccm.splunkits.io/), then export `CCM_TOKEN`. `spa doctor` reports it as **set / not set** and never prints the token. CCM is remote; `spa init --provider ccm` already merges remote-provider defaults. For an existing env, `spa config merge remote-provider --yes`. Full operator page: [CCM](ccm.md).

Universal-forwarder outputs always go to all indexers today. UF → heavy forwarder (or a single indexer) is not a config knob; see `spa config explain splunk_hosts.splunk_outputs` and [ROADMAP](../ROADMAP.md).

## Run the lifecycle

```mermaid
flowchart TD
  init["init"]
  validate["validate"]
  deploy["deploy"]
  suspend["suspend"]
  resume["resume"]
  destroy["destroy"]
  init --> validate --> deploy
  deploy --> suspend --> resume --> deploy
  deploy --> destroy
```

| Job | Command |
| --- | --- |
| Create missing hosts and install Splunk | `spa deploy --yes` |
| Add a host, then create it and install Splunk | `spa config add` then `spa deploy --yes` |
| Add an app on an already-running lab | `spa apps add` then `spa run splunk_apps_deploy --yes` |
| Limit a supported operation | `--hosts HOST_OR_ROLE` |
| Stop compute and retain disks | `spa suspend --yes` |
| Start compute | `spa resume --yes` |
| Remove managed infrastructure | `spa destroy --yes` |
| List cup profiles for selected hosts | `spa cup list` |
| Mint tokens and register cup profiles | `spa cup connect --yes` |
| Discover other playbooks | `spa run list` |
| Inspect a playbook | `spa run NAME --help` |
| Show a run transcript | `spa logs list` / `spa logs RUN_ID` / `spa logs --last` / `spa logs --follow` / `spa logs --follow --wait` |
| Replay the captured native Ansible transcript | `spa logs --last --ansible-output` |
| Show event times on that transcript | `spa logs --last --ansible-output --timestamps` |
| Color that transcript | `spa logs --last --ansible-output --color` |
| Show native Ansible output during a run | `spa deploy --yes --ansible-output` |
| Increase Ansible verbosity and show native output | `spa deploy --yes -v` through `-vvvv` |

### Add a host

Append the host with `spa config add`. Do not hand-edit `splunk_config.yml`. Then validate and deploy. On AWS and VirtualBox, `spa deploy --yes` creates the missing instance, waits until it accepts SSH, hosts-checks, and installs Splunk. `--hosts NAME` still limits the Splunk playbook to that name; the provider create step applies the env plan (the new instance is a create). Include cluster keys (`idxcluster`, `shcluster`) in the JSON when the role needs them:

```bash
spa config add 'splunk_hosts[name=idx3]' '{"roles":["indexer"],"idxcluster":"idxc1"}' --yes
spa validate
spa deploy --yes
```

For an existing server, `spa hosts register NAME --ssh-host HOST --user USER --key PATH --yes`, then `spa deploy --yes`. SPA does not create that machine.

CCM host count is fixed when the deployment is created. Adding a name to a live CCM lab does not add an instance; replace the lab with `spa destroy --yes` then `spa deploy --yes`. See [CCM](ccm.md).

### Add an app

`spa apps add` only writes config. On an already-running lab, apply apps with `spa run splunk_apps_deploy --yes`. Do not run `spa deploy` for an apps-only change; full deploy re-walks OS, Splunk software, roles, and conf first. First-time install is still `spa deploy --yes` (it imports the same apps playbook after it builds the lab). Adding a host still uses `spa deploy`.

```bash
spa apps add APP_ID --roles ROLE --yes
spa validate
spa hosts check
spa run splunk_apps_deploy --yes
```

`--hosts` is allowed, but cluster-managed apps still stage on the manager or deployer. The playbook needs root, so `spa hosts check` comes first. Confirm in chat, then `--yes`. Do not pass `-v`.

If `apps add 1841` returns Java 21 (`os.java.search_heads`), set that with `spa config set`, then `spa run setup_common --yes` before `splunk_apps_deploy`. OS follow-ups are not apps; do not fall back to full deploy just because ITSI was added.

`spa apps remove` does not uninstall files already on hosts. Uninstall is `state: absent` plus `spa run splunk_apps_remove` (or the same apps playbook).

On CCM, adding apps on a live lab is this `spa run` path. Adding hosts still does not work on a live CCM deployment. See [Apps](apps.md).

Provider selection comes from `terraform.aws`, `virtualbox:`, or `ccm:` in config. Deploy, destroy, suspend, resume, `spa run`, and environment remove wait for a yes in chat. `spa destroy --hosts` does not exist. Do not delete a live host from config and run `spa deploy`; the current Terraform flow can terminate it. See [AWS](aws.md) for cloud decisions, [CCM](ccm.md) for Corporate Cloud Manager, and [Upgrade](upgrade.md) for the ordered distributed-upgrade workflow.

Mutating Ansible/Terraform work writes a timestamped JSONL transcript under `$SPA_ENV_DIR/logs/`. On a TTY, humans see **one live line per named group that actually runs** (for example `Deploy  App deployment · Search Head Cluster apps`), with the active host and task while work is running and compact counters when it settles. Rolling upgrade groups settle once per host and include installed and target Splunk versions when reported by the playbook. There is no `[3/10]` index; unused topology simply never appears. `spa run` of every first-party playbook uses the same compact grouping, with play-name fallback for work outside known roles and functions. Failures print immediately. `NO_COLOR` / piped stderr stay uncolored. Agents keep a small JSON envelope on stdout plus `data.log`; they must not ingest the transcript unless you asked to debug a failure. Terraform instance changes (`instance_type`, disk) fold into the provision plan/apply line. On VirtualBox, provisioning shows one line per VM (`Provision  VM idx1`) built from Vagrant's output, and a Vagrant error is printed before the group closes as `failed`.

## Complete commands in the shell

Press Tab twice to list matches for every `spa` command, subcommand, and flag. Tab also lists local values for the argument being typed, such as host names, config paths, playbooks, environments, and run ids. Tab also completes local files and directories when spa has no other match. `spa shell` then Tab lists host names from the local config. Agents use `spa agent schema`.

Load the function from [Install](install.md#shell-completion).

## Connect cup (optional)

[cup](https://github.com/splunk/cup) is optional. SPA works without it. Set `cup.connect: true` (root or per host) so selected Splunk Enterprise hosts get a cup enterprise profile after deploy. Universal Forwarders and ldap hosts are never selected. `spa validate`, `spa doctor`, and `spa deploy` require the `cup` binary on PATH when any `connect` is true.

```bash
spa config set cup.connect true --yes
spa validate
spa deploy --yes
spa cup list
```

Re-run `spa cup connect --yes` on an existing lab without deploying again. `spa deploy --hosts NAME` connects only the named hosts. A host is skipped when its profile passes `cup auth test` and `cup auth whoami` reports that profile, target `enterprise`, and `cup.user`; otherwise SPA mints a new token. After each login SPA runs the same `whoami` check and reports the host as failed when the user does not match. Profile name is `spa-{env}-{hostname}`, where `{env}` is the SPA environment name that `spa init` registered (the directory name when init was given no name; never `splunk_env_name`), unless `cup.name_prefix` is set. Changing `name_prefix` or re-registering the environment under another name orphans the old names; remove them with `cup auth remove OLD_NAME`. `spa destroy --yes` removes the exact profiles this config owns; it does not glob `spa-{env}-*`.

Cup stores the Splunk auth token in the operator's cup profile store. SPA never prints the token. Cup's permissions on that host are `cup.user`'s Splunk roles (default `admin`). Copy files with `spa hosts copy` and open a shell with `spa hosts ssh`; do not use cup's SSH stack for a SPA host.

On macOS Keychain, `cup auth login` / `cup auth test` may prompt Touch ID once per host. That prompt is cup's, not spa's. A non-interactive agent should use whatever cup already uses in that environment.

## Work with hosts and apps

```mermaid
flowchart LR
  hosts["Hosts: list, SSH, copy"]
  apps["Apps: search, snippet, deploy"]
  inventory["Environment inventory"]
  config["splunk_config.yml"]
  inventory --> hosts
  config --> apps
```

`spa deploy` prints the path to `$SPA_ENV_DIR/config/index.html` after a successful run. Paste that path into a browser for an architecture snapshot of the lab: role badges open Splunk Web (and ITSI when installed), copy `spa --env NAME hosts ssh HOST` from a host, and `spa hosts list --status`. Generated time converts in the browser to local time. CCM labs also show Expires from the lab TTL; AWS, VirtualBox, and existing-host labs do not expire. License dates show remaining days when you open the page. Refresh the snapshot with `spa run create_linkpage --yes` after you change hosts. Use:

```bash
spa --env NAME hosts list --status
spa --env NAME hosts ssh HOST
spa --env NAME hosts copy SOURCE HOST:DESTINATION
```

VirtualBox images normally log in as OS user `vagrant`; Splunk runs as OS user `splunk`. The former is an account name, not an instruction to call the Vagrant CLI.

Find application metadata and update config without maintaining an app-ID table in docs:

```bash
spa --agent apps search QUERY
spa --agent apps add APP_ID --roles ROLE
spa --agent validate
spa hosts check
spa apps download APP_ID --yes
spa run splunk_apps_deploy --yes
```

See [Apps](apps.md) for SPA routing, customizations, ITSI, removal, and verification.

## Protect secrets

Use `lookup('env', 'NAME')` or quoted Ansible Vault values; never commit plaintext credentials. Agents report variables as set/not set and never print values. See [Secrets](secrets.md).

## Where to go next

- [Clustered ITSI config](config-walkthrough.md): copy-paste `spa config` and `spa apps` example
- [Commands](commands.md): generated CLI catalog (`spa agent schema --markdown`)
- [Settings](config.md): generated key list (`spa config schema --markdown`)
- [Install](install.md): install, uninstall, VirtualBox, WSL2
- [Apps](apps.md): routing and app lifecycle
- [AWS](aws.md): AWS and Terraform through `spa`
- [CCM](ccm.md): employee-only Corporate Cloud Manager EC2 through `spa`
- [Upgrade](upgrade.md) and [Migrate](migrate.md)
- [Contributing](contributing.md) and [AGENTS.md](../AGENTS.md)
