"""status_mail: the day's mail of a cluster well and ill, and of a Prometheus that says little."""

import json

from cases.ladder import driven
from judge import Case
from mail_stub import MailServer
from ranges import url

SMTP = {
    "host": "smtp.example.org",
    "port": 587,
    "security": "starttls",
    "user": "u@example.org",
    "password": "pw",
}
CONFIG = {
    "prometheus": "http://127.0.0.1:9",
    "dir": "{dir}",
    "sender": "",
    "recipients": ["a@example.org", "b@example.org"],
    "smtp": SMTP,
    "slurm_nodes": ["n1", "n2"],
    "mounts": ["/", "/var"],
}
PICK = '{mountpoint=~"[/]|[/]var",fstype!~"tmpfs|rootfs|overlay"}'
T = 1 << 40


def on(*pairs, **by):
    """[(labels, value)] of one label's values."""
    [(label, values)] = by.items()
    return [({label: k}, v) for k, v in values.items()] + list(pairs)


def alert(
    name, severity, summary=None, state="firing", title=None, since="2026-12-25T21:59:59.123456789Z", **labels
):
    said = (
        {}
        if summary is None and title is None
        else {
            "annotations": {
                **({} if summary is None else {"summary": summary}),
                **({} if title is None else {"title": title}),
            }
        }
    )
    return {
        "state": state,
        "activeAt": since,
        "labels": {"alertname": name, **({"severity": severity} if severity else {}), **labels},
        **said,
    }


WELL = {
    "mount:shared_size_bytes:max": [({"device": "nas:/home", "mountpoint": "/home"}, 100 * T), ({"device": "nas:/home", "mountpoint": "/srv/home"}, 100 * T), ({"device": "nas:/data", "mountpoint": "/data"}, 900.5 * T), ({"device": "x", "mountpoint": "/x"}, 0), ({"device": "y", "mountpoint": "/y"}, 5), ({"device": "z", "mountpoint": "/zz"}, 7 * T)],
    "mount:shared_avail_bytes:min": [({"device": "nas:/home", "mountpoint": "/srv/home"}, 33 * T), ({"device": "z", "mountpoint": "/zz"}, T), ({"device": "nas:/home", "mountpoint": "/home"}, 33 * T), ({"device": "nas:/data", "mountpoint": "/data"}, 1023), ({"device": "x", "mountpoint": "/x"}, 0)],
    "1 - mount:shared_files_free:min / mount:shared_files:max": [({"device": "nas:/home", "mountpoint": "/home"}, 0.12345)],
    "node_filesystem_size_bytes" + PICK: [({"host": "login", "mountpoint": "/var"}, 5e11), ({"host": "login", "mountpoint": "/"}, 1e11), ({"host": "ctl", "mountpoint": "/"}, 1e11), ({"host": "gone", "mountpoint": "/"}, 1)],
    "node_filesystem_avail_bytes" + PICK: [({"host": "login", "mountpoint": "/var"}, 1e11), ({"host": "login", "mountpoint": "/"}, 9.9e10), ({"host": "ctl", "mountpoint": "/"}, 0)],
    f"1 - node_filesystem_files_free{PICK} / node_filesystem_files{PICK}": [({"host": "ctl", "mountpoint": "/"}, 1)],
    "count by (state) (max by (node, state) (slurm_node_state) == 1)": on(state={"mixed": 3, "idle": 12, "allocated": 1}), "max by (job) (slurm_jobs_running)": [({"job": "slurm"}, 26)], "max by (job) (slurm_jobs_pending)": [],
    'max by (host) (up{module="node-exporter"})': on(host={"n1": 1, "login": 1, "ctl": 0, "bare": 1}), "node_load1": on(host={"login": 3.25, "ctl": 1}), 'count by (host) (node_cpu_seconds_total{mode="idle"})': on(host={"login": 32}),
    "1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes": on(host={"login": 0.4555}), "node_boot_time_seconds": on(host={"login": 1797240000, "ctl": 1798240000}),
    "host:gpus_expected:max": on(host={"g1": 8, "g2": 8}), "count by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)": on(host={"g1": 7, "g3": 4}), "min by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)": on(host={"g1": 31}), "max by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)": on(host={"g1": 74, "g3": 50}),
    "max by (node) (slurm_node_gpus_alloc)": on(node={"g1": 6}), "count by (host) (node_infiniband_state_id == 4)": on(host={"g1": 8}), "max by (host) (host:wall_power_watts)": on(host={"g1": 6543.21}),
}  # fmt: skip
MANY = [alert("DiskFull", "warning", f"disk {i} is full") for i in range(7)] + [
    alert("NodeDown", "critical", "n2 <is> down\nfor a while"),
    alert("NodeDown", "critical", "n2 <is> down\nfor a while"),
    alert("Quiet", "warning"),
    *(alert("Five", "critical", f"five {i}") for i in range(5)),
    alert("Empty", "critical", ""),
    alert("NodeDown", "critical", "n3 has not answered for 1d 2h 3m 4s", title="A node does not answer"),
    alert("OtherDown", "critical", "n4 for 12m 5s", title="A node does not answer"),
    alert(
        "NodeDown",
        "critical",
        "n4 for 12m 5s",
        title="A node does not answer",
        since="2026-12-24T09:00:00+09:00",
    ),
    alert("Blank", "warning", "x", title=""),
    alert("Own", "info", "x"),
    alert("None", ""),
    alert("Watchdog", "none"),
    alert("Leftovers", "warning", "kim leaves 3 processes", **{"class": "user"}),
    alert("Blocked", "critical", "lee is blocked", **{"class": "user"}),
    alert("Node", "warning", "n3 is slow", **{"class": "node"}),
    alert("Later", "critical", "y", state="pending"),
    alert("A", "warning", "z"),
]
# The site's order, not the names'; the same words of two hosts told once, one of no host last.
OF_HOSTS = [
    *(alert("Slow", "warning", f"{h} is slow", host="ctl", node=h) for h in ("g10", "a1", "ctl", "n10")),
    *(alert("Hot", "critical", said, host=h) for h, said in (("g10", "a"), ("ctl", "b"), ("n10", "b"))),
    alert("Hot", "critical", "A of no host"),
]


KINDS = (
    (
        r"(?<=status-mail: )(?:Refused|SMTP\w+|ConnectionRefusedError): ",
        "",
        "the class the Python has for a mail server's no",
    ),
)
# The cases whose mail goes out.
ORDERED = json.dumps({"service_uids": [], "hosts": ["n10", "ctl", "g10"]})
SENT = (
    "a cluster that is well",
    "many alerts",
    "alerts nobody need act on",
    "a person's own state alone",
    "the heartbeat alone",
    "nothing but alerts",
    "one part refused",
    "Prometheus is away",
    "Prometheus fails",
    "no mounts of its own",
    "a sender",
)


def cases():
    out = []

    def add(name, answer=None, changes=None, *options, files=None, server=None, env=None, **more):
        config = {
            **CONFIG,
            **(
                {}
                if answer is None
                else {"prometheus": url("mail-" + name.replace(" ", "-").replace("'", ""), **answer)}
            ),
            **(changes or {}),
        }
        if name in SENT or name.startswith("a cluster called"):
            server = MailServer("starttls" if name == "many alerts" else "none")
            config["sender"] = config["sender"] or "Cluster <a@example.org>"
        if server:
            config["smtp"] = server.smtp()
        env = {**(env or {}), **(server.env if server else {})}
        files = {"c.json": json.dumps(config, ensure_ascii=False), **(files or {})}
        out.append(
            Case(
                name,
                "status_mail",
                ("{dir}/c.json", *options),
                files=files,
                fakes="",
                server=server,
                env=env,
                **more,
            )
        )

    def alerts(*these):
        return {"paths": {"api/v1/alerts": {"status": "success", "data": {"alerts": list(these)}}}}

    add("a cluster that is well", {"instant": WELL, **alerts()})
    add("many alerts", {"instant": WELL, **alerts(*MANY)})
    add(
        "alerts nobody need act on",
        {"instant": WELL, **alerts(alert("Own", "info", "x"), alert("Other", "none", "x"))},
    )
    # Hosts go by the site's order, the others by their numbers.
    names = ("n2", "n10", "n1", "ctl", "bare", "x3")
    of_many = {
        "node_filesystem_size_bytes" + PICK: [({"host": h, "mountpoint": m}, 2e11) for h in names for m in ("/var", "/")],
        "node_filesystem_avail_bytes" + PICK: [({"host": h, "mountpoint": m}, 1e11) for h in names for m in ("/var", "/")],
        'max by (host) (up{module="node-exporter"})': on(host=dict.fromkeys(names, 1)),
        "host:gpus_expected:max": on(host=dict.fromkeys(("g2", "g10", "g1"), 8)),
        "count by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)": on(host={"g3": 4, "g20": 4}),
    }  # fmt: skip
    for name, facts in {"by their numbers": {}, "by the site's order": {"files": {"site.json": ORDERED}, "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"}}}.items():  # fmt: skip
        add(
            f"many hosts {name}",
            {"instant": {**WELL, **of_many}, **alerts(*OF_HOSTS)},
            None,
            "--dry-run",
            **facts,
        )
    said = ("3h 12m 5s", "2d 3h 4m 5s and 1h 2m 3s", "59m 1s 200ms", "5s 3ms", "1h 2m", "x3h 12m 5s", "3h 12m 5sx", "3h  12m 5s", "12m 5s 6m", "3d 5m 4s", "٣h ١m ٢s", "")  # fmt: skip
    lasting = [alert(f"Long{i:02d}", "warning", f"since {text}, still") for i, text in enumerate(said)]
    add("how long something lasts", {"instant": WELL, **alerts(*lasting)}, None, "--dry-run")
    of_a_person = alert("Leftovers", "warning", "kim leaves 3 processes", **{"class": "user"})
    add("a person's own state alone", {"instant": WELL, **alerts(of_a_person)})
    add("the heartbeat alone", {"instant": WELL, **alerts(alert("Watchdog", "none"))})
    add("a look", {"instant": WELL, **alerts(*MANY)}, None, "--dry-run")
    add("nothing but alerts", {"instant": {}, **alerts(alert("NodeDown", "critical", "down"))})
    add(
        "one part refused",
        {
            "instant": {
                **WELL,
                "node_load1": "query timed out",
                "max by (node) (slurm_node_gpus_alloc)": "no such <metric>",
            },
            **alerts(alert("DiskFull", "warning", "full")),
        },
    )
    add("Prometheus is away")
    add("Prometheus fails", {"status": 503, "body": "Service Unavailable"})
    add("no mounts of its own", {"instant": WELL, **alerts()}, {"mounts": []})
    add("a sender", {"instant": WELL, **alerts()}, {"sender": "Cluster <c@example.org>"})
    for title in ("Example cluster", "no scheme"):
        add(
            f"a cluster called {title}",
            {"instant": WELL, **alerts()},
            files={"site.json": json.dumps({"title": title})},
            env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
        )
    add("a directory that is not there", {"instant": WELL, **alerts()}, {"dir": "{dir}/none"})
    for name, changes in {
        "nobody": {"recipients": []},
        "a number for a name": {"slurm_nodes": [1]},
        "an empty mount": {"mounts": [""]},
        "recipients in a text": {"recipients": "a"},
        "no such key": {"color": 1},
        "an empty recipient": {"recipients": ["a@b", ""]},
    }.items():
        add(f"config: {name}", None, changes)
    well = {"instant": WELL, **alerts()}
    smtp = {
        "no host": {"host": ""},
        "no way to be private": {"security": "tls"},
        "no password": {"password": ""},
        "a login in the clear": {"security": "none"},
        "nobody it is from": {"user": "", "password": ""},
    }
    for name, changes in smtp.items():
        add(f"config: {name}", None, {"smtp": {**SMTP, **changes}})
    for name, says in {
        "a recipient refused": {"rcpt": [b"250 ok", b"550 no such user"]},
        "all recipients refused": {"rcpt": [b"550 no such user"]},
        "the sender refused": {"mail": [b"550 not yours"]},
        "the mail refused": {".": [b"552 too big"]},
    }.items():
        add(name, well, {"sender": "a@example.org"}, server=MailServer("none", says=says), masks=KINDS)
    add("no mail server", well, {"smtp": {**SMTP, "host": "127.0.0.1", "port": 9}}, masks=KINDS)
    for name, args in {
        "no config": ("{dir}/none",),
        "nothing asked": (),
        "help": ("-h",),
        "an unknown option": ("x", "--send"),
    }.items():
        out.append(Case(name, "status_mail", args, fakes=""))
    out.append(
        driven(
            "sizes",
            "sizes",
            0,
            1,
            1023.94,
            1023.96,
            1024,
            -2048,
            1.5 * (1 << 20),
            1 << 30,
            999 * T,
            1024 * T,
            5e18,
            -0.04,
            module="status_mail",
        )
    )
    return out


S = "status_mail"
BREAKS = [
    (S, "sorted(total, key=lambda k: (order.host(k[0]), k[1]))", "sorted(total)"),
    (S, "sorted(set(up) - set(nodes), key=order.host)", "sorted(set(up) - set(nodes))"),
    (S, "sorted(set(expected) | set(seen), key=order.host)", "sorted(set(expected) | set(seen))"),
    (S, "if a.get(\"state\") != \"firing\" or severity == \"none\":", "if severity == \"none\":"),
    (S, " or a[\"labels\"].get(\"class\") == \"user\":", ":"),
    (S, "dates.rounded(notes.get('summary') or name)", "(notes.get('summary') or name)"),
    (S, "notes.get(\"title\") or name)]", "name)]"),
    (S, "({dates.minute(unix(a['activeAt']))}부터)", ""),
    ("dates", "(?: \\d+[ms])+", "(?: \\d+[ms])"),
    (S, "list(dict.fromkeys(text for _, text in sorted(said)))", "[text for _, text in sorted(said)]"),
    (S, "(order.host(place(a[\"labels\"])), said)", "(\"\", said)"),
    (S, "severity != \"critical\", notes", "severity == \"critical\", notes"),
    (S, "if len(said) > EXAMPLES else []", "if len(said) >= EXAMPLES else []"),
    (S, "if same in seen or k not in free or total[k] <= 0:", "if k not in free or total[k] <= 0:"),
    (S, "key=lambda k: (len(k[1]), k[1])", "key=lambda k: k[1]"),
    (S, "sorted(set(up) - set(nodes), key=order.host)", "sorted(set(up), key=order.host)"),
    (S, "if h in load and h in cpus else NONE", "if h in load else NONE"),
    (S, "sorted(set(expected) | set(seen), key=order.host)", "sorted(set(expected), key=order.host)"),
    (S, "    if model[\"broken\"]:\n        model[\"level\"] = \"critical\"\n", ""),
    (S, "mode=0o600", "mode=0o644"),
    (S, "e(detail).replace(\"\\n\", \"<br>\")", "e(detail)"),
    (S, "if abs(value) < 1024:", "if abs(value) <= 1024:"),
    (S, "if not cfg[\"recipients\"]:", "if False:"),
    (S, "if not mail.sender(cfg):", "if False:"),
    (S, "if refused:", "if False:"),
    (S, "if dry_run:", "if False:"),
]  # fmt: skip
