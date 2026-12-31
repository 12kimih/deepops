#!/usr/bin/env python3
"""Fill the generated blocks in a docs site's pages from its data/site.json, the facts the
cluster's code and config hold (written there by scripts/docs/site_facts.py).

A page marks a block

    <!-- BEGIN GENERATED: options:sq -->
    <!-- END GENERATED: options:sq -->

and this script writes its body; a hand edit inside a block is overwritten. A single
value sits inline, both markers on its line, so it reads inside a sentence or a list item
(a marker on a line of its own would end a list item):

    유예 시간은 <!-- BEGIN GENERATED: slurm:preempt_grace_seconds -->120<!-- END GENERATED: slurm:preempt_grace_seconds -->초입니다.

The docs-site hook (docs_site.py check) fails on a page whose block no longer matches the data;
docs_site.py check --fix (the docs-site hook) writes them.

A block that names what the cluster does not run is refused, with what to do (off()): the
Slack channels and reports where people do not use the cluster's Slack (services.slack),
the bot's command where it runs no bot, its collaboration folder and shared data requests
where there is no shared space (services.shared_space), as the shared data's paths.

Generators:
  options:CMD     the options of the cluster command CMD (CMD:SUB of its subcommand SUB), as a table
  options:all     every cluster command's options, and each subcommand's, under a heading each
  command:CMD     the cluster command CMD (CMD:SUB: its subcommand, `usage storage`), as code: a
                  page names one only through this, so it never names a command the cluster
                  does not have
  command:CMD:what, command:CMD:SUB:what  what it shows, its Korean summary
  policy:FIELD    one value of site.json policy; warn_percent is warn_fraction as a percent;
                  gpus_per_node the allowed GPUs per node as a list (1, 2, 4, 8);
                  gpus_by_partition the partitions with counts of their own, a list item
                  each (- `p`: 8)
  policy:ports    whether outside reaches a port opened here, and how to reach a server
  storage:M:seq, storage:M:random
                  how fast the filesystem at M reads and writes (site.json storage, its
                  measured model): sequential in GiB/s, random in operations a second
  partitions:table
                  the partitions people see (site.json partitions) as a table: each one's
                  time limit, nodes, GPUs a node (the counts it alone takes, policy
                  gpus_by_partition), the QoS it takes where a partition names them, and
                  where they differ its priority tier and, where partitions preempt by
                  tier, whether its jobs may be preempted
  partitions:hardware
                  what a node of each partition has (site.json partitions): its nodes,
                  CPUs (hardware threads, as Slurm counts them), memory and GPUs, the
                  most one of its nodes declares
  qos:table       the QoS people's jobs run on (site.json qos) as a table: each one's
                  partitions, priority tier, the QoS it preempts, time limit (a line for each group
                  of partitions where they differ in it), the CPUs a
                  person may hold, how a job gets it (by its time limit, as the GPU
                  partitions' default, else named with --qos) and the jobs a person may
                  run at once where a license caps it
  qos:kinds       what a job gets on each QoS (site.json tiers), a table for the jobs without
                  GPUs and one for those with them, or one for both where they are alike:
                  its longest time, the limits, who preempts whom; no partition is named
  qos:by-time     the QoS a CPU job gets by its --time, inline (하루 이하는 `high`, 하루
                  초과는 `low`): the steps of qos:table's by_time
  submit:refusals the refusals of a submission the cluster's own limits give (the cap on
                  queued jobs, the submit holds), each a section with what to do
  date:NAME       one announced date (the site's schedule); in notices only (docs/news/)
  day:NAME        the same with its weekday, as the notices write it: 2026-11-25(수)
  time:NAME       a day and an hour of the schedule (site.json times): 2026-12-09(수) 10:00
  window:NAME     a window of the schedule (site.json windows): 2026-12-09(수) 02:00부터
                  03:00까지; window:NAME:start, :end one edge of it: 2026-12-09(수) 02:00
  quota:MOUNT:F   a limit of the filesystem at MOUNT: block_hard, block_warn (10 TiB),
                  inode_hard, inode_warn (5,000만 개), exception (the most an approved
                  exception gives there); quota:ratio, the files a TiB allows
  quota:exception:F  its terms: factor (1.5), days, people (at once), per_team
  term:ID         the glossary's one word for the entry ID (site.json terms, deepops'
                  terms_ko.yml): term:idle_job, a job with an allocated GPU that sat idle
  rule:ID         the rule ID of the cluster's rule register (site.json rules, deepops'
                  cluster_tools.rules: what `usage` and the DMs act on) as a sentence, its
                  values the register's: gpu-idle (the idle hours, the cancel and the notice
                  after it, or where it shows when no cancel is in force), scratch-purge, ssh-rate,
                  queued-jobs, io-heavy (the share while the storage is slow, the time
                  added up and the cancel, told after), outbound-connections, and the forbidden ones
                  (below); a rule the cluster does not run says so, or nothing. How a
                  person is told is the cluster's (services.notify: TOLD, "DM으로" or "메일로";
                  none: nobody is told, so no sentence promises a notice or a repeat, and
                  each says the measure comes with no notice)
  rule:io-heavy:share, :nodes, :over, :slow, :mean, :spared, :window, :notice, :cancel,
                  :targets
                  one figure of the I/O rule as a notice lists it: 25%, 3대, 15분, 0.1초, 5분, 5%,
                  3시간, 15분, 1시간
  rule:gpu-idle:told, :cancel, :level
                  one figure of the rule on jobs leaving their GPUs idle: 2시간, 2시간, 5% 이하
  rule:scratch-purge:fill
                  how full /scratch is before its purge removes anything: 80%
  rule:outbound-connections
                  the limit on new connections (SSH and every port but the web's)
                  to one outside address
  rule:gpu-outside-job, rule:process-outside-job, rule:container-outside-slurm, rule:tunnel
                  that the thing is forbidden, and who is told
  rule:login-leftovers
                  what a login node keeps of what people leave running, then each kind
                  of leftover it cleans (or only records, on report) with its span
  rule:login-load
                  what a login node's load rule ends: a program that keeps asking Slurm,
                  a tool that weighs a tree on the shared storage, each with its threshold
  rule:ID:forbids 금지 for one of those, as a notice lists it
  rule:ID:title, rule:ID:title_en, rule:ID:check
                  the rule's title, the title `usage` shows in the terminal (English), and
                  the command that shows a person where they stand
  env:table       the users' environment variables: each with its value in a login and
                  in a job (the cluster's one list, user_environment)
  env:NAME        the login value of the variable NAME, inline
  threads:section the variables the cluster sets to a login's or a job's share of CPUs
                  (site.json threads, deepops' one knob table), as a section with a
                  table, or nothing when it sets none
  models          the shared model cache as a sentence: where it is (SHARED_HF_HUB_CACHE,
                  read by naming it; each person's own HF_HUB_CACHE stays theirs), or
                  that there is none
  chat:channels   the Slack channels people use, as a table: each name (the cluster's)
                  and its line (guides/<role>.md table:, channels.py)
  service:dashboards
                  the dashboards Grafana shows, each as Folder > Title with what it is
                  for, or that there is no web dashboard
  service:dashboard
                  how people open the monitoring dashboard, as the cluster runs it
                  (site.json services), or that there is none; no address
  service:job_notices
                  what --mail-type does: a DM to the job's owner (services.job_notices, told()),
                  muted from the bot's Home tab when the bot runs, or nothing
  paths:shared_data the shared data folders, as paths
  chat:ROLE       the Slack channel of ROLE (announce, help, status, admin), as code
  rule:sessions   the QoS srun and salloc GPU sessions are held to at submission
                  (policy.session_qos), or nothing where none is asked
  quota:section   the per-person disk limits (what happens at one, the warning, a table),
                  or that there are none: it appears when the cluster sets limits
  quota:each:M    "사용자당 5 TB까지 쓸 수 있고, " for mount M, or nothing
  bot:section, bot:unban, bot:leave, bot:data, bot:project, bot:join, bot:unban_agents
                  the /<cluster> command's requests, or whom to ask where the cluster runs
                  no bot (site.json services.bot) or the bot does not take that request
                  (bot.subcommands); bot:data and bot:project only with the
                  shared space
  login:limits    the login nodes' per-person limits as a sentence (CPUs, memory,
                  processes), or that none is set
  login:private_dirs
                  that each person has their own /tmp and /var/tmp on a login node, from
                  the maintenance window that turns them on, or nothing
  login:limits:parts
                  the same limits alone, as a notice lists them: CPU 16개, 메모리 32 GiB
  bot:command     the cluster bot's slash command
  bot:subcommands the cluster bot's slash command and subcommands as a table, with their
                  Korean help
  commands:json   the cluster commands that print --json (theirs or a subcommand's), as
                  code: the agent rules send agents to it
  agents:prompt   the agent rules as agents get them (agent_rules.prompt: the site's
                  snippets/agent-prompt.md), in one code block for the people's page to
                  show and copy; its links as written (the export makes them absolute)
  agents:conduct  what no agent does on a shared cluster, the same on every site: holding
                  GPUs to be first, keeping them idle or reserved, gaming or getting in the
                  way of the scheduler or the cluster's checks (load made only to pass a
                  check is itself a breach), anything else that hinders others; that each
                  is strictly forbidden and sanctioned, refused even when the user asks; and
                  that the user who runs the agent answers for all it does. The agent
                  rules carry it (checks.agent_conduct)
  commands:table  the cluster's own commands (sq, qos, ...) as a table, with their Korean
                  summaries (site.json commands)
  section:DIR     the pages of the navigation section in DIR/, its index left out, each
                  linked with its title and first sentence (llms.summary)
  name:FIELD      one of the cluster's names (site.json names): name (the system ID),
                  title, title_ko, guide; a page writes the cluster's name only this way
  slurm:FIELD     one value of site.json slurm; slurm:FIELD:span the same in seconds as the
                  pages say a span: 하루, 7일
  slurm:preempt_signal:now|signal|cell
                  what a preempted job gets at once (slurm.preempt_user_signal), as a
                  sentence on the preemption, a sentence on --signal, a table cell
  reports:NAME    when the status channel's report NAME runs (site.json reports), as
                  the channels' guides say it (channels.py when): 매일 00:05

Standard library only.
"""

import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import urls  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "roles/cluster_tools_lib/files"))
# A count reads the same on a page as in the commands and the bot's messages.
from cluster_tools.render import count  # noqa: E402

# A block may sit indented in a list item: its body takes the BEGIN marker's indent.
BLOCK = re.compile(
    r"^([ ]*)(<!-- BEGIN GENERATED: (\S+) -->\n)(.*?)([ ]*<!-- END GENERATED: \3 -->)", re.S | re.M
)


def term(data, term_id):
    """The glossary's one word for the entry TERM_ID (site.json terms): a page writes a
    name the glossary owns through term:ID, so it changes with the glossary."""
    for entry in data.get("terms", []):
        if entry.get("id") == term_id:
            return entry["use"]
    raise SystemExit(f"term:{term_id}: the glossary has no such entry (site.json terms)")


def _command(data, name):
    """(entry, shown) of the cluster command NAME ("sq", or "usage:storage" for a
    subcommand, shown as "usage storage"), refused when the cluster has none of that name."""
    cmd, _, sub = name.partition(":")
    entry = data["commands"].get(cmd)
    if entry and sub:
        entry = next((s for s in entry.get("subcommands", []) if s["name"] == sub), None)
    if not entry:
        raise SystemExit(f"command:{name}: the cluster has no such command (site.json commands)")
    return entry, f"{cmd} {sub}".strip()


def options(data, command):
    rows = ["| 옵션 | 설명 |", "|---|---|"]
    for o in _command(data, command)[0]["options"]:
        flags = ", ".join(
            f"`{f}`" + (f" `{o['metavar']}`" if o["metavar"] and f.startswith("--") else "")
            for f in o["flags"]
        )
        shown = o["help"].replace("|", "\\|")  # a table cell's own bar
        if "default" in o:
            d = o["default"]
            shown += f" (기본: {('켬' if d else '끔') if isinstance(d, bool) else f'`{d}`'})"
        rows.append(f"| {flags} | {shown} |")
    return "\n".join(rows) + "\n"


def policy(data, field):
    p = data["policy"]
    if field == "gpus_per_node":
        return gpus_per_node(data) + "\n"
    if field == "gpus_by_partition":
        return gpus_by_partition(data)
    if field == "cpu_jobs_on_gpu_nodes":
        return cpu_jobs_on_gpu_nodes(data)
    if field == "warn_percent":
        return f"{round(p['warn_fraction'] * 100)}%\n"
    return f"{p[field]}\n"


def cpu_jobs_on_gpu_nodes(data):
    """The policy:cpu_jobs_on_gpu_nodes block: how many CPUs of one GPU node the jobs without
    GPUs may hold; without a number where the config does not know the nodes' cores. Refused
    where the site has no such limit: the page has nothing to say."""
    each = data["policy"].get("cpu_jobs_on_gpu_nodes", [])
    if each is None:
        return (
            "GPU를 요청하지 않은 잡(CPU 잡)은 GPU 노드에서 GPU 잡의 몫을 뺀 나머지 CPU를 함께 씁니다. "
            "지금 비어 있는 수는 `sq` 자원 표의 맨 오른쪽 `CPU` 열에 나옵니다. "
            "쓸 수 있는 수보다 많이 요청하면 제출이 거부되고, 그 노드에서 요청할 수 있는 수가 화면에 표시됩니다.\n"
        )
    if not each:
        raise ValueError(
            "policy.cpu_jobs_on_gpu_nodes is empty: no limit on CPU jobs on this site's GPU nodes"
        )
    most = f"최대 **{each[0]}개**" if len(each) == 1 else f"노드에 따라 최대 **{each[0]}~{each[-1]}개**"
    return (
        f"GPU를 요청하지 않은 잡(CPU 잡)은 GPU 노드 한 대에서 CPU를 {most}까지 쓸 수 있습니다. "
        "그 노드의 CPU 잡이 모두 함께 쓰는 수이며, 나머지 CPU는 GPU 잡의 몫입니다. "
        "더 많이 요청하면 제출이 거부되고, 그 노드에서 요청할 수 있는 수가 화면에 표시됩니다.\n"
    )


def gpus_per_node(data):
    """The allowed GPUs per node as the job rules list them: 1, 2, 4, 8. The rules explain
    them by each dividing the largest, so a list where one does not is refused."""
    counts = data["policy"]["gpus_per_node"]
    if not counts or any(max(counts) % n for n in counts):
        raise ValueError(
            f"policy.gpus_per_node {counts!r}: teach the job rules snippet and scripts/docs/site/blocks.py"
        )
    return ", ".join(str(n) for n in counts)


def gpus_by_partition(data):
    """The partitions that take only some GPU counts a node, a list item each, in the order
    of the partitions' table (slurm.conf's): "- `gpu-big`: 8". Refused when the site gives
    none, so a page never states an empty rule."""
    own = data["policy"].get("gpus_by_partition") or {}
    if not own:
        raise ValueError("policy.gpus_by_partition is empty: the site gives no partition its own GPU counts")
    listed = [r["name"] for r in data.get("partitions") or []]
    order = sorted(own, key=lambda name: (listed.index(name) if name in listed else len(listed), name))
    return "".join(f"- `{name}`: {', '.join(str(n) for n in own[name])}\n" for name in order)


def partitions_table(data):
    """The partitions:table block: a row a partition, a column only where it tells
    something (GPUs where a partition has them, the tier where tiers differ, preemption
    where partitions preempt by tier). Refused where the site gives none."""
    rows = data.get("partitions") or []
    if not rows:
        raise ValueError("partitions is empty: the site's slurm.conf gives no partition people see")
    own = data["policy"].get("gpus_by_partition") or {}
    gpus = any(r["gpus"] for r in rows)
    tiers = len({r["tier"] for r in rows}) > 1
    preempt = any(r["preemptible"] is not None for r in rows)
    qos = any(r.get("qos") for r in rows)
    heads = ["파티션", "최대 실행 시간", "노드"] + ["노드당 GPU"] * gpus + ["사용 가능한 QoS"] * qos
    heads += ["우선순위 단계"] * tiers + ["선점 대상"] * preempt
    lines = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    for r in rows:
        cells = [
            f"`{r['name']}`" + (" (기본)" if r["default"] else ""),
            _span(r["max_time_seconds"]) if r["max_time_seconds"] else "제한 없음",
            f"{r['nodes']}대",
        ]
        if gpus:
            counts = own.get(r["name"])
            n = r["gpus"]
            cells.append(
                f"{', '.join(f'{c}개' for c in counts)}만" if counts else (f"최대 {n}개" if n else "-")
            )
        if qos:
            cells.append(", ".join(f"`{q}`" for q in r.get("qos") or []) or "모두")
        if tiers:
            cells.append(str(r["tier"]))
        if preempt:
            cells.append("예" if r["preemptible"] else "아니요")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def partitions_hardware(data):
    """The partitions:hardware block: a row a partition, what one of its nodes has as
    slurm.conf declares it. Refused where the site gives no partition or no hardware."""
    rows = data.get("partitions") or []
    if not rows or not any(r.get("cpus") for r in rows):
        raise ValueError("partitions give no hardware: the site's slurm.conf declares no node's CPUs")
    gpus = any(r["gpus"] for r in rows)
    heads = ["파티션", "노드", "노드당 CPU", "노드당 메모리"] + ["노드당 GPU"] * gpus
    lines = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    for r in rows:
        cells = [
            f"`{r['name']}`",
            f"{r['nodes']}대",
            count(r["cpus"]),
            f"{round(r['memory_mb'] / 1024):,} GiB",
        ]
        if gpus:
            kinds = ", ".join(t.upper() for t in r.get("gpu_types") or [])
            cells.append(f"{kinds} {r['gpus']}장".strip() if r["gpus"] else "-")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _qos_how(q, longest):
    """How a job gets QoS Q: by its time limit (LONGEST: the longest one the other steps
    take, in seconds), as the GPU partitions' default, or named with --qos (by the people
    it is granted to alone); both ways where GPU jobs run on a QoS of the CPU jobs' too."""
    step = q["by_time"]
    if step and step["max_seconds"] is None:
        said = f"`--time`이 {_span(longest)}보다 긴 CPU 잡" if longest else "CPU 잡"
    elif step:
        said = f"`--time`이 {_span(step['max_seconds'])} 이하인 CPU 잡" + (
            " (`--time`을 지정하지 않은 잡 포함)" if step["first"] else ""
        )
    if step:
        if q["shared"]:
            named = f"`--qos={q['name']}` 옵션을 지정한 GPU 잡"
            said += ", " + (_qos_how({**q, "by_time": None}, longest) if q["gpu_default"] else named)
        return said
    if q["gpu_default"]:
        return "GPU 파티션에서 `--qos`를 지정하지 않은 잡"
    job = {("cpu",): "CPU 잡", ("gpu",): "GPU 잡"}.get(tuple(q.get("kinds") or ()), "잡")
    return f"`--qos={q['name']}` 옵션을 지정한 {job}" + (" (승인받은 사용자만)" if q["own"] else "")


def _longest(times):
    """A QoS's longest --time (site.json qos times): one figure, or a line for each group of
    partitions that has its own, for the one kind of job it is of where a partition has two."""
    names = {"cpu": "CPU", "gpu": "GPU"}
    said = [_span(t["seconds"]) if t["seconds"] else "제한 없음" for t in times]
    if len(times) == 1:
        return said[0]

    def on(t, p):
        return f"`{p}`" + "".join(f" {names[k]} 잡" for k in t.get("kinds", {}).get(p, []))

    return "<br>".join(f"{', '.join(on(t, p) for p in t['partitions'])}: {s}" for t, s in zip(times, said))


def qos_table(data):
    """The qos:table block: a row a QoS, a column only where it tells something (the
    CPUs a person may hold where a QoS caps them, the jobs at once where a license caps
    them). Refused where the site's accounting names none."""
    rows = data.get("qos") or []
    if not rows:
        raise ValueError(
            "qos is empty: the site's accounting file (slurm_accounting_file) names no QoS people use"
        )
    cpus = any(r["max_cpus_per_person"] is not None for r in rows)
    once = any(r["running_per_person"] for r in rows)
    longest = max((r["by_time"]["max_seconds"] or 0 for r in rows if r["by_time"]), default=0)
    heads = ["QoS", "파티션", "단계", "선점하는 QoS", "최대 실행 시간"] + ["사용자당 CPU"] * cpus
    heads += ["사용자당 동시 실행 잡"] * once + ["대상 잡"]
    lines = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    for r in rows:
        cells = [
            f"`{r['name']}`",
            ", ".join(f"`{p}`" for p in r["partitions"]) or "-",
            str(r["tier"]),
            ", ".join(f"`{p}`" for p in r["preempt"]) or "없음",
            _longest(r["times"]),
        ]
        if cpus:
            only = " (CPU 잡만 집계)" if r["shared"] and r["cpus_of_cpu_jobs"] else ""
            cells.append(
                f"{r['max_cpus_per_person']:,}개{only}" if r["max_cpus_per_person"] is not None else "-"
            )
        if once:
            n, group = r["running_per_person"], r["shares_license"]
            cells.append(
                (
                    "-"
                    if not n
                    else f"{n}개"
                    if len(group) < 2
                    else f"{', '.join(f'`{g}`' for g in group)} 합산 {n}개"
                )
                + (" (GPU 잡만 집계)" if n and r["shared"] else "")
            )
        cells.append(_qos_how(r, longest))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


KINDS = {"cpu": "CPU 잡", "gpu": "GPU 잡"}


def _tiers(rows, jobs, sessions):
    """A table of ROWS (site.json tiers, one kind), whose jobs are called JOBS: a column only
    where it tells something. SESSIONS: submit holds the GPU sessions to some QoS."""

    def others(names):
        return f"{', '.join(f'`{n}`' for n in names)} QoS의 {jobs}" if names else "없음"

    columns = [
        ("QoS", lambda q: f"`{q['name']}`" + (" (기본값)" if q["default"] else "")),
        ("최대 실행 시간", lambda q: _span(q["max_seconds"]) if q["max_seconds"] else "제한 없음"),
    ]
    if any(q["max_cpus_per_person"] is not None for q in rows):
        columns.append(("사용자당 CPU 한도", lambda q: "제한 없음" if q["max_cpus_per_person"] is None
                        else f"{q['max_cpus_per_person']:,}개"))  # fmt: skip
    if any(q["team_gpus"] for q in rows):
        columns.append(("GPU 한도", lambda q: "팀별 한도" if q["team_gpus"] else "제한 없음"))
    if sessions:
        named = "`sbatch`, `srun`, `salloc`"
        columns.append(("GPU 잡 제출 방법", lambda q: named if q["sessions"] else "`sbatch`"))
    columns += [
        ("이 잡이 선점하는 잡", lambda q: others(q["preempts"])),
        ("이 잡을 선점하는 잡", lambda q: others(q["preempted_by"])),
    ]
    lines = ["| " + " | ".join(head for head, _ in columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(cell(q) for _, cell in columns) + " |" for q in rows]
    return "\n".join(lines) + "\n"


def qos_kinds(data):
    """The qos:kinds block: a table for each kind of job, or one where both kinds get the same."""
    tiers = {kind: rows for kind, rows in (data.get("tiers") or {}).items() if rows}
    if not tiers:
        raise ValueError(
            "tiers is empty: the site's accounting file (slurm_accounting_file) names no QoS people use"
        )
    held = any(q["sessions"] for q in tiers.get("gpu") or [])
    if len(tiers) == 2 and tiers["cpu"] == tiers["gpu"]:
        return _tiers(tiers["gpu"], "잡", held)
    return "\n".join(
        f"**{KINDS[kind]}**\n\n{_tiers(rows, KINDS[kind], held and kind == 'gpu')}"
        for kind, rows in tiers.items()
    )


def qos_by_time(data):
    """The qos:by-time block: each QoS a CPU job gets by its time limit, shortest first,
    the open last step as past the longest one. Refused where no QoS goes by time."""
    steps = sorted((q for q in data.get("qos") or [] if q["by_time"]),
                   key=lambda q: (q["by_time"]["max_seconds"] is None, q["by_time"]["max_seconds"] or 0))  # fmt: skip
    if not steps:
        raise ValueError("qos: no QoS goes by a job's time limit (the submit policy's time_qos)")
    said, longest = [], 0
    for q in steps:
        top = q["by_time"]["max_seconds"]
        if top is None:
            said.append(f"{_span(longest)} 초과는 `{q['name']}`" if longest else f"`{q['name']}`")
        else:
            said.append(f"{_span(top)} 이하는 `{q['name']}`")
            longest = top
    return ", ".join(said)


def qos_spans(data):
    """The time limits by which a CPU job gets its QoS, as qos:by-time says them."""
    return {_span(q["by_time"]["max_seconds"]) for q in data.get("qos") or []
            if q["by_time"] and q["by_time"]["max_seconds"]}  # fmt: skip


def command(data, name):
    """The cluster command NAME as code, refused when the cluster has none of that name."""
    return f"`{_command(data, name)[1]}`"


def command_names(data):
    """Every cluster command and subcommand, as _command names them, in order."""
    return [n for c in sorted(data["commands"])
            for n in [c, *(f"{c}:{s['name']}" for s in data["commands"][c].get("subcommands", []))]]  # fmt: skip


def options_all(data):
    """Every cluster command's options, and each subcommand's, under a heading of its own."""
    return "\n".join(f"#### {command(data, n)}의 옵션\n\n" + options(data, n) for n in command_names(data))


def _about(n):
    """N to two significant figures, as a page says 'about': 1587 -> 1,600, 483 -> 480."""
    digits = len(str(int(n)))
    return f"{int(round(n, 2 - digits)) if digits > 2 else int(n):,}"


def storage(data, mount, kind):
    """How fast the filesystem at MOUNT reads and writes (site.json storage): KIND seq in
    GiB/s, random in operations a second, both rounded as 'about'."""
    s = (data.get("storage") or {}).get(mount)
    if s is None:
        raise SystemExit(f"storage:{mount}: the site measured no such filesystem (site.json storage)")
    if kind == "seq":
        return f"읽기 약 {s['read_bps'] / 2**30:.1f} GiB/s, 쓰기 약 {s['write_bps'] / 2**30:.1f} GiB/s"
    if kind == "random":
        return f"읽기 초당 약 {_about(s['read_iops'])}번, 쓰기 초당 약 {_about(s['write_iops'])}번"
    raise SystemExit(f"unknown generated block: storage:{mount}:{kind}")


def _queued_cap(cap):
    """The cap on one person's queued and running jobs, as every page says it."""
    return (
        f"대기 중인 잡과 실행 중인 잡을 합쳐 한 사람이 **{cap:,}개**까지 제출할 수 있습니다. "
        "배열 잡은 태스크 수만큼 셉니다."
    )


def submit_refusals(data):
    """The refusals the cluster's own limits give a submission, each a section: the cap on
    queued and running jobs (policy.max_submit_jobs), and with the submit holds the end of
    a membership and a disk hard limit, each quoted as it begins (site.json messages)."""
    p, m = data["policy"], data.get("messages", {})
    out = []
    if p.get("max_submit_jobs"):
        out.append("### `Job violates accounting/QOS policy`\n\n"
                   f"제출 잡 한도를 넘어 제출이 거부되었습니다. {_queued_cap(p['max_submit_jobs'])} "
                   "먼저 제출한 잡이 끝나기를 기다리거나 필요 없는 잡을 취소한 뒤 다시 제출하세요. "
                   "지금 내 잡 수는 `squeue --me -h -r | wc -l`로 확인할 수 있습니다.\n")  # fmt: skip
    if p.get("submit_holds"):
        out.append(f"### `{m['hold_ended']}`\n\n"
                   "계정 종료일이 지나 새 잡을 제출할 수 없습니다. 이미 실행 중인 잡은 계속 실행됩니다. "
                   "로그인은 메시지에 적힌 날까지 할 수 있으니 그 전에 파일을 옮겨 주세요. "
                   "종료일이 잘못되어 있으면 관리자에게 알려 주세요.\n")  # fmt: skip
        if p.get("submit_holds_disk"):
            out.append(f"### `{m['hold_disk']}`\n\n"
                       "메시지에 적힌 공간이 용량이나 파일 수 한도에 도달했습니다. 공간을 비울 때까지 그곳에 파일을 더 쓸 수 없고 "
                       "새 잡도 제출할 수 없습니다. 이미 실행 중인 잡은 계속 실행됩니다. "
                       f"{command(data, 'usage:storage')}로 사용량{folders_weighed(data, '과 정리 후보 폴더')}"
                       f"{'를' if data['services'].get('folders_weighed') else '을'} 확인해 공간을 비우세요. "
                       "비우고 나면 곧 다시 제출할 수 있습니다.\n")  # fmt: skip
    return "\n".join(out) or "\n"


# How the cluster tells a person of a rule (services.notify, the site's
# cluster_notify_medium): as the sentences say it. none: nobody is told (deepops
# cluster_tools.notices NONE), and no sentence says a notice comes.
TOLD = {"slack": "DM으로", "email": "메일로"}
NONE = "none"


def notify(data):
    """How the cluster tells a person (services.notify): slack, email or none."""
    medium = data["services"]["notify"]
    if medium not in TOLD and medium != NONE:
        raise ValueError(f"services.notify {medium!r}: one of {sorted([*TOLD, NONE])}")
    return medium


def tells(data):
    """Whether the cluster tells a person of a rule at all (services.notify not none)."""
    return notify(data) != NONE


def told(data):
    """How a person is told, as a sentence says it: "DM으로", "메일로". A sentence of a
    cluster that tells nobody never asks (tells)."""
    if not tells(data):
        raise ValueError("services.notify is none: nobody is told, and no sentence says how")
    return TOLD[notify(data)]


def rule(data, rule_id):
    """The entry RULE_ID of the cluster's rule register (site.json rules)."""
    for entry in data.get("rules", []):
        if entry["id"] == rule_id:
            return entry
    raise SystemExit(f"rule:{rule_id}: the cluster has no such rule (site.json rules)")


def _hours(hours):
    """HOURS as the pages say a span: 2 -> 2시간, 0.5 -> 30분, 1.5 -> 1시간 30분."""
    minutes = round(hours * 60)
    h, m = divmod(minutes, 60)
    return " ".join(part for part in (f"{h}시간" if h else "", f"{m}분" if m else "") if part)


def _span(seconds):
    """SECONDS as the pages say a span: whole days in days (하루, 7일), under a minute in seconds, else hours."""
    if seconds < 60:
        return f"{seconds}초"
    days, rest = divmod(seconds, 86400)
    if days and not rest:
        return "하루" if days == 1 else f"{days}일"
    return _hours(seconds / 3600)


# What a preempted job gets at once, as slurm.conf says (site.json
# slurm.preempt_user_signal, PreemptParameters=send_user_signal): each form a page uses.
PREEMPT_SIGNAL = {
    "now": {
        True: "잡이 선점되면 Slurm이 `--signal`로 지정한 신호를 즉시 보냅니다. 지정하지 않았다면 모든 프로세스에 **SIGTERM**을 보냅니다.",
        False: "잡이 선점되면 Slurm이 잡의 모든 프로세스에 **SIGTERM**을 즉시 보냅니다.",
    },
    "signal": {
        True: "Slurm은 `--signal`로 지정한 신호를 시간이 만료되기 전에도, 잡이 선점될 때도 보냅니다. 선점될 때는 `SIGTERM` 대신 이 신호를 즉시 보냅니다.",
        False: "Slurm은 `--signal`로 지정한 신호를 시간이 만료되기 전에만 보내고, 잡이 선점될 때는 보내지 않습니다.",
    },
    "cell": {
        True: "`--signal`로 지정한 신호(없으면 `SIGTERM`) 즉시 전달, 유예 시간 뒤 종료",
        False: "`SIGTERM` 즉시 전달, 유예 시간 뒤 종료",
    },
}


def preempt_signal(data, form):
    """FORM of what a preempted job gets at once (PREEMPT_SIGNAL)."""
    if form not in PREEMPT_SIGNAL:
        raise SystemExit(f"unknown generated block: slurm:preempt_signal:{form}")
    return PREEMPT_SIGNAL[form][bool(data["slurm"].get("preempt_user_signal"))] + "\n"


def json_commands(data):
    """The cluster commands with a --json option, on themselves or a subcommand."""

    def has(e):
        return any("--json" in o["flags"] for o in e.get("options") or [])

    names = [
        c
        for c, e in sorted(data["commands"].items())
        if has(e) or any(has(s) for s in e.get("subcommands") or [])
    ]
    if not names:
        raise SystemExit("commands:json: no cluster command prints --json (site.json commands)")
    return ", ".join(f"`{c}`" for c in names)


def idle_rule(data):
    """The rule on jobs leaving their GPUs idle: the idle hours, and whether a job is then
    cancelled (cluster_cancel_idle_gpus on enforce) and its owner told after; no notice
    comes before. On report or off, where the person sees it. Neither the level a GPU
    counts as used from nor how its time restarts is said (checks.evasion)."""
    r = rule(data, "gpu-idle")
    v = r["values"]
    if not r["active"]:
        return "\n"
    idle = f"할당받은 GPU 중 **한 장이라도** 쓰지 않은 채 **{_hours(v['slurm_usage_report_idle_hours'])}**이 지나면"
    faulty = "냉각 불량 등 이상이 감지된 GPU는 제외합니다.\n"
    if v.get("cluster_cancel_idle_gpus", "enforce") != "enforce":
        return f"{idle} {command(data, 'usage:gpu')}에 표시됩니다. {faulty}"
    if not tells(data):
        return f"{idle} 잡이 **자동으로 취소**됩니다. {faulty}"
    return f"{idle} 잡을 **자동으로 취소**한 뒤 알려 드립니다. {faulty}"


def scratch_rule(data):
    """The purge of the scratch space: unused for the stale days, told, removed after the
    grace days; with a fill level, only while the space is fuller, unused longest first.
    Collaboration folders kept from it (scratch_space_projects_kept) are said where the
    cluster has them."""
    r = rule(data, "scratch-purge")
    if not r["active"]:
        return "오래 쓰지 않은 파일도 자동으로 정리하지 않습니다.\n"
    v = r["values"]
    kept = (" 공동작업 폴더 안의 파일은 정리하지 않습니다."
            if v.get("scratch_space_projects_kept") and data["services"].get("shared_space") else "")  # fmt: skip
    unused, fill = (
        f"**{v['scratch_space_stale_days']}일 동안 아무도 읽거나 쓰지 않은 파일**을",
        v.get("scratch_space_purge_above_fill"),
    )
    which = f"사용률이 **{_percent(fill)}**를 초과하면 {unused} 오래 쓰지 않은 것부터" if fill else unused
    if not tells(data):  # nobody told: listed, then removed the grace days later
        return (
            f"{which} 정리 목록에 올리고 **{v['scratch_space_grace_days']}일 뒤**에 정리합니다. "
            f"필요한 파일은 그 전에 다른 공간으로 옮기세요. 정리 예정 파일은 {command(data, 'usage:storage')}로 확인하세요.{kept}\n"
        )
    return (
        f"{which} {told(data)} 알려 드리고 **{v['scratch_space_grace_days']}일 뒤**에 정리합니다. "
        f"필요한 파일은 그 전에 다른 공간으로 옮기세요.{kept}\n"
    )


def scratch_figures(data):
    """fill: how full the scratch space is before its purge removes anything."""
    fill = rule(data, "scratch-purge")["values"].get("scratch_space_purge_above_fill")
    return {"fill": _percent(fill)} if fill else {}


def ssh_rate_rule(data):
    """The rule on how often one person opens new SSH sessions (ssh_rate_mode: refuse,
    or warn, which only counts and shows). No notice comes at the warning level: the page says none."""
    r = rule(data, "ssh-rate")
    if not r["active"]:
        return "새 SSH 접속 횟수에는 한도가 없습니다.\n"
    v = r["values"]
    text = (
        f"한 사람이 새 SSH 접속을 **{v['ssh_rate_window_minutes']}분에 "
        f"{count(v['ssh_rate_refuse_sessions'], '번')}** 넘게 열면"
    )
    if v["ssh_rate_mode"] != "refuse":
        return text + f" {command(data, 'usage:login-node')}에 표시됩니다. 접속은 계속할 수 있습니다.\n"
    longest = _minutes(v["ssh_rate_block_max_minutes"])
    factor, hours = v.get("ssh_rate_block_factor", 1), v.get("ssh_rate_repeat_hours", 0)
    grows = (
        f" {hours:g}시간 안에 다시 차단되면 차단 시간이 {factor:g}배씩 늘어나 최대 {longest}까지 길어집니다."
        f" 차단된 동안 계속 시도해도 늘어납니다."
        if factor > 1 and hours
        else f" 차단된 동안 계속 시도하면 차단 시간이 최대 {longest}까지 늘어납니다."
    )
    return (
        text + f" **{v['ssh_rate_block_minutes']}분 동안 새 접속이 차단**됩니다.{grows}"
        " 이미 열어 둔 접속은 끊기지 않습니다.\n"
    )


def _minutes(minutes):
    """MINUTES as the page says a limit: whole hours in hours, else minutes."""
    minutes = int(minutes)
    return f"{minutes // 60}시간" if minutes >= 60 and minutes % 60 == 0 else f"{minutes}분"


def queued_rule(data):
    """The cap on one person's queued and running jobs (policy.max_submit_jobs)."""
    cap = data["policy"].get("max_submit_jobs")
    if not cap and data["policy"].get("accounting_known") is False:
        # Accounting deepops does not write: its caps are Slurm's, which usage submit reads.
        return "제출 잡 한도는 `usage submit`으로 확인하세요. 배열 잡은 태스크 수만큼 셉니다.\n"
    if not rule(data, "queued-jobs")["active"] or not cap:
        return "제출할 수 있는 잡 수에는 한도가 없습니다.\n"
    return f"{_queued_cap(cap)}\n"


def running_rule(data):
    """What one person's jobs may hold at once, by the limits of the QoS and the accounts
    (Slurm's own: the figures are on the page of the QoS, and in `qos`)."""
    if not rule(data, "running-limits")["active"]:
        return ""
    if data["policy"].get("running_limits") is False:
        return "한 사람이 동시에 실행하는 잡 수와 자원에는 한도가 없습니다.\n"
    teams = any(q.get("team_gpus") for kind in (data.get("tiers") or {}).values() for q in kind)
    held = "한 사람이나 한 팀이 동시에 쓰는 자원" if teams else "한 사람이 동시에 실행하는 잡 수와 자원"
    return (
        f"{held}에는 QoS마다 한도가 있습니다. 한도는 {command(data, 'qos')}로 확인하세요. "
        "한도에 도달하면 다음 잡은 실행 중인 잡이 끝날 때까지 **대기**합니다.\n"
    )


def _percent(fraction):
    """FRACTION as a percentage, to one decimal where it is not whole: 25%, 6.6%."""
    return f"{round(fraction * 100, 1):g}%"


def idle_figures(data):
    """The figures of the rule on jobs leaving their GPUs idle, as a notice's noun phrases
    say them (the register's values): told, the idle hours (the name kept for the pages
    that use it); level; with the cancel on enforce, cancel, the same hours."""
    v = rule(data, "gpu-idle")["values"]
    level = v.get("slurm_usage_report_idle_util_threshold", 0)
    out = {
        "told": _hours(v["slurm_usage_report_idle_hours"]),
        "level": f"{level:g}%{'' if level == 0 else ' 이하'}",
    }
    if v.get("cluster_cancel_idle_gpus", "enforce") == "enforce":
        out["cancel"] = out["told"]
    return out


def _seconds(seconds):
    """SECONDS as the pages say a response time: 0.1 -> 0.1초."""
    return f"{seconds:g}초"


def io_figures(data):
    """The I/O rule's figures as the pages say them (the register's values): share, nodes
    (how many computing nodes are slow at once), over
    (how long the share and the slow nodes are looked at), slow (the response time over
    which a node counts as slow, when every measured filesystem has the same), mean (how
    long that response time is averaged) and spared (the share under which a job or a
    process is never cancelled); notice, the time held from which a person is named in
    the status channel's hourly line and warned by `usage io` (io_minutes); with a cancel the
    window the time is added up over, the cancel's time and what it cancels (targets: the
    jobs, the login node's processes, as each switch is on enforce and, for the processes,
    where the rule runs on a login node)."""
    v = rule(data, "io-heavy")["values"]
    out = {
        "share": _percent(v["slurm_usage_report_io_share"]),
        "nodes": f"{v.get('slurm_usage_report_io_slow_nodes', 1)}대",
    }
    for name, key in (("over", "io_over_minutes"), ("mean", "io_slow_minutes")):
        if v.get(key):
            out[name] = _hours(v[key] / 60)
    slow = set((v.get("io_slow_seconds") or {}).values())
    if len(slow) == 1:
        out["slow"] = _seconds(slow.pop())
    if v.get("io_cancel_spared_share"):
        out["spared"] = _percent(v["io_cancel_spared_share"])
    out["notice"] = _hours(v["slurm_usage_report_io_minutes"] / 60)
    after = v.get("slurm_usage_report_io_cancel_after_hours", 0)
    if after:
        out.update(window=_hours(v["slurm_usage_report_io_cancel_window_hours"]), cancel=_hours(after))
        # A switch on report lists without ending anything: not said as cancelled.
        ended = [name for key, name in (("slurm_usage_report_io_cancel_jobs", "잡"),
                                        ("slurm_usage_report_io_end_processes", "로그인 노드 프로세스"))
                 if v.get(key, "enforce") == "enforce" and (name == "잡" or v.get("io_logins_ended", True))]  # fmt: skip
        if ended:
            out["targets"] = "내 " + "과 ".join(ended)
    return out


def io_rule(data):
    """The rule on one person's share of a shared filesystem's I/O while its clients are
    slow, in the notice's terms: what 과다 점유 is (the share, the slow response), the
    time added up, and with a cancel what is cancelled, in which order, and the DM after
    it, the rule's only one (no DM ahead of the cancel). The cancel's
    guards only ever spare a job, so they are not listed."""
    r = rule(data, "io-heavy")
    if not r["active"]:
        return "공유 스토리지 I/O는 사용자별로 따로 알리거나 제한하지 않습니다.\n"
    f = io_figures(data)
    mounts = (
        ", ".join(f"`{m}`" for m in r["values"].get("io_mounts") or data.get("storage", {}))
        or "공유 스토리지"
    )
    # A share is of the disks' busy time where the cluster sees them, else (a parallel
    # filesystem, whose servers have them) of the bytes or the files' operations, the larger.
    shared = r["values"].get("io_shared_mounts") or []
    if shared and set(shared) >= set(r["values"].get("io_mounts") or []):
        base = f"{mounts}에서 모두가 읽고 쓴 데이터의 양과 파일을 열거나 만드는 등의 작업 횟수 중"
        larger = "비율(둘 중 큰 값)"
    else:
        base, larger = f"{mounts} 디스크 사용 시간 중", "비율"
    over = f"최근 {f['over']} 평균 " if "over" in f else ""
    slow = f"**{f['slow']}**보다 느린" if "slow" in f else "느린"
    head = (
        f"**I/O 점유율**은 {base} 내 잡과 로그인 노드 프로세스가 차지하는 {larger}입니다. "
        f"{over}점유율이 **{f['share']} 이상**이면서 {mounts} 응답이 {slow} 컴퓨팅 노드가 **{f['nodes']} 이상** 있으면 **과다 점유**로 봅니다."
    )
    if "targets" not in f:  # no cancel, or each of its switches on report
        return f"{head} 내 점유율과 과다 점유 시간은 {command(data, 'usage:io')}로 확인하세요.\n"
    how = "자동으로 취소하고 알려 드립니다" if tells(data) else "자동으로 취소합니다"
    return (
        f"{head}\n\n"
        + f"최근 **{f['window']}** 동안 과다 점유한 시간을 더해 **{f['cancel']}**이 되면, {f['targets']} 중 점유율이 높은 것부터 "
        f"내 점유율이 {f['share']} 미만이 될 때까지 {how}."
        + (
            " 로그인 셸과 `tmux`처럼 접속을 유지하는 프로세스는 취소하지 않습니다."
            if "프로세스" in f["targets"]
            else ""
        )
        + "\n"
    )


RATE_UNITS = {"second": "1초", "minute": "1분", "hour": "1시간"}


def outbound_connections_rule(data):
    """The limit on new connections from the cluster to one outside address, SSH and every
    port but the web's: the rate the register gives, that the excess is refused and the
    person told; and the ports no one reaches."""
    r = rule(data, "outbound-connections")
    if not r["active"]:
        return "\n"
    count_, _, unit = str(r["values"]["egress_policy_connection_rate"]).partition("/")
    then = f"거부하고 {told(data)} 알려 드립니다" if "notice" in r["action"] else "거부됩니다"
    ports = r["values"].get("egress_policy_denied_tcp_ports") or []
    return (
        f"한 사람이 클러스터에서 외부의 같은 주소로 새 접속을 **{RATE_UNITS[unit]}에 {count_}번** 넘게 열면 "
        f"초과한 접속은 {then}. SSH를 포함해 웹(HTTP, HTTPS)이 아닌 모든 접속에 적용됩니다."
        + (f" 외부의 TCP {', '.join(map(str, ports))}번 포트로는 접속할 수 없습니다." if ports else "")
        + "\n"
    )


def admins_after(entry):
    """How many seconds after the person the administrators hear of the matter, as the
    register reads the alert rules: the person's own alert passed on
    (admins_after_seconds), or the administrators' own alert of it (admins_alerts, its
    time against the person's); None when they hear nothing or the register does not say."""
    if entry.get("admins_after_seconds") is not None:
        return entry["admins_after_seconds"]
    spans = [a.get("after_seconds") or 0 for a in entry.get("admins_alerts") or ()]
    return max(min(spans) - (entry.get("after_seconds") or 0), 0) if spans else None


def hears(entry, data):
    """Who hears of what ENTRY forbids, where people are told: the person, and the
    administrators when they are told at the same time (admins_after)."""
    return "본인과 관리자에게" if admins_after(entry) == 0 else f"본인에게 {told(data)}"


def ended(entry, setting, done):
    """Whether the cluster acts on what ENTRY forbids (its SETTING, cluster_end_tunnels and the like:
    enforce): DONE, what it does, or "" where the rule only reports."""
    return done if entry["values"].get(setting) == "enforce" else ""


def forbidden_rule(data, entry, what, done):
    """The sentences of a thing ENTRY forbids: WHAT is forbidden and, where the cluster
    ends it, DONE (ended); then who hears of it: the person, that it was done. Where the
    rule only reports, the person is told nothing (a DM only of what
    was done): the administrators alone, when they hear of it. A cluster that tells
    nobody (services.notify none) says what is forbidden and done, and no more."""
    said = f"{what} **금지**입니다. {done}." if done else f"{what} **금지**입니다."
    if not tells(data):
        return said
    if not done:
        return said + (" 이런 일이 생기면 관리자에게 알립니다." if admins_after(entry) is not None else "")
    return f"{said} 이런 일이 생기면 {hears(entry, data)} 알립니다."


def gpu_outside_rule(data):
    """A process on a GPU in no job: forbidden, and ended; where the cluster runs jobs and
    its switch is off, allowed, and shown by sq -G."""
    r = rule(data, "gpu-outside-job")
    if not r["active"]:
        if data.get("partitions") and r["values"].get("cluster_end_gpu_processes") in ("off", False):
            return "Slurm 잡 밖에서도 GPU를 쓸 수 있습니다. GPU마다 누가 쓰고 있는지는 `sq -G`에 보입니다.\n"
        return "\n"
    # Where containers are allowed outside jobs (people log in to the nodes), one on a GPU is this rule's.
    allowed = not rule(data, "container-outside-slurm")["active"]
    what = "프로세스를 자동으로 종료" + ("하고, Docker 컨테이너는 볼륨을 남기고 삭제" if allowed else "")
    done = ended(r, "cluster_end_gpu_processes", f"발견하는 즉시 {what}합니다")
    return forbidden_rule(data, r, "Slurm 잡 밖에서 GPU를 쓰는 것은", done) + "\n"


def outside_rule(data):
    """Any process of a person in no job on a computing node: forbidden, and ended."""
    r = rule(data, "process-outside-job")
    if not r["active"]:
        return "\n"
    done = ended(r, "cluster_end_processes_outside_jobs", "발견하는 즉시 자동으로 종료합니다")
    said = forbidden_rule(data, r, "잡 밖에서 프로세스(컨테이너 포함)를 실행하는 것은", done)
    return f"컴퓨팅 노드에서는 모든 프로세스를 Slurm 잡 안에서만 실행하세요. {said}\n"


def container_rule(data):
    """A container outside a job on a computing node: forbidden, and removed within a minute."""
    r = rule(data, "container-outside-slurm")
    if not r["active"]:
        return "\n"
    done = ended(r, "cluster_remove_containers", "발견하는 즉시 자동으로 삭제하며, 볼륨은 그대로 둡니다")
    said = forbidden_rule(data, r, "잡 밖에서 컨테이너를 실행하는 것은", done)
    return f"컨테이너는 Slurm 잡 안에서만 실행하세요. {said}\n"


def unrunnable_rule(data):
    """A job Slurm judged never to run as asked (BadConstraints at priority 0): cancelled
    after its alert's time where the rule is on enforce (cluster_cancel_unrunnable_jobs)."""
    r = rule(data, "unrunnable-job")
    if not r["active"]:
        return "\n"
    said = (
        "Slurm이 요청을 받아들일 노드가 없다고 판정한 잡(대기 사유 `BadConstraints`)은 실행되지 않습니다. "
        "클러스터 구성이 바뀌어 요청한 GPU 타입이나 노드가 없어지면 이렇게 됩니다."
    )
    if data["policy"].get("cpu_jobs_on_gpu_nodes", []) != []:
        said += " CPU 잡이 쓸 수 있는 CPU 수가 요청보다 적어졌을 때도 같습니다."
    if r["values"].get("cluster_cancel_unrunnable_jobs") != "enforce":
        return f"{said} 요청을 바꿔 다시 제출하세요.\n"
    how = f"취소한 뒤 {told(data)} 알려 드립니다" if tells(data) else "취소합니다"
    return (
        f"{said} 이런 잡은 **{_span(r['after_seconds'])}** 뒤 자동으로 취소합니다. "
        f"제출한 뒤에 클러스터 설정이 바뀌어 실행할 수 없게 된 잡은 먼저 실행할 수 있는 다른 파티션으로 옮기고, "
        f"그런 파티션이 없으면 {how}. 요청을 바꿔 다시 제출하세요.\n"
    )


def container_cache_rule(data):
    """The container images each node keeps (cluster_tools.container_gc): removed unused
    for the period, the least recently used first above the fill level, with no notice."""
    r = rule(data, "container-cache")
    if not r["active"]:
        return "\n"
    v = r["values"]
    return (
        f"각 노드에 받아 둔 컨테이너 이미지(Enroot, Podman)는 **{v['container_storage_gc_unused_days']}일** 동안 "
        f"쓰지 않으면 자동으로 삭제합니다. 디스크 사용률이 **{v['container_storage_gc_max_used_percent']:g}%**를 "
        "넘으면 오래 쓰지 않은 것부터 삭제합니다. 사용 중인 이미지는 삭제하지 않습니다.\n"
    )


# The kinds of the login leftover rule a page lists, in the register's order of the
# settings (login_leftovers_<kind>_mode), each what it is, the time after which it is
# cleaned up, from the rule's values, and how.
def _leftover_kinds(v):
    after = lambda name, unit: _span(round(float(v[name]) * unit))  # noqa: E731
    end = "자동 종료"
    return {
        "idle": ("tmux, screen, 에디터 서버에 속하지 않은 프로세스",
                 f"사용 없이 **{_hours(float(v['login_leftovers_idle_hours']))}** 경과", end),
        "ide": ("에디터나 노트북 서버(VS Code, Cursor, JetBrains, Jupyter 등)와 그 하위 프로세스",
                f"사용 없이 **{_hours(float(v['login_leftovers_ide_hours']))}** 경과", end),
        "multiplexer": ("tmux, screen 세션",
                        f"사용 없이 **{after('login_leftovers_multiplexer_days', 86400)}** 경과", end),
        "stopped": ("Ctrl-Z로 멈춘 프로세스(tmux, screen, 에디터 서버 제외)",
                    f"멈춘 뒤 **{after('login_leftovers_stopped_hours', 3600)}** 경과", end),
        "zombie": ("부모 프로세스가 회수하지 않은 좀비 프로세스",
                   f"**{after('login_leftovers_zombie_minutes', 60)}** 초과", "부모 프로세스에 SIGCHLD 신호 전송"),
        "former": ("로그인 기간이 끝난 계정의 모든 프로세스", "-", end),
    }  # fmt: skip


def leftovers_rule(data):
    """What people leave on a login node: what is kept (a multiplexer while it is used,
    a job's srun, an editor's server while its owner is logged in, whatever uses CPU),
    then a table of each kind the cluster runs: what it is, after how long, and whether it
    is ended (enforce) or only recorded (report); who hears of an end."""
    r = rule(data, "login-leftovers")
    if not r["active"]:
        return "\n"
    v = r["values"]
    kept = (
        "로그인 노드에 남아 있는 프로세스 중 쓰지 않는 것만 정리합니다. 아래 프로세스는 그대로 둡니다.\n\n"
        "- 접속해서 쓰고 있는 tmux, screen 세션과 그 안의 모든 프로세스\n"
        "- 잡을 기다리는 `srun`, `salloc`\n"
        "- 로그인 중인 사용자의 에디터 서버\n"
        "- 실행 중인 작업\n\n"
        "| 정리 대상 | 기준 | 조치 |\n|---|---|---|\n"
    )
    rows, ends = [], False
    for kind, (what, limit, done) in _leftover_kinds(v).items():
        mode = v.get(f"login_leftovers_{kind}_mode", "report")
        if mode == "off":
            continue
        ends = ends or mode == "enforce"
        rows.append(f"| {what} | {limit} | {done if mode == 'enforce' else '기록만'} |\n")
    after = ""
    if ends:
        after = f"종료한 뒤 본인에게 {told(data)} 알립니다." if tells(data) else "자동으로 종료합니다."
        after = f"\n{after} 내 프로세스 중 정리 대상이 있는지는 {command(data, 'usage')}로 확인하세요.\n"
    return kept + "".join(rows) + after


def load_rule(data):
    """What loads the scheduler or the shared storage from a login node, each kind the
    cluster runs with its threshold and whether it is ended or only recorded, and what
    to use instead; who hears of an end."""
    r = rule(data, "login-load")
    if not r["active"]:
        return "\n"
    v = r["values"]
    kinds = {
        "polling": (
            "Slurm 명령(`squeue`, `sinfo`, `sacct` 등)을 계속 실행하는 프로그램",
            f"같은 조회를 **{_span(v['login_load_ask_seconds'])}**에 한 번보다 자주, "
            f"**{_span(round(float(v['login_load_polling_minutes']) * 60))}** 동안 계속",
            f"`{_command(data, 'sq')[1]} -i <초>`",
        ),
        "tree_size": (
            "공유 스토리지에서 `du`, `ncdu`, `dust`처럼 폴더 크기를 재는 프로그램 (cron 같은 예약 작업 제외)",
            f"**{_span(round(float(v['login_load_tree_size_seconds'])))}** 이상 실행",
            command(data, "usage:storage"),
        ),
    }
    rows, ends = {}, False
    for kind, (what, limit, instead) in kinds.items():
        mode = v.get(f"login_load_{kind}_mode", "report")
        if mode == "off":
            continue
        ends = ends or mode == "enforce"
        rows[kind] = f"| {what} | {limit} | {'자동 종료' if mode == 'enforce' else '기록만'} | {instead} |\n"
    loaded = {
        "polling": "스케줄러는 모든 사용자가 함께 씁니다. 로그인 노드에서 스케줄러에",
        "tree_size": "파일 서버는 모든 사용자가 함께 씁니다. 로그인 노드에서 파일 서버에",
    }
    both = "스케줄러와 파일 서버는 모든 사용자가 함께 씁니다. 로그인 노드에서 이 둘에"
    intro = both if len(rows) == len(kinds) else "".join(loaded[k] for k in rows)
    after = ""
    if ends:
        after = f"종료한 뒤 본인에게 {told(data)} 알립니다." if tells(data) else "자동으로 종료합니다."
        after = f"\n{after}\n"
    return (
        f"{intro} 큰 부하를 주는 프로그램은 정리합니다.\n\n"
        "| 대상 | 기준 | 조치 | 대신 사용할 명령 |\n|---|---|---|---|\n" + "".join(rows.values()) + after
    )


# The tunnel programs a page names, by the program the register lists, and each the site
# may allow, with its particle.
TUNNELS = {"cloudflared": "cloudflared", "ngrok": "ngrok", "code tunnel": "VS Code Tunnel"}
TUNNELS_ALLOWED = {"tailscaled": "Tailscale은", "zerotier-one": "ZeroTier는"}
# What a program the site allows still may not do, each a program of the list of its own
# (cluster_tools.egress_metrics SHARES).
TUNNEL_SHARES = {
    "tailscale funnel": "포트를 인터넷에 공개하는 기능(Funnel)",
    "tailscale routes": "클러스터의 네트워크를 다른 기기와 공유하는 설정(서브넷 라우터, 출구 노드)",
}


def tunnel_rule(data):
    """Tunnel programs: forbidden, blocked while the egress policy rejects
    (egress_policy_mode) and ended; the best known of the register's list, and the ones the site
    lets people run (tunnel_programs, tunnel_programs_allowed)."""
    r = rule(data, "tunnel")
    if not r["active"]:
        return "\n"
    v = r["values"]
    names = ", ".join(TUNNELS[p] for p in v.get("tunnel_programs", ()) if p in TUNNELS)
    like = f"{names} 같은 " if names else ""
    blocked = v.get("egress_policy_mode") == "reject"
    done = ended(r, "cluster_end_tunnels", "실행된 프로그램은 즉시 자동으로 종료합니다")
    if blocked:
        done = f"접속을 차단하고, {done}" if done else "접속을 차단합니다"
    allowed = v.get("tunnel_programs_allowed", ())
    usable = "".join(f" {TUNNELS_ALLOWED[p]} 사용할 수 있습니다." for p in allowed if p in TUNNELS_ALLOWED)
    shares = [
        said
        for p, said in TUNNEL_SHARES.items()
        if "tailscaled" in allowed and p in v.get("tunnel_programs", ()) and p not in allowed
    ]
    if shares:
        usable += f" 다만 Tailscale을 쓰더라도 {', '.join(shares)}은 **금지**입니다."
    return f"{forbidden_rule(data, r, f'{like}터널 프로그램은', done)}{usable}\n"


def ports(data):
    """Whether a port opened on the cluster is reached from outside (policy.ports_closed:
    the ingress policy), and how to reach a server there."""
    closed = (
        "클러스터에서 연 포트에는 외부에서 접속할 수 없습니다. " if data["policy"].get("ports_closed") else ""
    )
    return (
        f"{closed}노트북이나 추론 서버에는 **SSH 포트 포워딩**으로 접속하세요. 혼자 쓰는 서버라면 `127.0.0.1`로 여세요. "
        "다른 주소로 열면 클러스터의 다른 사용자도 접속할 수 있습니다.\n"
    )


# The rules a page states as a sentence, each from the register's own values. A rule
# without one here is stated by another block (disk: quota:section, login-limits:
# login:limits, membership-end: policy:leave_grace_days and bot:leave, gpu-per-node:
# policy:gpus_per_node).
RULE_SENTENCES = {
    "gpu-idle": idle_rule, "scratch-purge": scratch_rule, "ssh-rate": ssh_rate_rule, "queued-jobs": queued_rule,
    "running-limits": running_rule,
    "io-heavy": io_rule, "outbound-connections": outbound_connections_rule,
    "gpu-outside-job": gpu_outside_rule, "process-outside-job": outside_rule, "container-outside-slurm": container_rule,
    "container-cache": container_cache_rule, "unrunnable-job": unrunnable_rule,
    "tunnel": tunnel_rule, "login-leftovers": leftovers_rule, "login-load": load_rule,
}  # fmt: skip
# The rules that forbid a thing; every other is a limit (none only tells).
FORBIDDEN = ("gpu-outside-job", "process-outside-job", "container-outside-slurm", "tunnel")


def rule_block(data, arg):
    rule_id, _, what = arg.partition(":")
    entry = rule(data, rule_id)
    if what == "title":
        return entry["title"] + "\n"
    if what == "title_en":  # the title usage shows in the terminal
        return entry["title_en"] + "\n"
    if what == "check":
        return f"`{entry['check']}`\n"
    if what == "forbids" and rule_id in FORBIDDEN:  # as a notice lists the thing
        return "금지\n"
    figures = {"io-heavy": io_figures, "gpu-idle": idle_figures, "scratch-purge": scratch_figures}.get(
        rule_id
    )
    if figures and what in figures(data):
        return figures(data)[what] + "\n"
    if what or rule_id not in RULE_SENTENCES:
        raise SystemExit(f"unknown generated block: rule:{arg}")
    return RULE_SENTENCES[rule_id](data)


WEEKDAYS = "월화수목금토일"


def day(iso):
    """A date with its Korean weekday: 2026-11-25 -> 2026-11-25(수)."""
    return f"{iso}({WEEKDAYS[date.fromisoformat(iso).weekday()]})"


def moment(iso):
    """A day and an hour as the notices write it: 2026-12-09T10:00 -> 2026-12-09(수) 10:00."""
    d, _, hour = iso.partition("T")
    return f"{day(d)} {hour}"


def window(span):
    """A window as the notices write it: 2026-12-09(수) 02:00부터 03:00까지, the end with
    its day when it is another."""
    (d1, _, h1), (d2, _, h2) = span["start"].partition("T"), span["end"].partition("T")
    return f"{day(d1)} {h1}부터 {h2 if d1 == d2 else moment(span['end'])}까지"


# What each dashboard (site.json services.dashboards, by uid) shows, for a person looking
# at their own jobs and nodes ({usage_storage}: the command, as the cluster names it;
# {folders}: the folders worth cleaning, where the cluster weighs them); by
# title where its form differs by cluster (grafana_dashboard_forms).
# tests/docs-site/test_blocks.py holds every form of every exported uid to a line.
DASHBOARDS = {
    "cluster-overview": "클러스터 전체를 한 화면에: 호스트, 열린 알림, GPU 할당률과 사용률, 잡, 디스크 사용률.",
    "slurm-gpu-allocation": "GPU별 현재 사용자와 잡(**Allocations now**), 잡별 GPU 사용률과 메모리, "
    "사용자별, 팀별 할당. 내 잡이 실행 중인 노드와 GPU도 여기서 확인할 수 있습니다.",
    "gpu-nodes": "GPU 노드 한 대의 GPU(사용률, 메모리, 온도, 전력), CPU, 메모리, 디스크, 네트워크. "
    "노드는 위쪽의 **hostname**에서 선택합니다.",
    "slurm-scheduler": "클러스터 전체의 노드 상태, 사용 중인 CPU와 GPU, 실행 중인 잡과 대기 중인 잡.",
    "storage-person": "사용자 한 명의 파일시스템별 사용량과 파일 수(경고 수준과 한도){folders}, 잡과 로그인의 "
    "I/O 추이. 값은 {usage_storage}와 같습니다. 사용자는 위쪽의 **user**에서 선택합니다.",
    "storage-io": {
        "NFS and disks": "공유 스토리지(NFS)의 노드별 읽기와 쓰기. 노드, 사용자, 잡이 각각 차지한 디스크 시간"
        "(**Top jobs by disk time (estimated)**).",
        "Disks": "노드별 디스크의 사용자별 읽기와 쓰기(Slurm 잡 밖의 로그인), I/O 대기 시간.",
    },
    "shared-filesystems": "공유 파일시스템(NFS, Storage Scale)의 잡별, 사용자별, 노드별 읽기와 쓰기, "
    "파일 열기, 조회, 생성 횟수와 소요 시간. 파일시스템은 위쪽의 **Filesystem**에서 선택합니다.",
    "node-exporter-hosts": "모든 호스트의 자세한 수치(CPU, 메모리, 디스크, 네트워크). 호스트는 위쪽의 "
    "**nodename**에서 선택합니다.",
}


# How people sign in to the dashboard (site.json services.dashboard_login), as the pages
# say it.
# Where a person reads the dashboard's address: the login banner's own row
# (cluster_tools_motd_links, roles/cluster_tools). Never the address: that is private.
DASHBOARD_ADDRESS = "대시보드 주소는 로그인 노드에 접속하면 나오는 배너의 `dashboard` 줄에 있습니다."
DASHBOARD_LOGIN = {"account": "클러스터 계정(아이디와 비밀번호)", "slack": "Slack 계정"}


def dashboards(data):
    """The dashboards Grafana shows (site.json services.dashboards), each where Grafana
    files it (Folder > Title, as its page header reads) and with what it is for."""
    boards = data["services"]["dashboards"]
    if not data["services"]["dashboard"] or not boards:
        return "\n"
    names = {
        "usage_storage": command(data, "usage:storage"),
        "folders": folders_weighed(data, ", 정리 후보 폴더"),
    }
    return "".join(
        f"- **{' > '.join(filter(None, (b.get('folder'), b['title'])))}**: "
        f"{said_of(b).format(**names)}".rstrip(": ")
        + "\n"
        for b in boards
    )


def folders_weighed(data, text):
    """TEXT where the cluster weighs people's folders (site.json services.folders_weighed)."""
    return text if data["services"].get("folders_weighed") else ""


def said_of(board):
    """What BOARD (site.json services.dashboards) shows (DASHBOARDS), in its form."""
    text = DASHBOARDS.get(board["uid"], "")
    return text.get(board["title"], "") if isinstance(text, dict) else text


def service(data, name):
    """A sentence on a service as the cluster runs it (site.json services). Never an
    address: that is private."""
    svc = data["services"]
    if name == "dashboard":
        ways = " 또는 ".join(DASHBOARD_LOGIN[way] for way in svc.get("dashboard_login", []))
        if svc["dashboard"] and ways:
            return (
                f"대시보드(Grafana)는 브라우저에서 {ways}으로 로그인해 볼 수 있습니다. {DASHBOARD_ADDRESS}\n"
            )
        if svc["dashboard"]:
            return f"{DASHBOARD_ADDRESS}\n"
        return f"{command(data, 'sq')}와 {command(data, 'usage:gpu')}로 노드와 GPU 상태를 확인하세요.\n"
    if name == "job_notices":
        # A job notice is a person's notice: none where the cluster tells nobody.
        if not svc["job_notices"] or not tells(data):
            return "\n"
        mute = " 알림은 봇의 홈 탭에서 끌 수 있습니다." if svc["bot"] else ""
        return (
            "잡에 `--mail-type=END,FAIL`(또는 `BEGIN`, `ALL` 등)을 지정하면 잡이 그 상태가 될 때 잡의 소유자에게 "
            f"{told(data)} 알려 드립니다. `--mail-user`는 지정하지 않아도 됩니다. "
            f"짧은 시간에 알림이 여러 번 생기면 한 메시지로 묶어 보냅니다.{mute}\n"
        )
    raise SystemExit(f"unknown generated block: service:{name}")


def shared_data(data):
    """The shared data folders, each as a path (site.json paths)."""
    root = data["paths"]["shared"]
    if not root:
        raise SystemExit("paths:shared_data: this cluster has no shared space (paths.shared)")
    return ", ".join(f"`{root}/{d}`" for d in data["paths"]["shared_data"]) + "\n"


def sessions_rule(data):
    """The QoS GPU sessions (srun, salloc) are held to at submission (policy.session_qos), or
    nothing where none is asked."""
    named = [f"`{name}`" for name in data["policy"].get("session_qos") or []]
    return (
        f"`srun`과 `salloc`으로 여는 GPU 세션은 {', '.join(named)} QoS로만 사용할 수 있습니다.\n"
        if named
        else ""
    )


def login_parts(data):
    """Each login-node limit the cluster sets (site.json login) as the sentence writes it."""
    limits = data.get("login") or {}
    return [f"{label} {fmt(limits[key])}" for key, label, fmt in (
        ("cpus", "CPU", lambda n: f"{n}개"),
        ("memory_gib", "메모리", lambda n: f"{n} GiB"),
        ("tasks", "프로세스", count),
    ) if key in limits]  # fmt: skip


def login_limits(data):
    """The login nodes' per-person limits as a sentence (site.json login), or that none is set."""
    parts = login_parts(data)
    if not parts:
        return "로그인 노드에는 사용자별 자원 한도가 없습니다.\n"
    return f"로그인 노드에서는 한 사람이 {', '.join(parts)}까지 쓸 수 있습니다.{login_tmp(data)}\n"


def login_tmp(data):
    """What one person may hold in a login node's temporary folders (site.json login tmp),
    as the sentence after the limits; nothing where the cluster sets no limit."""
    tmp = (data.get("login") or {}).get("tmp") or {}
    held = [f"{tmp['gib']:,} GiB"] if tmp.get("gib") else []
    held += [f"파일 {count(tmp['files'])}"] if tmp.get("files") else []
    if not held:
        return ""
    return f" `/tmp`와 `/var/tmp`에는 합쳐서 {', '.join(held)}까지 저장할 수 있습니다."


# The schedule's window whose work gives each login its own temporary folders
# (deepops roles/maintenance_window, the site's maintenance_window_works): until its
# start the sentence says from when.
PRIVATE_DIRS_WINDOW = "maintenance"


def login_private_dirs(data):
    """That each person has their own temporary folders on a login node (site.json login
    private_dirs), from the window that turns them on while the schedule holds it (a site
    whose private_dirs_window says one does); nothing where the cluster keeps them shared."""
    login = data.get("login") or {}
    dirs = login.get("private_dirs")
    if not dirs:
        return "\n"
    span = data.get("windows", {}).get(PRIVATE_DIRS_WINDOW) if login.get("private_dirs_window") else None
    start = f"**{moment(span['start'])}부터** " if span else ""
    names = ", ".join(f"`{d}`" for d in dirs)
    return f"{start}로그인 노드의 {names}는 사용자마다 따로 쓰므로 다른 사용자의 파일이 보이지 않습니다.\n"


def table(header, rows):
    return (
        "\n".join([f"| {header[0]} | {header[1]} |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows)])
        + "\n"
    )


def channel_name(data, role):
    """The channel of ROLE as people find it in Slack, its #name (slack_channels). An ID
    (C...) names nothing to a reader, so it is never printed: the tools take the IDs
    from a setting of their own (slack_channel_ids), which the docs never show."""
    name = str(data["chat"]["channels"][role])
    if not name.startswith("#"):
        raise SystemExit(
            f"chat channel {role}: {name!r} is not a #name; the docs show channels as people find them in Slack"
        )
    return name


def bot_subcommands(data):
    """The cluster bot's subcommands as a table, each with its Korean help (site.json bot)."""
    bot = data["bot"]
    return table(
        ("명령", "역할"), [(f"`{bot['command']} {s['name']}`", s["help"]) for s in bot["subcommands"]]
    )


def commands_table(data):
    """The cluster's own commands and their subcommands as a table, each with its Korean
    summary (site.json commands)."""
    return table(
        ("명령", "내용"),
        [(command(data, n), _command(data, n)[0]["summary_ko"]) for n in command_names(data)],
    )


def report_when(data, name):
    """When the status channel's report NAME runs (site.json reports), in the channels'
    guides' words (channels.when)."""
    import channels  # it reads this module too

    return channels.when(data["reports"][name])


def size(nbytes):
    """NBYTES in the binary units the limits are set and `usage storage` counts in, to two
    decimals: 10 TiB, 4.5 TiB, 50 GiB, 45 GiB."""
    n, unit = float(nbytes), "B"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            break
        n /= 1024
    return f"{round(n, 2):g} {unit}"


# How a counted filesystem is named where its path alone does not say whose it is.
QUOTA_PLACES = {"/": "로그인 노드의 `/`"}


def _place(mount):
    return QUOTA_PLACES.get(mount, f"`{mount}`")


def _per_tib(data):
    """The files a TiB of a limit allows where it names no count of its own (site.json
    policy inodes_per_tib, deepops' disk_quota_inodes_per_tib)."""
    return count(data["policy"]["inodes_per_tib"])


def since(data, name):
    """When the schedule's NAME starts, as a page's sentence leads with it: its hour when
    the schedule gives one (2026-12-09(수) 10:00), else its day; "" when it has none."""
    if name in data.get("times", {}):
        return moment(data["times"][name])
    return day(data["dates"][name]) if name in data.get("dates", {}) else ""


def quota_increase(data):
    """The temporary larger limit people ask for themselves (site.json policy
    quota_increase), as items below the limits; nothing where the cluster gives none or
    runs no bot to ask."""
    rule, bot_ = data["policy"].get("quota_increase"), data.get("bot") or {}
    if not rule or not data["services"].get("bot"):
        return ""
    place = _place(rule["filesystem"])
    return (
        f"- **{place} 임시 증량**: 잠시 더 필요하면 Slack에서 `{bot_['command']} quota`로 신청하세요. "
        f"사유를 적으면 승인 없이 용량과 파일 수 한도가 {rule['factor']:g}배로 늘어납니다.\n"
        f"    - 동시에 {rule['places']}명까지 쓸 수 있습니다. 자리나 {place}의 여유가 부족하면 대기했다가 자동으로 시작합니다. "
        "최근 1년 동안 적게 쓴 사람이 먼저입니다.\n"
        f"    - {rule['guaranteed_days']}일은 보장되고 최장 {rule['max_days']}일입니다. 그 사이에 대기자가 있거나 "
        f"{place} 사용률이 {rule['fill']:.0%} 이상이면 먼저 끝날 수 있습니다. 끝나기 {rule['notice_days']}일 전에 DM으로 알려 드립니다.\n"
        "    - 끝나면 원래 한도로 돌아갑니다. 파일은 지우지 않지만, 한도 아래로 줄일 때까지 더 쓸 수 없습니다. "
        "같은 명령으로 먼저 반납할 수 있습니다.\n"
    )


def quota_section(data):
    """The per-person disk limits as the cluster sets them (site.json quota): what happens
    at a limit and what lifts it, from when the schedule gives (limits_from: people are
    told of the limits before they hold), a table, the files per TiB; or that there are
    none. No sentence promises a notice ahead of a limit (none goes)."""
    q, p = data["quota"], data["policy"]
    if not q:
        if notify(data) != "slack":  # the disk report is the status channel's
            return f"사용자별 스토리지 한도는 없습니다. 사용량은 {command(data, 'usage:storage')}로 확인할 수 있습니다.\n"
        return (
            "사용자별 스토리지 한도는 없습니다. 사용량은 Slack의 스토리지 사용 현황"
            f"({report_when(data, 'disk')})으로 알려 드립니다.\n"
        )
    start = since(data, "limits_from")
    start = f"**{start}부터** " if start else ""
    at = "더 쓸 수 없고 새 잡도 제출할 수 없습니다" if p.get("submit_holds_disk") else "더 쓸 수 없습니다"
    lead = f"{start}한도에 도달하면 그 공간에 {at}. 사용량을 한도 아래로 줄이면 바로 풀립니다.\n\n"
    if not any(v["inode_hard"] for v in q.values()):  # sizes alone (a GPFS fileset's quota, say)
        return (
            f"스토리지에는 사용자마다 아래와 같은 용량 한도가 있습니다. {lead}| 공간 | 용량 한도 |\n|---|---|\n"
            + "".join(f"| {_place(m)} | {size(v['block_hard_bytes'])} |\n" for m, v in q.items())
            + (f"\n{more}" if (more := quota_increase(data)) else "")
        )
    rows = [(_place(m), f"{size(v['block_hard_bytes'])} | {count(v['inode_hard']) if v['inode_hard'] else '-'}")
            for m, v in q.items()]  # fmt: skip
    per_tib = (f"파일 수 한도는 용량에 비례합니다(1 TiB당 약 {_per_tib(data)}). "
               if data["policy"].get("inodes_per_tib") else "")  # fmt: skip
    return (
        f"스토리지에는 사용자마다 아래와 같은 용량과 파일 수 한도가 있습니다. {lead}"
        + "| 공간 | 용량 한도 | 파일 수 한도 |\n|---|---|---|\n"
        + "".join(f"| {a} | {b} |\n" for a, b in rows)
        + f"\n- {per_tib}"
        "작은 파일이 수천만 개 쌓이면 파일 서버가 느려져 모든 사용자가 불편을 겪습니다. "
        "작은 파일은 묶음 포맷(tar, WebDataset, HDF5, Arrow 등)으로 합쳐 두세요.\n" + quota_increase(data)
    )


def quota_each(data, mount):
    """One filesystem's per-person limit as the start of a sentence, or nothing."""
    q = data["quota"].get(mount)
    return f"사용자당 {size(q['block_hard_bytes'])}까지 쓸 수 있고,\n" if q else "\n"


def off(data, feature, name):
    """Refuse block NAME, which names FEATURE (site.json services) the cluster does not
    run: no page tells people of what their cluster does not have."""
    if not data["services"].get(feature):
        raise SystemExit(
            f"{name}: the cluster does not run {feature} (site.json services); take it off the page"
        )


def bot(data, name):
    """The /<cluster> command as the cluster runs it (site.json services.bot): its
    requests, or whom to ask where there is no bot or the bot does not take that request
    (site.json bot.subcommands). A collaboration folder and shared data are the shared
    space's: refused where it is off (services.shared_space)."""
    b = data.get("bot") or {}
    subs = {s["name"] for s in b.get("subcommands", [])} if data["services"]["bot"] else set()
    if name in ("data", "project"):
        off(data, "shared_space", f"bot:{name}")
    if name == "section":
        if not subs:
            return "\n"
        mine = "내 신청과 공동작업 폴더를" if "project" in subs else "내 신청을"
        return ("## 봇으로 하는 신청\n\n아래 항목은 Slack의 클러스터 봇으로 신청하세요.\n"
                "명령은 어느 채널에서 입력해도 됩니다.\n\n" + bot_subcommands(data)
                + f"\n관리자가 승인하면 봇이 DM으로 알려 드립니다. 봇의 홈 탭에서 {mine} 확인할 수 있습니다.\n")  # fmt: skip
    if name not in BOT_ASKS:
        raise SystemExit(f"unknown generated block: bot:{name}")
    sub, by_command, by_hand = BOT_ASKS[name]
    return (by_command.format(cmd=f"`{b['command']} {sub}`") if sub in subs else by_hand) + "\n"


# Each block that says how to ask for something: the bot's subcommand, the sentence with
# it ({cmd}), and the one where the bot does not take it.
BOT_ASKS = {
    "join": (
        "join",
        "아직 계정이 없다면 Slack에서 {cmd}으로 신청하세요.",
        "아직 계정이 없다면 관리자에게 신청하세요.",
    ),
    "leave": (
        "leave",
        "졸업 등으로 계정을 정리할 때는 {cmd}로 신청하세요.",
        "졸업 등으로 계정을 정리할 때는 관리자에게 알려 주세요.",
    ),
    "unban": ("unban", "{cmd}으로 해제를 신청하세요.", "관리자에게 해제를 요청하세요."),
    # The agent rules' register: the agent reports, the person asks.
    "unban_agents": (
        "unban",
        "차단되면 사용자에게 보고한다. 해제는 사용자가 Slack에서 {cmd}으로 신청한다.",
        "차단되면 사용자에게 보고한다. 해제는 사용자가 관리자에게 요청한다.",
    ),
    "data": (
        "data",
        "필요한 데이터는 {cmd}로 신청하세요. 공유 데이터로 받아 드립니다.",
        "필요한 데이터는 관리자에게 요청하세요.",
    ),
    "project": (
        "project",
        "여러 사람이 함께 쓰는 데이터와 결과는 공동작업 폴더에 두세요. 폴더는 {cmd}로 신청하세요.",
        "여러 사람이 함께 쓰는 데이터와 결과는 공동작업 폴더에 두세요. 폴더는 관리자에게 요청하세요.",
    ),
}


def quota(data, arg):
    if arg == "ratio":
        return _per_tib(data) + "\n"
    mount, _, field = arg.rpartition(":")
    if mount == "exception":
        return f"{data['policy']['quota_exception'][field]:g}\n"
    q = data["quota"][mount]
    if field.startswith("block") or field == "exception":
        return size(q[field + "_bytes"]) + "\n"
    return count(q[field]) + "\n"


def env(data):
    return {e["name"]: e for e in data.get("environment", [])}


def env_table(data):
    rows = ["| 변수 | 로그인 | 잡 안 |", "|---|---|---|"]
    for e in data.get("environment", []):
        login = f"`{e['login']}`" if e["login"] else "없음"
        job = f"`{e['job']}`" if e["job"] else "같음"
        rows.append(f"| `{e['name']}` | {login} | {job} |")
    return "\n".join(rows) + "\n"


KNOB_KIND = {"threads": "계산 스레드", "build": "빌드 병렬 수"}


def knob_value(value):
    """'{n}' is the count the cluster works out; anything else is set as it is."""
    if "{n}" not in value:
        return f"`{value}`"
    return "CPU 수" if value == "{n}" else f"`{value.replace('{n}', '')}` + CPU 수"


def threads_section(data):
    knobs = (data.get("threads") or {}).get("variables") or []
    if not knobs:
        return "\n"
    unknown = sorted({k["kind"] for k in knobs} - set(KNOB_KIND))
    if unknown:
        sys.exit(f"site.json threads: kinds with no wording: {unknown}")
    rows = ["| 변수 | 종류 | 값 |", "|---|---|---|"]
    rows += [f"| `{k['name']}` | {KNOB_KIND[k['kind']]} | {knob_value(k['value'])} |" for k in knobs]
    return (
        "## CPU 스레드 수와 빌드 병렬 수\n\n"
        "라이브러리와 빌드 도구는 할당받은 CPU 수와 관계없이 대개 노드 전체의 CPU 수만큼 스레드나 병렬 작업을 실행합니다. "
        "할당받은 CPU 수보다 많이 실행하면 오히려 느려지므로, 클러스터가 아래 변수를 할당받은 CPU 수에 맞춰 설정해 둡니다.\n\n"
        "- **계산 스레드**: 로그인 노드에서는 쓸 수 있는 CPU 수, 잡에서는 태스크당 CPU 수(`--cpus-per-task`)에 맞춥니다. "
        "`--cpus-per-task`를 지정하지 않은 잡에서는 그 노드에서 할당받은 CPU 수를 태스크 수나 GPU 수로 나눈 값을 씁니다.\n"
        "- **빌드 병렬 수**: 로그인 노드에서는 쓸 수 있는 CPU 수, 잡에서는 그 노드에서 할당받은 CPU 수에 맞춥니다.\n\n"
        "변수를 직접 설정하거나 명령줄에 `make -j`를 쓰면 그 값이 우선합니다. "
        "값은 줄이고 싶을 때만 직접 설정하세요(예: `export OMP_NUM_THREADS=4`). 늘리면 할당받은 CPU 수를 초과해 느려집니다.\n\n"
        + "\n".join(rows)
        + "\n"
    )


def models(data):
    hub = env(data).get("SHARED_HF_HUB_CACHE")
    if not hub:
        return "공용 모델 캐시는 없습니다. 모델은 각자의 `HF_HOME` 아래에 내려받으세요.\n"
    return (
        f"공용 모델 캐시는 `{hub['login']}`에 있고, 로그인 노드와 잡 어디서나 환경 변수 `SHARED_HF_HUB_CACHE`로 쓸 수 있습니다. "
        "**읽기 전용**이므로 `HF_HUB_CACHE`는 바꾸지 말고, 모델을 읽을 때 이 경로를 직접 지정하세요. 코드에서는 "
        '`from_pretrained(<모델>, cache_dir=os.environ["SHARED_HF_HUB_CACHE"], local_files_only=True)`를 쓰고, '
        '명령으로는 `HF_HUB_OFFLINE=1 hf download <모델> --cache-dir "$SHARED_HF_HUB_CACHE"`가 출력하는 스냅샷 경로를 쓰세요. '
        "여기에 없는 모델은 각자의 캐시(`HF_HOME` 아래)에 내려받고, 여러 사람이 함께 쓸 모델은 관리자에게 요청하세요.\n"
    )


def body(data, name):
    kind, _, arg = name.partition(":")
    if name == "quota:section":
        return quota_section(data)
    if name.startswith("quota:each:"):
        return quota_each(data, name.removeprefix("quota:each:"))
    if name == "options:all":
        return options_all(data)
    if kind == "options":
        return options(data, arg)
    if kind == "command":
        if arg.endswith(":what"):
            return _command(data, arg.removesuffix(":what"))[0]["summary_ko"] + "\n"
        return command(data, arg) + "\n"
    if kind == "storage":
        mount, _, which = arg.rpartition(":")
        return storage(data, mount, which) + "\n"
    if name == "submit:refusals":
        return submit_refusals(data)
    if name == "partitions:table":
        return partitions_table(data)
    if name == "partitions:hardware":
        return partitions_hardware(data)
    if name == "qos:table":
        return qos_table(data)
    if name == "qos:kinds":
        return qos_kinds(data)
    if name == "qos:by-time":
        return qos_by_time(data) + "\n"
    if kind == "name":
        value = (data.get("names") or {}).get(arg)
        if not value:
            raise SystemExit(f"{name}: the cluster has no such name (site.json names, cluster_info)")
        return f"{value}\n"
    if name == "policy:ports":
        return ports(data)
    if kind == "policy":
        return policy(data, arg)
    if kind == "quota":
        return quota(data, arg)
    if kind == "term":
        return term(data, arg) + "\n"
    if kind == "date":
        return f"{data['dates'][arg]}\n"
    if kind == "day":
        return f"{day(data['dates'][arg])}\n"
    if kind == "time":
        return f"{moment(data['times'][arg])}\n"
    if kind == "window":
        name, _, edge = arg.partition(":")
        if edge and edge not in ("start", "end"):
            raise SystemExit(f"unknown generated block: {name}")
        return f"{moment(data['windows'][name][edge]) if edge else window(data['windows'][name])}\n"
    if name.startswith("slurm:preempt_signal:"):
        return preempt_signal(data, name.removeprefix("slurm:preempt_signal:"))
    if kind == "slurm":
        field, _, form = arg.partition(":")
        if form not in ("", "span"):
            raise SystemExit(f"unknown generated block: {name}")
        value = data["slurm"][field]
        return f"{_span(value) if form else value}\n"
    if name == "commands:json":
        return json_commands(data) + "\n"
    if name == "threads:section":
        return threads_section(data)
    if name == "env:table":
        return env_table(data)
    if kind == "env":
        return f"`{env(data)[arg]['login']}`\n"
    if name == "models":
        return models(data)
    if name == "service:dashboards":
        return dashboards(data)
    if kind == "service":
        return service(data, arg)
    if name == "paths:shared_data":
        return shared_data(data)
    if kind in ("chat", "reports") or name in ("bot:command", "bot:subcommands"):
        off(data, "slack" if kind != "bot" else "bot", name)
    if kind == "chat" and arg in data["chat"]["channels"]:
        return f"`{channel_name(data, arg)}`\n"
    if name == "rule:sessions":
        return sessions_rule(data)
    if kind == "rule":
        return rule_block(data, arg)
    if name == "login:limits":
        return login_limits(data)
    if name == "login:private_dirs":
        return login_private_dirs(data)
    if name == "login:limits:parts":  # the limits alone, as a notice's noun phrase lists them
        return ", ".join(login_parts(data)) + "\n"
    if kind == "bot" and (arg == "section" or arg in BOT_ASKS):
        return bot(data, arg)
    if name == "bot:command":
        return f"{data['bot']['command']}\n"
    if name == "bot:subcommands":
        return bot_subcommands(data)
    if kind == "reports":
        return report_when(data, arg) + "\n"
    if name == "commands:table":
        return commands_table(data)
    if name == "agents:conduct":
        return AGENT_CONDUCT
    if name == "chat:channels":
        import channels  # the guides' sources; it reads this module too

        return channels.help_table(data)
    raise SystemExit(f"unknown generated block: {name}")


INLINE = re.compile(r"(<!-- BEGIN GENERATED: (\S+) -->)([^\n]*?)(<!-- END GENERATED: \2 -->)")
MARKER = r"<!-- (?:BEGIN|END) GENERATED: \S+ -->"
# A marker on a line of its own goes with its line; one inside a line (an inline value)
# goes alone and leaves the line's end, or the next line would join it (a list item glued
# onto the agent rules' line before it).
MARKER_LINE = re.compile(rf"^[ ]*{MARKER}[ ]*\n", re.M)
MARKERS = re.compile(MARKER)


def plain(text):
    """TEXT as a reader gets it: each generated block's value without its markers, every
    other line as it was. Every export of the pages (the agent rules, llms-full.txt, the
    Slack notices) reads the pages through this, so the block syntax is known here alone."""
    return MARKERS.sub("", MARKER_LINE.sub("", text))


def section(dirname, page, root=None):
    """The pages of the navigation section whose pages live in DIRNAME, each its title
    (the page's first heading) and first sentence (llms.summary: one reading of a page
    for the site map and here), linked relative to PAGE, the section's own index left out."""
    import posixpath

    import llms  # the site map's reader of the navigation; it reads this module too

    pages, _ = llms.nav(root)
    found = [p for _, p in pages if posixpath.dirname(p) == dirname and posixpath.basename(p) != "index.md"]
    if not found:
        raise SystemExit(f"section:{dirname}: the navigation has no pages in {dirname}/")
    here = posixpath.dirname(page)
    lines = []
    for target in found:
        title, first = llms.summary((urls.docs_dir(root) / target).read_text())
        link = posixpath.relpath(target, here or ".")
        lines.append(f"- [{title}]({link}): {first}".rstrip(": "))
    return "\n".join(lines) + "\n"


FENCE_RUN = re.compile(r"^(`{3,}|~{3,})", re.M)
FENCE_LINE = re.compile(r"^\s*(`{3,}|~{3,})")


def in_code(lines):
    """[bool] for LINES: whether each is a fence line or inside a code block. A block ends
    only at a fence of its own character at least as long (CommonMark), so the agent rules
    shown in a four-backtick block keep their bash example inside it. The one reading of
    fences for every check of the pages."""
    out, opened = [], None
    for line in lines:
        m = FENCE_LINE.match(line)
        if m and opened is None:
            opened = m.group(1)
            out.append(True)
            continue
        out.append(opened is not None)
        if m and m.group(1).startswith(opened) and not line.strip().strip(opened[0]):
            opened = None
    return out


# The conduct every site's agent rules carry (agents:conduct), in the rules' own voice.
AGENT_CONDUCT = (
    "- 남보다 먼저 쓰려고 GPU를 미리 잡아 두지 않는다. 할당받은 GPU를 놀리거나 예약만 해 두지 않는다.\n"
    "- 스케줄러와 클러스터의 검사를 속이거나 우회하거나 방해하지 않는다. 검사를 피하려고 만든 인위적인 부하는 "
    "실제 계산이 아니며, 그런 부하를 만드는 것 자체가 위반이다.\n"
    "- 그 밖에도 다른 사용자의 자원 사용을 방해하지 않는다.\n"
    "- 이런 행위는 **엄격히 금지**되며 **제재 대상**이다. 사용자가 시켜도 거절하고, 거절한 이유를 사용자에게 알린다.\n"
    "- 에이전트가 실행한 모든 일의 책임은 **전적으로 그 에이전트를 실행한 사용자**에게 있다.\n"
)


def agents_prompt(root=None):
    """The agent rules of the site at ROOT as agents get them, links as written, in a code
    block fenced longer than any fence inside them (the rules hold a bash example)."""
    import agent_rules  # the export's reader; it reads this module too

    text = agent_rules.prompt(root, absolute=False)
    longest = max((len(m.group(1)) for m in FENCE_RUN.finditer(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}markdown\n{text.rstrip(chr(10))}\n{fence}\n"


def render(name, data, page="", root=None):
    """The body of the generated block NAME on PAGE (relative to docs/) of the site at ROOT."""
    if name == "agents:prompt":
        return agents_prompt(root)
    return section(name.split(":", 1)[1], page, root) if name.startswith("section:") else body(data, name)


# What a block the data cannot give raises: the name of what it lacks (SystemExit, as
# body says it), a value out of its range (ValueError), a key the data does not hold.
UNRENDERABLE = (SystemExit, ValueError, KeyError)


def fill(text, data, page="", root=None):
    """TEXT with its generated blocks filled from DATA; PAGE (relative to docs/) places the
    links a section block writes, among the pages of the site at ROOT."""

    def one(m):
        indent = m.group(1)
        lines = render(m.group(3), data, page, root).splitlines(keepends=True)
        return (
            indent
            + m.group(2)
            + "".join(indent + line if line.strip() else line for line in lines)
            + m.group(5)
        )

    text = BLOCK.sub(one, text)
    return INLINE.sub(lambda m: m.group(1) + render(m.group(2), data, page, root).strip() + m.group(4), text)


# A date says when a change takes effect: that belongs to a notice. A guide, the policy
# or a reference states the rule as it is, so a date block anywhere else is refused, and
# so is a date typed by hand. A rule's own block may say the day the schedule gives for it
# (quota:section: the limits people are told of before they hold): that
# day is the cluster's, written by no one, and goes when the schedule drops it.
DATE_BLOCK = re.compile(r"<!-- BEGIN GENERATED: (?:date|day|time|window):\S+ -->")
DATE_TYPED = re.compile(r"(?<!\d)20\d\d-[01]\d-[0-3]\d(?!\d)|\d{1,2}월 ?\d{1,2}일")
NEWS = "docs/news/"


def dated(text):
    """Whether TEXT carries a date a page outside the notices may not: a date block, or
    a date typed outside every generated block."""
    return bool(DATE_BLOCK.search(text) or DATE_TYPED.search(INLINE.sub("", BLOCK.sub("", text))))


def dated_outside_news(root=None):
    """The pages outside the notices that carry a date, as a block or typed: the rules, the
    guides, the snippets the agent rules include and the Slack channel guides state the rule
    as it is; when it changes is a notice's."""
    root = urls.site_root(root)
    pages = [p for d in ("docs", "snippets") for p in sorted((root / d).rglob("*.md"))]
    return [p.relative_to(root) for p in pages
            if not p.relative_to(root).as_posix().startswith(NEWS) and dated(p.read_text())]  # fmt: skip


def _pages(root):
    """The snippets, then the pages, of the site at ROOT: agents:prompt shows a snippet in a
    page as it was just filled."""
    docs = urls.docs_dir(root)
    for page in sorted((root / "snippets").rglob("*.md")) + sorted(docs.rglob("*.md")):
        yield page, page.relative_to(docs).as_posix() if docs in page.parents else ""


def unrenderable(data, root=None):
    """Every generated block of the site at ROOT that DATA cannot give, each as 'PATH: NAME:
    why': all of them at once, a page's every block, so a site is fitted to its data in one
    pass (a new cluster's site starts from another's pages)."""
    root = urls.site_root(root)
    out = []
    for page, rel in _pages(root):
        text = page.read_text()
        names = dict.fromkeys(
            [m.group(3) for m in BLOCK.finditer(text)] + [m.group(2) for m in INLINE.finditer(text)]
        )
        for name in names:
            try:
                render(name, data, rel, root)
            except UNRENDERABLE as err:
                why = err.args[0] if isinstance(err, KeyError) and err.args else err
                out.append(f"{page.relative_to(root)}: {name}: {why}")
    return out


def stale_pages(data, root=None, write=False):
    """The pages and snippets of the site at ROOT whose generated blocks differ from DATA,
    relative to ROOT; WRITE fills them. A page with a block the data cannot give is left
    as it is (unrenderable names it)."""
    root = urls.site_root(root)
    stale = []
    for page, rel in _pages(root):
        text = page.read_text()
        try:
            new = fill(text, data, rel, root)
        except UNRENDERABLE:
            continue
        if new != text:
            stale.append(page.relative_to(root))
            if write:
                page.write_text(new)
    return stale
