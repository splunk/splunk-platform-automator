# Contribute to spa (parent checklist)

Load this only when changing the SPA framework, not for a lab or environment. Full procedure: [docs/architecture.md](../../../../docs/architecture.md#feature-development-lifecycle).

## Before production edits

1. Fetch and update `master` (or the recorded base if it is not `master`).
2. Create a dedicated feature branch.
3. Record that base.

A plan, a todo list, or an implement-this request does not skip these steps.

## TDD

For each behavior, add or extend one test (prefer a row in an existing table), run it alone, and see it fail before changing production code. Regenerated catalogs (`spa --no-agent agent schema --markdown`, `spa --no-agent config schema --markdown`) only after the drift test has failed. Close the slice on the required local gates (the new test, tests for every touched module, and `./tests/run_cli_tests.sh` when parser, help, routing, schema, session, or provider contracts changed). PR CI runs the full suite.

- Keep-after-dev: standing tests cover public `spa` behavior, standards, and Python helpers; TDD-only tests do not ship. Documentation and skill prose is not tested by phrase.
- Ansible role/playbook edits and live fixes: the standing proof is an app-scope scenario or `verification/*` on a live topology. YAML AST/substring tests and tests that pin a live-fixed line are branch-only; delete them before the slice commit. Do not wait for the user to confirm that deletion.

Full procedure: [Test-driven development](../../../../docs/architecture.md#test-driven-development).

## Completion review (parent only)

The parent agent writes the report. Do not spawn a second agent to re-run tests.

For each finding: what was found, what was fixed, and what was left out. Delete TDD-only tests during the review, before any commit; that is not a left-out item. Remaining left-out items carry the **fix-now** / **defer** / **needs-user** label. Wait for the user to confirm those remaining items, then ask whether to commit. Then ask before a pull request, and again before merge. After merge succeeds, close the linked issue with a short note naming the PR and commit if GitHub did not auto-close it.

Completing todos is not authorization to implement, commit, or merge.

Full procedure: [Feature completion review](../../../../docs/architecture.md#feature-completion-review).
