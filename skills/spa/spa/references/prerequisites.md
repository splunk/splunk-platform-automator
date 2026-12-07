# Prerequisites

`spa init` already runs host prerequisite checks and stays quiet when they pass. Run `spa validate` before mutating infrastructure. `spa doctor` is the full host-tool catalog if you need it. When any `cup.connect` is true, doctor, validate, and deploy fail until cup is on PATH or `connect` is unset.

A missing Linux installer identity names `spa software register ARCHIVE --yes` or `spa software register --version V --build B --yes`. `spa software search --version 10.6` lists public 10.6.x GA from splunk.com (online by default; no tarball GET). Copy the tarball basename into `spa software download ARCHIVE --yes` and `spa software register ARCHIVE --yes`. Register writes `$SPA_SOFTWARE_DIR/splunk-software.yml` (version, build, and architecture); `spa init`, `spa validate`, and `spa deploy` never create or refresh it. `spa software refresh --yes` writes public GA for the current major and the previous major from splunk.com (not unreleased builds; no fetcher). When the identity is known but the upload tarball is missing, doctor and preflight name `spa software download --yes`. Windows MSI still needs a local file under Software.

- Enterprise: https://www.splunk.com/en_us/download/splunk-enterprise.html
- Universal Forwarder (Linux tgz and Windows MSI): https://www.splunk.com/en_us/download/universal-forwarder.html

When `splunk_download.splunk` or `splunk_download.splunkforwarder` is true, that product's GA tarball is fetched by the host from the public CDN. A matching file on the controller is not required. When the flag is false, the controller uploads the archive from Software.

Missing credentials are reported as **set** or **not set**. Repeat the names from `spa validate`. Never print a value. Never suggest `echo`, `printenv`, `env | grep`, or a zsh indirect expansion. Tell the operator where to create them; they export in the shell and paste nothing into chat.

- Splunkbase, when an app will be downloaded: `SPLUNKBASE_USERNAME` and `SPLUNKBASE_PASSWORD`. Create a Splunk.com account at https://splunkbase.splunk.com/.
- AWS, when `spa --agent provider aws check-auth` fails: prefer `AWS_PROFILE`; otherwise name `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, plus `AWS_SESSION_TOKEN` for temporary credentials. Create IAM access keys at https://console.aws.amazon.com/iam/. Create the EC2 key pair at https://console.aws.amazon.com/ec2/ in the env region; keep the PEM at `ssh_private_key_file`.
- CCM, only when CCM is in play (`CCM_TOKEN` set, the env has `ccm:`, or the operator named CCM): `CCM_TOKEN`. If it is not set, mint a PAT and SSH key at https://ccm.splunkits.io/, then export `CCM_TOKEN`. SPA does not create CCM keys.

`spa validate --splunk-config aws` reads `terraform.aws` from the environment config. `aws` is the only legal value. Skills do not assemble `spa provider aws validate` with region, AMI, key, security groups, and instance type when those values are already in the config. `spa provider aws validate` remains the low-level command.
