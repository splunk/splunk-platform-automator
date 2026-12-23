# Build a clustered ITSI config

This page gives copy-paste `spa config` and `spa apps` commands for an AWS lab.
The lab has an indexer cluster, a search head cluster, ITSI, two content packs,
one extra app, and a standalone search head. The procedure stops at
`spa validate`. To look up a setting, use `spa config search` or
`spa config explain PATH`. Run the commands in the directory where you want
`./itsi-lab`.

## Before you start

Export `SPLUNK_ADMIN_PASSWORD`, `SPLUNK_IDXC_PASSWORD`, and `SPLUNK_SHC_PASSWORD`.
Later steps also need `SPLUNKBASE_USERNAME` and `SPLUNKBASE_PASSWORD`. Do not
put the values in this file or in the shell history. `spa init` reports each
variable as **set / not set** and creates the environment. `spa validate` fails
if a variable is missing. If the three passwords are not set after init, you
get this error:

```text
Environment variables required by splunk_config.yml are not set: SPLUNK_ADMIN_PASSWORD, SPLUNK_IDXC_PASSWORD, SPLUNK_SHC_PASSWORD.
Export each variable to a non-empty value and rerun the command.
```

The error lists variable names only.

## 1. Create the AWS environment

```bash
spa init --example cm_2idxc_3shc_ds --provider aws ./itsi-lab
cd itsi-lab
```

This command copies the AWS example: the region, the AMI, the key names,
`Splunk_Basic`, and `t3.medium`. It does not connect to AWS. The hosts are
`cm`, `idx1` and `idx2`, `sh1` to `sh3` in `shc1`, and `ds`. `ds` is the
deployment server and the deployer. Replace the example AMI and keys before
you deploy.

## 2. Set the image and size the indexers and search-head cluster

The AMI is one global value, so `config set` changes it. A host selector sets
the instance type of the search head cluster members. A fragment sets the
instance type of the indexers.

```bash
spa config explain terraform.aws.ami_id
spa config set terraform.aws.ami_id ami-0f5fb818aeff8f5fb --yes
spa config explain splunk_hosts.terraform.aws.instance_type
spa config set 'splunk_hosts[iter.prefix=sh].terraform.aws.instance_type' c5.4xlarge --yes
mkdir -p fragments
cat > fragments/indexer-size.yml <<'EOF'
splunk_hosts:
  - iter:
      prefix: idx
      numbers: 1..2
    terraform:
      aws:
        instance_type: c5.4xlarge
EOF
spa config merge --file fragments/indexer-size.yml --yes
```

`cm`, `ds`, and the later standalone search head keep `t3.medium`.

## 3. Look up packages and hosts

```bash
spa config explain
spa config search packages
spa config explain os
spa config explain os.packages
spa config explain splunk_hosts
spa config explain splunk_hosts.os.packages
```

`explain` prints a command for `os.packages`. Do not run it unless you want
optional tools. Deploy installs acl and PolicyKit unless
`os.install_required_packages` is false. Java 21 goes on the search hosts
(step 7), not in the global `os` block.

## 4. Preview the ITSI requirements

```bash
spa apps add 1841 --dry-run
```

The command exits with code 1. It names the missing license manager, license
file, and Java 21. It does not change the file. If the configuration does not
reference the admin password yet, run
`spa config set splunk_defaults.splunk_admin_password --from-env SPLUNK_ADMIN_PASSWORD --yes`.

## 5. Name the hosts and turn on TLS

```bash
spa config set splunk_defaults.splunk_set_servername true --yes
spa config set splunk_defaults.splunk_set_default_hostname true --yes
spa config set splunk_defaults.splunk_loginpage_print_userpw false --yes
spa config set splunk_defaults.splunk_ssl.web.enable true --yes
spa config set splunk_defaults.splunk_ssl.inputs.enable true --yes
spa config set splunk_defaults.splunk_ssl.outputs.enable true --yes
```

Boolean values are JSON, so `true` and `false` have no quotes. These settings
write the host name into Splunk `serverName` and the default event host. They
hide the admin password on the login page. They turn on TLS for Splunk Web,
inputs, and outputs. They do not install your own certificates.

AWS init already turns on host-side download of the installers. To upload the
installers from the controller, see
[Prepare Software](user-guide.md#prepare-software).

## 6. Add a management host

```bash
spa config explain splunk_hosts.roles
mkdir -p fragments
cat > fragments/management-host.yml <<'EOF'
splunk_hosts:
  - name: lm
    roles:
      - license_manager
EOF
spa config merge --file fragments/management-host.yml --resolve splunk_defaults.splunk_license_file Splunk_Enterprise.lic --yes
```

`ds` stays the only deployer, because `shc1` can have only one. `lm` is only
the license manager. A license manager needs a license file, so the merge
command gives `Splunk_Enterprise.lic`. `cm` stays the cluster manager and the
monitoring console.

## 7. Add the ITSI license and Java

```bash
mkdir -p fragments
cat > fragments/license-and-java.yml <<'EOF'
splunk_defaults:
  splunk_license_file:
    - Splunk_ITSI.lic
splunk_hosts:
  - iter:
      prefix: sh
      numbers: 1..3
    os:
      packages: [java-21-openjdk]
EOF
spa config merge --file fragments/license-and-java.yml --yes
```

The merge adds `Splunk_ITSI.lic` next to the Enterprise license. Both names
are file names in the Software directory. The merge also adds `java-21-openjdk`
to the search heads. That package name is correct for Amazon Linux and RHEL.

## 8. Add ITSI and two content packs

First, look at the pack folders in the Content Library release. For the
options, run `spa apps content-packs list --help`.

```text
spa apps content-packs list 5391
```

```bash
spa apps add 1841 --yes
spa apps add 5391 --content-pack DA-ITSI-CP-nix --content-pack DA-ITSI-CP-windows --yes
cat > fragments/content-pack-customizations.yml <<'EOF'
splunk_app_deployment:
  apps:
    - app_id: 5391
      content_pack_apps:
        - name: DA-ITSI-CP-nix
          content_pack_install: true
          content_pack_api:
            install_all: true
            enabled: false
          customizations:
            run_playbook_after_restart: ansible/apps_playbooks/DA-ITSI-CP-nix_configure.yml
        - name: DA-ITSI-CP-windows
          content_pack_install: true
          content_pack_api:
            install_all: true
            enabled: false
          customizations:
            run_playbook_after_restart: ansible/apps_playbooks/DA-ITSI-CP-windows_configure.yml
EOF
spa config merge --file fragments/content-pack-customizations.yml --yes
```

All search heads are in `shc1`, so ITSI does not need `shc_whitelist` yet.
Do not set `force_run_playbook_after_restart`. Without it, the configure
playbook runs again only when the pack changes.

## 9. Add the ITSI prerequisite apps

```bash
spa apps add 2882 --roles search_head --yes
spa apps add 2890 --roles search_head --yes
spa config set 'splunk_app_deployment.apps[app_id=2890].customizations.run_playbook' ansible/apps_playbooks/Splunk_ML_Toolkit-configure.yml --yes
spa apps add 1621 --roles search_head --yes
```

These commands add Python for Scientific Computing, the Machine Learning
Toolkit (MLTK), and the Common Information Model (CIM) to the search heads.
You can also attach the MLTK playbook when you add the app:
`spa apps add 2890 --roles search_head --customize --yes`.

## 10. Search for the Unix add-on

```bash
spa apps search unix
```

The matching row is app `833` (`Splunk_TA_nix`). A `playbook` marker on the
row means that `--customize` can attach a curated playbook.

## 11. Add an app for the universal forwarder

```bash
spa apps add 833 --roles universal_forwarder --customize --yes
```

The playbook turns on the metric inputs of the add-on. They send data to the
`itsi_im_metrics` index.

## 12. Show why a standalone search head needs a filter

```bash
cat > fragments/shs.yml <<'EOF'
splunk_hosts:
  - name: shs
    roles: [search_head]
    os:
      packages: [java-21-openjdk]
EOF
spa config merge --file fragments/shs.yml --yes
```

The command exits with code 1 and prints `itsi.search_tier`. It does not
change the file. Without a filter, ITSI goes to both `shc1` and `shs`.

> **CAUTION:** Exit code 1 means that nothing changed. An agent must not
> report this result as saved.

## 13. Keep ITSI on the search-head cluster

```bash
spa config merge --file fragments/shs.yml --resolve 'splunk_app_deployment.apps[app_id=1841].shc_whitelist' '["shc1"]' --yes
```

One transaction adds `shs` with Java and sets `shc_whitelist` to `shc1`.

## 14. Review and validate

```bash
spa config migrate --yes
spa config get --full
spa validate
```

`spa validate` needs a `schema_version` in the file. `spa config migrate --yes`
writes it. Before you validate:

1. Export each referenced variable.
2. Put `Splunk_Enterprise.lic` and `Splunk_ITSI.lic` in the Software directory.

With host-side download on AWS, the controller does not need installer
tarballs. See [Prepare Software](user-guide.md#prepare-software).

## Provision it yourself

Confirm the AMI, key pair, security group, and region, then run:

```bash
spa deploy --yes
```

Those commands are not part of the checked transcript above.
