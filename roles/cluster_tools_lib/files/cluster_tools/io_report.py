"""io_report: each person's share of the disk time behind each measured NFS export, how
long they held it while others waited, and the rule's steps over that.

    report = collect(prometheus, mounts, minutes, window)
    heavy(report, seconds) -> the people holding a mount now, for SECONDS or more within the window
    targets(item, share)   -> their jobs to cancel and logins to take I/O off, the largest first,
                              until they are under SHARE
    saturated(report, busy, people) -> the mounts whose disk was busy past BUSY with nobody holding it
    user_key(item)         -> a person's key on a mount (the cancel's record, the hour's line)
    judged_share(prom)     -> the share Prometheus' rule judges by, None without its rule
    parts(item)            -> their sources there, the largest first: jobs and each node's logins
    ended(source, rows)    -> the processes a login's host ended (cluster_tools.io_logins), as sources
    cancelled_text(item, jobs, share, slow, window, after)   the DM after a cancel
    slow_words(at), over_words(share, at, nodes) -> the rule's terms, in figures

Disk time is the one measure, and Prometheus does the sums (roles/prometheus rules
io-usage.yml): every source's I/O costed by the disk's measured model (io_fairness_models,
blk-iocost's linear model), its I/Os as well as its bytes, so a scan of small files
counts as the load it is. A person's share of a mount (SHARE) is their jobs' estimated
disk time there on every node (JOB) and their logins' on the NFS server (LOGIN), over
the disk's time, one second a second, or over everyone's together where the model makes
that more. A person holds a mount (HEAVY) while their share is the rule's share or more
and a client of that mount is slow (the NfsClientSlow alert's judgement): a share is a
load on the others only while someone waits (the disk was 60 to 80 %
busy through that day's stalls, so how busy it is does not tell). The rule's steps count
how long that held within the window, added up: a person's jobs together, however many
they split the load over, and stalls that come and go (one job at 37 %
of a person's 57 %, and a clock a 15-minute lull reset, never reached the cancel).
MOUNTS names the measured exports. It reads Prometheus and changes nothing;
cluster_tools.usage_report --io cancels, tells the people after (no DM comes before a
cancel) and records them for the status channel's day message. Python 3.9 or newer, standard library only.
"""

from collections import defaultdict

from .i18n import tr
from . import enforcement, order
from .disk_report import host_of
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
# outside Slurm there), where the rule judges by the server's measure: in their share,
# never cancelled (no job to cancel).
NODE = "host_user_mount:unjobbed_disk_seconds:rate5m"
SHARE = "user_mount:disk_share:ratio5m"
HEAVY = "user_mount:disk_share:heavy"
# Which of the two measures of a parallel filesystem's load each person is judged by there
# (its label measure: bytes or meta, roles/prometheus rules fs-usage.yml); no row on a
# mount judged by its disk's time.
MEASURE = "user_mount_measure:fs_share:judged"
DISK = "disk"
TOTAL = "mount:disk_seconds:rate5m"
BUSY = "mount:disk_busy:ratio5m"
SLOW = "host_mount:io_slow"
# The response time past which SLOW holds, by mount (prometheus_nfs_client_slow_ms, the
# NfsClientSlow alert's; prometheus_fs_slow_ms on a parallel filesystem), and the minutes its
# mean is taken over (the record's 5m): every text that says "slow" says this figure.
SLOW_AT = "mount:io_slow_seconds"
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
    [(host, seconds)], held, now, slow_at, measure}]}: every person with any disk time on a mount of
    MOUNTS over the last MINUTES minutes (only USER's when given), the heaviest share
    first; held is how long they held the mount within the last WINDOW seconds, now
    whether they hold it at present; slow_at the response time (seconds) past which
    that mount's clients count as slow, None where Prometheus does not say; proven each
    job's part that is proven (PROVEN), and proven_known whether Prometheus' rules say it
    at all (False: they are older than this tool, and no part is proven); measure what they
    are judged by there (DISK, or MEASURE's)."""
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
        disk["slow"].sort(key=order.host)
    long = held(prom, window, pick) if window else {}
    lately = held(prom, NOW, pick) if window else {}
    by = {(r["metric"].get("user", ""), r["metric"].get("mountpoint", "")): r["metric"].get("measure", DISK)
          for r in prom.query(f"{MEASURE}{pick}")}  # fmt: skip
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
                     "measure": by.get((who, mount), DISK),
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
# cancel and `usage` never judge by another.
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
# A node's logins as a source: which of their processes load the mount only that node can tell.
LOGINS = "로그인 노드 프로세스"
# A person's I/O the server measured from a computing node they run no job on.
OUTSIDE = "Slurm 잡 밖 프로세스"


def targets(item, share, gone=(), logins=(), unproven=None):
    """The sources of the person of ITEM to act on (parts), the largest on the mount
    first, until what is left of their share is under SHARE, and only those that are a
    material part of it (MATERIAL of SHARE or more each): the jobs, and the logins on the
    nodes of LOGINS, whose processes the node itself measures and ends
    (cluster_tools.io_logins), each with "take", the part of it that is to go. GONE: the
    ids (source_id) of the ones cancelled or ended already, whose I/O the mean still holds:
    no targets, and no part of what is left.
    A job counts by its proven part only (its "proven"): its part of a node shared with
    other people that its own fetches do not bear out is no ground for a cancel; the
    jobs the estimate alone would have taken are put in UNPROVEN (a list) when given."""
    out = _pick(item, share, gone, logins, "proven")
    if unproven is not None:
        taken = {source_id(s) for s in out}
        unproven.extend(s for s in _pick(item, share, gone, logins, "share")
                        if "job" in s and source_id(s) not in taken)  # fmt: skip
    return out


def _pick(item, share, gone, logins, by):
    """targets() by each source's BY: "share" (the estimate) or "proven"."""
    # What went already is no part of what is left, though the mean still holds its I/O:
    # counted in, the next largest source would be named for a cancel for a share the
    # person no longer has (a job cancelled or ended up to OVER_MINUTES ago).
    left = sum(s[by] for s in parts(item, gone))
    out = []
    for source in sorted(parts(item, gone), key=lambda s: -s[by]):
        if left < share or source[by] < MATERIAL * share:
            break
        if "job" in source:
            out.append(source)
            left -= source[by]
        elif source.get("login") in logins:
            # Under the share is under it: the least more than what is over it.
            take = min(1.0, (left - share) / source[by] + 0.01)
            out.append({**source, "take": take})
            left -= source[by] * take
    return out


# What a person's logins on a node do on a mount, a second: by a disk's bytes, or by the
# measure of a parallel filesystem's load (MEASURE).
LOGIN_LOAD = {
    DISK: "host_user_mount:login_read_bytes:rate5m{{{0}}} + host_user_mount:login_write_bytes:rate5m{{{0}}}"
}
LOGIN_FS_LOAD = 'host_user_mount_measure:fs_login_load:rate5m{{{0},measure="{1}"}}'


def login_load(prom, user, mount, host, measure):
    """What USER's logins on HOST do on MOUNT a second, by MEASURE (LOGIN_LOAD), 0.0 for none."""
    pick = f"user={quoted(user)},mountpoint={quoted(mount)}"
    query = LOGIN_LOAD.get(measure, LOGIN_FS_LOAD).format(pick, measure)
    return sum(float(r["value"][1]) for r in prom.query(query) if host_of(r["metric"]) == host)


def ended(source, rows):
    """The processes of ROWS ([{pid, comm, part}], a login host's answer: each one's part of
    the person's logins there) as sources beside SOURCE, that login's."""
    return [{"proc": str(r["pid"]), "pid": r["pid"], "comm": r["comm"], "hosts": source["hosts"], "of": source["of"],
             "share": source["share"] * r["part"], "proven": source["proven"] * r["part"]} for r in rows]  # fmt: skip


def slow_words(at):
    """What "slow" is, in figures: a mount's mean response (over SLOW_MINUTES) past AT
    seconds (SLOW_AT); the bare word only where Prometheus names no figure."""
    return tr("응답 시간 {at:g}초 초과").format(at=at) if at else tr("응답 지연")


def over_words(share, at, nodes=1):
    """What holding a mount (IO_OVER) is, in figures: a share of SHARE or more while
    NODES nodes' response there or more is past AT seconds. The rule's row says it (`usage io`,
    rules.io_limit); the DM after a cancel states the two measures beside it (measures)."""
    return tr("{share} {percent} 이상, {slow} 노드 {nodes}대 이상").format(
        share=tr(IO_SHARE), percent=percent(share), slow=slow_words(at), nodes=nodes
    )


def measures(item, share, slow):
    """The two measures of holding a mount, a bullet each, as the person of ITEM stands:
    their share against the rule's SHARE, and the nodes whose response is slow (SLOW;
    no line where none is named)."""
    lines = [f"- 내 {IO_SHARE}: {percent(item['share'])} (기준 {percent(share)})"]
    if slow:
        lines.append(f"- {slow_words(item.get('slow_at'))} 노드: {len(slow)}대")
    return lines


def source_id(source):
    """A source's id among the ones cancelled: a job's id; else its node, its kind (a
    process by its pid) and whose it is on which mount ("of")."""
    if "job" in source:
        return source["job"]
    kind = f"process {source['proc']}" if "proc" in source else "node" if "node" in source else "login"
    return f"{source['hosts'][0]} {kind} {source['of']}"


def source_name(source):
    """A source as a text names it: a job by its id, a login process by its program and
    pid, and a node's logins (LOGINS)."""
    if "job" in source:
        return f"잡 `{source['job']}`"
    if "proc" in source:
        return f"프로세스 `{escape(source['comm'])}` (PID {source['pid']})"
    return OUTSIDE if "node" in source else LOGINS


def source_line(source):
    """A source (parts, targets) as a bullet: where it runs, what it is and its share."""
    hosts = ", ".join(f"`{h}`" for h in source["hosts"])
    return f"- {hosts} {source_name(source)}: {percent(source['share'])}"


# A cancel the site only records for now (the rule's mode for a kind of source: report).
REPORT_ONLY = enforcement.REPORT_ONLY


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


def parts(item, gone=()):
    """A person's sources on a mount, the largest first, each with its share of the disk
    and the part of it that is proven ("proven": a job's by PROVEN, a login's all of it,
    measured on the server): every job (its nodes summed: {job, hosts, share}), their
    logins on each node ({login, hosts, share, of}), and what the server measured from a
    node they run no job on ({node, hosts, share, of}); "of" the person and the mount.
    GONE: the ids (source_id) of the ones cancelled already, whose I/O the window still
    holds."""
    of = f"{item['user']} {item['mount']}"
    scale = item["share"] / item["seconds"] if item["seconds"] else 0.0
    jobs = defaultdict(lambda: {"seconds": 0.0, "proven": 0.0, "hosts": set()})
    for host, job, seconds in item["jobs"]:
        jobs[job]["seconds"] += seconds
        jobs[job]["hosts"].add(host)
    for host, job, seconds in item.get("proven", ()):
        if job in jobs:
            jobs[job]["proven"] += seconds
    out = [{"job": job, "hosts": sorted(got["hosts"], key=order.host), "share": got["seconds"] * scale,
            "proven": min(got["proven"], got["seconds"]) * scale} for job, got in jobs.items()]  # fmt: skip
    for key, kind in (("logins", "login"), ("nodes", "node")):
        out += [{kind: host, "hosts": [host], "of": of, "share": seconds * scale, "proven": seconds * scale}
                for host, seconds in item.get(key, ())]  # fmt: skip
    out = [s for s in out if source_id(s) not in gone]
    return sorted(
        out,
        key=lambda s: (
            -s["share"],
            "job" not in s,
            order.natural(s["job"]) if "job" in s else order.host(s["hosts"][0]),
        ),
    )
