---
title: "ADR-0035: Plugins add view tabs to their Plugin window, with an API tab from core"
description: Plugins add view tabs to their Plugin window with plugins.web.plugins tab.add, web.plugins.get sends them with an API tab from core first, and the state topic pushes changes.
date: 2026-12-08
audience:
  - contributors
tags:
  - adr
---

# ADR-0035: Plugins add view tabs to their Plugin window, with an API tab from core

## Status

Accepted

## Context

The web Plugin window shows a plugin's settings, commands and help. A plugin has nowhere to show its own data there, and nothing shows the APIs a plugin offers. ADR-0028 gives views a `tabs` node, and ADR-0034 serves the window's data over `web.plugins.get` and the `web.plugins.state` topic.

## Decision

- `web.plugins.get` gains an optional `tabs` field: a view `tabs` node with core's API tab first, then the tabs plugins added, in the order added. No existing message changes and the view format stays as it is.
- `plugins.web.plugins` adds `tab.add(owner, tab_id, label, builder)` and `tab.remove(owner, tab_id)`. `owner` must be the calling plugin. The ids `api`, `settings`, `commands` and `help` are reserved. Adding an existing id replaces that tab in place. A plugin's tabs are dropped when it unloads.
- `builder` is a sync function returning view body nodes. Each tab is built and checked with `validate_view` alone; a failing tab is left out and logged, and the others are sent.
- The API tab sends only names, call counts, descriptions and signatures built parameter by parameter, with `<TypeName>` for defaults that do not print safely. It never sends source, paths or the `repr` of an object.
- Live updates reuse the `web.plugins.state` topic: adding or removing a tab pushes it, and a client re-gets the plugin of every open window on each update.

## Rationale

Reusing the topic changes no existing message and needs no new subscription. A per-tab check keeps one plugin's broken builder from hiding the rest. The owner rule is the one `plugins.core.web` applies to routes, requests and providers.

Rejected alternatives:

- A `tabs: {plugin_id: revision}` key in the topic snapshot: it changes an existing message and its tests.
- Letting a plugin supply HTML or a full view for the window: the client owns layout, as ADR-0028 decides.

## Related Issues

- Issue #1019: let plugins add view tabs to their Plugin window, starting with an API tab

## Related Documentation

- [Web plugins: Plugin tabs](../web/plugins.md#plugin-tabs)
- [Web System: Views](../claude/web_system.md#views)
- [ADR-0034](0034-the-plugins-plugin-serves-plugin-data-to-the-web-client-and-a-secret-setting-flag-keeps-values-out-of-it.md): the plugins plugin and its topic
