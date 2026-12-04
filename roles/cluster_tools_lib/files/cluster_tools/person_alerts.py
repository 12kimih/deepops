"""person_alerts: the alerts that name the person who can act, each told by DM.

    items = collect(prometheus, user=None)   the firing ones: [{rule, user, host, labels}]
    key(item), rule_of(key)                  its notice key (cluster_tools.notices) and rule
    dm_text(item)                            what the person is told

An alert about something one person runs (a container outside Slurm, a tunnel program, a
port open to the outside, a process on a GPU in no job, outbound SSH connections past
the limit) is acted on by that person, so they are told, not only the
administrators who would have to pass it on (owner 2026-12-04). Such an alert says so in
its rule file (roles/prometheus/files/rules): the label user_rule names the rule of
cluster_tools.rules it is, and its user label the person. This reads the alerts
Prometheus holds firing (the ALERTS series), so the DM and the alert are one judgement:
the rule's expression, its `for` and its thresholds are written once, in the rule file.
Whether the administrators are told too is the alert's class there (roles/alertmanager).

TEXTS holds each rule's line and its level as `usage` shows it; tests/monitoring holds
every user_rule label to an entry here and every entry to an alert. It reads Prometheus
and changes nothing; cluster_tools.usage_report --alerts sends the DMs. Python 3.9 or
newer, standard library only.
"""

from .disk_report import host_of
from .io_report import quoted

ALERTS = "ALERTS"
LABEL = "user_rule"


def _container(m):
    return "Slurm 밖 Docker 컨테이너 실행 중"


def _tunnel(m):
    return f"터널 프로그램 `{m.get('process', '')}` 실행 중"


def _port(m):
    return f"외부 공개 포트 {m.get('port', '')}/{m.get('proto', '')} (`{m.get('process', '')}`, 주소 {m.get('address', '')})"


def _gpu(m):
    return f"Slurm 잡 밖 GPU 프로세스 `{m.get('process', '')}` 실행 중 (`{m.get('device', '')}`)"


def _ssh(m):
    return "외부 SSH 접속 빈도 초과, 새 접속 거부 중"


# Each rule: what its DM and its `usage` row say of one alert (from the alert's labels),
# and the rule's level as the row shows it. Facts only (owner 2026-11-29).
TEXTS = {
    "container-outside-slurm": (_container, "Slurm 잡 안에서만 컨테이너 실행"),
    "tunnel": (_tunnel, "터널 프로그램 실행 불가"),
    "exposed-port": (_port, "외부 공개 불가 (127.0.0.1 바인딩)"),
    "gpu-outside-job": (_gpu, "Slurm 잡 안에서만 GPU 사용"),
    "outbound-ssh": (_ssh, "같은 주소로의 새 접속 빈도 제한"),
}


def collect(prom, user=None):
    """The firing alerts that name a person and a rule (only USER's when given):
    [{rule, user, host, labels}], by rule, host and person. An alert whose rule has no
    entry in TEXTS is left out (a rule file newer than this module)."""
    pick = f'{ALERTS}{{alertstate="firing", {LABEL}!=""' + (f", user={quoted(user)}" if user else "") + "}"
    out = []
    for r in prom.query(pick):
        m = r["metric"]
        if m.get("alertstate", "firing") != "firing" or m.get(LABEL) not in TEXTS or not m.get("user"):
            continue
        if user and m["user"] != user:
            continue
        out.append({"rule": m[LABEL], "user": m["user"], "host": host_of(m), "labels": dict(m)})
    out.sort(key=lambda i: (i["rule"], i["host"], i["user"], fact(i)))
    return out


def fact(item):
    """What ITEM's alert says of the person, without the host."""
    return TEXTS[item["rule"]][0](item["labels"])


def limit(rule_id):
    """RULE_ID's level, as its `usage` row shows it."""
    return TEXTS[rule_id][1]


def key(item):
    """ITEM's notice key: its rule first (rule_of), then the host, the person and what
    it is about, so each tunnel program, each port and each process on a GPU is told
    once and again by its tier."""
    m = item["labels"]
    about = " ".join(str(m[k]) for k in ("process", "address", "port", "proto", "device") if m.get(k))
    return " ".join(x for x in (item["rule"], item["host"], item["user"], about) if x)


def rule_of(key_):
    """The rule (and notice kind, cluster_tools.notices.KINDS) of a key()."""
    return key_.split(" ", 1)[0]


def dm_text(item):
    """The DM of ITEM: the host and the fact."""
    return f"`{item['host']}` {fact(item)}"
