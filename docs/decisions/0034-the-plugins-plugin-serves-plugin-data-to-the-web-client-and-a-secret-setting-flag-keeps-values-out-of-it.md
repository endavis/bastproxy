---
title: "ADR-0034: The plugins plugin serves plugin data to the web client and a secret setting flag keeps values out of it"
description: plugins.web.plugins serves the plugin list, one plugin's help, settings and commands, and setting changes over socket requests and a data topic, and a secret flag on a setting keeps its value out of that data.
date: 2026-12-08
audience:
  - contributors
tags:
  - adr
---

# ADR-0034: The plugins plugin serves plugin data to the web client and a secret setting flag keeps values out of it

## Status

Accepted

## Context

The web client needs a Plugin menu: the loaded plugins, their help, settings and commands, and a way to change a setting. ADR-0027 puts such features in `plugins.web`, and ADR-0029 gives them named socket requests. Settings are changed today only by the `set` command, whose validation and messages live in `setting.set.from.user`. A client that shows settings can also show values that should not be shown, and view-only sessions may read but not change anything.

## Decision

- A bundled plugin `plugins.web.plugins` reads only through APIs (the loader, `plugins.core.settings`, `plugins.core.commands` and `plugins.core.web`) and imports no plugin.
- It adds three socket requests: `web.plugins.list` and `web.plugins.get`, allowed to view-only sessions, and `web.plugins.set`, refused to them by the request layer.
- `web.plugins.set` calls `setting.set.from.user` with the arguments the `set` command passes, so a refused value gives the same message as the command. The value is always a string.
- It adds one data topic, `web.plugins.state`, a full snapshot of the plugin list and the values of the visible, non-secret settings. It is pushed again when a plugin loads or unloads and when a followed setting changes.
- `SettingInfo` gains a `secret` flag, `False` by default and set with `setting.add(..., secret=True)`. A hidden setting is never listed. A secret setting is listed with `secret: true` and no value or default, is left out of the topic, and a change of it answers with no value or message. A refused value of a secret setting gets a generic message so the value is not echoed.
- The flag also masks the value as `********` in `format_setting_for_print`, so the `settings` command, the reply of `set` and the changed-by-user broadcast show the mask, not the value. No setting uses the flag yet: the proxy and MUD passwords are not settings.
- The changed-setting event `ev_<plugin_id>_var_<setting>_modified` carries the mask as `newvalue` and `oldvalue` for a secret setting, so the value stays out of the event's record and log line. An empty value and the `__init__` old value are not masked, because plugins compare with them. The event is raised whenever the value changed, even when both masks are equal. A plugin reads the real value with `setting.get`.

## Rationale

Reusing `setting.set.from.user` keeps one set of rules and messages for every way of changing a setting. Enforcing view-only per registered request needs no new authorisation code. A full snapshot per change matches the other topics and is small.

Rejected alternatives:

- Hiding secrets with `hidden`: a hidden setting is invisible to the client, which could not show that it exists or let the user change it.
- Moving the passwords into settings so the flag applies to them: it changes existing behaviour, so it is not part of this decision.
- One request per setting list with no topic: a client would have to poll to see a change made from a terminal or another browser.

## Related Issues

- Issue #919: serve plugin settings, commands and help as data for the web client
- Issue #1017: let settings declare their allowed values (`choices`) and send them to the web client
- Issue #1019: let plugins add view tabs to their Plugin window, starting with an API tab
- Issue #1115: a command declares which of its arguments are secret, so the data log masks them (the `set` command now uses it instead of a name list)

## Related Documentation

- [Web plugins](../web/plugins.md)
- [Web System: Socket requests](../claude/web_system.md#socket-requests)
- [Settings System](../claude/settings_system.md)
- [ADR-0027](0027-optional-web-features-live-in-pluginsweb-and-reach-the-server-through-pluginscoreweb-apis.md): the plugin is a feature plugin under `plugins.web`
- [ADR-0029](0029-plugins-add-named-socket-requests-through-webrequestadd.md): the requests use `web.request.add`
