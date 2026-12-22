---
title: "ADR-0017: User aliases expand the first word on the input path at priority 55"
description: Aliases expand the first word of client input at priority 55, in place or by re-sending, with %1-%9 and %* arguments, a depth bound of 10 and a budget of 100 commands per typed line.
date: 2026-11-21
audience:
  - contributors
tags:
  - adr
---

# ADR-0017: User aliases expand the first word on the input path at priority 55

## Status

Accepted

## Context

Issue #708 asks for user aliases. Actions (#709) and loop (#711) need the same argument syntax, and ADR-0016 already fixed where variables expand (priority 60, after commands). An alias must run after the commands plugin (50), so the history holds the typed line, and before variables (60), so its expansion gets variables expanded. `ProcessDataToMud` splits a line on the command separator before it raises `ev_to_mud_data_modify`, and sends every line only after the event, so an in-place rewrite cannot add lines or run `#bp` commands.

## Decision

- The plugin `plugins.client.aliases` matches the first word of a client line (left-stripped, exact, case-sensitive) on `ev_to_mud_data_modify` at priority 55.
- A first word of the form `name.tail` that matches no alias also matches when `name` is an enabled alias whose expansion starts with the command prefix: each `.` is tried, longest prefix first, and at least one character must follow the dot. The tail, dot included, is attached to the first word of the expansion before arguments are substituted, so `map` = `#bp.client.mapper` turns `map.find orc` into `#bp.client.mapper.find orc`. A tail with `%` does not match. The result starts with the command prefix, so it is re-sent.
- Lines that start with the command prefix are not expanded and names cannot start with it (#777): the prefix match already shortens proxy commands, and expanding `#bp` lines would mean running before the commands plugin, so the history would no longer hold the typed line.
- An expansion with no separator and not starting with the command prefix rewrites the line in place. An alias at the start of the result is resolved in the same callback.
- An expansion that contains the command separator or starts with the command prefix is re-sent: the typed line gets `send = False` and the expansion goes through `plugins.core.commands:command.line.run(text, show_in_history=False)`. The separator split, `#bp` commands and alias matching then apply to each part, and variables expands the new lines at 60. The history keeps the typed line only.
- The `add` command stores a doubled separator (`||`) as a single one, because a typed line is split on a single separator before the command runs. The `alias.add` API stores the expansion as passed.
- Arguments are `%1` to `%9` (whitespace-separated words, a missing one is empty) and `%*` (the rest of the line, stripped). `%%1` and `%%*` give the literal text. Substitution is one `re.sub` pass, so an argument is not substituted again. With no reference in the expansion, typed arguments are appended after a space. Digits are read one at a time, so `%10` is `%1` followed by `0`. Actions and loop reuse this syntax.
- Expansion is bounded by `MAX_DEPTH = 10`, counted across in-place chains and nested re-sends. Past it the line is not sent, a WARNING names the alias, and the client is told.
- The depth bound does not limit how many commands one line produces, since an alias that names itself twice doubles at each level. A budget of `MAX_COMMANDS = 100` commands, MUD and proxy commands alike, applies to the expansions of one typed line (#1126). Before a re-sent expansion goes out, the plugin follows it through the aliases without sending (hits are not counted) and counts the commands it would produce; past the budget nothing from it is sent, a WARNING names the alias and the client is told once. Each command an expansion then produces is also charged as it is processed, so a proxy command that runs lines again draws on the same budget. The input path holds re-sent lines until the typed line is processed, so past the budget the lines produced earlier are dropped too. The budget is shared by every command of a typed line that holds the separator. The `add` command warns, and still adds the alias, when a command of the expansion starts with the alias name.
- The plugin does not expand variables itself, so variables is an optional plugin and there is one expansion pass.
- Lines starting with the command prefix, lines with `send` false, masked lines and non-I/O lines are not expanded.

## Rationale

Priority 55 keeps ADR-0016's contract as written: the history holds the typed line and a rewrite below 60 is expanded. Rewriting in place keeps the order of lines for the common single-line alias. Only re-sending can split on the separator and run `#bp` commands, because the commands plugin has already run. Re-sent lines are sent in the alias line's place by `ProcessDataToMud` (#714), so in `stand|port x` the `port` lines follow `stand`. See [Data Flow](../claude/data_flow.md).

## Related Issues

- Issue #708: add user aliases
- Issue #1126: limit the total number of commands one alias expansion produces
- Issue #773: match an alias as a prefix of a dotted first word
- Issue #777: aliases and lines that start with the command prefix
- Issue #711: add a loop command (reads %1 as its counter)
- Issue #592: user variables, aliases, actions and loop

## Related Documentation

- [Aliases](../client/aliases.md)
- [Loop](../client/loop.md)
- [Data flow](../claude/data_flow.md)
