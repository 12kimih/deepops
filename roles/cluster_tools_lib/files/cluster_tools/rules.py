"""rules: every rule that warns, limits or cancels, as data, each measured for one person
by its enforcer's own code, so a person sees the numbers the enforcer acts on.

    RULES                        the rules in order: id, title, action, settings, check
    overview(user, cfg, ...)     [Row] one per rule for USER (cluster_tools.usage, the bot)

A rule's measure imports the enforcer's decision and applies it to one person: the idle
GPUs of usage_report.analyze, the levels of disk_report.past, the scratch list
scratch_space writes, the hot nodes of io_report.collect, the alerts person_alerts.collect
reads (a container outside Slurm on a computing node, a tunnel, a process on a GPU in
no job, new outbound connections past their limit, a job's GPUs on a node outside the site's counts),
the user slice's cgroup limits
(cluster_tools_user_slice_limits over its defaults) and the quota on the login node's own
/tmp (user_quota), Slurm's limits on what a person runs (qos.person_limits) and has
queued (an association's MaxSubmitJobs, a QoS's MaxSubmitJobsPerUser) and the membership end the
submit holds apply (submit_holds.ends_holds). Nothing is worked out a second way: a rule
the enforcer changes changes here with it. tests/cluster-tools-lib/test_rules.py holds
every enforcer to an entry here and each measure to its enforcer on the same fixtures.

The thresholds are the settings the enforcers read, as the cluster_tools role renders
them for every node (CONFIG, /etc/cluster-tools/usage.json): gpu_idle, disk, scratch,
io, login, login_tmp, ssh, queued, qos_licenses, cpu_job_license, person_alerts, ends_dir. A part the site does not run is empty and its rule says "off".
qos_order is the site's QoS as every list has them (cluster_tools.order: by priority, the
lowest first), qos_renamed the old names ({old: new}) of those it renamed, and
account_order its Slurm accounts, as its accounting file lists them;
job_accounts the Slurm accounts the site's job_submit.lua charges jobs to (job_account).
How the cluster tells a person (notify_medium, cluster_tools.notices CHANNELS) decides
what a row promises: where nobody is told (none) no row says a DM or a notice comes,
only what the enforcer does and when (owner: the published policy is the notice there).

Each Row: rule (id), title (Korean, the glossary's word), mine, limit, state (ok, warn,
act: the enforcer acts, off: not run here, elsewhere: measured only on another host, ?:
its source did not answer), when (what happens next and when, Korean), check (the command
that shows the detail), parts (a rule measured at several places, places(): each place
as a Part, every one shown; the row's own fields are its worst). A rule whose enforcer has published nothing is not in effect:
off, as a rule the site does not run. Every text is a noun phrase (no
clause before a noun, no condition; tests/cluster-tools-lib/test_rules.py).
Python 3.9 or newer, standard library only.
"""

import contextlib
import json
import os
import re
import resource
import time
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from . import dates, emoji, notices, order, render, sizes, slurm, user_quota
from .config import require
from .exits import AT_RISK, OK, UNKNOWN
from .i18n import tr
from .vocab import IO_OVER, IO_SHARE

PATH = "/etc/cluster-tools/usage.json"
# A job leaving its GPUs idle, the glossary's idle_job: one noun in titles and sentences,
# the usage report's word (usage_report.IDLE_JOB) and this rule's title.
IDLE_JOB = "GPU 유휴 잡"
# A job Slurm judged never to run as asked (slurm.job_unrunnable), the glossary's
# unrunnable_job.
UNRUNNABLE_JOB = "실행 불가 잡"
CONFIG_KEYS = {"prometheus_url": str}
CONFIG_OPTIONAL = {
    "gpu_idle": dict,
    "disk": dict,
    "scratch": dict,
    "container_cache": dict,
    "io": dict,
    "login": dict,
    "login_people": dict,
    "login_tmp": dict,
    "qos_licenses": dict,
    "cpu_job_license": str,
    "ssh": dict,
    "queued": dict,
    "person_alerts": list,
    "ends_dir": str,
    "warn_fraction": (int, float),
    "notify_medium": str,
    "qos_order": list,
    "qos_renamed": dict,
    "account_order": list,
    "job_accounts": list,
}
CONFIG_RETIRED = {"submit_policy": "2026-12-16"}
STATES = ("ok", "warn", "act", "off", "elsewhere", "?")
RISKY = ("warn", "act")
# How full a limit is a warning (the queue, a login's tasks and memory, its new SSH
# sessions): the rules file's warn_fraction, cluster_user_warn_fraction, the level every
# rule warns at; this only for a file written before it carried one.
NEAR = 0.9


def queued_on(cfg):
    """Whether CFG's cluster has Slurm caps on queued jobs to measure (its queued part); a
    file written before it carried one: yes."""
    return bool(cfg.get("queued", {"on": True}))


def near(cfg):
    return float(cfg.get("warn_fraction", NEAR))


DAY = 86400


@dataclass
class Rule:
    id: str
    title: str  # the glossary's word for it
    action: str  # notice, cancel, end, hold, purge, limit, refuse
    enforcer: str  # the module that acts on it
    settings: tuple  # the settings its thresholds come from
    check: str  # the command that shows the detail
    anchor: str  # its place in the user docs
    group: str  # what it is about, one of GROUPS


@dataclass
class Row:
    rule: str
    title: str
    mine: str
    limit: str
    state: str
    when: str = ""
    check: str = ""
    detail: dict = field(default_factory=dict)
    parts: list = field(default_factory=list)


@dataclass
class Part:
    """One place a rule measures a person at (a filesystem, a login node, an account, a
    node's mount): its name, then the person there as a Row says it."""

    name: str
    mine: str
    limit: str
    state: str
    when: str = ""


RULES = (
    Rule("gpu-idle", IDLE_JOB, "cancel", "usage_report",
         ("slurm_usage_report_idle_hours", "slurm_usage_report_idle_util_threshold",
          "cluster_cancel_idle_gpus"),
         "usage gpu", "policy/rules/#gpu-idle", "Jobs"),
    Rule("disk", "스토리지 한도", "notice, hold", "disk_report",
         ("cluster_user_warn_fraction", "disk_quota_filesystems", "submit_holds_disk"),
         "usage storage", "policy/rules/#disk", "Storage"),
    Rule("scratch-purge", "/scratch 정리", "purge", "scratch_space",
         ("scratch_space_stale_days", "scratch_space_grace_days", "scratch_space_purge_above_fill",
          "scratch_space_purge_down_to_fill", "scratch_space_projects_kept"), "usage storage", "policy/rules/#scratch", "Storage"),
    Rule("io-heavy", f"공유 스토리지 {IO_OVER}", "notice, cancel", "io_report",
         ("slurm_usage_report_io_share", "slurm_usage_report_io_slow_nodes", "slurm_usage_report_io_minutes", "io_fairness_models",
          "slurm_usage_report_io_cancel_after_hours", "slurm_usage_report_io_cancel_window_hours", "prometheus_nfs_client_slow_ms",
          "slurm_usage_report_io_cancel_jobs", "slurm_usage_report_io_end_processes"),
         "usage io", "policy/rules/#io", "Storage"),
    Rule("login-limits", "로그인 노드 한도", "limit", "user_slice",
         ("cluster_tools_user_slice_limits_defaults", "cluster_tools_user_slice_limits", "cluster_tools_user_slice_role_limits"),
         "usage login-node", "policy/rules/#login", "Login nodes"),
    Rule("ssh-rate", "SSH 접속 빈도", "notice, refuse", "ssh_rate",
         ("ssh_rate_refuse_sessions", "ssh_rate_window_minutes", "ssh_rate_block_minutes",
          "ssh_rate_block_factor", "ssh_rate_repeat_hours", "ssh_rate_block_max_minutes", "ssh_rate_mode",
          "cluster_user_warn_fraction"),
         "usage", "policy/rules/#ssh-rate", "Login nodes"),
    Rule("container-outside-slurm", "컴퓨팅 노드의 Slurm 잡 밖 컨테이너", "notice, end", "person_alerts",
         ("cluster_remove_containers",), "usage", "policy/rules/#containers", "Outside jobs"),
    # What can be pulled or built again goes without a notice: the rules state it
    # (cluster_user_cache_days).
    Rule("container-cache", "컨테이너 이미지 정리", "purge", "container_gc",
         ("container_storage_gc_unused_days", "container_storage_gc_max_used_percent"), "usage",
         "policy/rules/#container-cache", "Storage"),
    Rule("tunnel", "터널 프로그램", "notice, end, refuse", "person_alerts",
         ("egress_policy_mode", "egress_policy_tunnel_programs", "egress_policy_tunnel_programs_allowed",
          "cluster_end_tunnels"),
         "usage", "policy/rules/#tunnel", "Network"),
    Rule("gpu-outside-job", "Slurm 잡 밖 GPU 프로세스", "notice, end", "person_alerts",
         ("cluster_end_gpu_processes",), "usage", "policy/rules/#gpu-outside-job", "Outside jobs"),
    Rule("process-outside-job", "컴퓨팅 노드의 Slurm 잡 밖 프로세스", "notice, end", "person_alerts",
         ("node_user_policy_jobs_only", "cluster_end_processes_outside_jobs"), "usage",
         "policy/rules/#process-outside-job", "Outside jobs"),
    Rule("login-leftovers", "로그인 노드 잔여 프로세스", "notice, end", "person_alerts",
         ("login_leftovers_former_mode", "login_leftovers_stopped_mode", "login_leftovers_stopped_hours",
          "login_leftovers_ide_mode", "login_leftovers_ide_hours", "login_leftovers_multiplexer_mode",
          "login_leftovers_multiplexer_days", "login_leftovers_idle_mode", "login_leftovers_idle_hours",
          "login_leftovers_zombie_mode", "login_leftovers_zombie_minutes", "login_leftovers_cpu_percent"),
         "usage", "policy/rules/#login-leftovers", "Login nodes"),
    Rule("login-load", "로그인 노드 과부하 프로그램", "notice, end", "person_alerts",
         ("login_load_polling_mode", "login_load_polling_minutes",
          "login_load_tree_size_mode", "login_load_tree_size_seconds"),
         "usage", "policy/rules/#login-load", "Login nodes"),
    Rule("outbound-connections", "외부 새 접속 빈도", "notice, refuse", "person_alerts",
         ("egress_policy_connection_rate", "egress_policy_connection_burst", "egress_policy_denied_tcp_ports"), "usage",
         "policy/rules/#outbound-connections", "Network"),
    Rule("gpu-per-node", "노드당 GPU 수", "notice, cancel", "person_alerts",
         ("slurm_job_submit_policy", "cluster_cancel_gpu_per_node"), "usage", "policy/rules/#gpu-per-node", "Jobs"),
    Rule("unrunnable-job", UNRUNNABLE_JOB, "cancel", "person_alerts", ("cluster_cancel_unrunnable_jobs",), "usage",
         "policy/rules/#unrunnable-job", "Jobs"),
    Rule("running-limits", "실행 자원 한도", "limit", "slurm",
         ("max_tres_per_user, max_jobs_per_user, grp_tres (accounting.yml)", "MaxTRESPerUser, MaxJobsPerUser, GrpTRES (a QoS)"),
         "usage submit", "policy/rules/#running", "Jobs"),
    Rule("queued-jobs", "제출 잡 한도", "refuse", "slurm",
         ("max_submit_jobs (accounting.yml)", "MaxSubmitJobsPerUser (a QoS)"), "usage submit", "policy/rules/#submit", "Jobs"),
    Rule("membership-end", "계정 종료", "hold", "submit_holds",
         ("people (ends)", "people_leave_grace_days"), "usage submit", "policy/rules/#leave", "Account"),
)  # fmt: skip
BY_ID = {r.id: r for r in RULES}
# What the rules are about, in the order a person reads them (grouped()): the jobs first.
GROUPS = ("Jobs", "Storage", "Login nodes", "Outside jobs", "Network", "Account")
# What a thing a rule forbids is for the person, in its row's level (BARRED), as the next
# step while it still runs (MUST_STOP), and after RULE in the line its DM ends with. A rule forbids a thing or limits an
# amount; none only tells.
BARRED = "금지"
MUST_STOP = f"{BARRED} (종료 필요)"
RULE = "규정:"


def tells(cfg):
    """Whether the cluster of CFG (the rules file) tells a person of a rule: its
    notify_medium (a file written before it carried one: slack, as it was then)."""
    return notices.tells(cfg.get("notify_medium", notices.SLACK))


def action(rule, medium):
    """RULE's action (Rule.action) on a cluster that tells a person by MEDIUM
    (cluster_notify_medium): without its notice where nobody is told, "" for a rule
    that then does nothing but show where one stands."""
    steps = [a.strip() for a in rule.action.split(",")]
    if not notices.tells(medium):
        steps = [a for a in steps if a != "notice"]
    return ", ".join(steps)


# The tunnel programs a page may name as examples: the best known, which naming tells no one
# anything (the full list the egress policy goes by stays private).
TUNNEL_EXAMPLES = ("cloudflared", "ngrok", "code tunnel")


def figures(rule_id, settings):
    """The figures RULE_ID's texts state that no one setting holds as a plain value, from
    SETTINGS (the site's, by name): what the docs' data adds to the rule's values
    (scripts/docs/site_facts.py), so a page states them from where the tools do. The I/O
    rule's: the measured mounts (io_mounts), the response time past which each is slow, in
    seconds (io_slow_seconds, io_report.slow_words) and the minutes its mean is taken over
    (io_slow_minutes), the minutes holding a mount is judged over (io_over_minutes), and
    the share under which a job is never cancelled (io_cancel_spared_share,
    io_report.MATERIAL). The tunnel rule's: the best known of the programs it forbids
    (tunnel_programs, of TUNNEL_EXAMPLES) and those of its list the site lets people run
    (tunnel_programs_allowed). The SSH rule's: the sessions at which a person is warned
    (ssh_rate_warn_sessions, ssh_rate.warn_sessions). The outbound rule's: the TCP ports
    outside the cluster no one reaches (egress_policy_denied_tcp_ports). The login load
    rule's: how often a program may ask Slurm the same question (login_load_ask_seconds,
    slurm.ASK_SECONDS).

    What an enforcer spares or matches by name (login_procs.NEVER and EDITOR_DIRS, the
    whole tunnel list) is never a figure: the data is public, and a list of the names a
    rule goes by tells how to slip past it (a program renamed). A page says it in words."""
    if rule_id == "ssh-rate":
        from .ssh_rate import warn_sessions

        refuse, fraction = (
            settings.get("ssh_rate_refuse_sessions"),
            settings.get("cluster_user_warn_fraction"),
        )
        numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (refuse, fraction))
        return {"ssh_rate_warn_sessions": warn_sessions(refuse, fraction)} if numbers else {}
    if rule_id == "login-load":
        return {"login_load_ask_seconds": slurm.ASK_SECONDS}
    if rule_id == "tunnel":
        programs = settings.get("egress_policy_tunnel_programs") or []
        allowed = settings.get("egress_policy_tunnel_programs_allowed") or []
        return {"tunnel_programs": [p for p in programs if p in TUNNEL_EXAMPLES and p not in allowed],
                "tunnel_programs_allowed": [p for p in programs if p in allowed]}  # fmt: skip
    if rule_id == "outbound-connections":
        ports = settings.get("egress_policy_denied_tcp_ports") or []
        return {"egress_policy_denied_tcp_ports": sorted(p for p in ports if isinstance(p, int))}
    if rule_id != "io-heavy":
        return {}
    from . import io_report

    mounts = sorted(settings.get("io_fairness_models") or {})
    slow = settings.get("prometheus_nfs_client_slow_ms") or {}
    out = {"io_mounts": mounts, "io_over_minutes": io_report.OVER_MINUTES,
           "io_slow_minutes": io_report.SLOW_MINUTES,
           "io_slow_seconds": {m: slow[m] / 1000 for m in mounts if isinstance(slow.get(m), (int, float))}}  # fmt: skip
    share = settings.get("slurm_usage_report_io_share")
    if isinstance(share, (int, float)) and not isinstance(share, bool):
        out["io_cancel_spared_share"] = round(io_report.MATERIAL * share, 6)
    return out


def doc_link(rule_id):
    """The user docs' page of RULE_ID (its anchor under the site facts' docs_url), or ""
    where the site publishes no docs."""
    from .site import info

    base = info().get("docs_url")
    return f"{base.rstrip('/')}/{BY_ID[rule_id].anchor}" if base else ""


def config_path():
    """The rules file this host's tools read (CLUSTER_TOOLS_USAGE_CONFIG for a test)."""
    return os.environ.get("CLUSTER_TOOLS_USAGE_CONFIG", PATH)


def load_config(path=None):
    path = path or config_path()
    return require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)


def row(rule_id, mine, limit, state, when="", **detail):
    r = BY_ID[rule_id]
    return Row(r.id, tr(r.title), mine, limit, state, when, r.check, detail)


# The states from the most to the least pressing: a row of places takes its worst.
PRESSING = ("act", "warn", "?", "ok", "elsewhere")


def places(rule_id, parts, **detail):
    """RULE_ID measured at several places, every one a Part in PARTS (the worst place alone hid the others, /home behind /scratch). The row's own fields
    are its worst part's, the place named, for a reader of schema 1."""
    worst = min(parts, key=lambda p: PRESSING.index(p.state))
    r = row(rule_id, f"{worst.name} {worst.mine}".strip(), worst.limit, worst.state, worst.when, **detail)
    r.parts = list(parts)
    return r


def grouped(rows):
    """[(group, [row])] of ROWS by what their rules are about (GROUPS), in the order every
    list of them has: the terminal's (cluster_tools.usage) and Slack's (lines)."""
    found = {}
    for r in rows:
        found.setdefault(BY_ID[r.rule].group, []).append(r)
    return [(g, found[g]) for g in GROUPS if g in found]


def quiet(row):
    """Whether ROW has nothing of the person's to show: all is well, and neither a figure
    nor a place of theirs is in it."""
    return row.state == "ok" and not row.parts and not row.when and row.mine in ("", tr("해당 없음"))


def unknown(rule_id, why):
    return row(rule_id, "?", "", "?", tr(why))


def measured(rule_id, measure):
    """What MEASURE() says of RULE_ID; unknown, with why, where its source fails: one source
    down never hides the other rules, and is never "ok"."""
    try:
        return measure()
    except Exception as e:  # noqa: BLE001 - whatever failed, the others are still shown
        return unknown(rule_id, reason(e))


NO_PROMETHEUS = "Prometheus 주소 없음"


def reason(error):
    """A short reason for a source that failed, for the person reading it (i18n): never
    the exception itself (an errno, a path, a URL). A config that cannot be read says why
    (its cause: config.read)."""
    if isinstance(error.__cause__, OSError):
        error = error.__cause__
    if isinstance(error, slurm.Error):
        return tr("Slurm 응답 없음")
    if isinstance(error, PermissionError):
        return tr("이 계정으로 읽기 불가")
    if isinstance(error, FileNotFoundError):
        return tr("이 노드에 파일 없음")
    from .prometheus import Error as PrometheusError

    if isinstance(error, PrometheusError):
        return tr("Prometheus 응답 없음")
    return tr("확인 실패")


# --- each rule, by its enforcer's own decision ------------------------------------


def gpu_idle(user, cfg, jobs_data, prom, now):
    """The caller's running GPU jobs that usage_report would call idle (analyze), and
    whether the cancel takes them (cancel: the rule's enforcement mode; a config written
    before 2026-12-14 has cancel_after_hours instead, above 0 for a cancel)."""
    from . import usage_report

    rule = cfg.get("gpu_idle")
    if not rule:
        return row("gpu-idle", "", "", "off")
    if prom is None:
        return unknown("gpu-idle", NO_PROMETHEUS)
    window = float(rule["idle_hours"]) * 3600
    threshold = float(rule["idle_util_threshold"])
    cancel = rule.get("cancel") or ("enforce" if rule.get("cancel_after_hours") else "off")
    running, _ = usage_report.parse_jobs(jobs_data, now)
    mine = [j for j in running if j["user"] == user and j["gpus"]]
    limit = usage_report.idle_rule(rule)
    if not mine:
        return row("gpu-idle", tr("GPU 잡 없음"), limit, "ok")
    idle = usage_report.analyze(mine, usage_report.collect_gpus(prom, int(window)), int(window), threshold)
    text = tr("GPU 잡 {jobs}개 중 유휴 {idle}개").format(jobs=len(mine), idle=len(idle))
    if not idle:
        return row("gpu-idle", text, limit, "ok")
    ids = ", ".join(j["label"] for j in idle)
    if cancel == "enforce":
        when = tr("GPU 유휴 {hours:g}시간에 자동 취소 ({ids})").format(hours=window / 3600, ids=ids)
        return row("gpu-idle", text, limit, "act", when, jobs=[j["id"] for j in idle])
    from .enforcement import REPORT_ONLY

    # On report a cancel not in force is said as that; off, the jobs alone.
    when = f"{tr(REPORT_ONLY)} ({ids})" if cancel == "report" else ids
    return row("gpu-idle", text, limit, "warn", when, jobs=[j["id"] for j in idle])


def disk(user, cfg, prom, now):
    """The caller on every filesystem they are counted on, in the inventory's order,
    against its levels, as disk_report's notices and the submit hold judge it (past,
    amounts)."""
    from . import disk_report

    rule = cfg.get("disk")
    if not rule:
        return row("disk", "", "", "off")
    if prom is None:
        return unknown("disk", NO_PROMETHEUS)
    data = disk_report.collect(prom, now) or {}
    users = data.get("users", {})
    # A filesystem only counted (no level: disk_quota_filesystems {}) limits no one: usage storage shows it.
    mine = sorted(
        (k for k in users if k[2] == user and disk_report.limited(users[k])), key=disk_report.place_key
    )
    # The projects the caller answers for (disk_quota_project_owner), each a place of
    # its own, as disk_report.projects_owned judges them.
    # and the ones they hold a part of (the shared data's entries they asked for).
    owned = sorted(
        (
            k for k in data.get("projects", {})
            if user in data.get("owners", {}).get(k, ()) or disk_report.parts_of(data, k, user)
        ),
        key=disk_report.place_key,
    )  # fmt: skip
    if not mine and not owned:
        return row("disk", tr("한도 적용 파일시스템 없음"), "", "ok")
    return places(
        "disk",
        [_disk_part(rule, key, users[key]) for key in mine]
        + [_project_part(key, data["projects"][key], disk_report.parts_of(data, key, user)) for key in owned],
    )


def _amounts(space, inodes):
    """An amount of space and of files as text, each where there is one (a figure, or a
    limit set): "2.5T, 파일 294,099개"."""
    return ", ".join([render.size(space)] * bool(space or not inodes) + [render.files(inodes)] * bool(inodes))


def _disk_part(rule, key, entry):
    """KEY (host, filesystem, user) and its ENTRY as a Part: the space and the files both,
    against both limits, whichever is past its level."""
    from . import disk_report

    return _space_part(
        disk_report.where(*key[:2], entry.get("shared")),
        key,
        entry,
        disk_report.consequences(bool(rule.get("holds_on"))),
    )


def _project_part(key, entry, mine=()):
    """KEY (host, filesystem, project), a tree with one limit the caller answers for or
    holds a part of (MINE, disk_report.parts_of: named with their number and size), and
    its ENTRY as a Part: no hold follows a project's limit, the kernel refuses the write."""
    from . import disk_report

    name = tr("{where} 프로젝트 {project}").format(
        where=disk_report.where(*key[:2], entry.get("shared")), project=key[2]
    )
    if mine:
        name += tr(" (내 폴더 {folders}개 {size})").format(
            folders=len(mine), size=disk_report.size(sum(p["bytes"] for p in mine))
        )
    return _space_part(name, key, entry, tr(disk_report.REFUSED))


def _space_part(name, key, entry, at_limit):
    """ENTRY of KEY as the Part NAME; AT_LIMIT says what its hard limit does once reached."""
    from . import disk_report

    used = _amounts(entry["used"], entry.get("inodes"))
    levels = disk_report.past(entry)
    if not levels:
        return Part(name, used, _disk_limit(entry), "ok")
    found = (*key, entry, levels)
    _, _, state, at_hard = disk_report.describe(found)
    if not at_hard:
        return Part(name, used, _disk_limit(entry), "warn", state)
    over = disk_report.overage(found)
    if over:
        used = tr("{used} ({over} 초과)").format(used=used, over=over)
    if not disk_report.enforced(entry):
        # Announced: told now, refused and held from its moment (disk_quota "from").
        return Part(
            name, used, _disk_limit(entry, False), "warn", f"{disk_report.starts_text(entry)} {at_limit}"
        )
    return Part(name, used, _disk_limit(entry), "act", at_limit)


def _disk_limit(entry, dated=True):
    """A filesystem's limits on space and files as text ("" without one): "10T, 파일 100만
    개", "10T (2026-12-09부터)" while announced and DATED (the when does not say the day
    already)."""
    from . import disk_report

    space, inodes = entry["hard"], entry.get("inode_hard")
    if not space and not inodes:
        return ""
    text = _amounts(space, inodes)
    return f"{text} ({disk_report.starts_text(entry)})" if dated and not disk_report.enforced(entry) else text


def scratch(user, cfg, prom, now):
    """What of the caller's scratch_space's last purge run listed to go, and when first:
    the run's own figures per person (scratch_space.metrics, from the plan it writes each
    list from), which every caller can read; the list itself is in the person's own
    directory, which the bot cannot open."""
    from .disk_report import series
    from .io_report import quoted

    rule = cfg.get("scratch")
    if not rule:
        return row("scratch-purge", "", "", "off")
    if prom is None:
        return unknown("scratch-purge", NO_PROMETHEUS)
    level = rule.get("above_fill")
    over = (
        tr("{root} 사용률 {percent:g}% 초과 시 ").format(root=rule["root"], percent=100 * level)
        if level
        else ""
    )
    # Nobody told (none): a file goes its grace days after it is listed, with no notice.
    step = tr("알림") if tells(cfg) else tr("목록 등재")
    limit = tr("{stale}일 미사용 파일, {over}{step} {grace}일 뒤 정리").format(
        stale=rule["stale_days"], over=over, step=step, grace=rule["grace_days"]
    )
    runs = series(prom, "scratch_space_last_success_timestamp_seconds", ())
    if not runs:  # the purge has never run: nothing is purged
        return row("scratch-purge", "", "", "off")
    if now - max(runs.values()) > 2 * DAY:
        return unknown("scratch-purge", "정리 작업 이틀 넘게 미실행")
    who = "{user=" + quoted(user) + "}"
    files = sum(series(prom, "scratch_space_purge_due_files" + who, ()).values())
    from .render import size

    if not files:  # listed at most: nothing has a removal date
        listed = sum(series(prom, "scratch_space_purge_listed_files" + who, ()).values())
        total = sum(series(prom, "scratch_space_purge_listed_bytes" + who, ()).values())
        have = (
            tr("정리 예정 파일 없음 (미사용 {files} {size})").format(
                files=render.files(listed), size=size(total)
            )
            if listed
            else tr("정리 예정 파일 없음")
        )
        return row("scratch-purge", have, limit, "ok")
    total = sum(series(prom, "scratch_space_purge_due_bytes" + who, ()).values())
    first = min(series(prom, "scratch_space_purge_next_timestamp_seconds" + who, ()).values(), default=now)
    day = dates.day(first)
    # A cleanup on report removes nothing (cluster_tools.enforcement): said, never a date.
    if not all(series(prom, "scratch_space_purge_enforced", ()).values() or [1]):
        from .enforcement import REPORT_ONLY

        return row("scratch-purge", f"{render.files(files)} {size(total)}", f"{limit}, {tr(REPORT_ONLY)}", "warn",
                   tr("삭제 없음"))  # fmt: skip
    return row(
        "scratch-purge",
        f"{render.files(files)} {size(total)}",
        limit,
        "act",
        tr("{day}부터 정리").format(day=day),
        first=day,
    )


def io_limit(share, cancel=0, window=0, slow_at=None, report=(), nodes=1):
    """The I/O rule's levels, as the rule row says them, in figures: what holding a
    mount is (io_report.over_words: the share, the response time, SLOW_AT seconds,
    past which a node is slow, and how many NODES are) and the time of it, added up within
    WINDOW hours, the cancel comes at (CANCEL hours, 0: none); no DM comes before it.
    REPORT: the kinds of source ("job", "process") whose cancel the
    site only records for now."""
    from . import io_report
    from .render import span

    over = io_report.over_words(share, slow_at, nodes)
    if not cancel:
        return over
    text = tr("{over}: 누적 {held} 자동 취소 (최근 {window})").format(
        over=over, held=span(cancel * 3600), window=span(window * 3600)
    )
    kinds = [tr(IO_KINDS[k]) for k in ("job", "process") if k in report]
    return f"{text}, {', '.join(kinds)}: {tr(io_report.REPORT_ONLY)}" if kinds else text


# The I/O rule's two kinds of source, as its row names the ones on report only.
IO_KINDS = {"job": "잡", "process": "로그인 노드 프로세스"}


def io_report_only(rule):
    """The kinds of source ("job", "process") whose cancel RULE (the io part of the
    usage settings) has on report only."""
    return tuple(kind for kind, name in (("job", "cancel_jobs"), ("process", "end_processes"))
                 if rule.get(name) == "report")  # fmt: skip


def io(user, cfg, prom):
    """Where the caller stands on each measured export against the I/O rule
    (cluster_tools.io_report), a part each: their share over the last minutes, and how
    long they held the mount (the share or more while its clients were slow) within the
    rule's window, against the cancel's time of it; held the rule's minutes or more, the
    row warns, as the status channel's hour line names them. Their logins on the nodes
    the report names processes on (the rule's login_hosts) count toward a cancel ahead
    like their jobs: which process it will be is the report's to say."""
    from . import io_report
    from .render import span

    rule = cfg.get("io")
    if not rule or not rule.get("mounts"):
        return row("io-heavy", "", "", "off")
    if prom is None:
        return unknown("io-heavy", NO_PROMETHEUS)
    # The share and the slow nodes the rule judges by: Prometheus' (io_report.judged).
    judged = io_report.judged(prom)
    if judged is None:
        return unknown("io-heavy", "Prometheus의 I/O 규칙 없음")
    share, minutes = judged["share"], int(rule["minutes"])
    cancel, window = float(rule.get("cancel_after_hours") or 0), float(rule.get("cancel_window_hours") or 3)
    held_minimum = minutes * 60
    report = io_report.collect(prom, rule["mounts"], minutes, window * 3600, user=user)
    mine = {p["mount"]: p for p in report["people"] if p["user"] == user}

    def part(mount):
        limit = io_limit(share, cancel, window, report["mounts"].get(mount, {}).get("slow_at"),
                         io_report_only(rule), judged["slow_nodes"])  # fmt: skip
        p = mine.get(mount)
        if p is None:
            return Part(mount, f"{tr(IO_SHARE)} {io_report.percent(0.0)}", limit, "ok", "")
        figure = tr("{share}, 누적 {held}").format(
            share=f"{tr(IO_SHARE)} {io_report.percent(p['share'])}", held=span(p["held"])
        )
        if p["now"] and p["held"] >= held_minimum:
            if cancel and io_report.targets(p, share, unnamed=rule.get("login_hosts") or ()):
                return Part(mount, figure, limit, "act", tr("자동 취소 대상"))
            return Part(mount, figure, limit, "warn", "")
        return Part(mount, figure, limit, "ok", "")

    return places("io-heavy", [part(mount) for mount in sorted(rule["mounts"])])


def _read(path):
    """PATH's text, or None when there is no such file. Any other failure (a file the
    caller may not read) raises: unread is unknown, never "none"."""
    try:
        with open(path) as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def _slice(uid, cgroup_root):
    return os.path.join(cgroup_root, "user.slice", f"user-{uid}.slice")


def _slice_cpu(base):
    """The CPU time the user slice at BASE has used, in seconds (its cpu.stat)."""
    for line in (_read(f"{base}/cpu.stat") or "").splitlines():
        if line.startswith("usage_usec "):
            return int(line.split()[1]) / 1e6
    return 0.0


def _own_cpu():
    """The CPU time this process and the children it waited for have used, in seconds."""
    me, children = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return me.ru_utime + me.ru_stime + children.ru_utime + children.ru_stime


def login_sample(uid, cgroup_root="/sys/fs/cgroup", clock=time.monotonic, own=_own_cpu):
    """The start of a CPU sample of UID's user slice, for login(): taken first, so a run's
    other reads go on while it runs and only its rest is waited for."""
    return (_slice_cpu(_slice(uid, cgroup_root)), own(), clock())


def login(user, cfg, uid, cgroup_root="/sys/fs/cgroup", sample=1.0, sleep=time.sleep, start=None,
          clock=time.monotonic, own=_own_cpu, quota=user_quota.held):  # fmt: skip
    """The caller on this host against each of its limits a person, a Part each: their user
    slice's (cluster_tools_user_slice_limits) memory and tasks now, its CPU over SAMPLE
    seconds from START (login_sample; now without one), less what this process used
    meanwhile (its own work is in the slice too), and their files in /tmp (QUOTA)."""
    from .render import size

    if not cfg.get("login"):
        return row("login-limits", "", "", "off")
    base = _slice(uid, cgroup_root)
    parts = _login_tmp(cfg, uid, quota)
    if os.path.isdir(base):
        parts = [
            *_slice_count(cfg, base, "memory", tr("메모리"), size, tr("초과한 프로세스 종료")),
            *_slice_count(cfg, base, "pids", tr("프로세스"), _pieces, tr("새 프로세스 거부")),
            *_slice_cpu_part(cfg, base, start, sample, sleep, clock, own),
            *parts,
        ]  # fmt: skip
    if not parts:
        return row(
            "login-limits",
            tr("이 노드에 세션 없음"),
            login_limits(login_of(user, cfg), cfg.get("login_tmp")),
            "ok",
        )
    return places("login-limits", parts)


def _level(cfg, used, limit, reached):
    """(state, when) of USED against LIMIT, REACHED what the limit does."""
    if used >= limit:
        return "act", tr("한도 도달: {what}").format(what=reached)
    return ("warn", tr("한도 근접")) if used >= near(cfg) * limit else ("ok", "")


def _slice_count(cfg, base, controller, name, figure, reached):
    """CONTROLLER (memory, pids) of the user slice at BASE against its max, as a Part NAME
    in a list; none without a limit."""
    used, most = _read(f"{base}/{controller}.current"), _read(f"{base}/{controller}.max")
    if not used or not most or most == "max":
        return []
    return [Part(name, figure(int(used)), figure(int(most)), *_level(cfg, int(used), int(most), reached))]


def _slice_cpu_part(cfg, base, start, sample, sleep, clock, own):
    """The CPUs the user slice at BASE uses against its quota, as login() samples them; none
    without a quota. At it a person is slowed down, nothing more: never past a warning."""
    cpu_max = (_read(f"{base}/cpu.max") or "max").split()
    if cpu_max[0] == "max":
        return []
    quota = int(cpu_max[0]) / int(cpu_max[1])
    before, mine, began = start or (_slice_cpu(base), own(), clock())
    wait = sample - (clock() - began)
    if wait > 0:
        sleep(wait)
    elapsed = max(clock() - began, sample)
    used = max(0.0, (_slice_cpu(base) - before) - (own() - mine)) / elapsed
    state = ("warn", tr("한도 근접: 속도 저하")) if used >= near(cfg) * quota else ("ok", "")
    return [Part("CPU", f"{used:.1f}", f"{quota:g}", *state)]


# The directories one quota holds on a login node's own disk (roles/local_tmp).
LOGIN_TMP = ("/tmp", "/var/tmp")


def _login_tmp(cfg, uid, quota):
    """What the caller holds in /tmp and /var/tmp against the limit of the host's own disk
    (roles/local_tmp), as the kernel counts it, as a Part in a list: none where the host has
    no such limit (its disk is not there), and "elsewhere" for another person's, which only
    they and root may read."""
    limit = cfg.get("login_tmp")
    if not limit:
        return []
    try:
        held = quota(LOGIN_TMP[0], uid)
    except PermissionError:
        return [
            Part(
                ", ".join(LOGIN_TMP),
                tr("본인만 확인 가능"),
                _amounts(limit["bytes"], limit["files"]),
                "elsewhere",
            )
        ]
    except OSError:
        return []
    if not held.hard_bytes and not held.hard_files:
        return []
    found = [_level(cfg, used, hard, tr("쓰기 거부")) for used, hard in
             ((held.bytes, held.hard_bytes), (held.files, held.hard_files)) if hard]  # fmt: skip
    state = min(found, key=lambda s: PRESSING.index(s[0]))
    return [
        Part(
            ", ".join(LOGIN_TMP),
            _amounts(held.bytes, held.files),
            _amounts(held.hard_bytes, held.hard_files),
            *state,
        )
    ]


# The user slice's limits a person is told, as slice_limits reads them, in the order
# `usage` shows their own figures (login): no other setting is told (the /home I/O caps
# stay unannounced).
LOGIN_LIMITS = (
    ("memory_bytes", "메모리"),
    ("memory_high_bytes", "메모리 (속도 저하)"),
    ("tasks", "프로세스"),
    ("cpus", "CPU"),
)


def login_of(user, cfg):
    """USER's limits on a login node: their role's (login_people, as theirs stand), else
    everyone's."""
    return (cfg.get("login_people") or {}).get(user) or cfg["login"]


def slice_limits(limits):
    """The [Slice] directives of LIMITS as systemd reads them (systemd.resource-control(5)):
    {cpus (CPUQuota), memory_bytes (MemoryMax), memory_high_bytes (MemoryHigh), tasks
    (TasksMax)}, each one set to a number; the one reading, for `usage` and the docs."""
    out = {}
    cpu = str(limits.get("CPUQuota", "")).strip()
    if re.fullmatch(r"\d+(\.\d+)?%", cpu):
        out["cpus"] = float(cpu[:-1]) / 100
    for key, name in (("MemoryMax", "memory_bytes"), ("MemoryHigh", "memory_high_bytes")):
        try:  # systemd.resource-control(5): bytes, or K, M, G, T with the base 1024
            n = sizes.parse(limits.get(key, ""), "systemd")
        except ValueError:
            continue
        if n:
            out[name] = n
    if str(limits.get("TasksMax", "")).strip().isdigit():
        out["tasks"] = int(limits["TasksMax"])
    return out


def login_limits(limits, tmp=None):
    """LIMITS (cluster_tools_user_slice_limits) as people are told them: "메모리 64G,
    프로세스 4,096개, CPU 8개" (i18n), each as slice_limits reads it, the rest (I/O caps,
    switches such as IOAccounting) left out; then TMP (the rules file's login_tmp)."""
    read = slice_limits(limits)
    said = {
        "memory_bytes": lambda n: tr("메모리 {size}").format(size=render.size(n)),
        "memory_high_bytes": lambda n: tr("메모리 (속도 저하) {size}").format(size=render.size(n)),
        "tasks": lambda n: tr("프로세스 {n:,}개").format(n=n),
        "cpus": lambda n: tr("CPU {n:g}개").format(n=n),
    }
    texts = [said[key](read[key]) for key, _ in LOGIN_LIMITS if key in read]
    if tmp:
        texts.append(f"{', '.join(LOGIN_TMP)} {_amounts(tmp['bytes'], tmp['files'])}")
    return ", ".join(texts)


def elsewhere(rule_id, limit, where):
    """RULE_ID, measured only on WHERE, the hosts it limits (the bot reads no login node's
    user slice): its limit and where to look, no state (a row that is
    always unknown told nothing)."""
    return row(rule_id, "", limit, "elsewhere", where=where)


def ssh(user, cfg, prom, now):
    """The caller's new SSH sessions on each login node against its limit, and any
    refusal now: what cluster_tools.ssh_rate publishes from the counts it decides by,
    which every caller can read (the bot too)."""
    from .disk_report import place_key, series
    from .io_report import quoted

    if not cfg.get("ssh"):
        return row("ssh-rate", "", "", "off")
    if prom is None:
        return unknown("ssh-rate", NO_PROMETHEUS)
    refuse = series(prom, "ssh_rate_refuse_sessions", ())
    if not refuse:  # no login node runs the limit (cluster_tools.ssh_rate publishes it)
        return row("ssh-rate", "", "", "off")
    window = series(prom, "ssh_rate_window_seconds", ())
    warn = series(prom, "ssh_rate_warn_sessions", ())
    who = "{user=" + quoted(user) + "}"
    counts = series(prom, "ssh_rate_new_sessions" + who, ())
    until = series(prom, "ssh_rate_blocked_until_seconds" + who, ())
    repeats = series(prom, "ssh_rate_block_repeats" + who, ())
    parts = []
    for host in sorted(refuse, key=place_key):
        n, cap = int(counts.get(host, 0)), int(refuse[host])
        limit = tr("{minutes}분에 {count}번").format(count=cap, minutes=int(window.get(host, 600) // 60))
        mine = tr("{count}번").format(count=n)
        if until.get(host, 0) > now:
            when = tr("{until}까지 새 접속 거부").format(until=dates.moment(until[host], now))
            if repeats.get(host, 0) > 0:  # cluster_tools.ssh_rate: a repeat lasts longer
                when += tr(", 반복 차단 {count}번째").format(count=int(repeats[host]) + 1)
            parts.append(Part(host[0], mine, limit, "act", when))
        elif n >= warn.get(host, cap):
            parts.append(
                Part(host[0], mine, limit, "warn", tr("{count}번 도달 시 새 접속 거부").format(count=cap))
            )
        else:
            parts.append(Part(host[0], mine, limit, "ok"))
    return places("ssh-rate", parts)


def person_alert(rule_id, user, cfg, prom):
    """The caller under RULE_ID, one of the rules an alert enforces by naming the person
    (cluster_tools.person_alerts): the alerts firing for them now, a part each host,
    read as the DMs are (collect)."""
    from . import person_alerts

    if rule_id not in (cfg.get("person_alerts") or []):
        return row(rule_id, "", "", "off")
    if prom is None:
        return unknown(rule_id, NO_PROMETHEUS)
    limit = person_alerts.limit(rule_id, prom)
    mine = [i for i in person_alerts.collect(prom, user) if i["rule"] == rule_id]
    if not mine:
        return row(rule_id, tr("해당 없음"), limit, "ok")
    return places(
        rule_id,
        [
            Part(
                i["host"],
                person_alerts.fact(i),
                limit,
                "act" if i["labels"].get(person_alerts.OUTCOME) else "warn",
                person_alerts.follows(i),
            )
            for i in mine
        ],
    )


def _number(limit):
    """A sacctmgr JSON limit ({set, infinite, number}) as an int, or None when unset."""
    limit = limit or {}
    return int(limit["number"]) if limit.get("set") and not limit.get("infinite") else None


def job_account(name, job_accounts):
    """Whether NAME is an account people's jobs are charged to: one of JOB_ACCOUNTS (the
    rules file's), any account where the site names none. An administrators' own account
    is no subject of what `qos` and `usage` tell a person."""
    return not job_accounts or name in job_accounts


def _pieces(n):
    return tr("{n:,}개").format(n=n)


def _mebibytes(n):
    return render.size(n * sizes.MiB)


def running(user, cfg, jobs_data, load):
    """What the caller's jobs hold now against each limit Slurm starts a person's jobs
    within, a Part each (qos.person_limits): at one, their next job waits (QOSMax...PerUser,
    AssocMaxJobsLimit), which is the limit at work and no risk. Off where there is none."""
    from . import qos

    parts = []
    for limit in qos.person_limits(user, jobs_data, load, cfg):
        figure = _mebibytes if limit["what"] == qos.WHAT["mem"] else _pieces
        used, cap = figure(limit["used"]), figure(limit["limit"])
        if limit["everyone"] is not None:  # a QoS's own quota: all its jobs share it
            cap = tr("QoS 전체 {limit}, 사용 중 {all}").format(limit=cap, all=figure(limit["everyone"]))
        full = (limit["used"] if limit["everyone"] is None else limit["everyone"]) >= limit["limit"]
        parts.append(Part(f"{limit['where']} {tr(limit['what'])}", used, cap, "ok",
                          tr("한도 도달: 다음 잡 대기") if full else ""))  # fmt: skip
    return places("running-limits", parts) if parts else row("running-limits", "", "", "off")


def queued(user, jobs_data, assoc_data, fraction=NEAR, qos_data=None, cfg=None):
    """The caller's queued and running jobs against each cap Slurm refuses a submission
    at: an association's MaxSubmitJobs (max.jobs.total), per account, and a QoS's
    MaxSubmitJobsPerUser (max.jobs.per.user in QOS_DATA), per QoS; array tasks count one
    each, as Slurm counts them. An account outside CFG's job_accounts (job_account) only
    while the caller has jobs in it. A cluster whose accounting deepops does not write holds
    its caps on the QoS only (one cluster's 200 was shown as no limit, 2026-12-14)."""
    cfg = cfg or {}
    job_accounts = cfg.get("job_accounts", ())
    counts, by_qos = {}, {}
    for job in jobs_data.get("jobs", []):
        if job.get("user_name") != user:
            continue
        state = job.get("job_state") or []
        if any(s in state for s in ("PENDING", "RUNNING", "SUSPENDED", "CONFIGURING")):
            counts[job.get("account", "")] = counts.get(job.get("account", ""), 0) + slurm.job_tasks(job)
            by_qos[job.get("qos", "")] = by_qos.get(job.get("qos", ""), 0) + slurm.job_tasks(job)
    limits, mine = {}, set()
    for a in assoc_data.get("associations", []):
        if a.get("user") != user:
            continue
        mine |= set(a.get("qos") or [])
        if not job_account(a.get("account", ""), job_accounts) and not counts.get(a.get("account", "")):
            continue
        cap = _number(((a.get("max") or {}).get("jobs") or {}).get("total"))
        if cap is not None:
            limits[a.get("account", "")] = min(limits.get(a.get("account", ""), 1 << 62), cap)
    qos_caps = {}
    for q in (qos_data or {}).get("qos", []):
        cap = _number(
            (((q.get("limits") or {}).get("max") or {}).get("jobs") or {}).get("per", {}).get("user")
        )
        if cap is not None and (q.get("name") in mine or by_qos.get(q.get("name"))):
            qos_caps[q["name"]] = cap
    if not limits and not qos_caps:
        return row("queued-jobs", tr("{n}개").format(n=sum(counts.values())), tr("제한 없음"), "ok")
    parts = []
    for name, n, cap in [(a, counts.get(a, 0), limits[a]) for a in sorted(limits, key=order.account)] + [
        (f"QoS {q}", by_qos.get(q, 0), qos_caps[q]) for q in sorted(qos_caps, key=order.qos)
    ]:
        state = "act" if n >= cap else "warn" if n >= fraction * cap else "ok"
        when = {"act": tr("새 잡 제출 거부"), "warn": tr("한도 근접")}.get(state, "")
        parts.append(Part(name, tr("{n}개").format(n=n), tr("{n}개").format(n=cap), state, when))
    return places("queued-jobs", parts)


def container_cache(cfg, prom, now):
    """The cleanup of the container images on each node (cluster_tools.container_gc): its
    terms as the limit, while it runs. Its metrics count stores, not people: nothing of
    the person's to show."""
    from .disk_report import series

    rule = cfg.get("container_cache")
    if not rule:
        return row("container-cache", "", "", "off")
    if prom is None:
        return unknown("container-cache", NO_PROMETHEUS)
    runs = series(prom, "container_storage_gc_last_success_timestamp_seconds", ())
    if not runs:  # never run anywhere: nothing is removed
        return row("container-cache", "", "", "off")
    if now - max(runs.values()) > 2 * DAY:
        return unknown("container-cache", "정리 작업 이틀 넘게 미실행")
    limit = tr("{days}일 미사용 시 삭제, 디스크 {percent:g}% 초과 시 오래된 것부터").format(
        days=rule["unused_days"], percent=rule["max_used_percent"]
    )
    return row("container-cache", "", limit, "ok")


def membership(user, cfg, now, ends=None):
    """The caller's membership end, from the file only they can read (the roster's, as the
    submit holds apply it: held from the day after it ends, submit_holds.ends_holds), or
    from ENDS ({login: {ends, login_expires}}: the cluster bot's own copy of the roster's)."""
    from . import submit_holds

    if ends is not None:
        entry = ends.get(user)
    else:
        directory = cfg.get("ends_dir")
        if not directory:
            return row("membership-end", "", "", "off")
        text = _read(os.path.join(directory, user))
        entry = json.loads(text) if text else None
    if not entry:
        return row("membership-end", tr("종료일 없음"), "", "ok")
    held = submit_holds.ends_holds({user: entry}, now)
    ends = entry["ends"]
    if held:
        return row(
            "membership-end",
            tr("종료일 {day}").format(day=ends),
            "",
            "act",
            tr("새 잡 제출 보류, {day}부터 로그인 차단").format(day=entry["login_expires"]),
        )
    soon = date.fromisoformat(ends) - date.fromtimestamp(now) <= timedelta(days=14)
    return row("membership-end", tr("종료일 {day}").format(day=ends), "", "warn" if soon else "ok",
               tr("{day}부터 새 잡 제출 보류").format(day=dates.day(date.fromisoformat(ends) + timedelta(days=1))))  # fmt: skip


def overview(user, cfg, uid=None, prom=None, load=slurm.load, now=None, here=True, ends=None):
    """[Row] for USER, every rule in order. A source that does not answer makes its rule
    "?", never "ok". HERE: on the host whose login limits count (the bot is not). ENDS:
    the membership ends to read instead of the person's own file (the bot's)."""
    now = time.time() if now is None else now
    load = slurm.once(load)
    out = []
    # The login limits' CPU sample starts first and runs while the other rules read their
    # sources, less this run's own work (login). Measured on the login node itself (its
    # user slice): elsewhere its limit, and the row's check (usage login-node) says where
    # to look.
    sample = None
    if here and cfg.get("login"):
        with contextlib.suppress(OSError):  # login reads the same files, and says so
            sample = login_sample(uid)
    # The rules that read Slurm, each while its part is on: a cluster without Slurm asks none.
    on = {
        "gpu-idle": bool(cfg.get("gpu_idle")),
        "running-limits": queued_on(cfg),
        "queued-jobs": queued_on(cfg),
    }
    jobs, slurm_error = None, ""
    if any(on.values()):
        try:
            jobs = load("jobs_detail")
        except Exception as e:  # noqa: BLE001 - Slurm down: its rules unknown, the others go on
            slurm_error = reason(e)
    for rule_id, fn in (
        ("gpu-idle", lambda: gpu_idle(user, cfg, jobs, prom, now)),
        ("disk", lambda: disk(user, cfg, prom, now)),
        ("scratch-purge", lambda: scratch(user, cfg, prom, now)),
        ("io-heavy", lambda: io(user, cfg, prom)),
        ("login-limits", None),
        ("ssh-rate", lambda: ssh(user, cfg, prom, now)),
        ("container-outside-slurm", lambda: person_alert("container-outside-slurm", user, cfg, prom)),
        ("container-cache", lambda: container_cache(cfg, prom, now)),
        ("tunnel", lambda: person_alert("tunnel", user, cfg, prom)),
        ("gpu-outside-job", lambda: person_alert("gpu-outside-job", user, cfg, prom)),
        ("process-outside-job", lambda: person_alert("process-outside-job", user, cfg, prom)),
        ("login-leftovers", lambda: person_alert("login-leftovers", user, cfg, prom)),
        ("login-load", lambda: person_alert("login-load", user, cfg, prom)),
        ("outbound-connections", lambda: person_alert("outbound-connections", user, cfg, prom)),
        ("gpu-per-node", lambda: person_alert("gpu-per-node", user, cfg, prom)),
        ("unrunnable-job", lambda: person_alert("unrunnable-job", user, cfg, prom)),
        ("running-limits", lambda: running(user, cfg, jobs, load)),
        ("queued-jobs", lambda: queued(user, jobs, load("associations"), near(cfg), load("qos"), cfg)),
        ("membership-end", lambda: membership(user, cfg, now, ends)),
    ):  # fmt: skip
        if rule_id in on and not on[rule_id]:
            out.append(row(rule_id, "", "", "off"))
            continue
        if rule_id in on and jobs is None:
            out.append(unknown(rule_id, slurm_error))
            continue
        if fn is None:
            out.append(None)  # the login limits, once their sample has run
            continue
        out.append(measured(rule_id, fn))
    if here or not cfg.get("login"):
        last = measured("login-limits", lambda: login(user, cfg, uid, start=sample))
    else:
        last = elsewhere(
            "login-limits", login_limits(login_of(user, cfg), cfg.get("login_tmp")), tr("로그인 노드")
        )
    return [last if r is None else r for r in out]


def as_dict(rows):
    return [asdict(r) for r in rows]


# The one state a row says in words, in Slack: its source did not answer.
UNKNOWN_KO = "확인 불가"


def lines(rows):
    """ROWS for Slack (cluster_tools.rich Markdown), a bullet each: the state's mark (a
    warning or what needs acting on; none when nothing does), the rule's name in bold (a
    link to its page in the user docs, _named) and where the person stands, then, a
    level below, the rule's limit and, unless all is
    well, the command that shows more (a state word before every rule
    read as noise). A rule not run here is left out; one measured elsewhere shows its
    limit and where to look (a row that is always unknown told nothing).
    A rule measured at places shows every place a level below, each with its own mark
    (the disk card's way: no mark before a name), the limit once when all share it.
    The cluster bot's /<cluster> usage and Home tab show these, from the rows the CLI
    prints."""
    out = []
    for r in (r for _, found in grouped(rows) for r in found):
        if r.state == "off":
            continue
        if r.parts:
            limits = {p.limit for p in r.parts}
            shared = limits.pop() if len(limits) == 1 else ""
            line = f"- {_named(r)}" + "".join(
                f"\n  - {_place(p, '' if shared else p.limit)}" for p in r.parts
            )
            if shared:
                line += f"\n  - 기준: {shared}"
        else:
            if r.state == "?":
                facts = [UNKNOWN_KO + (f" ({r.when})" if r.when else "")]
            else:
                facts = [x for x in (r.mine, r.when) if x]
            line = f"- {emoji.mark(r.state)}{_named(r)}" + (": " + ", ".join(facts) if facts else "")
            if r.limit:
                line += f"\n  - 기준: {r.limit}"
        if r.state == "elsewhere":
            line += f"\n  - 내 현황: {r.detail['where']}에서 `{r.check}`"
        elif r.state != "ok":
            line += f"\n  - 자세히: `{r.check}`"
        out.append(line)
    return out


def _named(row):
    """ROW's rule by its name in bold, a link to the rule's page in the user docs where
    the site publishes them (doc_link): the one place a message's reader finds what the
    rule is and the command that shows more (no message ends with
    a line naming a command; a DM's header takes no link, so the link is here)."""
    link = doc_link(row.rule)
    return f"**[{row.title}]({link})**" if link else f"**{row.title}**"


def _place(part, limit):
    """A Part as a line of lines(): its mark, name, where the person stands there and
    LIMIT, unless the row says it once."""
    facts = [x for x in (part.mine, part.when, limit and f"기준 {limit}") if x]
    return f"{emoji.mark(part.state)}{part.name}" + (": " + ", ".join(facts) if facts else "")


# The JSON every usage subcommand prints (--json), versioned: a key is only added within a
# schema; one renamed or removed is the next schema. tests/cluster-tools pins the keys.
SCHEMA = 1
JSON_KEYS = ("schema", "command", "user", "at", "status", "rules")
ROW_KEYS = ("rule", "title", "mine", "limit", "state", "when", "check", "detail", "parts")


def exit_status(rows):
    """0 ok, 1 when a rule is at warn or act, 3 when one is unknown and none at risk."""
    if any(r.state in RISKY for r in rows):
        return AT_RISK
    return UNKNOWN if any(r.state == "?" for r in rows) else OK


def document(command, user, rows, now, **figures):
    """The --json object of COMMAND for USER: the schema's keys, then FIGURES."""
    return {"schema": SCHEMA, "command": command, "user": user, "at": int(now),
            "status": exit_status(rows), "rules": as_dict(rows), **figures}  # fmt: skip
