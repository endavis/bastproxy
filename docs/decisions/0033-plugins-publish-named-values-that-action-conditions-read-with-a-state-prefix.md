---
title: "ADR-0033: Plugins publish named values that action conditions read with a state: prefix"
description: A plugin publishes named values in its own namespace through libs.state, and an action condition reads one as state:<name>.
date: 2026-12-08
audience:
  - contributors
tags:
  - adr
---

# ADR-0033: Plugins publish named values that action conditions read with a state: prefix

## Status

Accepted

## Context

ADR-0032 lets an action fire on GMCP conditions and leaves open how a plugin publishes values for them. Issue #1010 asks for that, so that a plugin can offer state that the MUD does not send, such as the room the core mapper has the character in. Plugins must not import each other, so the store lives in the framework.

## Decision

- A framework module `src/bastproxy/libs/state.py` keeps the published values. The APIs are `libs.state:state.value.set`, `get`, `remove`, `list` and `remove.for.owner`.
- A plugin's namespace is its plugin id without the leading `plugins.`, so the core mapper (`plugins.client.mapper`) publishes `client.mapper.room.current`. A `libs.*` owner keeps its full id. A name must start with `<namespace>.` and have at least one more segment. Segments are letters, digits and underscores. The caller is found with `libs.api:caller.owner.get`; `set` and `remove` take no owner argument, and an `unknown` caller is refused. A refusal returns `False` and logs a WARNING. Anyone may `get` or `list`.
- A value is a `str`, `bool`, `int`, finite `float` or a flat list of those; a tuple is stored as a list. `None`, dicts, nested lists, NaN and infinity are refused (`remove` withdraws a value). The store keeps a copy and `get` returns one.
- A change raises `ev_libs.state_changed_<top>` (the first name segment, lower-cased) with `name`, `old`, `new` and `owner`, only when something is registered to it. Setting the value a name already has, compared by type and element by element for lists, raises nothing.
- When a plugin unloads, or fails to load, its values are removed and each removal raises the event with `new` of `None`. A reload publishes again as the plugin runs.
- The condition syntax takes one leading `state:` on a path, such as `state:client.mapper.room.current=1234`, and any other `:` is still refused. The actions plugin reads `state:` keys from the store and the rest from the GMCP cache, and subscribes to the state event the way it subscribes to the per-package GMCP events (ADR-0032). A missing value is false.
- `#bp.client.actions.values [match]` lists the published values.
- A trigger's `when=` takes `state:` paths through the same lookup. The trigger reads the value when a line matches, so no event is needed and a missing value is false.

## Rationale

A framework store keeps plugins from importing each other, and the namespace rule gives each value one owner, so a plugin cannot overwrite another's state. Reusing the edge mechanism of ADR-0032 adds no polling and no new firing rule. Removing values on unload stops a stale value from keeping an action true.

## Related Issues

- Issue #1010: let plugins publish named values that action conditions can read
- Issue #1007: actions that fire on GMCP conditions
- Issue #1012: let trigger when= conditions read published state: values

## Related Documentation

- [Actions](../client/actions.md)
- [Plugin developer guide](../plugin-developer-guide.md)
- [ADR-0032](0032-user-actions-fire-on-edge-triggered-gmcp-conditions-through-per-package-events.md)
