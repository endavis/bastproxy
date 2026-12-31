---
title: Web Server
description: The web plugin serves pages that plugins publish over a small HTTP server, with its settings, commands, security model, and two ways to reach it remotely over TLS
audience:
  - users
  - contributors
tags:
  - web
---

# Web Server

The `plugins.core.web` plugin runs a small web server inside the proxy. Plugins use it to show output that is too long for the client, such as a record detail. A plugin stores a page and gets back a link; you open the link in a browser.

The server is **off by default**. The plugin is a core plugin, so it is always loaded, but it only listens when `enabled` is true. How plugins publish pages is in the [web system](claude/web_system.md) page, and the design is in [ADR-0022](decisions/0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md).

The server serves one-off pages behind a link, and plugin routes behind a login session, including [tables](claude/web_system.md#tables) you can sort, filter and page through.

## Quick start

```
#bp.core.web.set enabled true
#bp.core.web.status
#bp.debug.records.detail <uid> --web
```

The last command replies with a link such as `http://127.0.0.1:9998/p/<token>`. On a default setup the address only works on the machine the proxy runs on. To open links from another machine, use Setup A or Setup B below.

## Settings

Change them with `#bp.core.web.set <name> <value>`. A change to `enabled`, `port`, `bindaddress`, `certfile` or `keyfile` restarts the server. `publicurl` is read each time a link is made.

| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `enabled` | `False` | Run the server. |
| `port` | `9998` | The port to listen on (1 to 65535). |
| `bindaddress` | `127.0.0.1` | The addresses to listen on: an IP address or `localhost`, or several separated by commas (`0.0.0.0,::`). Duplicates and empty entries are refused. |
| `certfile` | empty | The certificate file (PEM). Setting it, with `keyfile`, turns TLS on. A relative path is relative to `BASTPROXY_HOME`. |
| `keyfile` | empty | The private key file (PEM) of the certificate. |
| `publicurl` | empty | The base URL put in links, for example `https://bastproxy.example.net`. The proxy cannot know the name a client reaches it by. When empty, links use the bind address and port. When the proxy serves TLS itself and the value names no port, the listening port is added (`https://bastproxy.example.net` becomes `https://bastproxy.example.net:9998`), unless it is the scheme's default port (443 for `https`, 80 for `http`). A value with a port, and any value while the proxy serves plain HTTP (Setup B), is used as written. When it starts with `https://`, the session cookie is marked `Secure`. |
| `sessionhours` | `12` | How long a login session lasts, in hours (1 to 720). It is read when a session starts. |
| `persistsessions` | `true` | Keep login sessions across a restart. The sessions are saved as hashes in `sessions.json` in the plugin's data directory, with owner-only permissions. When `false`, sessions live in memory only and the file is removed. |
| `clientdir` | empty | The directory of the built web client, served at `/webclient/` (see [Web client bundle](#web-client-bundle)). A relative path is relative to `BASTPROXY_HOME`. Empty turns it off. It is read on each request. While it is set, the `plugins.web` plugins load on their own (see [Web client bundle](#web-client-bundle)). |
| `replaylines` | `5000` | How many recent MUD output lines a web client gets when its socket connects (0 to 20000; see [Client socket](#client-socket)). `0` turns replay off and empties the buffer; a change applies at once and keeps the newest lines. |

Client notices (a web or telnet client, full or view, logging in, logging out or disconnecting, a client changing a setting, or connecting or disconnecting the MUD) are shown to the other full clients, never to view clients, as `Client - <address:port> | Web:<port> | Full | logged in` (a web client whose session ended is `logged out`), and controlled by the `clientnotices` setting of `plugins.core.proxy`; see [Data Flow](claude/data_flow.md#client-notices-934).

**Upgrade note:** `certfile`, `keyfile` and `clientdir` were once resolved under `BASTPROXY_HOME/data/` by mistake. If you put files or symlinks there as a workaround, change the settings to paths relative to `BASTPROXY_HOME` (or absolute).

**Plain HTTP is allowed only when every address is a loopback address** (`127.0.0.1`, `::1`, `localhost`). If `bindaddress` has any other address and `certfile` or `keyfile` is empty, the server refuses to start and logs an error that names the setting. There is no override. Setting only one of `certfile` and `keyfile` also refuses to start.

## Commands

| Command | Does |
| :--- | :--- |
| `#bp.core.web.status` | Shows whether the server is running, on which address and port, and whether that is plain HTTP or TLS; the `publicurl` and the effective URL links are built from; in TLS mode the certificate's name, expiry and the file's modification time, when it was last reloaded, and the last reload error; and the number of pages held, the routes by owner, and the number of sessions. |
| `#bp.core.web.login` | Replies with a one-time login link, `<base>/login/<token>`. The command is not kept in the command history. When the server is not enabled it says so. |
| `#bp.core.web.viewlogin` | Like `login`, but the link starts a view-only session: its sockets receive the MUD output but cannot send input. The command is not kept in the command history. |
| `#bp.core.web.logout` | Ends every session, drops the login links that were not opened yet, and reports how many there were. |
| `#bp.core.web.reload` | Reloads the certificate and key now. A reload that fails keeps the previous certificate and says why. |

`status` reads the certificate with a TLS handshake held in memory between two `ssl` objects, using only the standard library. If the certificate has expired, `status` says `expired` and shows the file's modification time. If the handshake fails for another reason, it shows the modification time and `details unavailable`.

## Security model for page links

- **The link is the credential.** Each page has a random token (`secrets.token_urlsafe(32)`, 256 bits) in its URL, `/p/<token>`. Anyone who has the link can read that page until it expires; nobody can guess one. Page links never use the proxy password. The password is accepted at one place only, `POST /login`, over TLS or from a loopback peer (see [Password login](#password-login)).
- **Pages are kept in memory only.** At most 50 pages are held, and a page lasts one hour. The oldest page goes first. A restart drops them all. A reload of the web plugin keeps them.
- **Unknown or expired tokens return 404.** An unknown path returns 404 too. The data index and the plugin routes return 401 without a session, and `/` leads to the login form when password login can work; see [Sessions and login](#sessions-and-login).
- **GET only.** Any other method returns 405. The one exception is `/login`, which also takes POST (`Allow: GET, POST`); every other method on it returns 405.
- **Limits.** The request head is at most 8 KiB (larger gets 431), a client has 10 seconds to send it, at most 8 connections per address have a request that is not complete (an address is the login limiter's bucket, so an IPv6 /64 counts as one), at most 32 connections that are not client sockets are open at once, counted from accept until they close (a response still being written stays counted until its connection closes; more are closed at once), at most 32 client sockets are open at once (see [Client socket](#client-socket)), the TLS handshake has 10 seconds, and no request body is read except the login form: only `POST /login`, once the transport check passed, reads one (at most 2048 bytes, `Content-Length` required, `application/x-www-form-urlencoded` only, at most 10 fields). Every response closes the connection.
- **Output is escaped.** The text of a page is MUD output, so it is HTML-escaped. Colour codes become `span` elements with inline colours, and raw terminal escape sequences are dropped.
- **Response headers.** Every response, including errors, carries these:

  | Header | Value |
  | :--- | :--- |
  | `Content-Security-Policy` | `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'` |
  | `Referrer-Policy` | `no-referrer` |
  | `Cache-Control` | `no-store` |
  | `X-Content-Type-Options` | `nosniff` |

  The one exception is a successful file response under `/webclient/`: its `Content-Security-Policy` is the policy above plus `connect-src 'self'; font-src 'self'`. Errors there carry the policy above.

  The one exception for `Referrer-Policy` is the login form page, `GET /login` and the form shown again after a wrong password: it carries `same-origin`. Under `no-referrer` a browser sends `Origin: null` on the form POST, which the CSRF check refuses. `same-origin` gives the real `Origin` on that POST and still sends no referrer on cross-origin requests. The redirect after a good login and every other response keep `no-referrer`.

  The page you get from a link contains no script at all. Only table pages of routes load a script (see below).
- **One static script.** The web plugin serves `/static/table.js`, a vanilla JS file shipped in the package, without a session. It is the only script: pages never carry an inline script, and the policy `script-src 'self'` allows nothing else. Table pages link to it with `<script src="/static/table.js" defer>`. It sorts and filters the rows in the browser when a result fits on one page, writes only through `textContent` and moved nodes, and never uses `innerHTML`, `eval` or `fetch`. Any other `/static/` path returns 404. Plugins cannot add scripts.
- **Column long names.** A table column may carry an optional `long` name (for example `Level` for the label `Lvl`). Its header shows the long name on a first line and the short label in brackets, smaller and muted, on a second; both stay inside the one sort link. A column without `long` shows its label alone. See [Tables](claude/web_system.md#tables).
- **Sessions.** The cookie is `HttpOnly`, `SameSite=Strict` and `Path=/`, and `Secure` with TLS or an `https://` `publicurl`. Login links work once and last 5 minutes; sessions last `sessionhours`. With `persistsessions` on, only the SHA-256 hash of each session token is saved, never the token, in a file only the owner can read.
- **Tokens show up in places.** The link is in the command's reply, so it is in the client's scrollback and in the record of that command (`#bp.debug.records` trees hold the reply text). Treat the reply like a password until the page expires, and do not paste it in a shared channel.
- **Logs never hold a full token.** At most the first 6 characters are logged.

## Sessions and login

Pages that plugins serve at a path of their own (routes, see the [web system](claude/web_system.md#serving-a-route)) and the index at `/` need a session. A one-off page link does not.

1. Run `#bp.core.web.login`. The reply is a link, `<base>/login/<token>`, built like the page links. You are already logged in to the proxy, so the proxy password does not go over HTTP.
2. Open the link. It works once and expires after 5 minutes. The server starts a session, sends `303` to `/` and sets the cookie.
3. `/` lists the registered pages by plugin and title.
4. `#bp.core.web.logout` ends every session, empties the session file and drops the login links that were not opened yet. A restart keeps them while `persistsessions` is on, until each session's original expiry (a restart never extends it); with it off, a restart ends them.
5. `#bp.core.web.viewlogin` gives a link that is used the same way, but the session it starts is view-only: every socket opened with that session is a view-only proxy client (see Client socket).

### Password login

`GET /login` shows a form; `POST /login` takes the proxy password and starts a session, the same `bpsession` cookie the links start. The proxy password starts a full session and the view password (`proxypwview`) a view-only one. `/login?next=/webclient/` goes back to that path after login. An unauthenticated request to `/webclient/` redirects (`303`) to `/login?next=/webclient/`. So does `/` without a session (`/login?next=/`), but only when the form can work: the request comes over TLS or from a loopback peer and a real proxy password is set. Otherwise `/` returns 401 with a page naming both ways in, the login command and the proxy password command.

- **Transport.** The form and the login are refused (`403`) unless the connection uses TLS or the peer address of the socket is a loopback address. The body of a refused POST is never read. `X-Forwarded-For` is never trusted, so behind a TLS front end that connects from a non-loopback address, terminate TLS in the proxy or use a link.
- **Off while the password is the default.** While the proxy password is `defaultpass` or empty, login is refused with `403` and a message naming the `proxypw` command. A view password that is `defaultviewpass` or empty never matches. The web and telnet logins share one password check, `bastproxy.libs.auth`; the web login stays off while the password is the default, and the telnet login accepts the default password only from a loopback peer.
- **CSRF.** A request whose `Sec-Fetch-Site` is not `same-origin` or `none`, or whose `Origin` is missing from the proxy's own origins (`null` included), is refused with `403`. The form also carries a double-submit token: the `bplogin` cookie (`HttpOnly`, `SameSite=Strict`, `Path=/login`, 10 minutes, `Secure` like the session cookie) and a hidden field that is its HMAC under a per-process secret. A POST needs both and they must match; a refusal is `403`, with no delay, and does not count as a failed login.
- **Rate limit.** 5 failed passwords from one client within 15 minutes lock that client out for 15 minutes; the lockout ends by itself, and while it lasts even the right password fails. A client is an IPv4 address or an IPv6 /64 network. Separately, once 50 failed passwords across all clients land within 15 minutes, password checks are throttled globally before the password is compared: a token bucket allows 3 checks at once and refills one per 10 seconds, and an attempt that finds no token is refused at once with `429` without checking the password and without counting against its client. A correct password that gets no token is refused like any other, so during a lockout a telnet session that is already logged in can create a one-time link with `#bp.core.web.login`, which is not rate-limited. The throttle ends when the failures leave the window. The counters are shared with the telnet login: a failed telnet password counts here, a lockout from either refuses both, and a good login of either kind clears the failures of that address. Every client that connects from `127.0.0.1` (local MUD clients, a local browser, an SSH tunnel, a local TLS front end) shares one bucket, so 5 failures from any of them refuse new telnet and password web logins from `127.0.0.1` for 15 minutes, even with the right password. Sessions already logged in keep working. The lockout ends by itself after 15 minutes or when the proxy restarts, because the counters are kept in memory only; `#bp.core.clients.ban` does not clear it. Every failure (wrong password or locked out) is the same `401` page, after a 1 second delay. At most 1000 clients with failures are tracked; a client that is locked out is never dropped before its lockout ends. The limit is per peer address, so behind a TLS front end that connects from one address all users share one bucket.
- **Passwords.** Both passwords are always compared, in constant time (`hmac.compare_digest`). A password is never logged or echoed. The log holds only `web login failed from <address>` and `web login locked out <address> for <n> seconds` and, when the throttle starts, `web login password checks are throttled after repeated failures`.
- **`next`.** Only a relative path that starts with a single `/` is followed; anything else goes to `/`.

The session cookie, `bpsession`, holds a random id (`secrets.token_urlsafe(32)`) and has these attributes:

| Attribute | Value |
| :--- | :--- |
| `HttpOnly` | Always. |
| `SameSite` | `Strict`. |
| `Path` | `/`. |
| `Max-Age` | `sessionhours` times 3600. |
| `Secure` | When the server uses TLS, or when `publicurl` starts with `https://`. The second case covers a reverse proxy that ends TLS (Setup B). |

At most 20 sessions are held, in memory and in the file; the oldest goes first, also when the file is loaded. Without a valid session (none, expired or forged), every route and `/data/` return 401 with a page that tells you to run `#bp.core.web.login`, shown with your command prefix. `/` does the same unless password login can work, in which case it redirects to `/login?next=/` (see above); its 401 page names both the login command and the proxy password command. An unknown path returns 404 with or without a session. The login link is a credential like a page link: see the notes on tokens below.

## Setup A: built-in TLS

Use this when you can give the proxy a certificate for a name that resolves to the machine, and want to open links from other machines directly.

1. Pick a name, for example `bastproxy.example.net`, and make a DNS record for it that points at the address the client will use (a public address, a VPN address or a tailnet address). Use a **DNS-only** record; see the Cloudflare note below.
2. Get a certificate, with one of the methods below, and put the files where the proxy's own user can read them, for example `<BASTPROXY_HOME>/certs/fullchain.pem` and `<BASTPROXY_HOME>/certs/key.pem`.
3. Configure the proxy:

   ```
   #bp.core.web.set bindaddress 0.0.0.0
   #bp.core.web.set certfile certs/fullchain.pem
   #bp.core.web.set keyfile certs/key.pem
   #bp.core.web.set publicurl https://bastproxy.example.net
   #bp.core.web.set enabled true
   ```

   The proxy adds its listening port to `publicurl` here, because it serves TLS itself and the value has no port; write `https://bastproxy.example.net:9998` to state it yourself.

   Use the address of one interface instead of `0.0.0.0` to listen on one network only. `0.0.0.0` is IPv4 only and `::` is IPv6 only (asyncio sets `IPV6_V6ONLY`), so to serve both families on one port list both:

   ```
   #bp.core.web.set bindaddress 0.0.0.0,::
   ```

   The list needs the certificate, as above. The log line and `status` name every address. Open the port in the firewall, and forward it on the router when the client is on the internet.
4. Run `#bp.core.web.status`. It should say `running, TLS`, and show the certificate name and expiry.
5. Run `#bp.debug.records.detail <uid> --web` and open the link.

### Getting a certificate with DNS-01

A name that is only reachable privately, for example one that resolves to a VPN or tailnet address, can still get a publicly trusted certificate. With the DNS-01 challenge the certificate authority checks a TXT record in your DNS zone, so the host never has to be reachable from the internet.

An example with acme.sh and Cloudflare DNS, run as the proxy's own user so no root and no copy step are needed:

```bash
export CF_Token=<token>
acme.sh --issue --dns dns_cf -d bastproxy.example.net
acme.sh --install-cert -d bastproxy.example.net \
  --key-file <BASTPROXY_HOME>/certs/key.pem \
  --fullchain-file <BASTPROXY_HOME>/certs/fullchain.pem
```

- Create the Cloudflare API token with one permission, **Zone → DNS → Edit**, limited to that one zone.
- acme.sh renews on its own schedule and installs the files again. The plugin notices the changed files and uses the new certificate for the next connection, so no restart is needed.
- The alternative is certbot with the `certbot-dns-cloudflare` plugin and a `--deploy-hook` that copies the renewed files to `<BASTPROXY_HOME>/certs/` and makes them readable by the proxy's user.

**Cloudflare-proxied records.** A record proxied through Cloudflare (the orange cloud) only passes a fixed set of HTTPS ports and puts Cloudflare between the client and the proxy. Use a DNS-only record.

**Certificate Transparency.** Publicly trusted certificates are published in Certificate Transparency logs. The name you chose becomes visible there, though the host stays unreachable.

### A self-signed certificate, for testing

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=bastproxy.test" \
  -addext "subjectAltName=DNS:bastproxy.test" \
  -keyout <BASTPROXY_HOME>/certs/key.pem -out <BASTPROXY_HOME>/certs/fullchain.pem
```

A browser warns about it until you trust the certificate.

### Certificate reload

Before each new connection the plugin compares the modification times of the certificate and key files. When either changed, it builds a new TLS context from the files, so a renewal needs no restart. A failed reload, for example when a renewal has written the new key but not yet the new certificate, keeps the previous context and logs an error. The next change to either file tries again. `#bp.core.web.reload` forces a reload and reports the error.

### The name has to match

The name in `publicurl` has to be a name the certificate covers (its subject name or a subject alternative name), or the browser shows a warning. `#bp.core.web.status` shows the names the certificate has.

## Setup B: a TLS front end

Use this when something else handles TLS and the proxy stays on loopback. The proxy keeps its default `bindaddress` of `127.0.0.1`, serves plain HTTP, and has no certificate settings. Only `publicurl` is set, to the front end's HTTPS URL, which is used as written because the proxy serves plain HTTP. The per-page tokens still protect pages from other devices that can reach the front end.

### Tailscale

1. In the tailnet admin console, enable **MagicDNS** and **HTTPS Certificates**.
2. Start the proxy's web server on loopback:

   ```
   #bp.core.web.set enabled true
   ```

3. On the machine that runs the proxy, serve the loopback port on the tailnet (`tailscale serve --help` describes the command):

   ```bash
   tailscale serve --bg 9998
   ```

   The page is then at `https://<machine>.<tailnet>.ts.net`. Tailscale obtains and renews the certificate itself.
4. Tell the proxy the URL:

   ```
   #bp.core.web.set publicurl https://<machine>.<tailnet>.ts.net
   ```

5. Run `#bp.debug.records.detail <uid> --web` and open the link from a device on the tailnet.

Do not use `tailscale funnel`: it makes the page public on the internet.

### Caddy

```
bastproxy.example.net {
    reverse_proxy 127.0.0.1:9998
}
```

Caddy gets and renews a certificate for the name. Set `publicurl` to `https://bastproxy.example.net`.

### nginx

```nginx
server {
    listen 443 ssl;
    server_name bastproxy.example.net;
    ssl_certificate     /etc/ssl/bastproxy/fullchain.pem;
    ssl_certificate_key /etc/ssl/bastproxy/key.pem;

    location / {
        proxy_pass http://127.0.0.1:9998;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 3600s;
    }
}
```

Set `publicurl` to `https://bastproxy.example.net`. The `Upgrade` and `Connection` lines let the client socket through; the proxy sends the `Origin` it received on to bastproxy unchanged, so it must equal `publicurl`.

## Web client bundle

The `clientdir` setting points at a built web client. Files under it are served at `/webclient/`, behind the session; `/webclient/` itself serves `index.html`, and a bare `/webclient` redirects (`303`) to `/webclient/`, keeping any query string. (`/client/` is not used: the mapper plugin serves pages under `/client/mapper`.)

- **Web plugins load with it.** While `clientdir` is set, the bundled `plugins.web` plugins (layouts, plugins) load at startup and when `clientdir` is first set at runtime. Clearing `clientdir` unloads nothing, and they do not load at the next start. A plugin you unload loads again at the next start while `clientdir` is set. Changing `clientdir` from one directory to another loads nothing.
- **Off by default.** With `clientdir` empty, or not an existing directory, every `/webclient/` request, and a bare `/webclient`, is 404. With a directory and no session, a `/webclient/` request redirects to the login form, before any file is touched.
- **Refusals are 404.** Every path segment must match `^[A-Za-z0-9_][A-Za-z0-9._-]*$`, so `..`, hidden files, empty segments and backslashes are refused. The file must resolve inside the directory (a symlink that leaves it is refused), be a regular file, and be at most 8 MiB. A larger file is also logged.
- **Types.** Only these suffixes are served: `.html`, `.js`, `.css`, `.json`, `.svg`, `.png` and `.woff2`. Anything else, such as `.map`, is 404.
- **Policy.** Files served here carry the client policy described under Response headers; `Cache-Control: no-store` and the other headers stay. The segment `webclient` is reserved, so no plugin route or provider can use it. The same goes for `data`, which prefixes every data provider page.

## Client socket

The listener also answers a WebSocket upgrade at `/ws`, on the same port and TLS. A socket is counted apart from the other connections: while its request is read it counts as a connection like any other, and once it is upgraded it uses none of the request limits. At most 32 sockets are open at once; an upgrade over that is answered `503` before it happens. `GET /ws` without an upgrade is 404.

- **Who may connect.** The `bpsession` cookie must be a live session, else 401. The `Origin` header must be present, appear once and equal the origin of the effective base URL, which is `publicurl` with the TLS port rule above (or of the address the server listens on when it is unset), compared with a lower-case scheme and host and the default port dropped; anything else is 403. Both refusals carry the usual security headers. A missing key is 400 and a missing `Connection: Upgrade` is 426.
- **Schema.** [`socket-v1.schema.json`](../src/bastproxy/plugins/core/web/schema/socket-v1.schema.json) is a JSON Schema (draft 2020-12) of every message of protocol `v: 1`, in both directions, with the error codes, the call result reasons and the close codes. It ships in the package, and tests check the proxy's real messages and its enums against it, so it cannot drift from the code. A client can vendor it from a release tag.
- **View schema.** [`view-v1.schema.json`](../src/bastproxy/plugins/core/web/schema/view-v1.schema.json) describes the data of a `view` provider, with example views in [`schema/views/`](../src/bastproxy/plugins/core/web/schema/views/). A view may carry a `menu` of items a client adds to that window's menu; a click runs a socket `call`. A view may also carry a `badge`, a short coloured indicator for its title bar, and a menu item without a `command` is display-only. A menu item may hold `items`, a submenu of 1 to 31 items one level deep (the cap of 32 counts them all); a client from before submenus shows the entry as a display-only item, since it has no `command`. The web plugin adds `hint` to the items inside a submenu too. A link or a menu leaf item may carry a `prompt` of 1 to 4 input fields: the client asks for them first and appends each typed value, by position, to the item's `args` (use list `args`); a client that ignores it runs the item without the typed values. A prompt field may carry `choices` (1 to 64 `{value, label}` entries, values unique; the client shows a list and sends the chosen value, and a `default` must be one of the values) and `default_selected_tab` (needs `choices`; the client preselects the choice equal to the shown tab's id, else `default`); a choice may carry `fill` (single-line text of 0 to 128 characters), and a text field may carry `default_from` (the `name` of an earlier `choices` field; the client starts the field on the chosen choice's `fill`, else its label, until the user edits it; not with `default` or `choices`); a client from before bastproxy-webclient#186 shows a `default_from` field as an empty text box, and one also from before bastproxy-webclient#188 drops the whole item or link whose choices carry `fill`, so use `fill` and `default_from` only with a client that supports them (bastproxy-webclient#186). A field with `choices` may set `multiple: true` (last field only; up to 256 choices; a list `default` of choice values, or `default_from` a field whose choices carry list `fill`s); the client appends each ticked value as its own arg, and a client from before multi-select support skips the whole item (#1086). A source choice may carry `options`, the subset of the multi-select's choices a client lists while it is picked (#1098). A prompt field may set `kind: "colour"` for a colour code such as `@r` or `@x123`; a client without support shows a text box with the code (#1102). A client can vendor both from a release tag. A span may carry a `tooltip`, hover text of 1 to 1024 characters that a client shows over the span; on a link span the client shows it together with the link's `hint` (the command line the web plugin adds), and a client that ignores it shows the span as before. See [Views](claude/web_system.md#views).
- **Messages.** JSON text frames shaped `{"v": 1, "type": ...}`. The proxy sends `{"v":1,"type":"hello","protocol":1,"proxy":"<version>","connection":"<id>","topics":[...],"view_only":<bool>}` first, where `topics` lists every provider topic (sorted; all sessions are equal today, so all of them) and `view_only` is true for a view-only session and false otherwise, so a client can hide write actions (input, calls, layout changes) instead of probing for a `view_only` error. The protocol stays 1; a client that validates messages against an older copy of the schema must update it. It may also carry `topic_hints`, a mapping of topic to the display hints of the providers that set any; it is left out when none did. It may also carry `packages`, a list of `{"name","version","url"?}` (sorted by name) for the plugin packages with loaded plugins, which a client may show in an About dialog; it is left out when there are none, and `v` stays 1 (see [Plugin package versions](claude/web_system.md)). The connection id is new for each socket; the session id is never sent. A client message that is not valid JSON, not an object, has no string `type`, has a `v` other than the integer 1, or has a type nobody handles gets `{"v":1,"type":"error","code":...,"message":...}` (codes `bad_json`, `bad_message`, `version`, `unknown_type`, `internal`, with `for` naming the type when known). An error never closes the socket.
- **Topic list changes.** When a provider is added, replaced or removed (a plugin loads, unloads or calls `web.route.remove`), every connected socket gets `{"v":1,"type":"topics","topics":[...]}` with the same `topics`, `topic_hints` and `packages` fields as `hello`, built the same way. It replaces the list from `hello` (or the last `topics`) as a whole; a field left out means empty. Changes in one burst, such as a plugin adding many providers, send one message. For a removed topic a followed client gets `topic_removed` first and `topics` after it. A refused `web.provider.add`, a removal that held no provider and a package-only change send nothing. `v` stays 1; a client that validates messages against an older copy of the schema must add the `topics` type. See [#1047](https://github.com/endavis/bastproxy/issues/1047).
- **Subscriptions.** `{"v":1,"type":"subscribe","topic":"<topic>"}` is answered with `{"v":1,"type":"snapshot","topic":...,"data":...}`, then each change of the provider sends `{"v":1,"type":"update","topic":...,"data":...}`. `data` is the whole value the provider's snapshot returns (a table provider whose snapshot is unavailable sends `data` null and the message in a top-level `unavailable` string) (v1 sends full snapshots, no diffs; table providers send their raw rows, without paging or colour escaping). Changes are debounced per topic: the first change starts a 100 ms timer and a burst inside it sends one update. `{"v":1,"type":"unsubscribe","topic":...}` stops updates; it has no reply and is safe to repeat. Subscribing again sends a fresh snapshot, and `update` never comes before `snapshot`. Errors carry the `topic` and, when answering a `subscribe`, `for: "subscribe"`: `bad_message` (no string topic), `unknown_topic`, `snapshot_failed` (the snapshot raised; only that topic is affected and an existing subscription stays), and `topic_removed` (the provider was unloaded or removed; the subscription is dropped). A subscription ends with the socket. Updates use the same send queue and its limit as every other message.
- **A web client is a proxy client.** Each socket is registered with the clients plugin as type `websocket`, logged in at once (view-only for a view-only session). It shows in `#bp.core.clients.show` with Term Type `websocket`, and `#bp.core.proxy.details` lists it with `Type : websocket`. The MUD output reaches it after the same steps as a telnet client (gags, view-only filtering, `clients` and `exclude_clients`): `{"v":1,"type":"output","spans":[...],"prompt":false,"record":"<uuid>"}`, one per line, `spans` as `ansicode.to.spans` (`plugins.core.colors`) returns them (a span of a line the proxy made may also carry `link`, `{"command":...,"args":...}` as in a view: a click is a `call` with that command and args, so session permissions apply; MUD output never has a link; each link and each view menu item with a command also carries `hint`, the full command line it runs, such as `#bp.x.goto 12`, for a client to show on hover, added by the web plugin when the message is sent), `prompt` true for a prompt line, `record` the line's uuid. Lines that are not text (telnet commands) are not sent.
- **Replay.** When a socket connects, it first gets the recent MUD output in `replay` messages, `{"v":1,"type":"replay","lines":[<output message>,...]}`, oldest first, then its live `output`. A long history is split into several `replay` messages of at most 64 KiB each, and a single line larger than that is sent alone. Nothing is sent when the buffer is empty or `replaylines` is 0. The buffer holds the newest `replaylines` lines, kept in memory (a restart empties it, a plugin reload keeps it) and only while the web server is `enabled`. It is fed after each line is sent to the clients, so gagged and substituted lines appear as the clients saw them, and lines that arrive while a page reloads are kept. A line is never in both the replay and the live output, and none is missed. Replay is display only: it creates no line, record or event and sends nothing to the MUD or to telnet clients. **Only MUD output is buffered**, not internal lines such as command replies or login prompts: those are often sent to one client only, and replaying them would show one client's command output to another (a view-only session would see it too). This is narrower than the wording of issue #931 ("the `output` messages it sends"), which a live socket also receives for internal lines.
- **Resume.** A client that reconnects after a dropped socket opens `GET /ws?resume=<record>`, where `<record>` is the `record` of the last `output` or `replay` line it received (32 lowercase hex characters). When that line is still in the replay buffer, the replay holds only the lines after it, and the first `replay` message carries `"resumed":true`. When it is not (the buffer rolled over or the proxy restarted), the whole buffer is replayed and the first `replay` message carries `"resumed":false`: the client replaces its panel. A resumed replay with nothing missed is one `replay` message with an empty `lines`; so is a `resumed:false` one when there is no buffer. `resumed` is only on the first `replay` message and only when the query parameter was sent; without it nothing changes and an empty buffer sends nothing. A malformed id (empty, uppercase, wrong length) is a normal login with a full, `resumed:false` replay. A resuming client is not sent the login setup block (see [#937](https://github.com/endavis/bastproxy/issues/937)) and the other full clients get no `logged in` notice, but the reconnect is still logged (the clients plugin's login warning and a web plugin line with the validated id, or the word `malformed`, never the raw value). The label is still stored, so its later disconnect is announced, and the dropped socket's own disconnect notice still goes out when the proxy notices the drop. The id is a query parameter, not a `hello` field, because the client sends no message on connect: the proxy registers the client and takes the replay snapshot as soon as the socket opens. See [#940](https://github.com/endavis/bastproxy/issues/940) and endavis/bastproxy-webclient#72.
- **Input.** `{"v":1,"type":"input","text":"..."}` sends the text to the MUD like a telnet client's line, one line per line of text (an empty text is one empty line). `text` must be a string, else `error` `bad_message`. A view-only session gets `{"v":1,"type":"error","code":"view_only","message":"this session is view only","for":"input"}` and nothing is sent.
- **Window width.** `{"v":1,"type":"cols","cols":120,"rows":40}` reports the size, like telnet NAWS; `rows` is optional and defaults to 25. Each is an integer from 1 to 65535, else `error` `bad_message`.
- **Calls.** `{"v":1,"type":"call","id":<string of up to 64 characters or integer>,"command":"core.web.status","args":"..."}` runs one command and is answered with `{"v":1,"type":"result","id":...,"ok":true,"reply":{"lines":[[span,...],...],"data":...}}`. `command` is at most 256 characters. `args` is a string or a list of strings (joined with shell quoting) and may be left out; `null` counts as empty. `lines` holds one list of colour spans per output line (the spans of `ansicode.to.spans`: `text`, `fg`, `bg`, `bold`) and `data` is what the command gave `command.reply.data.set`, else null. When `ok` is false the result also carries `reason`: `unknown_command` (the name must match exactly: no abbreviations), `bad_arguments`, `failed` (the command returned a failure), `error` (it raised) or `timeout` (no answer in 25 seconds; a synchronous command cannot be interrupted, so it still finishes). Nothing is sent to the output stream and the line is not recorded in the history. A malformed call is answered with `error` `bad_message` and `for: "call"`; a view-only session (from `#bp.core.web.viewlogin`) is refused with `error` `view_only`, carrying the call's `id`, and nothing is run. Replies are matched to calls by `id`.
- **Requests.** `{"v":1,"type":"request","id":<string of up to 64 characters or integer>,"name":"web.layouts.list","data":{...}}` makes a request a plugin added with `web.request.add` (see [Socket requests](claude/web_system.md#socket-requests)). `name` is the full name, at most 128 characters, and `data` is an object that may be left out. The answer is `{"v":1,"type":"response","id":...,"name":...,"ok":true,"data":...}`, or with `ok` false a `code` and a `message`: the plugin's own code, or `error` (its handler failed) or `timeout` (no answer in 25 seconds). Core refuses a malformed request with `error` `bad_message` and `for: "request"` (with the `id` when it was valid), an unknown name with `unknown_request` and a view-only session with `view_only` unless the request allows view-only sessions; each carries the `id`. The bundled requests are the [web layouts](web/layouts.md), the [web plugins](web/plugins.md) and the mapper's `client.mapper.goto`, `walkto`, `stop`, `room`, `local`, `note`, `exitchange`, `exitrename`, `ignoreexits`, `exitdel`, `purge`, `actions` and `action` (see [mapper web requests](client/mapper.md#web-requests)).
- **Tab selection.** `{"v":1,"type":"tab_selected","topic":"<view topic>","tab":"<tab id>"}` tells the proxy that the user opened a tab in a view; there is no reply. `topic` is the topic of a `view` provider the socket follows (as in `subscribe`) and `tab` is the id of a tab in the last view sent for that topic, at any depth. Core raises one global event, `ev_plugins.core.web_tab_selected`, for the view's provider (see [Tab selection](claude/web_system.md#views)). A malformed message is refused with `error` `bad_message`, a topic that is not a followed view with `unknown_topic` and a tab that is not in the last view with `unknown_tab`, each with `for: "tab_selected"` and the `topic`; only the reporting socket gets the error. A view-only session may send it. A proxy that predates it answers `unknown_type`, which a client must tolerate.
- **Heartbeat.** `{"v":1,"type":"ping","id":<string of up to 64 characters or integer>}` gets one `{"v":1,"type":"pong","id":...}` with the same `id` at once, and nothing else is sent. A malformed ping (no `id`, an empty or longer than 64 characters string, a bool or any other type) gets `error` `bad_message` with `for: "ping"` and no pong. View-only sessions may ping. A client may ping while idle and should treat a missing pong within its own timeout as a dead connection. Pings over the rate limit (see Limits) are dropped with no reply. A proxy that predates ping answers `unknown_type`; `v` stays 1.
- **Window actions.** `{"v":1,"type":"window_action","topic":"<provider topic>","action":"<name>","value"?:...}` is sent by the proxy, never by a client, when a plugin calls `web.window.action.send` (see [Web system](claude/web_system.md#data-providers)). It goes to every open socket, view-only ones included, because it changes only that client's display and writes nothing to the proxy. There is no reply. The actions are `show`, `hide`, `toggle`, `front` and `back` (no value), `shade`, `lock`, `titlebar`, `tabline`, `resize` and `header_shade` (a bool, or none to toggle), `max_lines` (0 to 1000) and `max_tabs` (0 to 32; 0 is the client's default), and `position` (`top_left`, `top`, `top_right`, `left`, `center`, `right`, `bottom_left`, `bottom` or `bottom_right`). A client ignores an action it does not support, and a client that predates the message drops it; `v` stays 1. A view menu item can carry the same action instead of a command (see [Views](claude/web_system.md#views)). Added in #1103.
- **Limits.** A message is at most 64 KiB (close 1009), the send queue holds 256 messages (close 1008), output waits for room once half of it is used, the output queue of a socket holds 5000 lines (one more closes with 1008, reason `output queue full`), a `replay` message is at most 64 KiB (a longer history is split), `replaylines` is 0 to 20000, binary frames are refused (close 1003) and a text frame that is not UTF-8 closes with 1007. The proxy pings every 20 seconds and closes with 1011 when nothing arrived for 40 seconds. A client may send at most 5 `ping` messages at once and then one per second; extra pings are dropped without an answer. A socket that cannot be registered as a proxy client is closed with 1011 too.
- **Close codes.** 1001 for a shutdown or plugin unload, 4001 when `#bp.core.web.logout` ends the session or the session is no longer valid (checked at each ping), plus the codes above. `#bp.core.web.status` shows a `Sockets` line.
- **Close log.** Each socket logs one line when it ends, naming the client (`Client <id> (web)`, the connection id until the socket is registered as a client), its address and how long it was open. There are three cases: closed by the proxy (code and reason), closed by the browser (code and reason) and dropped without a close frame (1006). A proxy close is logged at WARNING unless it is routine (1001 and 4001), otherwise at INFO. A keepalive timeout adds how long no frame had been received, and a proxy close the browser never answered adds `no close reply`. The line never carries the session id. The client's `disconnected` line follows.

## Data providers

A plugin can register its data once with `web.provider.add`. The data is then served as a page behind the session, as JSON, as a table or as a structured view, at `/data/` followed by a path built from the plugin id (a route and a provider of one name never meet); see [Data providers](claude/web_system.md#data-providers). `#bp.core.web.status` shows a `Providers` line, and the index at `/data/` lists the providers by owner (topic, kind and link). The index at `/` lists only pages and links to `/data/`. Both need a session; `/data` without the slash is a 404.

A provider can pass a `title`, which is the page heading, the HTML `<title>` and the entry in the `/data/` index (the topic when it has none). A `table` snapshot may return a mapping of `rows`, `lines` (shown above the table) and `unavailable` (a message shown in place of the table) instead of a list, and a text column declared with `colour: True` renders colour codes in its cells; other columns stay escaped. A provider may also pass `hints` (`title`, `fields`, `countdown`, `open_on_change`, `open_on_first_view`, `empty`), which socket clients receive in `hello.topic_hints` and `topics.topic_hints`; the proxy only passes them on. A `view` provider sends a tree of tabs, text and tables that core checks before it sends it; a span may carry a `tooltip` for hover text; see [Views](claude/web_system.md#views). Plugin authors: see [Data providers](claude/web_system.md#data-providers).

## Related

- [Web system](claude/web_system.md) for plugin authors.
- [ADR-0025](decisions/0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md) for data providers.
- [ADR-0028](decisions/0028-data-providers-send-structured-views-that-core-checks-with-a-hand-written-validator.md) for views.
- [ADR-0022](decisions/0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md).
