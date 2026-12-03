# Validation before deploy

Run from **repository root** after writing `config/splunk_config.yml`.

## Primary script

```bash
spa validate [--config path/to/splunk_config.yml]
```

Default path: `config/splunk_config.yml`.

### What it runs

1. **Pydantic schema** — `ansible/plugins/inventory/schema.py` `validate_config_file`
2. **Controller paths** — Software dir, PS baseconfig apps, and each `source: local` app under `apps_dir` (see [Prepare Software](../../../../docs/user-guide.md#prepare-software))
3. **Inventory plugin** — `ansible-inventory --list` with config as inventory source
4. **License / role pairing** — `splunk_license_file` requires `license_manager` role (and vice versa); ITSI requires LM
5. **Playbook syntax** — included in `spa validate` (`--syntax-check` on provision and deploy)

### Optional license content and entitlement check

Parses configured licenses from the Software directory and fails when a file is missing,
invalid XML, expired, or lacks an Enterprise / ITSI / ES capability required by
the selected apps. It warns when expiration is within 30 days or cannot be
determined:

```bash
spa validate --check-licenses --config config/splunk_config.yml
```

Or directly:

```bash
spa --env NAME --agent licenses list
```

### Optional AWS validation

When credentials are available:

```bash
spa validate --splunk-config aws --config config/splunk_config.yml
```

Parses `terraform.aws` from the YAML and checks that named security groups exist. It does not read port rules or emit `0.0.0.0/0` warnings. `spa provider aws validate` remains the command that warns on exposure.

Or directly:

```bash
spa provider aws validate --region eu-central-1 \
  --ami-id ami-xxx --key-name aws_key --security-groups Splunk_Basic \
  --instance-type t3.medium --json
```

## Schema tests (no AWS required)

```bash
./tests/run_schema_tests.sh -q
```

## Quality gate

Do not hand off to user provision until:

- [ ] `spa validate` exits 0
- [ ] `spa validate --check-licenses` exits 0 when licenses are configured
- [ ] No schema errors from inventory plugin
- [ ] Playbook syntax-check passes

## User deploy (skill does not run these)

```bash
spa deploy --yes
```

Destroy:

```bash
spa destroy --yes
```

## Common failures

| Error | Fix |
|-------|-----|
| `license_manager` without `splunk_license_file` | Warning only (trial until files are added). Follow `data.next` / AskQuestion |
| `splunk_license_file` without `license_manager` | Add `license_manager` to a host (e.g. on `cm`) or remove license file for trial labs |
| License invalid, expired, or wrong entitlement | Use `spa --env NAME --agent licenses list`; choose the proposed non-expired files that satisfy all required capabilities |
| CM without `idxcluster:` | Add `idxcluster` on CM host |
| Deployer without `shcluster:` | Add `shcluster` on deployer host |
| Multisite without `site:` | Add `site` on CM and indexers |
| Missing `ssh_username` | Set in `terraform.aws` per [aws-os-matrix.md](aws-os-matrix.md) |
| AWS validate fails / no creds | Use default `spa validate` only; see [aws-without-credentials.md](aws-without-credentials.md) |
| Policykit not installed (Ubuntu UF) | Keep `os.install_required_packages` true (default) so SPA installs PolicyKit on Splunk hosts, or set `splunk_use_policykit: false` |
