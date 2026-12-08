# AWS baseline for SPA lab configs

Global `terraform.aws` block applies to all hosts unless overridden per host in `splunk_hosts[].terraform.aws`.

## Lab defaults (config / infra test)

| Setting | Default | Notes |
|---------|---------|-------|
| `instance_type` | `t3.medium` | Config tests; not capacity proof |
| `root_volume_size` | 50 | GB, `gp3` |
| `additional_volumes` | omit | Extra EBS volumes. Each item needs `device_name`, `volume_size` (minimum 8), and `mount`. Omit `filesystem` to keep xfs. Changing the list replaces the instance. |
| `region` | User/org choice | Discover via `spa provider aws` |
| `security_group_names` | `Splunk_Basic` | If present in account |
| `key_name` | User key in region | Must exist |
| `ssh_private_key_file` | Controller path | e.g. `~/.ssh/aws_key.pem` |
| `tags.SPADirName` | `{{ spa_env_dir | basename }}` | Env dir folder name |

## Feature / app lab

- Larger SH instance type may be needed (ITSI, ES)
- ITSI: Java 21 on search tier — see [aws-os-matrix.md](aws-os-matrix.md)
- License files in `splunk_defaults.splunk_license_file`

## Production-like lab

- Per-tier overrides only when justified; document cost in header
- Do not auto-size from ingest — PS / capacity planning

## Example global block

Recommended OS: **Amazon Linux 2023**, **RHEL 10**, or **Ubuntu 24.04** (latest AMI in region). Pair with matching `os:` block in [aws-os-matrix.md](aws-os-matrix.md). SPA installs acl and PolicyKit unless `os.install_required_packages` is false.

```yaml
terraform:
  aws:
    region: "eu-central-1"
    ami_id: "ami-xxxxxxxx"  # AL2023 | RHEL 10 | Ubuntu 24.04 — verify in console or API
    ssh_username: "ec2-user"  # "ubuntu" for Ubuntu AMIs
    key_name: "aws_key"
    ssh_private_key_file: "~/.ssh/aws_key.pem"
    security_group_names: ["Splunk_Basic"]
    instance_type: "t3.medium"
    root_volume_size: 50
    root_volume_type: "gp3"
    # additional_volumes:            # omit for no extra volumes
    #   - device_name: /dev/xvdb
    #     volume_size: 100
    #     mount: /splunkdata/hot
    tags:
      Env: "Splunk Lab"
      SPADirName: "{{ spa_env_dir | basename }}"
      splunkit_data_classification: "public"
      splunkit_environment_type: "non-prd"
```

## `spa provider aws` usage

From repo root (requires `boto3` and AWS credentials):

```bash
spa --agent provider aws check-auth
spa --agent provider aws regions list
spa --agent provider aws latest-ami --region eu-central-1 --os all
spa --agent provider aws instance-types list --region eu-central-1 --family t3
spa --agent provider aws key-pairs list --region eu-central-1
spa --agent provider aws security-groups list --region eu-central-1
spa --agent provider aws describe-ami --region eu-central-1 --ami-id ami-xxx
spa --agent provider aws validate --region eu-central-1 \
  --ami-id ami-xxx --key-name aws_key --security-groups Splunk_Basic --instance-type t3.medium
spa --agent provider aws survey --region eu-central-1
```

`--region` wins. When it is omitted, `spa provider aws` uses `AWS_REGION`, then `AWS_DEFAULT_REGION`, then `region` in `~/.aws/config` for the active profile. Text output names that source, and `spa provider aws regions list` marks the region with `selected`. `--json` and `--agent` print the envelope (`schema_version`); live fields (`region_source`, `aws_config_region`, `aws_config_profile`, `account`, `recommended_amis`, `items`) are under `data`. `regions list --json` still returns `data.aws_config_region` and `data.aws_config_profile` from `~/.aws/config`, even when an environment config sets the region first. Provision and the other lifecycle commands still read `terraform.aws.region` from the environment config.

## Prerequisites checklist

- AWS credentials (env or profile)
- Key pair exists in target region
- Security group allows SSH (and Splunk ports as needed)
- SSH private key on Ansible controller
- AMI valid in target region (AMIs expire — prefer API discovery)

## Static fallback (no AWS API)

If `spa --agent provider aws check-auth` fails or boto3 is missing, follow [aws-without-credentials.md](aws-without-credentials.md). Inspect `spa --agent config explain provider.aws`, then select it with `spa --agent config provider aws`; use [aws-os-matrix.md](aws-os-matrix.md) for `ssh_username` and `os.packages`. **Verify AMI IDs in the AWS console** before provision, or re-run discovery when credentials are available.
