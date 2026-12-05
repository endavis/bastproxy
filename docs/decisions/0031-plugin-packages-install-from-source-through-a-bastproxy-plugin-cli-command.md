---
title: "ADR-0031: Plugin packages install from source through a bastproxy plugin CLI command"
description: Plugin packages install from source through a bastproxy plugin command run from a shell, linked from a clone under plugins/.sources and recorded in installs.json.
date: 2026-12-05
audience:
  - contributors
tags:
  - adr
---

# ADR-0031: Plugin packages install from source through a bastproxy plugin CLI command

## Status

Accepted

## Context

A plugin package kept in its own repository, such as bastproxy-aardwolf, is used from source by cloning it, finding its package folder, linking or copying that folder into `BASTPROXY_HOME/plugins/` (ADR-0002), installing its dependencies and repeating the git steps to update it. Issue #972 asks for one command for that route. An installed package keeps working through the `bastproxy.plugins` entry point (ADR-0013); this is the from-source route.

## Decision

- **A CLI subcommand group, not a proxy command.** `bastproxy plugin install|update|list|remove` runs from a shell, outside the proxy. A bare `bastproxy` and its flags still start the proxy. The code is `bastproxy.libs.plugininstall`; it uses no proxy API and no plugin.
- **Why not a `#bp.` command.** Installing code from inside the proxy would turn proxy or web-session access into code execution on the host, and a clone would block the event loop.
- **Link by default, copy on request or where links fail.** The package folder in the clone is symlinked as `plugins/<name>`, so an update is a git operation. `--copy` copies instead, and a copy is also made when the symlink call fails (Windows). A copy is refreshed by `update`.
- **Layout of `plugins/.sources/`.** Each clone lives at `plugins/.sources/<repo>/`. `$BASTPROXY_HOME/plugins/.sources/installs.json` records, per installed package name, the `source`, the `ref`, the `repo` folder, the package folder inside the clone and the `mode` (`link` or `copy`). The folder starts with a dot and holds no `__init__.py`, so the plugin loader never scans it. A package folder displaced by `install --force` is moved to `plugins/.sources/replaced/<name>-<timestamp>`, not deleted.
- **The package is found from the repo's metadata.** Exactly one `[project.entry-points."bastproxy.plugins"]` entry is required; none, several, a name that is not an identifier or a target outside the clone is refused. The entry name is the folder name under `plugins/`, matching the plugin ID rule of ADR-0013.
- **Only managed installs are touched.** `install` refuses to replace a `plugins/<name>` that is not in `installs.json` unless `--force`; `remove` and `update` act only on recorded packages.
- **A generated version file is written.** A package whose `pyproject.toml` sets a VCS version file (`[tool.hatch.build.hooks.vcs] version-file`, or `[tool.setuptools_scm]` `version_file` / `write_to`) imports a gitignored module such as `_version.py` that a source checkout lacks. `install` writes it from git (nearest tag, or `0.0.0+g<sha>` with no tags) when missing, before the package folder is linked or copied, and never overwrites an existing file; `update` regenerates it unless the repository tracks it. The path must be relative, without `..` and inside the clone, symlinks included, or the install is refused.
- **Dependencies are reported, never installed.** After an install or update the package's `[project] dependencies` are read, `bastproxy` is skipped, and each missing or too-old requirement is printed as a `uv pip install` line. The environment is not changed. Requirements with an environment marker are skipped; versions are compared with a small stdlib comparison, so no dependency is added.
- **Safety.** git runs with list arguments, never a shell, with `GIT_TERMINAL_PROMPT=0` and `GIT_ALLOW_PROTOCOL=file:https:ssh` (so `ext::` transports cannot run commands). A source is an `https://` or `ssh://` URL, an scp-style `user@host:path`, or an existing local directory; a source or ref starting with `-` is refused. Repo and package names are validated, and every path stays under `BASTPROXY_HOME/plugins/`. An install clones into a temporary folder and moves it into place only after validation, so a failure leaves nothing half-installed.

## Rationale

- A CLI command has the privileges of the user who ran it, which is the point of installing code; a proxy command has those of any client with the proxy password.
- A symlink keeps one copy of the code and makes `update` a plain `git` operation; a copy is the fallback where links are not available.
- Reporting the `uv pip install` line leaves the environment under the user's control and needs no installer inside bastproxy.
- A record file is simpler and safer than inferring ownership from the symlink target, and it works for copies.

## Related Issues

- Issue #972: Install plugin packages from source with a bastproxy plugin command
- Issue #970: `plugin list` and the About dialog use the same git-based version

## Related Documentation

- [Plugin developer guide: Installing a plugin package from source](../plugin-developer-guide.md#installing-a-plugin-package-from-source): the walkthrough and command reference
- [Plugin system: Installed Plugin Packages](../claude/plugin_system.md#installed-plugin-packages): how the loader finds plugins
