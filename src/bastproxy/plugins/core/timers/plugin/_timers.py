# Project: bastproxy
# Filename: plugins/core/timers/_timers.py
#
# File Description: a plugin to handle timers
#
# By: Bast

# Standard Library
import asyncio
import datetime
import logging
import math
from collections.abc import Callable
from typing import Any, TypedDict

from bastproxy.libs.api import API, AddAPI
from bastproxy.libs.callback import Callback
from bastproxy.libs.logger import get_logger, log_to
from bastproxy.libs.persistentdict import PersistentDict

# 3rd Party
# Project
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddArgument, AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent

# The sections this plugin adds to a stats event record's "stats" dict. The keys
# are display labels, so the functional syntax is needed.
OverallTimerStats = TypedDict(
    "OverallTimerStats",
    {
        "showorder": list[str],
        "Total": int,
        "Enabled": int,
        "Disabled": int,
        "Fired": int,
        "Scheduled Slots": int,
    },
)
PluginTimerStats = TypedDict(
    "PluginTimerStats",
    {
        "showorder": list[str],
        "Total Timers Owned": int,
        "Timers Owned": str,
    },
)


def _schedule_error(seconds: Any, kwargs: dict[str, Any]) -> str | None:
    """Validate the anchored schedule and catch-up arguments of ``timer.add``.

    Parameters:
        seconds: The interval given to ``timer.add``, already known to be a number.
        kwargs: The keyword arguments given to ``timer.add``.

    Returns:
        A message naming the problem, or None when the arguments are valid.
    """
    time_arg = kwargs.get("time")
    catchup = kwargs.get("catchup", False)
    if "time" in kwargs:
        if (
            not isinstance(time_arg, str)
            or len(time_arg) != 4
            or not time_arg.isascii()
            or not time_arg.isdigit()
            or int(time_arg[:2]) > 23
            or int(time_arg[2:]) > 59
        ):
            return f"invalid time {time_arg!r} (need HHMM, HH 00-23, MM 00-59)"
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 1:
            return f"invalid seconds {seconds!r} with time (need an int >= 1)"
    if not isinstance(catchup, bool):
        return f"invalid catchup {catchup!r} (need a bool)"
    if catchup and "time" not in kwargs:
        return "catchup needs time"
    if catchup and kwargs.get("onetime"):
        return "catchup cannot be used with onetime"
    return None


class Timer(Callback):
    """a class for a timer."""

    def __init__(
        self,
        name: str,
        func: Callable[..., Any],
        seconds: float,
        plugin_id: str,
        enabled: bool = True,
        **kwargs: Any,
    ) -> None:
        """Initialize the timer.

        Parameters:
        name (str): Name of the timer event.
        func (func): Function to execute on the timer event.
        seconds (float): Interval in seconds: an int or float, finite, at least 1
            (not a bool). Timers fire on whole-second slots, so sub-second
            intervals are not supported.
        plugin_id (str): ID of the plugin that owns the timer event.
        enabled (bool): True if the timer is enabled. Defaults to True.
        **kwargs (Optional): Additional keyword arguments
            onetime (bool): True if the timer is one-time only. Defaults to False.
            time (str): Time of day as "HHMM" (UTC) that anchors the schedule.
                With it, the timer fires every "seconds" from each day's anchor
                until the next day's anchor. If not given, the timer fires
                every "seconds" from when it was added.
            catchup (bool): True to fire once, when the timer is added again, a
                slot that was missed while the proxy was down. Needs "time".
            log (bool): True if the timer should show up in the logs. Defaults to True.
        """
        super().__init__(name, plugin_id, func, enabled)
        self.seconds: float = seconds
        self.api = API(owner_id=f"{plugin_id}:Timer:{name}")

        self.onetime: bool = False
        if "onetime" in kwargs:
            self.onetime = kwargs["onetime"]

        self.time: str = ""
        if "time" in kwargs:
            self.time = kwargs["time"]

        self.catchup: bool = bool(kwargs.get("catchup", False))

        self.log = True
        if "log" in kwargs:
            self.log = kwargs["log"]

        self.last_fired_datetime: datetime.datetime | None = None

        # this should be a datetime object
        self.next_fire_datetime: datetime.datetime = self.get_first_fire()

    def __hash__(self) -> int:
        """Hash by identity so timers with the same func, owner and name stay distinct."""
        return object.__hash__(self)

    def __eq__(self, other: object) -> bool:
        """Compare timers by identity; compare against plain callables as Callback does."""
        if isinstance(other, Timer):
            return self is other
        return super().__eq__(other)

    def _latest_anchor(self, now: datetime.datetime) -> datetime.datetime:
        """Return the latest anchor (``time`` today or yesterday, UTC) at or before ``now``."""
        anchor = now.replace(
            hour=int(self.time[:2]), minute=int(self.time[2:]), second=0, microsecond=0
        )
        if anchor > now:
            anchor -= datetime.timedelta(days=1)
        return anchor

    def slot_after(self, now: datetime.datetime) -> datetime.datetime:
        """Return the first anchored slot strictly after ``now``.

        Slots are the anchor plus multiples of ``seconds`` until the next day's
        anchor, so the last gap before that anchor may be the shorter one.
        """
        anchor = self._latest_anchor(now)
        step = max(1, math.floor(self.seconds))
        elapsed = math.floor((now - anchor).total_seconds())
        candidate = anchor + datetime.timedelta(seconds=(elapsed // step + 1) * step)
        return min(candidate, anchor + datetime.timedelta(days=1))

    def latest_slot_at_or_before(self, now: datetime.datetime) -> datetime.datetime:
        """Return the latest anchored slot at or before ``now``."""
        anchor = self._latest_anchor(now)
        step = max(1, math.floor(self.seconds))
        elapsed = math.floor((now - anchor).total_seconds())
        return anchor + datetime.timedelta(seconds=(elapsed // step) * step)

    def get_first_fire(self) -> datetime.datetime:
        """Gets the first fire time of the timer.

        Returns:
            datetime: First fire time of the timer.
        """
        now = datetime.datetime.now(datetime.UTC)
        if self.time:
            return self.slot_after(now)
        new_date = now + datetime.timedelta(seconds=self.seconds)
        while new_date < now:
            new_date = new_date + datetime.timedelta(seconds=self.seconds)

        return new_date

    def get_next_fire(self, now: datetime.datetime | None = None) -> datetime.datetime:
        """Gets the next time the timer should fire, from its previous due time.

        An interval timer fires at the previous due time plus ``seconds``, so a
        late run does not drift the schedule. Fires that were missed are
        skipped, not replayed: the result is always after ``now``. A timer with
        ``time`` set fires on the anchored slots (see ``slot_after``).

        Parameters:
            now: The current time; defaults to the current UTC time.

        Returns:
            datetime: The next time the timer should fire.
        """
        if now is None:
            now = datetime.datetime.now(datetime.UTC)
        if self.time:
            return self.slot_after(now)
        step = datetime.timedelta(seconds=self.seconds)
        next_fire = self.next_fire_datetime + step
        while next_fire <= now:
            next_fire = next_fire + step
        return next_fire

    def __str__(self) -> str:
        """Return a string representation of the timer."""
        return (
            f"Timer {self.name:<10} : {self.owner_id:<15} : "
            f"{self.seconds:05g} : {self.enabled:<6} : "
            f"{self.next_fire_datetime.strftime(self.api.time_format)}"
        )


class TimersPlugin(BasePlugin):
    """a plugin to handle timers."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        self.can_reload_f: bool = False

        self.timer_events: dict[int, list[Timer]] = {}
        self.timer_lookup: dict[str, Timer] = {}
        self.overall_fire_count: int = 0
        self.time_last_checked: datetime.datetime = datetime.datetime.now(datetime.UTC)
        # last fire (epoch seconds) of each catch-up timer, keyed "<owner_id>:<name>"
        self.catchup_state: PersistentDict = PersistentDict(
            self.plugin_id, self.plugin_info.data_directory / "catchup.txt", "c"
        )

    @RegisterPluginHook("save")
    def _phook_timers_save(self) -> None:
        """Save the catch-up state."""
        self.catchup_state.sync()

    @RegisterPluginHook("after_load")
    def _phook_initialize(self) -> None:
        """Initialize the plugin."""
        get_logger(self.plugin_id).debug("initialize - lasttime:  %s", self.time_last_checked)

        # setup the task to check for timers to fire
        self.api("libs.asynch:task.add")(self.check_for_timers_to_fire, "Timer Plugin task")

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            log_to(
                [self.plugin_id, event_record["plugin_id"]],
                logging.DEBUG,
                "_eventcb_plugin_unloaded - removing timers for plugin %s",
                event_record["plugin_id"],
            )
            self.api(f"{self.plugin_id}:timer.remove.for.plugin")(event_record["plugin_id"])

    @AddParser(description="toggle log flag for a timer")
    @AddArgument("timername", help="the timer name", default="", nargs="?")
    def _command_log(self) -> CommandResult:
        """Change the log flag for a timer."""
        args = self.api("plugins.core.commands:command.current.args.get")()
        message: list[str] = []
        if args["timername"] in self.timer_lookup:
            self.timer_lookup[args["timername"]].log = not self.timer_lookup[args["timername"]].log
            message.append(
                f"changed log flag to {self.timer_lookup[args['timername']].log} "
                f"for timer {args['timername']}"
            )
        else:
            message.append(f"timer {args['timername']} does not exist")

        return CommandResult(True, message)

    # @RegisterPluginHook('stats')
    # def _phook_timer_stats(self, **kwargs):
    @RegisterToEvent(event_name="ev_{plugin_id}_stats")
    def _eventcb_timers_ev_plugins_stats(self) -> None:
        """Return stats for the plugin."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            disabled = 0
            enabled = 0

            for i in self.timer_lookup:
                if self.timer_lookup[i].enabled:
                    enabled = enabled + 1
                else:
                    disabled = disabled + 1

            overall: OverallTimerStats = {
                "showorder": ["Total", "Enabled", "Disabled", "Fired", "Scheduled Slots"],
                "Total": len(self.timer_lookup),
                "Enabled": enabled,
                "Disabled": disabled,
                "Fired": self.overall_fire_count,
                "Scheduled Slots": len(self.timer_events),
            }
            event_record["stats"]["Overall Timer Stats"] = overall

    @RegisterToEvent(event_name="ev_plugin_stats")
    def _eventcb_event_get_stats_for_plugin(self) -> None:
        """Get stats for a plugin."""
        if not (event_record := self.api("plugins.core.events:event.current.record.get")()):
            return

        plugin_id = event_record["plugin_id"]
        timers = [timer.name for timer in self.timer_lookup.values() if timer.owner_id == plugin_id]

        if not timers:
            return

        timers_str = "".join(f"{'':<23}{item}\n" for item in timers)

        owned: PluginTimerStats = {
            "showorder": ["Total Timers Owned", "Timers Owned"],
            "Total Timers Owned": len(timers),
            "Timers Owned": timers_str.strip(),
        }
        event_record["stats"][f"{plugin_id} Timer Stats"] = owned

    @AddParser(description="list timers")
    @AddArgument(
        "match",
        help="list only events that have this argument in their name",
        default="",
        nargs="?",
    )
    def _command_list(self) -> CommandResult:
        """@G%(name)s@w - @B%(cmdname)s@w.

        list timers and the plugins they are defined in
        @CUsage@w: list.
        """
        args = self.api("plugins.core.commands:command.current.args.get")()
        output_header_color = self.api("plugins.core.settings:setting.get")(
            "plugins.core.commands", "output_header_color"
        )
        match: str = args["match"]
        line_length = self.api("plugins.core.proxy:line.length.get")()

        message: list[str] = [
            "UTC time is: "
            f"{datetime.datetime.now(datetime.UTC).strftime('%a %b %d %Y %H:%M:%S %Z')}",
            output_header_color + "-" * line_length + "@w",
        ]
        templatestring = "%-20s : %-25s %-9s %-8s %s"
        message.extend(
            (
                templatestring % ("Name", "Defined in", "Enabled", "Fired", "Next Fire"),
                output_header_color + "-" * line_length + "@w",
            )
        )
        for i in self.timer_lookup:
            if not match or match in i:
                timer = self.timer_lookup[i]
                message.append(
                    templatestring
                    % (
                        timer.name,
                        timer.owner_id,
                        timer.enabled,
                        timer.raised_count,
                        timer.next_fire_datetime.strftime("%a %b %d %Y %H:%M:%S %Z"),
                    )
                )

        return CommandResult(True, message)

    @AddParser(description="get details for a timer")
    @AddArgument("timers", help="a list of timers to get details", default=None, nargs="*")
    def _command_detail(self) -> CommandResult:
        """@G%(name)s@w - @B%(cmdname)s@w.

        list the details of a timer
        @CUsage@w: detail.
        """
        args = self.api("plugins.core.commands:command.current.args.get")()
        message: list[str] = []
        if args["timers"]:
            columnwidth: int = 13
            for timer_name in args["timers"]:
                if timer_name in self.timer_lookup:
                    timer = self.timer_lookup[timer_name]
                    message.extend(
                        (
                            f"{'Name':<{columnwidth}} : {timer.name}",
                            f"{'Enabled':<{columnwidth}} : {timer.enabled}",
                            f"{'Owner':<{columnwidth}} : {timer.owner_id}",
                            f"{'Onetime':<{columnwidth}} : {timer.onetime}",
                            f"{'Time':<{columnwidth}} : {timer.time or 'None'}",
                            f"{'Seconds':<{columnwidth}} : {timer.seconds}",
                            f"{'Times Fired':<{columnwidth}} : {timer.raised_count}",
                            f"{'Log':<{columnwidth}} : {timer.log}",
                        )
                    )
                    last_fire_time = "None"
                    if timer.last_fired_datetime:
                        last_fire_time = timer.last_fired_datetime.strftime(
                            "%a %b %d %Y %H:%M:%S %Z"
                        )
                        message.append(f"{'Last Fire':<{columnwidth}} : {last_fire_time}")
                    message.extend(
                        (
                            f"{'Next Fire':<{columnwidth}} : "
                            f"{timer.next_fire_datetime.strftime('%a %b %d %Y %H:%M:%S %Z')}",
                            "",
                        )
                    )
                else:
                    message.append(f"Timer {timer_name} does not exist")

        else:
            message.append("Please specify a timer name")

        return CommandResult(True, message)

    @AddAPI("timer.exists", description="check if a timer exists")
    def _api_timer_exists(self, name: str) -> bool:
        """Check if a timer exists.

        @Yname@w   = the name of the timer to check.

        returns True if the timer exists, False otherwise
        """
        return name in self.timer_lookup

    @AddAPI("timer.next.fire.get", description="get the next fire time for a timer")
    def _api_timer_next_fire_get(self, name: str) -> datetime.datetime | None:
        """Get the next fire time for a timer.

        @Yname@w   = the name of the timer to check.

        returns the next fire time for the timer, or None if the timer does not exist
        """
        if name in self.timer_lookup:
            return self.timer_lookup[name].next_fire_datetime
        return None

    @AddAPI("timer.add", description="add a timer")
    def _api_timer_add(
        self, name: str, func: Callable | None, seconds: float, **kwargs: Any
    ) -> Timer | None:
        """Add a timer.

        @Yname@w   = The timer name
        @Yfunc@w  = the function to call when firing the timer
        @Yseconds@w   = the interval (in seconds) to fire the timer: a number
                                        (int or float, not a bool), finite, at least 1.
                                        Timers use whole-second slots, so
                                        sub-second intervals are not supported
        @Yargs@w arguments:
          @Yunique@w    = True to refuse the add (keeping the existing timer)
                                        if a timer with this name already exists.
                                        False (the default) replaces the existing
                                        timer: it is removed and the new one added
          @Yonetime@w   = True for a onetime timer, False otherwise
          @Yenabled@w   = True if enabled, False otherwise
          @Ytime@w      = The time of day (HHMM, UTC) that anchors the schedule, e.g. 1300
                                        is 13:00 UTC. The timer fires at the anchor and every
                                        @Yseconds@w after it until the next day's anchor (so the
                                        last gap may be shorter). With @Ytime@w, @Yseconds@w
                                        must be an int >= 1; 86400 fires once a day
          @Ycatchup@w   = True to fire once, when the timer is added again, a slot
                                        missed while the proxy was down (needs @Ytime@w,
                                        not with @Yonetime@w). The first add only records
                                        the time. Defaults to False

        returns the Timer that was added, or None if it was not added
        """
        plugin_id: str = self.api("libs.api:caller.owner.get")(ignore_owner_list=[self.plugin_id])

        if "plugin_id" in kwargs:
            given = kwargs.pop("plugin_id")
            plugin_id = given.plugin_id if isinstance(given, BasePlugin) else given

        if not plugin_id or not self.api("libs.plugins.loader:plugin.id.is.valid")(plugin_id):
            get_logger(self.plugin_id).error(
                "_api_timer_add: timer %s has no plugin, not adding", name
            )
            return None

        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, (int, float))
            or not math.isfinite(seconds)
            or seconds < 1
        ):
            log_to(
                [self.plugin_id, plugin_id],
                logging.ERROR,
                "_api_timer_add: timer %s has invalid seconds %r (need a finite number >= 1), "
                "not adding",
                name,
                seconds,
            )
            return None
        if not func:
            log_to(
                [self.plugin_id, plugin_id],
                logging.ERROR,
                "_api_timer_add: timer %s has no function, not adding",
                name,
            )
            return None

        if schedule_error := _schedule_error(seconds, kwargs):
            log_to(
                [self.plugin_id, plugin_id],
                logging.ERROR,
                "_api_timer_add: timer %s has %s, not adding",
                name,
                schedule_error,
            )
            return None

        if "unique" in kwargs and kwargs["unique"] and name in self.timer_lookup:
            log_to(
                [self.plugin_id, plugin_id],
                logging.ERROR,
                "_api_timer_add: timer %s already exists, not adding",
                name,
            )
            return None

        if name in self.timer_lookup:
            log_to(
                [self.plugin_id, plugin_id],
                logging.DEBUG,
                "_api_timer_add: timer %s already exists, replacing it",
                name,
            )
            self._remove_timer_internal(self.timer_lookup[name])

        timer = Timer(name, func, seconds, plugin_id, **kwargs)
        log_to([self.plugin_id, plugin_id], logging.DEBUG, "_api_timer_add: adding timer %s", name)
        if kwargs.get("catchup"):
            self._apply_catchup(timer)
        self._add_timer_internal(timer)
        return timer

    @staticmethod
    def _catchup_key(timer: Timer) -> str:
        """Return the catch-up state key of a timer."""
        return f"{timer.owner_id}:{timer.name}"

    def _record_catchup_fire(self, timer: Timer) -> None:
        """Record the current time as the last fire of a catch-up timer."""
        self.catchup_state[self._catchup_key(timer)] = int(
            datetime.datetime.now(datetime.UTC).timestamp()
        )
        self.catchup_state.sync()

    def _apply_catchup(self, timer: Timer) -> None:
        """Make a catch-up timer fire now when a slot was missed since its last fire.

        With no stored fire the store is seeded with the current time and
        nothing fires. Otherwise, when the latest slot at or before now is
        later than the stored fire, the timer is set due this second so the
        next check runs it; the fire then reschedules it onto its slots.
        """
        now = datetime.datetime.now(datetime.UTC)
        key = self._catchup_key(timer)
        stored = self.catchup_state.get(key)
        if stored is None:
            self.catchup_state[key] = int(now.timestamp())
            self.catchup_state.sync()
            return
        if timer.enabled and timer.latest_slot_at_or_before(now).timestamp() > stored:
            timer.next_fire_datetime = now.replace(microsecond=0)

    @AddAPI("timer.remove.for.plugin", description="remove all data for a plugin")
    def _api_timer_remove_for_plugin(self, name: str) -> None:
        """Remove all timers associated with a plugin.

        @Yname@w   = the name of the plugin.

        this function returns None
        """
        log_to([self.plugin_id, name], logging.DEBUG, "removing timers for %s", name)
        timers_to_remove: list[str] = [
            i for i in self.timer_lookup if self.timer_lookup[i].owner_id == name
        ]
        for i in timers_to_remove:
            self.api(f"{self.plugin_id}:timer.remove")(i)

    @AddAPI("timer.remove", description="remove a timer")
    def _api_timer_remove(self, name: str) -> None:
        """Remove a timer.

        @Yname@w   = the name of the timer to remove.

        this function returns None
        """
        try:
            if timer := self.timer_lookup[name]:
                log_to(
                    [self.plugin_id, timer.owner_id],
                    logging.DEBUG,
                    "_api_timer_remove - removing %s",
                    timer,
                )
                self._remove_timer_internal(timer)

        except KeyError:
            get_logger(self.plugin_id).error(
                "_api_timer_remove - could not remove timer %s", name, stack_info=True
            )

    @AddAPI("timer.toggle", description="toggle a timer to be enabled/disabled")
    def _api_timer_toggle(self, name: str, flag: bool) -> None:
        """Toggle a timer to be enabled/disabled.

        @Yname@w   = the name of the timer to toggle
        @Yflag@w   = True to enable, False to disable.

        this function returns None
        """
        if name in self.timer_lookup:
            self.timer_lookup[name].enabled = flag

    def _add_timer_internal(self, timer: Timer) -> None:
        """Internally add a timer, unscheduling any other timer registered under its name."""
        existing = self.timer_lookup.get(timer.name)
        if existing is not None and existing is not timer:
            self._remove_timer_internal(existing)
        timer_next_time_to_fire = math.floor(timer.next_fire_datetime.timestamp())
        if timer_next_time_to_fire != -1:
            if timer_next_time_to_fire not in self.timer_events:
                self.timer_events[timer_next_time_to_fire] = []
            self.timer_events[timer_next_time_to_fire].append(timer)
        self.timer_lookup[timer.name] = timer

    def _remove_timer_internal(self, timer: Timer) -> None:
        """Internally remove a timer."""
        timer_next_time_to_fire = math.floor(timer.next_fire_datetime.timestamp())
        if timer_next_time_to_fire != -1 and timer_next_time_to_fire in self.timer_events:
            if timer in self.timer_events[timer_next_time_to_fire]:
                self.timer_events[timer_next_time_to_fire].remove(timer)
            if not self.timer_events[timer_next_time_to_fire]:
                del self.timer_events[timer_next_time_to_fire]
        if timer.name in self.timer_lookup:
            del self.timer_lookup[timer.name]

    def execute_timer(self, time: Any, timer: Timer) -> None:
        """Executes and reschedules the given timer.

        Args:
            time: The current time when the timer is being executed.
            timer: The timer to be executed.

        Returns:
            None

        Raises:
            Exception: If an error occurs during the execution of the timer.

        """
        if timer.enabled:
            timer.last_fired_datetime = datetime.datetime.now(datetime.UTC)
            if getattr(timer, "catchup", False):
                self._record_catchup_fire(timer)
            try:
                timer.execute()
                self.overall_fire_count = self.overall_fire_count + 1
                if timer.log:
                    log_to(
                        [self.plugin_id, timer.owner_id],
                        logging.DEBUG,
                        "check_for_timers_to_fire - timer fired: %s",
                        timer,
                    )
            except Exception:  # pylint: disable=broad-except
                log_to(
                    [self.plugin_id, timer.owner_id],
                    logging.ERROR,
                    "check_for_timers_to_fire - timer had an error: %s",
                    timer,
                    exc_info=True,
                )
        still_registered = self.timer_lookup.get(timer.name) is timer
        try:
            self.timer_events[time].remove(timer)
            if not self.timer_events[time]:
                del self.timer_events[time]
        except (KeyError, ValueError):
            if still_registered:
                log_to(
                    [self.plugin_id, timer.owner_id],
                    logging.ERROR,
                    "check_for_timers_to_fire - timer %s did not exist in timerevents",
                    timer.name,
                )
        if not still_registered:
            # the timer removed itself while it ran (or was replaced); leave it removed
            return
        if not timer.onetime:
            timer.next_fire_datetime = timer.get_next_fire()
            if timer.log:
                log_to(
                    [self.plugin_id, timer.owner_id],
                    logging.DEBUG,
                    "check_for_timers_to_fire - re adding timer %s for %s",
                    timer.name,
                    timer.next_fire_datetime.strftime("%a %b %d %Y %H:%M:%S %Z"),
                )
            self._add_timer_internal(timer)
        else:
            self.api(f"{self.plugin_id}:timer.remove")(timer.name)

    async def check_for_timers_to_fire(self) -> None:
        # this is a callback, so disable unused-argument
        # pylint: disable=unused-argument,too-many-nested-blocks
        """Check all timers."""
        firstrun: bool = True
        keepgoing: bool = True
        while keepgoing:
            now = datetime.datetime.now(datetime.UTC)
            if now != self.time_last_checked:
                if not firstrun:
                    diff = now - self.time_last_checked
                    if diff.total_seconds() > 1:
                        get_logger(self.plugin_id).warning(
                            "check_for_timers_to_fire - timer had to check multiple seconds: %s",
                            now - self.time_last_checked,
                        )
                else:
                    get_logger(self.plugin_id).debug("Checking timers coroutine has started")
                firstrun = False
                for i in range(
                    math.floor(self.time_last_checked.timestamp()),
                    math.floor(now.timestamp()) + 1,
                ):
                    if self.timer_events.get(i):
                        for timer in self.timer_events[i][:]:
                            try:
                                self.execute_timer(i, timer)
                            except Exception:  # pylint: disable=broad-except
                                log_to(
                                    [self.plugin_id, timer.owner_id],
                                    logging.ERROR,
                                    "check_for_timers_to_fire - error handling timer: %s",
                                    timer.name,
                                    exc_info=True,
                                )

                self.time_last_checked = now

            await asyncio.sleep(0.2)
