# Apps

You declare apps in `splunk_config.yml`. The first `spa deploy --yes` installs them. On a lab that is already running, apply app changes with `spa run splunk_apps_deploy --yes`.

To find the schema, the apps, and the examples, use these commands:

```bash
spa config explain splunk_app_deployment
spa apps search QUERY
spa apps snippet APP_ID
spa apps add --help
```

An app can come from Splunkbase, from a local repository, or from a URL. For a controlled lab, pin the version. `spa apps download APP_ID --yes` puts the archive in `apps_dir`. It does not change the configuration.

Splunkbase downloads need a Splunk.com account. Export `SPLUNKBASE_USERNAME` and `SPLUNKBASE_PASSWORD` in the shell. SPA reports each variable as **set / not set**. In the YAML, use `lookup('env', ...)`.

## HTTP Event Collector

The HTTP Event Collector (HEC) is not a row in `splunk_app_deployment.apps`. Add a `splunk_hec` entry, then set `hec:` on each host that receives HEC data. All members of a cluster use the same `hec:` value. If you do not set `token`, SPA generates a UUID. For the full rules, run `spa config explain splunk_hec.hec_name`.

## Where an app goes

A normal app needs `target_roles`. SPA then selects the distribution path:

| Target | SPA stages the app on | Splunk distributes it with |
| --- | --- | --- |
| Deployment clients | Deployment server | Server class |
| Indexer cluster peers | Cluster manager | Indexer bundle |
| Search head cluster members | Deployer | Search head cluster bundle |
| Standalone or explicit direct target | Target host | Direct install |

`deployment_target: direct` does not use the cluster or the deployment server. Use it only when you must: central distribution is usually safer for a cluster.

## Filter targets

- `hosts_whitelist` and `hosts_blacklist` select standalone search hosts. Do not use them for cluster members.
- `shc_whitelist` and `shc_blacklist` select search head clusters by name.
- `idxc_whitelist` and `idxc_blacklist` select indexer clusters by name.
- `sc_whitelist` and `sc_blacklist` set the server class patterns on the deployment server.
- A premium app can use a host whitelist or a search head cluster whitelist, but not both. Premium apps do not support blacklists.

If no host matches the filters, SPA does not deploy the app. For the full schema, run `spa config explain splunk_app_deployment.apps`.

## Install, update, and remove

```bash
spa apps add APP_ID --roles ROLE --yes
spa validate
spa hosts check
spa run splunk_apps_deploy --yes
```

- `state: present` installs or updates the app.
- `spa apps remove` changes only the configuration. It does not remove files from the hosts. To uninstall, set `state: absent`, then run `spa run splunk_apps_remove --yes`.
- `update_mode: merge` is the default. It keeps files that are not in the new archive. `update_mode: clean` replaces the app directory.
- `target_download: true` makes each host download the app from Splunkbase. The hosts then need access to Splunkbase.

You can use `--hosts` to limit the run. Apps for a cluster still go to the cluster manager or the deployer. If `spa apps add 1841` (ITSI) asks for Java 21, set it with `spa config set`, then run `spa run setup_common --yes`. On CCM, use this `spa run` path to add apps to a running lab. You cannot add hosts to a running CCM lab.

## Customize an app

Per-app `customizations` can remove files, write `local/` configuration, change index paths, or run a task file or role. For the keys, run `spa config explain splunk_app_deployment.apps.customizations.remove`. To run a curated customization again without a full deploy, run `spa run splunk_apps_playbook_run --help`.

> **CAUTION:** `force_local_configs`, `force_run_playbook`, `force_run_playbook_after_restart`, and `force_install` are for one corrective run. Remove the flag after that run. If you keep it, each later deploy does the work again.

## ITSI and content packs

```bash
spa apps add 1841 --yes
spa apps content-packs list 5391
spa apps add 5391 --content-pack NAME --yes
```

The premium role selects the ITSI targets, not `target_roles`. `spa apps content-packs list 5391` shows the exact pack folder names in the Content Library release. A pack that has its own Splunkbase ID is a separate app. Add it with that ID, not with `--content-pack`. For the options, run `spa apps content-packs list --help` and `spa apps add --help`.

## Enterprise Security

```bash
spa apps snippet 263
spa apps add 263 --yes
```

- Enterprise Security (ES) is Splunkbase app 263 (`premium_app: es`). `spa apps add 263` does not accept `--roles`.
- ES needs an Enterprise license, an ES license, and a `license_manager` host.
- SPA installs ES with `splunk install app` and then `| essinstall`. Do not skip `essinstall`.
- ES contains the Common Information Model (CIM). Do not add Splunkbase app 1603.
- Java 21 is for ITSI only. ES does not need it.
- Install ES on one dedicated search head, or on one dedicated search head cluster in one site. Do not install ES on a search head cluster that spans more than one site.
- For `ssl_enablement`, run `spa config explain splunk_app_deployment.apps.ssl_enablement`.
- For a full lab, use [examples/single_node_es.yml](../examples/single_node_es.yml). You cannot select this file as a topology in `spa init`. For production, ES needs 16 CPUs and 32 GB of memory.

SPA also installs two apps of its own:

- `spa_es_indexes` contains the ES index definitions. When you remove it, SPA removes only this app. The index data stays.
- `spa_es_shc_limits` sets the upload limit for a search head cluster.

To convert a legacy `app_id: 263` row that has `target_roles`, run `spa apps remove 263 --yes`, then `spa apps add 263 --yes`.

## Verify

```bash
spa run verification/verify_app_deployment --help
spa run verification/verify_es --help
spa run verification/verify_itsi --help
spa run verification/debug_app_scope --help
```

If an app goes to the wrong host, check these items in this order: `target_roles`, cluster membership, `deployment_target`, and the filters. Contributors: see [tests/README.md](../tests/README.md).
