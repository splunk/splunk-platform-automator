# AWS

For a first lab, see the [quick start](quick-start.md). Use `spa` for all work. Do not edit the generated Terraform variables, do not run Terraform directly, and do not keep a second inventory.

## Discover and configure

SPA reads AWS credentials from the standard AWS credential chain, or from env or vault lookups in the configuration. Never print the keys.

1. Create IAM access keys in the [IAM console](https://console.aws.amazon.com/iam/), or use `AWS_PROFILE`.
2. Create an EC2 key pair in the region of the environment ([EC2 console](https://console.aws.amazon.com/ec2/)). Keep the private key file (PEM) on the controller.
3. Check the access and read the live values of the region:

   ```bash
   spa provider aws check-auth
   spa provider aws regions list
   spa provider aws survey --region REGION
   spa config explain provider.aws
   ```

SPA does not create IAM users or key pairs.

`spa provider aws` selects the region in this order: `--region`, `AWS_REGION`, `AWS_DEFAULT_REGION`, then the `region` of the active profile in `~/.aws/config`. The command output names the source. Provision, suspend, resume, and destroy always use `terraform.aws.region` from the environment configuration.

AMI IDs, instance types, and subnets are different in each region and change over time. Get current values from `spa provider aws survey`. Usual SSH users are `ec2-user` (Amazon Linux and RHEL) and `ubuntu` (Ubuntu).

Set `terraform.aws`: region, AMI, key pair, SSH user and key, security groups, instance type, and root volume. A per-host `terraform.aws` value overrides the global value. The Terraform modules stay in `SPA_HOME`. The Terraform state stays in `SPA_ENV_DIR`.

The image must have Python. SPA installs acl and PolicyKit unless `os.install_required_packages` is false. Use `os.remote_command` only for a repeatable bootstrap step before deploy. If that command fails, provisioning stops.

## Network prerequisites

The security groups and the key pair must exist in the region before you deploy. SPA does not create security groups ([ROADMAP #58](../ROADMAP.md)). Put the name of an existing group in `terraform.aws.security_group_names`. The lab default is `Splunk_Basic`.

### Example Basic AWS Security Group `Splunk_Basic`

Inbound:

| Type | Protocol | Port range | Source | Description |
| --- | --- | --- | --- | --- |
| All TCP | TCP | 0–65535 | 172.31.0.0/16 | Internal traffic in the default VPC CIDR |
| Custom TCP | TCP | 8000 | 0.0.0.0/0 | Splunk Web |
| SSH | TCP | 22 | 0.0.0.0/0 | SSH |

Outbound: all traffic to `0.0.0.0/0`.

> **CAUTION:** The source `0.0.0.0/0` is for a lab only. Before production, limit SSH and Splunk Web to trusted networks.

## Provision and deploy

```bash
spa validate
spa deploy --yes
```

`spa deploy` creates the missing hosts and waits until SSH works. It then runs the host check and installs Splunk.

To see the Terraform plan without changes, run:

```bash
spa hosts provision --yes -- --tags plan
```

For other host-only Terraform work, run `spa hosts provision --help`.

Terraform attaches the disks in `terraform.aws.additional_volumes`. `spa deploy` formats each disk and mounts it at its `mount` path. An indexer volume path in `splunk_defaults.splunk_indexer_volumes` must point to a mounted path.

## Operate

| Task | Command |
| --- | --- |
| Show the host status | `spa hosts list --status` |
| Add a host and install Splunk | `spa config add`, then `spa deploy --yes` |
| Stop the instances and keep the disks | `spa suspend --yes` |
| Start the instances | `spa resume --yes` |
| Remove all managed resources | `spa destroy --yes` |

> **WARNING:** Do not remove a running host from the configuration and then deploy. Terraform can terminate the instance.

The Terraform module files are in [`terraform/aws/`](../terraform/aws/).
