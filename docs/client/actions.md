---
title: Actions
description: Run commands when a line of MUD output matches a regex, or when GMCP conditions such as a room or low health come true
audience:
  - users
  - contributors
tags:
  - client
  - actions
---

# Actions

The `plugins.client.actions` plugin stores named actions. Each action has a regex and a command. When a line of MUD output matches the regex, the command runs. An action can also have [GMCP conditions](#condition-actions) instead of a regex, and then runs when they come true. Actions are saved in `actions.txt`, group state in `groups.txt` and the id counter in `state.txt`, in the plugin's data directory, and survive a restart. A file written before targets, ids and hit counts existed still loads: each action is an `execute` action with a hit count of 0 and gets an id (in name order). Each action owns one trigger in [triggers](../claude/triggers_system.md), named after the action.

## Syntax

- The regex matches from the start of the line, as every trigger does. Use `.*` to match anywhere. It is matched against the line without colour codes, unless the action was added with `-c`.
- `%1` to `%9` are the regex groups by position, named groups included. A group that did not take part is empty. Digits are read one at a time, so `%10` is `%1` followed by `0`.
- `%*` is the whole line, without colour codes.
- `%c` is the whole line with its colours, as colour codes (`@r`, `@w`, ...). A literal `@` in the line is written `@@`, so the text is valid colour-code text. `%%c` is the literal `%c`. A stored command that already has a literal `%c` changes meaning with this version.
- `%<name>` is the named group `(?P<name>...)`. `%{name}` is not used because it is the [variables](variables.md) syntax.
- `%%1`, `%%*` and `%%<name>` are escapes: they run as the literal `%1`, `%*` and `%<name>`.
- Substitution is a single pass, so matched text that contains `%2` is not substituted again. Nothing is appended when a command has no reference.
- `action.add` refuses a command that references a group the regex does not have.

- An empty command is allowed only for a `mud` action, which then sends one empty line to the MUD when it matches. `action.add` refuses it for `execute` and `client` (#808). Type it as two quotes.

Example: after `#bp.client.actions.add dead '^(\w+) is dead' kill %1`, the line `orc is dead` runs `kill orc`.

## Condition actions

A condition action has one or more GMCP conditions instead of a regex. It runs its command once each time all of its conditions go from false to true (#1007). It has no trigger.

I want to run a command when I arrive in a room:

```text
#bp.client.actions.add home --when "room.info.num=32418" "say home again"
```

I want to drink a potion when my health drops below a quarter of its maximum:

```text
#bp.client.actions.add lowhp --when "char.vitals.hp<25% of char.maxstats.maxhp" "quaff heal"
```

I want to use a value in the command:

```text
#bp.client.actions.add showhp --when "char.vitals.hp<50" "say HP %<char.vitals.hp>"
```

I want to complete a quest when I walk into the questmaster's room:

```text
#bp.client.actions.add questdone --when "room.info.details~questor" --when "comm.quest.action=killed" -s mud "quest complete"
```

`room.info.details` is a comma-separated string, such as `questor`, `safe,questor` or `bank,safe,trainer,questor`, so `~questor` holds in each of those rooms. The comparison is case-sensitive, like `=`. `comm.quest.action` stays `killed` from the kill until the next quest message, normally `comp` when the quest is turned in, so the action runs once when you enter the room after the kill and not again after you turn the quest in.

I want to run a command when the mapper says I am in a room, whatever the MUD sends (#1010):

```text
#bp.client.actions.add mapperhome --when "state:client.mapper.room.current=32418" "say home again"
```

`state:client.mapper.room.current` is the uid the core mapper has for the room you are in. It replaces `mapper.room.current`, the name the issue used: a plugin's published names start with its plugin id without `plugins.`. See [Published values](#published-values).

I want to act when a published list holds an item, such as a plugin's list of tags for the room:

```text
#bp.client.actions.add shop --when "state:client.mapper.room.tags~shop" "say a shop"
```

I want two conditions on one value, a range, or on different values:

```text
#bp.client.actions.add range --when "char.vitals.hp>10" --when "char.vitals.hp<50" "say hurt"
```

Syntax:

- A condition is `<path><operator><operand>`, spaces around the operator are allowed. The operators are `=`, `!=`, `>`, `>=`, `<`, `<=`, `~` and `!~`. The ordering operators need a finite number. `=` and `!=` compare numbers when both sides are numbers, otherwise text, and a bool is `true` or `false`. `~` is "list contains": the value is a comma-separated string (each item is trimmed) or a list, and the condition holds when one item equals the operand, case-sensitive like `=`. `!~` holds when the value is such a list or string and does not contain the operand. A missing, numeric or bool value fails both, and neither works in the `% of` form.
- The path is a dotted GMCP path such as `char.vitals.hp`. It is case-sensitive and must match the case the MUD sends for the package. A path may start with `state:` to read a [published value](#published-values) instead. Any other `:` is not allowed in a path.
- `<path><op><number>% of <other path>` is a percentage of another value, with the ordering operators only. The condition is false when the other value is missing, zero or not a number.
- Give `--when` more than once for several conditions. All must hold. A missing or non-numeric value makes a condition false, never an error.
- With `--when` there is no regex, so the first word after the name starts the command. `-c` can not be used with it. `-g`, `-d`, `-s` and `-o` work as usual.

When it runs:

- The action runs when its conditions go from false to true, after a GMCP message changes a value they read. It does not run again while they stay true.
- Adding, replacing or reloading an action does not run it, even when its conditions are already true. It runs the next time they go from false to true.
- A disabled action, or one in a disabled group, does not run, but its state is still tracked. Enabling it while its conditions are true does not run it.
- When the MUD connection closes the state is reset, so arriving in the same room or having low health after a reconnect runs the action again.

References: `%<path>` is the value a condition or a percentage base read when the action ran, such as `%<char.vitals.hp>`. A path that no condition reads is refused when the action is added, and so are `%1` to `%9`, `%*` and `%c`. A bool is `true` or `false`, a table or list is compact JSON and a missing value is empty. `%%<path>` is the literal. GMCP values come from the MUD, so they are escaped and refused exactly like matched text, as described below, and a warning names the action when nothing runs.

`list` shows `[id] name : when <condition> and <condition> -> command`, and `show` has a `when` line per condition and the current `state`. A proxy older than this feature can not load an `actions.txt` that holds a condition action.

## Published values

A plugin can publish a named value, and a condition reads it as `state:<name>`, such as `state:client.mapper.room.current=32418` (ADR-0033, #1010). The condition works like a GMCP one: the action runs when its conditions go from false to true, after a published value they read changes, and `%<state:client.mapper.room.current>` in the command is the value. The percentage base can be a `state:` path too. A value that is not published, for example after the plugin unloads or the MUD disconnects from the mapper, makes the condition false.

A name starts with the publishing plugin's id without `plugins.`, so the core mapper (`plugins.client.mapper`) publishes `client.mapper.room.current`, the uid of the current room as text, and withdraws it when the MUD connection closes. `#bp.client.actions.values [match]` lists what is published. A plugin author publishes values as described in the [plugin developer guide](../plugin-developer-guide.md#publishing-values-for-conditions), and the decision is in [ADR-0033](../decisions/0033-plugins-publish-named-values-that-action-conditions-read-with-a-state-prefix.md). A trigger's `when=` reads them too, with the same `state:` prefix, when a line matches ([Triggers](../claude/triggers_system.md#gmcp-conditions)).

## Targets (#774)

An action sends its text to one of three targets, chosen with `-s/--send` (default `execute`):

| Target | Does |
|--------|------|
| `execute` | Splits the command on the separator and runs each part through `command.line.run`, as described below. |
| `client` | Shows the text to all clients and sends nothing to the MUD. Like a plugin's own output, it has the default preamble and colour codes are converted, so `@r` shows as red. |
| `mud` | Sends the text to the MUD as one line. |

For `client` and `mud` the text is substituted in one pass and nothing else: no split on the separator, no `%{name}` expansion, no `#bp` command run and no alias expansion. A `|` you typed doubled is stored single and shown or sent literally. Values lose CR and LF. For `client`, `@` in a value is doubled so it shows as typed, but `%c` is inserted as it is, so its colours show. For `mud` a value is sent as it is, so a value that starts with the command prefix reaches the MUD as text. The `client` text is shown after the matched MUD lines.

## Quoting the regex

The regex is one argument and is split like a shell word. Use single quotes, which keep backslashes: `'^(\w+) is dead'`. Inside double quotes `\w` survives but `\\` becomes `\`.

## Typing `|`

A typed line is split on a single command separator before the command runs, so type each `|` doubled, in the regex and in the command. The `add` command stores it single: `'^(a||b) (\w+)'` stores `^(a|b) (\w+)`, and `\||` stores `\|`, a literal pipe. The `action.add` API stores both exactly as passed.

Example: `#bp.client.actions.add dead '^(\w+) is dead' stand||kill %1`.

## Variables in commands

Each part of the command goes through the input path, so `%{name}` in a command is expanded by the [variables](variables.md) plugin, and `%%{name}` reaches the MUD as `%{name}`.

## How matched text is escaped

MUD output is untrusted, so a template is trusted and a matched value is data.

- The stored command is split on the separator into parts. Each part runs on its own, in order.
- Every value loses CR and LF and has the separator doubled, so it never splits a line. A doubled separator reaches the MUD as one `|`.
- `%c` is escaped like any value: in a part that goes to the MUD it is sent as it is, so the MUD gets the colour codes as text (useful for Aardwolf channels), and in a command part it is quoted. In a part that goes to the MUD, `@` in a value stays as it is (the colour syntax does not apply to text for the MUD), and any `%{` with a character from a value becomes `%%{`, including one formed where a value meets the command's text (a value ending in `%` before `{`). So a value is not a variable and not a colour code. A `%{name}` you write in the command is still expanded.
- In a part that starts with the command prefix (in any case), each value is quoted as one argument, so it cannot add arguments. Do not put quotes around a reference in such a part. A separator inside a value reaches the command doubled. When the variables plugin is loaded, a `%{` from a value is also escaped to `%%{`, whatever command the part runs, so matched text never becomes a variable reference (#816). A command that expands its arguments, or re-sends them as `loop.run` does, gets the text as matched. A command that stores its arguments, such as `#bp.client.variables.add`, stores `%%{x}` for a matched `%{x}`, which expands later to the literal `%{x}`. A `%{name}` you write in the command is still expanded. If a value starts with `-`, the command would read it as an option, so nothing runs and a warning names the action.
- If a part that goes to the MUD would start with the command prefix after substitution, nothing runs and a warning names the action. A template part that starts with the prefix is allowed.
- Aliases expand the first word of a MUD-bound part. If that word comes from a value and is an enabled alias, nothing runs and a warning names the action. An alias you write as the first word of the command runs as usual.
- An alias you write as the first word runs as usual, unless the part holds matched text and the alias's expansion is re-sent: it contains the separator or starts with the command prefix, directly or through a chain of aliases. A re-sent expansion splits the matched text and passes it to proxy commands without the quoting above, so nothing runs and a warning names the action. `k %1`, with `k` = `kill %1`, runs; `n %1`, with `n` = `#bp.client.variables.add note %*`, does not. Write the `#bp` command in the action itself instead, where the matched text is quoted.

## Answering a prompt with an empty line (#808)

To press Return at a `[ Press Return to continue ]` prompt, add a `mud` action with an empty command:

```text
#bp.client.actions.add more "\[ Press Return to continue \]" "" -s mud
```

Each time the prompt appears, one empty line goes to the MUD. A command made only of spaces is stored as empty. Leaving the command out, or `""` with the default `execute` target or `-s client`, is refused. Actions stored before this change load as they were.

## Multi-command order

Parts run through `command.line.run`. A part that is itself re-sent keeps its place among the others, as described in [Aliases](aliases.md#multi-command-and-bp-expansions) (#714).

## Echo loops

An action's command is not an internal line, so the trigger echo skip does not cover it. If the MUD echoes the command in a form that matches the action's own regex, the action fires again through the MUD. Write a regex that does not match what the command sends.

## Regex time limit

A match that takes longer than the triggers time limit counts as no match and is logged once per trigger (#697).

## Commands

| Command | Does |
|---------|------|
| `#bp.client.actions.add [-g GROUP] [-d] [-c] [-s TARGET] [-o] [--when CONDITION ...] <name> <regex> <command...>` | Add an action. With `--when` (given once per condition) the action is a [condition action](#condition-actions), there is no regex, and `-c` is refused. `-g` sets the group, `-d` adds it disabled, `-c` matches the line with colour codes, `-s` sets the target (`execute`, `client` or `mud`). An existing name is refused unless `-o` (`--overwrite`) is given; a replaced action keeps its id and hit count. A name is letters, digits and underscores, and not only digits. |
| `#bp.client.actions.remove <name or id>` | Remove an action and its trigger. |
| `#bp.client.actions.list [match]` | List actions as `[id] name : regex -> command`, with a `send <target>` tag when the target is not `execute`. |

| `#bp.client.actions.values [match]` | List the [published values](#published-values) as `Published values: N`, then `name = value  (owner)` sorted by name, or `No published values`. A match keeps only names that contain it. |
| `#bp.client.actions.enable [name or id] [-g GROUP]` | Enable an action, or a group. Give exactly one of the two. |
| `#bp.client.actions.disable [name or id] [-g GROUP]` | Disable an action, or a group. Give exactly one of the two. |
| `#bp.client.actions.toggle [name or id] [-g GROUP]` | Flip an action, or a group, between enabled and disabled. Give exactly one of the two. |
| `#bp.client.actions.show <name or id>` | Show the id, regex, command, group, states, target, total hits, the hits this session and in the trigger. |

**Ids and hits** work as for [aliases](aliases.md#commands): ids start at 1, are never reused (the counter is in `state.txt`), commands take a name or an id with the name tried first, and the APIs take names only. `total hits` is kept across restarts and written when the plugin saves and on every add or remove.

**Debug logging.** At the DEBUG level of `plugins.client.actions`, a match is logged with the action name and line, and each send with its target and text.

An action is active only when it and its group are enabled. A group that was never disabled is enabled. Groups are kept by this plugin, not passed to triggers, whose group names are shared by every plugin.

## API

| API | Returns |
|-----|---------|
| `plugins.client.actions:action.add(name, regex_text, command, group="", enabled=True, matchcolor=False, send="execute", when=None)` | `True`, or `False` for a bad name, regex, command, group, `send` or `when` value. `when` is a list of condition texts; with it `regex_text` must be `""` and `matchcolor` false. An existing action is still replaced, keeping its id and hits; only the `add` command needs `-o`. |
| `plugins.client.actions:action.remove(name)` | `True`, or `False` when not defined |
| `plugins.client.actions:action.get(name)` | a copy with `regex`, `command`, `group`, `enabled`, `matchcolor`, `send`, `id` and `hits` (a condition action has `when`, a list, in place of `regex` and `matchcolor`), or `None` |
| `plugins.client.actions:action.exists(name)` | `bool` |
| `plugins.client.actions:action.list()` | a copy, name to action |
| `plugins.client.actions:action.enabled.set(name, enabled)` | `True`, or `False` when not defined |
| `plugins.client.actions:action.is.enabled(name)` | `True` only when the action and its group are enabled |
| `plugins.client.actions:action.group.enabled.set(group, enabled)` | how many actions are in the group |
| `plugins.client.actions:action.group.is.enabled(group)` | `bool` |

## Design

See [ADR-0032](../decisions/0032-user-actions-fire-on-edge-triggered-gmcp-conditions-through-per-package-events.md) for condition actions, [ADR-0018](../decisions/0018-user-actions-substitute-trigger-groups-into-commands-and-escape-matched-text.md), [ADR-0017](../decisions/0017-user-aliases-expand-the-first-word-on-the-input-path-at-priority-55.md) and [ADR-0016](../decisions/0016-user-variables-expand-name-references-on-the-input-path.md).
