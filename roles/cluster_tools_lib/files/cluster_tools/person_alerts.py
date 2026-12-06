"""person_alerts: the alerts that name the person who can act, each told by DM.

    items = collect(prometheus, user=None)   the firing ones: [{rule, user, host, labels}]
    key(item), rule_of(key)                  its notice key (cluster_tools.notices) and rule
    dm_text(item)                            what the person is told

An alert about something one person runs (a container outside Slurm on a computing
node, a container on a login node, a tunnel program, a port open to the outside, a
process on a GPU in no job, outbound SSH connections past the limit, a job holding GPUs on
a node outside the site's counts) is acted on by that person, so they are told, not only the
administrators who would have to pass it on (owner 2026-12-04). Such an alert says so in
its rule file (roles/prometheus/files/rules): the label user_rule names the rule of
cluster_tools.rules it is, and its user label the person. This reads the alerts
Prometheus holds firing (the ALERTS series), so the DM and the alert are one judgement:
the rule's expression, its `for` and its thresholds are written once, in the rule file.
Whether the administrators are told too is the alert's class there (roles/alertmanager),
and their own alert of the same matter names the person's in its person_alert annotation
(ADMINS: what each is about, as the docs say it).

A rule with a figure says it (owner 2026-12-04: "빈도 초과" told no one how often): the
outbound SSH limit is the one the hosts publish with their counts (SSH_LIMIT, SSH_BURST,
cluster_tools.egress_metrics, from egress_policy_ssh_rate and egress_policy_ssh_burst),
and a container's the count and the age its host publishes (CONTAINERS, CONTAINER_DAYS,
cluster_tools.container_gc), read here by host; the bare words stay only where no host
publishes it.

Whether what the alert names is forbidden or only told is the rule's, said once
(cluster_tools.rules Rule.forbids, owner 2026-12-05): a forbidden one's DM ends with
rules.FORBIDDEN and its level reads as forbidden; one only told states the fact and no
more.

TEXTS holds each rule's line and what it is about as `usage` shows it; tests/monitoring
holds every user_rule label to an entry here and every entry to an alert. It reads Prometheus
and changes nothing; cluster_tools.usage_report --alerts sends the DMs. Python 3.9 or
newer, standard library only.
"""

from . import rules
from .disk_report import host_of
from .io_report import quoted
from .slack import escape

ALERTS = "ALERTS"
LABEL = "user_rule"


# The containers of one person deepops did not start that run on a host past the grace
# period, and that period in days, as the host publishes them (cluster_tools.container_gc).
CONTAINERS = 'container_storage_gc_docker_unmanaged_stale{state="running", user!=""}'
CONTAINER_DAYS = "container_storage_gc_unused_days"


def container_figures(prom):
    """({(host, user): containers}, {host: days}): the figures a container's line states."""
    count, days = {}, {}
    for r in prom.query(f"sum by (host, user) ({CONTAINERS})"):
        count[(host_of(r["metric"]), r["metric"].get("user", ""))] = float(r["value"][1])
    for r in prom.query(CONTAINER_DAYS):
        days[host_of(r["metric"])] = float(r["value"][1])
    return count, days


def _containers(m, where):
    """A container's line: WHERE it runs outside of, how many and how old, in the
    figures its host publishes (the bare words where it publishes none)."""
    n, days = m.get(CONTAINERS), m.get(CONTAINER_DAYS)
    return (
        f"{where}Docker 컨테이너"
        + (f" {n:g}개" if n else "")
        + " 실행 중"
        + (f" (생성 {days:g}일 넘음)" if days else "")
    )


def _container(m):
    return _containers(m, "Slurm 잡 밖 ")


def _container_login(m):
    return _containers(m, "")


def _text(m, label):
    """Label LABEL of M as text in a message (slack.escape): a host or a person named it."""
    return escape(m.get(label, ""))


def _code(m, label):
    """Label LABEL of M between backticks (slack.escape, code): a process's name is
    whatever its program called itself."""
    return escape(m.get(label, ""), code=True)


def _tunnel(m):
    return f"터널 프로그램 `{_code(m, 'process')}` 실행 중"


def _port(m):
    return (f"외부 공개 포트 {_text(m, 'port')}/{_text(m, 'proto')} (`{_code(m, 'process')}`, "
            f"주소 {_text(m, 'address')})")  # fmt: skip


def _gpu(m):
    return f"Slurm 잡 밖 GPU 프로세스 `{_code(m, 'process')}` 실행 중 (`{_code(m, 'device')}`)"


# The GPUs each job holds on each node, as the alert counts them (rules/slurm.yml
# GpuJobPerNodeCount, from cluster_tools.metrics' series per allocated GPU).
JOB_NODE_GPUS = 'count by (job_id, node) (slurm_gpu_allocated{user!="root"})'


def job_node_gpus(prom):
    """{(job_id, node): GPUs}: the figure a GPUs-per-node line states."""
    return {
        (r["metric"].get("job_id", ""), r["metric"].get("node", "")): float(r["value"][1])
        for r in prom.query(JOB_NODE_GPUS)
    }


def _gpus_per_node(m):
    n = m.get(JOB_NODE_GPUS)
    return f"잡 `{_code(m, 'job_id')}` GPU {n:g}장 할당" if n else f"잡 `{_code(m, 'job_id')}` GPU 할당"


# The per-user outbound SSH limit each host publishes: new connections of one user to
# one address, SSH_BURST at once and then SSH_LIMIT each `per`.
SSH_LIMIT = "egress_policy_ssh_user_limit"
SSH_BURST = "egress_policy_ssh_user_burst"
PER = {"second": "초당", "minute": "분당", "hour": "시간당", "day": "하루"}


def ssh_limits(prom):
    """{host: (rate, per, burst)}: the outbound SSH limit of each host that publishes one."""
    burst = {host_of(r["metric"]): float(r["value"][1]) for r in prom.query(SSH_BURST)}
    out = {}
    for r in prom.query(SSH_LIMIT):
        host, per = host_of(r["metric"]), r["metric"].get("per", "")
        if host in burst and per in PER:
            out[host] = (float(r["value"][1]), per, burst[host])
    return out


def ssh_words(limit):
    """The outbound SSH limit LIMIT (rate, per, burst) in figures, or "" for none."""
    if not limit:
        return ""
    rate, per, burst = limit
    return f"같은 주소로 연속 {burst:g}번, 그 뒤 {PER[per]} {rate:g}번"


def _ssh(m):
    words = ssh_words(m.get(SSH_LIMIT))
    return f"외부 SSH 새 접속 거부 중 ({words} 초과)" if words else "외부 SSH 접속 빈도 초과, 새 접속 거부 중"


def _ssh_level(limits):
    """The rule's level over LIMITS (ssh_limits): the figures where every host has the
    same, the bare words where they differ or none publishes one."""
    same = set(limits.values())
    words = ssh_words(next(iter(same))) if len(same) == 1 else ""
    return f"새 접속: {words}까지" if words else "같은 주소로의 새 접속 빈도 제한"


# Each rule: what its DM and its `usage` row say of one alert (from the alert's labels),
# and what the rule is about as the row's level names it: none for the rule's own title
# (cluster_tools.rules, its one name), a noun of its own, either of which limit() ends
# with the rule's stance; or a function of the figures the hosts publish, a level of
# its own. Facts only (owner 2026-11-29).
TEXTS = {
    "container-outside-slurm": (_container, None),
    "container-login-node": (_container_login, None),
    "tunnel": (_tunnel, None),
    "exposed-port": (_port, None),
    "gpu-outside-job": (_gpu, None),
    "outbound-ssh": (_ssh, _ssh_level),
    "gpu-per-node": (_gpus_per_node, None),
}
CONTAINER_RULES = ("container-outside-slurm", "container-login-node")
# The administrators' own alert of what a person's alert is about (in the rule files, an
# alert naming the person's in its person_alert annotation whose condition is its own),
# as the docs say it (scripts/docs/site_facts.py): what it is about, and what reaches
# the person alone because its condition is the narrower one (none: it leaves out
# nothing the person is told of).
ADMINS = {
    "GpuBusyWithoutJob": ("Slurm 잡 없이 사용 중인 GPU", "GPU 메모리만 잡고 있는 프로세스"),
    "EgressSshRejected": ("외부 SSH 새 접속을 거부한 노드", None),
}


def admins_words(alert):
    """{about, person_only} of the administrators' own alert ALERT (ADMINS)."""
    about, person_only = ADMINS[alert]
    return {"about": about, "person_only": person_only}


def collect(prom, user=None):
    """The firing alerts that name a person and a rule (only USER's when given):
    [{rule, user, host, labels}], by rule, host and person. An alert whose rule has no
    entry in TEXTS is left out (a rule file newer than this module)."""
    pick = f'{ALERTS}{{alertstate="firing", {LABEL}!=""' + (f", user={quoted(user)}" if user else "") + "}"
    out, limits, containers, held = [], None, None, None
    for r in prom.query(pick):
        m = r["metric"]
        if m.get("alertstate", "firing") != "firing" or m.get(LABEL) not in TEXTS or not m.get("user"):
            continue
        if user and m["user"] != user:
            continue
        labels = dict(m)
        if m[LABEL] == "outbound-ssh":  # the figures of the host that refuses, for its line
            limits = ssh_limits(prom) if limits is None else limits
            labels[SSH_LIMIT] = limits.get(host_of(m))
        elif m[LABEL] in CONTAINER_RULES:  # how many and how old, as the host counts them
            containers = container_figures(prom) if containers is None else containers
            labels[CONTAINERS] = containers[0].get((host_of(m), m["user"]))
            labels[CONTAINER_DAYS] = containers[1].get(host_of(m))
        elif m[LABEL] == "gpu-per-node":  # how many, as the alert counts them
            held = job_node_gpus(prom) if held is None else held
            labels[JOB_NODE_GPUS] = held.get((m.get("job_id", ""), m.get("node", "")))
        out.append({"rule": m[LABEL], "user": m["user"], "host": host_of(m), "labels": labels})
    out.sort(key=lambda i: (i["rule"], i["host"], i["user"], fact(i)))
    return out


def fact(item):
    """What ITEM's alert says of the person, without the host."""
    return TEXTS[item["rule"]][0](item["labels"])


def limit(rule_id, prom=None):
    """RULE_ID's level, as its `usage` row shows it: what it is about and the rule's
    stance (rules.stance: forbidden, or only told); one with figures reads them from
    PROM and is a level of its own."""
    level = TEXTS[rule_id][1]
    if not callable(level):
        return f"{level or rules.BY_ID[rule_id].title} {rules.stance(rule_id)}"
    return level(ssh_limits(prom) if prom is not None else {})


def key(item):
    """ITEM's notice key: its rule first (rule_of), then the host, the person and what
    it is about, so each tunnel program, each port and each process on a GPU is told
    once and again by its tier."""
    m = item["labels"]
    about = " ".join(
        str(m[k]) for k in ("process", "address", "port", "proto", "device", "job_id") if m.get(k)
    )
    return " ".join(x for x in (item["rule"], item["host"], item["user"], about) if x)


def rule_of(key_):
    """The rule (and notice kind, cluster_tools.notices.KINDS) of a key()."""
    return key_.split(" ", 1)[0]


def dm_text(item):
    """The DM of ITEM: the host and the fact, then, where the rule forbids what the
    alert names, that it does (rules.FORBIDDEN)."""
    text = f"`{escape(item['host'], code=True)}` {fact(item)}"
    return f"{text}\n{rules.FORBIDDEN}" if rules.BY_ID[item["rule"]].forbids else text
