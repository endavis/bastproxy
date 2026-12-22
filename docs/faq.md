---
title: FAQ
description: Answers to common problems when using bastproxy, starting with text that does not line up in a client
audience:
  - users
tags:
  - faq
  - web
  - clients
---

# FAQ

## I want columns, maps and tables to line up

MUD output such as maps, score sheets and tables lines up only when every character is the same width. When columns drift or a map looks skewed, work through the causes below. The first one is the hardest to spot.

### A browser extension changes the text

Phone-dialler extensions (Google Voice, click-to-call, Skype and other VoIP add-ons) look for digit runs that might be phone numbers. They turn them into links or insert an icon next to them. That changes the width of the line, so everything after the number shifts. Lines with several numbers, such as levels, stats or coordinates, are hit hardest.

**How to recognise it:**

- Some numbers in the output are underlined, coloured like links, or have a small phone icon next to them.
- Open the web client in a private window (InPrivate in Edge, Incognito in Chrome), where extensions are off by default. If the text lines up there, an extension is the cause.

**Fix:** disable the extension, or set it not to run on the proxy's site. In Edge, open `edge://extensions`; in Chrome, open `chrome://extensions`. Then either turn the extension off, or open its **Details** and set **Site access** so it does not run on your proxy's address.

The `<meta name="format-detection" content="telephone=no">` tag you may find suggested online only stops Safari on iPhone and iPad from linking numbers. Desktop extensions ignore it.

### The font is not monospace

In a proportional font, an `i` is narrower than an `m`, so no column lines up.

**Web client:**

- For the main output, open **View → Font → Type** and choose **Monospace**, **Courier New**, **Consolas** or **DejaVu Sans Mono**. **Sans-serif** is proportional and does not line up.
- For a data window, use its **☰ → Appearance** menu.
- To set the font for every window at once, open **View → Appearance...**, choose the **Global** scope and set **Font type**.

A font your system does not have falls back to the browser's monospace font. **Monospace** always works.

**Telnet clients:** choose a fixed-width font in the client's font settings, for example DejaVu Sans Mono, Consolas or Courier New.

### Emoji and wide characters take two columns

Most emoji and East Asian characters are drawn two columns wide. Some symbols are missing from the chosen font, so the browser borrows them from another font with a different width. A line that contains one is pushed out of line from that point on.

**How to recognise it:** only the lines that contain an emoji, a box-drawing character or another special symbol are out of line; plain text lines are fine.

**Fix:** use a monospace font that has the symbols, such as DejaVu Sans Mono. A wide character still takes two columns in any font, so a map or table that mixes emoji with plain text cannot line up exactly.

### The zoom level or font size gives fractional widths

At some browser zoom levels and font sizes, a character is a fraction of a pixel wide, for example 7.8 px. The rounding adds up along a long line, so the right-hand side of a wide map drifts.

**Fix:**

- Reset the browser zoom with **Ctrl+0**, then zoom in or out one step at a time until the columns line up.
- Or change the client's font size instead of the browser zoom: **View → Font → Size**, or **Font size** in **View → Appearance...**.

### The telnet client wraps or decodes lines differently

In a telnet client such as Mudlet, MUSHclient or TinTin++:

- **Wrap width.** If the client wraps lines earlier than the MUD does, a wide map breaks over two lines. Set the client's wrap width to the MUD's width, or turn client-side wrapping off.
- **Window size (NAWS).** By default, the proxy tells the MUD the window size of the client you most recently typed in. A client that does not report its size leaves the MUD at its default width. To fix the width the MUD sees, pin it:

  ```text
  #bp.core.proxy.set mudwindowsize 120x50
  ```

  Use `#bp.core.proxy.set mudwindowsize client` to go back to following the active client, or `off` for 80x25.
- **Encoding.** Set the client's character encoding to UTF-8. With another encoding, one special character can be drawn as several characters and push the rest of the line out.

## I want to connect a MUD client from another machine

The proxy listens on `localhost` only, so a client on another machine cannot reach it. The old proxy bound every interface (`bind(("", port))`), so a setup that worked there needs one setting here. Set the address the IPv4 listener binds to, then restart the proxy (the setting asks for it):

```text
#bp.core.proxy.set ipv4address 0.0.0.0
```

`0.0.0.0` binds every IPv4 interface. To bind one interface, give its address instead, for example `192.168.1.10`. IPv6 is off by default; turn it on with `#bp.core.proxy.set ipv6 true` and set `ipv6address` the same way.

The default proxy password (`defaultpass`) is accepted only from the machine the proxy runs on, and the default view password is never accepted. Set both with `#bp.core.proxy.proxypw` and `#bp.core.proxy.proxypwview` on that machine before the proxy is reached from elsewhere.

Wrong passwords are limited the same way for the telnet and the web login: 5 wrong passwords from one address (an IPv6 /64 network counts as one address) within 15 minutes lock that address out for 15 minutes. A client that is locked out sees `Too many login attempts. Goodbye.` and is disconnected, and a new connection from that address gets the same message, even with the right password. The lockout ends by itself, or when the proxy restarts. Clients on the machine the proxy runs on all share the address `127.0.0.1`. This is separate from `#bp.core.clients.ban`, which bans an address by hand and has its own list.

The proxy password is the only protection for a MUD-client connection, and telnet is not encrypted. Bind a public interface only on a network you trust, or put the proxy behind a VPN or an SSH tunnel. The web listener has its own address settings, see [Web Server](web-server.md).

## I used the old proxy and something behaves differently

Four defaults changed from the old proxy (#780):

| Area | Old proxy | Now | Why |
| :--- | :--- | :--- | :--- |
| Listen address | Every interface | `ipv4address` is `localhost`, IPv6 off. See above to open it. | A proxy that holds a MUD login should not be reachable from the network unless the owner chooses it. |
| Timer `time="HHMM"` | Local time of the machine | UTC. A daily timer written for local time fires hours off; add the offset to the time. | Slots must stay fixed across restarts and daylight-saving changes. The owner decided against a local-time option, see [ADR-0036](decisions/0036-timers-run-anchored-utc-time-of-day-schedules-and-can-catch-up-a-missed-fire.md). |
| `linelen` | 79 | 80 | The line length of proxy output now matches the standard 80-column terminal. A client that reports its window size gets its own width, see [Command System](claude/command_system.md). |
| Plain aliases | A name was a regex matched at the start of the line, so `oa` also caught `oakleaf`, and an alias without a placeholder dropped the typed arguments | The name matches the first word exactly, and the arguments are appended | See [Aliases](client/aliases.md#changes-from-the-old-proxy). |

To get the old line length back, run `#bp.core.proxy.set linelen 79`.
