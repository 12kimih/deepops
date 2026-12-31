"""site_usage: what the messages of a site read of its clusters, one of them another's."""

import json

from cases.ladder import NOW, driven
from ranges import url

OUTSIDE = "max by (host, device) (user_device:outside_gpu_util_ratio:max)"
PSEUDO = "tmpfs|devtmpfs|overlay|squashfs|vfat|efivarfs|ramfs|nsfs|fuse.*"
SELECT = f'{{mountpoint=~"/|/media/.*", fstype!~"{PSEUDO}"}}'
PEOPLE = "max by (filesystem, user) (disk_quota_used_bytes)"


def used(match=""):
    held = f"max by (host, device) (job_device:dcgm_gpu_util_ratio:max{match})"
    held = held if match else f"({held} or {OUTSIDE})"
    return f"avg(avg_over_time({held}[10m:1m]) and on (host, device) {held})"


def at(device, mount, value):
    return ({"device": device, "mountpoint": mount}, value)


OWN = {
    "vector(1)": [({}, 1)], "idle": [({"job": "7"}, 1)], "count(max by (node, gpu) (slurm_gpu_allocated))": [({}, 12)], used(): [({}, 0.51234)], "sum(max by (node, gpu_type) (slurm_gpu_configured))": [({}, 16)],
    f"count({OUTSIDE})": [({}, 2)], "max(slurm_waiting_jobs)": [({}, 3)], "max(slurm_waiting_gpus)": [({}, 24.9)], "count(max by (node) (slurm_node_out_since_seconds))": [],
    f"max by (device, mountpoint) (node_filesystem_size_bytes{SELECT})": [at("/dev/sda1", "/media/hdd", 1000.0), at("/dev/nvme0n1p2", "/", 500), at("/dev/nvme0n1p2", "/media/again", 500), at("/dev/sdb", "/media/raid", 2000), at("/dev/mapper/vg", "/media/lvm", 0), at("/dev/sdc1", "/media/ssd", 100), at("/dev/sdx1", "/media/mixed", 10), at("/dev/sdy1", "/media/tape", 10)],
    f"max by (device, mountpoint) (node_filesystem_avail_bytes{SELECT})": [at("/dev/sda1", "/media/hdd", 100.5), at("/dev/nvme0n1p2", "/", 450), at("/dev/sdb", "/media/raid", 1900), at("/dev/sdc1", "/media/ssd", 9)],
    "max by (device, rotational) (node_disk_info)": [({"device": d, "rotational": r}, 1) for d, r in (("sda", "1"), ("nvme0n1", "0"), ("sdb", "1"), ("sdc", "0"), ("sdd", ""), ("sdy", "1"))],
    "max by (controller, dg, media) (raid_pd_info)": [({"controller": "0", "dg": g, "media": m}, 1) for g, m in (("0", "SSD"), ("1", "SSD"), ("1", "HDD"), ("2", "tape"), ("2", "SSD"))],
    "max by (controller, dg, device) (raid_vd_info)": [({"controller": "0", "dg": g, "device": d}, 1) for g, d in (("0", "/dev/sdb"), ("1", "sdx"), ("2", "sdy1"), ("2", "sdy"), ("9", "sdz"), ("0", ""))],
    PEOPLE: [({"filesystem": f, "user": u}, v) for f, u, v in (("/media/hdd", "bob", 600), ("/media/hdd", "alice", 600), ("/media/hdd", "zoe", 700), ("/media/hdd", "none", 0), ("/", "bob", 1), ("/other", "bob", 9), ("/media/raid", "alice", 50))],
}  # fmt: skip
MATCH = 'account=~"t1.*"'
SHARE = {
    "vector(1)": [({}, 1)],
    f"count(max by (node, gpu) (slurm_gpu_allocated{{{MATCH}}}))": [({}, 4)],
    used(f"{{{MATCH}}}"): [],
}


def source(name, answer=None, **more):
    where = "http://127.0.0.1:9" if answer is None else url("site-" + name, instant=answer)
    return {"name": name, "url": where, **more}


def cases():
    out = []

    def read(name, sources, names=(), at=None, mounts="/|/media/.*", **more):
        out.append(driven(name, "read", sources, mounts, list(names), at, module="site_usage", **more))

    own, share = (
        source("own", OWN),
        source("share", SHARE, match=f" {MATCH} ", qos={"high_t1": "high"}, token="secret"),
    )
    read("one cluster", [own])
    read("one and a share", [share, own])
    read("the people of a roster", [own], ["alice", "bob"])
    read("as of a time", [own], at=NOW)
    read("one is away", [own, source("away"), source("share away", match=MATCH)])
    read("one that holds nothing", [source("empty", {})])
    read("one that refuses", [source("refuses", {**OWN, PEOPLE: "too many", "idle": "too many"})])
    read(
        "one that refuses its disks",
        [source("no-disks", {**OWN, "max by (controller, dg, media) (raid_pd_info)": "no"})],
    )
    read("no sources", [])
    # More people than the card names, some of them large on the smaller mount alone.
    people = [("/media/hdd", f"u{i:02d}", 1000 + 7 * i) for i in range(20)]
    people += [("/", f"r{i}", 90 - 10 * i) for i in range(5)] + [("/", "u03", 5), ("/", "u19", 2**41)]
    held = {**OWN, PEOPLE: [({"filesystem": f, "user": u}, v) for f, u, v in people]}
    read("many people", [source("many", held), own])
    for top in (2, 0, True, "3"):
        site = {
            "files": {"site.json": json.dumps({"status_top": top})},
            "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
        }
        read(f"many people, the first {top!r}", [source("many", held)], **site)
    read("a server whose name counts", [{**source("own", OWN), "name": "node 3"}])
    good = {"name": "a", "url": "http://127.0.0.1:9"}
    for name, sources in {
        "no name": [{"url": "u"}], "no url": [good, {"name": "x"}], "a text": ["a"], "an unknown key": [{**good, "color": 1, "zone": 2}], "a token of another kind": [{**good, "token": 5}], "mounts of before": [{**good, "mounts": ["/"]}],
        "a QoS that is a number": [{**good, "qos": {"a": 1}}], "a QoS list": [{**good, "qos": []}], "twice": [good, good],
        **{f"match {m!r}": [{**good, "match": m}] for m in ("", "  ", 'a="b"', 'a="b",', ' a =~ "b" , c!="d"\t', 'a="b" c="d"', 'a="b\\"c"', 'a="b\\', "a", 'a=b', 'a=="b"', '1a="b"', 'a="b",,', 'a="b"}', 'a!~"b"\n', 'é="b"', 'aé="b"', 'a="b\nc"', 'a="\\\n"')},
    }.items():  # fmt: skip
        read(f"config: {name}", sources)
    out.append(
        driven(
            "disks",
            "disks",
            *(
                "/dev/nvme0n1p1",
                "nvme0n1",
                "/dev/nvme0n1p",
                "/dev/nvme10n12p34",
                "/dev/sda1",
                "/dev/sda",
                "/dev/xvdab12",
                "/dev/mapper/vg-root1",
                "mmcblk0p2",
                "md127p1",
                "md127",
                "nbd0p1",
                "loop7p1",
                "/dev/hdc3",
                "/dev/sd1",
                "sdA1",
                "a/",
                "/",
                "",
                "nas:/home",
                "vda15",
                "nvme0p1",
                "p1",
                "sdap1",
            ),
            module="site_usage",
        )
    )
    out.append(
        driven(
            "shares",
            "shares",
            [1, 3],
            [0, 5],
            [5, 0],
            [0, 0],
            [995, 1000],
            [0.5, 100],
            [1.5, 100],
            [2.5, 100],
            module="site_usage",
        )
    )
    return out


S = "site_usage"
BREAKS = [
    (S, "return [s for s in sources if not s.match]", "return list(sources)"),
    (S, "used = used if s.match else f\"({used} or {OUTSIDE_GPUS})\"", "used = used"),
    (S, "own.get(\"configured\") or None", "own.get(\"configured\")"),
    (S, "            if not s.match:\n                out[s.name] = dict(SILENT)\n", ""),
    (S, "            if device in seen:\n                continue\n", ""),
    (S, "        kind.update(volumes)\n", ""),
    (S, "\"HDD\" if \"HDD\" in media else \"SSD\"", "\"SSD\" if \"SSD\" in media else \"HDD\""),
    (S, "and media <= set(KINDS.values())", ""),
    (S, "if r[1] > 0 and (not names or r[0] in names)", "if r[1] > 0"),
    (S, "key=lambda r: (-r[1], r[0])", "key=lambda r: -r[1]"),
    (S, "total - free.get((device, mount), total)", "total - free.get((device, mount), 0)"),
    (S, "> d[\"used\"] > 0", "> 0"),
    (S, "if len({s.name for s in out}) != len(out):", "if False:"),
    (S, "(?=p\\d+$)", "(?=p\\d*$)"),
    (S, "f.split(\":\", 1)[0]", "f"),
    (S, "[:OF_EACH_MOUNT]", "[:0]"),
    (S, "ranked = sorted(held, key=lambda u: (-sum(held[u].values()), u))", "ranked = sorted(held)"),
    (S, "| set(ranked[:top])", "| set(ranked[: top + 1])"),
    (S, "NO_ANSWER if name in quiet else NO_FIGURES", "NO_ANSWER"),
    (S, "bar(100 * d[\"used\"] / d[\"size\"] if d[\"size\"] else None)", "bar(100 * d[\"used\"] / (d[\"size\"] or 1))"),
    (S, "return cards.grid((\"user\", \"total\", *map(cards.Name, mounts)), body) if body else \"\"", "return cards.grid((\"user\", \"total\", *map(cards.Name, mounts)), body)"),
]  # fmt: skip
