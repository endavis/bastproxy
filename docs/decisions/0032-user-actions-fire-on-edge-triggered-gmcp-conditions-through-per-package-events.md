---
title: "ADR-0032: User actions fire on edge-triggered GMCP conditions through per-package events"
description: A condition action runs its command once each time its GMCP comparisons go from false to true, watched through the per-package GMCP events.
date: 2026-12-08
audience:
  - contributors
tags:
  - adr
---

# ADR-0032: User actions fire on edge-triggered GMCP conditions through per-package events

## Status

Accepted

## Context

Issue #1007 asks for actions that run on a state, such as arriving in a room or dropping below a share of maximum health, instead of on a line of text. Triggers already take GMCP `when` conditions, but only as a filter on a regex match. An action with no regex has nothing to match, so it needs its own way to notice that conditions came true. GMCP values are sent by the MUD and are untrusted, as matched text is (ADR-0018).

## Decision

- The condition code moves from `plugins.core.triggers` to the framework module `src/bastproxy/libs/conditions.py`. Both plugins import it, which is a `libs` import and not a plugin import. `src/bastproxy/plugins/core/triggers/plugin/_conditions.py` stays as a re-export, and the `when=` mapping of triggers is unchanged.
- A condition action stores `"when"`, a list of strings in the form `<path><operator><operand>`, and has no `regex` key. A list is used so that two conditions can read the same path. Regex actions get no new keys, so an existing `actions.txt` loads unchanged. A file that holds a condition action can not be read by an older proxy.
- An operand may be `<number>% of <path>` for the ordering operators, such as `char.vitals.hp<25% of char.maxstats.maxhp`. Several conditions are ANDed. A missing, non-numeric or zero-base value is false.
- The shared module also has `~` (list contains, for a comma-separated string or a list) and `!~`, for both actions and trigger `when=`; neither is allowed in the percentage form.
- `:` is refused in a path. It is reserved for a source prefix, so that values published by plugins can be added later without a breaking change. How plugins publish values is not decided here.
- The plugin subscribes, per path and base path, to the top-level per-package event `gmcp_package_events(path)[-1]`, with a count per event, and unregisters an event when no action needs it. Every GMCP message raises its top-level event, so one event covers any split between package and keys.
- An action fires when its conditions go from false to true. The state is kept in memory only. Adding, replacing and reloading an action seeds the state from the current cache and never fires. State is tracked while the action or its group is disabled, but nothing runs, so enabling while true does not fire. `ev_libs.net.mud_muddisconnect` sets every state to false, because the cache is cleared there, so a reconnect into the same state is a new edge.
- The command of a condition action may reference `%<path>`, the value a condition or a base read at the edge. `%1`-`%9`, `%*` and `%c` are refused for such an action, and so is a `%<path>` that no condition reads. Values render as text, bools as `true` and `false`, containers as compact JSON, and a missing value as empty. They go through the same escaping and refusals as matched text (ADR-0018), with a WARNING and nothing run on a refusal.

## Rationale

Watching the per-package events avoids polling and a new core mechanism, and the lookup is one cached read per path. Firing on the edge keeps a state from re-running its command on every GMCP update. Seeding without firing means that adding or reloading an action has no side effect. Reusing the escaping of matched text keeps one rule for untrusted text. Reserving `:` now costs nothing and avoids a later change to the format.

## Related Issues

- Issue #1007: actions that fire on GMCP conditions

## See also

- [ADR-0033](0033-plugins-publish-named-values-that-action-conditions-read-with-a-state-prefix.md) decides how plugins publish values for the reserved `state:` prefix.

## Related Documentation

- [Actions](../client/actions.md)
- [Triggers system](../claude/triggers_system.md)
- [ADR-0018](0018-user-actions-substitute-trigger-groups-into-commands-and-escape-matched-text.md)
