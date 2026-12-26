"""forbidden: ending what a rule forbids on this host, and saying that it was ended.

    end(pid, start, judge)                 -> one process: SIGTERM, then SIGKILL after GRACE:
                                              whether it is gone (pidfd, judged again first)
    act(mode, rule, found, end_one, log)   -> (the ones ended, the ones left): FOUND ended on
                                              enforce, all of them left on report
                                              or of nobody the host can name
    say(line)                              -> a line of what a run did, read or not
    ended_series(rule, ended, kept, now)   -> {series: when it was ended}, KEEP seconds long
    start_of(stat), running_for(stat, up)  -> a process's start time; how long it has run

A rule that forbids a thing ends it at once: the program that measures
the thing on its host ends what it found in the same run (cluster_tools.egress_metrics a
tunnel program, cluster_tools.host_evidence a process on a GPU in no job and a container
outside Slurm, stopped and never removed), so what is forbidden is judged once. What it
ended is published as

    rule_ended_timestamp_seconds{rule, user, process[, device]}

for KEEP seconds after, kept from one run to the next in the producer's own textfile. An
alert reads it, the person is told from that alert (cluster_tools.person_alerts) and the
administrators read it in the notices' record. What is still there after a run is in the
producer's own measure: a rule on report, or a process that would not end. That is the
alert that was there before.

Each rule's MODE is the site's ("enforce" or "report": cluster_end_tunnels and the like, roles/
deploy_defaults). No person is exempt (the jobs-only rule's own list
aside, roles/node_user_policy). Nothing is ended of anybody the host cannot name
(accounts.unnamed: the directory does not answer, or for some only, or the account is
gone): who is exempt is known by name, and until 2026-12-26 a silent directory made an
exempt administrator a number, no name of the list, whose processes were ended. The run
says so and publishes, while it is so,

    rule_unnamed_accounts{rule}    the accounts RULE left alone for having no name

which an alert reads (RuleKnowsNoName). The accounts outside the people's UIDs are never
touched: the caller leaves them out of FOUND, and its JUDGE, asked again right
before the signal, refuses anything that is no longer what it was. A process is signalled
through a pidfd opened before that check, so nothing else can take the pid in between.
Python 3.9 or newer, standard library only.
"""

import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import accounts, enforcement, procfs, prom

# How long a process has to end after SIGTERM before SIGKILL, and how often it is looked at.
GRACE = 10.0
POLL = 0.2
WORKERS = 16  # how many are ended at a time
SERIES = "rule_ended_timestamp_seconds"
UNNAMED = "rule_unnamed_accounts"
# How long an end is published: the alert that tells the person stands well within it.
KEEP = 3600


def say(line):
    """LINE on standard output, where a run says what it ended. A reader that went away ends
    nothing: the processes are gone by then, and a run that stopped at the line never
    published them, so neither the person nor an administrator was told. The rest of the
    run is said to nobody."""
    try:
        print(line)
    except BrokenPipeError:
        nobody = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nobody, sys.stdout.fileno())  # what waits in the buffer goes there at the exit
        os.close(nobody)


def stat_fields(stat):
    """The fields of /proc/<pid>/stat from the third (state) on: comm, the second, may hold
    spaces and parentheses, and they follow its last ")"."""
    return stat[stat.rindex(")") + 1 :].split()


def start_of(stat):
    """When the process of STAT (/proc/<pid>/stat) started, in clock ticks since boot: with
    the pid, which process it is (a reused pid is another)."""
    return stat_fields(stat)[19]


def running_for(stat, uptime):
    """For how many seconds the process of STAT has run, UPTIME seconds after the boot."""
    return uptime - int(start_of(stat)) / os.sysconf("SC_CLK_TCK")


def gone(proc_root, pid, start):
    """Whether the process PID that started at START (start_of) has ended: nothing has the
    pid, another process does, or only its exit status is left (a zombie)."""
    stat = procfs.read(os.path.join(proc_root, str(pid), "stat"))
    return not stat or start_of(stat) != str(start) or stat_fields(stat)[0] in ("Z", "X")


def end(pid, start, judge, proc_root="/proc", grace=GRACE, clock=time.monotonic, sleep=time.sleep):
    """End the process PID that started at START: SIGTERM, then SIGKILL once GRACE seconds
    passed with it still there, then GRACE seconds more for it to go. Whether it is gone: a
    process in uninterruptible sleep (state D in proc(5)) takes no signal until that wait
    ends, so a sent SIGKILL is not an ended process. JUDGE() is asked once the pidfd is
    open, and raises for a process that may not be ended (any more); OSError when it
    cannot be signalled."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    try:
        if gone(proc_root, pid, start):
            return True  # ended, and the pid may be another's by now
        judge()
        for sig in (signal.SIGTERM, signal.SIGKILL):
            signal.pidfd_send_signal(fd, sig)
            until = clock() + grace
            while not gone(proc_root, pid, start):
                if clock() >= until:
                    break
                sleep(POLL)
            else:
                return True
        return False
    except ProcessLookupError:
        return True
    finally:
        os.close(fd)


# {rule: the accounts without a name this run left alone} (act), for ended_series.
_SPARED = {}


def act(mode, rule, found, end_one, log):
    """Carry out RULE on FOUND (what this run found of it, each a mapping with "user" and
    "what"): on enforce END_ONE(item) ends each, WORKERS at a time (a unit's time is
    short and one may take twice GRACE), one that fails or stays being left; on report
    all are left, and so is what is of an account without a name (accounts.unnamed), but
    one that says it is "listed": known by its number from a list of the site's own.
    (ended, left). Each end and each failure is one line to LOG, and the accounts
    without a name are one."""
    everything = list(found)
    if not everything or not enforcement.acts(mode):
        return [], everything
    spared, found = [], []
    for item in everything:
        (spared if accounts.unnamed(item["user"]) and not item.get("listed") else found).append(item)
    said = _SPARED.setdefault(rule, set())
    news = {i["user"] for i in spared} - said
    if news:
        said |= news
        log(
            f"{rule}: nothing ended of UID {', '.join(sorted(news, key=int))}: no name here"
            " (the directory does not answer, or the account is gone)"
        )

    def attempt(item):
        try:
            return (True, "ended") if end_one(item) else (False, "still there after SIGKILL")
        except OSError as e:
            return False, f"not ended: {e}"

    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(attempt, found))
    for item, (_, said) in zip(found, results):
        log(f"{rule}: {item['what']} of {item['user']}: {said}")
    return ([i for i, (done, _) in zip(found, results) if done],
            spared + [i for i, (done, _) in zip(found, results) if not done])  # fmt: skip


def ended_series(rule, ended, kept, now):
    """{series key: when}: the ends of RULE to publish: those of this run (ENDED, each the
    labels of one: user, process and, for a card, device) at NOW, and those KEPT (the
    producer's last textfile, prom.parse) younger than KEEP seconds. With them the count
    of the accounts without a name RULE left alone in this run (act)."""
    spared = _SPARED.pop(rule, None)
    out = {prom.key(UNNAMED, rule=rule): len(spared)} if spared else {}
    for key, at in kept.items():
        name, labels = key
        if name == SERIES and dict(labels).get("rule") == rule and 0 <= now - float(at) < KEEP:
            out[key] = int(float(at))
    for labels in ended:
        out[prom.key(SERIES, rule=rule, **labels)] = int(now)
    return out
