---
name: live-web-checks
description: Use when finishing a change to the web plugin, the socket protocol, views, links, commands' output or anything a web client shows, before committing it.
---

Skill: live-web-checks

Self-check before committing a change to the web plugin, the socket protocol,
views, links, commands' output or anything a web client shows:

1. Did a throwaway proxy run from this worktree with a temporary
   `BASTPROXY_HOME` under its `tmp/`, its own ports and a test password?
   Never the owner's profiles or a running proxy.
2. Did you serve the web client built from bastproxy-webclient `main`, log in
   through the real login page, and drive the change with Playwright (the
   webclient's integration suite once it exists)?
3. Did you run it twice, once with the change and once without it?
4. Are the commands and the observed result in the report? No PR without them.
5. Is the live run blocked? That is an ask-first stop, not a skip.

Observed failures: endavis/bastproxy#963
