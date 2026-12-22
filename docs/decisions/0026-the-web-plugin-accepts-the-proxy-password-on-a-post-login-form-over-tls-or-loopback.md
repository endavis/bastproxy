---
title: "ADR-0026: The web plugin accepts the proxy password on a POST login form over TLS or loopback"
description: The web plugin adds one POST route, /login, that starts a session from the proxy password, with transport, CSRF and brute-force protections.
date: 2026-11-30
audience:
  - contributors
tags:
  - adr
---

# ADR-0026: The web plugin accepts the proxy password on a POST login form over TLS or loopback

## Status

Accepted

## Context

A browser session starts only from a one-time link that a client already logged in to the proxy requests. Using the webclient means connecting over telnet first, and sessions kept in memory repeat that after every restart. ADR-0022 rejected the proxy password over HTTP because it would be exposed on a plain HTTP connection, and rejected POST handlers. The web server now refuses plain HTTP off loopback, so a password form only travels over TLS or loopback.

## Decision

ADR-0022's "The proxy password over HTTP" and "POST handlers" rejections no longer hold for one route, `/login`. One-time links keep working.

- `GET /login` serves a form. `POST /login` checks the password. The proxy password starts a full session and the proxy view password a view-only one, as `login` and `viewlogin` do. Success sets the existing `bpsession` cookie and redirects to `/` or to a `next` limited to same-origin relative paths.
- The POST is served only over TLS or from a loopback peer. Elsewhere it is refused before any body is read. `X-Forwarded-For` is never trusted.
- The body is read only for this route: urlencoded, at most 2048 bytes, with a read timeout. Every other POST still gets 405.
- Passwords are compared with `hmac.compare_digest`, always both candidates. The password is never logged, rendered or recorded.
- Failures are limited per client, an IPv4 address or an IPv6 /64 network: 5 failures in 15 minutes lock the client out for 15 minutes, and the lockout expires on its own. Across all clients, 50 failures in 15 minutes start a global throttle on password checks, applied before the password is compared: a token bucket of 3 checks refilling one per 10 seconds, and an attempt without a token gets 429 at once, unchecked and not counted against its client. A correct password without a token is refused too; a telnet session that is already logged in can still create a one-time link with `#bp.core.web.login`, which is not rate-limited, and that is the fallback during a lockout. The tracking table is capped and never drops a client that is locked out. Every failure, including a correct password during a lockout, gets the same 401 and the same delay. Failures and lockouts are logged with the address only.
- CSRF: a `Sec-Fetch-Site` and `Origin` check, plus a stateless double-submit token (a `bplogin` cookie and an HMAC form field). The CSP still forbids framing.
- The login form page (`GET /login` and the form shown again after a wrong password) carries `Referrer-Policy: same-origin` instead of `no-referrer`: under `no-referrer` the browser sends `Origin: null` on the form POST, which the CSRF check refuses ([#914](https://github.com/endavis/bastproxy/issues/914)). Every other response keeps `no-referrer`.
- Login is refused while the proxy password is still the default.
- An unauthenticated `/webclient/` request redirects to `/login?next=/webclient/` instead of answering 401.
- Shared password rules: the telnet and web logins use one check, `check_password` in `bastproxy.libs.auth`. An empty stored password never matches, and the default view password is never accepted. The telnet login accepts the default full password only from a loopback peer and otherwise answers with a message to set the password from the proxy's own machine. The web login refuses password login while the full password is the default.
- Shared limiter: the telnet and web logins count failures in one `LoginLimiter`, the instance `LOGIN_LIMITER` in `bastproxy.libs.auth`. It lives in a library module, so a reload of the web or clients plugin keeps its counts and it exists when the web plugin is disabled. The telnet login follows the rules above: a locked-out address gets the final message and no password check, on a new connection and on the next line of an open one, and a good login of either kind clears the address's failures. The ban list stays for manual bans (`#bp.core.clients.ban`); a telnet lockout does not appear in it and the ban command does not clear it. Clients on `127.0.0.1` share one bucket.

## Rationale

The one-time links stay the safest path, but they need a telnet session. The old reason for rejecting the password was transport exposure, which the TLS-or-loopback rule removes. The limiter, CSRF checks and default-password refusal cover what a reachable password form adds. Behind a TLS front end every request comes from loopback, so the limiter has a single bucket there.

## Related Issues

- Issue #909: log in to the web server with the proxy password
- Issue #1112: use one password check for the telnet and web logins
- Issue #1113: use one login limiter for the telnet and web logins

## Related Documentation

- [Web Server](../web-server.md)
- [FAQ](../faq.md): the default password and first-run setup
- [ADR-0022](0022-the-web-plugin-serves-token-links-and-session-gated-plugin-routes-over-a-get-only-standard-library-server.md): amended for the `/login` route
- [ADR-0025](0025-the-web-plugin-serves-pages-and-a-client-websocket-from-one-listener-with-shared-sessions-and-data-providers.md)
