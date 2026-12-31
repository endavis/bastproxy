---
title: "ADR-0029: Plugins add named socket requests through web.request.add"
description: Core has one request and response message pair and plugins add named handlers through web.request.add, so feature plugins extend the client socket without core reading their payloads.
date: 2026-12-04
audience:
  - contributors
tags:
  - adr
---

# ADR-0029: Plugins add named socket requests through web.request.add

## Status

Accepted

## Context

Feature plugins under `plugins.web` reach the server only through `plugins.core.web` APIs (ADR-0027). The client socket had no such API: `SocketHub.register` is called only by core code and hands a handler the `SocketConnection`, and every message type is a closed definition in `socket-v1.schema.json`. The layouts plugin (#918) needs list, load, save, rename, delete and default operations that a view-only session may only partly use.

## Decision

- Core adds one message pair to the client socket: `request` (`id`, `name`, optional `data` object) and `response` (`id`, `name`, `ok`, then `data` or `code` and `message`), and the error code `unknown_request`.
- A plugin adds a request with `web.request.add(owner, name, handler, *, view_only=False)` and removes its requests with `web.request.remove(owner)`; unloading a plugin removes them too. The full name is the owner path with dots plus the name, so `plugins.web.layouts` and `save` give `web.layouts.save`.
- A handler takes `(data, context)` with `context = {"view_only", "connection"}`, may be sync or async, and returns `{"ok": True, "data": ...}` or `{"ok": False, "code": ..., "message": ...}`. Core checks the envelope, enforces view-only per registration, applies a 25 second timeout and never reads the payload. Refusals are `error` messages carrying the request `id` (`bad_message`, `unknown_request`, `view_only`); a failing or slow handler is a `response` with the core codes `error` or `timeout`.
- `plugins.web.layouts` is the first user. It stores layouts in one `layouts.json` in its data directory, written atomically, with limits of 32768 bytes per layout, 50 layouts and 64 characters per name.

## Rationale

One generic pair keeps the schema closed and small while plugins bring their own names, and the plugin never sees a connection object. A per-registration view-only flag lets a plugin allow reads and refuse writes, which a single check in core cannot.

Rejected alternatives:

- Raw hub registration by plugins: it leaks `SocketConnection` to plugins and adds message types outside the closed schema.
- Reusing `call`: it refuses every view-only session and passes shell-quoted argument strings, so list and load could not work for a view-only session.
- Reusing `PersistentDict` for the file: its load converts numeric-string keys to integers, so a layout named `1` would change on reload.

## Related Issues

- Issue #918: store named web client layouts on the proxy
- Issue #1052: the mapper adds `goto`, `walkto`, `stop`, `room` and `note` requests
- Issue #1213: the mapper adds a `local` request, the local map around any stored room
- Issue #1208: the mapper adds requests that edit exits, purge a room and run room actions

## Related Documentation

- [Web System: Socket requests](../claude/web_system.md#socket-requests)
- [Web layouts](../web/layouts.md)
- [Mapper web requests](../client/mapper.md#web-requests)
- [ADR-0027](0027-optional-web-features-live-in-pluginsweb-and-reach-the-server-through-pluginscoreweb-apis.md): feature plugins reach the server through core APIs; this adds one for the client socket
- [ADR-0025](0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md): the client socket
