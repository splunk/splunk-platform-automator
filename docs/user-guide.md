# Splunk Platform Automator user guide

Splunk Platform Automator (SPA) installs and configures Splunk Enterprise on AWS, on VirtualBox, or on existing hosts. You control it with the **`spa`** command. Do not use Ansible, Terraform, or Vagrant directly.

This page shows what SPA can do. For the options of a command, use `spa --help`, `spa COMMAND --help`, or Tab completion. For the full command catalog, run `spa --no-agent agent schema --markdown`.

## Start here

1. Install the framework. See the [install guide](install.md). For a first lab, follow the [quick start](quick-start.md).
2. Create an environment: `spa init --example TOPOLOGY --provider aws|virtualbox|external NAME`.
3. Run `spa validate`, then run `spa deploy --yes`.

To upgrade a prefix install, run `spa self update --yes`. Run `install.sh` again only if `spa` is missing. `--provider ccm` is for Splunk employees only. See [CCM](#ccm-employee-only).

> **CAUTION:** The default examples use permissive settings. They are for labs. For production settings, see [ROADMAP #80](../ROADMAP.md).

If the host checks of `spa init` fail, `spa init` removes the directory that it created. For the full check report, run `spa doctor`.

`spa deploy` does these steps after you confirm:

1. It creates the missing hosts.
2. It connects to each host and gets root access.
3. It compares `splunk_architecture` with each machine. If they are different, deploy stops.
4. It runs the playbook.

`spa hosts check` does steps 2 and 3 only. Run `spa hosts check` before each `spa run` that needs root.

When `cup.connect` is true, a successful deploy also registers cup profiles. If a cup profile fails, the deploy fails, but the lab stays up. Run `spa cup connect --yes` to try again.

## Understand the paths

```mermaid
flowchart LR
  home["SPA_HOME: framework"]
  env["SPA_ENV_DIR: one environment"]
  assets["Software, Baseconfigs, and Apps"]
  home --> env
  assets --> env
```

```text
~/Splunk-Platform-Automator/
  Software/      # installer catalog, optional .lic files, and tarballs for upload
  Apps/          # local Splunk apps
  Baseconfigs/   # extracted PS apps
  Envs/          # parent directory for spa init NAME
```

- **`SPA_HOME`** is the installed framework or the git clone.
- **`SPA_ENV_DIR`** is one environment. `spa init` creates it.
- `spa environment set --create-defaults --yes` creates the shared workspace above. It writes the paths to `~/.config/spa/paths.yml`.
- `spa` selects the environment in this order: `--env NAME`, `SPA_ENV_DIR`, a `.spa.yml` in the current directory or a parent directory, then the registered default. To see the registered environments, run `spa environment list`. To change the default, run `spa environment set --default NAME`.
- For other directories, `--force`, `--reset-paths`, and the default provider, run `spa environment set --help` and `spa init --help`.

To use an existing server:

1. Run `spa init --example TOPOLOGY --provider external ENV`.
2. Run `spa hosts register NAME --ssh-host HOST --user USER --key PATH --yes`. If SSH does not use port 22, add `--ssh-port PORT`. If Splunk hosts reach the machine on a different address than SSH, add `--ip-addr ADDRESS`.
3. Run `spa validate`, then `spa deploy --yes`.

SPA does not create, stop, or terminate an existing server. `spa deploy` compares `splunk_architecture` with the machine. It uses the first value that it finds: the host, `splunk_environments`, `splunk_defaults`, then `amd64`. In an environment with both types of host, deploy creates only the managed hosts.

## Prepare Software

Keep installers, PS baseconfig apps, and licenses **outside** `SPA_HOME`.

```bash
spa environment set --create-defaults --yes
```

- **Baseconfigs (always necessary):** Extract the Splunk Professional Services (PS) Best Practices baseconfig apps into `~/Splunk-Platform-Automator/Baseconfigs`. You need `Configurations - Base` and `Configurations - Index Replication`. They are not a public download. Employees can get them from [http://go/baseconfigs](http://go/baseconfigs). Other users can get them from Splunk Professional Services.
- **Installers on AWS, CCM, and existing hosts:** Each host downloads the GA (general availability) installer during deploy. Run `spa software refresh --yes` to record the current versions. This command does not download a tarball.
- **Installers on VirtualBox, or hosts without internet access:** The controller uploads the installers from `Software/`. Put the Linux **tgz** files for both Splunk Enterprise and the Universal Forwarder there. To find a file name, run `spa software search`. To download the file, run `spa software download ARCHIVE --yes`.
- **A specific build:** run `spa software register --help`.
- **Windows Universal Forwarder:** always put the MSI file in `Software/`.
- **beta and daily builds:** run `spa software --help`. On CCM, hosts can download these builds when `SPA_FETCHER_URL` is **set**. Never print this value.
- **License (optional):** run `spa licenses add FILE --yes`. A trial lab can run without a license.

Then run `spa doctor` and `spa validate`. Both commands show the installer for each product: the version, and **host download** or **upload**. Existing hosts keep their installed version.

On `spa software register`, `download`, and `refresh`, `--yes` also accepts the [Splunk General Terms](https://www.splunk.com/en_us/legal/splunk-general-terms.html).

## Configure an environment

`$SPA_ENV_DIR/config/splunk_config.yml` is the source of truth. Do not edit it manually.

```bash
spa init list
spa config search cluster
spa config explain splunk_idxclusters.idxc_name
spa validate
```

- **Create:** run `spa init --example TOPOLOGY --provider`. After init, do the `remaining` and `Next:` items in their order. To see the topologies, run `spa init list`.
- **Find a setting:** run `spa config search` or `spa config explain PATH`. `explain` prints the command that changes the setting. For a list of all settings, see [config.md](config.md).
- **Change a setting:** use `spa config set`, `add`, `merge --file`, `topology`, or `provider`. For apps, use `spa apps add`. After each change, check `changed` and `ready` in the output.
- **Secrets:** use `lookup('env', 'NAME')` or a quoted vault value. Export each variable before `spa validate`. `spa init` reports each variable as **set / not set** and continues. `spa config set PATH --from-env NAME` records the reference.
- **HTTP Event Collector:** run `spa config explain splunk_hec.hec_name`.
- **Live AWS values:** run `spa provider aws --help` (`regions list`, `latest-ami`, `survey`).

For the editing rules, see [configuration editing](config-editing.md). For a full clustered ITSI example, see the [walkthrough](config-walkthrough.md).

### Start from a confirmed architecture file

A confirmed `splunk.architecture` schema 1 file comes from the SVA skill or from `examples/architectures/c3.json`. It selects the topology. It also sets the host counts, the replication and search factors, `org_prefix`, and extra roles. You must give a provider. After init, set the hardware, OS, AWS values, apps, and licenses with `spa config` and `spa apps`, as usual.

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

To apply the same changes to an existing environment, run `spa architecture apply FILE --yes`. You cannot use `--architecture` and `--example` together. For more options, run `spa architecture --help`.

### CCM (employee-only)

Corporate Cloud Manager (CCM) is a REST portal over AWS for Splunk staff. Public labs use `aws`, `virtualbox`, or `external`.

```bash
spa init --example TOPOLOGY --provider ccm ENV
```

- Write the `ccm:` block with `spa config provider ccm`.
- Get the sizes from `spa provider ccm survey`. Do not copy a fixed list.
- Create the token at [https://ccm.splunkits.io/](https://ccm.splunkits.io/) and export it as `CCM_TOKEN`. SPA reports it as **set / not set**.
- `spa init` adds the remote-provider defaults. For an existing environment, run `spa config merge remote-provider --yes`.

For more information, see [CCM](ccm.md).

Universal Forwarder outputs always go to all indexers. You cannot send them to a heavy forwarder at this time. See `spa config explain splunk_hosts.splunk_outputs` and the [ROADMAP](../ROADMAP.md).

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

| Task | Command |
| --- | --- |
| Create the missing hosts and install Splunk | `spa deploy --yes` |
| Add a host, then create it and install Splunk | `spa config add`, then `spa deploy --yes` |
| Add an app to a running lab | `spa apps add`, then `spa run splunk_apps_deploy --yes` |
| Limit an operation to some hosts | `--hosts HOST_OR_ROLE` |
| Stop the instances and keep the disks | `spa suspend --yes` |
| Start the instances | `spa resume --yes` |
| Remove the managed infrastructure | `spa destroy --yes` |
| Show or register cup profiles | `spa cup list`, `spa cup connect --yes` |
| Find other playbooks | `spa run list`, `spa run NAME --help` |
| Show run logs | `spa logs --help` (`--last`, `--follow`, `--ansible-output`) |

Each command that makes changes needs `--yes`. An agent waits for your "yes" in chat first. `spa destroy --hosts` does not exist.

> **WARNING:** Do not remove a running host from the configuration and then run `spa deploy`. Terraform can terminate the instance.

During a run, the terminal shows one line for each active group of tasks. The full log is a JSONL file in `$SPA_ENV_DIR/logs/`. For provider details, see [AWS](aws.md) and [CCM](ccm.md). For a distributed upgrade, see [Upgrade](upgrade.md).

### Add a host

```bash
spa config add 'splunk_hosts[name=idx3]' '{"roles":["indexer"],"idxcluster":"idxc1"}' --yes
spa validate
spa deploy --yes
```

If the role needs a cluster, add the cluster key (`idxcluster` or `shcluster`). `--hosts NAME` limits the Splunk playbook. The provider still creates the new instance.

For an existing server, run `spa hosts register NAME --ssh-host HOST --user USER --key PATH --yes`, then `spa deploy --yes`.

On CCM, the number of hosts is fixed when CCM creates the deployment. To add a host, run `spa destroy --yes`, then `spa deploy --yes`. See [CCM](ccm.md).

### Add an app

`spa apps add` changes only the configuration. On a running lab, apply the change with `spa run splunk_apps_deploy --yes`. Do not run a full `spa deploy` for an app change. The first install of a lab still uses `spa deploy --yes`.

```bash
spa apps add APP_ID --roles ROLE --yes
spa validate
spa hosts check
spa run splunk_apps_deploy --yes
```

Apps for a cluster still go to the cluster manager or the deployer. If ITSI (`1841`) asks for Java 21, set it with `spa config set`, then run `spa run setup_common --yes`. To uninstall an app, set `state: absent`, then run `spa run splunk_apps_remove --yes`. See [Apps](apps.md).

## Complete commands in the shell

Press Tab two times to list commands, options, and local values: hosts, configuration paths, playbooks, environments, and run IDs. To load completion, see [Install](install.md#shell-completion). Agents use `spa agent schema`.

## Connect cup (optional)

[cup](https://github.com/splunk/cup) is optional. SPA works without it. When you set `cup.connect: true`, each selected Splunk Enterprise host gets a cup profile after deploy. Universal Forwarders and LDAP hosts never get a profile. When `connect` is true, `cup` must be on your `PATH`.

```bash
spa config set cup.connect true --yes
spa validate
spa deploy --yes
spa cup list
```

- To register the profiles again without a deploy, run `spa cup connect --yes`.
- The profile name is `spa-{env}-{hostname}`. `{env}` is the environment name that `spa init` registered. To use a different prefix, set `cup.name_prefix`.
- If you change `cup.name_prefix` or rename the environment, the old profiles stay. Remove each one with `cup auth remove OLD_NAME`.
- `spa destroy --yes` removes only the profiles that this configuration owns.
- On macOS Keychain, cup can ask for Touch ID one time for each host. This prompt comes from cup, not from spa.

Copy files with `spa hosts copy`. Open a shell with `spa hosts ssh`. Do not use the SSH commands of cup for an SPA host.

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

After a successful run, `spa deploy` prints the path of `$SPA_ENV_DIR/config/index.html`. Open it in a browser to see an overview of the lab. After you change hosts, run `spa run create_linkpage --yes` to update the page.

```bash
spa --env NAME hosts list --status
spa --env NAME hosts ssh HOST
spa --env NAME hosts copy SOURCE HOST:DESTINATION
```

On VirtualBox, the OS login is usually `vagrant`, and Splunk runs as `splunk`. `vagrant` is a user name here. It is not an instruction to use the Vagrant CLI.

```bash
spa --agent apps search QUERY
spa --agent apps add APP_ID --roles ROLE
spa --agent validate
spa hosts check
spa apps download APP_ID --yes
spa run splunk_apps_deploy --yes
```

For more information, see [Apps](apps.md).

## Protect secrets

Use `lookup('env', 'NAME')` or quoted Ansible Vault values. Never commit credentials as plain text. Agents report each variable as **set / not set** and never print the value. See [Secrets](secrets.md).

## Where to go next

- [Clustered ITSI config](config-walkthrough.md): a copy-paste `spa config` and `spa apps` example
- [Commands](commands.md): the generated command catalog (`spa agent schema --markdown`)
- [Settings](config.md): the generated list of settings (`spa config schema --markdown`)
- [Install](install.md): install, uninstall, VirtualBox, and WSL2
- [Apps](apps.md): app routing and the app lifecycle
- [AWS](aws.md): AWS and Terraform through `spa`
- [CCM](ccm.md): employee-only Corporate Cloud Manager EC2 through `spa`
- [Upgrade](upgrade.md) and [Migrate](migrate.md)
- [Contributing](contributing.md) and [AGENTS.md](../AGENTS.md)
