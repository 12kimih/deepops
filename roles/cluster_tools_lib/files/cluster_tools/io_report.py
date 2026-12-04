"""io_report: each person's share of the disk time behind each measured NFS export, how
long they held it while others waited, and the rule's steps over that.

    report = collect(prometheus, mounts, minutes, window)
    heavy(report, seconds) -> the people holding a mount now, for SECONDS or more within the window
    targets(item, share)   -> their jobs to cancel, the largest first, until they are under SHARE
    saturated(report, busy, people) -> the mounts whose disk was busy past BUSY with nobody holding it
    user_key(item)         -> a person's notice key (cluster_tools.notices)
    dm_text(item, share, minutes, slow, window, cancel)   cancel_lines(item, jobs, at, cfg)
    notice_seconds(minutes, after_hours, warn_hours) -> the time held their DM goes at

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

import time
from collections import defaultdict

from . import rules
from .disk_report import host_of
from .render import span
from .vocab import IO_SHARE

JOB = "job_mount:disk_seconds:rate5m"
LOGIN = "host_user_mount:login_disk_seconds:rate5m"
SHARE = "user_mount:disk_share:ratio5m"
HEAVY = "user_mount:disk_share:heavy"
TOTAL = "mount:disk_seconds:rate5m"
BUSY = "mount:disk_busy:ratio5m"
SLOW = "host_mount_operation:nfs_response_seconds:slow"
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
    """{"minutes", "window", "mounts": {mount: {"total", "busy", "slow": [host]}}, "people":
    [{user, mount, seconds, share, jobs: [(host, job_id, seconds)], logins: [(host,
    seconds)], held, now}]}: every person with any disk time on a mount of
    MOUNTS over the last MINUTES minutes (only USER's when given), the heaviest share
    first; held is how long they held the mount within the last WINDOW seconds, now
    whether they hold it at present."""
    mounts = set(mounts)
    pick = f"{{user={quoted(user)}}}" if user else ""
    people = defaultdict(lambda: {"jobs": [], "logins": []})
    for r in _avg(prom, JOB, minutes, pick):
        m = r["metric"]
        if m.get("mountpoint") in mounts:
            people[(m.get("user", ""), m["mountpoint"])]["jobs"].append(
                (host_of(m), m.get("job_id", ""), float(r["value"][1]))
            )
    for r in _avg(prom, LOGIN, minutes, pick):
        m = r["metric"]
        if m.get("mountpoint") in mounts:
            people[(m.get("user", ""), m["mountpoint"])]["logins"].append((host_of(m), float(r["value"][1])))
    shares = {(r["metric"].get("user", ""), r["metric"].get("mountpoint", "")): float(r["value"][1])
              for r in _avg(prom, SHARE, minutes, pick)}  # fmt: skip
    disks = {mount: {"total": 0.0, "busy": None, "slow": []} for mount in sorted(mounts)}
    for record, key in ((TOTAL, "total"), (BUSY, "busy")):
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
        seconds = sum(s for *_, s in got["jobs"]) + sum(s for _, s in got["logins"])
        if not who or who == "root" or seconds <= 0:
            continue
        rows.append({"user": who, "mount": mount, "seconds": seconds, "share": shares.get((who, mount), 0.0),
                     "jobs": sorted(got["jobs"], key=lambda j: -j[2]),
                     "logins": sorted(got["logins"], key=lambda g: -g[1]),
                     "held": long.get((who, mount), 0.0),
                     "now": lately.get((who, mount), 0.0) > 0})  # fmt: skip
    rows.sort(key=lambda r: (-r["share"], r["user"], r["mount"]))
    return {"minutes": minutes, "window": window, "mounts": disks, "people": rows}


def heavy(report, seconds):
    """The people who hold a mount now and held it SECONDS or more within the window."""
    return [p for p in report["people"] if p["now"] and p["held"] >= seconds]


# A job counts toward a cancel only when its own part of the disk is this fraction of the
# rule's share or more: cancelling a smaller one changes nothing for the others (a person
# at the share by their logins, with jobs that hardly touch the mount, loses none).
MATERIAL = 0.2


def targets(item, share, gone=()):
    """The jobs of the person of ITEM to cancel, the largest on the mount first (a job on
    several nodes summed), until what is left of their share is under SHARE, and only
    jobs that are a material part of it (MATERIAL of SHARE or more each): [{job, hosts,
    share}]. A person loading the mount from logins alone, or mostly, has none. GONE:
    the jobs cancelled already, whose I/O the window still holds."""
    scale = item["share"] / item["seconds"] if item["seconds"] else 0.0
    jobs = defaultdict(lambda: {"seconds": 0.0, "hosts": set()})
    for host, job, seconds in item["jobs"]:
        if job not in gone:
            jobs[job]["seconds"] += seconds
            jobs[job]["hosts"].add(host)
    left, out = item["share"], []
    for job, got in sorted(jobs.items(), key=lambda j: (-j[1]["seconds"], str(j[0]))):
        part = got["seconds"] * scale
        if left < share or part < MATERIAL * share:
            break
        out.append({"job": job, "hosts": sorted(got["hosts"]), "share": part})
        left -= part
    return out


def rule_line(mount, share, cfg):
    """The cancel's condition, as one fact."""
    return (f"`{mount}` 응답 지연 중 {IO_SHARE} {percent(share)} 이상인 시간: "
            f"최근 {span(cfg['io_cancel_window_hours'] * 3600)} 안에 누적 {span(cfg['io_cancel_after_hours'] * 3600)}")  # fmt: skip


def job_lines(jobs):
    """JOBS (targets) a bullet each."""
    return [f"- `{j['job']}` ({', '.join(f'`{h}`' for h in j['hosts'])}): {IO_SHARE} {percent(j['share'])}"
            for j in jobs]  # fmt: skip


def notice_seconds(minutes, after_hours=0, warn_hours=0):
    """How long a person holds a mount, added up, before their DM goes: MINUTES while
    the cancel is off; with it on (AFTER_HOURS), the warning's step, WARN_HOURS of it
    ahead of the cancel, so the one DM says both (owner 2026-12-04: a notice, then a
    warning, then the cancel within one hour was a message too many)."""
    return (after_hours - warn_hours) * 3600 if after_hours > 0 else minutes * 60


def cancel_lines(item, jobs, at, cfg):
    """What the DM adds for a person whose JOBS (targets) the rule will cancel, as facts:
    the condition, the earliest time of the cancel (AT) and the jobs."""
    return [
        f"자동 취소 조건: {rule_line(item['mount'], cfg['io_share'], cfg)}",
        f"가장 이른 취소 시각: {time.strftime('%H:%M', time.localtime(at))}",
        "취소 대상 잡:",
        *job_lines(jobs),
    ]


def cancelled_text(item, jobs, cfg):
    """The DM once the I/O rule cancelled JOBS of the person of ITEM, as facts."""
    return "\n".join([
        f"자동 취소 사유: {rule_line(item['mount'], cfg['io_share'], cfg)}",
        "취소된 잡:",
        *job_lines(jobs),
        rules.check_note("io-heavy"),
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


def sources(item, share_of):
    """A person's sources on a mount, a bullet each: each node's jobs, then each login, with
    their share (SHARE_OF: seconds to a fraction of the disk)."""
    by_host = defaultdict(lambda: [[], 0.0])
    for host, job, seconds in item["jobs"]:
        by_host[host][0].append(job)
        by_host[host][1] += seconds
    lines = [f"- `{host}` 잡 {', '.join(f'`{j}`' for j in sorted(jobs, key=str))}: {percent(share_of(s))}"
             for host, (jobs, s) in sorted(by_host.items(), key=lambda r: -r[1][1])]  # fmt: skip
    lines += [f"- `{host}` 로그인 세션: {percent(share_of(s))}" for host, s in item["logins"]]
    return lines


def dm_text(item, share, minutes, slow=(), window=0, cancel=()):
    """The DM of the person of ITEM, as facts (owner 2026-11-29, worded 2026-12-03): their
    I/O share of the mount over the last MINUTES against the rule's share, the nodes whose
    reads or writes there were slow meanwhile (SLOW: why it was sent), how long they
    held the mount within WINDOW seconds (what the rule's steps count), where it came
    from, and with CANCEL (cancel_lines) the cancel ahead; how a job's part is estimated
    is the docs' (rules.doc_link)."""
    scale = item["share"] / item["seconds"] if item["seconds"] else 0.0
    mount = item["mount"]
    lines = [f"`{mount}` {IO_SHARE}: {percent(item['share'])} (최근 {minutes}분, 알림 기준 {percent(share)})"]
    if slow:
        lines.append(f"같은 시각 `{mount}` 응답 지연: 노드 {len(slow)}대")
    if window:
        lines.append(f"응답 지연 중 알림 기준 이상인 시간: 최근 {span(window)} 중 {span(item['held'])}")
    lines += sources(item, lambda s: s * scale)
    lines += cancel
    link = rules.doc_link("io-heavy")
    if item["jobs"] and link:
        lines.append(f"점유율 계산 방법: [문서]({link})")
    return "\n".join([*lines, rules.check_note("io-heavy")])
