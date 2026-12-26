"""person_alerts: the alerts that name the person who can act, each told by DM.

    items = collect(prometheus, user=None)   the firing ones: [{rule, user, host, labels}]
    key(item), rule_of(key)                  its notice key (cluster_tools.notices) and rule
    dm_text(item)                            what the person is told

An alert about something one person runs (a container outside Slurm on a computing
node, a tunnel program, a process on a GPU in no job, new outbound connections past the
limit, a job holding GPUs on a node outside the site's counts, a process left behind on
a login node, a job Slurm judged never to run) is acted on by that
person, so they are told, not only the administrators who would have to pass it on.
Such an alert says so in
its rule file (roles/prometheus/files/rules): the label user_rule names the rule of
cluster_tools.rules it is, and its user label the person. This reads the alerts
Prometheus holds firing (the ALERTS series), so the DM and the alert are one judgement:
the rule's expression, its `for` and its thresholds are written once, in the rule file.
Whether the administrators are told too is the alert's class there (roles/alertmanager),
and their own alert of the same matter names the person's in its person_alert annotation
(ADMINS: what each is about, as the docs say it).

What is forbidden is ended at once where it runs (cluster_tools.forbidden), so an alert says what came of its thing: the label outcome (OUTCOMES) is
ended for one that was ended on its host, refused for one the firewall never let
through; a job outside the GPU counts is cancelled by cluster_tools.usage_report, which
sets cancelled. Without the label it still runs (the rule is on report, or it could not
be ended): `usage` shows it to the person, and no DM goes (told; a
DM only of what was done).

A rule with a figure says it ("빈도 초과" told no one how often): the
limit of new outbound connections is the one the hosts publish with their counts
(CONNECTION_LIMIT, CONNECTION_BURST, cluster_tools.egress_metrics, from
egress_policy_connection_rate and egress_policy_connection_burst),
and a container's the count its host publishes (CONTAINERS, cluster_tools.host_evidence),
read here by host; the bare words stay only where no host publishes it.

Each rule here forbids what its alert names, or limits an amount and has a level of its
own (TEXTS; none only tells). A forbidden thing's DM ends with the
rule (rules.BARRED, or rules.MUST_STOP while it still runs) and its level reads
as forbidden; a limit's states the fact.

TEXTS holds each rule's line and what it is about as `usage` shows it; tests/monitoring
holds every user_rule label to an entry here and every entry to an alert. It reads Prometheus
and changes nothing; cluster_tools.usage_report --alerts sends the DMs. Python 3.9 or
newer, standard library only.
"""

from . import rules, vocab
from .i18n import tr
from .disk_report import host_of
from .enforcement import REPORT_ONLY
from .io_report import quoted
from .render import size
from .site import host_key
from .slack import escape

ALERTS = "ALERTS"
LABEL = "user_rule"
# What was done about the thing an alert names, by its label OUTCOME, as its DM says it.
OUTCOME = "outcome"
ENDED, REFUSED, CANCELLED = "ended", "refused", "cancelled"
OUTCOMES = {ENDED: "자동 종료", REFUSED: "차단", CANCELLED: "자동 취소"}
RUNS = "실행 중"


def _state(m):
    """What came of the thing of alert M: what was done about it, or that it runs."""
    return tr(OUTCOMES.get(m.get(OUTCOME), RUNS))


# The containers of one person deepops did not start that run on a host past the grace
# period, as the host publishes them (cluster_tools.host_evidence).
CONTAINERS = 'host_evidence_docker_unmanaged_stale{state="running", user!=""}'


def container_figures(prom):
    """{(host, user): containers}: the figure a container's line states."""
    count = {}
    for r in prom.query(f"sum by (host, user) ({CONTAINERS})"):
        count[(host_of(r["metric"]), r["metric"].get("user", ""))] = float(r["value"][1])
    return count


def _container(m):
    """A container's line: how many, in the figure its host publishes (the bare words
    where it publishes none)."""
    n = m.get(CONTAINERS)
    ended = m.get(OUTCOME) == ENDED  # one container, stopped and removed
    if ended:
        return tr("Slurm 잡 밖 Docker 컨테이너 {name} 자동 삭제").format(name=f"`{_code(m, 'process')}`")
    if n:
        return tr("Slurm 잡 밖 Docker 컨테이너 {n:g}개 {state}").format(n=n, state=tr(RUNS))
    return tr("Slurm 잡 밖 Docker 컨테이너 {state}").format(state=tr(RUNS))


def _code(m, label):
    """Label LABEL of M between backticks (slack.escape, code): a process's name is
    whatever its program called itself."""
    return escape(m.get(label, ""), code=True)


def _tunnel(m):
    """A program, or tries the policy refused (EgressTunnelTried), which name none."""
    if m.get(OUTCOME) == REFUSED:
        return tr("터널 서비스 접속 {state}").format(state=_state(m))
    return tr("터널 프로그램 {name} {state}").format(name=f"`{_code(m, 'process')}`", state=_state(m))


def _gpu(m):
    return tr("Slurm 잡 밖 GPU 프로세스 {name} {state} ({device})").format(
        name=f"`{_code(m, 'process')}`", state=_state(m), device=f"`{_code(m, 'device')}`"
    )


# A person's processes in no job on a jobs-only host, as the host counts them
# (cluster_tools.host_evidence).
OUTSIDE = "sum by (host, user) (host_evidence_outside_job_processes)"


def outside_figures(prom):
    """{(host, user): processes}: the figure a running line states."""
    return {
        (host_of(r["metric"]), r["metric"].get("user", "")): float(r["value"][1]) for r in prom.query(OUTSIDE)
    }


def _outside(m):
    """One process ended, or how many run (ProcessOutsideJob counts them by person)."""
    if m.get(OUTCOME):
        return tr("Slurm 잡 밖 프로세스 {name} {state}").format(
            name=f"`{_code(m, 'process')}`", state=_state(m)
        )
    n = m.get(OUTSIDE)
    if n:
        return tr("Slurm 잡 밖 프로세스 {n:g}개 {state}").format(n=n, state=_state(m))
    return tr("Slurm 잡 밖 프로세스 {state}").format(state=_state(m))


def leftover_kind(kind):
    """What a login node's leftover rule judged KIND by (cluster_tools.login_leftovers
    KINDS), as the line says it."""
    words = {
        "former": tr("종료된 계정의 프로세스"),
        "stopped": tr("장시간 정지된 프로세스(Ctrl-Z)"),
        "ide": tr("접속이 끊긴 에디터 서버"),
        "multiplexer": tr("장시간 미접속 tmux/screen 세션"),
        "idle": tr("로그아웃 뒤 남은 유휴 프로세스"),
        "zombie": tr("부모 프로세스가 회수하지 않은 좀비 프로세스"),
    }
    return words.get(kind) or tr("로그인 노드 잔여 프로세스")


def load_kind(kind):
    """What a login node's load rule judged KIND by (cluster_tools.login_load KINDS), as
    the line says it."""
    words = {"polling": tr("Slurm 반복 조회 프로그램"), "tree-size": tr("공유 스토리지 용량 측정 프로그램")}
    return words.get(kind) or tr("로그인 노드 과부하 프로그램")


def _load(m):
    return _kind_line(load_kind(m.get("kind", "")), m)


def _load_level(prom):
    return tr("로그인 노드 부하 기준")


def _leftover(m):
    """One tree ended, or how many are left: the kind in words, the program, and on report
    that nothing is taken yet."""
    return _kind_line(leftover_kind(m.get("kind", "")), m)


def _kind_line(kind, m):
    """What a login rule says of one program of M: KIND in words, its name, its state."""
    name = f"`{_code(m, 'process')}`"
    if m.get(OUTCOME):
        return tr("{kind} {name} {state}").format(kind=kind, name=name, state=_state(m))
    if m.get("mode") == "report":
        return tr("{kind} {name}: {state}").format(kind=kind, name=name, state=tr(REPORT_ONLY))
    return tr("{kind} {name} {state}").format(kind=kind, name=name, state=_state(m))


def _leftover_level(prom):
    return tr("로그인 노드 정리 기준")


# The memory limit of each person's logins on each host (cluster_tools.host_evidence).
LOGIN_MAX = "host_evidence_user_memory_max_bytes"
# Everyone's logins together (user.slice): on a host without a limit of each person's.
PEOPLE_MAX = "host_evidence_people_memory_max_bytes"


def login_maxes(prom):
    """{(host, user): bytes} of each person's own login memory limit, and {(host, None):
    bytes} of everyone's together: the limit a kill at a login memory limit states."""
    own = {
        (host_of(r["metric"]), r["metric"].get("user", "")): float(r["value"][1])
        for r in prom.query(LOGIN_MAX)
    }
    return own | {(host_of(r["metric"]), None): float(r["value"][1]) for r in prom.query(PEOPLE_MAX)}


def _login(m):
    """A login process the kernel killed at a login memory limit (LoginProcessKilled): the
    person's own where they have one, else everyone's together."""
    top, everyone = m.get(LOGIN_MAX), m.get(PEOPLE_MAX)
    if top:
        limit = tr("메모리 한도 {size}").format(size=size(top))
    elif everyone:
        limit = tr("전체 사용자 메모리 한도 {size}").format(size=size(everyone))
    else:
        limit = tr("메모리 한도")
    return tr("{limit} 도달로 로그인 프로세스 {state}").format(limit=limit, state=_state(m))


def _login_level(prom):
    return tr("로그인 노드 메모리 한도")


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
    held = tr("GPU {n:g}장 할당").format(n=n) if n else tr("GPU 할당")
    job = tr("잡 {id}").format(id=f"`{_code(m, 'job_id')}`")
    return f"{job} {_state(m)}: {held}" if m.get(OUTCOME) else f"{job} {held}"


# A job Slurm judged never to run (slurm.job_unrunnable): waiting, or what came of it.
WAITING = "대기 중"


# Its label where it was submitted before what places jobs last changed (slurm.of_before).
LEFT = "left_by_change"


def _unrunnable(m):
    job = tr("잡 {id}").format(id=f"`{_code(m, 'job_id')}`")
    why = tr(", 제출 후 클러스터 설정이 바뀌어 실행 불가, 다시 제출 필요") if m.get(LEFT) else ""
    return f"{job} {_state(m) if m.get(OUTCOME) else tr(WAITING)}{why}"


def _unrunnable_level(prom):
    """Slurm's own judgement, the word sq shows for its reason (vocab.UNRUNNABLE_KO)."""
    return tr(vocab.UNRUNNABLE_KO)


# The counts a job may hold on a node, bit N for N GPUs: the cluster's, and a partition's
# or a QoS's own (roles/prometheus publishes them; 0 where a partition allows any).
COUNTS_MASK = "deepops_slurm_gpus_per_node_allowed_mask"


def _counts_level(prom):
    """The GPUs-per-node rule's level: the counts allowed where every limit names the
    same ones, the bare words where they differ by partition or QoS, or none is read."""
    found = prom.query(COUNTS_MASK) if prom is not None else []
    masks = {int(float(r["value"][1])) for r in found} - {0}
    mask = masks.pop() if len(masks) == 1 else 0
    counts = ", ".join(str(n) for n in range(1, mask.bit_length()) if mask >> n & 1)
    return tr("노드당 GPU {counts}장").format(counts=counts) if counts else tr("노드당 GPU 수 제한")


# The per-user limit of new outbound connections each host publishes: new connections of one user to
# one address, CONNECTION_BURST at once and then CONNECTION_LIMIT each `per`.
CONNECTION_LIMIT = "egress_policy_connection_user_limit"
CONNECTION_BURST = "egress_policy_connection_user_burst"
PER = {"second": "초당", "minute": "분당", "hour": "시간당", "day": "하루"}


def connection_limits(prom):
    """{host: (rate, per, burst)}: the new-connection limit of each host that publishes one."""
    burst = {host_of(r["metric"]): float(r["value"][1]) for r in prom.query(CONNECTION_BURST)}
    out = {}
    for r in prom.query(CONNECTION_LIMIT):
        host, per = host_of(r["metric"]), r["metric"].get("per", "")
        if host in burst and per in PER:
            out[host] = (float(r["value"][1]), per, burst[host])
    return out


def connection_words(limit):
    """The new-connection limit LIMIT (rate, per, burst) as its rate, or "" for none: the
    burst only lets more through, so no text says it."""
    if not limit:
        return ""
    rate, per, _ = limit
    return tr("같은 주소로 {per} {rate:g}번").format(per=tr(PER[per]), rate=rate)


def _connections(m):
    words = connection_words(m.get(CONNECTION_LIMIT))
    if words:
        return tr("외부 새 접속 거부 중 ({words} 초과)").format(words=words)
    return tr("외부 새 접속 빈도 초과, 새 접속 거부 중")


def _connections_level(prom):
    """The rule's level over the hosts' limits (connection_limits): the figures where every host
    has the same, the bare words where they differ or none publishes one."""
    same = set(connection_limits(prom).values()) if prom is not None else set()
    words = connection_words(next(iter(same))) if len(same) == 1 else ""
    return tr("새 접속: {words}까지").format(words=words) if words else tr("같은 주소로의 새 접속 빈도 제한")


# Each rule: what its DM and its `usage` row say of one alert (from the alert's labels),
# and for a limit its level, a function of the figures the hosts publish (PROM, or None);
# none for a thing the rule forbids. Facts only.
TEXTS = {
    "container-outside-slurm": (_container, None),
    "tunnel": (_tunnel, None),
    "gpu-outside-job": (_gpu, None),
    "process-outside-job": (_outside, None),
    "login-leftovers": (_leftover, _leftover_level),
    "login-load": (_load, _load_level),
    "outbound-connections": (_connections, _connections_level),
    "gpu-per-node": (_gpus_per_node, _counts_level),
    "unrunnable-job": (_unrunnable, _unrunnable_level),
    "login-limits": (_login, _login_level),
}
# The rules here whose `usage` row is their own enforcer's (cluster_tools.rules), told by
# this module only after what the kernel did.
AFTER = {"login-limits"}
# The administrators' own alert of what a person's alert is about (in the rule files, an
# alert naming the person's in its person_alert annotation whose condition is its own),
# as the docs say it (scripts/docs/site_facts.py): what it is about, and what reaches
# the person alone because its condition is the narrower one (none: it leaves out
# nothing the person is told of).
ADMINS = {
    "GpuBusyWithoutJob": ("Slurm 잡 없이 사용 중인 GPU", "GPU 메모리만 점유한 프로세스"),
    "EgressConnectionsRejected": ("외부 새 접속이 거부된 노드", None),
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
    out, limits, containers, held, outside, maxes = [], None, None, None, None, None
    for r in prom.query(pick):
        m = r["metric"]
        if m.get("alertstate", "firing") != "firing" or m.get(LABEL) not in TEXTS or not m.get("user"):
            continue
        if user and m["user"] != user:
            continue
        labels = dict(m)
        if m[LABEL] == "outbound-connections":  # the figures of the host that refuses, for its line
            limits = connection_limits(prom) if limits is None else limits
            labels[CONNECTION_LIMIT] = limits.get(host_of(m))
        elif m[LABEL] == "container-outside-slurm":  # how many, as the host counts them
            containers = container_figures(prom) if containers is None else containers
            labels[CONTAINERS] = containers.get((host_of(m), m["user"]))
        elif m[LABEL] == "process-outside-job" and not m.get(OUTCOME):  # how many run
            outside = outside_figures(prom) if outside is None else outside
            labels[OUTSIDE] = outside.get((host_of(m), m["user"]))
        elif m[LABEL] == "login-limits":  # the limit it reached
            maxes = login_maxes(prom) if maxes is None else maxes
            labels[LOGIN_MAX] = maxes.get((host_of(m), m["user"]))
            labels[PEOPLE_MAX] = maxes.get((host_of(m), None))
        elif m[LABEL] == "gpu-per-node":  # how many, as the alert counts them
            held = job_node_gpus(prom) if held is None else held
            labels[JOB_NODE_GPUS] = held.get((m.get("job_id", ""), m.get("node", "")))
        out.append({"rule": m[LABEL], "user": m["user"], "host": host_of(m), "labels": labels})
    out.sort(key=lambda i: (i["rule"], host_key(i["host"]), i["user"], fact(i)))
    return out


def fact(item):
    """What ITEM's alert says of the person, without the host."""
    return TEXTS[item["rule"]][0](item["labels"])


# The rules whose alert fires while its host refuses the thing: the firing is what was
# done (new outbound connections refused past the per-user limit).
REFUSES = {"outbound-connections"}
# The rules whose person is never sent a DM, what was done included: a job Slurm judged
# never to run took nothing from anyone, and its cancel is in sacct and the person's
# `usage` row. But one that could run until the cluster changed (LEFT): its person did
# nothing wrong and waits for it.
QUIET = {"unrunnable-job"}


def told(item):
    """Whether the person of ITEM is sent a DM: only of what was done:
    its outcome (OUTCOMES), or a refusal while it fires (REFUSES), and never under a QUIET
    rule. One that still runs, on report or because its end failed, is the
    administrators' (their alert, the record of notices) and the person's `usage` row."""
    if item["rule"] in QUIET and not item["labels"].get(LEFT):
        return False
    return bool(item["labels"].get(OUTCOME)) or item["rule"] in REFUSES


def forbids(rule_id):
    """Whether RULE_ID forbids what its alert names; else it limits an amount."""
    return TEXTS[rule_id][1] is None


def follows(item):
    """What follows for the person of ITEM, as their row's next step: what was done about a
    thing its rule forbids is its fact; one that still runs has to stop. A limit's fact
    says what it did."""
    return tr(rules.MUST_STOP) if forbids(item["rule"]) and not item["labels"].get(OUTCOME) else ""


def limit(rule_id, prom=None):
    """RULE_ID's level, as its `usage` row shows it beside the rule's name: forbidden, or a
    limit's level with the figures PROM holds."""
    if forbids(rule_id):
        return tr(rules.BARRED)
    return TEXTS[rule_id][1](prom)


def key(item):
    """ITEM's notice key: its rule first (rule_of), then the host, the person and what
    it is about and what came of it, so each tunnel program and each process on a GPU is
    told once (cluster_tools.notices)."""
    m = item["labels"]
    about = " ".join(str(m[k]) for k in ("process", "device", "job_id", "kind", OUTCOME) if m.get(k))
    return " ".join(x for x in (item["rule"], item["host"], item["user"], about) if x)


def rule_of(key_):
    """The rule (and notice kind, cluster_tools.notices.KINDS) of a key()."""
    return key_.split(" ", 1)[0]


def dm_text(item):
    """The DM of ITEM: the host and the fact, then, where its rule forbids what the alert
    names, that it does (rules.BARRED), with what the person has to do while it runs;
    for a job that was cancelled, the limit it was over (item["limit"])."""
    text = f"`{escape(item['host'], code=True)}` {fact(item)}"
    if forbids(item["rule"]):
        return f"{text}\n{rules.RULE} {follows(item) or rules.BARRED}"
    return f"{text}\n{rules.RULE} {item['limit']}" if item.get("limit") else text
