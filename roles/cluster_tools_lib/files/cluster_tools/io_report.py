"""io_report: the nodes that drive an NFS export's load, and the jobs that do most I/O on them.

    hot = collect(prometheus, mounts, share, minutes, top)
    user_key(item, user)   -> a person's notice key (cluster_tools.notices)
    node_key(item)         -> a hot node's key in the record of the hour's line
    dm_text(item, rank)

MOUNTS ({mountpoint: {"read_bps", "write_bps"}}) is what the disk behind each export
serves, measured (roles/io_fairness' models). A node is hot for a mount and a direction
when what it read from (or wrote to) that export over the wire stayed above SHARE of it
for the whole of the last MINUTES minutes (host_mount:nfs_*_bytes:rate5m at its lowest
over the window, node_exporter's mountstats). For each hot node, its TOP jobs by their
estimated share of the node's NFS traffic in that direction over the window
(job:nfs_*_bytes:rate5m, roles/prometheus rules io-usage.yml: the node's NFS bytes split
by its jobs' syscall I/O, roles/io_usage), and the notices say it is an estimate. It
reads Prometheus and changes nothing; cluster_tools.usage_report --io tells the people
and records the nodes for the status channel's day message. Python 3.9 or newer, standard library only.
"""

from . import rules
from .render import size

DIRECTIONS = {
    # direction: (recorded node rate, capacity key, recorded job rate)
    "read": ("host_mount:nfs_read_bytes:rate5m", "read_bps", "job:nfs_read_bytes:rate5m"),
    "write": ("host_mount:nfs_write_bytes:rate5m", "write_bps", "job:nfs_write_bytes:rate5m"),
}


def quoted(value):
    """VALUE as a PromQL string literal."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def collect(prom, mounts, share, minutes, top):
    """[{host, mount, direction, rate, capacity, jobs: [(job_id, user, rate)]}], the
    hottest first."""
    items = []
    for mount, capacity in sorted(mounts.items()):
        for direction, (recorded, cap_key, job_rate) in DIRECTIONS.items():
            limit = share * capacity[cap_key]
            hot = prom.query(f"min_over_time({recorded}{{mountpoint={quoted(mount)}}}[{minutes}m]) > {limit}")
            for row in hot:
                host = row["metric"].get("host", "")
                ranked = prom.query(
                    f"topk({top}, sum by (job_id, user) (avg_over_time({job_rate}{{host={quoted(host)}}}[{minutes}m])))"
                )
                jobs = sorted(
                    (
                        (r["metric"].get("job_id", ""), r["metric"].get("user", ""), float(r["value"][1]))
                        for r in ranked
                    ),
                    key=lambda job: -job[2],
                )
                items.append({"host": host, "mount": mount, "direction": direction, "rate": float(row["value"][1]),
                              "capacity": capacity[cap_key], "minutes": minutes, "jobs": jobs})  # fmt: skip
    return sorted(items, key=lambda item: -item["rate"] / item["capacity"])


def user_key(item, user):
    return f"io {user} {item['host']} {item['mount']} {item['direction']}"


def node_key(item):
    """A hot node's key in the record the hourly line reads (usage_report io_recent)."""
    return f"{item['host']} {item['mount']} {item['direction']}"


def rate(nbytes):
    return f"{size(nbytes)}/s"


def share_of(item):
    return round(100 * item["rate"] / item["capacity"])


# The DM's word for each direction.
DIRECTIONS_KO = {"read": "읽기", "write": "쓰기"}


def dm_text(item, rank):
    """The DM to the user of ITEM's jobs[RANK], as noun phrases (owner 2026-11-30): the node,
    the mount, its rate and share of the disk, then the job's rank and its estimated rate."""
    job, _, job_rate = item["jobs"][rank]
    op = DIRECTIONS_KO[item["direction"]]
    return (
        f"공유 스토리지 부하: `{item['host']}` 노드, 최근 {item['minutes']}분 `{item['mount']}` {op} 평균"
        f" {rate(item['rate'])} (`{item['mount']}` 디스크 처리량의 {share_of(item)}%)."
        f"\n그 노드 {op} {rank + 1}위 잡: `{job}` (약 {rate(job_rate)}, 잡별 읽기, 쓰기 호출 양으로 나눈 추정치)."
        f"\n{rules.check_note('io-heavy')}"
    )
