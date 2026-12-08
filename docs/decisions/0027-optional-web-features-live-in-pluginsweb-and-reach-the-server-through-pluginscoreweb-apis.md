---
title: "ADR-0027: Optional web features live in plugins.web and reach the server through plugins.core.web APIs"
description: Optional web features are plugins in the plugins.web package that use only the APIs of plugins.core.web, which keeps the server.
date: 2026-12-01
audience:
  - contributors
tags:
  - adr
---

# ADR-0027: Optional web features live in plugins.web and reach the server through plugins.core.web APIs

## Status

Accepted

## Context

Every web feature lives in `plugins.core.web`, which serves pages and the client socket. The web client is gaining features that are not part of serving: saved layouts, plugin information for the Plugin menu, and editors for aliases, actions, substitutes and variables. Adding them to `plugins.core.web` would grow it without bound, and none could be unloaded on its own. Moving the whole web plugin to `plugins.web` would change its plugin ID and need a settings and sessions migration.

## Decision

- `plugins.core.web` keeps the server, authentication, sessions, routes, data providers and the client socket. Its plugin ID and settings do not change.
- A new bundled package `plugins.web` holds optional web features. Each feature is its own plugin, `plugins.web.<feature>`, that can be loaded and unloaded alone.
- A feature plugin reaches the server only through the APIs of `plugins.core.web` (`web.page.add`, `web.route.add`, `web.provider.add`, `web.request.add` and the like). Plugins never import plugins.
- The package is bundled, so it is found by the directory scan of `bastproxy/plugins`. It needs no `bastproxy.plugins` entry point (ADR-0013), which is for installed third-party packages. The package starts empty: it has only a `PACKAGE_DESCRIPTION`. The loader reserves a package name against user and installed plugins only once a bundled plugin sits in it, so `web` is reserved from the first `plugins.web.<feature>` plugin on. An empty package appears in the discovery result but not in `package.list`, which is built from plugins.

## Rationale

Keeping the server where it is leaves every plugin ID, setting and saved session untouched, and the feature plugins can still be loaded, unloaded and reloaded one by one. Reaching the server through APIs keeps the rule that plugins do not import plugins.

Rejected alternative: move the web plugin to `plugins.web`. It changes the plugin ID and needs a settings and sessions migration, and gains nothing the new package does not give.

Consequence: `plugins.core.web` loads the bundled `plugins.web` plugins while `clientdir` is set (at startup and when it is first set), found by package through the loader APIs, so core never imports them. Clearing `clientdir` unloads nothing.

## Related Issues

- Issue #916: add a plugins.web package for optional web features
- Issue #918: store named web client layouts on the proxy, the first `plugins.web` plugin
- Issue #919: serve plugin settings, commands and help as data for the web client
- Issue #1016: load the `plugins.web` plugins automatically while `clientdir` is set

## Related Documentation

- [Web System](../claude/web_system.md#where-a-new-web-feature-goes)
- [ADR-0022](0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md): amended, the web features outside serving live in `plugins.web`
- [ADR-0025](0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md): amended, the same
- [ADR-0034](0034-the-plugins-plugin-serves-plugin-data-to-the-web-client-and-a-secret-setting-flag-keeps-values-out-of-it.md): the second `plugins.web` plugin, which serves plugin data
- [ADR-0029](0029-plugins-add-named-socket-requests-through-webrequestadd.md): amended, a feature plugin adds client socket requests through `web.request.add`
