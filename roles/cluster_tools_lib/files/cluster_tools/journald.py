"""journald: how far back this host's system journal reaches, for Prometheus, and each
of deepops' tmpfiles.d age rules (cluster_tools.tmpfiles_age).

    journal-retention TEXTFILE DAYS [TMPFILES_GLOB]

journald deletes its oldest file when the journal passes SystemMaxUse or SystemMaxFiles
(roles/journald), whatever its age: on a busy login host one person's session churn
and a file per user cut the system journal to 11 hours (2026-11-27), unseen until a
look back found nothing. This reads `journalctl --system --header` (each file's head
entry, small, never the entries) and writes, through write_atomic:

    journald_entries_since_seconds       when the oldest kept system entry was written
    journald_retention_target_seconds    DAYS, the retention the role sizes the journal for
    journald_retention_last_success_timestamp_seconds   this run

JournalRetentionShort fires on loss happening now: the oldest entry moved forward (a
file deleted) lately while the journal reaches back less than the target. A journal
still filling keeps its oldest entry and stays quiet.

With TMPFILES_GLOB (the tmpfiles.d files deepops writes), the same file also carries
tmpfiles_age's series for every age rule in them: the opposite failure, a retention
that removes nothing (RetentionRuleBehind). On the log server, whose tree one of those
rules ages (LOG_SERVER_RULES), also when each host's last line came:

    rsyslog_server_client_last_line_timestamp_seconds{client}   client: the tree's directory
                                         of that host (its name's first label)

so one host that stopped sending is said (LogClientSilent), which its own old lines hid.
Python 3.9 or newer, standard library only.
"""

import math
import os
import re
import sys
import time

from . import proc, tmpfiles_age
from .cli import run_main
from .exits import CANNOT_RUN
from .files import matching, write_atomic
from .prom import key, render

TIMEOUT = 60
# The age rule of the log server's tree, <tree>/<client>/<day>/syslog.log
# (roles/rsyslog_server), and a day's directory in it.
LOG_SERVER_RULES = "deepops-rsyslog-server.conf"
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# journalctl --header: each file's head entry, its time in microseconds (the hex in
# parentheses).
_REALTIME = re.compile(r"^Head realtime timestamp: .*\(([0-9a-f]+)\)$", re.M)


def oldest(header):
    """The Unix time of the oldest head entry in HEADER (journalctl --header), or None
    for a journal without entries."""
    heads = []
    for block in header.split("File path: ")[1:]:
        real = _REALTIME.search(block)
        if real and int(real.group(1), 16):
            heads.append(int(real.group(1), 16) / 1e6)
    return min(heads) if heads else None


def textfile(head, days, now):
    values = {
        key("journald_retention_target_seconds"): int(days * 86400),
        key("journald_retention_last_success_timestamp_seconds"): int(now),
    }
    if head is not None:
        values[key("journald_entries_since_seconds")] = int(head)
    return render(values)


def last_lines(tree):
    """{client: when the last line of it was written} under the log server's TREE, by its
    two newest days (a line may still go to yesterday's file)."""
    out = {}
    for client in sorted(_names(tree)):
        days = sorted(n for n in _names(os.path.join(tree, client)) if _DAY.fullmatch(n))[-2:]
        times = []
        for day in days:
            try:
                times.append(os.stat(os.path.join(tree, client, day, "syslog.log")).st_mtime)
            except OSError:  # removed by its age since the look
                continue
        if times:
            out[client] = max(times)
    return out


def _names(directory):
    try:
        return os.listdir(directory)
    except (FileNotFoundError, NotADirectoryError):  # no log server's tree, or a file in it
        return []


def clients(paths):
    """last_lines' series for the log server's tree, where one of the tmpfiles.d files
    PATHS is its age rule."""
    values = {}
    for path in (p for p in paths if os.path.basename(p) == LOG_SERVER_RULES):
        with open(path, encoding="utf-8") as f:
            trees = [rule.path for rule in tmpfiles_age.rules(f.read())]
        for client, when in (row for tree in trees for row in last_lines(tree).items()):
            values[key("rsyslog_server_client_last_line_timestamp_seconds", client=client)] = int(when)
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        days = float(argv[1]) if len(argv) in (2, 3) else None
    except ValueError:
        days = None
    if days is None or not 0 < days < math.inf:  # nan is neither
        print("usage: journal-retention TEXTFILE DAYS [TMPFILES_GLOB]", file=sys.stderr)
        return CANNOT_RUN

    def body():
        rc, out, err = proc.outcome(["journalctl", "--system", "--header", "--no-pager"], timeout=TIMEOUT)
        if rc != 0:
            raise OSError(f"journalctl --header: {err or rc}")
        paths = matching(argv[2]) if len(argv) == 3 else []
        rules = render({**tmpfiles_age.values(paths), **clients(paths)})
        write_atomic(argv[0], textfile(oldest(out), days, time.time()) + rules)

    return run_main("journal-retention", body)


if __name__ == "__main__":
    sys.exit(main())
