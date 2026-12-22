---
title: "ADR-0025: The web plugin serves pages and a client WebSocket from one listener, with shared sessions and data providers"
description: The web plugin keeps one listener for pages and a client WebSocket, shares sessions, and serves registered data providers as pages and live topics.
date: 2026-11-27
audience:
  - contributors
tags:
  - adr
---

# ADR-0025: The web plugin serves pages and a client WebSocket from one listener, with shared sessions and data providers

## Status

Accepted

## Context

The proxy already parses everything a graphical client needs: MUD output as records, and plugin state such as the campaign mobs left, the current room and the statistics. Telnet clients get only text and GMCP, so a graphical client has to parse both again. The repo admin wants a browser client, in its own repository, with a main window, a mapper and movable panes for quests, campaigns and stats. It should talk to the proxy directly.

ADR-0022 built the web plugin: a GET-only HTTP server on `asyncio.start_server`, one-time token links, session-gated plugin routes and server-rendered tables. Its standard-library rule was decided for GET-only pages. It does not cover a long-lived browser connection.

Open-source web MUD clients (MUDPortal, oiMUD, Mudslinger and others) all parse telnet and GMCP in the browser. Their UI could be reused but their protocol layer could not, so the client will be a new TypeScript project. This ADR covers the proxy side.

## Decision

- **One listener, two transports.** The web plugin keeps one port, one `asyncio.start_server`, the same loopback-or-TLS rule, the same certificate reload and the same connection limits. A GET with `Upgrade: websocket` on the socket path goes to the WebSocket side. Every other request takes the ADR-0022 path unchanged.
- **WebSocket handling by the `websockets` library, sans-I/O.** The web plugin reads the upgrade request itself and checks the session and the Origin. It then drives `websockets.server.ServerProtocol` (`receive_data`, `data_to_send`, `events_received`) over the stream it already owns. The library does the RFC 6455 work: masking, fragments, control frames, UTF-8 checks, close codes and the `max_size` limit. Adding the dependency is the repo admin's decision and goes through the add-dependency skill.
- **One session store.** The `bpsession` cookie from `#bp.core.web.login` admits both pages and the socket. The upgrade also requires an `Origin` matching `publicurl`, or the listener's own origin when `publicurl` is unset. This blocks cross-site WebSocket hijacking, which `SameSite=Strict` alone does not cover. `#bp.core.web.logout` ends sessions and closes their sockets. The proxy password is still never sent over HTTP.
- **Data providers: a plugin registers once and both transports serve it.** `web.provider.add(owner, name, snapshot, columns=None, kind="json", event=None)`:
  - The name comes from the owner, the way route paths do. `plugins.aardwolf.cp` with `mobsleft` is the topic `aardwolf.cp.mobsleft` and the page `/data/aardwolf/cp/mobsleft`. Providers are served under `/data` (a reserved segment) so a provider and a route of one name never collide; the topic does not include `data` (#877).
  - `snapshot()` returns plain data (rows, or a JSON-safe dict), because plugins do not import plugins.
  - `event` names the event that means the data changed. A plugin can instead call `web.provider.changed.raise(owner, name)`.
  - HTTP renders the snapshot with the existing kinds (`table`, `json`). A route handler stays possible for pages that are not providers.
  - The owner check, the reserved names and the removal on `ev_plugin_unloaded` are shared with routes.
- **Colour as spans.** `colorcode.to.spans(text)` builds on `colorcode.to.tokens` (ADR-0008) and returns `[{"text", "fg", "bg", "bold"}]`, with `fg` and `bg` a 256-colour index or null and a `"\n"` span between lines. `ansicode.to.spans(text)` does the same for ANSI text, such as MUD output. `colorcode.to.html` becomes spans to escaped HTML. Pages and the client then cannot disagree about colour, and escaping stays in one place. The browser never parses ANSI or `@` codes.
- **The socket protocol is JSON text frames with a version.** Every message is `{"v": 1, "type": ...}`.
  - Server to client: `hello` (protocol version, proxy version, a connection id and the provider topics; the session id stays HttpOnly and is never sent), `output` (one line as spans, with `prompt` and one `record` string, the line's id), `replay` (recent MUD output, a list of `output` messages sent once after connecting), `snapshot` and `update` (topic, data), `result` (call id, status, reply), `error`.
  - Client to server: `input` (text for the to-MUD pipeline, one line per text line), `cols` (the window width and height, like telnet NAWS), `subscribe` and `unsubscribe` (topic), `call` (id, command, arguments).
  - An unknown `type` gets an `error`, never a disconnect. A message with another `v` gets an `error` with code `version`. A client that needs a newer `v` closes with a message.
- **Socket limits and close codes.** A message is at most 64 KiB (close 1009), the send queue holds 256 messages (close 1008), binary frames are refused (close 1003), and a text frame that is not UTF-8 closes with 1007. The output queue of a socket holds 5000 lines and one more closes it with 1008 (reason `output queue full`). The proxy pings every 20 seconds and closes with 1011 after 40 seconds of silence. A logout, or a session that is no longer valid, closes with 4001. A shutdown or unload closes with 1001. Connections are limited in three ways (issue #1149): a connection whose request is not complete counts toward at most 8 for its address (the login limiter's bucket, so an IPv6 /64 is one address), every connection that is not an established client socket counts toward at most 32 from accept until it closes, and established client sockets are counted apart, at most 32. A connection over a limit is closed at once; a socket upgrade over the socket limit is answered 503.
- **A web client is a proxy client.** Each socket is registered through `plugins.core.clients` like a telnet client. It receives the MUD output stream after the same per-client steps, and its `input` goes through the same to-MUD pipeline. View-only is honoured: `#bp.core.web.viewlogin` gives a link that starts a view-only session, every socket of that session is view-only, and its `input` is answered with `error` code `view_only`. It appears in the clients list with its type, `websocket`.
- **Command calls with structured replies.** `call` runs a `#bp` command through `command.run.structured` and returns its reply as data in `result`. A command adds data to its reply with `command.reply.data.set`. A view-only session's `call` is answered with `error` code `view_only`. The socket does not need to parse command text.
- **The client bundle is served by the proxy.** A `clientdir` setting points at the built client. Files under it are served at `/webclient/`, behind the session. Only successful file responses there carry the ADR-0022 policy plus `connect-src 'self'` and `font-src 'self'`. Every other page keeps the ADR-0022 CSP, where `default-src 'none'` already blocks connections. Plugins still cannot ship scripts.
- **Pages stay scriptless.** Live data goes to the client. Existing pages keep server rendering and `table.js` only.

## Changes during implementation

Accepted in issue #869, after all its parts merged. The text above was corrected to match the code:

- Issue #845: `call` runs `#bp` commands only, through `command.run.structured`. The proposal also allowed APIs a plugin exposes; none was built. A view-only session's `call` is refused, like its `input`.
- Issue #841: `ansicode.to.spans` was added for MUD output, beside `colorcode.to.spans`.
- Issue #843: `hello` also lists the provider topics.
- Issue #842: a text frame that is not UTF-8 closes with 1007, and a message with another `v` gets an `error`.
- Issue #876: a table provider may carry a `title`, return a mapping of `rows`, `lines` and `unavailable`, and mark text columns `colour`. An unavailable table sends `data` null and an `unavailable` string in `snapshot` and `update`; the field is optional, so protocol `v` stays 1.
- Issue #907: a provider may pass `hints` from a fixed vocabulary (`title`, `fields`, `countdown`, `open_on_change`, `empty`). They reach socket clients in an optional `hello.topic_hints` (topic to hints, left out when empty), so `v` stays 1.
- Issue #1101: a sixth hint, `open_on_first_view` (a strict bool), suggests that a client open a topic's window the first time the topic has data and never again on its own. Core keeps no state; "first" is the client's meaning. It is refused together with `open_on_change` true. `v` stays 1.
- Issue #870: spans are exactly `{text, fg, bg, bold}`, `output` carries one `record`, and the output queue closes with 1008. These were corrected with the schema.
- Issue #931: a socket first gets the recent MUD output in `replay` messages (server to client, `{v, type, lines}`, each line an `output` message, at most 64 KiB per message), then its live output. The buffer holds the newest `replaylines` (default 5000) lines of MUD output only (`line.frommud and line.is_io`), fed from `ev_to_client_data_read` while the server is enabled. It is narrower than the issue's wording ("the `output` messages it sends"): internal lines such as command replies are often sent to one client and hidden from view-only clients, so replaying them to everyone would leak one client's command output. The new message type is optional for a client to handle, so `v` stays 1.
- Issue #917: a provider may be of kind `view`: a versioned tree of typed nodes (text, table, tabs) that core checks at send time and never sends when invalid. Topics, snapshots and updates are unchanged, so `v` stays 1 (ADR-0028).
- Issue #970: `hello.proxy` is the live version from git when the proxy runs from a checkout, and an optional `hello.packages` lists the loaded plugin packages with their `__version__`, so `v` stays 1 (see [Plugin package versions](../claude/web_system.md)).
- Issue #1047: a `topics` message tells every connected socket the new topic list, hints and packages when providers are added or removed, so a client no longer needs a reconnect; `v` stays 1.

## Rationale

One listener keeps one port, one TLS setup and one login, and the upgrade check reuses code already reviewed. A WebSocket parser faces the network and is long-lived. A tested library is safer than our own, and its sans-I/O layer lets the web plugin keep ownership of the socket. Registering data once, as a provider, gives every piece of live client data a page for free, and keeps the two views from drifting. Spans put colour handling and escaping in one function. Treating a web client as a proxy client means triggers, gags, view-only and the clients list behave the same for every client.

## Alternatives Considered

- **A WebSocket written by hand on the standard library.** Rejected: we would own the RFC 6455 handling and its edge cases on a network-facing parser.
- **The `websockets` asyncio server on its own port.** Rejected: a second port, a second TLS setup and a second auth check.
- **Live pages over the socket.** Rejected for now: every page would need scripts and a wider CSP. A page can opt in later.
- **Custom GMCP packages to telnet clients as the client protocol.** Rejected: a browser cannot speak telnet. A `bastproxy.*` GMCP namespace for telnet clients may come later, built on the same providers.
- **The proxy password in the browser.** Rejected: ADR-0022 keeps the password off HTTP. The one-time login link already gives a browser a session.
- **The client hosted separately.** Rejected: a cross-origin socket needs an Origin allowlist and a `SameSite=None` cookie.
- **Forking an existing web MUD client.** Rejected: their core is the telnet and GMCP layer this design removes. MUDPortal (MIT) remains a reference for windows and mapper rendering.

## Consequences

- `websockets` is a runtime dependency.
- ADR-0022 is amended: the listener also accepts WebSocket upgrades, `/webclient/` has its own CSP, and providers sit alongside routes.
- Snapshots run on the loop. A slow snapshot works on a copy with `asyncio.to_thread`, as route handlers do.
- Output to a web client is held back by its socket. The per-client output queue holds 5000 lines; one more closes the socket with 1008. Output uses at most half of the 256-message send queue, so replies to the client still fit.
- The proxy keeps up to `replaylines` (at most 20000) rendered output lines in memory for replay, which can be several MiB of spans. A restart empties the buffer; a plugin reload keeps it.
- Updates are debounced per topic with a trailing timer of 100 ms, so a burst of changes sends one update.
- Issue #1090: a client `ping` gets a `pong` with the same id (`Pings` in the web plugin's `_ping` module), limited per connection to a burst of 5 and then one per second, with extras dropped unanswered. `v` stays 1; an older proxy answers `unknown_type`.
- Issue #1149: connections are limited per address (8 whose request is not complete), in all (32 that are not client sockets) and for client sockets (32).
- Issue #1103: a plugin shows, hides or sets an option on its window with the server message `window_action`, sent to every open socket (view-only too) by `web.window.action.send`; it is an event and not part of a view, and `v` stays 1. A client ignores an action it does not support, and an older client drops the message.
- The protocol `v` is a contract with another repository. A change that breaks it bumps `v` and is recorded here. The machine-readable form of the contract is the JSON Schema `socket-v1.schema.json`, and tests tie it to the code.

## Related Issues

- Issue #424: the internal web server (ADR-0022)
- Issue #840: data providers
- Issue #841: colour as spans
- Issue #842: the client socket endpoint `/ws`
- Issue #843: subscriptions to data providers over the socket
- Issue #877: provider pages are served under `/data/`, so a provider and a page can share a name
- Issue #879: `/data/` lists the data providers and `/` lists only pages
- Issue #876: a table provider carries a title, intro lines, an unavailable message and colour columns
- Issue #907: a provider sends display hints to socket clients in `hello.topic_hints`
- Issue #1090: a ping/pong heartbeat on the client socket
- Issue #1103: a plugin acts on its own window in connected clients with `window_action`
- Issue #1149: limits on connections per address, in all and for client sockets
- Issue #844: a socket is a proxy client (output as spans, input to the MUD, view-only login)
- Issue #845: command calls with structured replies over the socket
- Issue #846: the client bundle served from `clientdir`
- Issue #870: a JSON Schema of the socket messages, checked by tests
- Issue #917: a provider of kind `view` sends a structured view (ADR-0028)
- Issue #931: recent MUD output is replayed to a socket when it connects
- Issue #970: the live proxy version and the loaded plugin packages' versions are sent in `hello`
- Issue #1047: the topic list is announced to connected sockets when providers change
- Issue #869: the ADR accepted and matched to the merged code
- The core issues filed with this ADR, listed in its PR

## Related Documentation

- [Web server](../web-server.md): [Client socket](../web-server.md#client-socket), [Web client bundle](../web-server.md#web-client-bundle) and [Data providers](../web-server.md#data-providers)
- [Socket message schema](../../src/bastproxy/plugins/core/web/schema/socket-v1.schema.json)
- [Web system](../claude/web_system.md)
- [Colour system](../claude/colors_system.md)
- [ADR-0027](0027-optional-web-features-live-in-pluginsweb-and-reach-the-server-through-pluginscoreweb-apis.md): amended, optional web features are plugins in `plugins.web` that use these APIs
- [Data flow](../claude/data_flow.md)
- [ADR-0028](0028-data-providers-send-structured-views-that-core-checks-with-a-hand-written-validator.md): amended, a provider may be of kind `view`
- [ADR-0008](0008-the-colors-tokenizer-is-the-single-definition-of-the-colour-code-syntax.md)
- [ADR-0022](0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md)
