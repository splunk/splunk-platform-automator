# Quick start

Agents: load `/spa`. This page gives the order of the steps. `/spa` owns the confirmation gates.

This page creates the smallest possible lab. You install spa, prepare the shared directories, select **one** provider, and deploy the `single_node` topology.

- For installer options and a git clone, see [install.md](install.md).
- For daily operation, see the [user guide](user-guide.md).
- For a Splunk Validated Architecture, ITSI, or ES, use `/spa-create-config`.
- To see the other topologies, run `spa init list`.

## 1. Install the framework

The controller needs Python **3.9 or later** with the `venv` module.

```sh
curl -fsSL https://github.com/splunk/splunk-platform-automator/releases/latest/download/install.sh | sh
```

If the shell cannot find `spa`, add `~/.local/bin` to your `PATH`. In an SPA checkout (with `ansible.cfg` and `bin/spa`), run `bin/spa venv create --shared --yes` instead. See [install.md](install.md).

Optional: run `spa skills install cursor`.

## 2. Prepare the shared directories

Create the shared workspace. It is **outside** `SPA_HOME`, so `install.sh --force` cannot delete it.

```bash
spa environment set --create-defaults --yes
```

```text
~/Splunk-Platform-Automator/
  Software/      # installer catalog, optional .lic files, and tarballs for upload
  Apps/          # local Splunk apps
  Baseconfigs/   # extracted PS apps
  Envs/          # parent directory for spa init NAME
```

1. Extract the Professional Services (PS) baseconfig apps into `Baseconfigs/`. You need `Configurations - Base` and `Configurations - Index Replication`. Employees can get them from [http://go/baseconfigs](http://go/baseconfigs). Other users can get them from Splunk Professional Services.
2. Record the installer version:
   - **AWS, CCM, or existing hosts:** run `spa software refresh --yes`. This command records the current GA (general availability) versions. Each host downloads its installer during deploy.
   - **VirtualBox, or hosts without internet access:** put the Linux **tgz** installers for both [Splunk Enterprise](https://www.splunk.com/en_us/download/splunk-enterprise.html) and the [Universal Forwarder](https://www.splunk.com/en_us/download/universal-forwarder.html) in `Software/`. To find a file name, run `spa software search`. To download it, run `spa software download ARCHIVE --yes`.
3. Optional: add a license with `spa licenses add FILE --yes`. A trial lab can run without a license.
4. Run `spa doctor`. Correct each Software `WARN` and each `FAIL`.

To use other directories, run `spa environment set --help`. For more information, see [Prepare Software](user-guide.md#prepare-software).

## 3. Provider checklist

Complete **one** of the following. Step 4 uses `PROVIDER` for the one you chose.

### CCM (employee-only)

Get `CCM_TOKEN` and an SSH key from [https://ccm.splunkits.io/](https://ccm.splunkits.io/). `spa doctor --provider ccm` reports the token as **set / not set**. For more information, see [CCM](ccm.md).

### AWS

- Install Terraform and make sure that it is on your `PATH`.
- Get IAM access keys or an `AWS_PROFILE` ([IAM console](https://console.aws.amazon.com/iam/)).
- Create an EC2 key pair **in the region of the environment**, and keep the private key file ([EC2 console](https://console.aws.amazon.com/ec2/)). SPA does not create keys.
- Make sure that a security group exists in that region. The default name is `Splunk_Basic`. SPA does not create security groups. For the inbound rules, see [aws.md](aws.md#example-basic-aws-security-group-splunk_basic).

After `spa init` in step 4, and before `spa validate`:

1. Run `spa provider aws check-auth`.
2. Run `spa provider aws survey --region REGION`.
3. Use `spa config set` to set the region, the AMI, `key_name`, `ssh_private_key_file`, and `security_group_names`. Do not keep the example AMI or the example key names.

### Existing hosts (`external`)

You need the OpenSSH client and one reachable Linux host for each host in the topology. After `spa init` in step 4, register each host:

```bash
spa hosts register NAME --ssh-host HOST --user USER --key PATH --yes
```

SPA does not create, stop, or terminate these machines.

### VirtualBox

Install VirtualBox, HashiCorp Vagrant, and `vagrant-vbguest`. For the installation steps, see [VirtualBox](install.md#virtualbox). Then run `spa doctor --provider virtualbox`.

## 4. Secrets, create, validate, deploy

Export the referenced passwords **before** `spa init`. Then the set / not set list of `spa init` is complete. If a variable is still missing, `spa validate` fails and names it. Never print secret values. `single_node` uses only `SPLUNK_ADMIN_PASSWORD`. A clustered topology also uses its cluster secrets. See [Secrets](secrets.md).

```bash
# export SPLUNK_ADMIN_PASSWORD (and cluster secrets if the topology references them)
spa init --example single_node --provider PROVIDER my-lab
cd ~/Splunk-Platform-Automator/Envs/my-lab
# after init: finish your provider's step 3 items (AWS config set, external hosts register)
spa validate
spa deploy --yes
```

`PROVIDER` is the one you chose in step 3. When the deploy is complete, open the `$SPA_ENV_DIR/config/index.html` file that it prints, and run `spa hosts list --status`. To remove the lab, run `spa destroy --yes`.

```mermaid
flowchart TD
  install["Install spa"] --> create["spa environment set --create-defaults --yes"]
  create --> fill["Extract PS into Baseconfigs; record installers"]
  fill --> doctor["spa doctor (once)"]
  doctor --> provider["One provider checklist + doctor --provider"]
  provider --> secrets["Export referenced passwords"]
  secrets --> init["spa init single_node"]
  init --> after["Provider after-init steps"]
  after --> validate["spa validate"]
  validate --> deploy["spa deploy --yes"]
```
