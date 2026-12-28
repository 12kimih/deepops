"""usage io: how hard you load the shared storage: your share of the disk time behind each
measured NFS export and where it comes from (the I/O rule's measure, cluster_tools.rules:
io_report's own judgement), your jobs' and logins' I/O lately, and each node of yours.

All from Prometheus (nothing is measured here):
  disks   your share of each measured disk's time over the rule's window: each job
          of yours on every node (its node's disk time split by its jobs' syscall I/O, calls and bytes,
          or, on the measured basis, your own time from that node as the NFS server
          counted it, split among your jobs there), each login on the NFS server, and
          what the server counted from a node where you run no job ("outside jobs"),
          costed by the disk's measured model, I/Os as well as bytes (roles/prometheus
          rules io-usage.yml)
  I/O     roles/io_usage's counters: each job's reads and writes through system calls
          (page cache and pipes included: a ranking of your jobs, not their disk or NFS
          bytes) and each login's block I/O on the node's own disks, outside jobs
  nodes   each node running a job of yours: what it reads from and writes to each
          measured export over the wire now (host_mount:nfs_*_bytes:rate5m), and that
          direction's share of the disk's time
The Grafana dashboard "Storage by person" (scripts/dashboards/storage_person.py)
draws the same I/O queries (io below) over time. Python 3.9 or newer, standard library only.
"""

import sys

from . import order, rules, slurm
from .usage import JSON_NOTE
from .cli import Command, Opt, opt_json, opt_user, run_main
from .exits import CANNOT_RUN, UNKNOWN
from .disk_report import host_of
from . import io_report
from .io_report import percent, quoted
from .render import Grid, size

# (who, direction): (counter, the labels a row keeps)
IO = {
    ("job", "read"): ("io_usage_job_read_bytes_total", "host, job_id"),
    ("job", "written"): ("io_usage_job_written_bytes_total", "host, job_id"),
    ("login", "read"): ("io_usage_login_read_bytes_total", "host, device"),
    ("login", "written"): ("io_usage_login_written_bytes_total", "host, device"),
}


# (who): the person's disk time a second on the measured disks (io_report's records),
# one series per job or per login's mount.
DISK = {
    "job": ("job:nfs_disk_seconds:rate5m", "host, job_id"),
    "login": ("host_user_mount:login_disk_seconds:rate5m", "host, mountpoint"),
}
# A node's way over the wire: its bytes a second; the disk time a second they cost is
# host_mount_direction:nfs_disk_seconds:rate5m{direction=<way>}.
WAYS = {"read": "host_mount:nfs_read_bytes:rate5m", "write": "host_mount:nfs_write_bytes:rate5m"}
NODE_COST = "host_mount_direction:nfs_disk_seconds:rate5m"


def disk(who, selector):
    """The person's jobs' or logins' disk time a second (1: all of a disk's time)."""
    record, by = DISK[who]
    return f"sum by ({by}) ({record}{{{selector}}})"


def io(who, direction, selector, window, function="increase"):
    """The bytes (FUNCTION increase) or bytes a second (rate) of the person's jobs or
    logins over WINDOW, one series per job or per disk of a login."""
    counter, by = IO[(who, direction)]
    return f"sum by ({by}) ({function}({counter}{{{selector}}}[{window}]))"


def _notes():
    """The docstring's account of what is shown, in parts: a cluster that measures no export has
    no share to show and no traffic to one (cli.said)."""
    text = __doc__.split("\n\n", 1)[1].rsplit("\n", 1)[0]
    starts = ("  disks ", "  I/O ", "  nodes ", "The Grafana ")
    at = [text.index(word) for word in starts]
    disks, io_, nodes, end = (text[a:b] for a, b in zip(at, [*at[1:], None]))
    return (text[: at[0]], ("io_share", disks), io_, ("io_share", nodes), end)


COMMAND = Command(
    "usage io",
    (
        ("io_share", "your share of the shared storage's disk time, "),
        "your jobs' and logins' I/O",
        ("io_share", ", whether the I/O rule counts you"),
    ),
    [
        opt_user("someone else's figures instead of yours", metavar="NAME"),
        Opt(
            "--hours",
            metavar="N",
            type=int,
            default=24,
            brief=True,
            help="the I/O window, in hours (default 24)",
        ),
        Opt("--top", metavar="N", type=int, default=10, help="rows per table (default 10)"),
        opt_json("one object, schema 1 (below): jobs, logins, nodes, disks"),
    ],
    usage="usage io [OPTIONS]",
    machine="--json",
    notes=[_notes(), JSON_NOTE],
    summary_ko=(
        ("io_share", "공유 스토리지 I/O 점유율, "),
        "내 잡과 로그인 노드 세션의 I/O",
        ("io_share", ", 과다 점유 여부"),
    ),
    judges=True,
)


def _series(api, expr, labels):
    return {
        (host_of(r["metric"]),) + tuple(r["metric"].get(n, "") for n in labels): float(r["value"][1])
        for r in api.query(expr)
    }


def collect(api, user, hours, top, mounts=None, hosts=(), minutes=15):
    """The person's I/O rows (jobs, logins), their share of each measured disk over the
    last MINUTES minutes (disks), and their nodes' traffic on each measured export now."""
    selector = f"user={quoted(user)}"
    out = {"hours": hours, "minutes": minutes, "jobs": [], "logins": [], "nodes": [], "disks": None}
    for who, label in (("job", "job_id"), ("login", "device")):
        moved = {}
        for direction in ("read", "written"):
            for k, v in _series(api, io(who, direction, selector, f"{hours}h"), (label,)).items():
                moved.setdefault(k, {"read": 0.0, "written": 0.0})[direction] = v
        listed = [
            {"host": h, label: name, **d} for (h, name), d in moved.items() if d["read"] or d["written"]
        ]
        listed.sort(key=lambda r: (-(r["read"] + r["written"]), order.host(r["host"]), r[label]))
        out[f"{who}s"] = listed[:top]
    if not mounts:
        return out
    report = io_report.collect(api, mounts, minutes, user=user)
    out["disks"] = []
    for p in report["people"]:
        scale = p["share"] / p["seconds"]
        out["disks"].append({"mount": p["mount"], "share": p["share"],
                             "jobs": [{"host": h, "job_id": j, "share": s * scale} for h, j, s in p["jobs"]],
                             "logins": [{"host": h, "share": s * scale} for h, s in p["logins"]],
                             "outside": [{"host": h, "share": s * scale} for h, s in p.get("nodes", ())]})  # fmt: skip
    if hosts:
        pick = "|".join(sorted(hosts))
        totals = {m: max(1.0, d["total"]) for m, d in report["mounts"].items()}
        for direction, moved in WAYS.items():
            spent = _series(
                api, f'{NODE_COST}{{direction="{direction}",host=~{quoted(pick)}}}', ("mountpoint",)
            )
            for (host, mount), rate in _series(
                api, f"{moved}{{host=~{quoted(pick)}}}", ("mountpoint",)
            ).items():
                if mount in totals:
                    out["nodes"].append({"host": host, "mount": mount, "direction": direction, "rate": rate,
                                         "share": spent.get((host, mount), 0.0) / totals[mount]})  # fmt: skip
        out["nodes"].sort(key=lambda n: (-n["share"], order.host(n["host"])))
    return out


# The tables of what was moved: its rows, their label, its first column, its title and what is
# counted. A job's is what its programs read and wrote, most of it from memory at times: two
# jobs shown with 600 GB had 0.4 and 1.7 GB from the storage (2026-12-28).
MOVED = (
    ("jobs", "job_id", "JOB", "I/O of jobs", ", reads from memory included"),
    ("logins", "device", "DISK", "I/O of logins", ""),
)


def render(data, theme, share):
    out = []
    for key, label, heading, title, counted in MOVED:
        rows = data[key]
        grid = Grid(theme, [heading, "HOST", "READ", "WRITTEN"], align=["l", "l", "r", "r"], wrap=[0, 1])
        for r in rows:
            grid.row(
                [
                    (r[label], "text"),
                    (r["host"], "muted"),
                    (size(r["read"]), "text"),
                    (size(r["written"]), "text"),
                ]
            )
        tally = [(f"last {data['hours']}h{counted}", "sub")] + ([] if rows else [("none", "muted")])
        out.append(grid.render(title, tally))
    if data.get("disks") is not None:
        grid = Grid(theme, ["DISK", "FROM", "HOST", "SHARE"], align=["l", "l", "l", "r"], wrap=[0, 1, 2])
        for d in data["disks"]:
            hot = d["share"] >= share
            grid.row(
                [
                    (d["mount"], "text"),
                    ("all", "muted"),
                    ("", "muted"),
                    (percent(d["share"]), "warn" if hot else "text"),
                ]
            )
            for j in d["jobs"]:
                grid.row(
                    [
                        ("", "muted"),
                        (f"job {j['job_id']}", "text"),
                        (j["host"], "muted"),
                        (percent(j["share"]), "text"),
                    ]
                )
            for g in d["logins"]:
                grid.row(
                    [("", "muted"), ("login", "text"), (g["host"], "muted"), (percent(g["share"]), "text")]
                )
            for g in d.get("outside", ()):
                grid.row(
                    [
                        ("", "muted"),
                        ("outside jobs", "text"),
                        (g["host"], "muted"),
                        (percent(g["share"]), "text"),
                    ]
                )
        tally = [(f"last {data['minutes']}m, the rule's level {share:.0%}", "sub")] + (
            [] if data["disks"] else [("none", "muted")]
        )
        out.append(grid.render("Your share of the shared storage's disk time", tally))
    if data["nodes"]:
        grid = Grid(
            theme, ["NODE", "EXPORT", "WAY", "NOW", "DISK TIME"], align=["l", "l", "l", "r", "r"], wrap=[1]
        )
        for n in data["nodes"]:
            grid.row([(n["host"], "text"), (n["mount"], "muted"), (n["direction"], "muted"), (f"{size(n['rate'])}/s", "text"),
                      (percent(n["share"]), "text")])  # fmt: skip
        out.append(grid.render("Your nodes on the shared storage", [("everyone's on them, now", "sub")]))
    return "\n".join(out) + "\n"


def main(argv=None):
    from .usage import context, emit, table

    args, theme = COMMAND.parse(argv)

    def body():
        if args.hours < 1 or args.top < 1:
            print("usage io: --hours and --top take a whole number from 1", file=sys.stderr)
            return CANNOT_RUN
        user, _, cfg, api = context(args.user)
        if api is None:
            print("usage io: no prometheus_url", file=sys.stderr)
            return UNKNOWN
        part = cfg.get("io") or {}
        running = [
            j
            for j in slurm.load("jobs")["jobs"]
            if j.get("user_name") == user and "RUNNING" in (j.get("job_state") or [])
        ]
        hosts = {h for j in running for h in slurm.hostnames(j.get("nodes") or "")}
        data = collect(
            api, user, args.hours, args.top, part.get("mounts"), hosts, int(part.get("minutes") or 15)
        )
        row = rules.io(user, cfg, api)
        judged = io_report.judged(api) or {"share": 1}  # the rule's share, Prometheus'
        title = f"Shared storage load of {user}" if part.get("mounts") else f"I/O of {user}"
        text = table([row], theme, title) + render(data, theme, judged["share"])
        return emit("usage io", user, [row], args, theme, text, **data)

    return run_main("usage io", body)


if __name__ == "__main__":
    sys.exit(main())
