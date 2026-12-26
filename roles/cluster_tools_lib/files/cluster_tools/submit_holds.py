"""submit_holds: who may not submit Slurm jobs for now, and why, for job_submit.lua.

    submit-holds CONFIG.json     write the holds file and its metrics (as root, on a
                                 controller, every few minutes)

Held, their new jobs refused with the reason while running jobs go on:
- a person past their membership's end (`ends`: login -> {ends, login_expires}, the
  roster's people_leaving): from the day after `ends`, local time, with no deploy; their
  login stops on login_expires; they move their files before then. Needs no Prometheus.
- with `disk`, a person at a disk hard limit the kernel enforces (cluster_tools.disk_report:
  the disk quota metrics, as the daily disk report reads them), until they free space
  there. A limit announced and not enforced yet (its "from" day, roles/disk_quota) holds
  no one: the grace a site gives everyone already past it.

The file is a line "generated <unix time>", then "<uid> <reason>" per person held; the
rendered job_submit.lua reads it at most once a minute and trusts it for `max_age`
seconds (submit_holds_max_age), so a writer that stopped holds no one once it is stale;
the metrics carry `max_age` for the alert that says so first (SubmitHoldsStale). A run that cannot read Prometheus still writes the ends holds and
keeps the last file's disk holds until the last good read (its own metrics' last success)
is `max_age` old, exits 3 and leaves the metrics (so the alert fires). A host whose disk
figures stopped (disk_quota_last_success_timestamp_seconds, FRESH) holds no one: whoever
freed space there since could not be seen to (DiskQuotaMetricsStale says it).
A login the host cannot resolve is said on standard error and counted. Whether its account
is gone or the directory does not answer cannot be told (accounts.unnamed), so while there
is one, the last file's holds of UIDs without a name here stand as they were: until
2026-12-26 a silent directory lifted the hold of everyone it holds.

CONFIG: prometheus_url, file (the holds), disk, ends, textfile (node_exporter's), max_age
(optional: a config written before it gives no such metric); disk_from, retired (each
limit has its own day), is accepted and read by nothing until the role rewrites it.
Python 3.9 or newer, standard library only.
"""

import pwd
import sys
import time

from . import accounts, config, dates, disk_report
from .cli import run_main
from .exits import CANNOT_RUN, OK, UNKNOWN
from .files import read_textfile, write_atomic
from .prom import key, parse, render
from .prometheus import Error as PrometheusError
from .prometheus import Prometheus

CONFIG_KEYS = {
    "prometheus_url": str, "file": str, "disk": bool, "ends": dict, "textfile": str,
}  # fmt: skip
CONFIG_OPTIONAL = {"max_age": int, "disk_from": (int, float)}
# How an ends hold's reason begins: what a run that could not read the disk metrics
# tells apart from the disk holds it keeps.
ENDED = "Your membership ended on"
# How a disk hold's reason begins (the user docs quote both, scripts/docs/site_facts.py).
DISK_HELD = "Your disk use on"
FRESH = 3600  # seconds: DiskQuotaMetricsStale's own (roles/prometheus rules disk-quota.yml)
MAX_AGE = 1800  # submit_holds_max_age's default (roles/deploy_defaults): how long kept disk holds stand under a config written before max_age


def load_config(path):
    """The config, checked whole (cluster_tools.config)."""
    return config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)


def uid_of(login):
    try:
        return pwd.getpwnam(login).pw_uid
    except KeyError:
        return None


def disk_holds(data):
    """{login: reason} for everyone at a disk hard limit in DATA (disk_report.collect),
    the worst of their filesystems, on the hosts whose figures are young (FRESH)."""
    out = {}
    for row in disk_report.over_warn(data):
        if data["now"] - data["reported"].get(row[0], 0) > FRESH:
            continue
        # In English, as every message sbatch shows (job_submit.lua); the figures are the
        # notices' own (disk_report.amounts).
        place, what, used, level, kind, _ = disk_report.amounts(row)
        figure = disk_report.size if what == "space" else (lambda n: f"{n:,.0f} files")
        cure = "free space there" if what == "space" else "have fewer files there (pack small ones into one)"
        if kind == "hard" and disk_report.enforced(row[3]) and row[2] not in out:
            out[row[2]] = (
                f"{DISK_HELD} {place} is {figure(used)}, at the hard limit {figure(level)}: writes"
                f" there fail now. New jobs are held until you {cure}"
                f" (`{disk_report.USAGE}` shows it); running jobs go on."
            )
    return out


def ends_holds(ends, now):
    """{login: reason} for everyone past their end NOW (the day after `ends`, local)."""
    today = dates.day(now)
    return {
        login: (
            f"{ENDED} {e['ends']}. New jobs are refused; your login stops on"
            f" {e['login_expires']}: move your files away before then."
        )
        for login, e in sorted(ends.items())
        if str(e.get("ends", "")) and today > str(e["ends"])
    }


def holds(data, cfg, now, uid=None):
    """({uid: reason}, [login]): everyone held NOW, past their end or (with disk, when DATA
    was read) at an enforced disk hard limit, and those of them without an account here. An
    end goes first: it is the lasting one."""
    uid = uid or uid_of
    reasons = {}
    if cfg["disk"] and data is not None:
        reasons.update(disk_holds(data))
    reasons.update(ends_holds(cfg["ends"], now))
    out, unknown = {}, []
    for login, why in sorted(reasons.items()):
        n = uid(login)
        if n is None:
            unknown.append(login)
        else:
            out[n] = why
    return out, unknown


def last_holds(path):
    """{uid: reason} of the holds in the file at PATH, none where there is no file yet. One
    that cannot be read raises: the run ends, and the file stands."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()[1:]
    except FileNotFoundError:
        return {}
    split = (line.partition(" ") for line in lines)
    return {int(uid): why for uid, _, why in split if uid.isdigit()}


def kept(last, unknown, disk):
    """The holds of LAST (last_holds) that stand in this run: the disk ones when DISK (their
    source did not answer), and, while UNKNOWN logins have no account here, those of UIDs
    without a name."""
    return {
        uid: why
        for uid, why in last.items()
        if (disk and not why.startswith(ENDED)) or (unknown and accounts.unnamed(accounts.name_of(uid)))
    }


def last_success(path):
    """When a run last read everything, from its own metrics at PATH; 0 when not known."""
    return float(parse(read_textfile(path)).get(key("submit_holds_last_success_timestamp_seconds"), 0))


def text(held, now):
    """The holds file: its stamp, then a line per uid (a reason is one line)."""
    lines = [f"generated {int(now)}"]
    lines += [f"{uid} {' '.join(why.split())}" for uid, why in sorted(held.items())]
    return "\n".join(lines) + "\n"


def metrics(held, cfg, now, unknown=()):
    values = {
        key("submit_holds_people"): len(held),
        key("submit_holds_unnamed_people"): len(unknown),
        key("submit_holds_last_success_timestamp_seconds"): int(now),
    }
    if "max_age" in cfg:
        values[key("submit_holds_max_age_seconds")] = cfg["max_age"]
    return render(values)


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    if len(args) != 1:
        print("usage: submit-holds CONFIG.json", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(args[0])
        now = time.time()
        data, failed, disk = None, False, False
        if cfg["disk"]:
            try:
                data = disk_report.collect(Prometheus(cfg["prometheus_url"]), now)
            except PrometheusError as e:  # the ends holds still go out; the disk ones stay
                print(f"submit-holds: {e}", file=sys.stderr)
                failed = True
                disk = now - last_success(cfg["textfile"]) <= cfg.get("max_age", MAX_AGE)
        found, unknown = holds(data, cfg, now)
        standing = kept(last_holds(cfg["file"]), unknown, disk)
        held = {**standing, **found}
        if unknown:
            print(
                f"submit-holds: no account here: {', '.join(unknown)} (gone, or the directory does not"
                f" answer); {len(set(standing) - set(found))} holds of the last run stand",
                file=sys.stderr,
            )
        write_atomic(cfg["file"], text(held, now), mode=0o644)
        if failed:
            return UNKNOWN
        write_atomic(cfg["textfile"], metrics(held, cfg, now, unknown), mode=0o644)
        return OK

    return run_main("submit-holds", body)


if __name__ == "__main__":
    sys.exit(main())
