---
title: Web plugins
description: The plugin list, one plugin's help, settings and commands, and changing a setting, served to the web client over socket requests and a data topic
audience:
  - users
  - contributors
tags:
  - web
  - plugins
  - settings
---

# Web plugins

The `plugins.web.plugins` plugin gives the web client the data for a Plugin menu: the loaded plugins, one plugin's help, settings and commands, and a way to change a setting. It has no commands and no settings of its own. It adds three socket requests (see [Socket requests](../claude/web_system.md#socket-requests)) and one data topic, which a web client reaches over its [client socket](../web-server.md#client-socket).

## Loading

The plugin loads on its own while `clientdir` of `plugins.core.web` is set: at startup, and when `clientdir` is first set at runtime. Load or unload it by hand with `#bp.core.pluginm.load` and `#bp.core.pluginm.unload`. Clearing `clientdir` unloads nothing and the plugin does not load at the next start. A plugin you unload loads again at the next start while `clientdir` is set.

## Requests

Each request is sent as `{"v":1,"type":"request","id":<id>,"name":<name>,"data":{...}}`. The answer is a `response` with the same `id` and `name`, and with `ok` true and `data`, or `ok` false and a `code` and `message`.

| Name | Data sent | Data returned | View-only |
|------|-----------|---------------|-----------|
| `web.plugins.list` | none | `{"plugins":[{id, name, short_name, package, version, purpose, can_reload, can_unload}]}` | allowed |
| `web.plugins.get` | `{"plugin":"plugins.core.web"}` | `{plugin, help, settings, commands}` | allowed |
| `web.plugins.set` | `{"plugin","setting","value":"5"}` or `{"plugin","setting","default":true}` | `{plugin, setting, value, message}` | refused |

`can_unload` is true when the plugin can be reloaded and is not required, the rule the `plugin unload` command applies.

### Get a plugin

`settings` holds the settings that are not hidden, each `{name, type, value, default, help, readonly, secret, choices}`. `choices` is the list of the only values the setting accepts, or `null` when any value is allowed (a secret setting has it too). A setting flagged `secret` has `secret: true` and no `value` or `default`. `commands` holds each command except the plugin's `default` one, as `{name, command, group, short_help, description, arguments}`, where `command` is the full command to type and each argument is `{name, flags, help, required, default, nargs, choices}`. The help of an argument has `%(default)s` and the like filled in; `-h` and arguments with suppressed help are left out. `help` is the text of the plugin package, as the plugin's `help` command shows it.

```json
{"v":1,"type":"request","id":"1","name":"web.plugins.get","data":{"plugin":"plugins.web.layouts"}}
```

The codes are `bad_request` (no plugin given) and `unknown_plugin` (not loaded).

### Change a setting

`value` is always a string and is checked as the `set` command checks it, so a refused value gives the same message, as `{"ok":false,"code":"invalid","message":"..."}`. A value outside the setting's `choices` is refused with `the value must be one of: a, b, c`, the same message the `set` command shows. A readonly, hidden or unknown setting is refused the same way. `default: true` resets the setting; give it or `value`, not both. A malformed request is `bad_request`.

```json
{"v":1,"type":"request","id":"2","name":"web.plugins.set",
 "data":{"plugin":"plugins.core.web","setting":"port","value":"8080"}}
```

The answer of a setting flagged `secret` has neither `value` nor `message`, and a refused value gets the message `<setting> was not changed`.

A view-only session is refused with the `view_only` error before the handler runs.

## Topic

`web.plugins.state` is a data topic: subscribe to it and the snapshot is `{"plugins":[...],"settings":{plugin_id:{name:value}}}`, with the list entries as in `list` and the values of the visible, non-secret settings. An update with the whole snapshot follows when a plugin is loaded or unloaded and when one of those settings changes, whoever changes it.

## Secret settings

`setting.add` takes `choices=[...]` (#1017) for a setting with a fixed set of values; see the [settings system](../claude/settings_system.md). `setting.add` takes `secret=True`. The web data then tells the client the setting exists and never gives its value or default. The flag also masks the value as `********` everywhere on the proxy: the `settings` command, the reply of `set` and the changed-by-user broadcast show `********` for it, so a change by a client never reaches the others as a value. No setting uses it yet: the proxy and MUD passwords are not settings.

[ADR-0034](../decisions/0034-the-plugins-plugin-serves-plugin-data-to-the-web-client-and-a-secret-setting-flag-keeps-values-out-of-it.md) records the decision.
