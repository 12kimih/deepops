"""notices: when a person is told again, for every tool that tells people something.

    repeat = repeat_seconds(kind, table)   # KIND's tier in TABLE (notice_repeat_hours)
    keys = due(current, told, now, repeat, leeway=0, forget=None)
    ... tell each of keys; once a notice reached them:  told[key] = now

Every DM repeats by one of three tiers (owner 2026-12-03), decided here for each kind
(KINDS): a resource held from others now (an idle GPU, new SSH sessions) every hour; a
limit reached (writes failing) every day; an event (a removal date, a maintenance
window's cancel) once. The hours of each are the site's (TABLE, DEFAULT_HOURS). No DM
comes at a warning level any more (owner 2026-12-14: a disk warn level, the I/O rule
before its cancel); the warning tier is retired (RETIRED_TIERS).

A person is sent a DM only of what a rule did, or will do on a date, where it acts
(owner 2026-12-14). A rule on report, or a thing an end failed to end, reaches the
administrators alone: their alert, their list of what would have been done, or the
record of notices (RECORD below; Slack.record), never the person, who sees it in
`usage`. Each tool keeps to it where it acts (cluster_tools.enforcement.acts;
cluster_tools.person_alerts.told for the alerts).

TOLD ({key: Unix time of the last notice}) is the caller's, kept in its state file; a
key is a person, or a person and what they are told about. A key in CURRENT is due when
it was never told, or when REPEAT seconds have passed since its last notice (None: told
once). LEEWAY lets a notice go that much early, for a timer that runs a little earlier
some days, so a daily run's weekly notice never slips a day. A key no longer current
stays in TOLD until FORGET seconds (by default REPEAT, less LEEWAY) have passed since its
notice: a state that dips under its level for one run and comes back is not told again
sooner than REPEAT (2026-12-03: forgetting at once re-told a person whose share hovered
at the level every few runs).

    error = attempt(marks, now, send, token)   a notice tried, its first time recorded

A removal with a grace period after its notice comes that long after the notice was
first tried, delivered or not (owner 2026-12-07): someone not linked to Slack, Slack
away, or no token at all stops no rule. A cancel waits on no notice (cluster_tools.ladder).
Each mark is (times, key, missed), dictionaries of the caller's state: the first
attempt's time is times[key], which a retry never moves, and missed[key] says why nobody
got it, until a retry does. The caller saves both before a later run may act, so a run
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

# The tiers with a repeat, in hours by default (the site's notice_repeat_hours).
DEFAULT_HOURS = {"resource": 1, "limit": 24}
# Tiers a site's table may still name, accepted and read by nothing, with the day each was
# retired, as a tool's CONFIG_RETIRED keys are (cluster_tools.config): every config the
# role wrote before holds the role's default table, warning included.
RETIRED_TIERS = {"warning": "2026-12-14"}
EVENT = "event"  # told once
TIERS = (*DEFAULT_HOURS, EVENT)
# Each DM kind's tier: the one place it is decided.
KINDS = {
    "ssh-block": "resource",  # new logins refused (cluster_tools.ssh_rate)
    "tunnel": "resource",  # a tunnel program running (cluster_tools.person_alerts)
    "gpu-outside-job": "resource",  # a process holding a GPU in no Slurm job
    "process-outside-job": "resource",  # any process of a person in no job on a jobs-only node
    "outbound-ssh": "resource",  # outbound SSH connections refused past the per-user limit
    # a job holding a number of GPUs on a node outside the site's counts: once per job
    # and node, as long as the job holds them
    "gpu-per-node": EVENT,
    "container-outside-slurm": "resource",  # a person's container outside Slurm, counted every minute
    "disk-hard": "limit",  # an enforced disk hard limit reached: writes fail
    "scratch-purge": EVENT,  # files to be removed on a date (cluster_tools.scratch_space)
    # jobs a maintenance window will cancel at its start (cluster_tools.maintenance_window): once
    # when the window is first seen, once a day before
    "maintenance-cancel": EVENT,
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


def attempt(marks, now, send, token=True):
    """Try a notice with SEND() and record it in MARKS; None once it was delivered, else the
    error. The one place a notice counts as tried: every attempt is recorded, its time
    first, whatever came of it, so a measure that follows its notice never waits on one.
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
        if told_at(times, key) is None:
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


def repeat_seconds(kind, table=None):
    """How often a notice of KIND is told again, in seconds, by its tier's hours in TABLE
    ({tier: hours}, the site's; DEFAULT_HOURS for any missing); None for an event."""
    tier = KINDS[kind]
    if tier == EVENT:
        return None
    return float({**DEFAULT_HOURS, **(table or {})}[tier]) * 3600


def check_table(table):
    """TABLE's problems as text ("" when none): only the tiers with a repeat, each a
    number of hours above 0, and RETIRED_TIERS, which are taken out of TABLE unread."""
    for tier in RETIRED_TIERS:
        table.pop(tier, None)
    unknown = sorted(set(table) - set(DEFAULT_HOURS))
    if unknown:
        return f"unknown tiers {unknown} (known: {sorted(DEFAULT_HOURS)})"
    bad = sorted(
        k for k, v in table.items() if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0
    )
    return f"tiers {bad} need a number of hours above 0" if bad else ""


def due(current, told, now, repeat, leeway=0, forget=None):
    """The keys of CURRENT (in its order) to tell this run, by TOLD; see the module. REPEAT
    is seconds, None (told once), or a function of a key to either, for a record whose keys
    are of several kinds (repeat_seconds)."""
    current = list(current)
    every = repeat if callable(repeat) else (lambda key: repeat)

    def kept(key):
        if forget is not None:
            return forget
        seconds = every(key)
        return float("inf") if seconds is None else seconds - leeway

    for key in set(told) - set(current):
        at = told_at(told, key)
        if at is None or now - at >= kept(key):
            del told[key]
    out = []
    for key in current:
        at, seconds = told_at(told, key), every(key)
        if at is None or (seconds is not None and now - at >= seconds - leeway):
            out.append(key)
    return out
