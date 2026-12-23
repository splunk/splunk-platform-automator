# Install Splunk Platform Automator

Primary path for operators: **install the framework once**, then `spa init` for each environment. Git clone remains the contributor path.

Do not copy `ansible/` into an environment directory. `SPA_HOME` is the install prefix (or clone). `SPA_ENV_DIR` is any directory `spa init` created.

## Installer (recommended)

The installer needs **Python 3.9 or later** with the `venv` module. Only AWS needs Terraform. The script always installs the latest GitHub release. For the options, run `./install.sh --help`.

```sh
curl -fsSL https://github.com/splunk/splunk-platform-automator/releases/latest/download/install.sh | sh
spa skills install cursor
```

The script then downloads matching `spa-framework-*.tar.gz` from the same latest release (or `--version` / `SPA_VERSION`).

Defaults:

| Setting | Default | Override |
| --- | --- | --- |
| Prefix (`SPA_HOME`) | `${XDG_DATA_HOME:-~/.local/share}/spa` | `--prefix` or `SPA_PREFIX` |
| Wrapper on `PATH` | `~/.local/bin/spa` | `--bindir` or `SPA_BINDIR` |
| Release | latest | `--version X.Y.Z` or `SPA_VERSION` |

The installer ignores a relative `XDG_DATA_HOME` and uses `~/.local/share/spa`. The environment configuration and the Terraform state stay in each `SPA_ENV_DIR`. If the shell cannot find `spa`, add `~/.local/bin` to your `PATH`. If you create a virtual environment yourself, install the requirements, then run `spa doctor`. See `spa venv --help`.

From a checkout or an already extracted tarball:

```bash
./install.sh
./install.sh --from spa-framework-X.Y.Z.tar.gz --prefix /opt/spa --bindir ~/.local/bin
```

`--force` replaces an existing prefix. `--skip-venv` / `--skip-doctor` skip those steps.

Then follow the [quick start](quick-start.md). Keep each environment outside the replaceable install prefix.

Keep the PS baseconfig apps, and the installers that you upload, **outside** `SPA_HOME`. `install.sh --force` deletes the prefix. Set the shared directories one time:

```bash
spa environment set --create-defaults --yes
spa init --example cm_2idxc_sh --provider aws my-env
cd ~/Splunk-Platform-Automator/Envs/my-env
```

What belongs in those directories, and how shared path defaults work: [Prepare Software](user-guide.md#prepare-software).

## Upgrade

When `spa` is already on PATH from a prefix install, upgrade in place:

```bash
spa version check
spa self update --yes
```

For the options, run `spa self update --help`. On a host without internet access, copy the framework tarball to the host and run `spa self update --from FILE --yes`.

`spa self update` stops if `Software`, `Baseconfigs`, `Apps`, or `Envs` is in `$SPA_HOME`. Move the directory out, then set the new path with `spa environment set --software-dir DIR` (or `--baseconfig-dir`, `--apps-dir`, `--env-dir`).

A git clone is not a prefix. To update a clone, run `git pull`, then `spa venv upgrade --shared --yes` and `spa skills update`.

If `spa` is not on PATH, bootstrap (or re-bootstrap) with the installer. `--force` replaces an existing prefix:

```sh
curl -fsSL https://github.com/splunk/splunk-platform-automator/releases/latest/download/install.sh | sh -s -- --force
```

Uninstall stays `install.sh --uninstall`. Splunk upgrades stay `spa run upgrade_*`.

## Shell completion

`spa completion bash` and `spa completion zsh` print a function. spa does not edit the shell startup file.

`spa completion --help` shows how to load it.

## Uninstall

`install.sh --uninstall --yes` removes the prefix (`SPA_HOME`) and the matching PATH wrapper (`~/.local/bin/spa` by default). It is **not** `spa destroy`: env dirs, Terraform state, AWS, and `~/.config/spa` stay untouched.

```bash
./install.sh --uninstall --yes
./install.sh --uninstall --yes --prefix /opt/spa --bindir ~/.local/bin
```

The prefix is deleted only if it looks like an SPA tree (`ansible.cfg`, `bin/spa`, `ansible/`). The wrapper is deleted only if it points at that prefix. Do not `rm -rf` a git clone you still need; uninstall is for an installed prefix. Agents must pass `--yes` (no interactive prompt).

## Extract anywhere

Build or download `spa-framework-X.Y.Z.tar.gz` (no wrapping directory). Unpack wherever you want:

```bash
mkdir -p ~/src/spa && tar -xzf spa-framework-X.Y.Z.tar.gz -C ~/src/spa
export SPA_HOME=~/src/spa
"$SPA_HOME/bin/spa" venv create --shared --yes
export PATH="$SPA_HOME/bin:$PATH"
spa init --example cm_2idxc_sh --provider aws my-env
cd ~/Splunk-Platform-Automator/Envs/my-env
```

`bin/spa` resolves the framework from its own path, so a symlink to `$SPA_HOME/bin/spa` is enough if that tree stays put. The installer wrapper also sets `SPA_HOME` and prefers the prefix venv.

Pack a tarball from a checkout:

```bash
./scripts/pack-framework.sh -o spa-framework-$(cat VERSION).tar.gz
```

The archive excludes `tests/`, `.git`, GitHub workflows, and lab `config/` / `inventory/`.

## Develop SPA (git clone)

```bash
git clone https://github.com/splunk/splunk-platform-automator.git
cd splunk-platform-automator
bin/spa venv create --shared --yes
spa doctor
```

Repair an existing shared venv with `spa venv reinstall --shared --yes`, bump
packages and Ansible collections with `spa venv upgrade --shared --yes`, or
delete and recreate it with `spa venv rebuild --shared --yes`. These commands
target this `SPA_HOME` explicitly, even if the shell has a stale `SPA_VENV_DIR`.

For the shared workspace and the installers, see [Prepare Software](user-guide.md#prepare-software). For the path rules, see the [user guide](user-guide.md#understand-the-paths). For other directories, run `spa environment set --help`.

## VirtualBox

Needed only when `virtualbox:` is in `splunk_config.yml`. `spa doctor --provider virtualbox` (or `spa doctor` from a VirtualBox env) checks Vagrant, VirtualBox, the driver match, and `vagrant-vbguest`. `spa hosts ssh` / `copy` use inventory. VirtualBox names each VM `{env}_{host}` from the environment directory basename and inventory hostname.

Set `virtualbox.root_disk_size` and `virtualbox.additional_disks` before the first deploy. See `spa config explain virtualbox.additional_disks`. VirtualBox attaches extra disks only when it creates the VM. To change the disks later, run `spa destroy --yes`, then `spa deploy --yes`.

> **CAUTION:** Before you deploy again, delete each old `{hostname}-dataDiskN.vdi` file in the VirtualBox VM folder. If an old file stays, the next VM create fails.

**macOS (Homebrew):**

```bash
brew tap hashicorp/tap
brew install hashicorp/tap/hashicorp-vagrant
brew install --cask virtualbox
vagrant plugin install vagrant-vbguest
```

Use HashiCorp's Vagrant formula. VirtualBox 7.2 needs Vagrant 2.4+; `spa doctor` fails if there is no driver for your VirtualBox. `vagrant-vbguest` is required so guests get Additions (clock skew without them). If a guest never comes up, destroy that host and run `spa deploy --yes` again.

**Linux:** [HashiCorp Linux packages](https://developer.hashicorp.com/vagrant/install#linux), then VirtualBox from the distro or [Oracle](https://www.virtualbox.org/wiki/Linux_Downloads):

```bash
# Debian/Ubuntu (after adding the HashiCorp apt repo)
sudo apt-get update && sudo apt-get install -y vagrant
sudo apt-get install -y virtualbox
vagrant plugin install vagrant-vbguest

# Fedora / RHEL (after adding the HashiCorp yum repo)
sudo dnf install -y vagrant VirtualBox
vagrant plugin install vagrant-vbguest
```

## WSL2

[Windows Subsystem for Linux](https://learn.microsoft.com/en-us/windows/wsl/install) can run SPA and drive VirtualBox on the Windows host.

1. Add this to `/etc/wsl.conf`, then run `wsl --shutdown` from Windows:

   ```ini
   [automount]
   options = "metadata"
   ```

2. Install the `virtualbox_WSL2` Vagrant plugin. This is a host prerequisite reported by `spa doctor`, not a daily operator command.
3. Export `VAGRANT_WSL_ENABLE_WINDOWS_ACCESS=1` and add the Windows VirtualBox directory (commonly `/mnt/c/Program Files/Oracle/VirtualBox`) to WSL `PATH`.

Day-to-day operation remains `spa deploy`, `spa hosts ssh`, and the other commands in the [user guide](user-guide.md). Custom Python or Ansible pins for contributors: [contributing](contributing.md). Ansible comes from `spa_venv`, not a system install.
