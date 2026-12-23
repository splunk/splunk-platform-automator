# SPA architecture and contributor standards

This page is for contributors changing the Splunk Platform Automator framework. Operators start at the [quick start](quick-start.md), then the [user guide](user-guide.md). Command and setting reference material is generated in [commands.md](commands.md) and [config.md](config.md); do not duplicate or hand-edit it.

Operator and contributor markdown follows [Documentation](contributing.md#documentation): a short map of what exists, links to `spa COMMAND --help` / `spa config explain`, and only the rules help does not cover. Do not paste flag catalogs.

The user guide explains how to use spa after it is installed. Install, uninstall, shell completion setup, controller Python, VirtualBox, and WSL belong in [install.md](install.md); do not copy those commands.

Related guides cover [installation](install.md), [migration](migrate.md), [apps](apps.md), [AWS](aws.md), [CCM](ccm.md), [secrets](secrets.md), the normative [config-editing.md](config-editing.md) contract, and detailed [contributing procedures](contributing.md). Future product work belongs in the [ROADMAP](../ROADMAP.md).

## Current execution architecture

`spa` is the only operator entry point. The binary resolves the framework and environment, the CLI parses one action, and the local session owns command behavior and confirmation. Providers and Ansible perform infrastructure or host work. The CLI renders the resulting `CommandResult` for a human or as the agent JSON envelope.

```mermaid
flowchart LR
    spaBinary["bin/spa"] --> cli["lib/spa/cli.py"]
    cli --> localSession["LocalSpaSession"]
    localSession --> provider["Provider"]
    localSession --> playbook["Playbook runner"]
    provider --> commandResult["CommandResult"]
    playbook --> commandResult
    localSession --> commandResult
    commandResult --> humanRenderer["Human renderer"]
    commandResult --> agentRenderer["Agent JSON renderer"]
```

The main modules have these responsibilities:

- [`bin/spa`](../bin/spa) selects a usable SPA virtual environment and enters the Python CLI.
- [`lib/spa/cli.py`](../lib/spa/cli.py) owns argument parsing, command routing, and human/agent presentation.
- [`lib/spa/api.py`](../lib/spa/api.py) defines the `SpaSession` port, `CommandResult`, `LocalSpaSession`, and `open_session()`.
- [`lib/spa/agent.py`](../lib/spa/agent.py) owns `COMMAND_SCHEMA`, agent detection, and JSON envelope emission.
- [`lib/spa/catalog.py`](../lib/spa/catalog.py) renders the configuration schema and feature catalog.
- [`lib/spa/providers/`](../lib/spa/providers) dispatches provider-specific infrastructure operations.
- [`lib/spa/playbooks.py`](../lib/spa/playbooks.py) catalogs, resolves, and runs Ansible playbooks.
- [`lib/spa/runlog.py`](../lib/spa/runlog.py) normalizes progress events and persists run logs.

Skills and agents call `bin/spa`; they do not import `spa.api`. This keeps them on the same parsing, validation, confirmation, redaction, and envelope path as a human operator.

## Command lifecycle

The CLI parses an action and calls the corresponding `SpaSession` method. The session returns a JSON-serializable `CommandResult`; it does not print the final response. The CLI then renders human text or one agent JSON object.

Confirmation belongs at the session boundary in [`lib/spa/confirm.py`](../lib/spa/confirm.py), not in a renderer. A mutating agent call supplies `--yes`; an agent or GUI never answers an interactive `Proceed?` prompt. This rule applies equally to direct CLI use and any future transport.

Public command behavior follows these status contracts:

- Exit `0`: success or explicit help.
- Exit `2`: command usage error.
- Exit `1`: runtime, provider, validation, or execution failure.
- Agent failure: one `{"ok":false,"schema_version":1,"error":"..."}` object with no `data`, except an unresolved `spa config` / `spa apps` write, which includes `data` (`ready: false`, requirements) so the agent can retry.
- Catalog commands expose an explicit `list` action.
- A new spa command is not done until shell completion can offer it. Register the command in `COMMAND_SCHEMA` so completion offers the command, its subcommands, and its flags without a second list. An argument whose values are a known set or a local list must carry those values on the schema positional or flag. Do not add a command whose arguments can only be discovered by reading help.

See [Adding a spa command](contributing.md#adding-a-spa-command) for the parser, schema, documentation, and test procedure.

## Controller architecture

The current CLI calls `LocalSpaSession` in-process. `SpaSession` is the backend port, while `CommandResult` and progress callbacks form the transport-safe result contract. [`tests/test_spa_api.py`](../tests/test_spa_api.py) keeps the protocol and local implementation signatures aligned.

Remote transport is intentionally not implemented. `open_session(url=...)` and `SPA_CONTROLLER` are reserved for a possible later controller and currently fail with `RemoteSessionNotImplemented`.

The future state below is conceptual. It records the existing seam without choosing a web framework, wire protocol, persistence layer, deployment topology, or daemon command.

```mermaid
flowchart LR
    sessionContract["SpaSession and CommandResult contract"]

    subgraph currentState [Current state]
        localCli["spa CLI"] --> localSession["LocalSpaSession in process"]
        localSession --> localEngine["Providers and Ansible"]
    end

    subgraph futureState [Conceptual future state]
        remoteCli["Remote-capable spa CLI"] --> secureApi["Authenticated and versioned TLS API"]
        webUi["Web interface"] --> secureApi
        automation["Automation client"] --> secureApi
        secureApi --> controller["Controller service"]
        controller --> remoteSession["SpaSession transport adapter"]
        remoteSession --> executionEngine["Existing execution engine"]
        executionEngine --> progress["CommandResult and bounded progress events"]
        progress --> secureApi
    end

    sessionContract -.-> localSession
    sessionContract -.-> remoteSession
```

Before remote access is enabled, the transport must provide authentication, authorization, TLS, secret redaction, audit events, bounded progress streams, cancellation, and version negotiation. Authorization and confirmation remain server-side session decisions. Client rendering must not become a second implementation of command behavior.

## Configuration and Ansible data flow

The environment configuration is the source for validation and inventory. Ansible consumes generated groups plus framework variables, then emits structured callback events that SPA stores and renders.

```mermaid
flowchart LR
    config["splunk_config.yml"] --> schema["Pydantic schema"]
    schema --> inventory["Inventory plugin"]
    inventory --> groups["Hosts and role or cluster groups"]
    frameworkVars["Framework group_vars"] --> playbooks["Playbooks"]
    groups --> playbooks
    playbooks --> roles["Roles and task files"]
    roles --> callback["spa_jsonl callback"]
    callback --> runlog["Run log and progress renderer"]
```

`$SPA_ENV_DIR/config/splunk_config.yml` is validated by Pydantic models in [`ansible/plugins/inventory/schema.py`](../ansible/plugins/inventory/schema.py). The [inventory plugin](../ansible/plugins/inventory/splunk-platform-automator.py) turns it into hosts and stable `role_*`, indexer-cluster, and search-head-cluster groups.

Framework defaults live under [`defaults/`](../defaults). Framework Ansible variables live under [`ansible/group_vars/`](../ansible/group_vars). Generated inventory and environment state belong under `SPA_ENV_DIR`, not in the framework tree. The schema commonly allows extra keys, so repository-wide rejection of unknown configuration keys is not a current invariant.

Config mutations use one transaction path: parse an explicit operation, lock
and read the current document, build and validate one in-memory candidate,
produce a redacted preview, then either stop for dry-run or atomically replace
the file. The detailed command, merge, dependency, serialization, app, and
security requirements are the normative
[config-editing.md](config-editing.md) contract. A change to that process must
update its contract ID and mapped test in the same test-driven cycle.

## Ansible execution architecture

`spa deploy` resolves [`ansible/deploy_site.yml`](../ansible/deploy_site.yml). Its import order is the deployment pipeline: preflight, common setup, control link, software installation, Splunk roles, configuration, other roles, and app deployment. Preserve that order when adding a stage whose preconditions depend on an earlier stage.

AWS provision and destroy use controller-side `aws_provision.yml` and `aws_destroy.yml` playbooks. VirtualBox infrastructure lifecycle is provider-owned; deployment still enters the common Ansible pipeline.

`resolve()` and `resolve_named()` enforce that a playbook stays under the framework Ansible tree or the selected environment. Absolute paths are accepted only inside those approved roots; outside-root and escaping paths are rejected. `run_playbook()` receives the resolved path, finds `ansible-playbook` in the SPA virtual environment, runs from `SPA_HOME`, and enables the `spa_jsonl` aggregate callback. Do not add a raw Ansible operator path alongside `spa`.

The Ansible tree is divided by responsibility:

- Root [`ansible/*.yml`](../ansible) files orchestrate deployment and operations.
- [`ansible/verification/`](../ansible/verification) contains verification entry points.
- [`ansible/roles/`](../ansible/roles) contains reusable topology, software, baseconfig, and app behavior.
- [`ansible/apps_playbooks/`](../ansible/apps_playbooks) contains curated app task files.
- [`ansible/plugins/inventory/`](../ansible/plugins/inventory) validates config and constructs inventory.
- [`ansible/plugins/vars/`](../ansible/plugins/vars), [`lookup/`](../ansible/plugins/lookup), and [`callback/`](../ansible/plugins/callback) own framework vars, vault lookup, and structured events.

Root playbooks should remain orchestration. Put reusable host behavior in a focused role and target the generated role or cluster groups instead of creating a second topology model.

## Playbook and role contracts

Every cataloged first-party framework or verification playbook has a leading `# spa-run:` block. The parser requires:

- `schema: 1`
- A non-empty `summary` and `description`
- A `category` of `deployment`, `operations`, `upgrade`, `verification`, or `infrastructure`
- A `risk` of `read-only`, `mutating`, or `destructive`

`requires_provisioned` is optional in the parser but tests require it for most first-party playbooks. `resolve_guest_urls` is an optional boolean and is set only on playbooks that install or upgrade Splunk software on guests. A root framework playbook uses its filename stem as the public `spa run` name; a verification playbook uses `verification/<stem>`. Resolution accepts absolute paths only within an approved root and rejects outside-root or escaping paths.

Environment playbooks are different: metadata is optional, and missing metadata conservatively requires confirmation. Use `spa run NAME --help` and [the migration guide](migrate.md) for the operator-facing metadata behavior.

Curated app task files use `# spa-app:` metadata parsed by [`lib/spa/app_playbooks.py`](../lib/spa/app_playbooks.py). Schema 1 requires a name, supported app kind, hook, and summary. A secret extra variable names its environment lookup; metadata never carries the secret value.

Play and task names are also operational data. [`lib/spa/runlog.py`](../lib/spa/runlog.py) maps known playbooks, roles, and play titles into compact progress phases. Adding or renaming a first-party play or role requires reviewing that mapping and [`tests/test_spa_runlog.py`](../tests/test_spa_runlog.py).

## Variables, templates, and execution data

The `spa_group_vars` plugin loads `$SPA_HOME/ansible/group_vars` with trusted templating. The inventory plugin publishes authoritative `spa_*` paths. Keep the inventory path contract and direct-playbook fallback aligned when adding a framework path variable.

Secrets stay as references such as `lookup('env', ...)`; never put literal credentials, tokens, private keys, or certificates in defaults, examples, metadata, task names, help, or errors.

The [`spa_jsonl` callback](../ansible/plugins/callback/spa_jsonl.py) emits structured play, task, role, and host events. `runlog.py` persists and renders them. Native Ansible text stays outside the agent JSON envelope. The stable fields and rendering behavior are documented under [env-dir run logs](contributing.md#env-dir-run-logs).

## Extension points

For a new command, follow [Adding a spa command](contributing.md#adding-a-spa-command). Keep parsing in the CLI, behavior in the session/backend, presentation in the renderer, and register the action in `COMMAND_SCHEMA`. A new spa command is not done until shell completion can offer it. Set `choices` for a closed set, `takes_value` when the next token belongs to the flag, and `completes_from` when the values come from a local list command. Do not add a command whose arguments can only be discovered by reading help.

For a new configuration key, follow [Adding a configuration feature](contributing.md#adding-a-configuration-feature). The Pydantic schema is authoritative; update defaults, inventory, templates, catalog guidance, and generated docs only where the procedure requires them.

For a new provider, register its module in `PROVIDER_MODULES` in [`lib/spa/providers/__init__.py`](../lib/spa/providers/__init__.py) and provide the `Provider(paths, config)` behavior consumed by lifecycle commands. Set `Provider.order` (lower first; CCM 10, AWS 20, external 30, VirtualBox 40) and `Provider.remote`, and keep `PROVIDER_ORDER` in lockstep. `provider_ids()` sorts that map by order, then name, and must not import provider modules (those need PyYAML; `spa doctor` / `spa venv` run before a venv exists). Help, schema, completion, and skills consume that list instead of hardcoding names. Do not hide a provider when its credential is unset; `spa validate` reports the missing token or keys. Provider-specific execution stays behind this dispatch boundary; it does not create another operator CLI.

For a new playbook or role, preserve the Ansible responsibilities above, add valid metadata to a cataloged playbook, use generated inventory groups, review progress mapping, and add the focused tests described below. For a curated app task file, follow the `# spa-app:` parser contract.

## CLI UX and output conventions

One command language for humans and agents. The CLI parses and renders. `SpaSession` returns a JSON-serializable `CommandResult`. A future GUI uses that session and does not parse human text. `schema_version` stays `1` until a stable `data` field is renamed or removed. Additive `data` fields do not bump it.

### Command language

- `list` is a catalog and the last word of the command (`spa hosts list`, `spa licenses list`, `spa apps content-packs list`, `spa provider aws regions list`). `get` is the current value. `explain` is one definition. `search` is ranked discovery. Mutations stay explicit: `set`, `add`, `remove`, `merge`, `deploy`, `destroy`, and the other existing verbs. Do not use two verbs for the same operation.
- A noun with several actions owns subcommands (`spa config`, `spa apps`). A single operation stays top-level (`spa validate`, `spa deploy`).
- A bare parent that needs an action prints the legal forms and exits 2. It does not dump a catalog.
- `spa --help` lists canonical names. Human `--help` for one command uses `usage: spa validate` and a separate `Aliases:` line for a short form such as `val`. Parent help, invalid-choice text, `COMMAND_SCHEMA`, generated docs, and agent output omit those short forms. `spa init` stays a documented top-level alias of `spa environment init`. `env` appears only on `spa environment --help` as `Aliases: env`. Schema examples use `spa environment`. `spa shell` stays the SSH command; `sh` appears only on its `Aliases:` line. Retired `feat` is an error, not an alias.

### Human output

Successful data goes to stdout. Diagnostics, warnings, progress, and errors go to stderr. Usage errors exit 2. Runtime failures exit 1. Help exits 0. Name the legal command and a next action.

When `CommandResult.data` includes `notes`, print each as a `Note:` line on stderr. When `CommandResult.data` includes `next`, print it for humans the same way agents receive it in the envelope: a `Next:` line on stderr, then each item's `ask` and `command`. Human `command` lines omit `--agent`. Do not attach `next` that the human renderer omits. Agent mode still prints only the JSON envelope.

A usage error must name the legal values when the set is small (`aws` or `virtualbox`), or say what the operand is, name the command that lists the values, and give one example. `spa config topology` with no operand lists each `topology.*` id and the template it loads. An unknown topology points at `spa init list` (the same catalog as `spa environment init list`) and shows an example such as `spa config topology topology.c1`. An unknown topology or provider points at that list and does not stop at a filesystem path. Do not paste an open-ended catalog into the error. Human stderr and the agent `error` string carry the same sentences.

When stdin is not a terminal and the process is not in agent mode, do not prompt. Exit 2 with an error that names `-y/--yes` and does not say "agent mode". A human TTY still gets `Proceed?`. An agent missing `--yes`, and a declined TTY prompt, stay exit 1.

### Agent output

`--agent` is the documented selector. `--json` stays a working synonym of the same envelope. Usage and runtime failure is `{"ok":false,"schema_version":1,"error":"..."}` with no `data`. An unresolved config or apps mutation is also `ok: false` and includes `data` with `ready: false` and the requirements. Omit absent `data` and `error`. When agent mode is on, including auto-detect without `--agent`, `--help` returns that envelope: `spa --help` is an index of names and summaries, and `spa COMMAND --help` is that one `COMMAND_SCHEMA` entry. `--no-agent --help` stays human text. `spa agent schema` remains the full catalog.

Agent mode prints one JSON object on stdout and does not print a human sentence on stdout or stderr. That includes progress and cache notices. A human sees those sentences; `--agent` and `--json` do not. Successful envelopes from commands that resolve an environment carry `resolved_env_name`, `env_dir`, and `config_file` after `schema_version`. Long-running commands may write progress to stderr only as one JSON object per line. `spa shell`, and an SSH or SCP session started by `spa hosts ssh` or `spa hosts copy`, stay native text. A provision failure from those hosts commands is still the JSON envelope.

### Command classes

Human rendering and agent JSON consume the same session data. Each command belongs to one class:

- Catalog or search: stable order, one row per item, and truncation metadata when the list is bounded.
- Selected definition: `spa config explain`.
- Current value: `spa config get`.
- Mutation: plan or result, and the revision when the command already has one. Agent mode does not prompt.
- Validation: `spa validate`.
- Long-running: compact progress plus a log path. Do not apply catalog formatting to that stream. The run-log contract under [env-dir run logs](contributing.md#env-dir-run-logs) stays the source for the stream.

### Intentional exceptions

- `spa config schema --markdown` and `spa agent schema --markdown` are human docs dumps and keep `--no-agent`.
- `spa config explain` keeps the shape from its accepted config-editing plan.
- VirtualBox `suspend` and `resume` do not call `input()` today. This contract does not add that prompt.
- Shell completion is a human command, `spa completion bash` or `spa completion zsh`. Its `--help` is the install page. The function calls `spa --no-agent` for the word under the cursor. Agent mode exits 2 and names `spa agent schema`. Completion reads `COMMAND_SCHEMA` and offers canonical names only. Tab also completes local files and directories when spa has no other match.

## Enforced contracts and current conventions

Tests currently enforce:

- `SpaSession` and `LocalSpaSession` API shape plus the `CommandResult` envelope
- Agent mode prints one JSON object and no human sentence, including `spa apps content-packs list`
- Pydantic configuration behavior and validation of shipped examples
- First-party playbook metadata, safe path resolution, provisioning gates, and confirmation
- Generated `commands.md` and `config.md`, canonical documentation names, and relative links
- Framework packaging and installed CLI behavior
- Structured callback and run-log behavior

The following are useful conventions, not automated repository-wide gates:

- Module import direction beyond the `SpaSession` boundary
- Uniform Ansible role layout, fully qualified collection names, tags, handlers, and task filenames
- Whole-deployment second-pass idempotency
- Repository-wide secret or certificate scanning
- Fully locked dependencies and a broad Python/Ansible compatibility matrix

Do not present a convention as an enforced standard. Promote one to policy only with a focused test or lint gate and a documented migration for existing code.

## Test layers

Use the narrowest gate that proves the changed contract. Markers are in [`tests/pytest.ini`](../tests/pytest.ini):

- `cli`: parser, help, routing, schema, session, and provider contracts. `./tests/run_cli_tests.sh` (`pytest -m "local and cli"`). Contributor inner loop; local runners default to `-n auto`; pass `-n 1` for serial. CI splits that suite with exclusive `cli_runtime`, `cli_config`, and `cli_hosts` markers: `CLI help` is `local and cli and not cli_runtime and not cli_config`; `CLI config` is `local and cli and cli_config and not cli_runtime`; `CLI runtime` is `local and cli and cli_runtime and not cli_hosts`; `CLI hosts` is `local and cli and cli_runtime and cli_hosts`. Local `./tests/run_cli_tests.sh` still runs all four chunks; CI sets `SPA_CLI_MARKEXPR` to select one. `run_spa` / `spa_env` pin `SPA_VENV_DIR` to `tests/.venv` unless a test overrides it; `spa init` reuses that venv instead of cloning `SPA_HOME/.venv`.
- `ansible`: Ansible-job tests run playbooks through `spa run`, plus the JSONL callback exception that uses a direct `ansible-playbook` of a fixture. `./tests/run_ansible_tests.sh` (`pytest -m "local and ansible"`). CI splits that suite with `app_scope`, `app_scope_b`, and `env_scaffold`: `Ansible app-scope` is `local and ansible and app_scope and not app_scope_b`; `Ansible app-scope B` is `local and ansible and app_scope_b`; `Ansible env-scaffold` is `local and ansible and env_scaffold`; `Ansible remaining` is `local and ansible and not app_scope and not app_scope_b and not env_scaffold`. The same four chunks run on Python 3.15 (`Ansible app-scope (3.15)` and so on) with a 3.13 fallback when `actions/setup-python` cannot install 3.15. Local `./tests/run_ansible_tests.sh` still runs the full track; CI sets `SPA_ANSIBLE_MARKEXPR` to select one.
- `unit`: every other local test. `./tests/run_unit_tests.sh` (`pytest -m "local and not cli and not ansible"`). Schema, docs, runlog, venv, paths, licenses, secrets, pack/install.

PR CI always runs pytest jobs after `Syntax` (`CLI help`, `CLI config`, `CLI runtime`, `CLI hosts`, `Unit tests`, and the Ansible chunks on 3.11 and 3.15 in `.github/workflows/ci.yml`). A `Semgrep` job runs in parallel with `Syntax` (no `needs:`). There is no path filter that skips a group. Each pytest job passes `-n auto --durations=25` (xdist). Tag release stays one `./tests/run_local_tests.sh -n auto --durations=25` invocation. Push CI on `master` is background insurance, not a promotion wait.

`./tests/run_local_tests.sh` runs the complete local suite without AWS or a live Splunk deployment. It is optional locally on every slice; PR CI is the full-suite merge gate. Local runners already default to `-n auto`; pass `--durations=25` for CI-shaped durations, or `-n 1` for serial. Contributor agents unsandbox `pytest` and `./tests/run_*.sh` (Shell `required_permissions: ["all"]` on the first attempt).

- [`tests/test_spa_playbooks.py`](../tests/test_spa_playbooks.py) covers playbook metadata and resolution.
- [`tests/test_spa_runlog.py`](../tests/test_spa_runlog.py) and [`tests/test_spa_jsonl_callback.py`](../tests/test_spa_jsonl_callback.py) cover progress and execution events.
- Schema and example tests cover inventory changes; app-scope scenarios cover app routing changes.
- `@pytest.mark.aws` is only for changes that require provisioned infrastructure or a live deployment. Live AWS and live CCM stay out of PR CI. Never put `CCM_TOKEN` or AWS keys in the workflow. PR CI covers mocked CCM (`tests/test_spa_ccm.py`) as a `cli` contract.

A parser or documentation change does not need an AWS run.

## Test-driven development

Every feature, bug fix, refactor, and behavior change uses red-green-refactor.
Do not write production code until a focused test for that behavior has run and
failed because the behavior is missing. A test that passes on its first run
does not prove the new behavior. Delete production code written before its
failing test and implement it again from the test.

The red-first rule does not mean the red test ships. For an Ansible role,
playbook, or template change, the red can be a branch-only YAML test, a failing
app-scope scenario, or a failing `verification/verify_*` / `wait_for_*` check
on a live topology. Only the last two are standing. A YAML AST or substring test
written to drive a role edit is TDD-only and is deleted before the slice commit.
Do not wait for the user to confirm that deletion.

A bug found on a live deploy is fixed against the live signal: make the
`verification/*` check (or a topology in the live suite) fail for it, fix, and
rerun. Add a standing unit test only when the bug is in public `spa` behavior,
a security standard, or a Python helper edge case that live cannot cheaply
repeat. Never add a standing test that pins the corrected Ansible line.

Use one observable behavior per cycle:

1. Write a clearly named test against public behavior where practical.
2. Run that test alone and verify the expected failure. Fix collection errors,
   typos, or unrelated failures until the test is genuinely red.
3. Write the smallest production change that makes it pass.
4. Run the focused test and existing tests for every touched module.
5. Refactor only while those tests remain green; refactoring adds no behavior.

Close a feature slice on the required local gates: the new test (observed red
then green), existing tests for every touched module, and
`./tests/run_cli_tests.sh` when parser, help, routing, schema, session, or
provider contracts changed. PR CI runs the full suite.
`./tests/run_local_tests.sh` is optional locally before opening a PR. Report a
pre-existing failure by name instead of omitting it. Generated documentation is
regenerated only after its drift test has gone red. Documentation and skill
**prose is not tested by phrase**. Docs and skill changes are covered only by
the standing docs checks (generated-catalog drift, links, the secret scan,
and the command lint against `spa --agent schema`). A docs-only or skill-only
change adds no new test unless it introduces a new **standard** that one of
those checks can enforce generically.
Ask before making an exception; a throwaway prototype is deleted
and is never adapted into production.

Prefer extending an existing table, parametrize, or contract test (for example
a row in [`tests/test_spa_cli_contract.py`](../tests/test_spa_cli_contract.py))
when adding a new behavior. A new test function is for a new contract, not a
new wording of one.

Tests specify current public contracts. Do not leave a test whose
only plausible failure is reversing a completed change (`test_retired_*`,
`*_is_gone`, Unreleased/ROADMAP checkbox locks). Standing merge-gate tests
cover **functionality** (public `spa` behavior) and durable **standards**.
TDD-only tests do not ship: after the behavior exists, delete branch-only
scaffolding before the slice commit. That deletion is required parent-review
work, not a left-out item.

**Keep** (standing merge-gate) when a failure would be a regression an operator,
agent, or security review would notice:

- Public `spa` behavior: help/schema equality, envelope shape,
  init/env/doctor/apps/hosts/providers, validation of shipped examples
- Playbook catalog metadata (`# spa-run:` header, risk/read-only) and public
  `spa run` names; app-scope **scenario fixtures** under `tests/configs/app_scope/`;
  env-scaffold "clone not written"; JSONL callback
- Security standards inside playbooks: `no_log` on credentialed tasks, no
  `-auth` on command lines, no secret-bearing response bodies registered or printed
- Python helpers shipped with roles (`ansible/**/files/*.py`, filters, inventory)
  tested by calling them
- Durable **standards**: no secrets in help/examples, exclusive CI partition (a
  node is not in two jobs), Python 3.11 syntax, generated `commands.md` /
  `config.md` drift, help/schema loops must not spawn `bin/spa`

**Do not keep** after the slice (branch-only TDD, delete before the slice commit):

- Only plausible failure is reversing a completed change (`test_retired_*`,
  `*_is_gone`, Unreleased/ROADMAP checkbox locks)
- Unreleased/ROADMAP checkbox locks, issue numbers in markdown, skill-phrase
  checklists
- Exact CI job argv transcripts, per-module `cli_runtime` / `cli_config` / `cli_hosts` filename inventories,
  AST locks that a helper is in-process (except the help/schema no-spawn
  **standard**)
- A second copy of help/schema already covered by
  [`tests/test_spa_cli_contract.py`](../tests/test_spa_cli_contract.py)
- Parametrize matrices that repeat one assertion
- Ansible YAML AST / substring tests: task names, `when` text, task order,
  `include_tasks` targets, `key | default('…')`, `become`/`become_user`, dest
  paths, tar flags. Live verification or an app-scope scenario is the standing
  proof.
- A test for a live-discovered implementation detail that `verification/verify_*`
  or `wait_for_*` already checks on a live topology
- Tests that read another test file's source to assert a function, marker, or
  call exists (asserting pytest **collection output** is allowed)
- README / docs / skill phrase locks, including "README documents X", and wording
  locks on schema field descriptions or catalog text
- Assertions about the test's own setup (a test-module constant's members, a
  fixture's shape) rather than the code under test
- The same assertion repeated inside one test or across tests in one module
- Catalog-by-name tests for one playbook when the generic catalog test and a
  live hook already cover it

Retire/rename scaffolding is branch-only until the slice commit; it is not a standing merge-gate test.

A commit that fixes one line adds no standing test unless that line is public
`spa` behavior, a standard, or a Python helper. If a branch grows more than a
handful of test functions per production file, stop and reclassify before
continuing.

**Merge** near-duplicate functions that assert the same contract with different
wording.

## Feature completion review

A feature is not complete and does not enter the commit, pull-request, or merge
steps until it passes an independent whole-change review:

1. Build a checklist from the issue, accepted plan, and any normative contract.
   Every acceptance criterion is proven red-then-green during the slice. Only
   standing tests remain in the merge.
2. Compare the checklist with the entire branch diff, public command and schema
   surfaces, documentation, and tests. Classify every new test function, and
   every assertion added to an existing test, as standing (public behavior,
   standard, or Python helper) or TDD-only. Default to TDD-only for any test that reads
   `ansible/**` YAML or template text, reads docs or another test file, or was
   added in a live follow-on fix; keep it only with a named public behavior or
   standard. Delete TDD-only tests in the working tree during this step, before
   any commit. Do not list that deletion as left-out and do not wait for the
   user to confirm it. A green suite alone is not proof that every requirement
   exists.
3. Have an independent reviewer inspect the complete diff for missing behavior,
   untested public behavior or standards, contradictory documentation, and
   exposed passwords, tokens, private keys, or certificates.
4. Fix every confirmed finding with a new red-green-refactor cycle and rerun
   the required local gates (the narrowest gate, not a second full local suite).
5. Report the review to the user before any commit. For each finding, say what
   was found, what was fixed, and what was left out. The report names the net
   change in test functions (added, deleted, merged)
   and lists **every** kept new test as `file::function — behavior or standard`.
   A test that cannot be given that line is already deleted (TDD-only). Left-out
   items are only **defer** and **needs-user**. Discuss that report with the
   user. Do not commit until the user confirms those remaining left-out items.
6. After the user confirms the remaining left-out items, name one next step: ask
   whether to commit. Do not open a pull request, merge, close the issue, or
   delete branches unless asked. A request to fix a left-out item returns to
   step 4.

Saying the feature is complete does not replace that report. If the user
already said the feature is complete, concluded, or ready to ship, still stop
and discuss the review and what was left out.
A completion request that arrived before the report is not that confirmation.

## Feature development lifecycle

The base branch is `master` unless the plan records another integration branch. Feature branches PR into that base.

Before implementation:

1. Identify the GitHub issue and intended base branch. Fetch and update that base before branching.
2. Create a dedicated feature branch from the updated base.
3. Record the base branch in the plan or working context. If it cannot be determined unambiguously, ask before opening a pull request.
4. Do not commit until the user explicitly authorizes commits.

Develop and verify on the feature branch using
[test-driven development](#test-driven-development). Keep the issue,
`[Unreleased]` changelog entry, and ROADMAP status aligned with the implemented
scope. A plan's acceptance criteria name the standing tests (public behavior or
standard) and the live/verification check that proves Ansible behavior.
Everything else written during the slice is TDD-only. Do not write "each
criterion gets a test" into a plan, and do not plan a unit test for an Ansible
task order or a live follow-on fix.

At each gate the agent **stops**, names **one** next step, and waits. Completing todos is not authorization to implement, commit, or merge. Cursor injecting "Implement the plan" or "Don't stop until all to-dos" in the same thread is not ship authorization. After the last todo, stop at the review gate.

| Gate | Agent does | Next step it must say |
| --- | --- | --- |
| Plan ready | Do not edit production code | Accept the plan, then start a **new** Agent chat to implement. Do not implement here. |
| Cursor injects "Implement the plan" in the same chat | Implement the slice only | After the required local gates: write the [feature completion review](#feature-completion-review) report. Do not commit. |
| Tests green | Parent review deletes TDD-only tests, then reports (what found / fixed / left out) | Confirm remaining left-out items (**defer** / **needs-user**), then say whether to **commit**. |
| Commit authorized | Commit only what was authorized | Open a PR against the recorded base? |
| PR open | Report the URL | Merge when CI is green? Do not merge, close the issue, or delete branches unless asked. |
| Merge succeeded | Confirm the linked issue's scope is in the merge commit, then close it with a short note naming the PR and commit. | Delete the feature branch? Do not delete branches unless asked. |

GitHub auto-closes a linked issue when the PR lands on `master` and the body has `Closes #N`. After merge succeeds, close it with a short note naming the PR and merge commit if it is still open.

Complete the [feature completion review](#feature-completion-review), including
the user's confirmation of remaining left-out items (**defer** / **needs-user**),
before asking whether to commit. TDD-only tests are already gone.

When the user says the feature is complete, concluded, or ready to ship, that does not skip the review report. If that report has not been discussed, or the user has not confirmed what was left out, stop and have that discussion first.
A completion request that arrived before the report is not that confirmation.

If a required check fails, keep the feature branch and pull request, fix the failure, and rerun the gate. Do not close the issue or delete the branch while integration is incomplete.

### Orchestrated plans

This subsection is the source of truth for running a sliced plan with a parent
orchestrator and per-slice implementers.

It applies only when the user explicitly asks to run a sliced plan in
orchestrated mode, and the plan records what the user pre-authorized (automatic
continuation to the next slice, and one local commit per slice). Without that
record, manual mode applies: one plan todo per implement chat.

**Roles.** The parent orchestrates and reviews; it writes no production code or
tests itself except trivial fixes the [left-out decision guide](#left-out-decision-guide)
allows. One fresh implementer subagent runs per slice, one at a time, without
commits and without nested subagents. Each implementer returns a fixed report:
files changed; tests added, deleted, or merged, with every test or assertion
beyond the plan's named standing tests listed with its public behavior or
standard (an extra without one is deleted); each gate with pass/fail;
required `--durations` numbers; found / fixed / left out with labels; any plan
stop condition.

The parent's review of that report and the slice diff is
[feature completion review](#feature-completion-review) step 3. Before the
per-slice commit, the parent deletes every TDD-only test; that is not a
left-out item. The **fix-now** / **defer** / **needs-user** loop allows at most
two fix rounds per slice.

Push, PR, merge, ruleset changes, issue closing, and branch deletion always
stop and ask.

After compaction, resume from branch commits and plan todo statuses rather than
continuing a compacted orchestrator thread.

### Left-out decision guide

Deleting TDD-only tests is required review work before the slice commit. It is
not left-out and does not wait for user confirmation.

Default to fixing small things now. A left-out item is **fix-now** when all of
the following hold:

- it is inside the current slice's chapter (or a carry-forward item assigned to
  it);
- it adds no new public behavior: no CLI flag, schema key, output shape, CI job,
  or required check;
- it needs no choice between reasonable options the plan does not settle;
- it fits in one red-green cycle and roughly ≤30 changed lines, mostly in files
  the slice already touched;
- it does not delete a standing test or an item the plan marks UNCERTAIN.

Typical fix-now: a touched-module test that went red, a forgotten item from the
slice's list, a doc sentence the slice should have changed, a broken link, a
stale reference to a deleted test, a missed `--durations` run, a contradiction
between two docs the slice edited.

**Defer** to a later slice when the item is clearly in that slice's chapter. Do
not pull later-slice work forward.

**Needs user** (stop and ask) when any of the following hold:

- it changes public behavior or a standing contract, or deletes a standing or
  UNCERTAIN test;
- it needs push, PR, merge, a ruleset or repository-settings change, live
  AWS/CCM, or real CI timings;
- the plan is wrong or contradicts the repo in a way that changes scope;
- a security finding (exposed secret, unsafe pattern) appears;
- a plan stop condition fires;
- a gate stays red after two fix rounds, or the failure is pre-existing on the
  base (report it by name).

Anything that fails none of the fix-now conditions and is not in a later slice
is **needs-user**, never silently dropped.

In manual mode the completion report uses the same three labels for left-out
items.
