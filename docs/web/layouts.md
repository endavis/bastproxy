---
title: Web layouts
description: Save the window layout of the web client under a name on the proxy, switch between layouts and get the same layout in every browser
audience:
  - users
  - contributors
tags:
  - web
  - layouts
---

# Web layouts

The `plugins.web.layouts` plugin stores named layouts of the web client on the proxy, so a layout follows you to every browser. A layout is a JSON object the web client writes (its window list, geometry, stacking order and per-window options). The plugin checks that it is an object, that it is strict JSON and that it is small enough, and does not read it otherwise.

The plugin has no commands and no settings. It adds six socket requests (see [Socket requests](../claude/web_system.md#socket-requests)), which a web client sends over its [client socket](../web-server.md#client-socket).

## Loading

The plugin loads on its own while `clientdir` of `plugins.core.web` is set: at startup, and when `clientdir` is first set at runtime. Load or unload it by hand with `#bp.core.pluginm.load` and `#bp.core.pluginm.unload`. Clearing `clientdir` unloads nothing and the plugin does not load at the next start. A plugin you unload loads again at the next start while `clientdir` is set.

## Requests

Each request is sent as `{"v":1,"type":"request","id":<id>,"name":<name>,"data":{...}}`. The answer is a `response` with the same `id` and `name`, and with `ok` true and `data`, or `ok` false and a `code` and `message`. The examples show the request and the successful response.

| Name | Data sent | Data returned | View-only |
|------|-----------|---------------|-----------|
| `web.layouts.list` | none | `{"layouts":[{"name","updated","default"}],"default":<name or null>}` | allowed |
| `web.layouts.load` | `{"name":"Combat"}`, or no `name` for the default | `{"name","layout","updated"}` | allowed |
| `web.layouts.save` | `{"name":"Combat","layout":{...}}` | `{"name","updated"}` | refused |
| `web.layouts.rename` | `{"name":"Combat","new_name":"Fight"}` | `{"name":"Fight"}` | refused |
| `web.layouts.delete` | `{"name":"Combat"}` | `{"name":"Combat"}` | refused |
| `web.layouts.default` | `{"name":"Combat"}`, or `{"name":null}` to clear | `{"default":"Combat"}` | refused |

`updated` is the time the layout was saved, in seconds since the epoch.

### Save a layout

```json
{"v":1,"type":"request","id":"1","name":"web.layouts.save",
 "data":{"name":"Combat","layout":{"windows":[{"id":"output","x":0,"y":0,"w":80,"h":30}]}}}
```

```json
{"v":1,"type":"response","id":"1","name":"web.layouts.save","ok":true,
 "data":{"name":"Combat","updated":1796000000.5}}
```

Saving under a name that exists replaces that layout.

### List layouts

```json
{"v":1,"type":"request","id":"2","name":"web.layouts.list"}
```

```json
{"v":1,"type":"response","id":"2","name":"web.layouts.list","ok":true,
 "data":{"layouts":[{"name":"Combat","updated":1796000000.5,"default":true}],"default":"Combat"}}
```

### Load a layout

```json
{"v":1,"type":"request","id":"3","name":"web.layouts.load","data":{"name":"Combat"}}
```

```json
{"v":1,"type":"response","id":"3","name":"web.layouts.load","ok":true,
 "data":{"name":"Combat","layout":{"windows":[]},"updated":1796000000.5}}
```

### Rename and delete

```json
{"v":1,"type":"request","id":"4","name":"web.layouts.rename","data":{"name":"Combat","new_name":"Fight"}}
{"v":1,"type":"request","id":"5","name":"web.layouts.delete","data":{"name":"Fight"}}
```

Renaming the default layout keeps it the default. Deleting the default layout leaves no default.

### The default layout

The default is the layout a browser with no layout of its own starts with. Send `load` with no `name` to get it:

```json
{"v":1,"type":"request","id":"6","name":"web.layouts.default","data":{"name":"Combat"}}
{"v":1,"type":"request","id":"7","name":"web.layouts.load"}
```

The second request returns the layout `Combat`. When no default is set, `load` with no name is not an error: it returns `{"name":null,"layout":null,"updated":null}`, so the client keeps its own layout. `{"name":null}` in `default` clears the default.

## Errors

A handler error is a `response` with `ok` false:

```json
{"v":1,"type":"response","id":"8","name":"web.layouts.save","ok":false,
 "code":"layout_too_large","message":"layout is 40000 bytes, the limit is 32768"}
```

| Code | Meaning |
|------|---------|
| `layout_too_large` | the layout is over 32768 bytes of compact UTF-8 JSON |
| `layout_too_deep` | the layout is nested deeper than 100 levels |
| `not_json` | the layout is not strict JSON (for example it holds NaN or Infinity) |
| `bad_layout` | the layout is not a JSON object |
| `bad_name` | a name is not 1 to 64 printable characters with no space at either end |
| `bad_request` | a needed field (`name`, `new_name` or `layout`) is missing |
| `unknown_layout` | no layout has that name |
| `name_taken` | the new name of a rename is already used |
| `too_many_layouts` | 50 layouts are stored; delete one first |
| `save_failed` | the file could not be written; nothing changed |
| `error`, `timeout` | core codes: the handler failed, or did not answer in 25 seconds |

A request that core refuses before it reaches the plugin is an `error` message carrying the request `id`: `bad_message`, `unknown_request` (no such request, for example when the plugin is not loaded) or `view_only`.

## Limits

- A layout is at most 32768 bytes as compact UTF-8 JSON (the socket message limit is 64 KiB).
- A layout is nested at most 100 levels deep: the top-level object is level 1 and each object or array inside another adds one. The limit is the same on every OS. A stored layout deeper than that is treated like a corrupt file (see Storage).
- At most 50 layouts are stored.
- A name is at most 64 characters.

## View-only sessions

A client learns it is view-only from `view_only` in the `hello` message, so it can hide the write actions. A view-only session (from `#bp.core.web.viewlogin`) can `list` and `load` layouts but cannot change them. `save`, `rename`, `delete` and `default` are refused with `error` `view_only` and the file is not touched.

## Storage

The layouts are in `layouts.json` in the plugin's data directory, one file for all names, so a name never becomes a path. The file has the form `{"version":1,"default":<name or null>,"layouts":{"<name>":{"layout":{...},"updated":<seconds>}}}`. Every change is written to a temporary file with owner-only permissions, flushed to disk and moved over the old file, so a crash leaves either the old file or the new one. When a write fails the change is undone and the request fails with `save_failed`. A file that cannot be read as a layout file, or that holds a layout nested deeper than 100 levels, is renamed to `layouts.json.corrupt` and the plugin starts empty. Layouts survive a restart.

## Related

- [Web server](../web-server.md#client-socket) for the socket messages
- [Web system](../claude/web_system.md#socket-requests) for how a plugin adds a request
