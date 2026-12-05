"""Slurm's own words for node states and pending reasons, in one place.

Every tool classifies through these functions, so a state or a reason reads the same
in sq, qos and the usage report. Python 3.9 or newer, standard library only.
"""

from fnmatch import fnmatchcase


def _flags(state):
    """A node or partition state as an upper-case flag list. Slurm's JSON gives a list
    (["MIXED", "DRAIN"]), its text output a joined string (MIXED+DRAIN)."""
    if isinstance(state, str):
        state = state.split("+")
    return [f.upper() for f in state or [] if f] or ["UNKNOWN"]


# --- Node states --------------------------------------------------------------------
# Two levels, both Slurm's (sinfo(1), NODE STATE CODES): the full state as Slurm
# reports it, and the five base words sinfo users already know. The flag that decides
# availability wins over occupancy, and flags are compared whole, so POWERED_DOWN is
# never read as DOWN.

NODE_CLASSES = ("idle", "mix", "alloc", "drain", "down")
OPEN_CLASSES = frozenset(("idle", "mix", "alloc"))  # still take new work

_DOWN = frozenset(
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
# MAINTENANCE is the JSON's word (a node in a maintenance reservation); sinfo's short
# "maint" never reaches here.
_DRAIN = frozenset(("DRAIN", "DRAINING", "DRAINED", "MAINTENANCE", "REBOOT_ISSUED"))
_BASE = {"IDLE": "idle", "MIXED": "mix", "ALLOCATED": "alloc", "COMPLETING": "alloc", "BLOCKED": "alloc"}

NODE_HELP = {
    "idle": "no jobs; takes work (a powered-down cloud node counts)",
    "mix": "running jobs, with room for more",
    "alloc": "fully allocated",
    "drain": "closed to new jobs by an admin (drained, draining, maintenance, rebooting)",
    "down": "unusable: down, not responding, failed, or registered wrongly",
}


def node_class(state):
    """One of NODE_CLASSES. A partition maps the same way: UP to "", DRAIN to drain,
    DOWN and INACTIVE to down. A state never met before is down: it is never offered
    as capacity."""
    flags = _flags(state)
    if flags == ["UP"]:
        return ""
    if _DOWN & set(flags):
        return "down"
    if _DRAIN & set(flags):
        return "drain"
    return _BASE.get(flags[0], "down")


def node_schedulable(state):
    """Can a new job start on the node? The one definition every tool uses: the node's
    class is open (idle, mix, alloc), so not down, failing, not responding, drained,
    draining or in maintenance. A powered-down node counts, since Slurm powers it up
    for a job; so does a reserved one, open to its reservation's jobs."""
    return node_class(state) in OPEN_CLASSES


def node_base(state):
    """Slurm's base state, lower case: idle, mixed, allocated, down, future, unknown..."""
    return _flags(state)[0].lower()


def node_drain(state):
    """Is the drain flag set? Slurm keeps it beside the base state (mixed+drain)."""
    return bool({"DRAIN", "DRAINING", "DRAINED"} & set(_flags(state)))


def node_state(state):
    """The full state, lower case and joined as scontrol prints it: mixed+drain."""
    return "+".join(f.lower() for f in _flags(state))


# sinfo's short state (%t): Slurm's node_state_string_compact (src/common/
# slurm_protocol_defs.c, 26.05), in its order of tests, lower case as sinfo prints it.
# A suffix names one flag (sinfo(1), NODE STATE CODES), the first that applies:
_SUFFIXES = (
    ("MAINTENANCE", "$"),
    ("REBOOT_ISSUED", "^"),
    ("REBOOT_REQUESTED", "@"),
    ("POWERING_UP", "#"),
    ("POWERING_DOWN", "%"),
    ("POWERED_DOWN", "~"),
    ("POWER_DOWN", "!"),
    ("NOT_RESPONDING", "*"),
)
_BASES = frozenset(("DOWN", "IDLE", "ALLOCATED", "ERROR", "MIXED", "FUTURE", "UNKNOWN"))


def node_short(state):
    """The state as sinfo prints it (%t), so sq and sinfo say the same: idle*, mix-,
    drng, down~. See sinfo(1) for the words and suffixes."""
    flags = _flags(state)
    base = next((f for f in flags if f in _BASES), "UNKNOWN")
    on = set(flags) - {base}

    def suffixed(word, last=()):
        mark = next((m for f, m in _SUFFIXES if f in on), None)
        if mark:
            return word + mark
        return next((word + m for f, m in last if f in on), word)

    busy = base in ("ALLOCATED", "MIXED")
    if "INVALID_REG" in on:
        return "inval"
    if "MAINTENANCE" in on and not ("DRAIN" in on or busy or base == "DOWN"):
        return "maint*" if "NOT_RESPONDING" in on else "maint"
    if on & {"REBOOT_REQUESTED", "REBOOT_ISSUED"} and not busy:
        if "REBOOT_ISSUED" in on:
            return "boot^"
        return "boot*" if "NOT_RESPONDING" in on else "boot"
    if "DRAIN" in on:
        return suffixed("drng" if "COMPLETING" in on or busy else "drain")
    if "FAIL" in on:
        word = "failg" if "COMPLETING" in on or busy else "fail"
        return word + "*" if "NOT_RESPONDING" in on else word
    if base == "DOWN":
        return suffixed("down")
    if base == "ALLOCATED":
        return suffixed("alloc", (("COMPLETING", "+"),))
    if "COMPLETING" in on:
        return suffixed("comp")
    if base == "IDLE":
        mark = next((m for f, m in _SUFFIXES if f in on), None)
        if mark:
            return "idle" + mark
        return (
            "resv"
            if "RESERVED" in on
            else "block"
            if "BLOCKED" in on
            else "plnd"
            if "PLANNED" in on
            else "idle"
        )
    if base == "MIXED":
        return suffixed("mix", (("PLANNED", "-"),))
    if base == "FUTURE":
        return suffixed("futr")
    if "RESUME" in on:
        return "resm"
    if base == "UNKNOWN":
        return "unk*" if "NOT_RESPONDING" in on else "unk"
    return "?"


# The words every Korean message uses for what Slurm writes in English (owner 2026-12-03:
# no drained or Priority in a Korean line): a node's unavailability with Slurm's word kept
# in parentheses (the word sinfo shows an admin), a waiting job's reason and an ended
# job's state in Korean alone. A code not listed is shown as Slurm writes it.
NODE_STATE_KO = {"down": "다운 (down)", "fail": "장애 (fail)", "draining": "배정 중지 중 (draining)",
                 "drained": "배정 중지 (drain)"}  # fmt: skip
PENDING_REASON_KO = {
    "Priority": "우선순위",
    "Resources": "자원 부족",
    "Dependency": "선행 잡 대기",
    "BeginTime": "시작 시각 대기",
    "JobHeldUser": "사용자 보류",
    "JobHeldAdmin": "관리자 보류",
    "ReqNodeNotAvail": "요청 노드 사용 불가",
    "Reservation": "예약 대기",
    "PartitionDown": "파티션 중지",
    "QOSGrpGRES": "QoS GPU 총량 도달",
    "QOSMaxGRESPerUser": "QoS 사용자별 GPU 한도 도달",
    "AssocGrpGRES": "계정 GPU 총량 도달",
}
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


def node_state_ko(state):
    """NODE_STATE_KO's word for an unavailable node's state (node_unavailable)."""
    return NODE_STATE_KO.get(state, state)


def pending_reason_ko(reason):
    """PENDING_REASON_KO's word for a waiting job's reason code."""
    return PENDING_REASON_KO.get(reason, reason)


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
_FINISHED = frozenset(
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
# sends no end notice of its own for it, one fact told once (owner 2026-12-01).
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
    return "COMPLETING" in flags or not (flags & _FINISHED)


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

_REASON_RULES = (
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
    for family, patterns in _REASON_RULES:
        if any(fnmatchcase(code, p) for p in patterns):
            return family
    return "other"
