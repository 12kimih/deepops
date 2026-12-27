"""dates: every date, time and period a message of the cluster shows, in one form (the weekly status message's period read "MM-DD HH:MM ~ MM-DD HH:MM", with no
year, beside the day messages' "YYYY-MM-DD"). ISO 8601's calendar date and the 24-hour
clock, in local time:

    day(t)              -> "2026-12-07"
    minute(t)           -> "2026-12-07 14:00"
    second(t)           -> "2026-12-07 14:00:05": an entry of a log, told apart by it
    moment(t, now)      -> "14:00" when T is on the local day of NOW (the moment the
                           message stands at), else "2026-12-08 01:00": a clock alone
                           is read as that day's (a cancel at 01:00
                           posted at 23:00 read as earlier the same day); weekday=True
                           writes another day as weekday_minute does
    period(start, end)  -> "2026-11-30 14:00 ~ 2026-12-07 14:00"
    days(start, end)    -> "2026-11-30 ~ 2026-12-06": whole days, END the midnight after the last
    listed(of)          -> "2026-12-10 ~ 2026-12-15, 2026-12-20": the days OF, those in a row as one
    weekday_minute(t)   -> "2026-12-09(수) 02:00": a moment people plan by (a maintenance
                           window's notice), the weekday beside the date
    rounded(text)       -> TEXT with each duration Prometheus wrote in it in two units at
                           most, as an alert's message has them: "3h 12m 5s" is "3h 12m"
    week(t)             -> "2026-W49": an ISO week, for a key that holds one
    month(t)            -> "2026-11": a calendar month (the monthly status message's)

T is a Unix time (seconds), a datetime or a date (its first minute). A key or a record that holds a day (a kept
message's "disk-day 2026-12-07") takes day() too, so it reads as the message does.
tests/cluster-tools-lib/test_dates.py fails on a date formatted anywhere else in the
cluster's code (strftime or a date format in an f-string), but for what no message shows
(a command's output, a file's name, an API's format), each named there with why.
Python 3.9 or newer, standard library only.
"""

import re
from datetime import date, datetime, time, timedelta

from . import i18n

WEEKDAYS = "월화수목금토일"
WEEKDAYS_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY = "%Y-%m-%d"
CLOCK = "%H:%M"
MINUTE = f"{DAY} {CLOCK}"


def _local(t):
    if isinstance(t, datetime):
        return t
    if isinstance(t, date):  # a day: its first minute
        return datetime.combine(t, time())
    return datetime.fromtimestamp(t)


def day(t):
    return _local(t).strftime(DAY)


def minute(t):
    return _local(t).strftime(MINUTE)


def second(t):
    return _local(t).strftime(f"{MINUTE}:%S")


def moment(t, now, weekday=False):
    at, ref = _local(t), _local(now)
    if at.date() == ref.date():
        return at.strftime(CLOCK)
    return weekday_minute(at) if weekday else minute(at)


def period(start, end):
    return f"{minute(start)} ~ {minute(end)}"


def days(start, end):
    return f"{day(start)} ~ {day(_local(end) - timedelta(days=1))}"


def listed(of):
    rows = []
    for t in sorted(of):
        if rows and rows[-1][-1] + timedelta(days=1) == t:
            rows[-1][1:] = [t]
        else:
            rows.append([t])
    return ", ".join(" ~ ".join(map(day, row)) for row in rows)


def weekday_minute(t):
    at = _local(t)
    names = WEEKDAYS_EN if i18n.current() == i18n.EN_LANG else WEEKDAYS
    return f"{at.strftime(DAY)}({names[at.weekday()]}) {at.strftime(CLOCK)}"


# A duration as Prometheus' humanizeDuration writes it, past its first two units
# (roles/alertmanager files/slack.tmpl slack.escape does the same).
_FINE = re.compile(r"\b(\d+d \d+h|\d+h \d+m|\d+m)(?: \d+[ms])+\b")


def rounded(text):
    return _FINE.sub(r"\1", text)


def week(t):
    return _local(t).strftime("%G-W%V")


def month(t):
    return _local(t).strftime("%Y-%m")
