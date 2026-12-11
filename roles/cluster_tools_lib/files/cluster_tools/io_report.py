"""io_report: each person's share of the disk time behind each measured NFS export, how
long they held it while others waited, and the rule's steps over that.

    report = collect(prometheus, mounts, minutes, window)
    heavy(report, seconds) -> the people holding a mount now, for SECONDS or more within the window
    targets(item, share)   -> their jobs to cancel, the largest first, until they are under SHARE
    saturated(report, busy, people) -> the mounts whose disk was busy past BUSY with nobody holding it
    user_key(item)         -> a person's notice key (cluster_tools.notices)
    judged_share(prom)     -> the share Prometheus' rule judges by, None without its rule
    parts(item)            -> their sources there, the largest first: jobs, login
                              processes and the rest of each node's logins
    dm_text(item, share, slow, window, cancel)   cancel_lines(jobs, at, after, now)
    report_lines(jobs, after)   the same of a cancel on report only
    cancelled_text(item, jobs, share, slow, window, after)
    notice_seconds(minutes, after_hours, warn_hours, channel) -> the time held their DM goes at
    slow_words(at), over_words(share, at, nodes) -> the rule's terms, in figures

Disk time is the one measure, and Prometheus does the sums (roles/prometheus rules
io-usage.yml): every source's I/O costed by the disk's measured model (io_fairness_models,
blk-iocost's linear model), its I/Os as well as its bytes, so a scan of small files
counts as the load it is. A person's share of a mount (SHARE) is their jobs' estimated
disk time there on every node (JOB) and their logins' on the NFS server (LOGIN), over
the disk's time, one second a second, or over everyone's together where the model makes
that more. A person holds a mount (HEAVY) while their share is the rule's share or more
and a client of that mount is slow (the NfsClientSlow alert's judgement): a share is a
load on the others only while someone waits (owner 2026-12-03; the disk was 60 to 80 %
busy through that day's stalls, so how busy it is does not tell). The rule's steps count
how long that held within the window, added up: a person's jobs together, however many
they split the load over, and stalls that come and go (owner 2026-12-04: one job at 37 %
of a person's 57 %, and a clock a 15-minute lull reset, never reached the cancel).
MOUNTS names the measured exports. It reads Prometheus and changes nothing;
cluster_tools.usage_report --io tells the people, cancels and records them for the
status channel's day message. Python 3.9 or newer, standard library only.
"""

from collections import defaultdict

from . import dates, enforcement
from .disk_report import host_of
from .notices import SLACK, tells
from .render import span
from .slack import escape
from .vocab import IO_OVER, IO_SHARE

JOB = "job_mount:disk_seconds:rate5m"
# Each job's part that is proven, not only estimated (0 where its node ran other
# people's jobs and its own fetches from storage do not bear the split out): what a
# cancel stands on (roles/prometheus rules io-usage.yml, job:io_split:proven).
PROVEN = "job_mount:disk_seconds_proven:rate5m"
LOGIN = "host_user_mount:login_disk_seconds:rate5m"
# A person's time the NFS server measured from a node they run no job on (a process
# outside Slurm there), where the rule judges by the server's measure: told, never
# cancelled (no job to cancel).
NODE = "host_user_mount:unjobbed_disk_seconds:rate5m"
SHARE = "user_mount:disk_share:ratio5m"
HEAVY = "user_mount:disk_share:heavy"
TOTAL = "mount:disk_seconds:rate5m"
BUSY = "mount:disk_busy:ratio5m"
SLOW = "host_mount_operation:nfs_response_seconds:slow"
# The response time past which SLOW holds, by mount (prometheus_nfs_client_slow_ms, the
# NfsClientSlow alert's), and the minutes its mean is taken over (the record's 5m): every
# text that says "slow" says this figure (owner 2026-12-04: "응답 지연" told no one how
# slow).
SLOW_AT = "deepops_nfs_client_slow_seconds"
SLOW_MINUTES = 5
# The minutes HEAVY judges over (the record's 15m: the share's mean, and a slow node
# within them), as the docs' rule page states it.
OVER_MINUTES = 15
# How finely the time a person held a mount is counted, and how lately counts as now
# (the records are 5-minute rates).
STEP = 60
NOW = 300


def quoted(value):
    """VALUE as a PromQL string literal."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _avg(prom, record, minutes, selector=""):
    return prom.query(f"avg_over_time({record}{selector}[{minutes}m])")


def held(prom, seconds, selector=""):
    """{(user, mount): seconds} each person held a mount (HEAVY) within the last SECONDS."""
    rows = prom.query(f"count_over_time({HEAVY}{selector}[{int(seconds)}s:{STEP}s]) * {STEP}")
    return {
        (r["metric"].get("user", ""), r["metric"].get("mountpoint", "")): float(r["value"][1]) for r in rows
    }


def collect(prom, mounts, minutes, window=0, user=None):
    """{"minutes", "window", "proven_known", "mounts": {mount: {"total", "busy", "slow":
    [host], "slow_at"}}, "people": [{user, mount, seconds, share, jobs: [(host, job_id,
    seconds)], proven: [(host, job_id, seconds)], logins: [(host, seconds)], nodes:
    [(host, seconds)], held, now, slow_at}]}: every person with any disk time on a mount of
    MOUNTS over the last MINUTES minutes (only USER's when given), the heaviest share
    first; held is how long they held the mount within the last WINDOW seconds, now
    whether they hold it at present; slow_at the response time (seconds) past which
    that mount's clients count as slow, None where Prometheus does not say; proven each
    job's part that is proven (PROVEN), and proven_known whether Prometheus' rules say it
    at all (False: they are older than this tool, and no part is proven)."""
    mounts = set(mounts)
    pick = f"{{user={quoted(user)}}}" if user else ""
    people = defaultdict(lambda: {"jobs": [], "logins": [], "proven": [], "nodes": []})
    job_rows, proven_rows = _avg(prom, JOB, minutes, pick), _avg(prom, PROVEN, minutes, pick)
    for rows, key in ((job_rows, "jobs"), (proven_rows, "proven")):
        for r in rows:
            m = r["metric"]
            if m.get("mountpoint") in mounts:
                people[(m.get("user", ""), m["mountpoint"])][key].append(
                    (host_of(m), m.get("job_id", ""), float(r["value"][1]))
                )
    for record, key in ((LOGIN, "logins"), (NODE, "nodes")):
        for r in _avg(prom, record, minutes, pick):
            m = r["metric"]
            if m.get("mountpoint") in mounts:
                people[(m.get("user", ""), m["mountpoint"])][key].append((host_of(m), float(r["value"][1])))
    shares = {(r["metric"].get("user", ""), r["metric"].get("mountpoint", "")): float(r["value"][1])
              for r in _avg(prom, SHARE, minutes, pick)}  # fmt: skip
    disks = {mount: {"total": 0.0, "busy": None, "slow": [], "slow_at": None} for mount in sorted(mounts)}
    for record, key in ((TOTAL, "total"), (BUSY, "busy"), (SLOW_AT, "slow_at")):
        for r in _avg(prom, record, minutes):
            if r["metric"].get("mountpoint") in disks:
                disks[r["metric"]["mountpoint"]][key] = float(r["value"][1])
    for r in _avg(prom, SLOW, minutes):
        slow = disks.get(r["metric"].get("mountpoint"), {}).get("slow")
        if slow is not None and host_of(r["metric"]) not in slow:
            slow.append(host_of(r["metric"]))
    for disk in disks.values():
        disk["slow"].sort()
    long = held(prom, window, pick) if window else {}
    lately = held(prom, NOW, pick) if window else {}
    rows = []
    for (who, mount), got in people.items():
        seconds = sum(s for *_, s in got["jobs"]) + sum(s for _, s in got["logins"] + got["nodes"])
        if not who or who == "root" or seconds <= 0:
            continue
        rows.append({"user": who, "mount": mount, "seconds": seconds, "share": shares.get((who, mount), 0.0),
                     "jobs": sorted(got["jobs"], key=lambda j: -j[2]), "proven": got["proven"],
                     "logins": sorted(got["logins"], key=lambda g: -g[1]),
                     "nodes": sorted(got["nodes"], key=lambda g: -g[1]),
                     "held": long.get((who, mount), 0.0), "slow_at": disks[mount]["slow_at"],
                     "now": lately.get((who, mount), 0.0) > 0})  # fmt: skip
    rows.sort(key=lambda r: (-r["share"], r["user"], r["mount"]))
    return {
        "minutes": minutes,
        "window": window,
        "mounts": disks,
        "people": rows,
        "proven_known": bool(proven_rows) or not job_rows,
    }


# The share HEAVY judges by and the slow nodes it needs at once, as Prometheus holds them
# (roles/prometheus publishes the site's slurm_usage_report_io_share and _io_slow_nodes
# for the record's rule): the one copy every reader of the rule takes, so the report's
# cancel and `usage` never judge by another (2026-12-09).
JUDGED = "deepops_io_heavy_share"
JUDGED_NODES = "deepops_io_heavy_slow_nodes"


def judged_share(prom):
    """The share Prometheus' rule judges holding a mount by (JUDGED), or None when it
    has none: its rules are older than this tool, and say nothing of who holds a disk."""
    rows = prom.query(f"max({JUDGED})")
    return float(rows[0]["value"][1]) if rows else None


def judged(prom):
    """{share, slow_nodes} of Prometheus' rule (JUDGED, JUDGED_NODES; one node where its
    rules predate the count), or None when it judges nobody (judged_share)."""
    share = judged_share(prom)
    if share is None:
        return None
    rows = prom.query(f"max({JUDGED_NODES})")
    return {"share": share, "slow_nodes": int(float(rows[0]["value"][1])) if rows else 1}


def heavy(report, seconds):
    """The people who hold a mount now and held it SECONDS or more within the window."""
    return [p for p in report["people"] if p["now"] and p["held"] >= seconds]


# A job counts toward a cancel only when its own part of the disk is this fraction of the
# rule's share or more: cancelling a smaller one changes nothing for the others (a person
# at the share by their logins, with jobs that hardly touch the mount, loses none).
MATERIAL = 0.2
# A node's logins as a source no process is named for, alone and beside named ones.
LOGINS = "로그인 노드 프로세스"
REST = f"그 외 {LOGINS}"
# A person's I/O the server measured from a computing node they run no job on.
OUTSIDE = "Slurm 잡 밖 프로세스"


def targets(item, share, gone=(), unnamed=(), unmeasured=None, unproven=None):
    """The sources of the person of ITEM to cancel (parts), the largest on the mount
    first, until what is left of their share is under SHARE, and only those that are a
    material part of it (MATERIAL of SHARE or more each): the jobs, and the login
    processes that are named (ITEM's procs, on the node that can end them). The rest of
    a node's logins is no one process and is passed over, but on the nodes of UNNAMED:
    a reader that cannot name processes (`usage io`, another account on another node)
    says a cancel is ahead for the logins the report will name. GONE: the ids
    (source_id) of the ones cancelled or ended already, whose I/O the mean still holds:
    no targets, and no part of what is left. A named process whose part is not measured
    (cluster_tools.login_procs: a figure behind it unread) is passed over too, and put
    in UNMEASURED (a list) when given: the cancel never rests on an unread figure.
    A job counts by its proven part only (its "proven"): its part of a node shared with
    other people that its own fetches do not bear out is no ground for a cancel; the
    jobs the estimate alone would have taken are put in UNPROVEN (a list) when given."""
    out = _pick(item, share, gone, unnamed, unmeasured, "proven")
    if unproven is not None:
        taken = {source_id(s) for s in out}
        unproven.extend(s for s in _pick(item, share, gone, unnamed, None, "share")
                        if "job" in s and source_id(s) not in taken)  # fmt: skip
    return out


def _pick(item, share, gone, unnamed, unmeasured, by):
    """targets() by each source's BY: "share" (the estimate) or "proven"."""
    # What went already is no part of what is left, though the mean still holds its I/O:
    # counted in, the next largest source would be warned of a cancel for a share the
    # person no longer has (a job cancelled or ended up to OVER_MINUTES ago).
    sources = parts(item)
    left = sum(s[by] for s in sources) - sum(
        s[by] for s in sources if "login" not in s and source_id(s) in gone
    )
    out = []
    for source in sorted(parts(item, gone), key=lambda s: -s[by]):
        if left < share or source[by] < MATERIAL * share:
            break
        if "proc" in source and not source["measured"]:
            if unmeasured is not None:
                unmeasured.append(source)
            continue
        if "job" in source or "proc" in source or source.get("login") in unnamed:
            out.append(source)
            left -= source[by]
    return out


def slow_words(at):
    """What "slow" is, in figures: a mount's mean response (over SLOW_MINUTES) past AT
    seconds (SLOW_AT); the bare word only where Prometheus names no figure."""
    return f"응답 시간 {at:g}초 초과" if at else "응답 지연"


def over_words(share, at, nodes=1):
    """What holding a mount (IO_OVER) is, in figures: a share of SHARE or more while
    NODES nodes' response there or more is past AT seconds. The rule's row says it (`usage io`,
    rules.io_limit); the DMs state the two measures beside it (measures)."""
    return f"{IO_SHARE} {percent(share)} 이상, {slow_words(at)} 노드 {nodes}대 이상"


def measures(item, share, slow):
    """The two measures of holding a mount, a bullet each, as the person of ITEM stands:
    their share against the rule's SHARE, and the nodes whose response is slow (SLOW;
    no line where none is named)."""
    lines = [f"- 내 {IO_SHARE}: {percent(item['share'])} (기준 {percent(share)})"]
    if slow:
        lines.append(f"- {slow_words(item.get('slow_at'))} 노드: {len(slow)}대")
    return lines


def source_id(source):
    """A source's id among the ones cancelled: a job's id, or a process's node and key
    ("pid:start time": a reused pid is another process); a node's or a login's own, which
    is never cancelled, by its kind and node."""
    if "job" in source:
        return source["job"]
    if "proc" in source:
        return f"{source['hosts'][0]} {source['proc']}"
    return f"{source['hosts'][0]} {'node' if 'node' in source else 'login'}"


def source_name(source):
    """A source as a text names it: a job by its id, a login process by its program and
    pid, and what of a node's logins no process is named for (LOGINS; REST beside named
    ones)."""
    if "job" in source:
        return f"잡 `{source['job']}`"
    if "proc" in source:
        return f"프로세스 `{escape(source['comm'])}` (PID {source['pid']})"
    if "node" in source:
        return OUTSIDE
    return REST if source["named"] else LOGINS


def source_line(source):
    """A source (parts, targets) as a bullet: where it runs, what it is and its share."""
    hosts = ", ".join(f"`{h}`" for h in source["hosts"])
    return f"- {hosts} {source_name(source)}: {percent(source['share'])}"


def notice_seconds(minutes, after_hours=0, warn_hours=0, channel=SLACK):
    """How long a person holds a mount, added up, before their DM goes: MINUTES while
    the cancel is off; with it on (AFTER_HOURS), the warning's step, WARN_HOURS of it
    ahead of the cancel, so the one DM says both (owner 2026-12-04: a notice, then a
    warning, then the cancel within one hour was a message too many). On a CHANNEL
    that tells no one there is no DM and no warning: MINUTES, when holding it is
    judged, whatever the cancel."""
    if after_hours > 0 and tells(channel):
        return (after_hours - warn_hours) * 3600
    return minutes * 60


def cancel_lines(jobs, at, after, now):
    """What the DM adds for a person whose sources JOBS (targets) the rule will cancel,
    as facts: the time held the cancel comes at (AFTER seconds), the clock time that is
    if they keep holding the mount (AT, its day too when not NOW's), and the jobs and processes. The cancel's guards (ladder.cancel_due,
    MATERIAL) only ever spare a job, so no text lists them (owner 2026-12-05: the
    conditions read as too many)."""
    return [f"자동 취소: 누적 {span(after)} (지속 시 {dates.moment(at, now)})",
            *(f"- {source_name(j)}" for j in jobs)]  # fmt: skip


# A cancel the site only records for now (the rule's mode for a kind of source: report).
REPORT_ONLY = enforcement.REPORT_ONLY


def report_lines(jobs, after):
    """What the DM adds for the sources JOBS (targets) the rule would cancel at AFTER
    seconds held, where the site has the cancel of their kind on report only: it is
    worked out and said, and nothing is cancelled."""
    return [f"자동 취소 {REPORT_ONLY}: 누적 {span(after)}", *(f"- {source_name(j)}" for j in jobs)]


def cancelled_text(item, jobs, share, slow, window, after):
    """The DM once the I/O rule cancelled JOBS of the person of ITEM, as facts: the time
    held that did it (AFTER seconds within WINDOW), the two measures, what went and the
    share they are left with."""
    left = max(item["share"] - sum(j["share"] for j in jobs), 0.0)
    return "\n".join([
        f"자동 취소: `{item['mount']}` {IO_OVER} 누적 {span(after)} (최근 {span(window)})",
        *measures(item, share, slow),
        "취소:",
        *(source_line(j) for j in jobs),
        f"남은 내 {IO_SHARE}: {percent(left)}",
    ])  # fmt: skip


def saturated(report, busy, people):
    """The mounts whose disk was busy BUSY or more over the window while no one of PEOPLE
    (heavy()) was past the share there: the load of many, said in the day message only."""
    named = {p["mount"] for p in people}
    return [{"mount": m, "busy": d["busy"]} for m, d in report["mounts"].items()
            if d["busy"] is not None and d["busy"] >= busy and m not in named]  # fmt: skip


def user_key(item):
    return f"io {item['user']} {item['mount']}"


def percent(fraction):
    return f"{100 * fraction:.0f}%"


# The sources a DM lists by name; the rest are one line (a person's array of many jobs).
LISTED = 5


def parts(item, gone=()):
    """A person's sources on a mount, the largest first, each with its share of the disk
    and the part of it that is proven ("proven": a job's by PROVEN, a login's all of it,
    measured on the server): every job (its nodes summed: {job, hosts, share}), every login process that is named
    (ITEM's procs, [(host, key, pid, comm, part of that node's logins, measured)], an
    estimate: cluster_tools.login_procs; {proc, pid, comm, hosts, share, measured}) and
    what is left of each node's logins ({login, named, hosts, share}), and what the server
    measured from a node they run no job on ({node, hosts, share}). GONE: the ids (source_id) of the ones
    cancelled already, whose I/O the window still holds."""
    scale = item["share"] / item["seconds"] if item["seconds"] else 0.0
    jobs = defaultdict(lambda: {"seconds": 0.0, "proven": 0.0, "hosts": set()})
    for host, job, seconds in item["jobs"]:
        jobs[job]["seconds"] += seconds
        jobs[job]["hosts"].add(host)
    for host, job, seconds in item.get("proven", ()):
        if job in jobs:
            jobs[job]["proven"] += seconds
    out = [{"job": job, "hosts": sorted(got["hosts"]), "share": got["seconds"] * scale,
            "proven": min(got["proven"], got["seconds"]) * scale} for job, got in jobs.items()]  # fmt: skip
    for host, seconds in item["logins"]:
        named = [p for p in item.get("procs", ()) if p[0] == host]
        out += [{"proc": key, "pid": pid, "comm": comm, "hosts": [host], "share": seconds * scale * part,
                 "proven": seconds * scale * part, "measured": measured}
                for _, key, pid, comm, part, measured in named]  # fmt: skip
        rest = seconds * scale * max(1 - sum(p[4] for p in named), 0.0)
        if rest > 0:
            out.append({"login": host, "named": bool(named), "hosts": [host], "share": rest, "proven": rest})
    out += [{"node": host, "hosts": [host], "share": seconds * scale, "proven": seconds * scale}
            for host, seconds in item.get("nodes", ())]  # fmt: skip
    out = [s for s in out if not ("job" in s or "proc" in s) or source_id(s) not in gone]
    return sorted(out, key=lambda s: (-s["share"], "job" not in s, str(s.get("job", s["hosts"][0]))))


def sources(item):
    """A person's sources on a mount, a bullet each (parts): the LISTED largest by name,
    the rest together."""
    rows = parts(item)
    lines = [source_line(r) for r in rows[:LISTED]]
    if rows[LISTED:]:
        lines.append(f"- 그 외 {len(rows) - LISTED}개: {percent(sum(r['share'] for r in rows[LISTED:]))}")
    return lines


def dm_text(item, share, slow=(), window=0, cancel=()):
    """The DM of the person of ITEM, as facts (owner 2026-11-29, worded 2026-12-05): how
    long they held the mount within WINDOW seconds (what the rule's steps count), the two
    measures of holding it (their share against the rule's SHARE, the nodes whose reads
    or writes there were slow: SLOW), where it came from, and with CANCEL (cancel_lines)
    the cancel ahead. The rule itself is the docs'
    (its page, linked from its name in the Home tab: rules.lines). Without WINDOW
    (an earlier DM, which counted no time: cluster_bot.restyle) the time is left out."""
    held = f" 누적: {span(item['held'])} (최근 {span(window)})" if window else ""
    return "\n".join([
        f"`{item['mount']}` {IO_OVER}{held}",
        *measures(item, share, slow),
        "출처:",
        *sources(item),
        *cancel,
    ])  # fmt: skip
