---
title: "ADR-0030: Output links travel beside the text, never in it"
description: A plugin's output line carries its links in a tracked field beside the text, never in colour-code or ANSI markup, so MUD text can never become a link.
date: 2026-12-04
audience:
  - contributors
tags:
  - adr
---

# ADR-0030: Output links travel beside the text, never in it

## Status

Accepted

## Context

Links exist only in web views (span `link`, ADR-0028). A plugin that prints something actionable in a command reply or a `#bp` message, such as a room number, cannot let a web client user click it. The carrier has to survive the colour-code, ANSI and span path, and it must never let the MUD make a link: plugins put MUD-derived text (mob and room names) into their replies, and the MUD can send any bytes.

## Decision

- **Links travel out of band.** `bastproxy.libs.outputlink.link_line(...)` returns a `LinkedText`, a `str` subclass that also holds `links`, a tuple of `LinkAnchor` (the raw link text, the raw text after it, the `command` and the `args`). `NetworkDataLine.links` is a new tracked field, locked with the line. Only the web socket renderer (`output_payload`) reads it; Telnet, MXP, logs and the MUD get `line.line` unchanged.
- **Only the proxy makes links.** MUD bytes decode to a plain `str`, so they can never be a `LinkedText`. `NetworkDataLine.__init__` keeps the anchors only for an internal line, and `output_payload` honours `links` only when `line.internal`.
- **Placing a link in the final text.** An anchor is found counted from the end of the rendered line: the visible text of its tail, then of its link text. A preamble or indent in front does not matter. If the text at that spot is not the link text, the link is dropped and the text kept.
- **Same rules as view links.** `OutputLink` checks `command` and `args` with the new public `webview.validate_link`, so the limits are those of a view link.
- **Socket schema.** The `output` message's spans are `outputSpan`: a `span` that may also carry `link`. `reply` and `result` spans still refuse `link`. A click is a socket `call`, so session permissions and the view-only refusal apply.

## Rationale

A Python object cannot be forged from bytes, so an out-of-band carrier is safe against both MUD text and a plugin that forgets to escape. Counting from the end of the line keeps the link right when the preamble, the indent or colour conversion changes what comes before it, and a failed check costs only the link.

## Alternatives Considered

- **Colour-code markup** (`@[link:...]`). Rejected: plugins do not reliably call `colorcode.escape` on MUD text they put in a reply, so MUD text could imitate the markup.
- **ANSI / OSC 8 sequences.** Rejected: the MUD can send those bytes directly.
- **A sentinel or nonce marker in the text.** Rejected: the marker would sit in the text that logs and Telnet clients read, and a nonce that must stay secret across every plugin that handles the line is fragile.

## Consequences

- An f-string, `join`, slice or `format` of a `LinkedText` returns a plain `str`: the text stays and the link is lost. Only `+` with a `str` keeps the anchors, which is what keeps them through a command reply's indent.
- The replay buffer keeps only MUD lines (#931, ADR-0025), which never have links, so a replay holds none today. A payload with a `link` survives replay and the schema accepts it.
- MXP clients get the text as literal text; MXP links are #961.
- Links in a socket `call` `result` are not covered.

## Related Issues

- Issue #960: let plugin output carry links that a web client can click
- Issue #963: keep output links when a command's output is formatted. An end-to-end test (`tests/plugins/core/web/test_output_links_command_end_to_end.py`) runs a command that returns a `link_line` the way a client runs it, in the default and `simple_output` formats, and checks the web `output` payload. It fails without `LinkedText.__radd__`, which keeps the anchors through the output indent.
- Issue #961: MXP links for proxy output
- Issue #931: replay of buffered output lines

## Related Documentation

- [Web System: Output links](../claude/web_system.md#output-links-960)
- [Web server](../web-server.md)
- [Plugin developer guide: Linking text to a command](../plugin-developer-guide.md#linking-text-to-a-command)
- [`socket-v1.schema.json`](../../src/bastproxy/plugins/core/web/schema/socket-v1.schema.json)
- [ADR-0028](0028-data-providers-send-structured-views-that-core-checks-with-a-hand-written-validator.md): amended, output lines can carry links
