---
title: "ADR-0036: Timers run anchored UTC time-of-day schedules and can catch up a missed fire"
description: Timers keep one asyncio clock with no per-second event, anchor time= schedules to UTC slots, and can opt in to firing a missed slot once on the next add.
date: 2026-12-10
audience:
  - contributors
tags:
  - adr
---

# ADR-0036: Timers run anchored UTC time-of-day schedules and can catch up a missed fire

## Status

Accepted

## Context

Timers run on one asyncio task. Issue #793 asked for a decision on a per-second global timer event. Plugins also need schedules tied to the clock, such as "every 4 hours from midnight UTC", and a way to run a fire the proxy missed while it was down. Until now `time="HHMM"` ignored `seconds` and fired once a day.

## Decision

- One asyncio clock. A single task, `check_for_timers_to_fire`, polls every 0.2 s and runs the timers due in the seconds since its last scan. There is no per-second event, which closes #793.
- Whole-second resolution. A timer is scheduled on an epoch second, so sub-second intervals are not supported.
- The wall clock is UTC. If it moves backwards, the scan range is empty and `time_last_checked` moves back; scheduled timers wait until the clock passes their second again, so nothing fires twice. If it jumps forward, every skipped second is scanned, each due timer fires once and is rescheduled past now, and the "multiple seconds" warning is logged.
- Anchored schedules. With `time="HHMM"`, `seconds` is the step from that anchor (an int of at least 1). Slots are `anchor + k * seconds` while they fall before the next day's anchor. The alignment rule: when `seconds` does not divide a day, the last gap before the next anchor is the shorter one, and the next day starts again at the anchor. `seconds=86400` or more fires once a day at the anchor. The next slot is always strictly after now.
- Validation in `timer.add`, before any replace: `time` must be 4 digits (HH 00-23, MM 00-59), `seconds` an int with `time`, `catchup` a bool, `catchup` needs `time`, and `catchup` is refused with `onetime`. A refused add never removes an existing timer.
- Opt-in catch-up. `catchup=True` fires a missed slot once, when the timer is added again, however many slots were missed. The state is a `PersistentDict` in the timers plugin's `catchup.txt`, keyed `owner:name`, holding the last fire as epoch seconds. The first add only seeds it. The catch-up fire goes through the normal tick, so it logs, records stats and reschedules like any other fire; a fire is recorded even if its function raises, and a disabled timer does not record.

## Rationale

The poll already costs almost nothing and handles clock jumps, so a second mechanism would add a way for timers to disagree. Anchoring to a UTC time of day keeps slots stable across restarts, which is what makes a missed slot computable. Catch-up is opt-in because most timers are cheap interval work where a late replay is wrong.

Rejected alternatives:

- A global per-second event that timers subscribe to: it runs every second for every timer whether or not one is due, and duplicates the scan.
- A scheduler that sleeps until the next due time: a clock change or a new earlier timer must wake it, and the sleep length hides the missed-second handling the poll gets for free.
- The monotonic clock: it does not survive a restart and does not follow the time of day, so it cannot anchor a schedule or compute a missed slot.

## Consequences

- The old proxy read `time="HHMM"` as the machine's local time (`getnext` in the timers module of the old proxy). A timer ported from it fires at a different hour unless the UTC offset is added.
- No local-time option will be added. The owner decided this in #780: a local time of day moves with daylight saving, which would break the stable slots that make a missed slot computable.

## Related Issues

- Issue #1036: let timers run anchored time-of-day schedules and catch up a missed fire
- Issue #780: document the defaults that changed from the old proxy
- Issue #793: feat: decide on a per-second global timer event

## Related Documentation

- [Timers System](../claude/timers_system.md)
