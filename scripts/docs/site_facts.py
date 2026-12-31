#!/usr/bin/env python3
"""The facts the user and admin docs show, from the code and the site config, so no page
types a value its source already holds.

    site_facts.py [--config DIR] --public FILE [--check]

The public file goes to the user docs site, a repository of its own, which is
published: it carries only the keys in PUBLIC (a test holds the generator to it), never
addresses, secrets or the site's own limits. The admin docs (the site config's pages)
read every fact straight from facts(), through scripts/docs/generate.py's fact: blocks.
With --check nothing is written; a file that differs from what would be written is
named and the exit status is 1.

Facts:
  commands  the people's cluster commands (cluster_tools_builtin) and their options,
            read from each command's one definition (cluster_tools.cli Command), worded
            for what the cluster runs (cluster_tools.cli FEATURES: no scratch files where
            it has no scratch space)
  policy    the cluster-wide rules the pages state, each field from the setting POLICY
            names (periods, fractions, the rules on jobs leaving their GPUs idle, how
            people are told, login grace, session QoS, submit holds; the shared data's
            cleanup only where the shared space is on); the pattern of a
            QoS stays private; max_submit_jobs, the cap on a job's queued and running jobs
            every account of slurm_accounting_file sets alike (None when they differ or
            none sets one); running_limits, whether a QoS or an account caps what one
            person's jobs hold at once (None without the file); accounting_known, whether
            deepops writes the accounting at all (slurm_accounting_file): where it does
            not, the caps are Slurm's alone
  messages  how the submit holds' refusals begin (cluster_tools.submit_holds): hold_ended
            (past the membership's end), hold_disk (at a disk hard limit)
  terms     the Korean glossary (scripts/deepops/terms_ko.yml, scripts/deepops/terms.py):
            each entry's one word (titles and sentences alike), the variants refused
            (anywhere, or in titles only), why, and its scope; titles, the title rules (the sentence
            endings a title may not have, the files exempt), so the user docs' own test
            applies the same list
  storage   each measured filesystem's speeds (io_fairness_models, its model): read_bps
            and write_bps (sequential, bytes a second), read_iops and write_iops (random)
  services  what the cluster runs that the pages describe, so none says a service is coming
            or missing, each component where some host runs it (deepops_component_registry):
            dashboard (grafana), how people sign in to it at the web gateway
            (dashboard_login: account, slack; none while it has no address for them), bot
            (cluster_bot: the /<cluster> command),
            job_notices (slurm_enable_job_notices where a person is told: --mail-type is a
            Slack DM to the job's owner), notify (how a person is told of a rule:
            cluster_notify_medium where cluster_person_notices holds, roles/deploy_defaults
            vars, else none: nobody is told, the published policy page is the notice),
            shared_space (slurm_enable_shared_space: shared data and collaboration
            folders), slack (whether people use the cluster's Slack: it means to tell them
            there, cluster_notify_medium slack, or runs the bot; else the workspace is the
            administrators' alone, and no page names it) and the
            dashboards Grafana shows (dashboards: [{uid, title, folder}] of every set in
            grafana_dashboard_sets, read from each src/dashboards file, with its folder's
            title); never an address
  paths     the shared trees people use, each only while its feature is on: scratch
            (scratch_space_root), software (sm_prefix, where lmod runs), shared
            (shared_space_root) and its data folders (shared_space_data)
  login     each person's limits on a login node (cluster_tools_user_slice_limits, the
            slurm-login group's over the others): cpus (CPUQuota), memory_gib
            (MemoryMax), tasks (TasksMax); a limit not set is left out; and private_dirs,
            the directories each login has its own of (login_private_dirs_paths), only
            where login_private_dirs runs
  slurm     KillWait from the slurm.conf template the site renders (Slurm's 30 where
            unset), and what preemption gives a job: the longest GraceTime of a preempted
            QoS as roles/slurm accounting sets it (KillWait where the QoS sets none), and
            the most until SIGKILL (that GraceTime + KillWait);
            ResumeTimeout and HealthCheckInterval (private: the admin docs' timings)
  quota     each counted filesystem with limits (the hosts' disk_quota_filesystems):
            block_hard and its warn level in bytes, inode_hard and its warn level
            (cluster_user_warn_fraction), as roles/disk_quota sets them (its own, or
            block_hard's TiB times disk_quota_inodes_per_tib to two figures, policy's
            inodes_per_tib), and the most an approved exception gives there
            (exception_bytes: policy's quota_exception, disk_quota_exception_bounds);
            policy's quota_increase is the rule of the ones people ask for themselves
            (cluster_quota_increase), {} where the site gives none
  dates     the site's announced dates (config schedule.yml), so a page states each
            once: every name's day, YYYY-MM-DD; only date values pass
  times     the names of the schedule that carry an hour, YYYY-MM-DDTHH:MM (a day and
            hour, or {after: a window}: that window's end as scheduled)
  windows   the schedule's windows, each {start, end} (a maintenance: the hours a notice
            states and roles/maintenance_window carries); plugins/filter/schedule.py reads
            the schedule for the roles too
  events    what the cluster says in a channel at a moment people were told of, each
            name with the channel's role: maintenance (a window's start, extension and
            end, maintenance_window_channel)
  threads   the knobs that size work by the machine a login and a job get
            (user_environment_cpu_knobs): each one's name, kind (threads: a worker's
            share; build: the job's CPUs on the node), value ({n} the number), what reads
            it and its own default; the person's own value wins
  environment
            the users' environment (user_environment over user_environment_defaults,
            roles/user_environment_defaults), each {name, login, job} as the profile.d
            files and the task prolog get it (plugins/filter/user_environment.py); public
            only an entry whose values are paths or URLs. A value derived from other
            settings (SHARED_HF_HUB_CACHE: model_cache_hub) is resolved as Ansible would
  cluster   the nodes (CPUs, memory, GPUs) and partitions (their nodes, time limit) the
            site's slurm.conf template lists (private; plugins/filter/slurm_conf.py)
  partitions
            the partitions people see (hidden ones left out), each {name, default,
            max_time_seconds, tier, nodes (a count), gpus (the most a node has),
            gpu_types, cpus and memory_mb (the most a node declares, as slurm.conf
            counts them: CPUs are hardware threads), preemptible, qos (AllowQos; [] any)}, from the site's slurm.conf (public;
            blocks.py partitions:table)
  qos       the QoS people's jobs run on (the accounting file's, in slurm_qos_shown, each a partition's
            AllowQos or an account's names; a partition's own QOS= left out), each {name,
            partitions, kinds (the kinds of job it takes, "cpu" without GPUs and "gpu", where the
            accounting file says them; None: any), sessions (a GPU session of srun or salloc
            may name it: interactive_gpu_qos), tier (1 the lowest priority), preempt, times (the longest --time by
            partition: [{partitions, seconds (None: no limit)}], those of one figure together),
            max_cpus_per_person, own (granted to people one by one, on no account),
            shares_license ([] or the QoS whose jobs count against one license with it),
            running_per_person (that license's limit a person), by_time (where the
            submit policy's time_qos picks it: {max_seconds (None: open), first}),
            gpu_default (the submit policy's gpu_partition_qos), shared (jobs with and
            without GPUs both run on it: time_qos names a QoS a partition with GPUs takes)
            and cpus_of_cpu_jobs (max_cpus_per_person counts CPU-only jobs alone, the
            policy's cpu_job_license)} (blocks.py qos:table);
            a site's own guard rules may keep it private, as the partitions
  tiers     what a job of each kind ("cpu" without GPUs, "gpu") gets on each QoS that accounts
            list, without naming a partition or a GPU type: {"cpu": [...], "gpu": [...]}, by
            priority, each {name, default (a job that names no QoS), max_seconds (None: no
            limit), max_cpus_per_person, team_gpus (each team has its own GPU limit there),
            sessions, preempts and preempted_by (the tiers whose jobs of that kind it preempts
            and is preempted by)} (blocks.py qos:kinds)
  names     the names the cluster goes by (cluster_tools.site.names, from cluster_info's
            name and title): name (the system ID), title, title_ko and guide (the user
            docs' title, their zensical.toml site_name)
  chat      the Slack channels by purpose (slack_channels, {role: name}) and the
            administrators' group handle (slack_admin_group): names people see in Slack
            anyway; the group's ID stays private. Only where people use the cluster's
            Slack (services.slack). Elsewhere kept alone: the purposes of the channels the
            cluster bot keeps for the administrators, for their guides (scripts/docs/site/guides), never
            a name. reports, report_titles and events are given in both cases (a page may
            use them in the first alone, blocks.off)
  bot       the cluster bot's slash command (cluster_bot_command) and the subcommands it
            offers here (no collaboration folders or shared data without the shared
            space) with their Korean help, in order (cluster_bot.commands SUBCOMMANDS);
            only where the bot serves people (cluster_bot_serves people)
  reports   when the status channel's reports run (systemd OnCalendar):
            usage (slurm_usage_report_schedule), weekly, monthly, disk
  report_titles
            each of those reports' message title, by the same names, as the code titles
            it (cluster_tools.cards.status_title)
  schedules when the cluster's other timers that people meet run (OnCalendar), each only
            where it runs: scratch_purge (scratch_space_purge_on_calendar: the purge list
            and cleanup)
  quotas    each host's disk_quota_filesystems and disk_quota_inodes_per_tib (private)

A site value set in the config overrides a role default. A template is rendered (Jinja,
over the settings already known, until nothing more resolves); one that needs what only
a host knows (groups, facts, an Ansible filter) is left out.
"""

import collections
import copy
import functools
import importlib
import importlib.util
import itertools
import json
import re
import os
import sys
import tomllib
from pathlib import Path

import jinja2
import jinja2.meta
import jinja2.nativetypes

ROOT = Path(__file__).resolve().parents[2]
# The repository's ansible.cfg, wherever this runs from, read as ansible is imported: it
# keeps group names such as slurm-node as written (force_valid_group_names).
os.environ.setdefault("ANSIBLE_CONFIG", str(ROOT / "ansible.cfg"))
from ansible.plugins.filter.core import combine as ansible_combine  # noqa: E402

sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
sys.path.insert(0, str(ROOT / "plugins/module_utils"))
import cli  # noqa: E402
from deepops_bool import to_bool  # noqa: E402
from deepops_machines import machines  # noqa: E402
import terms  # noqa: E402
from cluster_tools import cards, disk_quota, pools, ssh_rate, submit_holds  # noqa: E402
from cluster_tools import (  # noqa: E402
    cli as tools_cli,
    qos as cluster_qos,
    site as cluster_site,
    slurm as cluster_slurm,
    vocab,
)
from repo_files import tracked  # noqa: E402
import settings as config_dir  # noqa: E402  (the config's files as Ansible reads them)
import yaml_load  # noqa: E402
import slurm_accounting_spec as accounting  # noqa: E402  (plugins/module_utils)


def _filter(name):
    """A filter plugin's module, loaded from its file: plugins/filter on sys.path would
    shadow other modules of the same name (tests/python-rules/test_filter_path), and
    sys.path is put back as it was in case a filter changed it."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "plugins/filter" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    path = list(sys.path)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = path
    return module


# The one function each reader of the users' environment, and of the cluster, uses.
_user_env = _filter("user_environment")
_slurm_conf = _filter("slurm_conf")
_accounts = _filter("accounts")

# The submit policy's switches (slurm_job_submit_policy, roles/slurm's job_submit.lua),
# each a policy fact of its name: what the job rules on the user pages say holds.
SUBMIT_RULES = (
    "strict_gpu_type",
    "force_gpu_partition",
    "force_cpu_partition",
    "gpu_jobs_use_defaults",
    "cpu_jobs_use_default_memory",
    "gpu_nodes_shared",
    "gpu_nodes_gpu_only",
)

# The only top-level keys the public file may carry, and under commands and policy the
# only fields: what a user may read on a public site.
PUBLIC = {
    "commands": {"summary", "summary_ko", "usage", "options", "subcommands"},
    "policy": {
        "stale_days",
        "grace_days",
        "warn_fraction",
        "inodes_per_tib",
        "quota_exception",
        "quota_increase",
        "idle_hours",
        "actions_days",
        "leave_grace_days",
        "shared_stale_days",
        "shared_grace_days",
        "session_qos",
        "submit_holds",
        "submit_holds_disk",
        "ports_closed",
        "max_submit_jobs",
        "running_limits",
        "accounting_known",
        "gpus_per_node",
        "gpus_by_partition",
        "gpu_type_defaulted",
        "interactive_jobs",
        "max_cpus_per_gpu",
        "cpu_jobs_on_gpu_nodes",
        *SUBMIT_RULES,
    },
    "login": {"cpus", "memory_gib", "tasks", "by_role", "private_dirs", "private_dirs_window", "tmp"},
    "services": {
        "dashboard",
        "dashboard_login",
        "bot",
        "job_notices",
        "notify",
        "shared_space",
        "slack",
        "folders_weighed",
        "dashboards",
    },
    "paths": {"scratch", "software", "shared", "shared_data"},
    "slurm": {
        "clusters",
        "kill_wait_seconds",
        "preempt_grace_seconds",
        "sigkill_after_seconds",
        "preempt_user_signal",
        "default_time_seconds",
        "max_time_seconds",
    },
    "dates": None,  # any name the site's schedule gives, its value a date
    "times": None,  # those with an hour
    "windows": None,  # those that are windows, each {start, end}
    "events": {"maintenance"},
    "quota": None,  # each limited filesystem, its fields QUOTA_FIELDS
    "environment": {"name", "login", "job"},  # only entries whose values are paths or URLs
    "threads": {"variables"},
    "names": {"name", "title", "title_ko", "guide"},
    "partitions": {
        "name",
        "default",
        "max_time_seconds",
        "tier",
        "nodes",
        "gpus",
        "gpu_types",
        "cpus",
        "memory_mb",
        "preemptible",
        "qos",
    },  # each
    "qos": {
        "name",
        "partitions",
        "tier",
        "preempt",
        "times",
        "max_cpus_per_person",
        "own",
        "shares_license",
        "kinds",
        "sessions",
        "running_per_person",
        "by_time",
        "gpu_default",
        "shared",
        "cpus_of_cpu_jobs",
    },  # each
    "tiers": {"cpu", "gpu"},
    "chat": {"channels", "admin_group", "kept"},
    "bot": {"command", "subcommands"},
    "reports": {"usage", "weekly", "monthly", "disk"},
    "report_titles": {"usage", "weekly", "monthly", "disk"},
    "schedules": {"scratch_purge"},
    "messages": {"hold_ended", "hold_disk", "ssh_rate"},
    "storage": None,  # each measured mount, its fields STORAGE_FIELDS
    "terms": {"use", "not", "title_not", "why", "scope", "id", "code"},  # every glossary entry
    "titles": {"endings", "exempt"},  # the glossary's title rules
    "rules": {
        "id",
        "title",
        "title_en",
        "action",
        "check",
        "anchor",
        "active",
        "values",
        "alert",
        "after_seconds",
        "admins_after_seconds",
        "admins_alerts",
    },  # cluster_tools.rules, each
}
STORAGE_FIELDS = {
    "read_bps": "rbps",
    "write_bps": "wbps",
    "read_iops": "rrandiops",
    "write_iops": "wrandiops",
}
REPORTS = {
    "usage": "slurm_usage_report_schedule",
    "weekly": "slurm_usage_report_weekly_schedule",
    "monthly": "slurm_usage_report_monthly_schedule",
    "disk": "slurm_usage_report_disk_schedule",
}
SCHEDULES = {"scratch_purge": "scratch_space_purge_on_calendar"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
# The channels' roles (slack_channels' keys): what an event's channel may be.
CHANNEL_ROLES = ("status", "admin", "help", "announce")
QUOTA_FIELDS = {"block_hard_bytes", "block_warn_bytes", "inode_hard", "inode_warn", "exception_bytes"}
POLICY = {
    "stale_days": "cluster_user_stale_days",
    "grace_days": "cluster_user_grace_days",
    "warn_fraction": "cluster_user_warn_fraction",
    "inodes_per_tib": "disk_quota_inodes_per_tib",  # the files a TiB of a limit allows
    "quota_exception": "disk_quota_exception_bounds",  # {factor, days, people, per_team}
    # The rule on jobs leaving their GPUs idle (roles/slurm_usage_report): idle after
    # idle_hours, cancelled then where cluster_cancel_idle_gpus is enforce (the register).
    "idle_hours": "slurm_usage_report_idle_hours",
    # The days of a person's automatic actions a login and `usage actions` show
    # (cluster_tools.actions), where the usage report keeps them.
    "actions_days": "cluster_user_actions_days",
    "leave_grace_days": "people_leave_grace_days",
    # The shared data's unused time (roles/shared_space): an entry no one read for
    # shared_stale_days is told to the administrators, and on a cleanup set to enforce
    # announced to its requester and removed shared_grace_days after.
    "shared_stale_days": "shared_space_data_stale_days",
    "shared_grace_days": "shared_space_data_grace_days",
    "submit_holds": "slurm_enable_submit_holds",  # past a membership's end, no submitting
    "submit_holds_disk": "submit_holds_disk",  # a person at a disk hard limit cannot submit
}


def _yaml(path):
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        return {}
    return copy.deepcopy(_parsed(text))  # a copy: a caller may change what it gets


def site_vars(config, sub, *names):
    """What the files Ansible reads for NAMES, groups (SUB "group_vars") or hosts
    ("host_vars"), set, a later one over the others; {} without a CONFIG."""
    out = {}
    for name in names if config else ():
        for path in config_dir.entity_files(config, sub, name):
            out.update(_yaml(path))
    return out


@functools.cache
def _inventory(config):
    """CONFIG's inventory and vars files as Ansible reads them (settings.Config): each
    host's groups in Ansible's order."""
    return config_dir.Config(config_dir.site_tree(config))


def host_settings(config, host):
    """HOST's own settings, beyond the cluster-wide ones settings() reads (GROUPS), as
    Ansible stacks them: the inventory file's vars of its other groups, then their
    group_vars, then its own inventory vars and host_vars. A node's line and gres.conf
    lines may be its hardware group's (group_vars/<group>) rather than its own."""
    if not config:
        return {}
    inv = _inventory(config)
    groups = [g for g in inv.hosts.get(host, []) if g not in GROUPS]
    out = {}
    for group in groups:
        out.update(inv.inv_group_vars.get(group, {}))
    for group in groups:
        out.update(site_vars(config, "group_vars", group))
    out.update(inv.inv_host_vars.get(host, {}))
    out.update(site_vars(config, "host_vars", host))
    return out


def _hosts(config):
    """The hosts CONFIG names: its inventory's and those it has host_vars for, as every list
    has them."""
    if not config:
        return []
    inventory = _inventory(config)
    return sorted(set(inventory.hosts) | set(_entities(config, "host_vars")), key=inventory.host_key)


def _entities(config, sub):
    """The groups or hosts CONFIG has vars files for, sorted."""
    return sorted(set(config_dir.entity_files(config, sub).values())) if config else []


@functools.cache
def _parsed(text):
    """TEXT's YAML, parsed once: every settings() reads all the role defaults again."""
    return yaml_load.load_config(text) or {}


def _literal(value):
    """VALUE unless it is a template (left to Ansible) or vaulted (None)."""
    if value is None or (isinstance(value, str) and "{{" in value):
        return None
    return value


# The kinds of cluster, under all, in Ansible's order for groups of one depth (by name, the
# later over the earlier): a host of both has slurm-cluster's value where both set one.
GROUPS = ("all", "server-cluster", "slurm-cluster")


# The settings derived for every role (roles/deploy_defaults/vars/main.yml) that the
# docs read: cluster_person_notices, whom the cluster tells (slurm_enable_job_notices and
# the notify fact follow it).
DERIVED = ("cluster_person_notices",)
# A vaulted secret's stand-in: set, its value never read.
VAULTED = "(vaulted)"


def settings(config, group=None):
    """Every setting the role defaults and the site's group_vars of all and
    slurm-cluster give (and GROUP's, a narrower group's, last), the
    site's over the defaults: the literal ones, and each template string that renders
    from them (repeated while one more does)."""
    out = {}
    for defaults in tracked("roles/*/defaults/main.yml"):
        for key, value in _yaml(defaults).items():
            out.setdefault(key, value)
    out.update(site_vars(config, "group_vars", *GROUPS, *([group] if group else [])))
    known = {k: v for k, v in out.items() if _literal(v) is not None}
    # The bot token says only whether it is set, and a vaulted one is.
    if out.get("slack_bot_token", "") is None:
        known["slack_bot_token"] = VAULTED
    pending = {k: v for k, v in out.items() if k not in known and isinstance(v, str)}
    # What follows from the settings and every role reads (roles/deploy_defaults vars):
    # whether a person is told of anything, which the switches' defaults follow.
    derived = _yaml(ROOT / "roles/deploy_defaults/vars/main.yml")
    pending.update({k: derived[k] for k in DERIVED})
    # Each round renders again only what reads a name the last round resolved: the rest
    # would render as it did, over the same values of the names it reads.
    tried = pending
    while tried:
        done = {k: r for k, r in ((k, _render(v, known)) for k, v in tried.items()) if r is not None}
        known.update(done)
        pending = {k: v for k, v in pending.items() if k not in done}
        tried = {k: v for k, v in pending.items() if not _reads(v).isdisjoint(done)}
    return known


# Ansible's templating as far as the settings alone go: an undefined name, or a filter or
# test only Ansible has, leaves the template unresolved. Native, as Ansible's: "{{ days }}"
# over an integer is that integer, not its text.
_JINJA = jinja2.nativetypes.NativeEnvironment(undefined=jinja2.StrictUndefined, autoescape=False)  # noqa: S701


# The role defaults use it everywhere (slurm_health_check_program: "... if slurm_install_nhc
# | bool ..."): without it every value that follows from one stays unresolved.
_JINJA.filters["bool"] = to_bool  # Ansible's (plugins/module_utils/deepops_bool.py)
# Ansible's own, for the mappings a site completes.
_JINJA.filters["combine"] = ansible_combine
_JINJA.filters["product"] = itertools.product
# The system accounts with the site's numbers (roles/system_accounts), the plugin's.
_JINJA.filters["with_site_numbers"] = _accounts.with_site_numbers
# The web gateway's URL formula (roles/web_gateway_defaults web_gateway_url), the plugin's.
_JINJA.filters["web_url"] = _filter("web_gateway").web_url


@functools.cache
def _template(text):
    """TEXT compiled once, or None when Jinja cannot compile it (a filter or test only
    Ansible has): settings() renders the same defaults on every call, and a template
    that failed was compiled again at each, most of the docs tests' time."""
    try:
        return _JINJA.from_string(text)
    except jinja2.TemplateError:
        return None


@functools.cache
def _reads(text):
    """The names TEXT reads (none when Jinja cannot parse it: it never renders)."""
    try:
        return frozenset(jinja2.meta.find_undeclared_variables(_JINJA.parse(text)))
    except jinja2.TemplateError:
        return frozenset()


def _render(text, values):
    """TEXT rendered over VALUES, or None when it needs anything they lack."""
    template = _template(text)
    if template is None:
        return None
    try:
        # Of the thousands of settings, those it reads: each render copies what it is given.
        out = template.render({name: values[name] for name in _reads(text) if name in values})
        # A lone undefined name renders as itself natively instead of raising.
        return None if isinstance(out, jinja2.Undefined) else out
    except (jinja2.TemplateError, TypeError, ValueError, AttributeError):
        return None


def resolved(name, raw, _seen=frozenset()):
    """RAW[NAME] as Ansible renders it over the other values of RAW (one host's settings,
    scripts/deepops/settings.py), rendering only the names it uses; None when it is unset,
    vaulted, or needs what only a host knows. Strings inside lists and dicts too."""
    if name not in raw or name in _seen:
        return None
    seen = _seen | {name}

    def one(value):
        if isinstance(value, dict):
            out = {k: one(v) for k, v in value.items()}
            return None if any(out[k] is None and value[k] is not None for k in value) else out
        if isinstance(value, list):
            out = [one(v) for v in value]
            return None if any(o is None and v is not None for o, v in zip(out, value)) else out
        if not isinstance(value, str):
            return value if value is None or isinstance(value, (bool, int, float)) else None
        if "{{" not in value and "{%" not in value:
            return value
        try:
            used = jinja2.meta.find_undeclared_variables(_JINJA.parse(value))
        except jinja2.TemplateError:
            return None
        values = {}
        for n in used:
            v = resolved(n, raw, seen)
            if v is None:
                return None
            values[n] = v
        return _render(value, values)

    return one(raw[name])


def _resolve(value, settings_):
    """VALUE rendered over the settings; None when a template stays (Ansible's to
    resolve). Dicts are resolved field by field."""
    if isinstance(value, dict):
        out = {k: _resolve(v, settings_) for k, v in value.items()}
        return None if any(v is None and value[k] is not None for k, v in out.items()) else out
    if not isinstance(value, str) or ("{{" not in value and "{%" not in value):
        return value
    return _render(value, settings_)


def environment(config):
    """[{name, login, job}] from user_environment over user_environment_defaults, as
    the filter gives the hosts; an entry whose value stays a template is left out."""
    raw = {}
    for defaults in tracked("roles/*/defaults/main.yml"):
        data = _yaml(defaults)
        for key in ("user_environment_defaults", "user_environment"):
            if key in data:
                raw.setdefault(key, data[key])
    every = {**raw, **site_vars(config, "group_vars", *GROUPS)}
    literal = settings(config)
    resolved = {}
    for key in ("user_environment_defaults", "user_environment"):
        resolved[key] = {}
        for name, value in (every.get(key) or {}).items():
            value = _resolve(value, literal)
            if value is not None or (every.get(key) or {}).get(name) is None:
                resolved[key][name] = value
    return _user_env.user_environment(resolved["user_environment_defaults"], resolved["user_environment"])


def _path_or_url(value):
    return value == "" or value.startswith(("/", "~/")) or "://" in value


def inventory_groups(config):
    """{group: [host, ...]} of CONFIG's inventory file, every group's children included;
    None where there is none or it names no host (config.example's, a test's config)."""
    path = Path(config) / "inventory" if config else None
    if path is None or not path.is_file():
        return None
    from ansible.inventory.manager import InventoryManager
    from ansible.parsing.dataloader import DataLoader

    groups = InventoryManager(loader=DataLoader(), sources=[str(path)]).get_groups_dict()
    return groups if any(groups.values()) else None


def has_login_nodes(config):
    """Whether CONFIG's cluster has a login node (roles/slurm_paths is_login_node: a host of
    slurm-login that is not of slurm-node); true where the inventory is unknown (config.example's,
    a test's config). A cluster whose every host runs jobs (standalone servers, each its own
    Slurm cluster) gives no one a login node's limits."""
    groups = inventory_groups(config)
    if groups is None:
        return True
    return bool(set(groups.get("slurm-login") or ()) - set(groups.get("slurm-node") or ()))


# The login node of a cluster given without an inventory (rules_active), a host of no settings.
LOGIN_HOST = "login"


def io_logins_ended(config):
    """Does the I/O rule end processes on a host people log in to? It does on its own host
    alone (slurm_usage_report's io_login_host, the slurm-metric host); true where the
    inventory is unknown."""
    groups = inventory_groups(config)
    if groups is None or not groups.get("slurm-login"):
        return True
    return bool(set(groups["slurm-login"]) & set(groups.get("slurm-metric") or ()))


def rules_active(config):
    """{rule id: bool}: whether this cluster runs each rule on some of its hosts, the
    role's own gates (roles/cluster_tools/vars/main.yml _cluster_tools_usage_active) over
    the settings of the cluster and of each narrower group (the login nodes' limits are
    theirs): what empties a rule's part of the rules file, so usage says off there. A
    rule's enforcer counts as installed (_cluster_tools_enforcers) where a rule of its
    component is on for a group with hosts (deepops_component_registry, the config's
    inventory); without an inventory every group counts as having one."""
    role = _yaml(ROOT / "roles/cluster_tools/vars/main.yml")
    gates = role.get("_cluster_tools_usage_active", {})
    registry = _yaml(ROOT / "roles/deploy_defaults/vars/main.yml").get("deepops_component_registry", {})
    env = jinja2.nativetypes.NativeEnvironment(undefined=jinja2.StrictUndefined, autoescape=False)  # noqa: S701
    # What the gates use of Ansible: bool (a native value or a word), extract, machines, the
    # rules' switches (enforcement_mode) and the roster's filter, over the site's roster and
    # its hosts' own vars (host_settings; one host more without any, as every host without
    # a file has the role defaults); the components' map as far as the settings go (one
    # host, "", wherever a switch is on).
    env.filters["bool"] = to_bool
    env.filters["extract"] = lambda item, container: container[item]
    env.filters["people_disk_limited"] = _filter("people").people_disk_limited
    env.filters["machines"] = _filter("machines").machines
    env.filters["enforcement_mode"] = _filter("enforcement").enforcement_mode

    # Whether any host has it: which Slurm cluster's first host (clusters) does not matter.
    def component_hosts(_registry, _groups, component, clusters=None):
        rules = registry[component].get("rules") or []
        switches = [rule.get("switch", True) for rule in rules if groups_[rule["group"]]]
        on = any(to_bool(env.from_string(str(s)).render(current)) for s in switches)
        return [""] if on else []

    env.filters["component_hosts"] = component_hosts
    hosts = {h: host_settings(config, h) for h in _hosts(config)}
    hosts[""] = {}
    groups_ = inventory_groups(config)
    if groups_ is None:
        # Not the node images' group: a host of it is no machine (deepops_machines).
        named = {rule["group"] for c in registry.values() for rule in c.get("rules") or []}
        groups_ = {name: [""] for name in named - {_filter("machines").IMAGES}}
        # Its login nodes apart from its computing nodes, as config.example draws a cluster:
        # the computing nodes are jobs-only (node_user_policy_jobs_only).
        if "slurm-login" in groups_:
            groups_["slurm-login"] = [LOGIN_HOST]
            hosts[LOGIN_HOST] = {}
    groups_ = collections.defaultdict(list, {**groups_, "all": list(hosts)})
    inventory = {
        "people": (_yaml(Path(config) / "people.yml").get("people") or {}) if config else {},
        "groups": groups_,
        "hostvars": hosts,
    }
    others = [g for g in _entities(config, "group_vars") if g not in GROUPS]
    login_nodes = has_login_nodes(config)
    out = dict.fromkeys(gates, False)
    for group in [None, *others]:
        s = current = {**settings(config, group), **inventory, "deepops_component_registry": registry}
        s["_cluster_tools_job_nodes"] = env.from_string(role["_cluster_tools_job_nodes"]).render(s)
        s["slurm_jobs_only_hosts"] = env.from_string(
            _yaml(ROOT / "roles/deploy_defaults/defaults/main.yml")["slurm_jobs_only_hosts"]
        ).render(s)
        s["_cluster_tools_gpu_counts"] = env.from_string(role["_cluster_tools_gpu_counts"]).render(s)
        s["_cluster_tools_slice_limits"] = slice_limits(s, group == "slurm-login" and login_nodes)
        s["_cluster_tools_enforcers"] = {name: env.from_string(value).render(s)
                                         for name, value in role.get("_cluster_tools_enforcers", {}).items()}  # fmt: skip
        shared = _yaml(ROOT / "roles/cluster_tools_lib/vars/main.yml")["cluster_tools_lib_io_share"]
        s["cluster_tools_lib_io_share"] = env.from_string(shared).render(s)
        for rule, gate in gates.items():
            try:
                value = gate if isinstance(gate, bool) else env.from_string(gate).render(s)
            except (jinja2.TemplateError, TypeError, ValueError):
                value = None
            if not isinstance(value, bool):
                where = group or "the cluster"
                raise SystemExit(f"site_facts: the usage gate of {rule} does not render ({where})")
            out[rule] = out[rule] or value
    return out


def _seconds(span):
    """A rule file's duration ("15m", "1d", "1h30m", "500ms"; none: 0) in seconds, as
    Prometheus reads it (plugins/filter/alertmanager.py duration, the one reading);
    anything else is refused."""
    if span in (None, ""):
        return 0
    try:
        return _filter("alertmanager").duration(span)
    except ValueError:
        raise SystemExit(f"site_facts: {span!r} is not a Prometheus duration") from None


def alert_rules():
    """Every alert of the rule files (roles/prometheus/files/rules), as written."""
    out = []
    for path in tracked("roles/prometheus/files/rules", root=ROOT):
        for group in _yaml(path).get("groups") or []:
            out += [rule for rule in group.get("rules") or [] if "alert" in rule]
    return out


def person_alerts(alerts=None):
    """{rule id: {alert, after_seconds, admins_after_seconds, admins_alerts}} of the
    rules an alert enforces by naming the person: the alert of the rule files that says
    it is that rule's (its user_rule, a label or set in its expression, as
    cluster_tools.person_alerts reads it) and how long its condition holds before it
    fires (its `for`), the time after which the person is told.

    What the administrators hear is the rule files' too. Their alert of the same matter
    names the person's in its person_alert annotation, the one place the two are paired.
    One that reads the person's alert firing (ALERTS{alertname="..."}) passes that very
    alert on: admins_after_seconds is its `for`, 0 where the person's alert is not class
    user (roles/alertmanager sends class user nowhere, anything else to the
    administrators at once), none where nothing passes it on. One with a condition of
    its own is listed in admins_alerts ([{alert, after_seconds}], by name): it can fire
    without the person's and the person's without it. An alert added to a rule file with
    the annotation is in the docs' data with no other edit. Of several alerts of one rule
    (a tunnel program that runs, and a try that was refused) the one that holds longest
    speaks for it: the person is told by then. ALERTS: the alerts to read (alert_rules()
    by default)."""
    alerts = alert_rules() if alerts is None else alerts

    def class_user(rule):
        return (rule.get("labels") or {}).get("class") == "user"

    def theirs(name):
        """The administrators' alerts of the person's alert NAME: (passing it on, their own)."""
        reads = re.compile(r'ALERTS\{[^}]*alertname="%s"' % re.escape(name))
        named = [r for r in alerts if (r.get("annotations") or {}).get("person_alert") == name]
        return (
            [r for r in named if reads.search(r.get("expr", ""))],
            [r for r in named if not reads.search(r.get("expr", ""))],
        )

    out = {}
    for rule in alerts:
        expr, label = rule.get("expr", ""), (rule.get("labels") or {}).get("user_rule")
        # A rule named in the expression carries its class there too, in the same branch.
        named = {i: bool(re.search(r'"class", "user", "", ""\),\s*"user_rule", "%s"' % re.escape(i), expr))
                 for i in re.findall(r'"user_rule", "([a-z-]+)"', expr)}  # fmt: skip
        if label:
            named[label] = class_user(rule)
        passing, own = theirs(rule["alert"])
        later = min((_seconds(r.get("for")) for r in passing), default=None)
        for rule_id, private in named.items():
            if rule_id in out and out[rule_id]["after_seconds"] >= _seconds(rule.get("for")):
                continue
            out[rule_id] = {
                "alert": rule["alert"],
                "after_seconds": _seconds(rule.get("for")),
                "admins_after_seconds": later if private else 0,
                "admins_alerts": sorted(
                    ({"alert": r["alert"], "after_seconds": _seconds(r.get("for"))} for r in own),
                    key=lambda a: a["alert"],
                ),
            }
    return out


def rules_table(settings_, config=None, active=None):
    """[{id, title, title_en, action, check, anchor, active, values}] of every rule that
    warns, limits or cancels (cluster_tools.rules RULES, in order): what usage and the
    bot show, and the docs' rules table. title_en: the title usage shows in the terminal
    (cluster_tools.i18n). active: whether this cluster runs it
    (rules_active, CONFIG's). values: each of the rule's
    settings this site resolves to a plain number, word or switch (a mapping, a site's
    own limits per filesystem, stays out), and the figures its texts state that no one
    setting holds (registry.figures). Nothing is told again while it lasts
    (cluster_tools.notices), so no rule has a repeat. One an alert enforces says its alert, the time after which the
    person is told, the time after which the administrators are told of it and the
    administrators' own alerts of the same matter (person_alerts), each with what it is
    about and what reaches the person alone (cluster_tools.person_alerts ADMINS). Where
    nobody is told (cluster_person_notices false: cluster_notify_medium none, or no bot
    token) no action is a notice (registry.action): the published
    page is the notice."""
    import cluster_tools.i18n as i18n
    import cluster_tools.notices as notices
    import cluster_tools.person_alerts as told
    import cluster_tools.rules as registry

    active = active or rules_active(config)
    alerts = person_alerts()
    for found in alerts.values():
        found["admins_alerts"] = [{**a, **told.admins_words(a["alert"])} for a in found["admins_alerts"]]
    medium = (
        (settings_.get("cluster_notify_medium") or notices.SLACK)
        if settings_.get("cluster_person_notices")
        else notices.NONE
    )

    return [
        {"id": r.id, "title": r.title, "title_en": i18n.EN.get(r.title, r.title), "action": registry.action(r, medium),
         "check": r.check, "anchor": r.anchor,
         "active": active[r.id], **alerts.get(r.id, {}),
         "values": {**{n: settings_[n] for n in r.settings
                       if isinstance(settings_.get(n), (int, float, str, bool)) and settings_.get(n) != ""},
                    **registry.figures(r.id, settings_),
                    **({"io_logins_ended": io_logins_ended(config)} if r.id == "io-heavy" and config else {})}}
        for r in registry.RULES
    ]  # fmt: skip


def _command(cmd, here=None):
    """HERE: this cluster's own option defaults for CMD (cluster_tools_command_defaults)."""
    here = here or {}

    def default(o):
        if getattr(o, "fallback", None) is None:
            return {}
        return {"default": here.get(cmd.dest_of(o), o.fallback)}

    return {
        "summary": cmd.summary,
        "summary_ko": cmd.summary_ko,
        "usage": cmd.usage,
        "options": [
            {"flags": list(o.flags), "metavar": o.metavar or "", "help": o.help, **default(o)}
            for o in cmd.options
            if not getattr(o, "positional", False)
        ],
    }


def commands(names, defaults=None):
    """{command: {summary, summary_ko, usage, options: [{flags, metavar, help[, default]}]}}
    from each command's definition (cluster_tools.<module>.COMMAND), and for a command of
    subcommands (usage, its GROUP) subcommands: [{name, the same}] in order. An option a
    cluster may set the default of carries it: DEFAULTS' (cluster_tools_command_defaults),
    else the option's own."""
    out = {}
    for name in names:
        module = importlib.import_module(f"cluster_tools.{name.replace('-', '_')}")
        out[name] = _command(module.COMMAND, (defaults or {}).get(name))
        group = getattr(module, "GROUP", None)
        if group:
            out[name]["subcommands"] = [{"name": sub, **_command(c)} for sub, c in group.commands()[1:]]
    return out


ROLE_SLURM_CONF = ROOT / "roles/slurm/templates/etc/slurm/slurm.conf"


def _slurm_conf_path(config):
    site = Path(config) / "files/slurm/slurm.conf" if config else None
    return site if site and site.exists() else ROLE_SLURM_CONF


def cluster(config):
    """{nodes: [{name, cpus, memory_mb, gres}], partitions: [{name, nodes, max_time}]}:
    from the literal NodeName and PartitionName lines of the site's own slurm.conf
    template while it has one (config/files/slurm/slurm.conf), else from the settings
    roles/slurm renders (slurm_cluster): the inventory's slurm-node hosts, each with its
    own settings (host_settings) over the cluster's, and slurm_partitions. Nothing is measured
    here, so a node shows the CPUs and memory its settings declare. The partitions are those
    that take jobs (_closed_partitions), in the site's order (in_pool_order)."""
    if not config:
        return {"nodes": [], "partitions": [], "gpu_order": []}
    site = Path(config) / "files/slurm/slurm.conf"
    group = settings(config)
    if site.exists():
        found = _slurm_conf.slurm_conf_cluster(site.read_text())
    else:
        nodes = _inventory(config).group_hosts.get("slurm-node", [])
        hosts = {name: {**group, **host_settings(config, name)} for name in nodes}
        found = _slurm_conf.slurm_cluster(
            hosts, nodes, group.get("slurm_partitions") or [], partition_layer(group),
            bool(group.get("slurm_manage_gpus", True)),
        )  # fmt: skip
    closed = _closed_partitions(config)
    found["partitions"] = [p for p in found["partitions"] if p["name"] not in closed]
    policy = policy_values(config, group)
    return in_pool_order(found, group.get("slurm_pool_order"), _inventory(config).in_order, policy)


def policy_values(config, group):
    """The submit policy (slurm_submit_policy) of GROUP, the settings. A site may take the
    partitions of each GPU type from what each node says of itself (slurm_gres): then those of
    every node."""
    policy = group.get("slurm_submit_policy") or {}
    if not isinstance(policy.get("gpu_partitions"), str):
        return policy
    found = {}
    for name in _inventory(config).group_hosts.get("slurm-node", []):
        here = _resolve(policy["gpu_partitions"], {**group, **host_settings(config, name)})
        if not isinstance(here, dict):
            raise SystemExit(f"slurm_job_submit_policy gpu_partitions: a template stays ({name})")
        found.update(here)
    return {**policy, "gpu_partitions": found}


def in_pool_order(found, order, listed_hosts, policy):
    """FOUND (cluster()'s nodes and partitions) with its partitions in the site's ORDER
    (slurm_pool_order), as the commands list them (cluster_tools.pools), and gpu_order, its
    GPU types in it; POLICY is slurm_submit_policy (pools.without_gpus). A NodeName may be a host list, a partition's Nodes ALL."""
    types = {h: pools.typed(n["gres"]) for n in found["nodes"] for h in cluster_slurm.hostnames(n["name"])}
    hosts = sorted(types, key=lambda h: cluster_site.order_key(h, listed_hosts))

    def on(p):
        listed = hosts if str(p["nodes"]).upper() == "ALL" else cluster_slurm.hostnames(str(p["nodes"]))
        return [h for h in listed if h in types]

    order = order or pools.ORDERS[0]
    named = {p["name"]: on(p) for p in found["partitions"]}
    shown = pools.ordered(named, types, order, hosts.index, pools.without_gpus(policy))
    return {
        **found,
        "partitions": sorted(found["partitions"], key=lambda p: shown.index(p["name"])),
        "gpu_order": pools.gpu_types(types, order, hosts.index),
    }


def names(s):
    """The cluster's names (cluster_tools.site.names) from cluster_info; {} where it names
    itself nowhere. A name off the scheme fails here as in config_lint's cluster-names."""
    info = s.get("cluster_info") or {}
    try:
        return cluster_site.names(str(info.get("name") or ""), str(info.get("title") or ""))
    except ValueError as err:
        raise SystemExit(str(err)) from err


def partition_layer(group):
    """What every partition shares as roles/slurm renders it: the site's
    slurm_partition_conf over deepops' slurm_partition_conf_defaults, a null leaving a key out."""
    merged = {
        **(group.get("slurm_partition_conf_defaults") or {}),
        **(group.get("slurm_partition_conf") or {}),
    }
    return {k: v for k, v in merged.items() if v is not None and v != ""}


# Timings the admin docs state, as slurm.conf sets them literally (seconds).
SLURM_SECONDS = {
    "resume_timeout_seconds": "ResumeTimeout",
    "health_check_interval_seconds": "HealthCheckInterval",
}


def _conf_values(config, path):
    """slurm.conf's {key (lower-case): value}. A site's own template says it all (a key it
    leaves out is Slurm's default, not the role's), read as the plays read it; the role's
    template is Jinja, read through the settings it renders."""
    if path == ROLE_SLURM_CONF:
        return slurm_conf_settings(config)
    return _slurm_conf.slurm_conf_values(path.read_text())


def slurm_values(config):
    """KillWait as slurm.conf says it, the preemption times that follow from it, and
    SLURM_SECONDS: from the site's own slurm.conf template while it has one
    (config/files/slurm/slurm.conf), else the settings roles/slurm renders."""
    path = _slurm_conf_path(config)
    values = _conf_values(config, path)

    def seconds(key):
        found = values.get(key.lower())
        return int(found) if str(found or "").isdigit() else None

    out = {field: seconds(key) for field, key in SLURM_SECONDS.items() if seconds(key) is not None}
    kill_wait = seconds("KillWait")
    kill_wait = int(_slurm_conf.slurm_default("slurm.conf", "KillWait")) if kill_wait is None else kill_wait
    if "partition_prio" in str(values.get("preempttype") or ""):
        # Preemption by partition tier: the preempted partition's GraceTime (Slurm's 0
        # where unset), never the QoS's; a grace of KillWait claimed a SIGKILL twice as late
        # as a cluster gave it.
        graces = {int(v or 0) for v in partition_values(config, path, "GraceTime") if str(v or 0).isdigit()}
    else:
        spec = accounting_spec(config)
        qos = accounting.desired_qos(spec, kill_wait) if spec else {}
        graces = {qos[n]["grace_time"] for q in qos.values() for n in q["preempt"] if n in qos} or {kill_wait}
    grace = max(graces, default=0)
    out.update(
        kill_wait_seconds=kill_wait, preempt_grace_seconds=grace, sigkill_after_seconds=grace + kill_wait
    )
    out.update(partition_times(config, path))
    # Whether a preempted job gets its --signal at once rather than SIGTERM (slurm.conf(5)
    # PreemptParameters=send_user_signal): what the pages tell people to trap.
    preempt = values.get("preemptparameters") or ""
    preempt = preempt if isinstance(preempt, (list, tuple)) else str(preempt).split(",")
    out["preempt_user_signal"] = "send_user_signal" in [str(p).strip() for p in preempt]
    out["clusters"] = len(slurm_clusters(config))
    return out


def slurm_clusters(config):
    """The Slurm clusters of the site, each its hosts, as roles/slurm_paths groups them
    (slurm_clusters: each host's slurm_cluster_name); [] without Slurm hosts. Several are
    Slurm's multi-cluster operation: a job runs on the cluster it is submitted to (or -M)."""
    if not config:
        return []
    groups = _inventory(config).group_hosts
    hosts = machines(groups, "slurm-cluster", "slurm-master", "slurm-node")
    return _slurm_conf.slurm_clusters(hosts, {h: host_settings(config, h) for h in hosts})


# The partitions' time limits the pages state (a job without --time gets DefaultTime, and
# none runs past MaxTime): published where every partition has one and the same.
PARTITION_TIMES = {"default_time_seconds": "DefaultTime", "max_time_seconds": "MaxTime"}


def partition_values(config, path, key):
    """KEY of each partition (None where it sets none): read from the site's own slurm.conf
    template while it has one, else from the partitions roles/slurm renders
    (slurm_partitions over partition_layer)."""
    if path == ROLE_SLURM_CONF:
        s = settings(config)
        base = {str(k).lower(): v for k, v in partition_layer(s).items()}
        parts = [
            {**base, **{str(k).lower(): v for k, v in p.items()}} for p in s.get("slurm_partitions") or []
        ]
        return [_resolve(p.get(key.lower()), s) for p in parts]
    values = _slurm_conf.slurm_partition_values(path.read_text(), key)
    return [values.get(n) for n in _partition_names(config, path)]


def partition_times(config, path):
    """{field: seconds} of PARTITION_TIMES where every partition agrees (partition_values).
    A limit the partitions differ on, or none sets, is left out (the pages then state none)."""
    found = {key: partition_values(config, path, key) for key in PARTITION_TIMES.values()}
    out = {}
    for field, key in PARTITION_TIMES.items():
        if any(v is None or "{{" in str(v) for v in found[key]):  # unset, or Ansible's to resolve
            continue
        seconds = {_slurm_conf.slurm_time_seconds(v) for v in found[key]}
        if len(seconds) == 1 and None not in seconds:
            out[field] = seconds.pop()
    return out


# What the user pages tell of each partition (blocks partitions:table), as slurm.conf sets it.
PARTITION_KEYS = ("Default", "Hidden", "MaxTime", "PriorityTier", "Nodes", "PreemptMode", "AllowQos")
GPU_GRES = re.compile(r"(?:^|,)gpu(?::[^:,(]+)?:(\d+)")
GPU_TYPE = re.compile(r"(?:^|,)gpu:([^:,(]+):\d+")


def partitions(config):
    """The partitions people see, in the site's order (cluster()), Hidden and closed ones left
    out: name, whether it is the default, MaxTime in seconds (None: UNLIMITED, or none set), its
    PriorityTier (Slurm's 1 where unset), its node count, the most GPUs one of its nodes
    has, and whether its jobs may be preempted where partitions preempt by tier
    (PreemptType=preempt/partition_prio): a partition of a higher tier, hidden or not,
    shares a node with it, and neither it nor slurm.conf sets PreemptMode=OFF. None under
    any other PreemptType, where the QoS decide (slurm.conf(5) PriorityTier, PreemptMode);
    and the QoS it takes (AllowQos; [] for ALL or none set)."""
    if not config:
        return []
    path = _slurm_conf_path(config)
    names, closed = _partition_names(config, path), _closed_partitions(config)
    found = {key: partition_values(config, path, key) for key in PARTITION_KEYS}
    conf = _conf_values(config, path)
    by_tier = "partition_prio" in str(conf.get("preempttype") or "")
    never = str(conf.get("preemptmode") or "").upper().startswith("OFF")
    # A NodeName line may name a host list (n[1-4]): each of its hosts.
    whole = cluster(config)
    nodes = {h: n for n in whole["nodes"] for h in cluster_slurm.hostnames(n["name"])}

    def gpus(name):
        return sum(int(n) for n in GPU_GRES.findall(str((nodes.get(name) or {}).get("gres") or "")))

    def gpu_types(hosts):
        return sorted(
            {t for h in hosts for t in GPU_TYPE.findall(str((nodes.get(h) or {}).get("gres") or ""))},
            key=lambda t: vocab.gpu_order(t, whole["gpu_order"]),
        )

    def most(hosts, key):
        return max((int((nodes.get(h) or {}).get(key) or 0) for h in hosts), default=0)

    shown = {p["name"]: i for i, p in enumerate(whole["partitions"])}
    every, hidden = [], admins_qos(config)
    ranked = _accounts.qos_by_priority((accounting_spec(config) or {}).get("qos") or {})
    for i, name in enumerate(names):
        value = {key: found[key][i] for key in PARTITION_KEYS}
        listed = str(value["Nodes"] or "")
        hosts = set(nodes) if listed.upper() == "ALL" else set(cluster_slurm.hostnames(listed))
        tier = str(value["PriorityTier"] if value["PriorityTier"] is not None else 1)
        limit = str(value["MaxTime"] or "")
        every.append({
            "name": name,
            "default": to_bool(value["Default"] or False),
            "hidden": to_bool(value["Hidden"] or False),
            "max_time_seconds": None if "{{" in limit else _slurm_conf.slurm_time_seconds(limit),
            "tier": int(tier) if tier.isdigit() else 1,
            "nodes": len(hosts),
            "gpus": max((gpus(h) for h in hosts), default=0),
            "gpu_types": gpu_types(hosts),
            "cpus": most(hosts, "cpus"),
            "memory_mb": most(hosts, "memory_mb"),
            "off": never or str(value["PreemptMode"] or "").upper().startswith("OFF"),
            "qos": sorted((q for q in _names_of(value["AllowQos"]) if q.upper() != "ALL" and q not in hidden),
                          key=lambda q: ranked.index(q) if q in ranked else len(ranked)),
            "hosts": hosts,
        })  # fmt: skip
    return [
        {
            **{
                k: p[k]
                for k in (
                    "name",
                    "default",
                    "max_time_seconds",
                    "tier",
                    "nodes",
                    "gpus",
                    "gpu_types",
                    "cpus",
                    "memory_mb",
                    "qos",
                )
            },
            "preemptible": (
                not p["off"] and any(q["tier"] > p["tier"] and q["hosts"] & p["hosts"] for q in every)
                if by_tier
                else None
            ),
        }
        for p in sorted(every, key=lambda p: shown.get(p["name"], len(shown)))
        if not p["hidden"] and p["name"] not in closed
    ]


def _partition_names(config, path):
    """The partitions the slurm.conf at PATH defines, DEFAULT left out."""
    if path == ROLE_SLURM_CONF:
        return [str(n) for n in partition_values(config, path, "PartitionName")]
    return [name for (part, name) in _slurm_conf.slurm_conf_parse(path.read_text(), "slurm.conf")["records"]
            if part == "partition" and name.upper() != "DEFAULT"]  # fmt: skip


def _closed_partitions(config):
    """The partitions whose State takes no new job: one that only keeps its last jobs."""
    path = _slurm_conf_path(config)
    states = partition_values(config, path, "State")
    return {
        n for n, state in zip(_partition_names(config, path), states) if str(state or "UP").upper() != "UP"
    }


def slurm_conf_settings(config):
    """{key (lower-case): value} of slurm.conf as roles/slurm renders it: slurm_conf over
    slurm_conf_defaults, and the values the role works out (_slurm_conf_computed) that
    render from the settings."""
    s = settings(config)
    computed = _yaml(ROOT / "roles/slurm/vars/main.yml").get("_slurm_conf_computed", {})
    out = {}
    for layer in (s.get("slurm_conf_defaults") or {}, s.get("slurm_conf") or {}):
        out.update({str(k).lower(): v for k, v in layer.items()})
    for key, value in computed.items():
        resolved = _resolve(value, s)
        if resolved is not None:
            out[key.lower()] = resolved
    return {k: v for k, v in out.items() if v is not None}


def schedule(config):
    """{"dates", "times", "windows"} of the site's schedule.yml (plugins/filter/schedule.py:
    a day, a day and an hour, a window, or after a window); anything else is refused."""
    try:
        return _filter("schedule").resolve(_yaml(Path(config) / "schedule.yml") if config else {})
    except ValueError as e:
        raise SystemExit(f"schedule.yml: {e}") from None


def chat_channels(settings_):
    """slack_channels for the docs, each a #name as people find it in Slack (the docs print
    them: scripts/docs/site/blocks.py channel_name). A channel ID (C...) names nothing to a
    reader; the IDs the tools post by, so a rename breaks nothing, are a setting of their
    own (slack_channel_ids, roles/slack_defaults), which the docs never print."""
    channels = settings_.get("slack_channels")
    ids = sorted(role for role, name in (channels or {}).items() if not str(name).startswith("#"))
    if ids:
        raise SystemExit(
            f"slack_channels: {', '.join(ids)} not a #name; the user docs show it to people. Keep the "
            "names there, and give the IDs in slack_channel_ids"
        )
    return channels


def channels_kept(settings_, on):
    """The purposes of the channels the cluster bot keeps by the docs site's guides (ON:
    components_on), where people do not use them: chat.kept."""
    if "cluster_bot" not in on or not (settings_.get("cluster_info") or {}).get("docs_url"):
        return []
    return sorted(role for role, name in (settings_.get("slack_channels") or {}).items() if name)


def events(settings_):
    """{event: the role of the channel it is said in}: a maintenance window's lines go
    where maintenance_window_channel says, by default the status channel."""
    said = settings_.get("maintenance_window_channel")
    given = [
        *(settings_.get("slack_channels") or {}).items(),
        *(settings_.get("slack_channel_ids") or {}).items(),
    ]
    role = next((r for r, channel in given if channel == said), "status")
    return {"maintenance": role}


def quota_limits(config, settings_):
    """{mount: {block_hard_bytes, block_warn_bytes, inode_hard, inode_warn, exception_bytes}}
    for every counted filesystem whose site limits (disk_quota_filesystems in the hosts' host_vars) set a
    block_hard: the levels roles/disk_quota sets (cluster_tools.disk_quota.levels), in
    bytes and files. Two hosts limiting one mount differently are refused: the docs state one."""
    cfg = {
        "inodes_per_tib": int(settings_.get("disk_quota_inodes_per_tib") or 0),
        "warn_fraction": float(settings_.get("cluster_user_warn_fraction") or 0),
    }
    factor = float((settings_.get("disk_quota_exception_bounds") or {}).get("factor") or 1)
    out = {}
    for host, quotas in host_quotas(config).items():
        for mount, lim in (quotas["filesystems"] or {}).items():
            lim = {k: v for k, v in (lim or {}).items() if k in disk_quota.LIMIT_KEYS}
            if not lim.get("block_hard"):
                continue
            block_warn, block, inode_warn, inode = disk_quota.levels(f"{host} {mount}", lim, cfg)
            got = {
                "block_hard_bytes": block * 1024,
                "block_warn_bytes": block_warn * 1024,
                "inode_hard": inode,
                "inode_warn": inode_warn,
                "exception_bytes": round(block * 1024 * factor),
            }
            if out.get(mount, got) != got:
                raise SystemExit(
                    f"site_facts: {mount} has other limits on {host}: one per mount, or the docs say two"
                )
            out[mount] = got
    return out


def host_quotas(config):
    """{host: {filesystems, inodes_per_tib}} from each host's own settings, its groups'
    and its host_vars (private)."""
    out = {}
    for host in _hosts(config):
        data = host_settings(config, host)
        if "disk_quota_filesystems" in data:
            out[host] = {"filesystems": data["disk_quota_filesystems"]}
    return out


def dashboards(settings_, on):
    """[{uid, title, folder}] of every dashboard the cluster has (grafana_dashboard_sets:
    Grafana's own and those of each component in ON, the set's name), in its form on the
    cluster (grafana_dashboard_forms), by folder in grafana_dashboard_folders' order, each
    folder's in the sets' order."""
    folders = settings_.get("grafana_dashboard_folders") or {}
    own = settings_.get("grafana_dashboard_set_own", "grafana")
    every = settings_.get("grafana_dashboard_sets") or {}
    sets = [by_folder for name, by_folder in every.items() if name == own or name in on]
    forms = settings_.get("grafana_dashboard_forms") or {}
    out = []
    for folder, title in folders.items():
        for name in (n for by_folder in sets for n in by_folder.get(folder, [])):
            board = json.loads((ROOT / "src" / "dashboards" / forms.get(name, name)).read_text())
            out.append({"uid": board["uid"], "title": board["title"], "folder": title})
    return out


@functools.cache
def _drawn_groups():
    """The groups of a Slurm cluster as config.example's inventory draws one: slurm-cluster
    and every group under it."""
    from ansible.inventory.manager import InventoryManager
    from ansible.parsing.dataloader import DataLoader

    inventory = InventoryManager(loader=DataLoader(), sources=[str(ROOT / "config.example/inventory")])
    top = inventory.groups["slurm-cluster"]
    return frozenset({top.name, *(g.name for g in top.get_descendants())})


def components_on(config, settings_):
    """The components some host of CONFIG runs (deepops_component_registry): those with a
    rule whose switch is on, over SETTINGS_ and the host's own settings, for a host of its
    group. Without an inventory (config.example's, a test's config) the cluster is the
    Slurm cluster config.example draws, each of its groups with the hosts CONFIG has
    settings for."""
    registry = _yaml(ROOT / "roles/deploy_defaults/vars/main.yml").get("deepops_component_registry", {})
    groups = inventory_groups(config)
    if groups is None:
        groups = dict.fromkeys(_drawn_groups(), ["", *_hosts(config)])
    own = functools.cache(lambda host: {**settings_, **host_settings(config, host)} if host else settings_)

    def on(rule):
        switch = rule.get("switch", True)
        hosts = groups.get(rule["group"]) or []
        if isinstance(switch, bool):
            return switch and bool(hosts)
        said = [_render(switch, own(h)) for h in hosts]
        if None in said:  # read as off, the pages left out what the cluster runs
            raise SystemExit(
                f"site_facts: the switch {switch} of {rule['group']} does not render from the settings"
            )
        return any(map(to_bool, said))

    return {name for name, component in registry.items() if any(map(on, component.get("rules") or []))}


def services(config, settings_, on):
    """Whether the monitoring dashboard, the cluster bot's side for people, job notices and the shared space
    run (ON: components_on), and whether people use the cluster's Slack at all; how people
    sign in to the dashboard (the cluster account's password, a Slack account), none while
    the web gateway gives it no address; the dashboards Grafana shows."""
    dashboard = "grafana" in on
    ways = {
        "account": to_bool(settings_.get("grafana_ldap_enabled", False)),
        "slack": bool(settings_.get("grafana_slack_client_id")),
    }
    gateway = dashboard and "web_gateway" in on
    bot_on = "cluster_bot" in on and settings_.get("cluster_bot_serves") == "people"
    return {
        "dashboard": dashboard,
        "dashboard_login": [way for way, on in ways.items() if gateway and on],
        "bot": bot_on,
        "job_notices": bool(settings_.get("cluster_person_notices"))
        and to_bool(settings_.get("slurm_enable_job_notices", False)),
        # Whom a rule's notice reaches: the medium where a person is told, else none.
        "notify": settings_.get("cluster_notify_medium")
        if settings_.get("cluster_person_notices")
        else "none",
        # Shared data and collaboration folders (roles/shared_space).
        "shared_space": to_bool(settings_.get("slurm_enable_shared_space", False)),
        # People use the cluster's Slack where it means to tell them there (the medium,
        # whatever the token) or runs the bot for their requests; elsewhere its channels
        # are the administrators' alone (channels_kept).
        "slack": settings_.get("cluster_notify_medium") == "slack" or bot_on,
        # `usage storage` and its dashboard list the folders worth cleaning where a host
        # weighs people's folders (disk_quota_scan).
        "folders_weighed": bool(settings_.get("disk_quota_scan"))
        or any(host_settings(config, host).get("disk_quota_scan") for host in _hosts(config)),
        "dashboards": dashboards(settings_, on) if dashboard else [],
    }


def paths(settings_, on):
    """The shared trees as the cluster has them: each only while what makes it is on (ON:
    components_on), so no page tells people of a path their cluster does not have."""
    get = settings_.get

    return {
        "scratch": get("scratch_space_root") if get("slurm_enable_scratch_space") else None,
        "software": get("sm_prefix") if "lmod" in on else None,
        "shared": get("shared_space_root") if get("slurm_enable_shared_space") else None,
        "shared_data": get("shared_space_data") if get("slurm_enable_shared_space") else None,
    }


def threads(knobs):
    """The knobs (user_environment_cpu_knobs) as the docs' table lists them, checked as the
    profile.d files and the task prolog render them."""
    _user_env.cpu_knobs(knobs)
    return [
        {"name": k["name"], "kind": k["kind"], "value": str(k.get("value", "{n}")),
         "reader": k.get("reader", ""), "default": str(k.get("default", ""))}
        for k in knobs
    ]  # fmt: skip


SLICE_SETTINGS = ("cluster_tools_user_slice_limits_defaults", "cluster_tools_user_slice_limits")


def slice_limits(values, login):
    """Everyone's [Slice] limits as roles/cluster_tools takes them (_cluster_tools_slice_limits):
    on a login node deepops' defaults under the site's, a null dropping a key; elsewhere
    the site's."""
    site = values.get("cluster_tools_user_slice_limits") or {}
    merged = {**(values.get("cluster_tools_user_slice_limits_defaults") or {}), **site} if login else site
    return {k: v for k, v in merged.items() if v is not None}


def login_limits(config, settings_, on):
    """{cpus, memory_gib, tasks, by_role, private_dirs, private_dirs_window, tmp}: the user-.slice
    limits the login nodes give everyone (deepops' cluster_tools_user_slice_limits_defaults under the
    site's cluster_tools_user_slice_limits, slurm-login's group_vars over the others, a
    null dropping a key, as roles/cluster_tools takes them), those a role's holders get
    instead ({role: {cpus, ...}}, no names), the directories each login has its own of
    (roles/login_private_dirs where ON, components_on, has it; private_dirs_window: from the
    maintenance window that turns them on), and what one person may hold in /tmp and /var/tmp together
    ({gib, files}, roles/local_tmp; a 0 is no limit)."""
    own = site_vars(config, "group_vars", "slurm-login")

    def setting(name):
        return own.get(name, settings_.get(name)) or {}

    out = _slice_limits(
        slice_limits({name: setting(name) for name in SLICE_SETTINGS}, has_login_nodes(config))
    )
    by_role = {r: _slice_limits(lim) for r, lim in setting("cluster_tools_user_slice_role_limits").items()}
    if out and any(by_role.values()):
        out["by_role"] = {r: lim for r, lim in sorted(by_role.items()) if lim}
    if "login_private_dirs" in on:
        out["private_dirs"] = settings_.get("login_private_dirs_paths")
        if settings_.get("login_private_dirs_activation") == "window":
            out["private_dirs_window"] = True
    tmp = {
        key: int(setting(name))
        for key, name in (("gib", "local_tmp_person_gib"), ("files", "local_tmp_person_files"))
        if setting(name)
    }
    if tmp:
        out["tmp"] = tmp
    return out


def _slice_limits(limits):
    """[Slice] directives as people read them (cluster_tools.rules.slice_limits, the one
    reading): CPUs, GiB, processes; another is left out."""
    import cluster_tools.rules as registry

    read = registry.slice_limits(limits)
    out = {}
    if "cpus" in read:
        out["cpus"] = _whole(read["cpus"])
    if "memory_bytes" in read:
        out["memory_gib"] = _whole(read["memory_bytes"] / 1024**3)
    if "tasks" in read:
        out["tasks"] = read["tasks"]
    return out


def _whole(x):
    return int(x) if float(x).is_integer() else round(x, 1)


def bot(settings_, on):
    """{command, subcommands: [{name, help}]}: the one slash command and the subcommands
    it offers, in their order, each with its Korean help line, by the rule the bot itself
    goes by (cluster_bot.commands features) over what its config is made of: SETTINGS_ and
    the components some host runs (ON: components_on)."""
    spec = importlib.util.spec_from_file_location(
        "cluster_bot_commands", ROOT / "roles/cluster_bot/files/cluster_bot/commands.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    shared_space = "shared_space" in on
    kinds = module.features({
        "accounts": {"queue": settings_.get("cluster_account_requests")},
        "github": {"repo": settings_.get("cluster_bot_github_repo")}, "projects": shared_space,
        "bans": {"hosts": "fail2ban" in on}, "data": {"host": shared_space},
        "quota": {"host": settings_.get("cluster_quota_increase")},
    })  # fmt: skip
    return {
        "command": settings_.get("cluster_bot_command"),
        "subcommands": [{"name": s.name, "help": s.ko} for s in module.offered(kinds)],
    }


def quota_increase(s):
    """The rule of the temporary larger limits people ask for themselves
    (cluster_quota_increase), or {}; its host is the site's own."""
    rule = {k: v for k, v in (s.get("cluster_quota_increase") or {}).items() if k != "host"}
    return rule


def submit_policy(p):
    """The submit policy as the user pages state it, never its patterns or names: the allowed GPUs per node ([] any), the partitions
    that take counts of their own (gpus_per_node_by_partition), whether a job
    without a GPU type gets the default one, whether interactive jobs run at all, the most
    CPUs per GPU (0 any), and each switch of SUBMIT_RULES."""
    return {
        "gpus_per_node": [int(n) for n in p["gpus_per_node"]],
        "gpus_by_partition": {
            name: [int(n) for n in counts] for name, counts in p["gpus_per_node_by_partition"].items()
        },
        "gpu_type_defaulted": bool(p["default_gpu_type"]),
        "interactive_jobs": bool(p["interactive_jobs"]),
        "max_cpus_per_gpu": int(p["max_cpus_per_gpu"]),
        **{rule: bool(p[rule]) for rule in SUBMIT_RULES},
    }


def cpu_jobs_on_gpu_nodes(config):
    """The CPUs the jobs without GPUs may hold together on one GPU node, each number once,
    from the least: what the submit policy refuses a larger request with (roles/slurm
    _slurm_cpu_partitions, _slurm_partition_cores: a twin's MaxCPUsPerNode, or what a node's
    own RestrictedCoresPerGPU or DefCpuPerGPU leaves), of every Slurm cluster of the site. None where a node's
    cores are measured on it and not in the config, so the deploy alone knows the number. []
    where no such job may run there, nothing limits them, or a site's own slurm.conf
    template says it."""
    if not config or _slurm_conf_path(config) != ROLE_SLURM_CONF:
        return []
    nodes, out = set(_inventory(config).group_hosts.get("slurm-node", [])), set()
    group, people = settings(config), set(_inventory(config).group_hosts.get("server-cluster", []))
    for hosts in slurm_clusters(config):
        here = {h: {**group, **host_settings(config, h)} for h in hosts if h in nodes}
        if not here:
            continue
        s = next(iter(here.values()))
        raw = site_vars(config, "group_vars", *GROUPS)
        own = _resolve(raw.get("slurm_job_submit_policy") or {}, s)
        parts = [_resolve(p, s) for p in raw.get("slurm_partitions") or []]
        if own is None or None in parts:
            raise SystemExit(f"slurm_job_submit_policy, slurm_partitions: a template stays ({hosts[0]})")
        policy = {**s["slurm_job_submit_policy_defaults"], **own}
        if policy["gpu_nodes_gpu_only"] or not policy["gpu_nodes_shared"]:
            continue
        kept = {**s["cluster_tools_system_reserve_defaults"], **s["cluster_tools_server_reserve_defaults"]}
        reserve = _slurm_conf.slurm_node_reserve(here, list(here), people, kept)
        records = _slurm_conf.slurm_node_records(
            here,
            list(here),
            complete=False,
            reserve=reserve,
            defaults=s["slurm_node_policy_defaults"],
            system=s["cluster_tools_system_cores"],
        )
        layers = [partition_layer(s)]
        threads = _slurm_conf.slurm_threads_per_core(here, list(here))
        # The sizes left at auto, as roles/slurm _slurm_partitions_sized and _slurm_node_records.
        conf = {"SelectTypeParameters": s["slurm_conf_defaults"]["SelectTypeParameters"], **s["slurm_conf"]}
        share = {"cpu_jobs_percent": s["slurm_cpu_jobs_cores_percent"]}
        built = _slurm_conf.slurm_patched(s["slurm_version"], s["slurm_patches"])
        records = _slurm_conf.slurm_node_defaults(records, parts, layers, conf, release=built, **share)
        parts = _slurm_conf.slurm_sized_partitions(parts, records, layers, conf, **share)
        records = _slurm_conf.slurm_restricted_cores(records, parts, layers, conf, **share)
        twins = _slurm_conf.slurm_cpu_partitions(records, parts, layers, conf, policy=policy)
        cores = _slurm_conf.slurm_partition_cores(
            records, [*parts, *(t for own in twins.values() for t in own)], layers, core_cpus=threads
        )
        out.update(_slurm_conf.slurm_node_cpu_jobs(records, conf).values())
        for name in {str(p["PartitionName"]) for p in parts} & _named(policy["gpu_partitions"]):
            its = twins.get(name)
            for found in [cores.get(str(t["PartitionName"])) for t in its] if its else [cores.get(name)]:
                if found is None and policy["gpu_jobs_use_defaults"]:
                    return None
                if found and (its or found["restricted"]):
                    out.add(found["cpu_job_cpus"])
    return sorted(out)


def _named(gpu_partitions):
    """The partitions of a submit policy's gpu_partitions, each GPU type's one or several."""
    return {p for parts in gpu_partitions.values() for p in ([parts] if isinstance(parts, str) else parts)}


def accounting_spec(config):
    """The site's accounting file (slurm_accounting_file, named under inventory_dir, the
    config itself), as roles/slurm reads it; None when it names none. One it names and this
    cannot read is refused: the pages then said the site sets no QoS and no limits."""
    raw = site_vars(config, "group_vars", *GROUPS)
    path = re.sub(r"\{\{\s*inventory_dir\s*\}\}", str(config), str(raw.get("slurm_accounting_file") or ""))
    if path and not Path(path).is_file():
        raise SystemExit(f"site_facts: slurm_accounting_file names {path}, which is no file here")
    return _yaml(path) if path else None


def _names_of(value):
    """QoS names in the order written: a list, or Slurm's comma text."""
    if isinstance(value, list):
        return [str(n) for n in value]
    return [n.strip() for n in str(value or "").split(",") if n.strip()]


def admins_qos(config):
    """The QoS that the roster's administrators alone hold (an emergency tier): what no
    page for people names, as no one of them can submit to it. By who holds each: an
    association's own QoS or its account's, as Slurm resolves them."""
    spec, path = accounting_spec(config), Path(config) / "people.yml"
    if not spec or not path.is_file():
        return set()
    people = _filter("people")
    roster = _yaml(path)
    admins = {accounting.ROOT, *people.people_with_role(roster.get("people") or {}, "admin")}
    merged = {**spec, "users": {**(spec.get("users") or {}), **people.people_accounting(roster)}}
    held = {}
    for user, u in accounting.desired_users(merged, accounting.desired_accounts(merged), {}).items():
        for association in u["associations"].values():
            for name in association["qos"]:
                held.setdefault(name, set()).add(user)
    return {name for name, users in held.items() if users <= admins}


def qos_table(config, parts, policy):
    """The QoS people's jobs run on (facts qos), in the order every list has them
    (by priority): those a partition people see allows (PARTS, partitions()) or an account lists, so a partition's
    own QOS= and root's are left out, as is one the administrators alone hold (admins_qos()). Each one's tier is its rank among their priorities;
    `own` where only a person's own association grants it; the QoS the submit POLICY's
    qos_licenses puts on one license together, and that license's limit a person where a
    QoS caps it (max_tres_per_user license/NAME); and how a job gets it there (time_qos,
    gpu_partition_qos)."""
    spec = accounting_spec(config)
    if not spec:
        return []
    every = spec.get("qos") or {}
    allowed = {}
    for p in parts:
        for name in p["qos"]:
            allowed.setdefault(name, []).append(p["name"])
    accounts = spec.get("accounts") or {}
    listed = {
        q for name, a in accounts.items() if name != accounting.ROOT for q in _names_of((a or {}).get("qos"))
    }
    hidden = admins_qos(config)
    shown = [n for n in _accounts.qos_by_priority(every) if (n in allowed or n in listed) and n not in hidden]
    ranks = sorted({int((every[n] or {}).get("priority") or 0) for n in shown})
    licenses = policy["qos_licenses"]
    ladder = [str(t["qos"]) for t in policy["time_qos"]]
    limits = {str(t["qos"]): t.get("max") for t in policy["time_qos"]}
    caps = {}
    for q in every.values():
        for key, n in ((q or {}).get("max_tres_per_user") or {}).items():
            if str(key).startswith("license/"):
                caps[str(key)[len("license/") :]] = int(n)
    limit = {p["name"]: p["max_time_seconds"] for p in parts}
    rules = accounting.job_rules(spec)
    without, both = pools.without_gpus(policy), pools.of_both(policy)
    sessions = [
        re.compile(p.replace("%", "\\")) for p in _names_of(policy["interactive_gpu_qos"])
    ]  # Lua's own
    with_gpus = {p["name"] for p in parts if p["gpus"]}
    out = []
    for name in shown:
        q = every[name] or {}
        lic = licenses.get(name)
        wall = accounting.seconds(q["max_wall"]) if q.get("max_wall") else None
        flags = {str(flag).lower() for flag in _names_of(q.get("flags"))}
        # A limit on the license of a job's CPUs (cpu_job_license) is one on CPUs.
        most = q.get("max_tres_per_user") or {}
        cpus = most.get("cpu", most.get(f"license/{policy.get('cpu_job_license')}"))
        kinds = rules.get(name)
        if kinds is not None and cpus is None:
            cpus = (kinds.get(accounting.CPU) or {}).get("max_cpus_per_user")
        # A partition that names no QoS takes every one: said where the kinds of job tell them apart.
        takes = [p["name"] for p in parts if name in p["qos"] or (kinds and not p["qos"])]
        on, walls = cluster_qos.of_kinds(takes, kinds, without, both)
        out.append({
            "name": name,
            "partitions": on,
            "kinds": None if kinds is None else sorted(kinds),
            "sessions": any(pattern.search(name) for pattern in sessions),
            "tier": ranks.index(int(q.get("priority") or 0)) + 1,
            "preempt": sorted((n for n in _names_of(accounting.preempts(every, name)) if n in shown), key=shown.index),
            "times": cluster_qos.times(on, limit, wall, "partitiontimelimit" in flags, walls, both),
            "shared": len(kinds) > 1 if kinds is not None
            else name in limits and not with_gpus.isdisjoint(allowed.get(name, [])),
            "cpus_of_cpu_jobs": cpus is not None and "cpu" not in most,
            "max_cpus_per_person": int(cpus) if cpus is not None else None,
            "own": name not in listed,
            "shares_license": [n for n in shown if lic and licenses.get(n) == lic],
            "running_per_person": caps.get(lic) if lic else None,
            "by_time": (
                {
                    "max_seconds": accounting.seconds(limits[name]) if limits[name] else None,
                    "first": ladder[0] == name,
                }
                if name in limits
                else None
            ),
            "gpu_default": name == str(policy.get("gpu_partition_qos") or ""),
        })  # fmt: skip
    return out


def tiers_by_kind(config, parts, rows, policy):
    """What a job of each kind gets on each QoS of ROWS (qos_table) that accounts list (facts
    tiers): a figure of both kinds in one table was true of neither."""
    spec = accounting_spec(config) or {}
    accounts = [a or {} for name, a in (spec.get("accounts") or {}).items() if name != accounting.ROOT]
    default = {str(a["default_qos"]) for a in accounts if a.get("default_qos")}
    teams = {str(name) for a in accounts for name in a.get("qos_gpus") or {}}
    without = pools.without_gpus(policy)
    sides = {
        # Where no partition is of the jobs without GPUs alone, every partition takes them.
        accounting.CPU: {p["name"] for p in parts if p["name"] in without or not without},
        accounting.GPU: {p["name"] for p in parts if p["gpus"] and p["name"] not in without},
    }
    out = {}
    for kind, on in sides.items():
        found = []
        limits = [p["max_time_seconds"] for p in parts if p["name"] in on]
        open_to = None if None in limits else max(limits, default=None)
        for q in rows:
            # Partitions that name no QoS take every one (their times then name no partition).
            here = [min(filter(None, (t["seconds"], None if t["partitions"] else open_to)), default=None)
                    for t in q["times"] if on and (not t["partitions"]
                    or any(kind in t.get("kinds", {}).get(p, [kind]) for p in on.intersection(t["partitions"])))]  # fmt: skip
            if q["own"] or not here:
                continue
            both = not q["cpus_of_cpu_jobs"]
            found.append({
                "name": q["name"],
                "default": q["name"] in default,
                "max_seconds": None if None in here else max(here),
                "max_cpus_per_person": q["max_cpus_per_person"] if both or kind == accounting.CPU else None,
                "team_gpus": kind == accounting.GPU and q["name"] in teams,
                "sessions": q["sessions"],
                "preempts": q["preempt"],
            })  # fmt: skip
        names = [q["name"] for q in found]
        for q in found:
            q["preempts"] = [n for n in names if n in q["preempts"]]
        for q in found:
            q["preempted_by"] = [other["name"] for other in found if q["name"] in other["preempts"]]
        out[kind] = found
    return out


def max_submit_jobs(config):
    """The cap on each person's queued and running jobs as Slurm applies it to the
    associations of the site's accounting file (slurm_accounting_spec.submit_caps, the
    module's own reading), root's own left out (Slurm's, never a person's): one number
    when every association gets the same; None when they differ or one gets none."""
    spec = accounting_spec(config)
    caps = accounting.submit_caps(spec) if spec else {}
    caps = {cap for (account, _), cap in caps.items() if account != accounting.ROOT}
    return caps.pop() if len(caps) == 1 else None


def running_limits(config):
    """Whether the site's accounting file caps what runs at once (limits_running, the
    module's own reading); None where deepops does not write the accounting."""
    spec = accounting_spec(config)
    return accounting.limits_running(spec) if spec else None


def storage(settings_):
    """{mount: {read_bps, write_bps, read_iops, write_iops}} of each measured filesystem
    (io_fairness_models): what the user pages say about how fast each one is."""
    out = {}
    for mount, entry in (settings_.get("io_fairness_models") or {}).items():
        model = (entry or {}).get("model") or {}
        if all(isinstance(model.get(k), (int, float)) for k in STORAGE_FIELDS.values()):
            out[mount] = {field: model[k] for field, k in STORAGE_FIELDS.items()}
    return out


# The policy fields and schedules of a feature, each published only where the cluster
# runs it (services: its key there; schedules: the switch).
POLICY_OF = {"shared_stale_days": "shared_space", "shared_grace_days": "shared_space"}
SCHEDULE_SWITCHES = {"scratch_purge": "slurm_enable_scratch_space"}


def facts(config):
    s = settings(config)
    parts = partitions(config)
    on = components_on(config, s)
    svc = services(config, s, on)
    active = rules_active(config)
    # The commands' help as this cluster's says it (cluster_tools.cli FEATURES).
    tools_cli.features(
        {
            "scratch": to_bool(s.get("slurm_enable_scratch_space", False)),
            "shared": svc["shared_space"],
            "folders": svc["folders_weighed"],
            "io_share": active["io-heavy"],
        }
    )
    try:
        said = commands(s.get("cluster_tools_builtin") or [], s.get("cluster_tools_command_defaults"))
    finally:
        tools_cli.features(None)
    slack = svc["slack"]
    kept = [] if slack else channels_kept(s, on)
    policy = policy_values(config, s)
    tiers = qos_table(config, parts, policy)
    every = {
        "commands": said,
        "rules": rules_table(s, config, active),
        "policy": {
            **{field: s.get(key) for field, key in POLICY.items() if svc.get(POLICY_OF.get(field), True)},
            "quota_increase": quota_increase(s),
            "ports_closed": "ingress_policy" in on,
            **submit_policy(policy),
            # The tiers a GPU session of srun or salloc names, on their own: the table of the QoS
            # names partitions too, which a site may keep private (KEPT_BY_RULES).
            "session_qos": [q["name"] for q in tiers if q["sessions"] and q["kinds"] and not q["own"]],
            "cpu_jobs_on_gpu_nodes": cpu_jobs_on_gpu_nodes(config),
            "max_submit_jobs": max_submit_jobs(config),
            "running_limits": running_limits(config),
            "accounting_known": bool(accounting_spec(config)),
        },
        "messages": {
            "hold_ended": submit_holds.ENDED,
            "hold_disk": submit_holds.DISK_HELD,
            "ssh_rate": ssh_rate.REFUSED,
        },
        "storage": storage(s),
        "terms": terms.public(terms.load()),
        "titles": terms.public_titles(terms.load()),
        "slurm": slurm_values(config),
        **schedule(config),
        "events": events(s) if slack or kept else {},
        "quota": quota_limits(config, s),
        "environment": environment(config),
        "threads": {"variables": threads(s.get("user_environment_cpu_knobs") or [])},
        "cluster": cluster(config),
        "partitions": parts,
        "qos": tiers,
        "tiers": tiers_by_kind(config, parts, tiers, policy),
        "names": names(s),
        "chat": {"channels": chat_channels(s), "admin_group": s.get("slack_admin_group")}
        if slack
        else {"kept": kept}
        if kept
        else {},
        "bot": bot(s, on) if svc["bot"] else {},
        "login": login_limits(config, s, on),
        "services": svc,
        "paths": paths(s, on),
        "reports": {field: s.get(key) for field, key in REPORTS.items()} if slack or kept else {},
        "report_titles": {field: cards.status_title(field) for field in REPORTS} if slack or kept else {},
        "schedules": {
            field: s.get(key)
            for field, key in SCHEDULES.items()
            if to_bool(s.get(SCHEDULE_SWITCHES[field], False))
        },
        "quotas": {"hosts": host_quotas(config), "inodes_per_tib": s.get("disk_quota_inodes_per_tib")},
    }
    return every


def public(every):
    """The keys and fields of EVERY that PUBLIC allows; nothing else."""
    out = {}
    for key, fields in PUBLIC.items():
        value = every.get(key)
        if key == "commands":
            out[key] = {c: {f: v for f, v in d.items() if f in fields} for c, d in (value or {}).items()}
        elif key == "environment":
            out[key] = [
                {f: e[f] for f in fields}
                for e in value or []
                if _path_or_url(e["login"]) and _path_or_url(e["job"])
            ]
        elif key in ("terms", "rules", "partitions", "qos"):
            out[key] = [{f: v for f, v in e.items() if f in fields} for e in value or []]
        elif key == "storage":
            out[key] = {
                m: {f: v for f, v in d.items() if f in STORAGE_FIELDS} for m, d in (value or {}).items()
            }
        elif key == "quota":
            out[key] = {
                m: {f: v for f, v in d.items() if f in QUOTA_FIELDS} for m, d in (value or {}).items()
            }
        elif key == "times":
            out[key] = {f: v for f, v in (value or {}).items() if isinstance(v, str) and TIME.fullmatch(v)}
        elif key == "windows":
            out[key] = {
                f: {edge: v[edge] for edge in ("start", "end")}
                for f, v in (value or {}).items()
                if isinstance(v, dict)
                and all(TIME.fullmatch(str(v.get(edge, ""))) for edge in ("start", "end"))
            }
        elif key == "events":
            out[key] = {f: v for f, v in (value or {}).items() if f in fields and v in CHANNEL_ROLES}
        elif fields is None:  # names the site chooses; the values are checked by kind
            out[key] = {f: v for f, v in (value or {}).items() if isinstance(v, str) and DATE.fullmatch(v)}
        else:
            out[key] = {f: v for f, v in (value or {}).items() if f in fields}
    return out


def render(data):
    return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


# Public keys a site may keep private by its own guard rules: left out, never refused.
# The partitions and QoS tables name partitions and QoS, which some sites publish (their
# pages show the tables) and others keep to `sq` and `qos` (their sensitive-patterns
# refuse the names).
KEPT_BY_RULES = ("partitions", "qos")


def kept_private(data, config):
    """DATA with what the site's own guard rules keep private left out, and the problems
    left over. The site's sensitive-patterns (beside its config, read as its public
    repositories read them: --site-public) is the one list of what a site keeps to itself;
    data/site.json is public, so a value one of its rules matches is a leak. A key of
    KEPT_BY_RULES that a rule matches is left out (the site keeps it private); any other
    is a problem, named by key and rule, never by the value (the partitions
    table published names a site's rules refuse)."""
    patterns = Path(config or "") / "sensitive-patterns"
    if not config or not patterns.is_file():
        return data, []
    import sensitive_guard

    rules = sensitive_guard.load_site_rules(patterns, site_public=True)
    out, problems = dict(data), []
    for key, value in data.items():
        text = render(value)
        hit = next((r.name for r in rules if r.regex.search(text)), None)
        if hit and key in KEPT_BY_RULES:
            out.pop(key)
        elif hit:
            problems.append(f"{key}: {hit} matches what the public data would say; it is the site's to keep")
    return out, problems


def site_mismatches(public_file, config):
    """What the docs site says of itself (the zensical.toml beside its data/ directory)
    against what the cluster says of it: its site_url against cluster_info.docs_url
    (where the login banner, the bot and the agent rules send people; neither read the
    other, unchecked), and its site_name against the cluster's names (the
    guide's title, cluster_tools.site.names; each site had a name of its own).
    A message for each that differs where both are set."""
    toml = Path(public_file).resolve().parents[1] / "zensical.toml"
    if not toml.is_file() or not config:
        return []
    s = settings(config)
    url = (s.get("cluster_info") or {}).get("docs_url") or ""
    project = tomllib.loads(toml.read_text()).get("project") or {}
    out = []
    site = project.get("site_url") or ""
    if url and site and site.rstrip("/") != str(url).rstrip("/"):
        out.append(f"{toml}: site_url {site} is not cluster_info.docs_url {url} (the site config)")
    guide = names(s).get("guide")
    if guide and project.get("site_name") != guide:
        out.append(
            f"{toml}: site_name {project.get('site_name')!r} is not {guide!r}, from cluster_info.title"
        )
    return out


def main(argv=None):
    ap = cli.parser(__doc__)
    ap.add_argument("--config", default=os.environ.get("DEEPOPS_CONFIG_DIR", str(ROOT / "config")))
    ap.add_argument("--public", required=True)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    config = args.config
    if not Path(config).is_dir():
        # Without it every fact would be deepops' own default, published as the cluster's.
        print(f"site_facts: no site config at {config} (--config, DEEPOPS_CONFIG_DIR)", file=sys.stderr)
        return 2
    data, leaks = kept_private(public(facts(config)), config)
    path, text = Path(args.public), render(data)
    mismatches = leaks + site_mismatches(path, config)
    for mismatch in mismatches:
        print(mismatch, file=sys.stderr)
    if mismatches:
        return 1
    if not args.check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    elif not path.exists() or path.read_text() != text:
        print(f"{path} is stale: run scripts/docs/site_facts.py and commit it", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
