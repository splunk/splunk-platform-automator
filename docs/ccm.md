# CCM (employee-only)

For a first lab, see the [quick start](quick-start.md).

Corporate Cloud Manager (CCM) is a REST portal over AWS for Splunk staff. SPA creates CCM **EC2** deployments, then installs Splunk with Ansible. CCM does **not** use Terraform. It is **not** a CCM Splunk install (`?type=splunk`). Public labs use `aws`, `virtualbox`, or `external`.

## Discover and configure

1. Create a personal access token and an SSH key in the [CCM UI](https://ccm.splunkits.io/). Keep the private key file on the controller.
2. Export the token as `CCM_TOKEN` in the shell. It is not a configuration key. In YAML, use `lookup('env', 'CCM_TOKEN')`.
3. Check the access and read the live catalog:

   ```bash
   spa provider ccm check-auth
   spa provider ccm survey
   spa config explain provider.ccm
   ```

`spa doctor` and `spa provider ccm check-auth` report the token as **set / not set**. They never print it.

Write the `ccm:` block with `spa config provider ccm`. Select the OS, instance type, and disk from `spa provider ccm survey`. Do not copy a fixed list. For the business purpose and operation hours values, run `spa provider ccm --help`.

`ccm.ssh_username` is always `splunker`. Set `ccm.key_name` to the name of the key in CCM. SPA does not create keys.

`spa init --provider ccm` adds the remote-provider defaults (host name settings, host-side download, and TLS). For an existing environment, run `spa config merge remote-provider --yes`.

## Provision and deploy

```bash
spa init --example TOPOLOGY --provider ccm ENV
spa validate
spa deploy --yes
```

`spa validate` checks the CCM rules: the token, a TTL (time to live) of 1–30 days, the host limit, the key file, and no `external:` hosts in the same environment. Provision writes `$SPA_ENV_DIR/ccm/state.json`. That file never contains the token.

CCM sets the number of hosts when it creates the deployment. To add a host, run `spa destroy --yes`, add the host to the configuration, then run `spa deploy --yes`.

CCM attaches the extra disks in `ccm.ebs_storage`. `spa deploy` formats and mounts them. An indexer volume path must point to a mounted path.

For a `daily` or `beta` upgrade, see [Upgrade](upgrade.md#before-you-start).

## Operate

| Task | Command |
| --- | --- |
| Show the host status | `spa hosts list --status` |
| Stop the instances and keep the disks | `spa suspend --yes` |
| Start the instances | `spa resume --yes` |
| Keep the lab running after a business-hours stop | `spa provider ccm operation-hours set manual --yes`, then `spa resume --yes` |
| Extend the TTL (new expiry is now plus N days, 1–30) | `spa provider ccm ttl extend --days N --yes` |
| Remove the CCM deployment and the local state | `spa destroy --yes` |

`spa resume --yes` starts the lab after `spa suspend` or after a CCM business-hours stop. It waits until each instance is `running` and has an IP address, then updates the inventory. `spa suspend --yes` waits for `stopped` in the same way. Resume does not change the operation hours. If the operation hours are `business_hours` and the time is outside Monday–Friday 08:00–18:00 in the deployment time zone, SPA warns that CCM can stop the instances again.

> **CAUTION:** When the TTL expires, CCM removes the whole deployment. `spa resume`, `spa suspend`, and `spa deploy` cannot restore it. Run `spa destroy --yes` to clear the local state, then run `spa deploy --yes` to create a new lab.
