"""Days as a site writes them: the one reading of a date setting.

    {{ a_day | day }}        "2026-12-09", or "" for none
    {{ a_day | day_start }}  its local midnight as Unix time, 0 for none
    {{ a_moment | moment_start }}  a day's local midnight, a day and hour's own moment
    {{ items | days_at("until") }}  each mapping with its KEY read as a day ("" for none)

A day comes from YAML: unquoted (2026-12-09) YAML reads it as a date, quoted as a
string, and a lookup of a file (schedule.yml | from_yaml) hands on what YAML read. Every
reading takes all three, so how a site quotes a day never matters: a Jinja reading that
took only a string failed every submit-holds deploy once schedule.yml's unquoted
limits_from reached it (`length` of a date, 2026-11-26). plugins/filter/people.py reads
the roster's days through here too. Anything else is an error naming it.

A setting that takes effect at an hour is a day and an hour, "2026-12-09T10:00" (a space
for the T reads too; unquoted, YAML reads either as a string): moment() says which a
value is, moment_start() when it begins. A day's readers take it for its day.
"""

import datetime
import re
import time

MOMENT = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})")
MOMENT_FORMAT = "%Y-%m-%dT%H:%M"


def parse(value):
    """VALUE (a date, a datetime, "YYYY-MM-DD" or empty) as a datetime.date, or None.
    ValueError or TypeError for anything else."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return datetime.date(value.year, value.month, value.day)
    if not isinstance(value, str):
        raise TypeError(f"not a day: {value!r}")
    hour = MOMENT.fullmatch(value.strip())
    return datetime.date.fromisoformat(hour.group(1) if hour else value.strip())


def moment(value):
    """("day", "YYYY-MM-DD") or ("time", "YYYY-MM-DDTHH:MM") of VALUE, a day or a day and
    an hour; ValueError or TypeError for anything else."""
    if isinstance(value, datetime.datetime):
        return "time", value.strftime(MOMENT_FORMAT)
    hour = MOMENT.fullmatch(value.strip()) if isinstance(value, str) else None
    if hour:
        text = f"{hour.group(1)}T{hour.group(2)}"
        datetime.datetime.strptime(text, MOMENT_FORMAT)
        return "time", text
    day_ = parse(value)
    if day_ is None:
        raise ValueError("empty")
    return "day", day_.isoformat()


def _parsed(value):
    try:
        return parse(value)
    except (TypeError, ValueError) as e:
        # Imported here: the module runs without Ansible too, shipped beside the roster
        # module in the cluster bot (roles/cluster_bot), where only parse() is used.
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"{value!r} is not a day (YYYY-MM-DD): {e}") from None


def day(value):
    """VALUE as "YYYY-MM-DD", or "" for none."""
    parsed = _parsed(value)
    return parsed.isoformat() if parsed else ""


def day_start(value):
    """VALUE's local midnight (the controller's time zone, the cluster's) as Unix time,
    or 0 for none."""
    parsed = _parsed(value)
    return int(time.mktime(parsed.timetuple())) if parsed else 0


def moment_start(value):
    """When VALUE begins as Unix time (the controller's time zone, the cluster's): a
    day's local midnight, a day and hour's own moment; 0 for none."""
    if value in (None, ""):
        return 0
    try:
        kind, text = moment(value)
    except (TypeError, ValueError) as e:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"{value!r} is not a day (YYYY-MM-DD) or a day and an hour: {e}") from None
    return int(time.mktime(time.strptime(text, MOMENT_FORMAT if kind == "time" else "%Y-%m-%d")))


def days_at(items, key):
    """ITEMS (a list of mappings) with each one's KEY read as a day, "YYYY-MM-DD" or ""
    when it has none: a list of settings each with its own day (an acknowledged alert's
    until) reaches its tool as text whatever YAML read."""
    return [{**item, key: day(item.get(key))} for item in items or []]


class FilterModule:
    def filters(self):
        return {"day": day, "day_start": day_start, "moment_start": moment_start, "days_at": days_at}
