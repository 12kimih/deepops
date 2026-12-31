"""usage and usage submit: a person against every rule, by made-up slices, quotas, records and
answers of Slurm and Prometheus; and each source that fails, alone."""

import json
import random

import stub
from cases import disk_report, idle, io_load, io_report, person_alerts, sq
from judge import NOW, Case
from person import rules_file

DAY = 86400
WHOLE = {
    "prometheus_url": "",
    "scratch": {"root": "/scratch", "stale_days": 30, "grace_days": 7, "above_fill": 0.8},
    "container_cache": {"unused_days": 14, "max_used_percent": 85},
    "login": {
        "CPUQuota": "800%",
        "MemoryMax": "64G",
        "MemoryHigh": "48G",
        "TasksMax": 4096,
        "IOAccounting": "yes",
    },
    "login_people": {"user2": {"CPUQuota": "1600%", "MemoryMax": "128G"}},
    "login_tmp": {"bytes": 50 << 30, "files": 1000000},
    "qos_licenses": {"high_t1": "high", "high_t2": "high"},
    "cpu_job_license": "cpu",
    "ssh": {"on": True},
    "queued": {"on": True},
    "ends_dir": "{dir}/ends",
    "warn_fraction": 0.9,
    "notify_medium": "slack",
    "qos_order": ["high_t1", "low"],
    "account_order": ["acct2", "acct1"],
    "job_accounts": [],
}
PASSWD = "root:x:0:0::/root:/bin/bash\n" + "".join(
    f"user{n}:x:{5000 + n}:5000::/home/user{n}:/bin/bash\n" for n in range(1, 30)
)
SITE = {
    "title": "Lab cluster",
    "hosts": ["login-b", "login-a", "n10", "n9"],
    "docs_url": "https://docs.example.org/",
    "scratch_root": "/scratch",
}
SLICE = {"memory.current": 5 << 30, "memory.max": 64 << 30, "pids.current": 312, "pids.max": 4096, "cpu.max": "800000 100000",
         "cpu.stat": "usage_usec 5000000\nuser_usec 1\n"}  # fmt: skip
# The CPU a run itself took is taken from its person's, and no two runs take the same.
CPU = (
    (r'("name": "CPU",\s+"mine": )"\d+\.\d"', r'\1"some"', "the CPU a run took itself is measured"),
    (r"CPU( +)\d+\.\d( +)", r"CPU\1x.x\2", "the CPU a run took itself is measured"),
    (r"CPU \d+\.\d", "CPU x.x", "the CPU a run took itself is measured"),
)


def series(user="user1", **more):
    """What Prometheus says of USER where every rule is well; MORE by a metric's short name."""
    host = lambda metric, person="", **hosts: (f'{metric}{{user="{user}"}}' if person else metric,  # noqa: E731
                                               [stub.sample(str(v), host=h.replace("_", "-")) for h, v in hosts.items()])  # fmt: skip
    found = dict((
        host("scratch_space_last_success_timestamp_seconds", n10=NOW - 3600, n9=NOW - 90000),
        host("scratch_space_purge_enforced", n10=1),
        host("container_storage_gc_last_success_timestamp_seconds", n10=NOW - 3600),
        host("ssh_rate_refuse_sessions", login_a=100, login_b=50, other=100),
        host("ssh_rate_window_seconds", login_a=600, login_b=900),
        host("ssh_rate_warn_sessions", login_a=90, login_b=45),
        host("ssh_rate_new_sessions", "user", login_a=3),
    ))  # fmt: skip
    for name, hosts in more.items():
        person = name.startswith(("due", "listed", "next", "sessions", "until", "repeats"))
        metric = {"due": "scratch_space_purge_due_files", "due_bytes": "scratch_space_purge_due_bytes",
                  "listed": "scratch_space_purge_listed_files", "listed_bytes": "scratch_space_purge_listed_bytes",
                  "next": "scratch_space_purge_next_timestamp_seconds", "enforced": "scratch_space_purge_enforced",
                  "scratch": "scratch_space_last_success_timestamp_seconds", "cache": "container_storage_gc_last_success_timestamp_seconds",
                  "sessions": "ssh_rate_new_sessions", "until": "ssh_rate_blocked_until_seconds", "repeats": "ssh_rate_block_repeats",
                  "refuse": "ssh_rate_refuse_sessions", "window": "ssh_rate_window_seconds", "warn": "ssh_rate_warn_sessions"}[name]  # fmt: skip
        query, samples = host(metric, person, **hosts)
        found[query] = samples
    return found


class Maker:
    """Makes the cases: each a config, a slice, a quota, an end, and what the sources say."""

    def __init__(self, busy):
        self.busy, self.made = busy, []

    def __call__(self, name, *args, config=None, slices=SLICE, quota=("1000000", "3000", 50 << 30, "1000000"), end=None, prom=None, replies=None,
                 whole=None, uid=5001, host=(), files=None, env=None, **more):  # fmt: skip
        settings = {k: v for k, v in {**WHOLE, **(config or {})}.items() if v is not None}
        if prom is not None:
            answer = prom if "body" in prom or "status" in prom or "delay" in prom else {"series": prom}
            settings["prometheus_url"] = stub.url(f"usage-{len(self.made)}", **answer)
        given = {"usage.json": json.dumps(settings) if whole is None else whole, "passwd": PASSWD, "site.json": json.dumps(SITE),
                 "slurm": replies or self.busy, "ends/other": ""}  # fmt: skip
        for file, text in (slices or {}).items():
            given[f"cgroup/user.slice/user-{uid}.slice/{file}"] = f"{text}\n"
        if end is not None:
            given["ends/user1"] = end if isinstance(end, str) else json.dumps(end)
        lines = ["?passwd\t{dir}/passwd", "?path\t/sys/fs/cgroup\t{dir}/cgroup", *host]
        lines += [f"?quota\t{uid}\t" + "\t".join(map(str, quota))] if quota else [f"?quota\t{uid}\terrno\t3"]
        self.made.append(Case(name=name, program="usage", args=args, files={**given, **(files or {})}, host=lines, masks=CPU,
                              env={"FIXTURES": "{dir}/slurm", "CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/usage.json",
                                   "CLUSTER_TOOLS_SITE": "{dir}/site.json", "JUDGE_NOW": "{dir}/now", **(env or {})}, **more))  # fmt: skip
        self.made[-1].files["now"] = str(NOW)

    def both(self, name, *args, **more):
        """As the table of every rule, and as JSON."""
        self(name, *args, "--all", **more)
        self(f"{name}, as JSON", *args, "--json", **more)


def commands(add, prom):
    for args in (
        (), ("--all",), ("-a", "--json"), ("-h",), ("--help",), ("--completion", "bash"), ("--themes",), ("--ascii", "-a"), ("--color", "always", "-a"),
        ("--color", "always"), ("submit",), ("submit", "--json"), ("submit", "-h"), ("submit", "--help"), ("submit", "--completion", "bash"),
        ("submit", "--color", "always", "--theme", "latte"), ("submit", "-u", "user4"), ("submit", "--ascii", "--wide"),
        ("-u", "user4"), ("-u", "user4", "--json"), ("-u", "user2", "-a"), ("-u", "user1"), ("-u", ""), ("--user", "nobody"), ("submit", "-u", "nobody", "--json"),
        ("--bogus",), ("submit", "--bogus"), ("stray",), ("-u",), ("submit", "stray"), ("--completion", "zsh"), ("submit", "submit"),
        ("login-node",), ("login-node", "--json"), ("login-node", "-h"), ("login-node", "--help"), ("login-node", "--completion", "bash"),
        ("login-node", "--color", "always"), ("login-node", "-u", "nobody"), ("login-node", "--bogus"),
        ("--completion",), ("--json", "submit"), ("--wide", "-a"), ("--no-all",),
    ):  # fmt: skip
        add(f"called {' '.join(args) or 'plain'}", *args, prom=prom)
    for columns in (30, 44, 60, 80, 100, 150):
        add(f"{columns} columns", "-a", prom=prom, env={"COLUMNS": str(columns)})
        add(f"submit in {columns} columns", "submit", prom=prom, env={"COLUMNS": str(columns)})
        add(f"a terminal of {columns} columns", prom=prom, tty=(columns, 30), env={"TERM": "xterm-256color"})
    add("nobody reads it", prom=prom, unread=True)
    add("a person of the directory alone, which is away", prom=prom, env={"USER": "gone"})
    add("the same, by name", "-u", "gone", prom=prom, env={"USER": "gone"})


def configs(add, prom):
    parts = [
        k
        for k in WHOLE
        if k not in ("prometheus_url", "login_people", "qos_licenses", "account_order", "job_accounts")
    ]
    for part in parts:
        add.both(f"without {part}", prom=prom, config={part: None})
    nothing = dict.fromkeys(WHOLE) | rules_file({"queued": {}})
    add.both("a cluster that runs no rule", config=nothing)
    add("submit, where no rule runs", "submit", config=nothing)
    add("submit, where no rule runs, as JSON", "submit", "--json", config=nothing)
    add("a cluster that runs no rule, asked briefly", config=nothing)
    for number, (name, whole) in enumerate((("no JSON", "{"), ("a list", "[]"), ("an unknown key", {**WHOLE, "colour": 1}), ("no address", {"scratch": {}}),
                                            ("a wrong kind", {**WHOLE, "scratch": []}), ("a retired key", {**WHOLE, "submit_policy": 1, "_comment": ""}))):  # fmt: skip
        text = whole if isinstance(whole, str) else json.dumps(whole)
        add(f"config {number}: {name}", whole=text)
        add(f"config {number}: {name}, submit", "submit", whole=text)
        add(f"config {number}: {name}, in the help", "--help", whole=text)
    add("no config", files={"other.json": ""}, env={"CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/none.json"})
    add("no config, the help", "--help", env={"CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/none.json"})
    add("nobody is told, the help", "--help", config={"notify_medium": "none"})
    add("no scratch space, the help", "--help", files={"site.json": json.dumps({**SITE, "scratch_root": ""})})
    for measured in (False, True):
        named = {"site.json": json.dumps({**SITE, "io_share_measured": measured})}
        add(f"an export measured: {measured}, the help", "--help", files=named)
    add(
        "the site's address of Prometheus",
        files={"site.json": json.dumps({**SITE, "prometheus_url": stub.url("usage-site", series=prom)})},
    )
    add("no site facts", "--json", prom=prom, env={"CLUSTER_TOOLS_SITE": "{dir}/none.json"})


def of_the_node(add, prom):
    """The user slice, its limits, and the quota of the node's own disk."""
    G = 1 << 30
    for name, slices in (
        ("no session here", None), ("no limits at all", {**SLICE, "memory.max": "max", "pids.max": "max", "cpu.max": "max 100000"}),
        ("no files of the slice", {"cgroup.procs": ""}), ("memory at its limit", {**SLICE, "memory.current": 64 * G}),
        ("memory near it", {**SLICE, "memory.current": int(64 * G * 0.9) + 1}), ("memory just under", {**SLICE, "memory.current": int(64 * G * 0.9) - 1}),
        ("tasks at their limit", {**SLICE, "pids.current": 4096}), ("tasks near it", {**SLICE, "pids.current": 3687}),
        ("tasks past it", {**SLICE, "pids.current": 5000}), ("half a CPU", {**SLICE, "cpu.max": "50000 100000"}),
        ("an odd period", {**SLICE, "cpu.max": "333333 100000"}), ("no period", {**SLICE, "cpu.max": "50000"}), ("a period of 0", {**SLICE, "cpu.max": "50000 0"}),
        ("an empty limit of CPUs", {**SLICE, "cpu.max": ""}), ("a count that is no number", {**SLICE, "pids.current": "many"}),
        ("an empty count", {**SLICE, "pids.current": ""}), ("no cpu.stat", {k: v for k, v in SLICE.items() if k != "cpu.stat"}),
    ):  # fmt: skip
        add.both(f"slice: {name}", prom=prom, slices=slices)
        if name not in (
            "no period",
            "a period of 0",
            "a count that is no number",
        ):  # what the kernel never writes
            add(f"login-node, slice: {name}", "login-node", slices=slices)
    # The CPU between two looks: a second in which the slice used so much. That second is the
    # clock's own: a figure near a mark (nine tenths of the limit) lies far enough past it,
    # and so does one near a digit more, whose column would be wider.
    for used, quota in ((990, "800000"), (990, "200000000"), (7, "800000"), (799, "80000000")):
        later = {f"cgroup/later-{used}": f"usage_usec {5000000 + used * 1000000}\n"}
        for args in (("-a",), ("--json",)):
            add(f"slice: {used} CPUs of {quota} {args}", *args, prom=prom, slices={**SLICE, "cpu.max": f"{quota} 100000"}, files=later,
                host=(f"at\topen\tcpu.stat\t2\trun\t/usr/bin/cp {{dir}}/cgroup/later-{used} {{dir}}/cgroup/user.slice/user-5001.slice/cpu.stat",))  # fmt: skip
    for file in ("cpu.stat", "cpu.max", "memory.current", "pids.max"):
        add(
            f"login-node, slice: {file} may not be read",
            "login-node",
            host=(f"at\topen\t{file}\t1\terrno\t13",),
        )
        add.both(
            f"slice: {file} may not be read",
            prom=prom,
            host=(f"at\topen\t{file}\t1\terrno\t13", f"?at\topen\t{file}\t2\terrno\t13"),
        )
    for name, quota in (
        ("none here", None), ("no limit", (5, 5, 0, 0)), ("space alone", (G, 5, 50 * G, 0)), ("files alone", (G, 5, 0, 100)), ("space near", (46 * G, 5, 50 * G, 100)),
        ("space full", (50 * G, 5, 50 * G, 100)), ("files full", (G, 100, 50 * G, 100)), ("files near, space full", (51 * G, 91, 50 * G, 100)),
        ("nothing held", (0, 0, 50 * G, 100)), ("another's", ("errno", 1)), ("refused otherwise", ("errno", 13)), ("no quota in this kernel", ("errno", 38)),
        ("large", (12345678901234, 98765432, 1 << 50, 250000000)),
    ):  # fmt: skip
        add.both(f"tmp: {name}", prom=prom, quota=quota)
        add(f"tmp alone: {name}", "-a", prom=prom, quota=quota, slices=None)
        add(f"login-node, tmp: {name}", "login-node", *(("--json",) if quota else ()), quota=quota)
    for number, limits in enumerate((
        {"CPUQuota": "50%"}, {"CPUQuota": "12.5%", "TasksMax": "200"}, {"CPUQuota": "x"}, {"CPUQuota": 200}, {"CPUQuota": "200"}, {"CPUQuota": "1.%"},
        {"TasksMax": "10%"}, {"TasksMax": "infinity"}, {"MemoryMax": "infinity", "MemoryHigh": "1.5T"}, {"MemoryMax": "50%"}, {"MemoryMax": 1 << 31},
        {"MemoryMax": "0"}, {"IOWeight": 5}, {"MemoryMax": " 8G ", "TasksMax": " 7 "},
    )):  # fmt: skip
        add(
            f"limits {number}: {limits}",
            "--json",
            prom=prom,
            slices=None,
            quota=None,
            config={"login": limits, "login_tmp": None},
        )
        add(
            f"limits {number} with /tmp: {limits}",
            "-a",
            prom=prom,
            slices=None,
            quota=None,
            config={"login": limits},
        )
    add(
        "another's limits by their role",
        "-u",
        "user2",
        "--json",
        prom=series("user2"),
        slices=None,
        quota=None,
        uid=5002,
    )
    for near in (0.5, 1, 0, 0.0001):
        add.both(f"a warning at {near}", prom=prom, config={"warn_fraction": near})


def of_prometheus(add):
    soon, hour = NOW + 3 * DAY, 3600
    T = 1 << 40
    for name, says in (
        ("files due", {"due": {"n9": 1200}, "due_bytes": {"n9": T}, "next": {"n9": soon}}),
        ("files due on two hosts", {"due": {"n9": 1200, "n10": 3}, "due_bytes": {"n9": T, "n10": 7}, "next": {"n9": soon, "n10": soon - DAY}}),
        ("a million files due, and no date", {"due": {"n9": 1000000}, "due_bytes": {"n9": 0}}),
        ("files listed", {"listed": {"n9": 12345}, "listed_bytes": {"n9": 5 * T}}),
        ("files due, nothing removed yet", {"due": {"n9": 1}, "due_bytes": {"n9": 1}, "next": {"n9": soon}, "enforced": {"n9": 0}}),
        ("files due, one host removes", {"due": {"n9": 1}, "due_bytes": {"n9": 1}, "next": {"n9": soon}, "enforced": {"n9": 0, "n10": 1}}),
        ("files due, nobody says whether they go", {"due": {"n9": 1}, "due_bytes": {"n9": 1}, "next": {"n9": soon}, "enforced": {}}),
        ("the cleanup never ran", {"scratch": {}}), ("the cleanup has stopped", {"scratch": {"n9": NOW - 2 * DAY - 1}}),
        ("one cleanup of two has stopped", {"scratch": {"n9": NOW - 3 * DAY, "n10": NOW - 5}, "cache": {"n9": NOW - 3 * DAY, "n10": NOW - 5}}),
        ("the cleanup almost stopped", {"scratch": {"n9": NOW - 2 * DAY}}),
        ("the images' cleanup never ran", {"cache": {}}), ("the images' cleanup has stopped", {"cache": {"n9": NOW - 3 * DAY, "n10": NOW - 4 * DAY}}),
        ("no login node counts sessions", {"refuse": {}}), ("sessions near the level", {"sessions": {"login_b": 45, "login_a": 89}}),
        ("sessions at the level", {"sessions": {"login_b": 50, "login_a": 100}}), ("no warn level", {"warn": {}, "sessions": {"login_a": 100, "login_b": 49}}),
        ("no window", {"window": {}}), ("an odd window", {"window": {"login_a": 90, "login_b": 59}}),
        ("blocked", {"until": {"login_a": NOW + 600}}), ("blocked until tomorrow", {"until": {"login_a": NOW + DAY}, "sessions": {"login_a": 120}}),
        ("a repeated block", {"until": {"login_a": NOW + hour}, "repeats": {"login_a": 2}}), ("a first block", {"until": {"login_a": NOW + hour}, "repeats": {"login_a": 0}}),
        ("a block just over", {"until": {"login_a": NOW}, "repeats": {"login_a": 2}}),
        ("a fraction of a session", {"sessions": {"login_a": 89.9}, "warn": {"login_a": 89.5}}),
        ("a count that is no number", {"sessions": {"login_a": "many"}}), ("files that are no number", {"due": {"n9": "x"}}),
    ):  # fmt: skip
        add.both(name, prom=series(**says))
        add(f"{name}, nobody is told", "--json", prom=series(**says), config={"notify_medium": "none"})
    for fill in (None, 0, 0.855, 1):
        add(
            f"a cleanup above {fill}",
            "--json",
            prom=series(),
            config={"scratch": {**WHOLE["scratch"], "above_fill": fill}},
        )
    for part in ({"root": "/scratch"}, {"stale_days": 3, "root": "/s"}):
        add(
            f"a cleanup told by {sorted(part)} alone",
            "--json",
            prom=series(),
            config={"scratch": part, "container_cache": {"max_used_percent": 5}},
        )
    named = [
        {"metric": {"instance": f"{h}:9100"}, "value": [0, "100"]}
        for h in ("n9", "login-a", "z2", "z10", "[::1]")
    ]
    add.both("hosts by their address alone", prom={**series(), "ssh_rate_refuse_sessions": named})
    for name, answer in (("fails", {"status": 500, "body": "no"}), ("refuses", {"status": 400, "body": '{"status":"error","error":"bad query"}'}),
                         ("says nonsense", {"body": "{"}), ("says nothing", {"body": ""}), ("is cut short", {"body": "{}", "short": 5})):  # fmt: skip
        add.both(f"a Prometheus that {name}", prom=answer)
        add(f"a Prometheus that {name}, submit", "submit", prom=answer)
    add.both("no Prometheus there", config={"prometheus_url": "http://127.0.0.1:9"})
    add.both("no Prometheus named")
    add(
        "a person of quotes",
        "-u",
        'a"b\\',
        "--json",
        prom=series('a\\"b\\\\'),
        files={"passwd": PASSWD + 'a"b\\:x:5077:1::/:/x\n'},
        slices=None,
        quota=None,
    )


def of_slurm(add, prom, busy):
    cap = lambda n: {"set": True, "infinite": False, "number": n}  # noqa: E731
    # Everybody in the busy cluster, whose jobs meet its caps.
    for n in range(1, 12):
        add(f"submit of user{n}", "submit", "-u", f"user{n}", "--json", prom=series(f"user{n}"))
    for place, replies in (("drained", sq.drained_cluster()), ("recorded", sq.REPLIES / "slurm-26.05")):
        add(f"submit, {place}", "submit", "-u", "user14", replies=replies)

    def capped(submit, running, qos=None):
        def assoc(data):
            for a in data["associations"]:
                a["max"] = (
                    {"jobs": {"total": cap(submit), "active": cap(running)}} if submit is not None else {}
                )

        def levels(data):
            for q in data["qos"]:
                q["limits"].setdefault("max", {})["jobs"] = (
                    {"per": {"user": cap(qos)}, "active_jobs": {"per": {"user": cap(1)}}}
                    if qos is not None
                    else {}
                )

        return {"assoc": assoc, "qos": levels}

    def several(data):
        for n, j in enumerate(data["jobs"]):
            if n % 2 and j["qos"]:
                j.update(qos=f"low,{j['qos']}", job_state=["PENDING"])

    tried = sq.scene("usage-several-qos", sq.edited(busy, jobs=several, **capped(None, None, 2)))
    for n in range(1, 12):
        add(
            f"jobs of several QoS, user{n}",
            "submit",
            "-u",
            f"user{n}",
            "--json",
            prom=series(f"user{n}"),
            replies=tried,
        )

    # A cap on the CPUs of the jobs without GPUs, and jobs still on the old name of a QoS.
    def of_both_kinds(data):
        for q in data["qos"]:
            limits = [
                {"type": "license", "name": "cpu", "count": 48},
                {"type": "license", "name": "high", "count": 1},
            ]
            q["limits"].setdefault("max", {}).setdefault("tres", {})["per"] = {"user": limits}

    def holding(data):
        for n, j in enumerate(data["jobs"]):
            j["tres_alloc_str"] = f"{j['tres_alloc_str']},license/{'cpu=16' if n % 2 else 'high=1'}"

    both = sq.scene("usage-both-kinds", sq.edited(busy, qos=of_both_kinds, jobs=holding))
    for name, config in (("counted", {}), ("not counted", {"cpu_job_license": ""})):  # fmt: skip
        for user in ("user1", "user4"):
            for shown in ((), ("--json",)):
                add(
                    f"the CPUs of CPU jobs {name}, {user} {shown}",
                    "submit",
                    "-u",
                    user,
                    *shown,
                    replies=both,
                    config=config,
                )

    def of_a_lab(data):
        for a in data["associations"]:
            a.update(account="실험실", parent_account="", max={"jobs": {"total": cap(3), "active": cap(1)}})

    lab = sq.scene("usage-a-lab", sq.edited(busy, assoc=of_a_lab))
    for shown in ((), ("--json",)):
        add(f"an account of another script {shown}", "submit", "-u", "user1", *shown, replies=lab)

    for number, caps in enumerate(
        ((None, 1), (0, 0), (1, 1), (2, 2), (3, 3, 2), (10, 10, 10), (None, 1, 5), (200, 5, 0), (3, 9, 1000))
    ):
        place = sq.scene(f"usage-caps-{number}", sq.edited(busy, **capped(*caps)))
        for user in ("user1", "user4"):
            add(f"caps {caps} of {user}", "submit", "-u", user, replies=place)
            add(
                f"caps {caps} of {user}, as JSON",
                "submit",
                "-u",
                user,
                "--json",
                replies=place,
                config={"job_accounts": ["acct2"], "warn_fraction": 0.5},
            )
    for file, args in (("jobs", ()), ("qos", ()), ("assoc", ()), ("partitions", ())):
        place = sq.scene(f"usage-no-{file}", sq.edited(busy, **{file: "{"}))
        add.both(f"Slurm's {file} broken", prom=prom, replies=place, *args)
        add(f"Slurm's {file} broken, submit", "submit", prom=prom, replies=place)
        add(f"Slurm's {file} broken, submit as JSON", "submit", "--json", prom=prom, replies=place)
    add.both("no Slurm here", prom=prom, fakes="")
    add("no Slurm here, submit", "submit", prom=prom, fakes="")
    add(
        "a Slurm that does not answer", "submit", env={"FAKE_SLURM_SLEEP": "30", "CLUSTER_TOOLS_TIMEOUT": "1"}
    )
    from cases import qos

    for seed in range(90):
        r = random.Random(1000 + seed)
        base = sq.scene(f"made-{seed % 65}", sq.made_up(seed % 65))
        place = sq.scene(f"usage-made-{seed}", sq.edited(base, **qos.limited(seed)))
        rules = {k: v for k, v in qos.ordered(seed).items() if k != "prometheus_url"}
        licenses = {
            name: r.choice(("high", "other"))
            for name in r.sample(["high_a", "high_b", "high", "low", "normal"], 3)
        }
        add(f"made up {seed}", "submit", "-u", f"user{r.randint(1, 5)}", *r.choice(((), ("--json",))), replies=place,
            config={**rules, "qos_licenses": licenses, "warn_fraction": r.choice((0.5, 0.9))})  # fmt: skip


def of_the_roster(add, prom):
    from datetime import date, timedelta

    today = date(2026, 12, 26)
    for days in (-400, -1, 0, 1, 13, 14, 15, 400):
        ends = {"ends": str(today + timedelta(days)), "login_expires": str(today + timedelta(days + 30))}
        add.both(f"a membership that ends in {days} days", prom=prom, end=ends)
        add(f"a membership that ends in {days} days, submit", "submit", prom=prom, end=ends)
    for number, end in enumerate(("", " \n", "{", "null", "{}", "[]", "5", {"ends": ""}, {"ends": "soon", "login_expires": "x"}, {"ends": "2026-12-01"}, {"login_expires": "2026-12-01"},
                                  {"ends": "2026-13-01", "login_expires": "x"}, {"ends": "2027-1-1", "login_expires": "x"}, {"ends": "9999-12-30", "login_expires": "x"})):  # fmt: skip
        add.both(f"an end that is no end {number}: {end}", prom=prom, end=end)
        add(f"an end that is no end {number}, submit", "submit", prom=prom, end=end)
    add.both(
        "an end that may not be read",
        prom=prom,
        end={"ends": "2026-12-01"},
        host=("at\topen\tuser1\t1\terrno\t13",),
    )
    add.both(
        "an end the disk does not give",
        prom=prom,
        end={"ends": "2026-12-01"},
        host=("at\topen\tuser1\t1\terrno\t5",),
    )
    near = series(sessions={"login_a": 95}, cache={"n9": NOW - 9 * DAY})
    add(
        "near a limit, unknown and acting, in colour",
        "-a",
        "--color",
        "always",
        prom=near,
        slices={**SLICE, "pids.current": 4096},
    )
    add("near a limit alone, in colour", "--color", "always", prom=series(sessions={"login_a": 95}))
    add(
        "an end that may not be read, submit",
        "submit",
        prom=prom,
        end={"ends": "2026-12-01"},
        host=("at\topen\tuser1\t1\terrno\t13",),
    )


def of_every_rule(add, busy):
    """Every rule at once, as a site that runs them all has it: figures of each enforcer, by chance."""
    kinds = [rule for rule in person_alerts.RULES if rule != "login-limits"]
    parts = {
        "gpu_idle": {"idle_hours": 6, "idle_util_threshold": 0, "cancel": "enforce"}, "disk": {"holds_on": True}, "person_alerts": kinds,
        "io": {"mounts": ["/home", "/data"], "minutes": 15, "cancel_after_hours": 2, "cancel_window_hours": 6, "cancel_jobs": "enforce",
               "end_processes": "report", "login_hosts": ["n9"]},
    }  # fmt: skip
    for seed in range(140):
        r = random.Random(3000 + seed)
        config = {name: part for name, part in parts.items() if r.random() < 0.85}
        if "gpu_idle" in config:
            config["gpu_idle"] = {**config["gpu_idle"], "cancel": r.choice(("enforce", "report", "off"))}
        found = series(
            sessions={"login_a": r.choice((3, 95, 120))}, due={"n9": r.choice((0, 7))}, due_bytes={"n9": 7}
        )
        held = [disk_report.person(place, "user1", r.randrange(12 << 30), warn=r.choice((0, 5 << 30)), hard=r.choice((0, 10 << 30)),
                                   inodes=r.randrange(100), inode_hard=r.choice((0, 90)), starts=r.choice((0, 0, NOW + DAY)))
                for place in ("n9:/home", "n10:/data", "n2:/tmp") if r.random() < 0.6]  # fmt: skip
        held += [disk_report.project("n9:/data", "set", r.randrange(12 << 30), owners=r.choice(((), ("user1",))), hard=10 << 30,
                                     parts=[("a", "user1", "person", 1 << 30)] if r.random() < 0.5 else ())]  # fmt: skip
        found |= disk_report.series_of(*held)
        at = io_report.at
        rows = [("job", at("n1", "user1", job_id="7"), r.random()), ("share", at(user="user1"), r.random()), ("total", at(), 1.6), ("slow_at", at(), 0.1),
                ("proven", at("n1", "user1", job_id="7"), r.random()), ("held", at(user="user1"), r.choice((0, 900, 9000))),
                ("lately", at(user="user1"), r.choice((0, 60))), ("slow", at("n3"), 0.4)]  # fmt: skip
        found |= io_report.series_of(
            [row for row in rows if r.random() < 0.95], 15, 6 * 3600, "user1"
        ) | io_load.judged(0.4)
        gpus = {f"n1 {index}": idle.gpu(highest=r.choice(("0", "0", "50"))) for index in range(2)}
        found |= idle.series_of(gpus)
        alerts = [person_alerts.alert(rule, "user1", r.choice(("n1", "n9")), outcome=r.choice((None, "ended")))
                  for rule in kinds if r.random() < 0.3]  # fmt: skip
        found |= {person_alerts.firing("user1"): alerts} | person_alerts.figures(
            user="user1", containers=2, outside=3, rate=30, burst=60
        )
        jobs = [idle.job(900 + n, "user1", gres=(f"gpu:h100:1(IDX:{n})",)) for n in range(r.randrange(3))]
        place = sq.scene(
            f"usage-every-{len(jobs)}",
            sq.edited(busy, jobs=lambda data, more=jobs: data["jobs"].extend(more)),
        )
        args = r.choice((("--json",), ("--json",), ("--all",), (), ("submit",), ("submit", "--json")))
        add(
            f"every rule {seed} {' '.join(args)}",
            *args,
            prom=found,
            config={**config, "notify_medium": r.choice(("slack", "none"))},
            replies=place,
        )
    for ago in (60, 7 * 3600):
        jobs = [idle.job(900, "user1", suspend_time=idle.value(NOW - ago))]
        place = sq.scene(
            f"usage-resumed-{ago}", sq.edited(busy, jobs=lambda data, more=jobs: data["jobs"].extend(more))
        )
        found = series() | idle.series_of({"n1 0": idle.gpu()})
        add(
            f"a job resumed {ago} s ago",
            "--json",
            prom=found,
            config={"gpu_idle": parts["gpu_idle"]},
            replies=place,
        )
    for name, part in (
        ("disk", {"holds_on": True}),
        ("person_alerts", kinds),
        ("gpu_idle", parts["gpu_idle"]),
        ("io", parts["io"]),
    ):
        for why, answer in (("no Prometheus", None), ("one that fails", {"status": 500, "body": "no"})):
            add(f"{name} alone, {why}", "--json", prom=answer, config={name: part})
            add(f"{name} alone, {why}, submit", "submit", "--json", prom=answer, config={name: part})


def cases():
    busy = sq.busy_cluster()
    add, prom = Maker(busy), series()
    commands(add, prom)
    configs(add, prom)
    of_the_node(add, prom)
    of_prometheus(add)
    of_slurm(add, prom, busy)
    of_the_roster(add, prom)
    of_every_rule(add, busy)
    return add.made


FEWER = (63, 61, "a QoS has no earlier name, and the caller gives no share of its own")
BREAKS = [
    ("rules", "    load = slurm.once(load)\n", ""),
    ("submit_usage", "        load = slurm.once(load)\n", ""),
    ("login_usage", 'f"Login node use of {user}"', 'f"Login use of {user}"'),
    ("usage", '("warn", "warn", "{n} near a limit")', '("warn", "crit", "{n} near a limit")'),
    ("usage", 'return counts or [("all ok", "ok")]', 'return counts or [("all ok", "text")]'),
    ("usage", 'if state in ("ok", "elsewhere"):', 'if state == "elsewhere":'),
    ("usage", 'shown = [r for r in rows if r.state != "off"]', "shown = list(rows)"),
    ("usage", "folded = [] if every else", "folded = [] if not every else"),
    ("usage", "if len(groups) > 1:", "if groups:"),
    ("usage", "if len(parts) > 1:  # the rule", "if parts:  # the rule"),
    ("usage", 'and r.check != "usage"', ""),
    ("usage", "if asked and asked != me():", "if False:"),
    ("usage", 'cfg.get("prometheus_url") or site_info()', '"" or site_info()'),
    ("usage", "indent=2, ensure_ascii=False", "indent=2"),
    ("usage", 'acts = ("a notice, " if told else "")', 'acts = "a notice, "'),
    ("usage", "every=args.all", "every=True"),
    ("submit_usage", "for r in (\"running-limits\", \"queued-jobs\")]\n    else:", "for r in (\"queued-jobs\",)]\n    else:"),
    ("submit_usage", 'rules.unknown(r, str(e))', 'rules.unknown(r, rules.reason(e))'),
    ("submit_usage", 'f"Submissions of {user}"', 'f"Jobs of {user}"'),
    ("rules", 'PRESSING = ("act", "warn", "?", "ok", "elsewhere")', 'PRESSING = ("warn", "act", "?", "ok", "elsewhere")'),
    ("rules", 'row.mine in ("", tr("해당 없음"))', "True"),
    ("rules", "return bool(cfg[\"queued\"])", "return True"),
    ("rules", 'return float(cfg["warn_fraction"])', "return 0.9"),
    ("rules", "if now - max(runs.values()) > 2 * DAY:\n        return unknown(\"scratch-purge\"", "if now - min(runs.values()) > 2 * DAY:\n        return unknown(\"scratch-purge\""),
    ("rules", 'return unknown("container-cache", "정리 작업 이틀 넘게 미실행")', 'return row("container-cache", "", "", "off")'),
    ("rules", 'step = tr("알림") if tells(cfg) else tr("목록 등재")', 'step = tr("알림")'),
    ("rules", ".values() or [1]):", ".values() or [0]):"),
    ("rules", "if not all(series(prom, \"scratch_space_purge_enforced\"", "if not any(series(prom, \"scratch_space_purge_enforced\""),
    ("rules", "percent=100 * level", "percent=round(100 * level)"),
    ("rules", "elif n >= warn.get(host, cap):", "elif n > warn.get(host, cap):"),
    ("rules", "if until.get(host, 0) > now:", "if until.get(host, 0) >= now:"),
    ("rules", "int(repeats[host]) + 1", "int(repeats[host])"),
    ("rules", "sorted(refuse, key=place_key)", "sorted(refuse)"),
    ("rules", "int(window.get(host, 600) // 60)", "round(window.get(host, 600) / 60)"),
    ("rules", 'if used >= limit:\n        return "act"', 'if used > limit:\n        return "act"'),
    ("rules", 'if used >= near(cfg) * limit', 'if used > near(cfg) * limit + 1'),
    ("rules", "wait = sample - (clock() - began)", "wait = 0"),
    ("rules", "    except PermissionError:\n        return [\n", "    except FileExistsError:\n        return [\n"),
    ("rules", "if not held.hard_bytes and not held.hard_files:", "if not held.hard_bytes:"),
    ("rules", "((held.bytes, held.hard_bytes), (held.files, held.hard_files)) if hard]", "((held.bytes, held.hard_bytes),) if hard]"),
    ("rules", 'return (cfg.get("login_people") or {}).get(user) or cfg["login"]', 'return cfg["login"]'),
    ("rules", 'r"\\d+(\\.\\d+)?%"', 'r"\\d+%"'),
    ("rules", 'if str(limits.get("TasksMax", "")).strip().isdigit():\n        out', 'if str(limits.get("TasksMax", "")).isdigit():\n        out'),
    ("rules", 'full = (limit["used"] if limit["everyone"] is None else limit["everyone"]) >= limit["limit"]', 'full = limit["used"] >= limit["limit"]'),
    ("rules", 'figure = _mebibytes if limit["what"] == qos.WHAT["mem"] else _pieces', "figure = _pieces"),
    ("rules", '("PENDING", "RUNNING", "SUSPENDED", "CONFIGURING")', '("PENDING", "RUNNING")'),
    ("rules", "slurm.job_tasks(job)\n            level", "1\n            level"),
    ("rules", "level = order.qos_counted(job.get(\"qos\", \"\"))", "level = job.get(\"qos\", \"\")"),
    ("rules", 'and not counts.get(a.get("account", "")):', "and True:"),
    ("rules", 'if cap is not None and (q.get("name") in mine or by_qos.get(q.get("name"))):', 'if cap is not None and q.get("name") in mine:'),
    ("rules", 'state = "act" if n >= cap else "warn" if n >= near(cfg) * cap', 'state = "act" if n > cap else "warn" if n >= near(cfg) * cap'),
    ("rules", "sorted(qos_caps, key=order.qos)", "sorted(qos_caps)"),
    ("rules", "sorted(limits, key=order.account)", "sorted(limits)"),
    ("rules", "timedelta(days=14)", "timedelta(days=13)"),
    ("rules", "date.fromisoformat(ends) + timedelta(days=1)", "date.fromisoformat(ends)"),
    ("rules", "return AT_RISK\n", "return UNKNOWN\n"),
    ("rules", "if isinstance(error, PermissionError):", "if isinstance(error, OSError):"),
    ("submit_holds", 'today > str(e["ends"])', 'today >= str(e["ends"])'),
    ("qos", "group = [n for n in licensed.get(key, []) if n in names]", "group = licensed.get(key, [])"),
    ("qos", "if key == _cpu_key(cfg):", "if False:"),
    ("qos", 'shared["used"],\n                )', "mine,\n                )"),
    ("qos", 'if team["limit"]:', "if True:"),
    ("qos", 'if shared["limit"]:', 'if shared["limit"] is not None:'),
    ("qos", 'for kind, team in r["gpu"].items() if r["team"] in model["teams_mine"] else ():', 'for kind, team in r["gpu"].items():'),
    ("rules", 'if limit["team"]\n', 'if not limit["team"]\n'),
    ("qos", '[j for j in held if j.get("partition") in entry["partitions"]]', "held"),
]  # fmt: skip
