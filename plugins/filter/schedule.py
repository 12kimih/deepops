"""A site's schedule: what it announced for a day or an hour, each value read one way.

    {{ schedule | schedule_at("limits_from") }}        "2026-12-09" or "2026-12-09T10:00"
    {{ schedule | schedule_window("home_downtime") }}  {"start": "2026-12-09T02:00", "end": "2026-12-09T10:00"}

A value of <config>/schedule.yml is one of:

    2026-12-09                              a day
    2026-12-09T10:00                        a day and an hour (a space for the T reads too)
    {start: 2026-12-09T02:00, end: ...}     a window: both a day and an hour
    {after: NAME}                           the end of the window NAME, as scheduled

`after` ties a setting to a window without restating its hour: disk limits that begin
when a maintenance ends move with the window when it is rescheduled. It is the window's
scheduled end, whatever the window's run then does: a window that is cancelled, cut
short or runs long does not move what follows it, so the moment people were told stays
the moment it happens.

resolve() gives the three views every reader takes from: dates (every name, its day),
times (the names with an hour, "YYYY-MM-DDTHH:MM") and windows. scripts/docs/site_facts.py
publishes them for the user docs; the filters hand them to roles. Anything else in the
schedule is an error naming it.
"""

import importlib.util
from pathlib import Path

# plugins/filter/days.py, the one reading of a day and of an hour, loaded from its file:
# this directory on sys.path would shadow other modules of the same name (tests/python-rules).
_spec = importlib.util.spec_from_file_location("days", Path(__file__).resolve().parent / "days.py")
days = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(days)
_moment = days.moment


def resolve(schedule):
    """{"dates": {name: day}, "times": {name: day and hour}, "windows": {name: {start,
    end}}} of SCHEDULE ({name: value}); ValueError naming the value that is none of the
    four forms, a window that ends before it starts, or an `after` of no window."""
    dates, times, windows, after = {}, {}, {}, {}
    for name, value in (schedule or {}).items():
        name = str(name)
        try:
            if isinstance(value, dict) and set(value) == {"after"}:
                after[name] = str(value["after"])
            elif isinstance(value, dict) and set(value) == {"start", "end"}:
                (a, start), (b, end) = _moment(value["start"]), _moment(value["end"])
                if (a, b) != ("time", "time") or end <= start:
                    raise ValueError("a window starts and ends at a day and an hour, the end after the start")
                windows[name] = {"start": start, "end": end}
                dates[name] = start[:10]
            else:
                kind, text = _moment(value)
                dates[name] = text[:10]
                if kind == "time":
                    times[name] = text
        except (TypeError, ValueError) as e:
            raise ValueError(
                f"schedule: {name}: {value!r} is not a day (YYYY-MM-DD), a day and an hour "
                f"(YYYY-MM-DDTHH:MM), a window ({{start, end}}) or {{after: a window}}: {e}"
            ) from None
    for name, window in after.items():
        if window not in windows:
            raise ValueError(f"schedule: {name}: after {window!r}, which is no window of the schedule")
        times[name] = windows[window]["end"]
        dates[name] = times[name][:10]
    return {"dates": dates, "times": times, "windows": windows}


def schedule_at(schedule, name):
    """NAME's moment in SCHEDULE: its day and hour when it has one, else its day."""
    got = resolve(schedule)
    if name in got["windows"]:
        raise ValueError(f"schedule: {name} is a window; a setting follows it with {{after: {name}}}")
    if name not in got["dates"]:
        raise ValueError(f"schedule: no {name}")
    return got["times"].get(name, got["dates"][name])


def schedule_window(schedule, name):
    """The window NAME of SCHEDULE; {"start": "", "end": ""} for no name (no window set)."""
    if not name:
        return {"start": "", "end": ""}
    windows = resolve(schedule)["windows"]
    if name not in windows:
        raise ValueError(f"schedule: {name} is not a window ({{start, end}})")
    return windows[name]


def _filter(function):
    def wrapped(*args):
        try:
            return function(*args)
        except (TypeError, ValueError) as e:
            from ansible.errors import AnsibleFilterError

            raise AnsibleFilterError(str(e)) from None

    return wrapped


class FilterModule:
    def filters(self):
        return {
            "schedule_at": _filter(schedule_at),
            "schedule_window": _filter(schedule_window),
        }
