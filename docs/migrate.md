# Migrate existing Splunk Platform Automator Environments from 2.x to 3.0

3.0 is not a Splunk-config rewrite. Operators always use an env dir (`spa init`) and the **`spa`** CLI. The git clone is `SPA_HOME` (framework) only; clone-equal `SPA_HOME`/`SPA_ENV_DIR` is not valid for operator `spa`.

This is the short “what do I change?” list. Full release history is in [CHANGELOG.md](../CHANGELOG.md).

## Commands and `bin/`

Only `bin/spa` and `bin/spa_venv.sh` remain in a clone. Operators can install a prefix with `install.sh` instead of cloning ([Install](install.md)). Use `spa venv` for the Python environment; do not invoke the old wrappers.

| 2.x | 3.0 |
| --- | --- |
| `bin/spash` | `spa hosts ssh NAME` (aliases: `spa sh`, `spa shell`) |
| `bin/spash -l` | `spa hosts list` (optional `--status`) |
| `bin/spash -c` | `spa hosts copy SRC DST` |
| `bin/init_spa_dir.sh` | `spa init` |
| `bin/spa_env.sh` | Not needed by `spa`; `spa env --export` remains for external tools |
| `bin/spa_doctor.sh` | `spa doctor` |
| `bin/validate_splunk_config.sh` | `spa validate` |
| `bin/splunk_config_aws.py` | `spa provider aws` |
| `bin/splunk_config_licenses.py` | `spa licenses` |

`spa shell` stays as an SSH alias. There is no `spa shell -l`; list hosts with `spa hosts list`.

Skills and agents should use full names (`spa hosts ssh`, `spa validate`), not `spa sh` / `spa val`.

## Names and flags

- `--lab` is `--env` (for example `spa doctor --env NAME` or a dest path). `spa environment` is the env family; `spa env` is its alias.
- `SPA_LAB_DIR` is gone. Use `SPA_ENV_DIR`. There is no alias.
- Jinja `SPADirName` is `spa_env_dir | basename`.

## Path contract

For the full path rules, see the [user guide](user-guide.md#understand-the-paths).

- `SPA_HOME` and `SPA_ENV_DIR` must be different directories. If they are the same, operator `spa` commands do not work.
- The Terraform modules stay in `$SPA_HOME`. The Terraform state stays in the environment directory.
- VirtualBox uses `VAGRANT_CWD=$SPA_HOME/vagrant` and `VAGRANT_DOTFILE_PATH=$SPA_ENV_DIR/.vagrant`.

To move a 2.x environment out of the old checkout, run:

```bash
spa init --from /path/to/old-clone ~/Splunk-Platform-Automator/Envs/my-env
cd ~/Splunk-Platform-Automator/Envs/my-env
spa validate
```

`spa init` moves `config/`, `inventory/`, the Terraform state, and **`.vagrant/`**.

> **CAUTION:** Do not leave `.vagrant/` in the old checkout. If you do, the next deploy creates a second set of VMs.

If you copied a full old checkout to use as the environment, run `spa init --force DIR`. Without `--force`, the command exits with code 2. To reset the Software, baseconfig, and apps paths from `paths.yml`, add `--reset-paths`. For all options, run `spa init --help`.

`spa init` does not write a `.gitignore`. If you put the environment in Git, ignore `.vault_pass`, `.venv/`, `.vagrant/`, `.terraform/`, `*.tfstate*`, `*.tfvars`, `tfplan`, and `saved_base_config_apps/`. Commit `config/`, `inventory/`, and `.spa.yml`.

If you run an operator command in a 2.x checkout, the command fails. It does not use the registered default environment. Convert the checkout with `--force`, move it with `--from`, or select an environment with `spa --env NAME`.

## Python and Ansible

Do not use Homebrew Ansible or Homebrew Pydantic. Create the shared virtual environment again with `spa venv rebuild --shared --yes`. For the `reinstall` and `upgrade` options, run `spa venv --help`.

## AWS and VirtualBox

`spa deploy`, `spa destroy`, `spa suspend`, and `spa resume` use the provider in the configuration: `terraform.aws` or `virtualbox:`. A VirtualBox environment directory has no `Vagrantfile`. To list the playbooks, run `spa run list`.

`--hosts` accepts inventory names or roles.

> **WARNING:** Do not remove a running host from the configuration and then deploy. Terraform can terminate the instance.

## Playbook stems (3.0)

`spa run list` shows current names. `spa run OLD` still resolves and prints `use spa run NEW`. Use `spa deploy` and `spa destroy`, not the pipeline playbooks.

| 2.x | 3.0 |
| --- | --- |
| `start_splunk` | `splunk_start` |
| `stop_splunk` | `splunk_stop` |
| `restart_splunk` | `splunk_restart` |
| `run_splunk_command` | `splunk_cli` |
| `call_splunk_rest` | `splunk_rest` |
| `install_splunk` | `splunk_install` |
| `remove_splunk` | `splunk_remove` |
| `enable_splunkweb` | `splunk_web_enable` |
| `disable_stop_splunkweb` | `splunk_web_disable` |
| `add_splunk_license` | `splunk_license` |
| `backup_splunk_etc` | `splunk_backup_etc` |
| `cleanup_backup_dir` | `splunk_backup_cleanup` |
| `update_splunk_certs_web` | `splunk_certs_web` |
| `update_splunk_certs_inputs` | `splunk_certs_inputs` |
| `setup_splunk_roles` | `splunk_setup_roles` |
| `setup_splunk_conf` | `splunk_setup_conf` |
| `upgrade_splunk_shc_rolling` | `upgrade_shc_rolling` |
| `upgrade_splunk_idxc_rolling` | `upgrade_idxc_rolling` |
| `upgrade_splunk_dist_env` | `upgrade_distributed` |
| `provision_terraform_aws` | `aws_provision` |
| `destroy_terraform_aws` | `aws_destroy` |
| `wait_for_terraform_aws_hosts` | `aws_wait_hosts` |
| `deploy_splunk_apps` | `splunk_apps_deploy` |
| `remove_splunk_apps` | `splunk_apps_remove` |
| `run_apps_playbook` | `splunk_apps_playbook_run` |
| `install_ssh_keys` | `ssh_keys` |
| `test_ansible_prereqs` | `ansible_check` |

Unchanged: `deploy_site`, `preflight_deploy`, `setup_common`, `create_linkpage`, `setup_other_roles`, `update_hosts_file`, `upgrade_splunk`. To see the metadata of a playbook, run `spa run NAME --help`.

## Already in 2.5.x

If you jump from an older 2.x (before 2.5) to 3.0:

- `splunk_license_file` and a `license_manager` host are both required (and the reverse).
- Deploy runs a fact-cache preflight (`spa_preflight_deploy`, default on).

## Coming from 1.x

SPA 2.0 introduced a dynamic Ansible inventory plugin and moved topology into `splunk_config.yml`. Before going to 3.0, first ensure the old config includes `plugin: splunk-platform-automator` and that values formerly held in static `inventory/group*` files are represented in config.

For VirtualBox, `start_ip` moved from `general` to `virtualbox`. For old Ansible-only environments, export the effective inventory before migration and compare it with `spa hosts list` afterwards.

## Splunk 9 terminology

Update old config and local apps to current Splunk terminology:

- role `cluster_master` → `cluster_manager`
- role `license_master` → `license_manager`
- clustering mode `master`/`slave` → `manager`/`peer`
- `master_uri` → `manager_uri`
- `clustermaster` stanzas → `clustermanager`

SPA applies current terms in generated configuration for Splunk 9+, but custom/local apps remain your responsibility.
