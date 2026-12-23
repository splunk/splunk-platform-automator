# Upgrade a distributed Splunk environment

This procedure upgrades Splunk Enterprise 8.0 or later to a later version. It uses rolling upgrades for the clusters. Run each command from the environment directory.

- To find the playbooks, run `spa run list`. To see the options of one playbook, run `spa run NAME --help`.
- For the installer source, see [Prepare Software](user-guide.md#prepare-software).
- Splunk publishes the [upgrade order of operations](https://docs.splunk.com/images/d/d3/Splunk_upgrade_order_of_ops.pdf). This page follows that order.

## Before you start

1. Set the new version with `spa config set splunk_defaults.splunk_version VERSION --yes`. Do not edit `splunk_config.yml` manually.
2. For a CCM `daily` or `beta` build, also set `splunk_defaults.splunk_build`. Do this before the first `spa run upgrade_*`.

> **CAUTION:** Pin the build for a `daily` or `beta` upgrade. Each upgrade run resolves `latest` again. An unpinned build can change during the sequence, and the hosts then run different builds. This does not apply to GA (general availability) releases.

To monitor the migration on each host, use these searches:

```text
index=_internal sourcetype=splunk_migration
index=_internal sourcetype=splunk_migration | stats latest(VERSION) by host
```

## 1. Upgrade the management hosts

1. Upgrade the deployment server:

   ```bash
   spa run upgrade_splunk --yes --hosts deployment_server
   ```

2. Upgrade the license manager:

   ```bash
   spa run upgrade_splunk --yes --hosts license_manager
   ```

3. Check the indexer cluster status:

   ```bash
   spa run splunk_cli --yes --hosts cluster_manager -- -e "splunk_command='show cluster-status --verbose'"
   ```

   Make sure that the output shows `Pre-flight check successful .................. YES`. If it does not, stop and repair the cluster first.

4. Upgrade the cluster manager:

   ```bash
   spa run upgrade_splunk --yes --hosts cluster_manager
   ```

5. Upgrade the monitoring console:

   ```bash
   spa run upgrade_splunk --yes --hosts monitoring_console
   ```

## 2. Upgrade the standalone search heads and the deployer

1. Upgrade each standalone search head:

   ```bash
   spa run upgrade_splunk --yes --hosts SEARCH_HEAD1,SEARCH_HEAD2
   ```

2. Upgrade the search head cluster deployer:

   ```bash
   spa run upgrade_splunk --yes --hosts deployer
   ```

## 3. Do a rolling upgrade of the search head cluster

For more information, see the Splunk documentation for a [search head cluster rolling upgrade](https://docs.splunk.com/Documentation/Splunk/latest/DistSearch/SHCrollingupgrade).

1. Make sure that a recent KV Store backup exists.
2. Check the cluster status and the KV Store status:

   ```bash
   spa run splunk_cli --yes --hosts sh1 -- -e "splunk_command='show shcluster-status'"
   spa run splunk_cli --yes --hosts sh1 -- -e "splunk_command='show kvstore-status'"
   ```

3. Move the captain to the last member of the cluster. In this example, the last member is `sh3`:

   ```bash
   spa run splunk_cli --yes --hosts sh1 -- -e "splunk_command='transfer shcluster-captain -mgmt_uri https://sh3:8089'"
   spa run splunk_cli --yes --hosts sh1 -- -e "splunk_command='show shcluster-status'"
   ```

4. Start the rolling upgrade:

   ```bash
   spa run upgrade_shc_rolling --yes
   ```

5. Run some searches and open some dashboards. Make sure that they work correctly.

## 4. Do a rolling upgrade of the indexer cluster

For more information, see the Splunk documentation for an [indexer cluster rolling upgrade](https://docs.splunk.com/Documentation/Splunk/latest/Indexer/Searchablerollingupgrade#Perform_a_rolling_upgrade).

1. Start the rolling upgrade:

   ```bash
   spa run upgrade_idxc_rolling --yes
   ```

2. Sometimes a peer moves its primary copies but does not stop. Its status then goes back to `Up`, and the upgrade does not continue. In this case, send the decommission request again:

   ```bash
   spa run splunk_rest --yes --hosts INDEXER_NAME -- -e "splunk_software_rest_endpoint=/services/cluster/slave/control/control/decommission" -e "splunk_software_rest_method=POST"
   ```

## 5. Upgrade the forwarders

1. Upgrade the heavy forwarders:

   ```bash
   spa run upgrade_splunk --yes --hosts heavy_forwarder
   ```

2. Upgrade the intermediate universal forwarders one at a time:

   ```bash
   spa run upgrade_splunk --yes --hosts iuf1
   spa run upgrade_splunk --yes --hosts iuf2
   ```

   > **CAUTION:** Do not upgrade the two hosts of an intermediate forwarder pair at the same time. Data stops when both are down.

3. Upgrade the universal forwarders:

   ```bash
   spa run upgrade_splunk --yes --hosts universal_forwarder
   ```

## 6. Check all versions

```bash
spa run splunk_cli --yes -- -e "splunk_command='version'"
```
