---
title: "ADR-0028: Data providers send structured views that core checks with a hand-written validator"
description: A data provider of kind view sends a versioned tree of typed nodes that core checks with a hand-written validator, while jsonschema stays a dev dependency.
date: 2026-12-01
audience:
  - contributors
tags:
  - adr
---

# ADR-0028: Data providers send structured views that core checks with a hand-written validator

## Status

Accepted

## Context

A data provider sends plain data: `json` as it is, `table` as rows that a client lays out. A plugin that wants a window with tabs, text and tables of its own design (the quest window in bastproxy-aardwolf is the first) has no way to say so, and the web client would need one component per window. The format has to be neutral: core stays MUD-agnostic, and the client owns layout, fonts and theme.

## Decision

- **A new provider kind, `view`**, beside `json` and `table`. Topics, change events, snapshots, `hello` and the socket schema do not change, so the protocol stays `v` 1. The whole view is sent on each change (no diffs), as for other providers.
- **Format v1:** a tree of typed nodes, `{"v": 1, "type": "view", "body": [...], "title"?, "header"?, "header_rows"?, "footer"?, "center"?, "follow_end"?, "menu"?}`. Content and meaning only: spans (the socket span plus optional `italic`, `underline` and `link`), line alignment, and the nodes `text`, `table` (columns with id, header, alignment and optional width; rows of cells; optional header and footer rows) and `tabs` (a tab label is text or spans, and a tabs node may carry `selected`, the id of the tab to show; the validator checks that it names a tab, which the JSON schema cannot express, #1043). No HTML and no CSS. Every object is closed. Within a version changes are additive: core refuses a node type it does not know, and a client skips one it does not know.
- **Links** carry the `command` and `args` of a socket `call`. A click goes through the socket `call`, so session permissions and the view-only refusal apply with no new server code.
- **Builder and validator in `bastproxy.libs.webview`**, not in the web plugin: plugins never import plugins, and `libs/` is importable by both. `ViewBuilder` takes the colour converter by injection (as `argp.py` takes its tokenizer); a plugin passes `self.api("plugins.core.colors:colorcode.to.spans")`, so `libs` knows nothing about colour codes. `validate_view` is hand-written and also enforces limits: nesting depth 24, 20000 objects, 262144 bytes. These are design choices, not measurements.
- **Checked at send time**, for the socket (`snapshot` and `update`) and for the `/data` page. A view that fails is logged against its provider and its owner without a traceback and never sent: the socket gets `snapshot_failed`, the page a 500. A failed subscribe is not followed.
- **Contract for clients:** [`view-v1.schema.json`](../../src/bastproxy/plugins/core/web/schema/view-v1.schema.json) (JSON Schema draft 2020-12) and example views in `schema/views/`. The web client (bastproxy-webclient#46) vendors both from a release tag and renders the same examples in its tests. The schema cannot say one cell per column, unique ids or the limits; the validator does.
- **`jsonschema` is a dev dependency only.** Tests check that every example and the builder's output pass the schema, that the schema's constants equal the code, and that a list of invalid views fails both the schema and the validator, so the two cannot drift.
- **Hints and views.** `hints` stay allowed on a view provider (`title`, `open_on_change` and the others still apply); hints suit simple field providers, while a view carries its own layout. `columns` are refused for a view.
- **Countdowns (#924).** A span may carry `countdown` (an end time in epoch seconds, 0 to 253402300799) and an optional `format` (`auto`, `mm:ss` or `h:mm:ss`; it needs `countdown`). The client shows the time left in place of `text`, ticking locally, and shows `text` after the end. This is additive, so `v` stays 1; the validator, the schema and a builder helper carry it, and the schema cannot refuse NaN, which the validator does.
- **Window menu (#958).** The root may carry `menu`, up to 32 items `{"label", "command", "args"?, "checked"?}` that a client adds to that window's menu. `command` and `args` follow the link rules and a click is a socket `call`, so no new server path and the view-only refusal applies. It is additive, so `v` stays 1. The menu is in the view, not in the provider's display hints, because hints are sent once per provider while a toggle's `checked` state changes with the data. An empty list is valid and clears earlier items. The validator, the schema and `ViewBuilder.menu_item` carry it. A menu item's `command` is optional (#969): without it the item is display-only, and `args` without `command` is refused.
- **Submenus (#1068).** A menu item may carry `items`, 1 to 31 leaf items, instead of a command: a submenu one level deep. The cap of 32 counts every item; the schema bounds one submenu and the validator checks the total. Additive, so `v` stays 1; an older client shows the entry as a display-only item.
- **Prompts (#1069).** A link or a menu leaf item may carry `prompt`, 1 to 4 input fields a client asks for before it runs the command. The typed values are appended by position, as separate elements after the fixed `args` (they are joined into one command line, so there is no merge by name). Additive, so `v` stays 1; a client that ignores it runs the item without the values. See [Views](../claude/web_system.md#views).
- **Prompt choices (#1073).** A prompt field may carry `choices` (1 to 64 `{value, label}` entries, values unique, a `default` among them) and `default_selected_tab` (needs `choices`; refused on output-line links). The validator checks uniqueness and default-in-values, which the schema cannot express; additive within v1.
- **Prompt default from a choice (#1077).** A choice may carry `fill` (0 to 128 characters) and a text field `default_from`, the name of an earlier `choices` field; the client starts the field on the chosen choice's `fill`, else its label. Not with `default` or `choices`; allowed on output-line links. The validator checks that the name is an earlier `choices` field, which the schema cannot express. Core accepts them in v1, but a client from before bastproxy-webclient#186 shows a `default_from` field as an empty text box (it ignores unknown field keys), and one also from before bastproxy-webclient#188 drops a whole menu item or link whose choices carry `fill` (it refused unknown choice keys). A plugin should use them only with a client that supports them (bastproxy-webclient#186).
- **Prompt multi-select (#1086).** A field with `choices` may set `multiple: true`: the last field only, up to 256 choices (`MAX_PROMPT_MULTI_CHOICES`; single dropdowns keep 64), with a list `default` of choice values or a `default_from` whose source choices carry list `fill`s. The client appends each ticked value as a separate arg; `required` means at least one tick. Measured headroom (compact JSON, 64 tabs with list fills): 100 fills and 100 choices is 91,835 bytes, 256 and 256 is 244,209 (asserted by `test_the_options_size_table`; re-measured 2026-12-16 (#1098)) of `MAX_VIEW_BYTES` 262,144, before the view's own body. A client without support skips the whole item. Additive within v1; see [Views](../claude/web_system.md#views).
- **Prompt option list per choice (#1098).** A source choice of a multiple field's `default_from` may carry `options`, 0 to 256 of that field's choice values: the client lists only those while the choice is picked (absent: all). Allowed only where a list `fill` is; every `fill` entry must be in `options`. The validator checks the values; the schema checks the shape. Additive within v1. Size and client support: [Views](../claude/web_system.md#views).
- **Prompt colour field (#1102).** A prompt field may set `kind: colour`: one foreground `@` colour code, always required, with a `default` or `default_from` and no choices; additive within v1. See [Views](../claude/web_system.md#views).
- **Menu window actions (#1103).** A menu leaf item may carry `window_action` and `window_value` instead of a command: the client acts on that window itself, with no call and no session permission. The vocabulary and its checker (`window_action_problem`) live in `src/bastproxy/libs/webview.py`, shared with the `web.window.action.send` message. The item may not carry `command`, `args`, `hint`, `prompt` or `checked`, and a submenu entry may not carry either key. Additive within v1; an older client shows the item as display-only. See [Views](../claude/web_system.md#views).
- **Title badge (#969).** The root may carry `badge`, a list of colour-only spans a client shows in the title bar; empty or missing means none. Additive, so `v` stays 1.
- **Output links (#960).** A line of proxy output can carry links with the same `command` and `args` rules (`webview.validate_link`), beside its text and never in it. See [ADR-0030](0030-output-links-travel-beside-the-text-never-in-it.md).
- **Span tooltip (#1060).** A span may carry `tooltip`, hover text of 1 to 1024 characters with no control character but newline. Core sends it as given; on a link span the client combines it with the link `hint`, which stays the command line. Additive, so `v` stays 1; the validator, the schema, the `tooltip=` arguments of `ViewBuilder` and the `tooltip.json` example carry it.
- **Tab selection (#1066).** Views flow to the client only, so the client reports the tab the user opens with one `tab_selected` message (`topic`, `tab`). Core checks the topic is a followed view and the tab is in the last view it sent, then raises one global event, `ev_plugins.core.web_tab_selected`, naming the view's provider and the client. Protocol `v` stays 1 and the view format is unchanged; see [Web system](../claude/web_system.md#views).
- **Details and copy (#1020).** A body node `details` (`summary` line, `body` nodes, optional `open`) is a collapsible section, and a span may carry `copy`, plain text of 1 to 4096 characters with no control character but newline, that a client puts on the clipboard on a click. A span has `link` or `copy`, never both. A copy runs nothing on the proxy, so view-only sessions may use it. Both are additive, so `v` stays 1; the validator, the schema, `ViewBuilder.details` and the `copy=` arguments carry them, and the examples include both.
- **`/data` pages** show the view JSON after the same check. HTML rendering of a view is #922.

## Rationale

A tree of typed nodes lets a client render any plugin's window with a fixed set of components, and lets the format grow by adding node types. Content-only nodes keep layout in the client, where the theme is. Reusing the socket `call` for links reuses its permission checks.

Validating at send time keeps a bad view from reaching a client, and the log names the provider that built it. Running `jsonschema` at send time was measured by the repo owner with a draft schema (text and table nodes), `jsonschema` 4.26.0 and a precompiled validator:

| View | Size | `validate` | `json.dumps` |
|---|---|---|---|
| 5 text lines, 5 rows | <1 KiB | 0.67 ms | 0.007 ms |
| 50 rows | 4 KiB | 3.41 ms | 0.031 ms |
| 500 rows | 36 KiB | 31.04 ms | 0.279 ms |

The schema compiles in 5.89 ms, once. Validation runs on the event loop, and runtime use would add `jsonschema` and its four dependencies, including the compiled `rpds-py`, to every install.

The hand-written check was measured on the same host as the implementation. Each view has n text lines and n rows of 4 cells, so it is larger than the owner's views; the time is `validate_view` alone, which includes the size check. The throwaway script was run from the worktree and deleted afterwards:

```python
import json, timeit
from bastproxy.libs.webview import ViewBuilder, validate_view

def conv(t): return [{"text": t, "fg": 2, "bg": None, "bold": False}]
b = ViewBuilder(conv)
for n in (5, 50, 500):
    cols = [b.column("name", "Name"), b.column("lvl", "Level", align="right"), b.column("area", "Area"), b.column("note", "Note")]
    rows = [b.row(f"mob {i}", str(i), "some area", "a short note") for i in range(n)]
    v = b.view(b.text(*[f"line {i}" for i in range(n)]), b.table(cols, rows), title="t")
    size = len(json.dumps(v, separators=(",", ":")).encode())
    runs = 200 if n < 500 else 50
    t = timeit.timeit(lambda: validate_view(v), number=runs) / runs * 1000
    print(f"{n} text lines + {n} rows: {size/1024:.1f} KiB, validate_view {t:.3f} ms")
```

```text
$ BASTPROXY_HOME=$PWD/tmp/bh uv run python tmp/agents/claude/bench-917.py
5 text lines + 5 rows: 1.8 KiB, validate_view 0.071 ms
50 text lines + 50 rows: 14.6 KiB, validate_view 0.561 ms
500 text lines + 500 rows: 143.6 KiB, validate_view 5.320 ms
```

## Alternatives Considered

- **`jsonschema` at send time (a runtime dependency).** Rejected: about 31 ms on the event loop for a 36 KiB view and five more installed packages, one of them compiled, for a check the hand-written validator makes in 5.3 ms on a 143.6 KiB view (measured above).
- **One web client component per window.** Rejected: every new window would need a client release, and core would carry knowledge of each plugin's data.
- **HTML or CSS from the plugin.** Rejected: the client owns layout and theme, and HTML needs escaping and sanitizing on every path.
- **Diffs instead of whole views.** Rejected for now: no other provider sends diffs, and a view is small next to its limits.

## Consequences

- A plugin gets structured windows with one builder call; clients need one renderer for all of them.
- The validator and the schema are two descriptions of one format. The parity tests are the guard; a format change edits both.
- A view above the limits is refused, so a plugin with a very large table uses a `table` provider.

- A `None` snapshot means no data: it is not validated and is sent as null. The validator itself still refuses `None`.

## Related Issues

- Issue #917: data providers can send structured views with tabs, text and tables
- Issue #922: render a view on the `/data` page
- Issue #924: views can show a live countdown
- Issue #958: a view can add items to its web client window menu
- Issue #969: a view can show a title-bar badge and display-only menu items
- Issue #926: a view provider's None snapshot is sent as no data
- Issue #960: output lines can carry links
- Issue #1020: views can hold collapsible details and a copy action
- Issue #1060: a view span can carry hover text
- Issue #1066: a web client tells the view provider which tab the user selected
- Issue #1068: a view menu item can hold a submenu
- Issue #1069: a view link or menu item can prompt for input before it runs
- Issue #1073: a prompt field can offer choices and preselect the shown tab
- Issue #1077: a prompt text field can start on the value picked in an earlier dropdown
- Issue #1086: a prompt field can pick several choices at once
- Issue #1098: a prompt dropdown choice can pick which choices a dependent multi-select lists
- Issue #1102: a prompt field can be a colour picker
- Issue #1103: a view menu item can act on its own window with `window_action`

## Related Documentation

- [Web System: Views](../claude/web_system.md#views)
- [Web server](../web-server.md)
- [`view-v1.schema.json`](../../src/bastproxy/plugins/core/web/schema/view-v1.schema.json)
- [ADR-0025](0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md): amended, a provider may be of kind `view`
