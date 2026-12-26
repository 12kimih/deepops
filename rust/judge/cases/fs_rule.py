"""fs_rule: who holds a filesystem, by the modes of a site, and what is ended of whom."""

from cases.ladder import NOW, driven
from cases.ladder import record, reply
from ranges import url

HELD = "source_mount:fs_share:heavy and count_over_time(source_mount:fs_share:heavy[{0}m:1m]) >= {0}"
JOB = {
    "source": "job",
    "job_id": "100",
    "user": "alice",
    "account": "a",
    "partition": "p",
    "mountpoint": "/data",
    "host": "",
}
LOGIN = {"source": "login", "host": "login1", "user": "bob", "mountpoint": "/data"}
MEASURE = 'source_mount_measure:fs_share:ratio5m{{source="login", host="{host}", user="{user}", mountpoint="{mountpoint}"}}'
CFG = {"fs_minutes": 15, "fs_cancel_jobs": "enforce", "fs_end_processes": "enforce"}
FOUND = {"key": "77:12345", "pid": 77, "comm": "cp", "moved": 5000}
CANCELLED = {
    "slurm/scontrol.jobs": reply([record(100, "RUNNING", user_name="alice")]),
    "slurm/after": reply([record(100, "CANCELLED")]),
    "slurm/scontrol.update": "",
}


def cases():
    out = []

    def act(
        name,
        sources,
        state=None,
        here="login1",
        preview=False,
        found=FOUND,
        ended=True,
        files=CANCELLED,
        measures=None,
        **cfg,
    ):
        cfg = {**CFG, **cfg}
        instant = {
            HELD.format(cfg["fs_minutes"]): sources,
            **{MEASURE.format(**LOGIN): [({"measure": k}, v) for k, v in (measures or {}).items()]},
        }
        out.append(driven(name, "act", cfg, url("fs-" + name.replace(" ", "-").replace("'", ""), instant=instant), state or {}, NOW, here, preview, {"bob": 1002, "eve": 1003}, found, ended,
                          module="fs_rule", fakes="reports", files=files))  # fmt: skip

    both = [(JOB, 0.875), (LOGIN, 0.5)]
    act("nobody", [])
    act("a job and a login", both)
    act("only said", both, fs_cancel_jobs="report", fs_end_processes="report")
    act(
        "said before",
        both,
        {"would": {"job 100": {"t": NOW - 60, "what": "w"}}},
        fs_cancel_jobs="report",
        fs_end_processes="report",
    )
    act("a job said, a login ended", both, fs_cancel_jobs="report")
    act("off", both, fs_cancel_jobs="off", fs_end_processes="off")
    act("jobs off", both, fs_cancel_jobs="off")
    act("a preview", both, preview=True)
    act("a preview of what was said", both, {"would": {"job 100": {"t": NOW - 60}}}, preview=True)
    act(
        "done before",
        both,
        {"done": {"job 100": {"t": NOW - 60}, "login login1 bob /data": {"t": NOW - 21599}}, "more": 1},
    )
    act(
        "done long ago",
        both,
        {
            "done": {"job 100": {"t": NOW - 21600}, "x": 5, "y": {"t": NOW}, "z": {}},
            "would": {"old": {"t": 1}},
        },
    )
    act("another host", [(LOGIN, 0.5)], here="login2")
    act("no name of its own", [(LOGIN, 0.5)], here="")
    act("no name on either side", [({**LOGIN, "host": ""}, 0.5)], here="")
    act("a job on two mounts", [(JOB, 0.5), ({**JOB, "mountpoint": "/home"}, 0.75)], fs_cancel_jobs="report")
    act(
        "a preview of a job on two mounts", [(JOB, 0.5), ({**JOB, "mountpoint": "/home"}, 0.75)], preview=True
    )
    act("a person unknown here", [({**LOGIN, "user": "gone"}, 0.5)])
    act("no process", [(LOGIN, 0.999)], found=None)
    act("still there", [(LOGIN, 0.5)], ended=False)
    act("it may not be ended", [(LOGIN, 0.5)], ended="[Errno 1] Operation not permitted")
    act("by metadata", [(LOGIN, 0.5)], measures={"meta": 0.8, "bytes": 0.7})
    act("by bytes", [(LOGIN, 0.5)], measures={"meta": 0.7, "bytes": 0.7})
    act("by metadata alone", [(LOGIN, 0.5)], measures={"meta": 0.1})
    act(
        "another's job by now",
        [(JOB, 1)],
        files={**CANCELLED, "slurm/scontrol.jobs": reply([record(100, "RUNNING", user_name="bob")])},
    )
    act("no answer of Slurm's", [(JOB, 1), (LOGIN, 0.5)], files={})
    act(
        "several",
        [
            ({**JOB, "mountpoint": m, "job_id": j}, s)
            for m, j, s in (
                ("/b", "3", 0.5),
                ("/a", "2", 0.5),
                ("/a", "1", 0.5),
                ("/a", "9", 0.75),
                ("/b", "4", 0.125),
            )
        ],
        fs_cancel_jobs="report",
        fs_minutes=3,
    )
    act("without labels", [({}, 0.5)])
    act(
        "shares of every size",
        [
            ({**JOB, "job_id": str(i)}, s)
            for i, s in enumerate((0.005, 0.015, 0.025, 0.995, 1.25, 0.125, 0.375))
        ],
        fs_cancel_jobs="report",
    )
    act("Prometheus refuses", "too many samples")
    out.append(
        driven(
            "Prometheus is away",
            "act",
            CFG,
            "http://127.0.0.1:9",
            {},
            NOW,
            "login1",
            False,
            {},
            None,
            True,
            module="fs_rule",
            fakes="reports",
        )
    )
    return out


F = "fs_rule"
BREAKS = [
    (F, "-h[\"share\"], key(h)", "h[\"share\"], key(h)"),
    (F, "[{int(minutes)}m:1m]", "[15m:1m]"),
    (F, "if k in done:", "if False:"),
    (F, "if mode == enforcement.OFF:", "if False:"),
    (F, "if not here or h[\"host\"] != here:", "if h[\"host\"] != here:"),
    (F, "found.get(\"meta\", 0) > found.get(\"bytes\", 0)", "found.get(\"meta\", 0) >= found.get(\"bytes\", 0)"),
    (F, "now - v.get(\"t\", 0) < KEEP", "now - v.get(\"t\", 0) <= KEEP"),
    (F, "KEEP = 6 * 3600", "KEEP = 5 * 3600"),
    (F, "            if k not in would:\n", "            if True:\n"),
    (F, "                if not preview:\n", "                if True:\n"),
    (F, "    if not preview:\n        state", "    if True:\n        state"),
    (F, "run, user=h[\"user\"])", "run)"),
    (F, "if preview or not enforcement.acts(mode):", "if not enforcement.acts(mode):"),
    (F, "                if not ended:\n                    failures", "                if False:\n                    failures"),
]  # fmt: skip
