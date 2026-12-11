---
title: Notifications
description: How plugins send a notification through notify.send, and how a backend such as ntfy registers to deliver it
audience:
  - users
  - contributors
tags:
  - notify
  - plugins
---

# Notifications

The `plugins.core.notify` plugin routes a notification to every backend that registered with it. A plugin that wants to tell you something calls one API and never knows which service delivers it. The first backend is [ntfy](client/ntfy.md); mail follows later behind the same API.

## Send a notification

```python
handed = self.api("plugins.core.notify:notify.send")(
    "Quest done", "The quest is complete", priority=4, tags=["tada"]
)
```

- `title` and `message` are text.
- `priority` is 1 (min) to 5 (max), or None to let each backend use its own default. Anything else is logged as a warning and treated as None.
- `tags` is a list of words. Anything that is not text, or is empty, is dropped.
- The return value is the number of backends the notification was handed to. With no backend registered it is 0 and a warning is logged.

The call returns at once. Each backend runs in its own worker thread, so a slow server cannot hold up the proxy. A backend that fails is logged as a warning, without a traceback and without its credentials, and the error never reaches the caller. The text of the message is never logged above debug level.

A plugin that calls `notify.send` lists `plugins.core.notify` in its `PLUGIN_DEPENDENCIES`.

## Write a backend

A backend registers a blocking function and unregisters when it unloads (the registration is also dropped when its plugin unloads).

```python
self.api("plugins.core.notify:backend.register")(self.plugin_id, self._send)

def _send(self, title: str, message: str, priority: int | None, tags: list[str]) -> None:
    ...  # raise to report a failure; notify logs it
```

| API | What it does |
| :--- | :--- |
| `notify.send(title, message, priority=None, tags=None)` | Hand a notification to every backend. |
| `notify.backend.register(owner_id, send)` | Register a backend, replacing the one the owner had. |
| `notify.backend.unregister(owner_id)` | Remove the backend of an owner. |
| `notify.backend.list()` | The plugin ids that have a backend. |

## Command

| Command | What it does |
| :--- | :--- |
| `#bp.core.notify.backends` | List the plugins that deliver notifications. |

Related: [ntfy](client/ntfy.md) and [ADR-0037](decisions/0037-plugins-send-notifications-through-notifysend-and-backends-register-with-pluginscorenotify.md).
