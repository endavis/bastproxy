---
title: Architecture Decision Records
description: What an ADR is, the two numbering series, the ADR format, and how to create one with doit adr_create
audience:
  - contributors
  - ai-agents
tags:
  - adr
  - architecture
---

# Architecture Decision Records

This directory contains Architecture Decision Records (ADRs) for the project.

## What is an ADR?

An ADR documents an architectural decision: what was decided and why. The detailed discussion and specification lives in the GitHub Issue; the ADR provides a summary with links.

## Two Series

All ADRs live in this single directory, but they follow a two-series numbering convention:

| Series | Prefix | Scope |
|--------|--------|-------|
| **Template-meta** | `9XXX` | Decisions about the template itself — tooling choices, workflows, and conventions inherited by every downstream project. Created with `doit adr_create --template`. |
| **Project-level** | `0001+` | Decisions made by this repository's owner about this project. Created with `doit adr_create`. |

Downstream projects spawned from `pyproject-template` inherit the 9XXX template ADRs via the clone. A downstream project can keep, delete, or supersede any template ADR with its own 0001-series ADR.

## ADR Format

ADRs use a simplified format:

```markdown
---
title: "ADR-NNNN: Title"
description: One sentence that says what was decided.
date: YYYY-MM-DD
audience:
  - contributors
tags:
  - adr
---

# ADR-NNNN: Title

## Status
Accepted

## Decision
Brief summary of what was decided.

## Rationale
Why this decision was made.

## Related Issues
- Issue #XX: Description

## Related Documentation
- [Relevant Doc](../path/to/doc.md)
```

See [adr-template.md](adr-template.md) for the template.

The frontmatter is what [`docs/TABLE_OF_CONTENTS.md`](../TABLE_OF_CONTENTS.md) is generated from:
it lists each ADR by its `title` and `description`, under each `audience`. The `title` is quoted
because every ADR title holds a colon, which YAML otherwise reads as a key. `doit adr_create` fills in
the title and the date; the description is yours to write.

## Creating a New ADR

```bash
# Project-level ADR (0001-series) — interactive
doit adr_create --title="Your decision title"

# Project-level ADR — non-interactive
doit adr_create --title="Use Redis" --body="## Status\nAccepted\n..."
doit adr_create --title="Use Redis" --body-file=adr.md

# Template-meta ADR (9XXX-series) — add --template
doit adr_create --title="Use some tool" --template
doit adr_create --title="Use some tool" --template --body-file=adr.md
```

Use `--template` when the decision is about the template's own tooling, workflow, or conventions (something every downstream project will inherit). Use the default (project-level) for decisions specific to this project.

A body passed with `--body` or `--body-file` gets the template's frontmatter unless it starts with
its own. Either way, `doit adr_create` sets the title and fills in the date. If the description is still
the template's placeholder, `doit adr_create` says so; replace it before you commit, because `doit code_check`
fails on an ADR that keeps it.

`doit adr_create` also adds the ADR to the Index below and to the `mkdocs.yml` nav, or prints a reminder
naming the file it could not edit. The nav label is `ADR-NNNN <title>`; shorten it by hand if you like.

## When to Create an ADR

Create an ADR when:
- Introducing a new tool, framework, or library
- Changing development workflow or processes
- Making decisions that affect project architecture

The Issue contains the full discussion; the ADR summarizes the outcome.

## ADR Statuses

- **Proposed**: Under discussion, not yet in effect
- **Accepted**: Decision is in effect
- **Deprecated**: No longer relevant (kept for history)
- **Superseded**: Replaced by a newer ADR

## Index

### Template-meta ADRs (9XXX)

| ADR | Title | Status |
|-----|-------|--------|
| [9001](9001-use-uv-for-package-management.md) | Use uv for package management | Accepted |
| [9002](9002-use-doit-for-task-automation.md) | Use doit for task automation | Accepted |
| [9003](9003-use-ruff-for-linting-and-formatting.md) | Use ruff for linting and formatting | Accepted |
| [9004](9004-auto-discover-doit-tasks.md) | Auto-discover doit tasks from modules | Accepted |
| [9005](9005-ai-agent-command-restrictions.md) | AI agent command restrictions via hooks | Accepted |
| [9006](9006-merge-gate-workflow.md) | Merge-gate workflow requiring ready-to-merge label | Accepted |
| [9007](9007-use-mypy-for-type-checking.md) | Use mypy for static type checking | Accepted |
| [9008](9008-pr-based-development-workflow.md) | PR-based development workflow | Accepted |
| [9009](9009-use-pre-commit-hooks-for-quality-gates.md) | Use pre-commit hooks for quality gates | Accepted |
| [9010](9010-use-conventional-commits-format.md) | Use conventional commits format | Accepted |
| [9011](9011-use-pytest-for-testing.md) | Use pytest for testing | Accepted |
| [9012](9012-use-mkdocs-with-material-theme-for-documentation.md) | Use mkdocs with Material theme for documentation | Accepted |
| [9013](9013-python-version-support-policy.md) | Python version support policy with bookend CI strategy | Accepted |
| [9014](9014-use-click-for-application-cli.md) | Use click for application CLI | Accepted |
| [9015](9015-install-tools-framework-archive-extraction-and-custom-urls.md) | install_tools framework: archive extraction and custom URLs | Accepted |
| [9016](9016-unify-adr-directories.md) | Unify ADR directories under docs/decisions | Accepted |
| [9017](9017-template-tooling-and-its-tests-are-template-owned.md) | Template tooling and its tests are template-owned | Accepted |
| [9018](9018-agentsmd-carries-only-shared-always-on-instructions.md) | AGENTS.md carries only shared, always-on instructions | Accepted |
| [9019](9019-the-dangerous-command-hook-is-a-guardrail-not-a-security-boundary.md) | The dangerous-command hook is a guardrail, not a security boundary | Accepted |
| [9020](9020-a-template-version-is-a-commit-sha.md) | A template version is a commit SHA | Accepted |
| [9021](9021-a-pr-may-target-the-unmerged-branch-it-builds-on.md) | A PR may target the unmerged branch it builds on | Accepted |
| [9022](9022-worktrees-live-in-worktrees-each-with-its-own-environment.md) | Worktrees live in worktrees/, each with its own environment | Accepted |
| [9023](9023-shared-workflow-skills-live-in-agents-skills-generated-for-claude.md) | Shared workflow skills live once in .agents/skills/ and are generated for Claude | Accepted |
| [9024](9024-one-implement-issue-skill-takes-an-issue-to-a-green-pr.md) | One implement-issue skill takes an issue to a green PR | Accepted |
| [9025](9025-delegated-agents-receive-github-data-from-the-host-and-run-without-network.md) | Delegated agents receive GitHub data from the host and run without network | Accepted |
| [9026](9026-doc-scanning-tests-honor-sync-excludetoml-and-discover-markdown-via-git.md) | Doc-scanning tests honor sync-exclude.toml and discover markdown via git | Accepted |
| [9027](9027-implement-issue-works-in-a-per-issue-worktree.md) | implement-issue works in a per-issue worktree | Accepted |
| [9028](9028-implement-issues-runs-issues-in-parallel-background-agents.md) | implement-issues runs issues in parallel background agents | Accepted |
| [9029](9029-implement-issue-host-plan-and-coder-checking-budget.md) | implement-issue host plan and Coder checking budget | Accepted |
| [9030](9030-cross-agent-roles-resolve-through-a-per-user-config.md) | Cross-agent roles resolve through a per-user config | Accepted |
| [9031](9031-a-project-adds-rebuildable-names-for-worktree-removal-in-pyprojecttoml.md) | A project adds rebuildable names for worktree removal in pyproject.toml | Accepted |
| [9032](9032-doit-test-divides-xdist-workers-among-the-users-live-test-runs.md) | doit code_test divides xdist workers among the user's live test runs | Accepted |
| [9033](9033-doit-task-names-lead-with-the-target-they-act-on.md) | doit task names lead with the target they act on | Accepted |
| [9034](9034-managed-repository-settings-live-in-one-versioned-file.md) | Managed repository settings live in one versioned file | Accepted |
| [9035](9035-the-recorded-template-commit-is-the-base-of-a-three-way-sync-check.md) | The recorded template commit is the base of a three-way sync check | Accepted |

### Project-level ADRs (0001+)

| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-terminate-mud-telnet-protocols-at-the-proxy.md) | Terminate MUD telnet protocols at the proxy | Accepted |
| [0004](0004-api-names-are-resource-first-and-cmdq-is-renamed-mudcmds.md) | API names are resource-first and cmdq is renamed mudcmds | Accepted |
| [0005](0005-record-tracking-scope-change-contents-retention-and-cost.md) | Record tracking: scope, change contents, retention and cost | Accepted |
| [0006](0006-records-adapt-pydatatracker-containers-and-locked-writes-raise-runtimeerror.md) | Records adapt pydatatracker containers and locked writes raise RuntimeError | Accepted |
| [0007](0007-triggers-match-each-triggers-own-regex-in-priority-order.md) | Triggers match each trigger's own regex in priority order | Accepted |
| [0008](0008-the-colors-tokenizer-is-the-single-definition-of-the-colour-code-syntax.md) | The colors tokenizer is the single definition of the colour-code syntax | Accepted |
| [0009](0009-display-width-is-measured-with-wcwidth-in-one-framework-helper.md) | Display width is measured with wcwidth in one framework helper | Accepted |
| [0010](0010-on-prompt-triggers-defer-their-events-to-the-next-prompt.md) | On-prompt triggers defer their events to the next prompt | Accepted |
| [0011](0011-plugins-wait-for-mud-output-through-per-waiter-queues-on-the-triggers-plugin.md) | Plugins wait for MUD output through per-waiter queues on the triggers plugin | Accepted |
| [0012](0012-plugins-own-telnet-options-the-core-does-not-handle-through-a-generic-hook.md) | Plugins own telnet options the core does not handle through a generic hook | Accepted |
| [0013](0013-plugins-are-discovered-from-installed-packages-through-the-bastproxyplugins-entry-point-group.md) | Plugins are discovered from installed packages through the bastproxy.plugins entry-point group | Accepted |
| [0014](0014-plugins-add-sqldb-databases-through-databaseadd-with-plain-data-definitions.md) | Plugins add sqldb databases through database.add with plain-data definitions | Accepted |
| [0015](0015-settings-are-keyed-per-plugin-and-a-name-index-resolves-pset.md) | Settings are keyed per plugin and a name index resolves pset | Accepted |
| [0016](0016-user-variables-expand-name-references-on-the-input-path.md) | User variables expand %{name} references on the input path | Accepted |
| [0017](0017-user-aliases-expand-the-first-word-on-the-input-path-at-priority-55.md) | User aliases expand the first word on the input path at priority 55 | Accepted |
| [0018](0018-user-actions-substitute-trigger-groups-into-commands-and-escape-matched-text.md) | User actions substitute trigger groups into commands and escape matched text | Accepted |
| [0019](0019-user-substitutions-rewrite-mud-lines-after-triggers-and-keep-colour-codes.md) | User substitutions rewrite MUD lines after triggers and keep colour codes | Accepted |
| [0020](0020-client-sends-made-while-mud-data-is-processed-follow-its-lines.md) | Client sends made while MUD data is processed follow its lines | Accepted |
| [0021](0021-the-mapper-owns-the-map-and-walking-and-game-plugins-adapt-it-through-callbacks.md) | The mapper owns the map and walking, and game plugins adapt it through callbacks | Accepted |
| [0022](0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md) | The web plugin serves token links and session-gated plugin routes over a GET-only standard-library server | Accepted |
| [0023](0023-user-plugin-packages-import-under-their-own-name.md) | User plugin packages import under their own name | Accepted |
| [0024](0024-plugins-add-commands-under-another-plugins-name-only-when-that-plugin-accepts-them.md) | Plugins add commands under another plugin's name only when that plugin accepts them | Accepted |
| [0025](0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md) | The web plugin serves pages and a client WebSocket from one listener, with shared sessions and data providers | Accepted |
| [0026](0026-the-web-plugin-accepts-the-proxy-password-on-a-post-login-form-over-tls-or-loopback.md) | The web plugin accepts the proxy password on a POST login form over TLS or loopback | Accepted |
| [0027](0027-optional-web-features-live-in-pluginsweb-and-reach-the-server-through-pluginscoreweb-apis.md) | Optional web features live in plugins.web and reach the server through plugins.core.web APIs | Accepted |
| [0028](0028-data-providers-send-structured-views-that-core-checks-with-a-hand-written-validator.md) | Data providers send structured views that core checks with a hand-written validator | Accepted |
| [0029](0029-plugins-add-named-socket-requests-through-webrequestadd.md) | Plugins add named socket requests through web.request.add | Accepted |
| [0030](0030-output-links-travel-beside-the-text-never-in-it.md) | Output links travel beside the text, never in it | Accepted |
| [0031](0031-plugin-packages-install-from-source-through-a-bastproxy-plugin-cli-command.md) | Plugin packages install from source through a bastproxy plugin CLI command | Accepted |
| [0032](0032-user-actions-fire-on-edge-triggered-gmcp-conditions-through-per-package-events.md) | User actions fire on edge-triggered GMCP conditions through per-package events | Accepted |
| [0033](0033-plugins-publish-named-values-that-action-conditions-read-with-a-state-prefix.md) | Plugins publish named values that action conditions read with a state: prefix | Accepted |
| [0034](0034-the-plugins-plugin-serves-plugin-data-to-the-web-client-and-a-secret-setting-flag-keeps-values-out-of-it.md) | The plugins plugin serves plugin data to the web client and a secret setting flag keeps values out of it | Accepted |
| [0035](0035-plugins-add-view-tabs-to-their-plugin-window-with-an-api-tab-from-core.md) | Plugins add view tabs to their Plugin window, with an API tab from core | Accepted |
| [0036](0036-timers-run-anchored-utc-time-of-day-schedules-and-can-catch-up-a-missed-fire.md) | Timers run anchored UTC time-of-day schedules and can catch up a missed fire | Accepted |
| [0037](0037-plugins-send-notifications-through-notifysend-and-backends-register-with-pluginscorenotify.md) | Plugins send notifications through notify.send and backends register with plugins.core.notify | Accepted |
