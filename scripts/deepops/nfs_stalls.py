#!/usr/bin/env python3
"""nfs_stalls: the stalls of an NFS export and the I/O rule replayed, from Prometheus alone.

    scripts/deepops/nfs_stalls.py [--since WHEN] [--until WHEN] [--split WHEN ...]
                                  [--mount /home] [--url URL] [--usage CONFIG.json]
                                  [--share F] [--warn-hours H] [--after-hours H]
                                  [--window-hours H] [--nodes N] [--events] [--bases]

Run on a host that reaches Prometheus (the cluster's site file names it, else --url).
It reads and changes nothing. WHEN is "YYYY-MM-DD HH:MM", local time; --since is 14
days ago by default.

One command for the questions a stall asks, so the answer is not a hand analysis:

  days      per day, the two-minute samples in which the export's clients waited: a
            WRITE or a READ past the stall threshold on one node, on three or more, the
            medians, the server's dirty page cache and how busy its disk was.
  when      the share of samples that stalled under each condition, before and after
            each --split (a change that was deployed then): a login writing or reading
            hard on the server, the disk past 90% busy, much dirty page cache. A cause
            shows as a condition whose share is far above the rest's.
  episodes  each stall, with what the server and its logins did in it.
  replay    the I/O rule (cluster_tools.io_report) run over the period: who would have
            been told and when a job or login would have been ended, under the rule's
            sign of slow clients and under other signs, to judge the sign.
  bases     with --bases: each person's time holding the disk on each basis of the
            share (the client-side estimate, its proven part, the NFS server's measure,
            roles/nfsd_usage) and the samples where the bases name different people:
            what moving slurm_usage_report_io_basis to measured would change.

The rule's figures are the deployed ones (the usage tool's config, --usage) unless
given; a config from before the rule cancelled anything lacks the hours, which are
then asked for.

2026-12-06: this found that every stall of a home server's writes since a login's
write cap (io.max) was deployed came while a login wrote into that cap: 36% of the
samples with a login writing 50 or more a second stalled, 0.5% of the others, none
with the disk past 90% busy. docs/slurm-cluster/io-fairness.md.
Python 3.9 or newer, standard library only.
"""

import json
import statistics
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict

import cli

STEP = 120  # the stall samples
RULE_STEP = 300  # the rule's own evaluation
STALL_NODES = 3  # a stall is the export's, not one node's
SITE = "/etc/cluster-tools/cluster.json"
USAGE = "/etc/cluster-tools/usage.json"
# The signs of slow clients the replay compares; "rule" is the deployed one.
SIGNS = {
    "rule": "READ or WRITE past the slow threshold on the rule's nodes",
    "read": "READ past it on a node",
    "three": "READ or WRITE past it on three nodes",
    "others": "READ or WRITE past it on a node the person has no job on",
    "stall": "READ or WRITE past the stall threshold on a node",
    "busy": "the server's disk 90% busy",
}


class Prometheus:
    def __init__(self, url, opener=urllib.request.urlopen):
        self.url, self.open = url.rstrip("/"), opener

    def get(self, path, **params):
        with self.open(f"{self.url}{path}?{urllib.parse.urlencode(params)}", timeout=300) as f:
            return json.load(f)["data"]["result"]

    def instant(self, expr):
        return self.get("/api/v1/query", query=expr)

    def series(self, expr, start, end, step, keys=()):
        """{(label values of KEYS): {time: value}} of EXPR, asked in spans a server answers."""
        out = {}
        at = start
        while at <= end:
            upto = min(end, at + step * 10000)
            for r in self.get("/api/v1/query_range", query=expr, start=at, end=upto, step=step):
                points = out.setdefault(tuple(r["metric"].get(k, "") for k in keys), {})
                for t, v in r["values"]:
                    if v not in ("NaN", "+Inf", "-Inf"):
                        points[int(t)] = float(v)
            at = upto + step
        return out

    def one(self, expr, start, end, step):
        return next(iter(self.series(expr, start, end, step).values()), {})


def when(text):
    return int(time.mktime(time.strptime(text, "%Y-%m-%d %H:%M")))


def stamp(t, form="%m-%d %H:%M"):
    return time.strftime(form, time.localtime(t))


def top(per, t):
    """(value, who) of the largest of PER ({who: {time: value}}) at T."""
    return max(((points.get(t, 0.0), who) for who, points in per.items()), default=(0.0, ""))


# The samples.


def fetch_samples(prom, mount, start, end):
    """What every sample is made of, {name: series}: each node's response by operation,
    the server's disk and page cache, and each login's I/O on that disk."""
    server = prom.instant(f'io_usage_device_mount{{mountpoint="{mount}"}}')
    if not server:
        raise SystemExit(f"nfs_stalls: no io_usage_device_mount for {mount}: is it a measured mount?")
    host, device = server[0]["metric"]["host"], server[0]["metric"]["device"]
    disk = f'{{host="{host}",device="{device}"}}'
    logins = f'{{host="{host}",device="{device}"}}'
    response = (
        f'host_mount_operation:nfs_response_seconds:mean5m{{mountpoint="{mount}",operation=~"READ|WRITE"}}'
    )
    return {
        "response": prom.series(response, start, end, STEP, ("host", "operation")),
        "busy": prom.one(f"rate(node_disk_io_time_seconds_total{disk}[2m])", start, end, STEP),
        "written": prom.one(f"rate(node_disk_written_bytes_total{disk}[2m])", start, end, STEP),
        "dirty": prom.one(f'max_over_time(node_memory_Dirty_bytes{{host="{host}"}}[2m])', start, end, STEP),
        "writeback": prom.one(
            f'max_over_time(node_memory_Writeback_bytes{{host="{host}"}}[2m])', start, end, STEP
        ),
        "login_writes": prom.series(
            f"sum by (user) (rate(io_usage_login_written_ios_total{logins}[2m]))", start, end, STEP, ("user",)
        ),
        "login_reads": prom.series(
            f"sum by (user) (rate(io_usage_login_read_ios_total{logins}[2m]))", start, end, STEP, ("user",)
        ),
    }


def samples(data, stall):
    """One row per sample time any node answered in: how many nodes' WRITE and READ were
    past STALL seconds, the worst of each, and the server's state then."""
    per = defaultdict(dict)
    for (host, operation), points in data["response"].items():
        for t, v in points.items():
            per[t][(host, operation)] = v
    writers = {k[0]: v for k, v in data["login_writes"].items()}
    readers = {k[0]: v for k, v in data["login_reads"].items()}
    rows = []
    for t in sorted(per):
        writes = [v for (_, op), v in per[t].items() if op == "WRITE"]
        reads = [v for (_, op), v in per[t].items() if op == "READ"]
        rows.append(
            {
                "time": t,
                "write": max(writes, default=0.0),
                "write_nodes": sum(1 for v in writes if v >= stall),
                "read": max(reads, default=0.0),
                "read_nodes": sum(1 for v in reads if v >= stall),
                "busy": data["busy"].get(t, 0.0),
                "written": data["written"].get(t, 0.0),
                "dirty": data["dirty"].get(t, 0.0),
                "writeback": data["writeback"].get(t, 0.0),
                "login_write": top(writers, t),
                "login_read": top(readers, t),
            }
        )
    return rows


def stalled(row):
    return row["write_nodes"] >= STALL_NODES or row["read_nodes"] >= STALL_NODES


# The conditions a sample is counted under: (title, test).
CONDITIONS = (
    ("every sample", lambda r: True),
    ("a login writing 50/s or more on the server", lambda r: r["login_write"][0] >= 50),
    ("no login writing 50/s", lambda r: r["login_write"][0] < 50),
    (
        "a login reading 350/s or more, none writing 50/s",
        lambda r: r["login_read"][0] >= 350 and r["login_write"][0] < 50,
    ),
    ("the disk 90% busy or more", lambda r: r["busy"] >= 0.9),
    ("10 GiB or more of dirty page cache", lambda r: r["dirty"] >= 10 * 2**30),
)


def shares(rows):
    """[(condition, samples, stalled)] over ROWS."""
    return [
        (title, sum(1 for r in rows if test(r)), sum(1 for r in rows if test(r) and stalled(r)))
        for title, test in CONDITIONS
    ]


def periods(rows, splits):
    """[(title, rows)]: ROWS cut at each of SPLITS (times)."""
    cuts = [None, *sorted(splits), None]
    out = []
    for a, b in zip(cuts, cuts[1:]):
        part = [r for r in rows if (a is None or r["time"] >= a) and (b is None or r["time"] < b)]
        title = f"{'from ' + stamp(a) if a else 'start'} {'to ' + stamp(b) if b else 'to the end'}"
        out.append((title, part))
    return out


def episodes(rows, gap=2 * STEP):
    """The stalls as [[row, ...]]: stalled samples no further apart than GAP seconds."""
    out = []
    for r in rows:
        if not stalled(r):
            continue
        if out and r["time"] - out[-1][-1]["time"] <= gap:
            out[-1].append(r)
        else:
            out.append([r])
    return out


# The rule replayed.


def fetch_rule(prom, mount, start, end):
    job = 'sum by (user, host) (job:nfs_disk_seconds:rate5m{user!="", user!="root"})'
    login = f'sum by (user) (host_user_mount:login_disk_seconds:rate5m{{mountpoint="{mount}", user!="", user!="root"}})'
    response = (
        f'host_mount_operation:nfs_response_seconds:mean5m{{mountpoint="{mount}",operation=~"READ|WRITE"}}'
    )
    return {
        "job": prom.series(job, start, end, RULE_STEP, ("user", "host")),
        "login": prom.series(login, start, end, RULE_STEP, ("user",)),
        "total": prom.one(f'mount:disk_seconds:rate5m{{mountpoint="{mount}"}}', start, end, RULE_STEP),
        "busy": prom.one(f'mount:disk_busy:ratio5m{{mountpoint="{mount}"}}', start, end, RULE_STEP),
        "response": prom.series(response, start, end, RULE_STEP, ("host", "operation")),
    }


def replay(data, sign, share, slow, stall, warn, after, window, nodes=1):
    """[(kind, user, time, cumulative seconds, share)] of the rule over DATA: a person
    holds while their share over 15 minutes is at SHARE or more and SIGN was true in
    those minutes; told ("told") at WARN cumulative seconds within WINDOW while holding,
    ended ("ended") at AFTER, no sooner than AFTER - WARN after being told. One of each
    per window: what the rule does next depends on what it ended."""
    times = sorted(data["total"])
    seconds = defaultdict(dict)
    hosts_of = defaultdict(lambda: defaultdict(set))
    for (user, host), points in data["job"].items():
        for t, v in points.items():
            seconds[user][t] = seconds[user].get(t, 0.0) + v
            if v > 0:
                hosts_of[user][t].add(host)
    for (user,), points in data["login"].items():
        for t, v in points.items():
            seconds[user][t] = seconds[user].get(t, 0.0) + v
    hosts = sorted({host for host, _ in data["response"]})

    def past(t, level, operations=("READ", "WRITE"), without=()):
        return [
            h for h in hosts
            if h not in without and any(data["response"].get((h, op), {}).get(t, 0.0) > level for op in operations)
        ]  # fmt: skip

    def slow_then(user, t):
        if sign == "rule":
            return len(past(t, slow)) >= nodes
        if sign == "read":
            return bool(past(t, slow, ("READ",)))
        if sign == "three":
            return len(past(t, slow)) >= 3
        if sign == "others":
            mine = set().union(*(hosts_of[user].get(t - i * RULE_STEP, set()) for i in range(3)))
            return bool(past(t, slow, without=mine))
        if sign == "stall":
            return bool(past(t, stall))
        if sign == "busy":
            return data["busy"].get(t, 0.0) >= 0.9
        raise ValueError(sign)

    events = []
    for user in sorted(seconds):

        def part(t):
            return seconds[user].get(t, 0.0) / max(1.0, data["total"].get(t, 0.0))

        held = {}
        for t in times:
            recent = [t - i * RULE_STEP for i in range(3)]
            # avg_over_time: of the samples there are
            parts = [part(x) for x in recent if x in seconds[user]]
            mean = sum(parts) / len(parts) if parts else 0.0
            held[t] = mean if mean >= share and any(slow_then(user, x) for x in recent) else 0.0
        told = ended = None
        for t in times:
            if not held[t]:
                continue
            total = sum(RULE_STEP for x in range(t - window + RULE_STEP, t + 1, RULE_STEP) if held.get(x))
            if total >= warn and (told is None or t - told >= window):
                told = t
                events.append(("told", user, t, total, held[t]))
            if (
                total >= after
                and told is not None
                and t - told >= after - warn
                and (ended is None or t - ended >= window)
            ):
                ended = t
                events.append(("ended", user, t, total, held[t]))
    return sorted(events, key=lambda e: (e[2], e[1], e[0]))


# The report.


def median(values):
    values = list(values)
    return statistics.median(values) if values else 0.0


def report(rows, splits, out):
    by_day = defaultdict(list)
    for r in rows:
        by_day[stamp(r["time"], "%Y-%m-%d")].append(r)
    print(
        f"== days ({STEP // 60}-minute samples; a stall: {STALL_NODES} nodes or more past the stall threshold)",
        file=out,
    )
    print(
        "day         samples  WRITE: 1 node  stall  worst s  median s   READ: 1 node  stall   dirty GiB max  disk busy",
        file=out,
    )
    for day in sorted(by_day):
        v = by_day[day]
        print(
            f"{day} {len(v):8d} {sum(1 for r in v if r['write_nodes']):14d} "
            f"{sum(1 for r in v if r['write_nodes'] >= STALL_NODES):6d} {max(r['write'] for r in v):8.1f} "
            f"{median(r['write'] for r in v):9.3f} {sum(1 for r in v if r['read_nodes']):14d} "
            f"{sum(1 for r in v if r['read_nodes'] >= STALL_NODES):6d} {max(r['dirty'] for r in v) / 2**30:15.1f} "
            f"{statistics.mean(r['busy'] for r in v):10.2f}",
            file=out,
        )
    print("\n== when (the share of samples that stalled, under each condition)", file=out)
    for title, part in periods(rows, splits):
        print(f"{title}:", file=out)
        for condition, n, bad in shares(part):
            print(
                f"  {condition:52s} {n:6d} samples {bad:5d} stalled {100 * bad / n if n else 0:6.2f}%",
                file=out,
            )
    found = episodes(rows)
    print(f"\n== episodes ({len(found)})", file=out)
    for e in found:
        worst = max(e, key=lambda r: max(r["write"], r["read"]))
        writer, reader = max(r["login_write"] for r in e), max(r["login_read"] for r in e)
        print(
            f"{stamp(e[0]['time'])} {(e[-1]['time'] - e[0]['time']) // 60 + STEP // 60:4d} min  "
            f"WRITE {worst['write']:6.1f} s on {worst['write_nodes']}  READ {worst['read']:5.2f} s on {worst['read_nodes']}  "
            f"disk {worst['busy']:.2f} busy, {worst['written'] / 1e6:5.1f} MB/s written, "
            f"dirty {worst['dirty'] / 2**20:6.0f} MiB, in writeback {worst['writeback'] / 2**20:5.0f} MiB  "
            f"login writes {writer[0]:4.0f}/s {writer[1]}, reads {reader[0]:4.0f}/s {reader[1]}",
            file=out,
        )


def report_replay(data, figures, events, out):
    print("\n== replay of the I/O rule", file=out)
    print(
        f"share {figures['share']:.0%}, slow {figures['slow']:g} s, told at {figures['warn'] / 60:g} min, "
        f"ended at {figures['after'] / 60:g} min, within {figures['window'] / 3600:g} h",
        file=out,
    )
    for sign, title in SIGNS.items():
        found = replay(data, sign, **figures)
        told = [e for e in found if e[0] == "told"]
        ended = [e for e in found if e[0] == "ended"]
        print(
            f"{sign:7s} {title:55s} told {len(told):3d} ({len({e[1] for e in told})} people)  "
            f"ended {len(ended):3d} ({len({e[1] for e in ended})} people)",
            file=out,
        )
        if events or sign == "rule":
            for kind, user, t, total, part in found:
                print(
                    f"          {kind:5s} {stamp(t)} {user:16s} share {part:4.0%}, {total // 60:3d} min held",
                    file=out,
                )


# The shares the I/O rule can judge by (roles/prometheus rules io-usage.yml), each with
# its own record of who held the disk.
BASES = {
    "estimate": "user_mount:disk_share_estimated",
    "proven": "user_mount:disk_share_proven",
    "measured": "user_mount:disk_share_measured",
}


def fetch_bases(prom, mount, start, end):
    """{basis: {user: {time: 1}}}: who held MOUNT at each step, on each basis, and
    "fresh": {time: 1} the steps the server's measure was there (mount:nfsd_usage:fresh)."""
    data = {
        basis: {who: points for (who,), points in prom.series(
            f'{record}:heavy{{mountpoint="{mount}"}}', start, end, RULE_STEP, ("user",)).items()}
        for basis, record in BASES.items()
    }  # fmt: skip
    data["fresh"] = prom.one(f'mount:nfsd_usage:fresh{{mountpoint="{mount}"}}', start, end, RULE_STEP)
    return data


def compare_bases(data):
    """({user: {basis: seconds held}}, [(time, {basis: sorted people holding})]: every
    step the server's measure was there and the estimate and the measure name different
    people)."""
    held = defaultdict(lambda: dict.fromkeys(BASES, 0))
    for basis in BASES:
        for who, points in data[basis].items():
            held[who][basis] += RULE_STEP * len(points)
    differ = []
    for t in sorted(data["fresh"]):
        named = {basis: sorted(w for w, points in data[basis].items() if t in points) for basis in BASES}
        if named["estimate"] != named["measured"]:
            differ.append((t, named))
    return dict(held), differ


def report_bases(data, out):
    print("\n== who held the disk, on each basis of the share", file=out)
    held, differ = compare_bases(data)
    if not data["fresh"]:
        print("the NFS server's measure was not there in the period (roles/nfsd_usage)", file=out)
    print(f"{'person':16s} " + " ".join(f"{b:>9s}" for b in BASES) + "  (minutes held)", file=out)
    for who, by in sorted(held.items(), key=lambda kv: -max(kv[1].values())):
        print(f"{who:16s} " + " ".join(f"{by[b] // 60:9d}" for b in BASES), file=out)
    print(f"samples where the estimate and the measure name different people: {len(differ)}", file=out)
    for t, named in differ:
        print(f"  {stamp(t)} " + "; ".join(f"{b} {', '.join(p) or '-'}" for b, p in named.items()), file=out)


def figure(prom, expr):
    found = prom.instant(expr)
    return float(found[0]["value"][1]) if found else None


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def main(argv=None, out=sys.stdout):
    parser = cli.parser(__doc__)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--split", action="append", default=[])
    parser.add_argument("--mount", default="/home")
    parser.add_argument("--url")
    parser.add_argument("--usage", default=USAGE)
    parser.add_argument("--share", type=float)
    parser.add_argument("--warn-hours", type=float)
    parser.add_argument("--after-hours", type=float)
    parser.add_argument("--window-hours", type=float)
    parser.add_argument("--nodes", type=int)
    parser.add_argument("--events", action="store_true")
    parser.add_argument("--bases", action="store_true")
    args = parser.parse_args(argv)
    url = args.url or read_json(SITE).get("prometheus_url")
    if not url:
        parser.error(f"no --url and no prometheus_url in {SITE}")
    prom = Prometheus(url)
    end = when(args.until) if args.until else int(time.time())
    start = when(args.since) if args.since else end - 14 * 86400
    start, end = start // RULE_STEP * RULE_STEP, end // RULE_STEP * RULE_STEP
    slow = figure(prom, f'max(deepops_nfs_client_slow_seconds{{mountpoint="{args.mount}"}})')
    stall = figure(prom, f'max(deepops_nfs_client_stall_seconds{{mountpoint="{args.mount}"}})')
    if slow is None or stall is None:
        raise SystemExit(f"nfs_stalls: no slow and stall thresholds exported for {args.mount}")
    report(samples(fetch_samples(prom, args.mount, start, end), stall), [when(s) for s in args.split], out)
    if args.bases:
        report_bases(fetch_bases(prom, args.mount, start, end), out)
    rule = read_json(args.usage).get("io") or {}
    given = {
        "share": args.share if args.share is not None else rule.get("share"),
        "warn": args.warn_hours if args.warn_hours is not None else rule.get("cancel_warn_hours"),
        "after": args.after_hours if args.after_hours is not None else rule.get("cancel_after_hours"),
        "window": args.window_hours if args.window_hours is not None else rule.get("cancel_window_hours"),
    }
    missing = [f"--{k}{'' if k == 'share' else '-hours'}" for k, v in given.items() if not v]
    if missing:
        print(f"\nno replay: {args.usage} does not say the rule's {', '.join(missing)}; give them", file=out)
        return 0
    after, warn = round(given["after"] * 3600), round(given["warn"] * 3600)
    figures = {
        "share": given["share"], "slow": slow, "stall": stall, "nodes": args.nodes or rule.get("slow_nodes") or 1,
        # the step that tells is "warn" hours before the one that ends
        "warn": after - warn, "after": after, "window": round(given["window"] * 3600),
    }  # fmt: skip
    report_replay(fetch_rule(prom, args.mount, start, end), figures, args.events, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
