"""Slurm's own words for node states and pending reasons, in one place.

Every tool classifies through these functions, so a state or a reason reads the same
in sq, qos and the usage report. Python 3.9 or newer, standard library only.
"""

import re
from fnmatch import fnmatchcase

from . import site


def names(value):
    """The names a site writes as a list, or as one text with commas (a policy's partitions)."""
    if isinstance(value, str):
        return [name.strip() for name in value.split(",") if name.strip()]
    return list(value or [])


def _flags(state):
    """A node or partition state as an upper-case flag list. Slurm's JSON gives a list
    (["MIXED", "DRAIN"]), its text output a joined string (MIXED+DRAIN)."""
    if isinstance(state, str):
        state = state.split("+")
    return [f.upper() for f in state or [] if f] or ["UNKNOWN"]


# --- GPU use outside Slurm ----------------------------------------------------------
# A GPU a process uses in no Slurm job, where it is counted beside the GPUs jobs hold:
# the QoS the jobs' GPUs are shown by (sq's STATE, the status messages' QoS column and
# facts, Prometheus' qos label: rules/slurm.yml user_device:outside_gpu_util_ratio:max).
# One word in the QoS names' own form (high, medium, low), never translated: used by hand,
# not managed by Slurm.
OUTSIDE_SLURM = "unmanaged"
# What a list of the past calls a QoS or a partition the site no longer has: its figures stay,
# a name nobody can use does not (cluster_tools.order site_qos, site_pools).
PAST = "earlier"

# --- The order GPU types and QoS are shown in ---------------------------------------
# One order in every table, whoever's row it is: what reads down a column stays put, and
# everything ascends (cluster_tools.order). A site chooses how its pools and GPU types stand
# (slurm_pool_order, cluster_tools.pools): by the nodes, or as here. NVIDIA's generations,
# the oldest first, in each the consumer cards, then those for workstations and datacenters,
# by release. A type is a site's own name for a card (Slurm's gres type: rtx_8000, 2080_ti),
# so a model is looked for within it. One this table does not know comes after those it does,
# by name.
GPU_GENERATIONS = (
    ("kepler", ("titan", "k80")),
    ("maxwell", ("titan_x",)),
    ("pascal", ("1080", "titan_xp", "p100", "p40")),
    ("volta", ("titan_v", "v100")),
    ("turing", ("2080", "titan_rtx", "t4", "rtx_6000", "rtx_8000")),
    ("ampere", ("3080", "3090", "a100", "a6000", "a40", "a10", "a30")),
    ("hopper", ("h100", "h200")),
    ("ada", ("4080", "4090", "6000_ada", "l40", "l4", "l40s")),  # sensitive-guard: allow (NVIDIA's models, not a site's)
    ("blackwell", ("5080", "5090", "pro_4000", "pro_4500", "pro_5000", "pro_6000", "b200", "gb200", "b300", "gb300")),
)  # fmt: skip
_GPU_RANK = {model: (generation, place) for generation, (_, models) in enumerate(GPU_GENERATIONS)
             for place, model in enumerate(models)}  # fmt: skip
# A name may hold two models (rtx_6000_ada: rtx_6000 and 6000_ada); the generation's name or
# the longer one says which it is.
GPU_LOOKUP = sorted(_GPU_RANK, key=lambda m: ("ada" not in m.split("_"), -len(m)))


def _gpu_rank(gpu_type):
    name = f"_{re.sub(r'[^a-z0-9]+', '_', gpu_type.lower())}_"
    found = next((m for m in GPU_LOOKUP if f"_{m}_" in name), None)
    return _GPU_RANK.get(found, (len(GPU_GENERATIONS), 0))


def gpu_rank(gpu_type):
    """GPU_TYPE's sort key by its generation alone (GPU_GENERATIONS), one without a name last."""
    return (not gpu_type, *_gpu_rank(gpu_type or ""), site.natural(gpu_type or ""))


def gpu_order(gpu_type, order=None):
    """The sort key of GPU_TYPE in every list of types: as ORDER has them (none given: the
    site facts' gpu_order, the site's types in slurm_pool_order, cluster_tools.pools), one it
    does not name after them by its generation, one without a name last."""
    order = list((site.info().get("gpu_order") or ()) if order is None else order)
    place = order.index(gpu_type) if gpu_type in order else len(order)
    return (not gpu_type, place, *gpu_rank(gpu_type))


# The tiers a QoS is shown by, the last to be served first: a QoS is of the tier its
# name's first word says (high_team1: high); any other is shown by its own name.
QOS_TIERS = ("low", "medium", "high")
QOS_ORDER = ("low", "medium", "high", "urgent")


def qos_tier(name):
    """The tier of the QoS NAME, a name that says none its own: a QoS of a team's or a
    purpose's own beside the tiers is never read as one of them."""
    word = name.split("_", 1)[0]
    return word if word in QOS_TIERS else name


def qos_order(name, order=()):
    """The sort key of a QoS or tier NAME among those shown (order.qos). ORDER, the QoS as the
    site has them (the rules file's qos_order), comes first; one it does not name (another
    cluster's, a removed one, a tier) follows the last of its tier's there, else stands by its
    tier's word: low, medium, high, urgent, one no word tells. Then the use outside Slurm, one
    without a name last. A waiting job may name several ("high,low"): it waits with the priority
    of the highest, and stands right after that one."""
    name = name or ""
    if "," in name:
        return (*max(qos_order(one, order) for one in name.split(","))[:-1], site.natural(name))
    word = name.split("_", 1)[0]
    tier = QOS_ORDER.index(word) if word in QOS_ORDER else len(QOS_ORDER)
    order = list(order)
    if name in order:
        place = (order.index(name), 0)
    else:
        same = [i for i, q in enumerate(order) if q.split("_", 1)[0] == word]
        place = (same[-1] if same else len(order), 1)
    return (not name, name == OUTSIDE_SLURM, *place, tier, site.natural(name))


# --- Node states --------------------------------------------------------------------
# Two levels, both Slurm's (sinfo(1), NODE STATE CODES): the full state as Slurm
# reports it, and the five base words sinfo users already know. The flag that decides
# availability wins over occupancy, and flags are compared whole, so POWERED_DOWN is
# never read as DOWN.

NODE_CLASSES = ("idle", "mix", "alloc", "maint", "drain", "down")
OPEN_CLASSES = frozenset(("idle", "mix", "alloc"))  # still take new work

DOWN_FLAGS = frozenset(
    (
        "DOWN",
        "FAIL",
        "FAILING",
        "NOT_RESPONDING",
        "INVALID_REG",
        "INVALID",
        "FUTURE",
        "INVAL",
        "UNKNOWN",
        "ERROR",
        "INACTIVE",
    )
)
DRAIN_FLAGS = frozenset(("DRAIN", "DRAINING", "DRAINED", "REBOOT_ISSUED"))
# MAINTENANCE is the JSON's word for a node in a maintenance reservation, sinfo's "maint":
# its own class, as sinfo has it, since a window is planned and says nothing of the node's
# health (a drained node in a window still reads drain: the admin's mark says more).
BASE_CLASS = {"IDLE": "idle", "MIXED": "mix", "ALLOCATED": "alloc", "COMPLETING": "alloc", "BLOCKED": "alloc"}

NODE_HELP = {
    "idle": "no jobs; takes work (a powered-down cloud node counts)",
    "mix": "running jobs, with room for more",
    "alloc": "fully allocated",
    "maint": "in a maintenance reservation: only its jobs start until the window ends",
    "drain": "closed to new jobs by an admin (drained, draining, rebooting)",
    "down": "unusable: down, not responding, failed, or registered wrongly",
}


def node_class(state):
    """One of NODE_CLASSES. A partition maps the same way: UP to "", DRAIN to drain,
    DOWN and INACTIVE to down. A state never met before is down: it is never offered
    as capacity."""
    flags = _flags(state)
    if flags == ["UP"]:
        return ""
    if DOWN_FLAGS & set(flags):
        return "down"
    if DRAIN_FLAGS & set(flags):
        return "drain"
    if "MAINTENANCE" in flags:
        return "maint"
    return BASE_CLASS.get(flags[0], "down")


def node_schedulable(state):
    """Can a new job start on the node? The one definition every tool uses: the node's
    class is open (idle, mix, alloc), so not down, failing, not responding, drained,
    draining or in maintenance. A powered-down node counts, since Slurm powers it up
    for a job; so does a reserved one, open to its reservation's jobs."""
    return node_class(state) in OPEN_CLASSES


def node_base(state):
    """Slurm's base state, lower case: idle, mixed, allocated, down, future, unknown..."""
    return _flags(state)[0].lower()


def node_flags(state):
    """Every flag of the state, upper case, as Slurm's JSON writes them: NOT_RESPONDING,
    MAINTENANCE, REBOOT_ISSUED."""
    return frozenset(_flags(state))


def node_drain(state):
    """Is the drain flag set? Slurm keeps it beside the base state (mixed+drain)."""
    return bool({"DRAIN", "DRAINING", "DRAINED"} & set(_flags(state)))


# How slurmctld adds a message to a node's reason already set (node_mgr.c set_node_reason,
# "Not responding" from its pings): it also records SlurmUser as the reason's setter.
REASON_JOIN = " : "


def node_reason(reason):
    """A node's REASON as first set, without the messages slurmctld added to it later:
    whoever set that part decided the node is out."""
    return (reason or "").split(REASON_JOIN, 1)[0]


def node_reason_joined(reason):
    """Whether slurmctld added a message to REASON: its recorded setter is then SlurmUser
    whoever set the reason first."""
    return REASON_JOIN in (reason or "")


def node_state(state):
    """The full state, lower case and joined as scontrol prints it: mixed+drain."""
    return "+".join(f.lower() for f in _flags(state))


# What Slurm writes in English, as a Korean sentence says it: an ended job's state. A code
# not listed is shown as Slurm writes it. A status message's tables keep Slurm's own words
# (cluster_tools.cards.COLUMNS): sinfo and squeue show the same ones.
# Slurm's reason for a job it judged no node can run (slurm.job_unrunnable).
UNRUNNABLE = "BadConstraints"
# Its reasons for one that asks for more CPUs a node than its partition lets it have
# (MaxCPUsPerNode; 26.11's, 26.05's), which it leaves waiting for good (slurm.over_cpu_limit).
OVER_CPU_LIMIT = frozenset({"PartitionCpuLimit", "PartitionConfig"})
UNRUNNABLE_KO = "실행 불가"
JOB_STATE_KO = {
    "COMPLETED": "완료",
    "FAILED": "실패",
    "CANCELLED": "취소",
    "TIMEOUT": "시간 초과",
    "OUT_OF_MEMORY": "메모리 부족",
    "NODE_FAIL": "노드 장애",
    "PREEMPTED": "선점",
    "BOOT_FAIL": "부팅 실패",
    "DEADLINE": "마감 시각 초과",
    "RUNNING": "실행 중",
    "PENDING": "대기 중",
    "BEGIN": "시작",
    "END": "종료",
    "FAIL": "실패",
    "REQUEUE": "다시 대기",
    "STAGE_OUT": "결과 전송",
}
# The I/O rule's measure (cluster_tools.io_report): a person's or a job's share of the
# time a shared disk spent on reads and writes.
IO_SHARE = "I/O 점유율"
# The state the I/O rule counts the time of: that share at the rule's level or more
# while a node's reads or writes there are slow (io_report.over_words).
IO_OVER = "I/O 과다 점유"


def job_state_ko(state):
    """JOB_STATE_KO's word for a job state (a --mail-type event too), "CANCELLED by 0"
    read by its first word."""
    word = (state or "").split()[0] if state else ""
    return JOB_STATE_KO.get(word, state)


def node_unavailable(state):
    """What has taken a node out, for a list of unavailable nodes: down, fail, draining
    or drained; None for a node that is up. Only an explicit DOWN, FAIL or DRAIN counts,
    in that order, so a node that is merely slow to answer is not listed. A draining
    node still runs jobs, a drained one is empty."""
    flags = set(_flags(state))
    if "DOWN" in flags:
        return "down"
    if "FAIL" in flags:
        return "fail"
    if "DRAIN" in flags:
        return "draining" if flags & {"ALLOCATED", "MIXED", "COMPLETING"} else "drained"
    return None


# --- Job states -------------------------------------------------------------------
# squeue's short codes for the JSON state names. A job's JSON state is a list: the base
# state, then flags such as COMPLETING or CONFIGURING, which squeue reports instead.

JOB_CODES = {
    "PENDING": "PD",
    "RUNNING": "R",
    "SUSPENDED": "S",
    "COMPLETING": "CG",
    "COMPLETED": "CD",
    "CONFIGURING": "CF",
    "CANCELLED": "CA",
    "FAILED": "F",
    "TIMEOUT": "TO",
    "PREEMPTED": "PR",
    "NODE_FAIL": "NF",
    "BOOT_FAIL": "BF",
    "DEADLINE": "DL",
    "OUT_OF_MEMORY": "OOM",
    "STOPPED": "ST",
    "RESIZING": "RS",
    "REQUEUED": "RQ",
    "REQUEUE_HOLD": "RH",
    "REQUEUE_FED": "RF",
    "RESV_DEL_HOLD": "RD",
    "SPECIAL_EXIT": "SE",
    "SIGNALING": "SI",
    "STAGE_OUT": "SO",
    "REVOKED": "RV",
}
# States that still own their allocation (and so its node: its processes, memory and
# files). A finished job keeps a stale allocation until the controller forgets it, so
# counting every allocation over-counts. Ansible reads it through the slurm_job_states
# filter (plugins/filter/slurm_node.py): the maintenance drain and the epilog's
# last-user-job check ask squeue for exactly these.
JOB_HOLDS = frozenset(
    ("RUNNING", "COMPLETING", "CONFIGURING", "RESIZING", "SIGNALING", "SUSPENDED", "STOPPED", "STAGE_OUT")
)
JOB_FINISHED = frozenset(
    (
        "COMPLETED",
        "CANCELLED",
        "FAILED",
        "TIMEOUT",
        "PREEMPTED",
        "NODE_FAIL",
        "BOOT_FAIL",
        "DEADLINE",
        "OUT_OF_MEMORY",
        "REVOKED",
    )
)


def job_code(state):
    """The squeue code for a job's JSON state list: CG and CF win over the base state."""
    flags = [f.upper() for f in state or []] or ["UNKNOWN"]
    for flag in ("COMPLETING", "CONFIGURING"):
        if flag in flags:
            return JOB_CODES[flag]
    return JOB_CODES.get(flags[0], flags[0])


# The mark the cluster puts on a job it cancels under one of its rules and tells the
# owner of by DM itself (cluster_tools.usage_report act: a job leaving its GPUs idle), in
# the job's AdminComment before the cancel, followed by the rule's id: the MailProg (cluster_tools.job_notice)
# sends no end notice of its own for it, one fact told once.
# AdminComment, since only a Slurm administrator may set it (scontrol(1)): a user can
# neither forge the mark nor wipe it.
RULE_CANCEL_MARK = "cluster-rule-cancel"


def rule_cancel_comment(rule):
    """The AdminComment that marks a job the cluster cancels under RULE (a rule id)."""
    return f"{RULE_CANCEL_MARK} {rule}"


def rule_cancelled(admin_comment):
    """ADMIN_COMMENT (a job's) marks it as cancelled by the cluster under a rule."""
    return (admin_comment or "").split(" ", 1)[0] == RULE_CANCEL_MARK


def job_holds(state):
    """Does a job in this state still own its allocation?"""
    return bool(JOB_HOLDS & {f.upper() for f in state or []})


def job_active(state):
    """Would squeue list it by default: not finished, or still completing."""
    flags = {f.upper() for f in state or []}
    return "COMPLETING" in flags or not (flags & JOB_FINISHED)


def job_rank(code):
    """Queue order of a state code: pending 0, holding resources 1, the rest 2."""
    if code == "PD":
        return 0
    return 1 if code in ("R", "CG", "S", "ST", "CF", "RS", "SI", "SO") else 2


# --- Pending reasons ----------------------------------------------------------------
# Families after the grouping in Slurm's job_reason_codes page. The code itself is
# what a tool shows: it is what squeue, sacct and the documentation use. The rules are
# tried in order, most specific first.

REASON_CLASSES = ("wait", "limit", "over", "nodes", "start", "held", "error")

REASON_RULES = (
    (
        "wait",
        (
            "Priority",
            "Resources",
            "None",
            "Prolog",
            "Licenses",
            "Cleaning",
            "SchedDefer",
            "FedJobLock",
            "MpiPortsBusy",
            "NvidiaImexChannels",
            "BurstBuffer*",
            "",
        ),
    ),
    (
        "error",
        ("*NeverSatisfied*", "*Invalid*", "*NotAllowed*", "BadConstraints", "JobLaunchFailure"),
    ),
    (
        "over",
        (
            "*PerJob*",
            "*PerNode*",
            "QOSMin*",
            "PartitionTimeLimit",
            "PartitionNodeLimit",
            "PartitionCpuLimit",
            "PartitionConfig",
            "MaxMemPerLimit",
        ),
    ),
    (
        "limit",
        (
            "QOSGrp*",
            "AssocGrp*",
            "QOSMax*",
            "AssocMax*",
            "Max*PerAccount",
            "Max*PerUser",
            "*JobsLimit",
            "AccountingPolicy",
            "Association*Limit",
            "QOS*Limit",
            "QOSUsageThreshold",
            "JobArrayTaskLimit",
        ),
    ),
    (
        "nodes",
        (
            "ReqNodeNotAvail",
            "Reservation*",
            "PartitionDown",
            "PartitionInactive",
            "HRESDisabled",
            "NodeDown",
            "Constraints",
            "MaxPoweredUpNodes",
        ),
    ),
    ("start", ("Dependency", "BeginTime")),
    ("held", ("JobHeld*", "JobHoldMaxRequeue")),
)
# Codes Slurm gives a job that has ended, saying why; never a reason to wait.
ENDED_REASONS = frozenset(
    (
        "SystemFailure",
        "NonZeroExitCode",
        "RaisedSignal",
        "TimeLimit",
        "InactiveLimit",
        "DeadLine",
        "OutOfMemory",
    )
)

REASON_TITLE = {
    "wait": "waiting its turn",
    "limit": "limit reached",
    "over": "request over a limit",
    "nodes": "nodes unavailable",
    "start": "start condition",
    "held": "held",
    "error": "cannot run",
    "other": "other",
}
REASON_CODES = {
    "wait": "Priority, Resources",
    "limit": "QOSGrp*, AssocGrp*, QOSMax*PerUser",
    "over": "QOSMax*PerJob, AssocMax*PerJob, PartitionTimeLimit",
    "nodes": "ReqNodeNotAvail, Reservation, PartitionDown",
    "start": "Dependency, BeginTime",
    "held": "JobHeldUser, JobHeldAdmin",
    "error": "DependencyNeverSatisfied, Invalid*, BadConstraints",
}
REASON_HELP = {
    "wait": "higher-priority jobs are ahead, or the resources are in use; it starts on its own",
    "limit": "a QoS or account total is used up; it starts once other jobs under it finish (see qos)",
    "over": "the request exceeds a per-job limit; it will not start until the request changes",
    "nodes": "the nodes it needs are down, drained or reserved",
    "start": "waiting for another job (Dependency) or a start time (BeginTime)",
    "held": "held by its owner or an admin; scontrol release <jobid> lets it run",
    "error": "cannot run as submitted; scontrol show job <jobid> says why",
}


def reason_class(code):
    """The family of a pending reason code, or "other"."""
    code = code or ""
    for family, patterns in REASON_RULES:
        if any(fnmatchcase(code, p) for p in patterns):
            return family
    return "other"
