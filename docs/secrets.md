# Secrets

Keep credentials out of version control. In `splunk_config.yml`, use `lookup('env', 'NAME')` or a quoted Ansible Vault value. Agents and logs report each variable as **set / not set**. They never print the value.

## Environment lookups

```yaml
splunk_passwords:
  splunk_admin_password: "{{ lookup('env', 'SPLUNK_ADMIN_PASSWORD') }}"
```

Export the variable in the shell, or set it in the secret store of your CI system. `spa validate` resolves the value. It does not write the value back to the configuration.

`CCM_TOKEN` is a process environment variable only. Do not add it as a YAML key. See [CCM](ccm.md).

## Where to create missing credentials

Do not paste secret values into chat. Export them in the shell, then run `spa doctor` or `spa validate` again.

| Need | Create in | Then |
| --- | --- | --- |
| `CCM_TOKEN` and the CCM SSH key | [CCM UI](https://ccm.splunkits.io/) | Export `CCM_TOKEN`. Set `ccm.key_name`. Keep the private key file at `ccm.ssh_private_key_file`. |
| AWS access keys or a named profile | [IAM console](https://console.aws.amazon.com/iam/) | Use `AWS_PROFILE` if you can. If not, export `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (and `AWS_SESSION_TOKEN` when necessary). |
| AWS EC2 key pair | [EC2 console](https://console.aws.amazon.com/ec2/) in the region of the environment | Download the private key file once. Set `terraform.aws.key_name` and `ssh_private_key_file`. |
| Splunkbase downloads | [Splunkbase](https://splunkbase.splunk.com/) | Export `SPLUNKBASE_USERNAME` and `SPLUNKBASE_PASSWORD`. |
| HTTP Event Collector tokens | Splunk or your secret store | Use `lookup('env', 'SPLUNK_HEC_…')`. Or do not set `token`, and `spa config add` writes a UUID. |

## Cup tokens

When `cup.connect` is true, SPA creates a Splunk token for `cup.user` (default `admin`) and gives it to `cup auth login`. SPA never prints the token. Cup keeps the token in your cup profile store. The token gives cup the same permissions as the roles of `cup.user`. Do not put the token in `splunk_config.yml`.

## Ansible Vault

1. Encrypt the value with `ansible-vault encrypt_string`.
2. Put the full multiline value in quotes. SPA first reads the file as standard YAML, and standard YAML does not know the `!vault` tag.

```yaml
splunk_passwords:
  splunk_admin_password: '!vault |
    $ANSIBLE_VAULT;1.1;AES256
    ENCRYPTED_DATA_FROM_ANSIBLE_VAULT'
```

The value above is a placeholder, not a credential.

SPA reads the vault password from these sources, in this order:

1. `ANSIBLE_VAULT_PASSWORD_FILE`
2. `ANSIBLE_VAULT_PASSWORD`
3. `vault_password_file` in `ansible.cfg`

Do not commit the password file. Do not put secrets on the `spa` command line.

## Troubleshoot

- A parse error near `!vault`: put quotes around the full multiline value.
- A decryption failure: make sure that the password source has the password that encrypted the value.
- A validation failure after decryption: the secret resolved, but the value is not valid for the schema.
