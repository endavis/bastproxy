---
title: ntfy
description: Get phone notifications from the proxy by publishing to an ntfy topic
audience:
  - users
  - contributors
tags:
  - client
  - ntfy
  - notify
---

# ntfy

The `plugins.client.ntfy` plugin delivers [notifications](../notify.md) to an [ntfy](https://ntfy.sh) topic, which the ntfy phone app shows as a push notification. Any plugin that calls `notify.send` reaches it once it is loaded and a topic is set.

## I want to get phone notifications with ntfy

1. Install the ntfy app on your phone and subscribe to a topic name of your own.
2. Tell the proxy the topic:

```text
#bp.client.ntfy.set topic my-secret-topic-4821
```

3. Send a test notification:

```text
#bp.client.ntfy.test
```

The command answers `Sending a test notification to ntfy.sh ...`, then tells you `ntfy test notification sent` or the reason it failed, such as the HTTP status the server answered with.

On a public server such as ntfy.sh the topic name is the only protection: anyone who knows it can read what is sent and send to it. Pick a long name nobody can guess, or use a server that needs a token.

To use your own server or a token:

```text
#bp.client.ntfy.set server https://ntfy.example.com
#bp.client.ntfy.set token tk_yourtoken
```

## Settings

| Setting | Default | What it does |
| :--- | :--- | :--- |
| `server` | `https://ntfy.sh` | The ntfy server URL: http or https, with no user name or password. |
| `topic` | empty | The topic to publish to, 1 to 64 letters, digits, `-` or `_`. Nothing is sent until it is set. It is a secret setting, masked like `token`. |
| `token` | empty | An access token, sent as a Bearer header. It is masked as `********` in command output, the log files and the web client's settings view (which shows it as not viewable), and the `set` line you type is logged with the value masked. The proxy keeps it in the plugin's `settingvalues.txt` in your `BASTPROXY_HOME`, like the proxy passwords, so protect that directory. |
| `priority` | `3` | The priority of a notification that gives none, 1 (min) to 5 (max). |

`#bp.client.ntfy.set` shows `********` for the topic as well as the token, so keep a note of the topic you chose.

## Commands

| Command | What it does |
| :--- | :--- |
| `#bp.client.ntfy.test` | Send a test notification and report the result. |
| `#bp.client.ntfy.set NAME VALUE` | Change a setting. |

## Errors

A failed send is logged as a warning that names the server host, never the topic or the token. The test command shows the same text to you.

A server that answers with a redirect (HTTP 301, 302, 303, 307 or 308) is an error, and the redirect is not followed. The error names the status and the host the server pointed to. Set the `server` setting to the address the redirect leads to.

Related: [Notifications](../notify.md).
