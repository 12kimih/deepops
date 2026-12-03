"""io_report: each person's share of the disk time behind each measured NFS export, and
whether it passes the notice's share.

    report = collect(prometheus, mounts, minutes)
    heavy(report, share)   -> the people at or past SHARE on a mount whose clients were slow, the heaviest first
    top_jobs(report, share) -> each such mount's largest job, when it alone is at or past SHARE
    saturated(report, busy, people) -> the mounts whose disk was busy past BUSY with nobody past the share
    user_key(item)         -> a person's notice key (cluster_tools.notices)
    dm_text(item, share)

Disk time is the one measure (roles/prometheus rules io-usage.yml): every source's I/O
costed by the disk's measured model (io_fairness_models, blk-iocost's linear model), its
I/Os as well as its bytes, so a scan of small files counts as the load it is. A person's
disk time on a mount, averaged over the last MINUTES minutes, is
  - each of their jobs' estimated disk time (job:nfs_disk_seconds:rate5m: its node's
    disk time split by its jobs' syscall I/O, calls and bytes, costed), put on each mount by that node's share
    of its own disk time there (host_mount:nfs_disk_seconds:rate5m), and
  - their logins' on the NFS server itself (host_user_mount:login_disk_seconds:rate5m,
    what iocost charged them, or the model's estimate),
summed over every node; their share is that over the disk's time, one second a second,
or over everyone's together where the model makes that more (mount:disk_seconds:rate5m:
the shares then sum to 1). A mount's slow clients are the nodes whose reads or writes
there were past its slow threshold at some point in the window (SLOW, the same judgement
as the NfsClientSlow alert): a share is a load on the others only while someone waits
(owner 2026-12-03; the disk was 60 to 80 % busy through that day's stalls, so how busy
it is does not tell). MOUNTS names the measured exports. It reads Prometheus and
changes nothing; cluster_tools.usage_report --io tells the people and records them for
the status channel's day message. Python 3.9 or newer, standard library only.
"""

import time
from collections import defaultdict

from . import rules
from .disk_report import host_of
from .vocab import IO_SHARE

NODE = "host_mount:nfs_disk_seconds:rate5m"
JOB = "job:nfs_disk_seconds:rate5m"
LOGIN = "host_user_mount:login_disk_seconds:rate5m"
TOTAL = "mount:disk_seconds:rate5m"
BUSY = "mount:disk_busy:ratio5m"
SLOW = "host_mount_operation:nfs_response_seconds:slow"


def quoted(value):
    """VALUE as a PromQL string literal."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _avg(prom, record, minutes, selector=""):
    return prom.query(f"avg_over_time({record}{selector}[{minutes}m])")


def collect(prom, mounts, minutes, user=None):
    """{"minutes", "mounts": {mount: {"total", "busy", "slow": [host]}}, "people": [{user, mount, seconds,
    share, jobs: [(host, job_id, seconds)], logins: [(host, seconds)]}]} over the last
    MINUTES minutes, every person with any disk time on a mount of MOUNTS (only USER's
    when given), the heaviest share first."""
    mounts = set(mounts)
    node = defaultdict(dict)  # host: {mount: seconds}
    for r in _avg(prom, NODE, minutes):
        if r["metric"].get("mountpoint") in mounts:
            node[host_of(r["metric"])][r["metric"]["mountpoint"]] = float(r["value"][1])
    pick = f"{{user={quoted(user)}}}" if user else ""
    people = defaultdict(lambda: {"jobs": [], "logins": []})
    for r in _avg(prom, JOB, minutes, pick):
        m, host, seconds = r["metric"], host_of(r["metric"]), float(r["value"][1])
        whole = sum(node[host].values())
        for mount, there in node[host].items():
            if whole > 0 and there > 0:
                people[(m.get("user", ""), mount)]["jobs"].append(
                    (host, m.get("job_id", ""), seconds * there / whole)
                )
    for r in _avg(prom, LOGIN, minutes, pick):
        m = r["metric"]
        if m.get("mountpoint") in mounts:
            people[(m.get("user", ""), m["mountpoint"])]["logins"].append((host_of(m), float(r["value"][1])))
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
    rows = []
    for (who, mount), got in people.items():
        seconds = sum(s for *_, s in got["jobs"]) + sum(s for _, s in got["logins"])
        if not who or who == "root" or seconds <= 0:
            continue
        rows.append({"user": who, "mount": mount, "seconds": seconds,
                     "share": seconds / max(1.0, disks[mount]["total"]),
                     "jobs": sorted(got["jobs"], key=lambda j: -j[2]),
                     "logins": sorted(got["logins"], key=lambda g: -g[1])})  # fmt: skip
    rows.sort(key=lambda r: (-r["share"], r["user"], r["mount"]))
    return {"minutes": minutes, "mounts": disks, "people": rows}


def heavy(report, share):
    """The people whose share of a disk is SHARE or more over the window while its
    clients were slow."""
    return [p for p in report["people"] if p["share"] >= share and report["mounts"][p["mount"]]["slow"]]


def top_jobs(report, share):
    """Per mount whose clients were slow over the window, its largest job (a job on several nodes
    summed) when that job's own share of the disk is SHARE or more: [{mount, user, hosts,
    job, share}], by mount.
    The jobs the I/O rule's ladder (cluster_tools.ladder) tracks toward a cancel."""
    jobs = defaultdict(lambda: {"seconds": 0.0, "hosts": set()})  # (mount, user, job): its parts summed
    for p in report["people"]:
        if not report["mounts"][p["mount"]]["slow"]:
            continue
        for host, job, seconds in p["jobs"]:
            got = jobs[(p["mount"], p["user"], job)]
            got["seconds"] += seconds
            got["hosts"].add(host)
    best = {}
    for (mount, user, job), got in jobs.items():
        fraction = got["seconds"] / max(1.0, report["mounts"][mount]["total"])
        if fraction >= share and fraction > best.get(mount, {}).get("share", 0.0):
            best[mount] = {"mount": mount, "user": user, "hosts": sorted(got["hosts"]), "job": job,
                           "share": fraction}  # fmt: skip
    return [best[m] for m in sorted(best)]


def hog_line(top):
    """The job of TOP (top_jobs) as one line of a DM."""
    return f"- `{top['job']}`: `{top['mount']}` {IO_SHARE} {percent(top['share'])}"


def cancel_warn_text(top, at, now, cfg):
    """The DM before the I/O rule cancels the job of TOP (top_jobs) at AT, as facts."""
    clock = time.strftime("%H:%M", time.localtime(at))
    left = max(0, round((at - now) / 3600, 1))
    return "\n".join([
        f"자동 취소 예정 시각: {clock} ({left:g}시간 뒤)",
        f"대상: `{top['mount']}` 응답 지연 중 {IO_SHARE} 1위 잡",
        hog_line(top),
        rules.check_note("io-heavy"),
    ])  # fmt: skip


def cancelled_text(top, cfg):
    """The DM once the I/O rule cancelled the job of TOP (top_jobs), as facts."""
    return "\n".join([
        f"자동 취소된 잡: `{top['mount']}` 응답 지연 중 {cfg['io_cancel_after_hours']:g}시간 넘게 {IO_SHARE} 1위",
        hog_line(top),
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


def dm_text(item, share, minutes, slow=()):
    """The DM of the person of ITEM, as facts (owner 2026-11-29, worded 2026-12-03): their
    I/O share of the mount over the window against the notice's share, the nodes whose
    reads or writes there were slow meanwhile (SLOW: why it was sent), and where it came
    from; how a job's part is estimated is the docs' (rules.doc_link)."""
    scale = item["share"] / item["seconds"] if item["seconds"] else 0.0
    mount = item["mount"]
    lines = [f"`{mount}` {IO_SHARE}: {percent(item['share'])} (최근 {minutes}분, 알림 기준 {percent(share)})"]
    if slow:
        lines.append(f"같은 시각 `{mount}` 응답 지연: 노드 {len(slow)}대")
    lines += sources(item, lambda s: s * scale)
    link = rules.doc_link("io-heavy")
    if item["jobs"] and link:
        lines.append(f"점유율 계산 방법: [문서]({link})")
    return "\n".join([*lines, rules.check_note("io-heavy")])
