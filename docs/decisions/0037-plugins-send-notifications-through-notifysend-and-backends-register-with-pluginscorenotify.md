---
title: "ADR-0037: Plugins send notifications through notify.send and backends register with plugins.core.notify"
description: Callers use one notify.send API, backends register a blocking send function with plugins.core.notify, each runs in its own worker thread, and a failure is logged without the credential and never raised to the caller.
date: 2026-12-11
audience:
  - contributors
tags:
  - adr
---

# ADR-0037: Plugins send notifications through notify.send and backends register with plugins.core.notify

## Status

Accepted

## Context

Plugins need to tell the owner something when they are away, such as a phone notification (#591). The services differ (ntfy now, mail later) and each needs credentials, so a caller that knows one service would change every time a service is added. Plugins may not import other plugins (#534), and a send is a blocking network call that must not stall the event loop or surface an error to the code that asked.

## Decision

- `plugins.core.notify` owns one API, `notify.send(title, message, priority=None, tags=None)`, and returns the number of backends it handed the notification to. It is not required; a plugin that calls it loads it as a dependency.
- A backend registers a blocking `send(title, message, priority, tags)` with `notify.backend.register(owner_id, send)`, replacing the one that owner had. `notify.backend.unregister` and `notify.backend.list` complete the registry, and `ev_plugin_unloaded` drops an unloaded owner's backend. The command `#bp.core.notify.backends` lists them.
- Notify runs each backend in its own task with `asyncio.to_thread`. A backend that raises is logged as a WARNING with the owner and the exception text, without a traceback, and never raised to the caller; the other backends still run. With no backend registered, `notify.send` logs a WARNING and returns 0.
- Credentials are secret settings (ADR-0034). The ntfy plugin keeps its token and its topic (which is the only protection on a public server) in `secret=True` settings (#1148), sends the token only in the `Authorization` header, and its HTTP code (`src/bastproxy/libs/net/ntfy.py`) names the server host, never the URL path, and scrubs the token from any server text in an error message.
- The ntfy HTTP code refuses every redirect (301, 302, 303, 307, 308): a redirect would turn the publish into a request without the message and its success would be reported as a send. The error names the status and the host of the `Location` header, never its path, query or credentials, and nothing is sent to that address (#1147).
- `plugins.client.ntfy` is the first backend. Mail plugs in behind the same API.

## Rationale

One API keeps callers independent of the service, and a registry filled through APIs keeps plugins from importing each other. Threads owned by notify mean a slow server cannot hold up the proxy, and logging failures instead of raising means a notification never breaks the feature that sent it.

Rejected alternatives:

- Each caller imports a service plugin or library: callers change with every service and plugins would import plugins.
- One plugin that holds every service: every credential and dependency lives together, and a service cannot be loaded alone.
- Raising backend errors to the caller: a failed notification would break unrelated features, and the caller cannot act on it.

## Related Issues

- Issue #591: add mail and push notification plugins
- Issue #919: mask secret settings

## Related Documentation

- [Notifications](../notify.md)
- [ntfy](../client/ntfy.md)
- [ADR-0034](0034-the-plugins-plugin-serves-plugin-data-to-the-web-client-and-a-secret-setting-flag-keeps-values-out-of-it.md): the secret setting flag
- [ADR-0003](0003-plugins-declare-dependencies-as-plugin-dependencies-metadata.md): plugin dependencies
