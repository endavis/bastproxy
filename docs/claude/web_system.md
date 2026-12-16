---
title: Web System
description: How a plugin publishes a page through the web plugin's web.page.add API
audience:
  - contributors
  - ai-agents
tags:
  - architecture
  - web
---

# Web System

The `plugins.core.web` plugin runs a GET-only HTTP server and stores pages for other plugins. Users read how to turn it on, its settings and its security model in [Web Server](../web-server.md); the design is in [ADR-0022](../decisions/0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md).

Issue #424 lands in three pull requests. This page covers the first two: one-off pages (`web.page.add`) and plugin routes behind a login session (`web.route.add`). Table pages come in the last one and will be added here.

## Publishing a page

```python
url = self.api("plugins.core.web:web.page.add")(self.plugin_id, "Record 12", lines)
if not url:
    return CommandResult(True, ["the web server is not enabled (#bp.core.web.set enabled true)"])
return CommandResult(True, [f"Record detail: {url}"])
```

`web.page.add(owner, title, lines) -> str`

| Argument | Meaning |
| :--- | :--- |
| `owner` | Your plugin id. |
| `title` | The page title. It is escaped. |
| `lines` | A list of lines or one string, with `@@` colour codes. |

- The result is the link, built from the `publicurl` setting, or from the bind address and port when it is empty.
- The result is `""` when the web server is not enabled. Check for it and say so; a dead link is worse than a message. Also check `libs.api:api.exists` for `plugins.core.web:web.page.add` when the web plugin may be absent, as record detail does.
- The link is the credential: its token is random and the page lasts an hour. At most 50 pages are held, and the oldest goes first. Do not put a link in a place that other people can read.
- Plugins never import the web plugin; they only call the API.

## What the page contains

The page is rendered once, when it is added. The text goes through `plugins.core.colors:colorcode.to.html`, which HTML-escapes the visible text, turns colour codes into `span` elements with inline colours and drops raw terminal escape sequences (see [colour system](colors_system.md)). The page therefore holds MUD text safely, and has no script. The response carries a strict Content-Security-Policy; see [Security model](../web-server.md#security-model-for-page-links).

## Serving a route

A one-off page is a link. A route is a page that a plugin serves for as long as it is loaded, at a fixed path under the plugin's own prefix. A browser needs a session to open it (see [Web Server](../web-server.md#sessions-and-login)).

```python
def _area_page(self, request) -> dict:
    area = request.query.get("area", "")
    return {"kind": "html", "title": f"Area {area}", "lines": self.area_lines(area)}

self.api("plugins.core.web:web.route.add")(self.plugin_id, "area", self._area_page, "Area map")
```

`web.route.add(owner, subpath, handler, title, columns=None, *, listed=True) -> str | None`

| Argument | Meaning |
| :--- | :--- |
| `owner` | Your plugin id. It must be the plugin that makes the call. |
| `subpath` | Lower case letters, digits, `_` and `-`, in segments separated by `/` (`^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$`), or `""` for the prefix itself. |
| `handler` | A function or coroutine function that takes a `Request` and returns a dict. |
| `title` | The text shown in the index at `/`. It is escaped. |
| `columns` | Optional. A list of dicts with `name`, `label`, `type` and an optional `long` that makes this a table route (see [Tables](#tables)). |
| `listed` | Optional, keyword only. `False` serves the route as usual (session, GET only) but leaves it out of the index at `/`. |

- **Listing.** List entry pages, not pages that need a parameter such as `?uid=`: register those with `listed=False` and reach them by links from other pages. An owner whose routes are all unlisted gets no heading in the index. Unlisted routes are still removed on unload and still counted by `#bp.core.web.status`.
- **URL derivation.** `plugins.` is dropped from the owner id and the dots become slashes. `plugins.aardwolf.mapper` with subpath `area` is served at `/aardwolf/mapper/area`; with `""` it is `/aardwolf/mapper`. An index route (`""`) is served at `/<prefix>` only: `/<prefix>/` answers 303 to `/<prefix>` (query string kept) once the session check passes, and 401 without a session; any other route with a trailing slash is a 404. A plugin cannot pick a path outside its own prefix. A prefix that starts with `p`, `login`, `static`, `ws`, `webclient` or `data` is reserved and refused, and so is a path that another plugin already serves.
- **Refusals.** The call logs an error and returns `None` when `owner` is not the calling plugin (`libs.api:caller.owner.get`), is not a valid plugin id, or the route table refuses the subpath or prefix. On success it returns the path.
- **Removal.** `web.route.remove(owner) -> int` removes a plugin's routes and returns how many. The web plugin also removes them when the plugin unloads (`ev_plugin_unloaded`), so a plugin only calls it to take routes down while it stays loaded. A reload of the web plugin itself keeps the routes, the sessions and the login tokens. A restart keeps the sessions too while `persistsessions` is on: `SessionStore` keys them by token hash, uses wall-clock expiries and saves them to `sessions.json` (0600, atomic) in the plugin data directory (`set_persistence`).
- **Methods.** GET only. A handler never sees a POST: it gets 405. The core web plugin alone takes a POST, at `POST /login` (the password form, see [Web server](../web-server.md#password-login)); a plugin cannot add one. A change of data would need CSRF protection of its own.
- **No import of the web plugin.** Plugins call the API; the handler returns a plain dict.

### The request

The handler receives a frozen dataclass, `Request`, which it only reads.

| Field | Meaning |
| :--- | :--- |
| `method` | Always `"GET"`. |
| `path` | The decoded url path. |
| `query` | The first value of each query key, as `dict[str, str]`. |
| `cookies` | The cookies, as `dict[str, str]`. |
| `subpath` | The `subpath` the route was registered with. |
| `table` | A validated `TableQuery` on a route registered with `columns`, otherwise `None`. |

The dataclass also has `form`, `client` and `tls`; they are filled only for the login form, and a plugin handler sees them empty.

A query value is untrusted text. A page that reads a database runs fixed, parameterised queries and binds the values; it never builds SQL from the request.

### The response kinds

The handler returns a dict with a `kind`:

| Kind | Keys | Served as |
| :--- | :--- | :--- |
| `html` | `title`, `lines` (a list of strings or one string) | `text/html`. The web plugin escapes the title, and escapes and colour-converts the lines through `colorcode.to.html`, as for a one-off page. |
| `table` | `title`, `rows` (a list of lists or tuples, one cell per column), `total` (the row count before paging), optional `lines` | `text/html`: the title, the lines, a filter form, the table and paging links. Cells go through `colorcode.to.html`. Only valid on a route with `columns`, else 500. |
| `error` | `status` (400 or 404), `message` | `text/html`: the status page with the message escaped. Any other `status` returns 500. A handler uses it for a missing parameter (400) or an unknown id (404). |
| `svg` | `svg` (a string holding the document) | `image/svg+xml`. |
| `json` | `data` | `application/json`, from `json.dumps(data, default=str)`. |

Anything else, or a dict with a missing key, returns 500 and is logged.

- **SVG escaping.** The web plugin serves the SVG string as it is. A handler that puts MUD text, a room name for example, into an SVG must escape it with `html.escape(text, quote=True)` first, or the text can inject markup.
- **Errors and time.** A handler runs under a 30 second timeout (`HANDLER_TIMEOUT`). A timeout returns 504. An exception returns 500 and is logged with its traceback; the response carries no detail.
- **Slow work.** A synchronous handler runs on the event loop, so it must be quick and it cannot be timed out. Slow work, such as drawing a large map or a big query, belongs in an async handler that takes a snapshot of the data on the loop and runs the work with `await asyncio.to_thread(fn, snapshot)`. Do not call an API from the thread: the API is not thread-safe. The colour conversion of an `html` result happens on the loop, after the handler returns.

```python
async def _map_page(self, request) -> dict:
    rooms = list(self.rooms.values())  # a snapshot, taken on the loop
    svg = await asyncio.to_thread(draw_svg, rooms)
    return {"kind": "svg", "svg": svg}
```

### Tables

A route registered with `columns` serves a table that the browser can sort, filter and page through GET parameters. It works without any script, at any size.

```python
COLUMNS = [
    {"name": "name", "label": "Name", "type": "text"},
    {"name": "level", "label": "Lvl", "long": "Level", "type": "int"},
]
self.api("plugins.core.web:web.route.add")(self.plugin_id, "mobs", self._mobs, "Mobs", COLUMNS)
```

- **Columns.** `name` matches `[a-z0-9_]+` and is unique in the table, `label` is the header text and `type` is `text`, `int` or `float`. `long` is optional text, the full name: the header shows it on a first line and the short `label` in brackets on a second, in smaller muted monospace (classes in the page stylesheet, one sort link); a column without `long` shows the label alone. They are checked when the route is added; an invalid declaration is refused like a bad subpath (error logged, `None` returned).
- **The query.** Before the handler runs, the web plugin parses the query into `request.table`, a frozen `TableQuery`: `sort` (a column name or `None`), `descending`, `filters` (column name to a `str`, `int` or `float` according to the column type), `page` (1 or more), `count` (rows per page) and `offset` (`(page - 1) * count`). The parameters are `sort`, `dir` (`asc` or `desc`), `f_<column>`, `page` and `count`; an empty value counts as not given, because a GET form sends every box. Other keys stay in `request.query`.
- **400.** An unknown `sort` or `f_` column, a `dir` other than `asc` or `desc`, a `page` that is not an integer from 1 to 10,000,000, a `count` outside 1 to 500 (default 50), an `int` or `float` filter that does not parse (a float must be finite, an int must fit in 64 bits) or a text filter over 200 characters returns 400, and the handler is not called.
- **The handler** returns `{"kind": "table", "title", "rows", "total"}` for the one page described by `request.table`, with `total` the count of all rows that match the filters. Each row has one cell per column; a row of another width returns 500.
- **Link cells.** A cell may be `{"text": str, "href": str}` instead of text. It is rendered as `<a href="...">text</a>`: the text goes through `colorcode.to.html` like any cell, so a plugin escapes MUD text with `colorcode.escape` first, and the href is html-escaped. This format is stable; build it only with these two keys. The href must be a same-origin absolute path: it starts with `/`, not `//`, and has no backslash, whitespace or control character. Anything else (`javascript:x`, `http://x`, `//host`), a missing key, an extra key or a non-string `text` makes the page return 500 and the error is logged. Percent-encode query values yourself (`urllib.parse.urlencode`). The browser script reads cells with `textContent`, so a link cell sorts and filters by its text.
- **SQL.** Filter values are untrusted. Bind them as parameters, and let a column name only choose a fixed fragment; never put request text in the SQL string.

```python
ORDER = {"name": "name", "level": "level"}  # column name -> fixed SQL
WHERE = {"name": "name LIKE ?", "level": "level = ?"}

def _mobs(self, request) -> dict:
    query = request.table
    where, args = [], []
    for name, value in query.filters.items():
        where.append(WHERE[name])
        args.append(f"%{value}%" if name == "name" else value)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    order = f" ORDER BY {ORDER[query.sort]} {'DESC' if query.descending else 'ASC'}" if query.sort else ""
    total = db.execute("SELECT COUNT(*) FROM mobs" + clause, args).fetchone()[0]
    rows = db.execute(
        "SELECT name, level FROM mobs" + clause + order + " LIMIT ? OFFSET ?",
        [*args, query.count, query.offset],
    ).fetchall()
    return {"kind": "table", "title": "Mobs", "rows": rows, "total": total}
```

- **The page.** Header cells are sort links that keep the filters and toggle `dir`; a GET form has one `f_<column>` box per column plus hidden `sort`, `dir` and `count`; previous and next links keep the state. `data-pages` is on the `<table>` and `data-type` on each `<th>`.
- **The script.** A table page loads `/static/table.js`, which the core web plugin serves; plugins cannot ship scripts. When `data-pages` is 1 the script sorts the rows in the browser and adds a filter row; with more pages it does nothing and the links and form do the work. No other page loads it.

## Data providers

A data provider is a route that also has a topic, so a plugin registers its data once and the web plugin serves it. It is stored in the same table as routes, keyed under `/data` (`DATA_SEGMENT`; `data` is a reserved segment, so a route can never start with it): the path rules, the owner check, the 401 and 404 handling, the handler timeout and the removal on unload are the same. See [ADR-0025](../decisions/0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md).

```python
self.api("plugins.core.web:web.provider.add")(
    self.plugin_id, "mobsleft", self._mobs_snapshot,
    columns=[{"name": "mob", "label": "Mob"}, {"name": "left", "label": "Left", "type": "int"}],
    kind="table", event="ev_aardwolf_cp_mobs_changed", title="Campaign mobs left",
    hints={"fields": [{"name": "mob", "label": "Mob"}], "open_on_change": True, "empty": "No campaign"},
)
```

`web.provider.add(owner, name, snapshot, columns=None, kind="json", event=None, title=None, hints=None) -> str | None`

| Argument | Meaning |
| :--- | :--- |
| `owner` | Your plugin id. It must be the plugin that makes the call. |
| `name` | A non-empty subpath, with the same rules as a route subpath. |
| `snapshot` | A sync or async function with no arguments that returns all the data as plain data. |
| `columns` | For `table` only, a list of dicts with `name`, `label` and `type`, optional `long` (the full name shown in the header), and optionally `colour: True` on a text column. `json` and `view` providers refuse columns. |
| `kind` | `json` (the default), `table` or `view` (see Views). |
| `event` | Optional. An event name that means the data changed. |
| `title` | Optional text. The page heading, the HTML `<title>` and the entry in the `/data/` index. It defaults to the topic. A value that is not text is refused. |
| `hints` | Optional dict of display hints for socket clients (see Display hints). Not a mapping, an unknown key or a wrong type refuses the provider. |

- **Topic and page.** The topic is the path without the leading `/`, with `.` for `/`. `plugins.aardwolf.cp` with `mobsleft` is the topic `aardwolf.cp.mobsleft`, served at `/data/aardwolf/cp/mobsleft`. `add` returns the topic.
- **json.** The page is the snapshot as JSON. **view.** The snapshot is a view (see Views); the page shows the view as JSON. **table.** The snapshot is every row (one cell per column, a cell may be a `{"text", "href"}` link); the web plugin filters, sorts and pages it for the request and escapes the cell text, so the snapshot returns plain MUD text. A bad table query is a 400, as for a table route.
- **Table snapshot mapping.** A `table` snapshot may return a mapping with keys from `rows`, `lines` and `unavailable` instead of a list. `lines` (a string or a list of strings) is shown above the table and is converted like a route page's lines. `unavailable` (a non-empty string) is shown in place of the table, after the lines; the page is still a 200 and `rows` may be left out. Without `unavailable`, `rows` is required. An unknown key or a wrong type is a `ValueError`: a 500 for the page and `snapshot_failed` over the socket. A plain list keeps today's behaviour. A `json` provider is never read this way.
- **Colour columns.** A column dict with `colour: True` (text columns only) leaves its cell text, or a link cell's text, unescaped, so colour codes in it are converted like a route page's. Other columns stay escaped, and no raw HTML is possible. A `colour` that is not a bool, or set on an int or float column, is refused.
- **Refusals.** The call logs an error and returns `None` for an owner that is not the caller, a bad name, kind or columns (including columns on a `json` or `view` provider), or a path another plugin serves. A provider is served at `/data/<plugin path>/<name>` (the topic leaves out `/data`), so it can share a name with a route of the same plugin; both are served, and `web.route.remove` drops both. Added in #877; before it a provider sat at the route path and a clash was refused. The same owner adding the same name again replaces the provider.
- **Socket and unavailable.** A table provider whose snapshot has `unavailable` sends `data: null` and a top-level `unavailable` string in its `snapshot` and `update` (the optional field is in `socket-v1.schema.json`, so `v` stays 1). Any other snapshot, and every `json` provider, sends `data` only, as before. Added in #876.
- **Display hints.** `hints` is sent to socket clients in `hello.topic_hints`, a mapping of topic to hints that lists only topics with hints or a `title` and is left out of `hello` when no provider has any. Core checks the form and passes the hints on; it never reads what they mean. The vocabulary is fixed: `title` (non-empty text; defaults to the `title` argument when that is set, and a provider with a `title` but no `hints` still sends `{"title": ...}`; an explicit hint title wins), `fields` (a list of `{name, label}` to show, where unlisted fields are hidden; with no `fields` every field is shown; the names are not checked against `columns`), `countdown` (a list of names of fields holding an end time in epoch seconds, which a client may show as time left), `open_on_change` (a bool, strictly: a suggestion that a client open the topic's window when its data changes) `open_on_first_view` (a bool, strictly: a suggestion that a client open the topic's window the first time the topic has data and never again on its own; "first" is the client's meaning, for example no stored state for that window yet, so a window the user closed stays closed, and core keeps no state and sends no marker; `open_on_change` and `open_on_first_view` cannot both be true, and `ValueError` is raised for that, though a `false` on either side is allowed; a client that does not know the key ignores it and opens nothing; added in #1101) and `empty` (non-empty text to show when the snapshot is empty or null). `RouteTable.add_provider` raises `ValueError` for anything else, so `web.provider.add` logs an error and returns `None`. The hints are stored as a normalized plain copy on `Provider.hints`; `RouteTable.topic_hints()` builds the mapping. They ride in `hello` so a client can open windows from `hello.topics` before it subscribes, and so they are not repeated in every `snapshot`. A provider added after a socket connected is announced to it in a `topics` message (hints included; see `TopicAnnouncer` under Client socket), which carries the same fields as `hello`. The optional field is in `socket-v1.schema.json`, so `v` stays 1; a client that validates messages against an older copy of the schema must update it. Added in #907.
- **Changed.** `web.provider.changed.raise(owner, name) -> bool` tells the listeners the data changed. It returns `False` and logs an error for a provider that is not the caller's or is unknown. The `event` argument does the same whenever that event is raised; the web plugin registers one handler per followed event and unregisters it when no provider follows it.
- **List.** `web.provider.list() -> list[str]` returns the sorted topics. The index at `/data/` lists the providers by owner (topic, kind, link; an empty list says so), behind the same session guard as `/`, and `/data` without the slash is a 404. The index at `/` lists only plain pages and links to `/data/`. `RouteTable.pages_by_owner()` and `providers_by_owner()` build the two lists. Also, `#bp.core.web.status` shows a `Providers` line next to `Routes` (which counts plain routes only), each provider as `topic (path)`.
- **Removal.** `web.route.remove(owner)` and the unload of the plugin remove its providers and their event registrations. A reload of the web plugin keeps the providers, and re-registers their events.
- **Listener interface.** Inside the web plugin, `ProviderListeners` (`add(listener)`, `remove(listener)`, `notify(topic)`) is held as `provider_listeners`. A listener is a function taking the topic. A listener that raises is logged and skipped. The client socket attaches here through `Subscriptions` (see Client socket). It is not saved on reload.

### Views

A `view` provider sends a structured view: a versioned tree of typed nodes with content and meaning only (spans, alignment, emphasis). The client owns layout, fonts and theme; there is no HTML or CSS. Topics, change events, snapshots and the socket schema are the same as for other providers, so the protocol stays `v` 1. The whole view is sent on each change, with no diffs. See [ADR-0028](../decisions/0028-data-providers-send-structured-views-that-core-checks-with-a-hand-written-validator.md).

- **Format v1.** The root is `{"v": 1, "type": "view", "body": [node, ...], "title"?, "badge"?, "header"?, "header_rows"?, "footer"?, "center"?, "follow_end"?, "menu"?}`; `header` and `footer` are lists of lines. `header_rows` is an optional whole number of 1 or more and needs `header` (an empty list counts): a client draws the header as a band exactly that many text rows tall, shown even when the header text is empty, with its text wrapped inside it and cut beyond the last row. A client that does not know the field ignores it, so it is additive within v1. `center` is an optional boolean: when true a client centres the body as one block, horizontally and vertically, in its window, and does not re-centre each line. A client that does not know the flag ignores it. An older core's closed validator would reject the key, so it is additive within v1. `follow_end` is an optional boolean: when true and the view updates while the reader was at the bottom, a client keeps the bottom in view; a reader scrolled up keeps their position. On a tabbed view it applies per tab, and the first render starts at the bottom. A client that does not know the flag ignores it, and an older core's closed validator would reject the key, so it is additive within v1. Core only sets and validates the flag; the client does the scrolling. A line is `{"spans": [...], "align"?: "left" | "center" | "right"}`. A span is the socket span (`text`, `fg`, `bg`, `bold`) plus optional `italic`, `underline`, `link` and `copy` (never both), `tooltip`, `countdown` and `format`; `text` holds no newline. Body nodes are `text`, `table`, `tabs` and `details`. Every object is closed (no extra keys). Within version 1 changes are additive: core refuses a node type it does not know, and a client skips one it does not know.
- **Text:** `{"type": "text", "lines": [line, ...]}`
- **Table:** `{"type": "table", "columns": [{"id", "header": [span...], "align"?, "width"?}], "rows": [{"type": "row", "cells": [[span...], ...]}], "header"?: row, "footer"?: row}`. A row has exactly one cell per column, and so do the header and footer rows. Column ids match `[a-z0-9_]+` and are unique; `width` is an integer from 1 to 1000.
- **Tabs:** `{"type": "tabs", "tabs": [{"type": "tab", "id", "label", "body": [node...]}], "selected"?}`. Tab ids match `[a-z0-9_-]+` and are unique within the tabs node. Tabs may nest. A `label` is non-empty text, or a non-empty list of spans with the same shape and checks as the spans of a line (colour, bold, links and so on), so a label can be coloured; anything that shows a label as plain text uses the spans' text joined. `selected` is an optional tab id that tells a client which tab to show; a client applies it when its value changes, so the user can click another tab in between. It must be the id of one of that node's tabs, and `validate_view` refuses it otherwise. JSON Schema cannot say "one of the ids in a sibling list", so `view-v1.schema.json` only types `selected` as a tab id string and the validator is the check. A client that does not know either field ignores `selected` and may show a span label as plain text; both are additive within v1, and views without them are unchanged. Clients should key a saved tab choice by tab `id`, not by label, since a label may change. `ViewBuilder.tabs(..., selected=)` sets it and `ViewBuilder.tab(id, label)` takes text or the result of `builder.spans`.
- **Details (#1020).** `{"type": "details", "summary": line, "body": [node...], "open"?: true | false}` is a collapsible section. `summary` is one line (the same object as an entry of a text node's `lines`) and is always shown. `body` holds nodes (text, table, tabs or details) and is shown when the section is expanded; it may be empty. `open` sets the initial state and defaults to false; `ViewBuilder` sends it only when true. A details node nests like tabs: its body is walked one level deeper, within `MAX_VIEW_DEPTH`. Links inside a details body get hints like any other. `ViewBuilder.details(summary, *body, open=False)` takes `summary` as text with `@` codes or a `line` result. The example is [`details.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/details.json). Additive within v1, so `VIEW_VERSION` stays 1 and a client that does not know the node skips it.
- **Tooltip (#1060).** A span may carry `tooltip`, hover text a client shows over the span. It is plain text of 1 to 1024 characters (`MAX_TOOLTIP_TEXT`, the size of a link `hint`); newlines are allowed and every other control character is refused, as for `copy`. Core sends it as given and it runs nothing. It may go with `link`, `copy` and `countdown`; a title badge span refuses it. On a span without a link the tooltip is the hover text. On a link span, core sends both `tooltip` and the link `hint`; the client combines them (for example the tooltip, then the command line under it). `hint` stays the command line the web plugin adds, so `view_with_hints` leaves `tooltip` untouched and adds `link.hint` beside it. A client that ignores `tooltip` shows the span as before. The `tooltip=` argument of `ViewBuilder.spans`, `line`, `text` and `countdown` sets it on every span built. The example is [`tooltip.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/tooltip.json). Additive within v1.
- **Copy (#1020).** A span may carry `copy`, the text a client puts on the clipboard when the span is clicked. It is plain text of 1 to 4096 characters (`MAX_COPY_TEXT`); newlines are allowed and every other control character (Unicode category Cc, such as tab, carriage return, NUL, ESC, DEL and the C1 range) is refused. A span has `link` or `copy`, never both: the validator refuses the pair and so does `ViewBuilder`. `copy` may go with `countdown`; a title badge span still refuses it. A copy runs nothing on the proxy, so a view-only session may use it. The `copy=` argument of `ViewBuilder.spans`, `line`, `text` and `countdown` sets it on every span built. The example is [`copy.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/copy.json). Additive within v1.
- **Links.** A span's `link` is `{"command": "...", "args"?: "..." | ["..."]}`, the `command` (1 to 256 characters) and `args` of a socket `call`. A client runs it through the socket, so session permissions apply and a view-only session is refused (`view_only`). Output lines can carry links too: see [Output links](#output-links-960). The web plugin adds `hint` inside each link (and next to `command` on each menu item that has one, inside submenus too) when it sends a view: the full command line a click runs, such as `#bp.test.cookbook.greet Ann`, for a client to show on hover. It is built by `outputlink.link_hint`, the same code MXP `<send href>` uses, with the current command prefix. It is single-line text of 1 to 1024 characters; none is sent when no line can be built. Plugins and `ViewBuilder` never set it, and one a plugin supplies is replaced. Provider snapshots and the HTTP `/data` page carry no hint. Added in #976; additive within v1.
- **Menu.** The root may carry `menu`, a list of up to 32 items a client adds to that window's menu. An item is `{"label": "...", "command": "...", "args"?: "..." | ["..."], "checked"?: true | false}`: `label` is single-line text of 1 to 64 characters, `command` and `args` follow the link rules (the `command` and `args` of a socket `call`), and `checked` shows the item as a toggle. A click runs a socket `call`, so session permissions apply and a view-only session is refused (`view_only`); there is no new server path. An empty list is valid and clears earlier items. The menu travels with the view, so a plugin changes its items or a `checked` state by sending a new view. This is why it is not a display hint: hints are sent once per provider, and a toggle's state changes with the data. Additive within v1, so `VIEW_VERSION` stays 1. `command` is optional: an item without it is display-only, shown with its label and any `checked` mark, and a click runs nothing; `args` without `command` is refused (`menu[i].args`, and `ViewBuilder.menu_item` raises `ViewError`). A client from before bastproxy-webclient#109 does not expect an item without a command. `ViewBuilder.menu_item(label, command=None, args=None, checked=None)` returns one item and `ViewBuilder.view(..., menu=[...])` sets the menu. The example is [`menu.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/menu.json). A menu item may be a submenu (#1068): `{"label": "...", "items": [item, ...]}`, a label and 1 to 31 leaf items (the same shape as above, without `items`), one level deep. A submenu has no `command`, `args`, `hint` or `checked` (refused at `menu[i].<key>`), and an inner `items` is an unknown key (`menu[i].items[j]`). The cap of 32 counts every item, a submenu entry and each of its items alike; the schema bounds one submenu (`maxItems` 31) but cannot count the total, so `validate_view` checks it, as it does a tab `selected`. `ViewBuilder.menu_item(label, items=[...])` builds one. A client older than #1068 sees an entry without a command and shows it as a display-only item. Additive within v1. The example is [`submenu.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/submenu.json). Added in #958; display-only items in #969; submenus in #1068.
- **Prompt (#1069).** A link (a span `link`, or a link on a proxy-made output line) or a menu leaf item may carry `prompt`, a list of 1 to 4 fields `{"name": "...", "label": "...", "placeholder"?: "...", "default"?: "...", "required"?: true | false}`. `name` (1 to 64 characters) identifies the field and is never sent; `label`, `placeholder` and `default` are single-line text of 1 to 128 characters; `required` defaults to true. Names are unique within a prompt, and a required field may not follow an optional one (the schema cannot express either, so `validate_view` checks them; refused at `...prompt[i].name` and `...prompt[i].required`). A menu item with `prompt` needs a `command` (`menu[i].prompt`), and a submenu entry may not carry one (`menu[i].prompt`), while a leaf item inside a submenu may. On a click a client asks for the fields (for example in a small dialog) and then runs the command. **How the typed values reach the command is positional, not by name:** `args` is a text or a list of text that the socket `call` joins with `shlex.join` into one command line, so there is nothing to merge by name. The client appends each typed value, in field order, as a separate list element after the fixed `args`; a text `args` counts as one element and a missing `args` as an empty list. A blank optional field is allowed only after every filled field, and trailing blanks are dropped, so the values stay in their positions. Cancel runs nothing. Give a prompted item list `args` (`["chat"]`, not `"chat"`), so the typed values stay separate arguments. For example, fixed `args` `["chat"]` and the typed values `Ann` and `5` run `chat Ann 5`, and `Ann Lee` is quoted as one value. The values go through the normal socket `call`, so session permissions apply, and the command validates them as it does any argument. `hint` is unchanged: it stays the fixed command line, without the typed values. A client that ignores `prompt` runs the item without the typed values, so the command's own usage or error shows. `ViewBuilder.prompt_field(name, label, *, placeholder=None, default=None, required=True, choices=None, default_selected_tab=False)` makes a field (`required` is sent only when false), and `ViewBuilder.link(command, args, prompt)` and `ViewBuilder.menu_item(label, command, args, prompt=[...])` take the list. The example is [`prompt.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/prompt.json). The MXP `<send>` element of an output link is the same with or without a prompt. Additive within v1.
- **Prompt choices (#1073).** A prompt field may carry `choices`, 1 to 64 entries `{"value": "...", "label": "..."}`, each a single-line text of 1 to 128 characters, values unique. A client shows the field as a list of the labels and sends the chosen value, as one `args` element like any typed value; a `default`, when given, must be one of the values (refused at `...choices[j].value` for a duplicate and at `...default`). The command still validates what it receives, because a client may ignore `choices` and show a text box. `default_selected_tab: true` (it needs `choices`, refused at `...default_selected_tab` otherwise, and `false` without `choices` is refused too) asks the client to preselect the choice whose value equals the `id` of the tab the window is showing, else `default`; the proxy does not track the tab. It is accepted on view span links and menu leaf items and refused on a proxy-made output-line link, which has no shown tab. The socket schema's `promptField` lists `choices` but not `default_selected_tab`. The validator does not check that the view has tabs. `ViewBuilder.prompt_field(..., choices=[(value, label), ...], default_selected_tab=True)` builds them (`default_selected_tab` without `choices` raises `ViewError`). Additive within v1.
- **Prompt default from a choice (#1077).** A choice may carry `fill`, single-line text of 0 to 128 characters (empty allowed, meaning "start blank"; refused at `...choices[j].fill` when it is not text, is longer or has a line break). A text field may carry `default_from`, the `name` (one line, 1 to 64 characters) of an earlier field of the same prompt that has `choices`. The client puts the chosen choice's `fill`, else its `label`, in the field when the dialog opens and on each change of the choice, until the user edits the field. `default_from` is refused at `...default_from` when used with `default`, on a field with `choices` (this covers naming itself), or when it does not name an earlier `choices` field (the schema cannot see that last case, so the validator checks it). Unlike `default_selected_tab`, both keys are allowed on a proxy-made output-line link, since they depend only on data inside the same prompt. The socket schema's `promptField` and `promptChoice` list them. `ViewBuilder.prompt_field(..., choices=[(value, label, fill), ...], default_from="tab")` builds them (a choice tuple may omit `fill`; `default_from` with `default` or `choices` raises `ViewError`). **Client support:** a client from before bastproxy-webclient#186 (PR #189) ignores a field key it does not know, so a field with `default_from` shows as an empty text box without the prefill. If it is also from before bastproxy-webclient#188 (PR #190), it refuses a choice with a key it does not know and drops the whole menu item or link, so an item whose choices carry `fill` shows no item at all; since #188 it ignores unknown choice keys. A plugin should send `fill` and `default_from` only to a client that supports them (#186). Core accepts them in v1 and sends them as given, and a view without them is unchanged.
- **Prompt multi-select (#1086).** A field with `choices` may set `"multiple": true` (sent only when true; refused without `choices`, even `false`, at `...multiple`). It must be the last field of the prompt, may not carry `default_selected_tab`, and needs a `default` or a `default_from` (`default: []` satisfies it). `default` is then a list of 0 to 256 unique one-line entries of 1 to 128 characters, each a value of the field's own choices (text is refused, and a list `default` without `multiple` is refused); `default_from` is allowed together with `choices` here only, and names an earlier field whose choices carry a list `fill` (0 to 256 unique entries, each a choice value of the multi field; a text `fill` on that source and a list `fill` that feeds a text field or no multi field are refused). A choice with no `fill` starts the field unticked. A multi field takes up to `MAX_PROMPT_MULTI_CHOICES` = 256 choices; single dropdowns, including the source dropdown, keep 64. The client appends the ticked values as separate `args` elements after the earlier fields' values, in `choices` order, so the args hold the fixed args, up to 3 single values, then up to 256 ticked values (the socket `call` `args` has no `maxItems`). `required` (default true) means at least one tick; with `required: false` ticking nothing appends nothing. Allowed on output-line links. The schema checks shapes and limits; the validator checks that the field is last, that entries are choice values and the fill relations. **View size:** a worst case of 64 tabs with 256-entry fills and 256 choices measured 244,209 (asserted by `test_the_options_size_table` in `tests/libs/test_webview.py`; re-measured 2026-12-16 (#1098)) of the 262,144 `MAX_VIEW_BYTES` (compact JSON, channel names of 11 characters), and 64 tabs with 100 fills and 100 choices measured 91,835; the view's own body is not counted, and a view over the limit is refused and logged. **Older clients:** one from before multi-select support (bastproxy-webclient#202) cannot parse a list `default`, a list `fill` or more than 64 choices, so it skips the whole menu item (console warning) or leaves a span's text without its link; it never runs the wrong command, but the user does not see the item. A bare `multiple` would show as one dropdown and send one value, which is why core refuses it. A plugin sends multi fields only to supporting clients. `ViewBuilder.prompt_field(..., multiple=True, default=[...])` builds them; the `prompt.json` example shows both forms.
- **Prompt option list per choice (#1098).** A choice of the field a `multiple` field names in `default_from` (the source) may carry `options`: a list of 0 to 256 unique single-line texts of 1 to 128 characters, each a `choices` value of the multi field. While that choice is picked the client lists only the multi field's `choices` that appear in `options`, in `choices` order (the order of `options` does not matter) and still sends the ticked args in `choices` order. Absent means the whole list, as today; present and empty means list nothing, so with `required: true` the user cannot submit for that choice (use `required: false`). A choice with no `fill` starts unticked. It is allowed only where a list `fill` is: on a choice of a source that feeds a `multiple` field and no text field; it is refused on a plain dropdown, on a source that also feeds a text field and on the multi field's own choices, and every list `fill` entry of the choice must be in its `options`. The schema checks the shape only; the validator checks the values and where it is allowed. `ViewBuilder.prompt_field` takes a fourth choice element, `(value, label, fill_or_None, options)`; a `None` fill is sent as no `fill`, and a 2- or 3-tuple builds what it always did. Additive within v1. **Size** (compact JSON, 11-character values, raw view dicts, limit `MAX_VIEW_BYTES` 262,144; measured by the construction of the #1086 worst-case test, 64 tabs):
- **Prompt colour field (#1102).** A field may set `"kind": "colour"` (the only kind; `PROMPT_FIELD_KINDS`, builder `prompt_field(kind="colour")`). Its value is one foreground `@` colour code: a letter of `krgybmcwDRGYBMCW` or `@x` and three digits `000` to `255` (`PROMPT_COLOUR_RE`; background codes are refused). The client offers the named colours and the 256 palette and sends the code unchanged if untouched. It is always required (`required: false` fails at `...required`), needs a `default` colour code or `default_from`, and is refused with `choices`, `multiple` or `default_selected_tab` (at `...kind`); a bad `default` fails at `...default`. With `default_from` every source choice needs a `fill` that is a colour code (checked by the validator only). A client without support shows a text box prefilled with the code and the item is kept; the command still validates its argument. A client that picks colours is tracked in bastproxy-webclient#220.

  | Case | Bytes |
  | :--- | ---: |
  | 256 fill, no options, 256 choices (the #1086 worst case) | 244,209 (fits) |
  | 256 fill, 256 options, 256 choices | 474,353 (refused by `MAX_VIEW_BYTES`) |
  | no fill, 256 options, 256 choices | 244,401 (fits) |
  | 128 fill, 128 options, 256 choices | 244,977 (fits) |
  | 51 fill, 51 options, 51 choices | 97,563 (fits) |
  | 51 fill, 51 options, 256 choices | 106,993 (fits) |

  **Client support:** the web client (webclient 0bc3a08) ignores unknown choice keys when it parses choices (bastproxy-webclient#188, PR #190), and a client from before multi-select support (#202) already drops any item with a multi field. A #202 client without bastproxy-webclient#216 lists the full list and ticks `fill`, which is valid because `fill` is within `options` within `choices`; the command must accept any choice value.
- **Badge.** The root may carry `badge`, a list of colour-only spans (`text`, `fg`, `bg`, `bold`; no link, italic, underline, countdown or format) a client shows at the right of the window's title bar, for a state that matters at a glance. An empty list or a missing field means no badge, and a client removes one it showed earlier when a later view has none. `ViewBuilder.view(..., badge="@RNOEXP")` converts `@` codes to spans and sends no field for `None` or empty text. Additive within v1, so `VIEW_VERSION` stays 1 and older clients ignore it. The example is [`badge.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/badge.json). Added in #969.
- **Countdowns.** A span may carry `countdown`, an end time in epoch seconds (an integer or a float from 0 to 253402300799, which is 9999-12-31T23:59:59Z), and an optional `format`, one of `auto` (the default), `mm:ss` or `h:mm:ss`; `format` needs `countdown`. A client shows the time left in place of the span's `text`, ticking locally, and shows `text` once the time has passed. `auto` is `m:ss` under an hour and `h:mm:ss` from an hour; `mm:ss` is total minutes with at least two digits; `h:mm:ss` always shows hours. The range check also refuses negatives, infinities and a huge integer; NaN is refused by the validator only, as the schema cannot say it. `ViewBuilder.countdown(end, text="", *, format=None, bold=None, italic=False, underline=False, link=None)` returns one such span; `text` must convert to a single span. The example is [`countdown.json` in the examples](../../src/bastproxy/plugins/core/web/schema/views/countdown.json). Added in #924.
- **No data.** A view provider that returns `None` has no data: it is not validated and goes out as `data` null on the socket and JSON null on the `/data` page. Any other invalid value is still refused. Added in #926.
- **Examples.** A text view, a table, tabs, and header and footer lines (colours are 256-colour indexes):

```json
{"v": 1, "type": "view", "body": [{"type": "text", "lines": [{"spans": [{"text": "Hello", "fg": 10, "bg": null, "bold": false}]}]}]}
```

```json
{"v": 1, "type": "view", "body": [{"type": "table",
  "columns": [{"id": "name", "header": [{"text": "Name", "fg": null, "bg": null, "bold": true}]},
              {"id": "left", "header": [{"text": "Left", "fg": null, "bg": null, "bold": true}], "align": "right", "width": 8}],
  "rows": [{"type": "row", "cells": [[{"text": "Orc", "fg": null, "bg": null, "bold": false}],
                                     [{"text": "5", "fg": null, "bg": null, "bold": false}]]}]}]}
```

```json
{"v": 1, "type": "view", "body": [{"type": "tabs", "tabs": [
  {"type": "tab", "id": "one", "label": "One", "body": []},
  {"type": "tab", "id": "two", "label": "Two", "body": []}]}]}
```

```json
{"v": 1, "type": "view", "body": [],
 "header": [{"spans": [{"text": "Status", "fg": null, "bg": null, "bold": true}], "align": "center"}],
 "footer": [{"spans": [{"text": "Updated now", "fg": null, "bg": null, "bold": false}], "align": "right"}]}
```

- **Plugin tabs.** `web.plugins.get` sends a `tabs` node: core's API tab, then the tabs a plugin adds with `plugins.web.plugins:tab.add` and removes with `tab.remove`; see [Plugin tabs](../web/plugins.md#plugin-tabs). Added in #1019.
- **I want to show a section the user opens on demand.** Use `details`; the summary stays visible and the body appears on a click:

```python
b.details("@CServer status", b.text("Uptime: 3 days", "Clients: 2"), open=True)
```

- **I want the user to copy a value with one click.** Put `copy` on the span; a click puts that text on the clipboard:

```python
b.text("localhost:9999", copy="localhost:9999")
b.text("Sample config", copy="host = localhost\nport = 9999")
```

- **I want hover text on a column header or a row.** Put `tooltip` on the span; a client shows it on mouseover:

```python
b.text("Kills", tooltip="Mobs killed since the last reset")
```

- **Building a view.** `bastproxy.libs.webview.ViewBuilder` takes a converter from text with `@` colour codes to spans and returns plain, checked view data. It lives in `libs` so any plugin can import it; the converter is passed in, so `libs` knows nothing about colour codes.

```python
from bastproxy.libs.webview import ViewBuilder

def _view(self) -> dict[str, Any]:
    b = ViewBuilder(self.api("plugins.core.colors:colorcode.to.spans"))
    columns = [b.column("name", "@CName"), b.column("left", "@CLeft", align="right")]
    rows = [b.row("@Rorc", "5"), b.row("@Gelf", "2")]
    return b.view(
        b.tabs(b.tab("mobs", "Mobs", b.table(columns, rows)),
               b.tab("help", "Help", b.text("Kill them all.", link=b.link("help", "kill")))),
        title="Campaign", footer=["@wupdated now"],
    )
```

  Return that from the provider's snapshot. `text(*lines)` splits each argument at newlines and converts each line; `link`, `bold`, `italic` and `underline` apply to every span. `view()` checks the result and raises `ViewError`; so does `table()` for a row with the wrong cell count.
- **Limits and refusal.** `validate_view` also refuses a view nested more than `MAX_VIEW_DEPTH` (24) levels, with more than `MAX_VIEW_NODES` (20000) objects or more than `MAX_VIEW_BYTES` (262144, compact UTF-8 JSON). The check runs each time a view is sent: a subscribe or an update over the socket, and a `/data` page. An invalid view is logged against its topic and owner, with the reason and the location (for example `body[2].rows[5].cells: 3 cells for 4 columns`), and is never sent. The socket gets `snapshot_failed` (a failed subscribe is not followed) and the page is a 500.
- **Hints.** `hints` stay allowed on a view provider, and `title`, `open_on_change` and `open_on_first_view` still apply. They suit simple field providers; a view carries its own layout, including its window menu items (`menu`), which can change with the data. `columns` are refused.
- **Tab selection (#1066).** The client reports the tab the user opens with the `tab_selected` socket message (`topic`, `tab`). `webview.tab_ids(view)` lists the tab ids of a view in any tabs node, nested ones too, and `Subscriptions` keeps the set for the last view it sent for each view topic (`tabs_for(topic)`, set on `subscribe` and each update; a failed snapshot keeps the previous set; `removed()` and `close()` drop it). `TabSelections` checks a report: bad shape is `bad_message`, a topic that is not a followed `view` provider is `unknown_topic`, a tab not in the last view is `unknown_tab`; there is no reply on success. It then raises the global event `ev_plugins.core.web_tab_selected` with `owner`, `name`, `topic`, `tab`, `client_id`, `connection` and `view_only`; a provider registers for it and ignores other views' `owner` and `name`. The event is global because a tab click is rare and a per-view event would need an `event.add` per provider. A tab id that appears in two tabs nodes of one view cannot be told apart: give nested tabs distinct ids. Core does not merge clients, so each raise names its client. See the cookbook example [I want to know which tab the user opened in my view](../plugin-cookbook.md#i-want-to-know-which-tab-the-user-opened-in-my-view).
- **`/data` page.** It shows the view JSON after the same check. Rendering a view as HTML is #922.
- **Schema and examples.** [`view-v1.schema.json`](../../src/bastproxy/plugins/core/web/schema/view-v1.schema.json) and the example views in [`schema/views/`](../../src/bastproxy/plugins/core/web/schema/views/) ship in the package; the web client vendors both from a release tag and renders the same examples. The schema cannot express one cell per column, unique ids or the limits; the validator does. Tests check that every example, the builder's output and a list of invalid views agree between the schema and the validator. `jsonschema` is a dev dependency used by those tests only.

### Output links (#960)

A plugin can put a link in a line of proxy output (a command reply, a `#bp` message), so a web client shows the text as clickable and runs a command on a click. `bastproxy.libs.outputlink` is MUD-agnostic.

- **Making one.** `link_line("Go to ", OutputLink("room 12", "x.goto", ["12"]))` returns a `LinkedText`: a `str` with the line's text plus `links`, a tuple of `LinkAnchor`. `OutputLink` checks `command`, `args` and the optional `prompt` (#1069, a list of `ViewBuilder.prompt_field` results that makes a web client ask for input and append the typed values to `args`; see [Views](#views)) with `webview.validate_link`, the rules and limits of a view span link (`MAX_LINK_COMMAND` 256), and refuses empty text or text with a line break. See the [plugin developer guide](../plugin-developer-guide.md#linking-text-to-a-command) and the [cookbook](../plugin-cookbook.md#i-want-to-make-output-a-web-client-can-click).
- **Carrier.** The links travel beside the text, never in it: `NetworkDataLine.links`, one of the tracked fields, locked with the line. Colour-code or ANSI/OSC 8 markup was rejected because the MUD can send those bytes and plugins put MUD-derived text in their replies. What the MUD sends is decoded to a plain `str`, so it can never be a `LinkedText`. `NetworkDataLine.__init__` keeps the anchors only for an internal line, and `output_payload` honours `links` only when `line.internal`, so a MUD line never gets a link, whatever it holds. See [ADR-0030](../decisions/0030-output-links-travel-beside-the-text-never-in-it.md).
- **What keeps the anchors.** `"  " + linked` and `linked + "!"` return a `LinkedText`; this is how a command reply keeps them through the indent (#963: an end-to-end test covers the default and `simple_output` formats). An f-string, `str.format`, `%`, `join`, slice, `strip`, `ljust`, `center`, `replace`, `splitlines`, `colorcode.to.ansicode` (on text with colour codes) or `string.center.colored` returns a plain `str`: the text stays and the link is lost.
- **Rendering.** `output_payload` (web socket) and `mxp.render_for_client` (MXP clients, #961) read `links`. Other Telnet clients, logs and the MUD get `line.line` unchanged. `place_links` places each anchor counted from the end of the rendered line, with the raw text of the link and of what follows it (its tail) turned into visible text (colour codes to ANSI to spans for the web, with the CSI codes removed for MXP), so a preamble or indent in front does not matter; `apply_links` then puts the links on the spans. When the text at that spot is not the link text, the link is dropped and the text stays. The `output` span (`outputSpan` in the socket schema) may then carry `link`; `reply` and `result` spans still refuse it.
- **Replay.** The replay buffer keeps only MUD lines (#931), which never have links, so a replay holds none today. A payload with a `link` survives `replay_messages` and the schema accepts it.
- **MXP (#961).** An MXP client gets a proxy-made line with links as one secure line: `ESC[1z`, the text with every visible character entity-escaped (`&`, `<`, `>`, `"`; mode escapes already removed, ANSI codes kept), `<send href="E" hint="E">` and `</send>` around each link, then `ESC[2z` right after the last `</send>` and the rest of the line locked. The href is `<prefix>.<name>` (the command given bare, as `#bp.x` or as `plugins.x` is normalized; prefix from `plugins.core.commands:command.prefix.get`), text args appended, list args joined with `shlex.join`. A click arrives as typed input, so a link is left as plain text when its href holds a control character, `|`, the configured command separator, `&` or `%{`. When no link can be placed or allowed, the line gets the usual locked rendering. `mxp.py` stays MUD-agnostic: `escape_text`, `href_allowed` and `send_line` are pure and only the adapter reads `line.api`. A MUD line never gets a link.
- **Limits.** Links in a socket `call` `result` are not part of this.

## Client socket

`src/bastproxy/plugins/core/web/libs/_ws.py` holds the socket code and `WebServer._answer` hands a `GET /ws` upgrade to it, after `WebApp.check_upgrade` has checked the session cookie (401) and the `Origin` (403). The handshake and framing are `websockets.server.ServerProtocol` (sans-I/O) over the reader and writer the server already owns; see [Web server](../web-server.md#client-socket) for the wire format, limits and close codes.

- **`SocketConnection`** has a bounded send queue (`send(message)` is synchronous and returns False when it cannot queue) and three tasks: a reader, a sender and a keepalive. `close(code, reason)` starts the close handshake and aborts the connection after `CLOSE_TIMEOUT`. `run` ends with `_log_close()`, one line saying who closed the socket (proxy, browser or a drop without a close frame), with code, reason and open time; `client_id` (set by `SocketClients.opened`) names the client in it.
- **`SocketHub`** (`WebServer.sockets`) tracks the open sockets and holds the handlers of client message types. `register(type, handler)` and `unregister(type)` are the hook for later work; a handler takes `(connection, message)`, may be sync or async, and runs under the handler timeout. A handler that raises is logged and the client gets an `internal` error. `close_all(code, reason)` closes every socket; `connections()` returns a copy of the open sockets.
- **`Subscriptions`** (`src/bastproxy/plugins/core/web/libs/_subscribe.py`, held as `subscriptions`) registers the `subscribe` and `unsubscribe` handlers on the hub and a listener on `provider_listeners`. A socket's followed topics are `SocketConnection.subscriptions`; `Subscriptions` keeps only a trailing timer per topic (`DEBOUNCE`, 0.1 s) and the flush tasks. `changed(topic)` returns at once when nobody follows the topic. A flush runs the provider's `snapshot` (stored on `Provider.snapshot`, run by `run_snapshot`, also used by the HTTP handler) under the handler timeout and sends `update` to the sockets that follow. `RouteTable.topics()` is the sorted topic list used by `hello` and `web.provider.list`; `provider_for_topic(topic)` finds the route at `/data/` plus the topic with `.` as `/`. `removed(topics)` is called by `_remove_routes` (plugin unload and `web.route.remove`) and sends `topic_removed`. It looks up `self.routes` lazily because the table is replaced on reload, is not saved on reload and is closed by the close-server hook. See [Web server](../web-server.md#client-socket) for the messages.
- **`TopicAnnouncer`** (same file, held as `topic_announcer`) sends `{"v":1,"type":"topics",...}` to every socket when a provider is added (`web.provider.add` returned a topic) or removed (`_remove_routes` held providers). `changed()` returns at once when closed, when one is already pending or when no socket is connected; else it schedules one send with `loop.call_soon`, so a burst in one loop turn sends one message, built once. `topic_fields(routes, packages)` builds `topics`, `topic_hints` and `packages` for both `hello` and `topics`; `package_list` is the failure-tolerant package lookup moved from `WebApp`. A package-only change is not announced. It looks up `self.routes` lazily, is not saved on reload and is closed by the close-server hook. A followed client gets `topic_removed` before `topics`. Added in #1047.
- **Plugin package versions.** `hello.proxy` and the optional `hello.packages` come from `src/bastproxy/libs/packageversion.py`. `proxy_version()` gives the proxy's version and `package_entries(names)` the `{name, version, url?}` records. When a package runs from a git checkout (its `__init__.py` is tracked by the repository), the version is worked out from git in the hatch-vcs form: `X.Y.Z` on a tag, `X.Y.(Z+1).devN+g<9 hex>` past one, `.dYYYYMMDD` added when a tracked file in the package directory has changed; with no tags the base is `0.0.0` and N is the commit count. Only plain release tags (optional `v` or `d`, digits and dots) are understood. Anywhere else, or when `git` is missing, fails or takes over 2 s, the package's `__version__` is used. Git runs with list arguments in the package directory, without `GIT_DIR`-style variables, and at most once per package per process (cached by resolved directory). The loader lists the packages through the API `libs.plugins.loader:package.version.list` (installed packages and user packages imported under their own name; not bundled plugins; only loaded ones; `__version__` must be a non-empty string up to 100 characters, `__title__` up to 100, `__url__` an `https` link up to 300, else dropped) and warms the cache at the end of `plugin.load`. The web plugin passes that API to `WebApp(packages=...)`; `hello` adds `packages` only when the list is non-empty, and a failing lookup is logged and the field left out. `socket-v1.schema.json` has `$defs.package`; the `https` rule for `url` is applied by the proxy, not the schema. MUD-facing uses of `bastproxy.__version__` (GMCP, MTTS) are unchanged. Added in #970.
- **Open and close listeners.** `SocketHub.add_listener(opened, closed)` and `remove_listener` register a pair of functions taking the connection. `SocketConnection.run` calls `hub.opened(connection)` after it queued `hello`, so `hello` stays the first message, and `hub.closed(connection)` once its tasks ended. A listener that raises is logged and skipped.
- **`view_only` and `send_wait`.** `SocketConnection.view_only` is set from the session (`SessionStore.is_view_only`) when the socket is created. `hello` carries it as the required boolean `view_only` (`WebServer.hello(connection_id, view_only=False)`; `_socket` passes the session's value through a lambda, so `_ws.py` is unchanged), so a client can hide write actions instead of probing. `protocol` stays 1 (#956). `send_wait(message)` is the awaitable `send` for output: it waits while the send queue holds `OUTPUT_SHARE` (`SEND_QUEUE_LIMIT // 2`) messages, so a burst of MUD output does not trip the 256-message close, and returns False once the socket is closed.
- **`SocketClients` and `SocketClient`** (`src/bastproxy/plugins/core/web/libs/_proxyclient.py`, held as `socket_clients`) register the `input` and `cols` handlers and a hub listener. `opened` makes a `SocketClient` for the socket, registers it with the clients plugin and starts its writer task; `closed` removes it. `SocketClients(hub, buffer=None)` also takes a lazy getter for the plugin's `OutputBuffer` (`_proxyclient.py`, a deque of rendered `output` payloads, `output_payload(api, line)` builds one). `opened` snapshots it after the client is logged in and the writer sends it first as `replay` messages built by `replay_messages` (at most `MAX_MESSAGE`, 64 KiB, each; a larger payload alone), skipping queued lines the snapshot already has. The plugin feeds the buffer from `ev_to_client_data_read` (`_eventcb_buffer_output`) only while `enabled`, and only for MUD output (`line.frommud and line.is_io and line.send`) — internal lines are often sent to one client and `can_send_to_client` hides them from view-only clients, so replaying them would leak one client's command output to others (issue #931 narrowed to MUD output). The `replaylines` setting (default 5000, 0 to 20000) sizes it at load and on change; `output_buffer` is in `attributes_to_save_on_reload`. Replay is display only: no line, record or event is created. The behaviour is described in [Data flow](data_flow.md#socket-clients-844-adr-0025). Resume (#940): `WebServer._socket` passes the `resume` query value to `SocketConnection.resume` (None when absent). `opened` validates it against `RECORD_ID` (32 lowercase hex), sets `SocketClient.resuming` before the client is registered, and fills the replay from `OutputBuffer.after(record)` (the payloads after that record, or None when it is gone); `SocketClient.resumed` (None, True or False) makes `write` put `resumed` on the first `replay` message, sending an empty one when needed. `_proxy.py` reads `resuming` from the client returned by `client.get` (with `getattr`, no plugin import) to skip the setup block and the login notice. The plugin has its own `uninitialize` hook (priority 11, after `_phook_close_server`) that calls `SocketClients.close()`. It is not saved on reload.
- **`Calls`** (`src/bastproxy/plugins/core/web/libs/_call.py`, held as `command_calls`) registers the `call` handler on the hub. It checks `id` (string up to 64 characters or an integer), `command` and `args` (string or list of strings, joined with `shlex.join`), refuses a socket whose `view_only` is true (the `SocketConnection.view_only` field, set from a `#bp.core.web.viewlogin` session), runs the injected runner under `CALL_TIMEOUT` (25 s, below the hub's `HANDLER_TIMEOUT`) and answers `result`, with `reason: "timeout"` when the runner is too slow. The plugin passes `_run_call` (the `command.run.structured` api) as the runner and `_spans` (`colorcode.to.spans`) as the converter; each line of the reply becomes a list of spans. A runner exception goes to the hub, which answers `internal`. Closed by the close-server hook. See [Web server](../web-server.md#client-socket) for the messages.
- **`Requests` and `RequestTable`** (`src/bastproxy/plugins/core/web/libs/_request.py`, held as `socket_requests` and `requests`) register the `request` handler on the hub. See [Socket requests](#socket-requests). `requests` is in `attributes_to_save_on_reload`; the new `uninitialize` hook `_phook_close_requests` (priority 12) closes `socket_requests`.
- **`Pings`** (`src/bastproxy/plugins/core/web/libs/_ping.py`, held as `socket_pings`) registers the `ping` handler on the hub and answers each valid ping with a `pong` carrying the same `id` (ids are checked with `valid_id` from `_call.py`; it lives in its own module because `_call.py` imports `_ws`). Each connection has a token bucket held in a `WeakKeyDictionary`: `PING_BURST` (5) pings at once, then one per `PING_REFILL` (1.0) second; a ping over the limit is dropped with no reply and one debug log per connection. The clock is injected (`clock=time.monotonic`). It is not saved on reload; the `uninitialize` hook `_phook_close_pings` (priority 13) closes it. Added in #1090.
- **`TabSelections`** (`src/bastproxy/plugins/core/web/libs/_tabselect.py`, held as `tab_selections`) registers the `tab_selected` handler on the hub, checks the report against `Subscriptions.tabs_for` and calls `WebPlugin._raise_tab_selected`, which raises `ev_plugins.core.web_tab_selected`. It is closed in `_phook_close_server`. See Views, Tab selection (#1066).
- The constants (`MAX_MESSAGE`, `SEND_QUEUE_LIMIT`, `OUTPUT_SHARE`, `PING_INTERVAL`, `PING_TIMEOUT`, `CLOSE_TIMEOUT`, `READ_CHUNK`) are module level in `_ws.py`.

## Socket requests

A plugin adds named requests that a web client makes over the client socket, without core knowing the payloads. Core has one message pair, `request` and `response` (see [Web server](../web-server.md#client-socket)); the plugin brings the names and handlers.

```python
add = self.api("plugins.core.web:web.request.add")
add(self.plugin_id, "save", self._request_save, view_only=False)
```

- **`web.request.add(owner, name, handler, *, view_only=False)`** returns the full name, or None (and logs an error) when it is refused. `owner` must be the calling plugin. `name` matches `^[a-z0-9][a-z0-9_-]*$`. The full name is the owner path with dots in front of `name` (`plugins.web.layouts` adding `save` gives `web.layouts.save`; `RouteTable.prefix_for` builds the path) and is at most `MAX_REQUEST_NAME` (128) characters, which is the `maxLength` of `requestName` in the schema. Adding a name the same owner already has replaces it; a name another owner has raises `ValueError`, which `_refuse` logs.
- **`web.request.remove(owner)`** removes every request of a plugin and returns how many there were. A separate `ev_plugin_unloaded` handler (`_eventcb_plugin_unloaded_requests`) calls it when a plugin unloads.
- **The handler** is sync or async and takes `(data, context)`: `data` is the object of the message (empty when left out) and `context` is `{"view_only": bool, "connection": str}`. It returns `{"ok": True, "data": ...}` or `{"ok": False, "code": ..., "message": ...}`. Core validates the envelope and the view-only rule and never reads the payload. `Requests` runs the handler under `REQUEST_TIMEOUT` (25 s, below the hub's `HANDLER_TIMEOUT`).
- **Refusals** are `error` messages with `for: "request"` and the request `id`: `bad_message` (bad `id`, `name` or `data`; without an `id` when the id itself is bad), `unknown_request` and `view_only` (the request was added without `view_only=True` and the session is view-only). A handler that raises, returns anything else or times out becomes a `response` with `ok` false and the core code `error` or `timeout`; the exception is logged and its text is not sent.
- **Not raw hub registration.** `SocketHub.register` stays core's: it hands a handler the `SocketConnection` and would add message types outside the closed schema. A request is one schema message whose payload stays opaque.

The first feature plugin that uses it is [`plugins.web.layouts`](../web/layouts.md); [`plugins.web.plugins`](../web/plugins.md) adds `list`, `get` and `set` for plugin data and one `json` provider, `web.plugins.state`, pushed with `web.provider.changed.raise` ([ADR-0034](../decisions/0034-the-plugins-plugin-serves-plugin-data-to-the-web-client-and-a-secret-setting-flag-keeps-values-out-of-it.md)). [ADR-0029](../decisions/0029-plugins-add-named-socket-requests-through-webrequestadd.md) records the decision.

## Where a new web feature goes

[ADR-0027](../decisions/0027-optional-web-features-live-in-pluginsweb-and-reach-the-server-through-pluginscoreweb-apis.md) splits the web code in two:

- **`plugins.core.web`** keeps the server, authentication, sessions, routes, data providers and the client socket. Change it only for something the server itself does. Its plugin ID and settings stay as they are.
- **`plugins.web`** (`src/bastproxy/plugins/web/`) is a bundled package for optional web features such as saved layouts, plugin information for the web client, or editors. Each feature is its own plugin, `plugins.web.<feature>`, with the usual plugin layout, so it can be loaded and unloaded alone. Tests go in `tests/plugins/web/`.

A feature plugin reaches the server only through the `plugins.core.web` APIs (`web.page.add`, `web.route.add`, `web.provider.add`, `web.request.add`), declared as a dependency like any plugin API. It never imports `plugins.core.web`. The package is found by the directory scan of `bastproxy/plugins`; it needs no `bastproxy.plugins` entry point (that group is for installed third-party packages). A server feature that several features need is added to `plugins.core.web` as an API first. The first feature plugin is [`plugins.web.layouts`](../web/layouts.md), followed by [`plugins.web.plugins`](../web/plugins.md). The loader reserves a user plugin package named `web` from the first bundled `plugins.web` plugin on. `plugins.core.web` loads the non-dev `plugins.web` plugins itself while `clientdir` is set (#1016): a callback on `ev_plugins.core.events_all_events_registered` at priority 0, before the plugin manager's priority 1 pass that loads the `pluginstoload` plugins. It skips ids in `pluginstoload`, which the plugin manager loads itself; `POST_STARTUP_EVENT` is too late because by then the plugin manager has already raised the plugin loaded events. At runtime, `ev_{plugin_id}_var_clientdir_modified` loads them only when the old value was empty and the new one is not, and never while `api.startup` is true. Core finds them by package through the loader APIs and never imports `plugins.web`.

## Lifecycle

- `#bp.core.web.logout` also closes every socket with 4001.
- The web plugin starts its listener in a queued task (`libs.asynch:task.add`), so connections do not inherit the context of the command or event that started it.
- When the plugin unloads, it closes the listener, closes the open sockets with 1001 and aborts the other open connections before the base unload hook raises `ev_plugin_unloaded`.
- When the web plugin is reloaded, the stored pages, routes (and data providers), sessions and login tokens carry over (`attributes_to_save_on_reload`), so links and sessions keep working. The classes of these stores live in a module with `CANRELOAD = False`, so their identity survives the reload.
