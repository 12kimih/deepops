"""notices: when a person is told, for every tool that tells people something.

    keys = due(current, told, now, clear=CLEARED, seen=True)
    ... tell each of keys; once a notice reached them:  told[key] = now

A person is told once of each thing, by its kind (KINDS):
- an action (a program ended, a job cancelled): once, in one DM per person per run of the
  unit that did it, the run's actions together;
- a state (new logins refused, outbound connections refused, an enforced disk hard
  limit reached): once at its start, and again only after it cleared, its condition
  absent for CLEARED seconds, the time every alert keeps firing after its condition
  last held (keep_firing_for; tests/monitoring/test_alert_rules.py reads it here);
- an event with a date (a removal date, a maintenance window's cancel): once.
Nothing is told again while it lasts, and no DM comes at a warning level.

TOLD ({key: Unix time}) is the caller's, kept in its state file; a key is a person, or a
person and what they are told about. A key in CURRENT is due when it is not in TOLD.
With SEEN, each key of TOLD still current is marked seen at NOW, so a key gone from
CURRENT for CLEAR seconds is forgotten and is due again once it is back (a state that
cleared and came back). Without SEEN TOLD keeps the time of the notice, and a key gone
is forgotten CLEAR seconds after it (an event's record); CLEAR None keeps it for ever.
An alert stops firing only after keep_firing_for without its condition, so a key read
from the alerts is forgotten as soon as its alert is gone (clear 0).

A person is sent a DM only of what a rule did, or will do on a date, where it acts.
A rule on report, or a thing an end failed to end, reaches the
administrators alone: their alert, their list of what would have been done, or the
record of notices (RECORD below; Slack.record), never the person, who sees it in
`usage`. Each tool keeps to it where it acts (cluster_tools.enforcement.acts;
cluster_tools.person_alerts.told for the alerts).

    error = attempt(marks, now, send, token)   a notice tried, its first time recorded
    attempt(..., delivered=True)               its time recorded once it reached them

A removal waits for a notice that reached its person, its grace period counted from the
delivery (delivered=True): someone not linked to Slack or Slack away
keeps their files, counted for the administrators. A cluster that tells no one refuses
this wait with a cleanup on enforce; only cluster_removal_requires_notice false (the site
tells its people another way) lets a removal wait on no notice. Any other measure waits
on no notice (a cancel: cluster_tools.ladder).
Each mark is (times, key, missed), dictionaries of the caller's state: the first
attempt's time (with delivered, the first delivery's) is times[key], which a retry
never moves, and missed[key] says why nobody got it, until a retry does. The caller saves both before a later run may act, so a run
that never tried, or whose record was lost, is no notice.

    medium = channel(cfg["notify_medium"], "notify_medium", path)   at load: checked
    tells(medium)                                                    whether anyone is told
    made(medium, record)                                             whether a notice is made

Whether a person is told at all is the cluster's one switch (cluster_notify_medium,
roles/deploy_defaults), each tool's notify_medium setting: slack, a DM; or none, nobody is
told: no notice or repeat is tried, and a measure needs none before it. Who is
told is all it says: where the administrators see an alert or a report is theirs
(roles/slack_defaults), the same under none.

Whether a notice is made is another question (made()): where anyone is told, or where the
administrators keep the record of what people are told (RECORD: cluster_tools.slack.DmLog,
slack_dm_log_channel). On none with a record each notice is written there and reaches no
person, at the same tiers, so the administrators of every cluster read who a rule named,
for what and how often. A record is never a notice to the person: no measure counts it as
one. Python 3.9 or newer, standard library only.
"""

from .config import ConfigError
from .slack import NotDelivered

# How the cluster tells a person of a rule (cluster_notify_medium): a Slack DM, or nobody
# is told (the published policy page is the notice).
SLACK, NONE = "slack", "none"
CHANNELS = (SLACK, NONE)

# What each DM kind is (the module): the one place it is decided.
ACTION, STATE, EVENT = "action", "state", "event"
# How long a state's condition stays absent before it has cleared: every alert's
# keep_firing_for (tests/monitoring/test_alert_rules.py holds the rule files to it).
CLEARED = 15 * 60
KINDS = {
    "ssh-block": STATE,  # new logins refused (cluster_tools.ssh_rate)
    "outbound-connections": STATE,  # new outbound connections refused past the per-user limit
    "disk-hard": STATE,  # an enforced disk hard limit reached: writes fail
    # what a rule ended or cancelled (cluster_tools.person_alerts outcome)
    "tunnel": ACTION,
    "gpu-outside-job": ACTION,
    "process-outside-job": ACTION,
    "login-leftovers": ACTION,
    "login-load": ACTION,
    "container-outside-slurm": ACTION,
    "gpu-per-node": ACTION,
    "unrunnable-job": ACTION,  # the administrators' record alone (person_alerts.QUIET)
    "login-limits": ACTION,  # a login process the kernel killed at the memory limit
    "scratch-purge": EVENT,  # files to be removed on a date (cluster_tools.scratch_space)
    # jobs a maintenance window will cancel at its start (cluster_tools.maintenance_window): once
    # when the window is first seen, once a day before
    "maintenance-cancel": EVENT,
    "maintenance-cancelled": ACTION,  # the jobs its start cancelled, after the cancel
    "maintenance-move": EVENT,  # jobs working under a directory a window moves, with the new path
}


def channel(value, name="notify_medium", where=""):
    """VALUE as a channel (CHANNELS), checked: anything else is a ConfigError naming
    WHERE and NAME."""
    if value not in CHANNELS:
        prefix = f"{where}: " if where else ""
        raise ConfigError(f"{prefix}{name} is one of {', '.join(CHANNELS)}, not {value!r}")
    return value


def tells(value):
    """Whether a cluster on channel VALUE tells a person anything."""
    return value != NONE


def made(value, record):
    """Whether a notice is made at all on channel VALUE: someone is told, or the
    administrators keep a RECORD of it (a channel and a token to write it with)."""
    return tells(value) or bool(record)


# Why nobody got a notice where there is nothing to send it with (no token): missed[key].
OFF = "off"


def attempt(marks, now, send, token=True, delivered=False):
    """Try a notice with SEND() and record it in MARKS; None once it was delivered, else the
    error. The one place a notice counts as tried: every attempt is recorded, its time
    first, whatever came of it, so a measure that follows its notice never waits on one;
    with DELIVERED its time only once it reached the person (a removal's gate).
    Without a TOKEN nothing is sent and the notice is recorded as tried and missed (OFF);
    any failure of SEND is recorded as missed, never raised. Only a dry run records
    nothing: it tried nothing."""
    if not token:
        error = NotDelivered("no Slack token: nobody is told", code=OFF)
    else:
        error = None
        try:
            send()
        except Exception as e:  # noqa: BLE001 - a notice that failed is missed, never a stopped measure
            if getattr(e, "code", None) == "dry_run":
                return e
            error = e
    for times, key, missed in marks:
        if told_at(times, key) is None and (error is None or not delivered):
            times[key] = now
        if error is None:
            missed.pop(key, None)
        else:
            missed[key] = OFF if getattr(error, "code", None) == OFF else str(error)
    return error


def told_at(told, key):
    """KEY's last notice in TOLD, or None (never, or a damaged entry)."""
    at = told.get(key)
    return at if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def due(current, told, now, clear=CLEARED, seen=True):
    """The keys of CURRENT (in its order) to tell this run, by TOLD; see the module."""
    current = list(current)
    for key in set(told) - set(current):
        at = told_at(told, key)
        if at is None or (clear is not None and now - at >= clear):
            del told[key]
    out = [key for key in current if told_at(told, key) is None]
    if seen:
        for key in current:
            if told_at(told, key) is not None:
                told[key] = now
    return out
