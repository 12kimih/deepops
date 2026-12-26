"""host_evidence: the facts of a host its alerts state and no exporter gives.

    host-evidence CONFIG.json

An alert states the facts of its moment (scripts/deepops/alert_evidence.py): who, what,
how much. Three of them no exporter here reports, so an administrator had to log in to
read them. Node_exporter textfile series, every minute:

  host_evidence_gpu_process_bytes{device,user,process,owner}
      The GPU memory of the processes that hold a GPU and are in no Slurm job
      (nvidia-smi's compute processes, whose /proc/<pid>/cgroup is no job's,
      cluster_tools.job_cgroup), summed per card, user and command. device is
      nvidia<NVML index>, the label the GPU alerts carry (host_gpu:dcgm_slurm_device:info,
      rules/slurm.yml); the minor number is another one where the driver probed the
      cards out of order.
      A job's own processes are not listed: Slurm's allocation says whose they are.
      owner is "person" (user their name, a subordinate UID's too) or "system": root's
      and a service account's (a diagnostic, a display server), which no person answers for.
      A person's are ended in the run that finds them (CONFIG's gpu_outside_mode,
      cluster_tools.forbidden) once they have run OUTSIDE_AFTER seconds, so a process
      on its way into a job's cgroup is not one; nobody's is exempt,
      a system account's is listed alone. Where the mode is off a person's are listed
      (a subordinate UID's as its person's) and none is ended: the usage reports count
      that use (rules/slurm.yml user_device:outside_gpu_util_ratio:max).
  host_evidence_gpu_type{device,gpu_type}  1
      Each card's type as Slurm names it, from the gres.conf Slurm reads here (CONFIG's
      gres: the Slurm directory and the node's name): the Type of the node's line whose
      File names the card's device minor, else the Type AutoDetect gives the card's NVML
      name (gres_topology.autodetect_type), "" where neither does. device is the NVML
      index's, as above, matched to the minor by the card's PCI bus.
  rule_ended_timestamp_seconds{rule="gpu-outside-job",device,user,process}
      When such a process was ended (for an hour after).
  host_evidence_gpu_outside_jobs_allowed  1
      Where gpu_outside_mode is off: a GPU in no job is how the host is used (no Slurm
      runs there, or the site lets people use the GPUs of its Slurm nodes directly), so
      the alerts on a busy card no job holds and on a person's process on one
      (rules/slurm.yml GpuBusyWithoutJob, GpuProcessOutsideJob) leave it out.
  host_evidence_user_memory_bytes{user,source}
      The memory each person holds that the kernel cannot drop (held: anonymous and
      shared memory and the kernel's own memory charged to them, its reclaimable slab
      left out; the page cache is left out too, the kernel frees it before anyone is
      killed), of their logins (source "login": user-<uid>.slice) and of their jobs
      (source "job": each job's cgroup, the user its processes run as).
  host_evidence_memory_outside_jobs_bytes
      What the host holds outside its Slurm jobs that the kernel cannot drop: all that
      is not available (MemTotal less MemAvailable of /proc/meminfo) less what every
      job's cgroup holds (held; cluster_tools.job_cgroup.job_dirs), the two read moments
      apart in one run. Two exporters sampled at different moments would count a job's
      memory of one moment as the system's. Only on a host with Slurm's job scope.
  host_evidence_user_memory_max_bytes{user}
      The memory limit of each person's logins (their user slice's memory.max; none
      where it is unlimited): the login node limit (cluster_tools_user_slice_limits, roles/cluster_tools).
  host_evidence_people_memory_max_bytes
      The memory limit of everyone's logins together (user.slice's memory.max; none where
      it is unlimited): the host's memory less what it keeps for its system
      (cluster_tools_system_reserve, roles/cluster_tools).
  host_evidence_user_oom_kills{user}
      How many of a person's login processes the kernel killed at either limit (the
      slice's memory.events oom_kill), as the kernel counts them since the slice began.
  rule_ended_timestamp_seconds{rule="login-limits",user}
      When the kernel last killed one of them (for an hour after): a count above this
      host's last run's (LOGIN_RULE). The person is told by DM after it (cluster_tools.person_alerts). A host's first run tells nothing: it has
      no count to compare.
  host_evidence_unit_failed_info{name,result,detail}  1
      Each failed systemd unit: systemd's Result (exit-code, signal, timeout,
      oom-kill, start-limit-hit, ...) and, in detail, the main process's exit status
      or signal with it ("exit-code, status 1").
  host_evidence_unit_stopped_info{name}  1
      Each unit the host starts at boot (a service, socket, timer or path among
      default.target's dependencies) that ran for STOPPED_AFTER seconds or more since
      boot and is now neither running nor failed: something stopped it. A package's
      script stopped the accounting database this way and no exporter said so
      (2026-12-05): node_exporter gives a unit's state, not that it is meant to run.
      Left out: a oneshot that does not stay active, a oneshot whose stop runs
      nothing (no ExecStop or ExecStopPost: what it did stays, as a wait-online
      unit's stop when its network manager restarts), a service a timer, path or
      socket starts, and what ran only briefly (a boot-time job).
  host_evidence_unit_restarted_timestamp_seconds{name}
      Each such unit that runs now because it ended by itself and systemd started it
      again (NRestarts, which a start by hand or a deploy sets back to 0): when this run
      began. It is neither failed nor stopped, so nothing above names it: every
      container of a controller was removed and back 10 s later, unseen (2026-12).
      Left out: a run that began within STOPPED_AFTER of the boot (a service that
      waited for another), and a login prompt, which ends at each logout.
  host_evidence_nft_table_missing_info{family,table}  1
      Each nftables table a unit of roles/nft_table loaded (its note RUN/<unit>.loaded
      names the ruleset, the ruleset its tables) that the kernel no longer holds:
      somebody deleted it or flushed every rule. The unit stays active, so nothing
      above names it: a controller ran two hours without its inbound filter (2026-12).
  host_evidence_dns_server_up{server}
      Each nameserver of /etc/resolv.conf: 1 when it answered a query of this run (any
      answer, DNS_TRIES of DNS_WAIT seconds each), 0 when none came. The libc asks them
      in order and waits five seconds for a silent one before the next, so every name
      still resolves and nothing fails: the nodes of a cluster named a host that ran no
      DNS server first, and each lookup took five seconds for years (2026-12).
  host_evidence_boot_unclean
      In the first day after a boot: 1 when the host went down without shutting down
      (power lost, a crash, a reset), 0 after a shutdown, by its journal
      (cluster_tools.boots). No series where that does not reach back to the boot before.
  host_evidence_journal_files_left_out
      Beside that: how many files of its journal could not be read. A boot whose file that is
      counts as one without a shutdown (cluster_tools.boots), so the alert says it.
  host_evidence_boots_judged
      1 where the journal outlives a boot, 0 where it does not (a root filesystem in
      memory): nothing on such a host can tell a crash from a reboot, and its health check
      does not count them (roles/nhc check_unclean_boots).
  host_evidence_sel_event_info{place,event}  1
      In the first hour after an unclean boot, the last SEL_ENTRIES entries of the BMC's
      event log (ipmitool sel elist) dated within a day of its newest, read once: what
      the hardware saw. No BMC or no ipmitool: no series.
  host_evidence_sel_supplies_detected
      How many power supplies those entries say the BMC detected ("Presence detected"):
      all of them means the BMC itself started again, so the mains was gone.
  host_evidence_journal_wait_ratio{device,mountpoint,waits_on}
      What each ext4 journal thread (jbd2/<device>) waited on, as the share of this
      run's looks at its kernel stack (LOOKS, a second apart) it was found waiting
      there: "data writeback" (a commit waits for file data to reach the disk: its
      own ordered data, or data a throttled cgroup's writeback holds), "open handles",
      "checkpoint", "the disk" (the journal's own blocks or a flush), "other". An idle
      or running journal has no series. Every write on the filesystem waits behind a
      waiting journal, on an NFS server each client's too.
  host_evidence_journal_holder_ratio{user,process}
      Who held a journal at "open handles": a commit waits until every open transaction
      ends, so one task asleep inside its own holds all writes. Each task in
      uninterruptible sleep whose kernel stack is inside a transaction (HOLDS) and not
      waiting for the journal itself, as the share of this run's looks; a stack does
      not say on which filesystem.
  host_evidence_nfsd_blocked{waits_on}
      The NFS server threads in uninterruptible sleep, by what their kernel stack
      waits on: "the journal", "the dirty limit", "data writeback", "a lock", "the
      disk", "other".
  host_evidence_outside_job_processes{user,process}
      On a host where people run only inside Slurm jobs (JOBS_ONLY, the rule
      roles/node_user_policy writes): each person's processes in no job's cgroup, by
      command, but those of the rule's exempt (node_user_policy_jobs_only_users). A
      person is an account from the
      rule's uid_min to uid_max but deepops' service accounts (cluster_tools.accounts,
      from the site facts: site_info in CONFIG, default cluster_tools.site's), or the owner of a subordinate ID range in SUBUID (a
      rootless container's processes run as one). Whatever started a process (a
      crontab, an at job, a user manager, a container, a daemon a job left), the fact
      is the same. Each is ended in the run that finds it (CONFIG's outside_mode,
      cluster_tools.forbidden) once it has run OUTSIDE_AFTER seconds; the ones left
      are counted here (report, or not ended).
  rule_ended_timestamp_seconds{rule="process-outside-job",user,process}
      When such a process was ended (for an hour after).
  host_evidence_site_facts_unread
      1 while the site facts do not say who is a service (missing, damaged or an older
      role's): nobody is taken for a person then, so nothing is ended of anybody and no
      person's process outside a job, container or GPU process is counted.
  host_evidence_jobs_only
      1 where that rule was read, 0 where the host has none.
  host_evidence_docker_unmanaged{state,user}
  host_evidence_docker_unmanaged_stale{state,user}
      With docker in CONFIG ({socket, label, mode}): the containers the host's dockerd
      holds that deepops did not start (no label, which roles/container_service sets),
      running or stopped, by owner (cluster_tools.docker_containers: the one person whose
      home holds the bind mounts, "" for nobody's), and of those the ones made more than
      OUTSIDE_AFTER seconds ago. They run outside Slurm, its limits and its cleanup.
      Where the site forbids them (a computing node: mode enforce) a person's that runs
      past OUTSIDE_AFTER is stopped and removed in the run that finds it, its volumes
      kept; one whose
      owner nobody can tell is counted alone; nobody's is exempt.
  rule_ended_timestamp_seconds{rule="container-outside-slurm",user,process}
      When such a container (process: its name) was removed (for an hour after).
  host_evidence_login_leftover_processes{user,kind,process,mode}
  host_evidence_login_stuck_processes{user,process}
  rule_ended_timestamp_seconds{rule="login-leftovers",user,kind,process}
      With login_leftovers in CONFIG (a login node, roles/host_evidence): what people
      left behind there over time, told apart from what they keep running on purpose,
      and ended per kind on its mode (cluster_tools.login_leftovers says each kind, its
      threshold and its reason).
  host_evidence_login_load_processes{user,kind,process,mode}
  rule_ended_timestamp_seconds{rule="login-load",user,kind,process}
      With login_load in CONFIG (a login node, roles/host_evidence): what loads the
      scheduler or the shared storage from there, ended per kind on its mode
      (cluster_tools.login_load says each kind and its threshold).
  host_evidence_part_last_success_timestamp_seconds{part}
      When each command a part of this is read with last answered (since when it has not,
      for one that never did): a part that keeps failing leaves the others' time current,
      so it was a line in this unit's journal every minute and nothing said so.
  host_evidence_last_success_timestamp_seconds
      When this was measured.

A waiting journal's stack and each holder's are also written to stderr (the journal of
this unit), so the frames are there to read after the stall.

A source that is not there is left out and never fails the run: a host without NVIDIA
GPUs has no card in the driver's files (nvidia-smi, which an image shared with the GPU
nodes still holds there, is not asked), cgroup v1 has no memory.stat of this layout. One that is there
and does not answer is said on stderr (the journal) and left out the same way, so one
hung nvidia-smi does not cost the other facts.

CONFIG: proc_root, cgroup_root, textfile, and the commands nvidia_smi and systemctl;
optionally jobs_only, subuid, run, resolv_conf and nft (by default the paths the roles use),
and docker. Beside the processes and containers above it ends it changes nothing; they and the kernel stacks need root. Python 3.9 or newer, standard library only.
"""

import calendar
import json
import os
import re
import shutil
import socket
import struct
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from . import (accounts, boots, config, dates, docker_containers, enforcement, forbidden, gres_topology, job_cgroup,
               login_leftovers, login_load, path_placement, proc, prom, unit_guard)  # fmt: skip
from .accounts import name_of
from .cleanup import unescape_mount
from .cli import run_main
from .exits import CANNOT_RUN
from .files import listed, write_textfile
from .procfs import read
from .procfs import uid as uid_of

CONFIG_KEYS = {"proc_root": str, "cgroup_root": str, "textfile": str, "nvidia_smi": str, "systemctl": str}
CONFIG_OPTIONAL = {"jobs_only": str, "subuid": str, "journalctl": str, "journal": str, "machine_id": str, "ipmitool": str, "ipmi_device": str, "run": str,
                   "nft": str, "resolv_conf": str, "gpu_outside_mode": str, "outside_mode": str, "people_uids": list,
                   "docker": dict, "site_info": str, "login_leftovers": dict, "login_load": dict, "gres": dict}  # fmt: skip
# The administrators no rule ended anything of: since 2026-12-14 no person is exempt but
# from the jobs-only rule, its own list (roles/node_user_policy). Accepted, never read.
CONFIG_RETIRED = {"exempt_uids": "2026-12-14", "wtmp": "2026-12-26"}
DOCKER_KEYS = {"socket", "label", "mode"}
# How long a process has run in no job before it is ended: one an SSH session starts
# is moved into the job's cgroup within the login.
OUTSIDE_AFTER = 60
JOBS_ONLY = "/etc/deepops/jobs-only.json"
SUBUID = "/etc/subuid"
RUN = "/run"
RESOLV_CONF = "/etc/resolv.conf"
# How long a DNS server has to answer (seconds), and how often it is asked: a datagram is
# lost now and then, and the libc itself gives it five seconds.
DNS_WAIT, DNS_TRIES = 2, 3
IPMI_DEVICE = "/dev/ipmi0"
SEL_ENTRIES = 16
# When after an unclean boot the BMC's log is read: the BMC and its driver are up.
SEL_AFTER, SEL_UNTIL = 180, 3600
SUPPLY = re.compile(r"Power Supply (.+?), Presence detected\b.*, Asserted$")
USER_SLICE = re.compile(r"^user-(\d+)\.slice$")
# The rule a kill at the login memory limit is published under, and its count's series.
LOGIN_RULE = "login-limits"
OOM_KILLS = "host_evidence_user_oom_kills"
# memory.stat's counts of what cannot be dropped under pressure (Linux cgroup v2,
# conformance/host_evidence.yml): anonymous and shared memory, and the kernel's own
# memory less its reclaimable slab, with the socket buffers, charged apart from it, and
# huge pages, listed where the hierarchy counts them (memory_hugetlb_accounting, as
# Ubuntu 26.04's systemd mounts it); before "kernel" (Linux 5.18), the parts it sums.
HELD = ("anon", "shmem")
KERNEL_PARTS = ("kernel_stack", "pagetables", "percpu", "vmalloc", "slab_unreclaimable")
# How the main process of a unit ended (ExecMainCode: the CLD_* of waitid(2)).
ENDED = {"1": "status", "2": "signal", "3": "signal"}
# How long one command may take, and all of a run's together: past it the commands left are
# not started and their parts said unanswered. The textfile is written at the run's end,
# so what hangs costs its own part, never the unit's bound (host-evidence.service
# TimeoutStartSec) and with it every rule this run enforces.
TIMEOUT = 15
BUDGET = 25
SPENT = [0.0]
# How long a unit must have run for its stop to be one: a job of the boot runs seconds.
STOPPED_AFTER = 600
STOPPED = "Id,LoadState,ActiveState,Type,RemainAfterExit,ExecStop,ExecStopPost,TriggeredBy,ActiveEnterTimestampMonotonic,InactiveEnterTimestampMonotonic,NRestarts"
LOGIN_PROMPT = re.compile(r"(serial-|container-|console-)?getty(@|[.])")
# How often a run looks at the journal threads' stacks, and how far apart (seconds): a
# stall of a few seconds is seen by some of them.
LOOKS = 5
GAP = 1.0
JOURNAL = re.compile(r"^jbd2/(.+)-\d+$")
# A line of /proc/<pid>/stack: "[<0>] function+0x26d/0x280 [module]".
FRAME = re.compile(r"\s*(?:\[<[^>]*>\]\s*)?([^\s+]+)")
# What a kernel stack waits on, by a function named in it: the first entry that
# matches, the narrower wait first (a wait for writeback also sleeps in io_schedule).
JOURNAL_WAITS = (
    ("data writeback", ("folio_wait_writeback", "wait_on_page_writeback", "filemap_fdatawait",
                        "journal_finish_inode_data_buffers")),
    ("open handles", ("jbd2_journal_wait_updates",)),
    ("checkpoint", ("jbd2_log_do_checkpoint", "jbd2_cleanup_journal_tail")),
    ("the disk", ("submit_bio_wait", "wait_on_buffer", "blkdev_issue_flush", "io_schedule", "bit_wait_io")),
)  # fmt: skip
# Functions of ext4 and jbd2 that run inside an open transaction (Linux 6.8).
HOLDS = ("ext4_mb_new_blocks", "ext4_free_blocks", "ext4_ext_remove_space", "ext4_ext_truncate",
         "ext4_ext_insert_extent", "ext4_new_inode", "ext4_free_inode", "ext4_add_entry", "ext4_delete_entry",
         "ext4_orphan_add", "ext4_orphan_del", "ext4_reserve_inode_write", "ext4_mark_inode_dirty",
         "jbd2_journal_get_write_access", "jbd2_journal_get_create_access")  # fmt: skip
NFSD_WAITS = (
    ("the journal", ("wait_transaction_locked", "jbd2_log_wait_commit", "jbd2_log_wait_for_space",
                     "jbd2_complete_transaction")),
    ("the dirty limit", ("balance_dirty_pages",)),
    ("data writeback", ("folio_wait_writeback", "wait_on_page_writeback", "filemap_fdatawait")),
    ("a lock", ("rwsem_down_write_slowpath", "rwsem_down_read_slowpath", "mutex_lock_slowpath")),
    ("the disk", ("submit_bio_wait", "wait_on_buffer", "io_schedule", "bit_wait_io")),
)  # fmt: skip


def load_config(path):
    """The config roles/host_evidence writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if "gpu_outside_mode" in cfg:
        cfg["gpu_outside_mode"] = enforcement.mode(
            cfg["gpu_outside_mode"], "gpu_outside_mode", path, enforcement.SETTINGS
        )
        if len(cfg.get("people_uids", ())) != 2:
            raise config.ConfigError(f"{path}: gpu_outside_mode needs people_uids: [first, last]")
    if "outside_mode" in cfg:
        cfg["outside_mode"] = enforcement.mode(
            cfg["outside_mode"], "outside_mode", path, enforcement.SETTINGS
        )
    if "docker" in cfg:
        docker = cfg["docker"]
        if set(docker) != DOCKER_KEYS or not all(isinstance(v, str) for v in docker.values()):
            raise config.ConfigError(f"{path}: docker is {{socket, label, mode}}, each a string")
        docker["mode"] = enforcement.mode(docker["mode"], "docker.mode", path, enforcement.SETTINGS)
        if len(cfg.get("people_uids", ())) != 2:
            raise config.ConfigError(f"{path}: docker needs people_uids: [first, last]")
    # Empty where the host is no login node (roles/host_evidence), as collect reads it.
    if cfg.get("login_leftovers"):
        cfg["login_leftovers"] = login_leftovers.config(cfg["login_leftovers"], path)
    if cfg.get("login_load"):
        cfg["login_load"] = login_load.config(cfg["login_load"], path)
    return cfg


UNREAD = "host_evidence_site_facts_unread"

# {part: whether every command of it answered} of this run (answer()).
PARTS = {}


def answer(argv, what):
    """ARGV's output, or None (said on stderr) when it fails or hangs; noted in PARTS as
    the part WHAT."""
    began, left = time.monotonic(), BUDGET - SPENT[0]
    try:
        if left <= 0:
            raise proc.TimeoutExpired(argv, BUDGET)
        out = proc.run(argv, timeout=min(TIMEOUT, left), capture_output=True, text=True).stdout
    except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        print(f"host-evidence: {what}: {e}", file=sys.stderr)
        out = None
    SPENT[0] += time.monotonic() - began
    PARTS[what] = PARTS.get(what, True) and out is not None
    return out


def part_times(kept, now):
    """{series: when the part last answered} of PARTS: NOW for one that did, else what
    KEPT (the last textfile's series) holds, else NOW: since when it has not."""
    out = {}
    for part, answered in PARTS.items():
        key = prom.key("host_evidence_part_last_success_timestamp_seconds", part=part)
        out[key] = int(now if answered else float(kept.get(key, now)))
    return out


def has_cards(proc_root):
    """Whether the loaded NVIDIA driver lists a card, by its own files."""
    base = os.path.join(proc_root, "driver/nvidia/gpus")
    return os.path.isdir(base) and bool(os.listdir(base))


def gpu_devices(nvidia_smi):
    """{GPU UUID: "nvidia<NVML index>"}."""
    out = answer([nvidia_smi, "--query-gpu=uuid,index", "--format=csv,noheader"], "nvidia-smi")
    cards = ([part.strip() for part in line.split(",")] for line in lines(out))
    return {card[0]: f"nvidia{card[1]}" for card in cards if len(card) == 2 and card[1].isdigit()}


def bus_id(text):
    """A PCI address as the driver's /proc directory spells it: nvidia-smi's
    "00000000:1B:00.0" is "0000:1b:00.0"."""
    domain, _, rest = text.strip().partition(":")
    return f"{int(domain, 16):04x}:{rest.lower()}" if rest else ""


def gpu_types(nvidia_smi, proc_root, gres):
    """{"nvidia<NVML index>": Slurm type} of this host's cards, as Slurm names them from
    the gres.conf of GRES's node ({conf_dir, node}, the one Slurm reads here): the Type of
    the line whose File names the card's device minor, else, under AutoDetect, the Type of
    a line without File that Slurm gives the card's NVML name (gres_topology.autodetect_type),
    "" where neither does. Slurm's own rule read, not slurmd -G run: that sets up Slurm's
    cgroups for itself, and fails inside a service. {} where the driver lists no card or
    GRES is not given."""
    if not gres or not has_cards(proc_root):
        return {}
    text = read(gres_topology.gres_conf(gres["conf_dir"])) or ""
    records, autodetect = gres_topology.node_records(text, gres["node"])
    by_file, detected = {}, []
    for line in records:
        keys = {k.lower(): v for k, v in line.items()}
        if keys.get("name") == "gpu" and keys.get("type"):
            if keys.get("file"):
                by_file.update(dict.fromkeys(gres_topology.files(keys["file"]), keys["type"]))
            elif autodetect != "off":
                detected.append(keys["type"])
    out = answer([nvidia_smi, "--query-gpu=index,pci.bus_id,name", "--format=csv,noheader"], "nvidia-smi")
    types = {}
    for card in lines(out):
        index, bus, name = (part.strip() for part in (card.split(",", 2) + ["", ""])[:3])
        info = read(os.path.join(proc_root, "driver/nvidia/gpus", bus_id(bus), "information")) or ""
        minor = re.search(r"(?m)^Device Minor:\s*(\d+)", info)
        if index.isdigit():
            named = by_file.get(f"/dev/nvidia{minor[1]}") if minor else None
            types[f"nvidia{index}"] = (
                named if named is not None else gres_topology.autodetect_type(name, detected)
            )
    return types


def lines(text):
    return [line for line in (text or "").splitlines() if line.strip()]


def in_no_job(base):
    """(uid, command) of the process at BASE (/proc/<pid>) that is in no Slurm job, or None:
    a job's own, or gone meanwhile."""
    kind, _ = job_cgroup.classify(read(os.path.join(base, "cgroup")))
    uid = uid_of(read(os.path.join(base, "status")))
    if kind in ("job", "bad") or uid is None:
        return None
    return uid, (read(os.path.join(base, "comm")) or "").strip()


def gpu_processes(nvidia_smi, proc_root):
    """[{device, pid, uid, process, bytes}] of the GPU processes in no Slurm job, one for
    each card a process holds, or [] where NVIDIA_SMI is not installed or does not answer,
    or the driver lists no card: nothing runs on a GPU there, and nvidia-smi, asked, fails."""
    if not (os.path.isabs(nvidia_smi) and os.access(nvidia_smi, os.X_OK)) and not shutil.which(nvidia_smi):
        return []
    if not has_cards(proc_root):
        return []
    apps = answer(
        [nvidia_smi, "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
        "nvidia-smi",
    )
    device = gpu_devices(nvidia_smi) if lines(apps) else {}
    out = []
    for line in lines(apps):
        uuid, pid, used = (part.strip() for part in (line.split(",") + ["", ""])[:3])
        found = in_no_job(os.path.join(proc_root, pid)) if uuid in device and pid.isdigit() else None
        if found:
            # nvidia-smi gives MiB, or "[N/A]" where the driver cannot tell (some containers).
            out.append({"device": device[uuid], "pid": int(pid), "uid": found[0], "process": found[1],
                        "bytes": int(used) * 2**20 if used.isdigit() else 0})  # fmt: skip
    return out


def end_forbidden(cfg, rule_id, mode, rows, barred, what, uptime, **how):
    """End each process of ROWS ({pid, ...}) the rule RULE_ID forbids, on MODE: the ones
    BARRED(pid) names a person for (None: a job's, an exempt account's or gone) that have
    run OUTSIDE_AFTER seconds, so one on its way into a job's cgroup is not one. WHAT(row)
    says it in the log. (the rows ended, each with its user; the rows left)."""
    root = cfg["proc_root"]

    def end_one(item):
        def judge():
            if barred(item["pid"]) != item["user"]:
                raise PermissionError(f"process {item['pid']} is a job's, an exempt or another account's now")

        return forbidden.end(item["pid"], item["start"], judge, root, **how)

    items = {}
    for row in rows:
        pid = row["pid"]
        stat, user = read(os.path.join(root, str(pid), "stat")), barred(pid)
        if stat and user and forbidden.running_for(stat, uptime) >= OUTSIDE_AFTER:
            items[pid] = {"pid": pid, "start": forbidden.start_of(stat), "user": user, "what": what(row)}
    ended, _ = forbidden.act(
        mode, rule_id, items.values(), end_one, lambda line: forbidden.say(f"host-evidence: {line}")
    )
    users = {i["pid"]: i["user"] for i in ended}
    return [dict(r, user=users[r["pid"]]) for r in rows if r["pid"] in users], [
        r for r in rows if r["pid"] not in users
    ]


def containers_outside(
    cfg, kept, now, services=frozenset(), log=lambda line: forbidden.say(f"host-evidence: {line}")
):
    """{series: value} of the docker containers outside Slurm (cluster_tools.docker_containers),
    a person's (no account of SERVICES) that runs past OUTSIDE_AFTER stopped on the config's
    mode; {} without a dockerd, or with one that does not answer (said on stderr)."""
    docker = cfg["docker"]
    try:
        found = docker_containers.listed(docker["socket"])
    except (OSError, ValueError) as e:
        print(f"docker: {e}", file=sys.stderr)
        return {}
    if found is None:
        return {}
    owners = docker_containers.homes(found, *map(int, cfg["people_uids"]), services)
    made_before = now - OUTSIDE_AFTER
    found, removed = docker_containers.remove_outside(docker["mode"], docker["socket"], docker["label"], found,
                                                      made_before, owners, log)  # fmt: skip
    values = {}
    for (state, past, user), count in docker_containers.counted(
        found, docker["label"], made_before, owners
    ).items():
        name = "host_evidence_docker_unmanaged_stale" if past else "host_evidence_docker_unmanaged"
        values[prom.key(name, state=state, user=user)] = count
    values.update(forbidden.ended_series(docker_containers.RULE, removed, kept, now))
    return values


def services_of(cfg, values):
    """The UIDs of deepops' services (accounts.service_uids). Where the site facts do not say,
    everyone (accounts.EVERYONE): nothing is ended of anybody or counted as a person's in
    this run, which says so and sets UNREAD in VALUES; its other facts stand."""
    try:
        return accounts.service_uids(cfg.get("site_info"))
    except config.ConfigError as e:
        forbidden.say(f"host-evidence: {e}: nobody is taken for a person, nothing is ended")
        values[prom.key(UNREAD)] = 1
        return accounts.EVERYONE


def exempt_names(rule):
    """The logins the jobs-only RULE leaves out, the one rule with an exempt list."""
    return set((rule or {}).get("exempt", ()))


def end_gpu_processes(cfg, found, uptime, services=frozenset(), **how):
    """End each process of FOUND (gpu_processes) that the rule forbids, on CFG's
    gpu_outside_mode: a person's (person_of, by people_uids) in no job (end_forbidden).
    (labels of the ones ended, the rows of FOUND left)."""
    root = cfg["proc_root"]
    low, high = cfg.get("people_uids") or (1, 0)
    span = {"uid_min": low, "uid_max": high, "services": services}
    ranges = subordinate_ids(cfg.get("subuid", SUBUID))

    def barred(pid):
        """Whose process PID is while the rule forbids it, else None."""
        row = in_no_job(os.path.join(root, str(pid)))
        return person_of(row[0], span, ranges) if row else None

    ended, left = end_forbidden(cfg, "gpu-outside-job", cfg.get("gpu_outside_mode", enforcement.REPORT), found,
                                barred, lambda r: f"{r['process']} (pid {r['pid']}) on a GPU in no job", uptime,
                                **how)  # fmt: skip
    return [{"device": r["device"], "user": r["user"], "process": r["process"]} for r in ended], left


def end_gpu_containers(
    cfg, found, now, services=frozenset(), log=lambda line: forbidden.say(f"host-evidence: {line}")
):
    """Stop and remove, on CFG's gpu_outside_mode, each person's docker container that holds
    a GPU process of FOUND (gpu_processes: in no job). dockerd starts a container's
    processes as root or as whom the image names, so the process does not say whose it is;
    the container does (docker_containers.owner), and ending the process alone would let
    its restart policy start it again. (labels of the ones ended, the rows of FOUND left);
    a container that names nobody stays, its processes system ones."""
    docker, held = cfg.get("docker"), {}
    for row in found:
        container = docker_containers.holding(read(os.path.join(cfg["proc_root"], str(row["pid"]), "cgroup")))
        if container:
            held.setdefault(container, []).append(row)
    if not (docker and held):
        return [], found
    try:
        containers = [c for c in docker_containers.listed(docker["socket"]) or [] if c.get("Id") in held]
    except (OSError, ValueError) as e:
        print(f"docker: {e}", file=sys.stderr)
        return [], found
    owners = docker_containers.homes(containers, *map(int, cfg["people_uids"]), services)
    left, _ = docker_containers.remove_outside(cfg.get("gpu_outside_mode", enforcement.REPORT), docker["socket"],
                                               docker["label"], containers, now - OUTSIDE_AFTER, owners, log,
                                               rule="gpu-outside-job")  # fmt: skip
    kept = {c["Id"] for c in left}
    ended = [
        {"device": row["device"], "user": docker_containers.owner(c, owners), "process": row["process"]}
        for c in containers if c["Id"] not in kept
        for row in held[c["Id"]]
    ]  # fmt: skip
    gone = {row["pid"] for c in containers if c["Id"] not in kept for row in held[c["Id"]]}
    return ended, [row for row in found if row["pid"] not in gone]


def owned_gpu_processes(cfg, found, services=frozenset()):
    """FOUND (gpu_processes), each row with its user and owner: a person's (person_of) as
    theirs, any other as its system account's."""
    low, high = cfg.get("people_uids") or (1, 0)
    span = {"uid_min": low, "uid_max": high, "services": services}
    ranges = subordinate_ids(cfg.get("subuid", SUBUID))
    rows = ((row, person_of(row["uid"], span, ranges)) for row in found)
    return [
        {**row, "user": person or name_of(row["uid"]), "owner": "person" if person else "system"}
        for row, person in rows
    ]


def end_outside_jobs(cfg, rule, ranges, found, uptime, **how):
    """End each process of FOUND (outside_jobs) on a jobs-only host, on CFG's
    outside_mode: a person's (RULE's span, the subordinate RANGES; but the exempt of RULE)
    in no job (end_forbidden). (labels of the ones ended, the rows of
    FOUND left)."""
    root = cfg["proc_root"]
    exempt = exempt_names(rule)

    def barred(pid):
        row = in_no_job(os.path.join(root, str(pid)))
        user = person_of(row[0], rule, ranges) if row else None
        return user if user not in exempt else None

    ended, left = end_forbidden(cfg, "process-outside-job", cfg.get("outside_mode", enforcement.REPORT), found,
                                barred, lambda r: f"{r['process']} (pid {r['pid']}) in no job", uptime,
                                **how)  # fmt: skip
    return [{"user": r["user"], "process": r["process"]} for r in ended], left


def jobs_only_rule(path):
    """The rule of a host where people run only inside Slurm jobs, as
    roles/node_user_policy writes it at PATH: {"uid_min", "uid_max", "exempt": [names]},
    or None where the host is none (no file). A file that is there and not that rule is a
    ConfigError: the run fails, so the check is never off unseen (alert
    HostSystemdUnitFailed)."""
    text = read(path)
    if text is None:
        return None
    try:
        rule = json.loads(text)
        if not (isinstance(rule.get("uid_min"), int) and isinstance(rule.get("uid_max"), int)
                and isinstance(rule.get("exempt"), list)):  # fmt: skip
            raise ValueError("uid_min, uid_max (numbers) and exempt (a list) are needed")
    except (ValueError, AttributeError) as e:
        raise config.ConfigError(f"{path}: not a jobs-only rule: {e}") from None
    return rule


def subordinate_ids(path):
    """[(first, count, name)] of the subordinate ID ranges in PATH (/etc/subuid: a line
    a range, its owner's login name or UID, its first ID and how many, colon-separated,
    subuid(5)): a rootless container's processes run as one of them, and the range says
    whose they are."""
    out = []
    for line in lines(read(path)):
        name, first, count = (line.split(":") + ["", ""])[:3]
        if name and first.isdigit() and count.isdigit():
            out.append((int(first), int(count), name))
    return out


def person_of(uid, rule, ranges):
    """The person a process running as UID belongs to, or None for a system account
    (below uid_min, or a deepops service's of RULE's services: cluster_tools.accounts),
    nobody and the like (above uid_max) outside every subordinate range."""
    if rule["uid_min"] <= uid <= rule["uid_max"]:
        return None if uid in rule.get("services", ()) else name_of(uid)
    for first, count, name in ranges:
        if first <= uid < first + count:
            return name_of(int(name)) if name.isdigit() else name
    return None


def outside_jobs(proc_root, rule, ranges, exempt=()):
    """[{pid, user, process}] of the people's processes in no Slurm job (their
    /proc/<pid>/cgroup is no job's, cluster_tools.job_cgroup), but the EXEMPT's."""
    out = []
    for pid in os.listdir(proc_root) if os.path.isdir(proc_root) else []:
        if not pid.isdigit():
            continue
        base = os.path.join(proc_root, pid)
        uid = uid_of(read(os.path.join(base, "status")))
        user = person_of(uid, rule, ranges) if uid is not None else None
        if user is None or user in exempt:
            continue
        kind, _ = job_cgroup.classify(read(os.path.join(base, "cgroup")))
        if kind in ("job", "bad"):  # a job's, or gone meanwhile
            continue
        out.append(
            {"pid": int(pid), "user": user, "process": (read(os.path.join(base, "comm")) or "").strip()}
        )
    return out


def held(cgroup):
    """The bytes of CGROUP (a directory) the kernel cannot drop, or None without a
    memory.stat of the cgroup v2 layout."""
    stat = read(os.path.join(cgroup, "memory.stat"))
    if stat is None:
        return None
    fields = dict(line.split()[:2] for line in stat.splitlines() if len(line.split()) >= 2)
    if not all(fields.get(k, "").isdigit() for k in HELD):
        return None
    count = {k: int(v) for k, v in fields.items() if v.isdigit()}
    if "kernel" in count:
        kernel = count["kernel"] - count.get("slab_reclaimable", 0)
    else:
        kernel = sum(count.get(k, 0) for k in KERNEL_PARTS)
    return sum(count[k] for k in HELD) + max(kernel, 0) + count.get("sock", 0) + count.get("hugetlb", 0)


def meminfo(proc_root):
    """{field: bytes} of PROC_ROOT/meminfo, or {} where it cannot be read."""
    out = {}
    for line in (read(os.path.join(proc_root, "meminfo")) or "").splitlines():
        name, _, value = line.partition(":")
        parts = value.split()
        if parts and parts[0].isdigit():
            out[name] = int(parts[0]) * (1024 if parts[1:] == ["kB"] else 1)
    return out


def memory_outside_jobs(proc_root, cgroup_root):
    """The bytes the host holds outside its Slurm jobs that the kernel cannot drop
    (host_evidence_memory_outside_jobs_bytes), or None without Slurm's job scope, the
    meminfo counts, or a job's memory.stat of the v2 layout. A job that ends between
    the listing and the read holds nothing any more."""
    jobs, info = job_cgroup.job_dirs(cgroup_root), meminfo(proc_root)
    if jobs is None or not {"MemTotal", "MemAvailable"} <= set(info):
        return None
    total = 0
    for path in jobs:
        directory = os.path.join(cgroup_root, path.lstrip("/"))
        size = held(directory)
        if size is None and os.path.isdir(directory):
            return None
        total += size or 0
    return max(info["MemTotal"] - info["MemAvailable"] - total, 0)


def login_memory(cgroup_root):
    """{user: bytes} of each user-<uid>.slice."""
    return {user: size for user, path in user_slices(cgroup_root) if (size := held(path)) is not None}


def user_slices(cgroup_root):
    """[(user, the slice's directory)] of each user-<uid>.slice."""
    base = os.path.join(cgroup_root, "user.slice")
    entries = sorted(os.listdir(base)) if os.path.isdir(base) else []
    return [(name_of(int(m[1])), os.path.join(base, e)) for e in entries if (m := USER_SLICE.match(e))]


def people_limit(cgroup_root):
    """user.slice's memory.max in bytes: everyone's logins together; None unlimited."""
    top = (read(os.path.join(cgroup_root, "user.slice", "memory.max")) or "").strip()
    return int(top) if top.isdigit() else None


def login_limits(cgroup_root):
    """({user: memory.max bytes}, {user: oom_kill count}) of each user slice: a slice
    with no limit (max) has no entry in the first, one unreadable in neither."""
    limits, kills = {}, {}
    for user, path in user_slices(cgroup_root):
        top = (read(os.path.join(path, "memory.max")) or "").strip()
        if top.isdigit():
            limits[user] = int(top)
        events = dict(line.split()[:2] for line in (read(os.path.join(path, "memory.events")) or "").splitlines()
                      if len(line.split()) >= 2)  # fmt: skip
        if events.get("oom_kill", "").isdigit():
            kills[user] = int(events["oom_kill"])
    return limits, kills


def oom_killed(kills, kept):
    """[{user}] of each person whose KILLS (login_limits) grew since KEPT (the last run's
    textfile): one killed since. Nothing on a first run (no textfile): it cannot tell a
    kill of now from one before. A slice new since then counts from zero."""
    if not kept:
        return []
    before = {dict(k[1]).get("user"): float(v) for k, v in kept.items() if k[0] == OOM_KILLS}
    return [{"user": user} for user, n in sorted(kills.items()) if n > before.get(user, 0)]


def job_memory(proc_root, cgroup_root):
    """{user: bytes} of the Slurm jobs here, each job's cgroup counted once and given to
    the user its processes run as (job_cgroup.owner)."""
    uids = {}
    for pid in os.listdir(proc_root) if os.path.isdir(proc_root) else []:
        if not pid.isdigit():
            continue
        path = job_cgroup.job_path(read(os.path.join(proc_root, pid, "cgroup")))
        uid = uid_of(read(os.path.join(proc_root, pid, "status"))) if path else None
        if uid is not None:
            uids.setdefault(path, Counter())[uid] += 1
    out = Counter()
    for path, counts in sorted(uids.items()):
        size = held(os.path.join(cgroup_root, path.lstrip("/")))
        if size is not None:
            out[name_of(job_cgroup.owner(counts))] += size
    return dict(out)


def failed_units(systemctl):
    """{unit: (result, detail)} of the failed units, or {} where SYSTEMCTL does not
    answer."""
    listed = answer(
        [systemctl, "list-units", "--state=failed", "--all", "--plain", "--no-legend"], "systemctl"
    )
    names = [line.split()[0] for line in lines(listed)]
    if not names:
        return {}
    shown = answer([systemctl, "show", "--property=Id,Result,ExecMainCode,ExecMainStatus", "--", *names],
                   "systemctl show")  # fmt: skip
    out = {}
    for block in (shown or "").split("\n\n"):  # one block a unit, a blank line between
        unit = dict(line.partition("=")[::2] for line in lines(block))
        if not unit.get("Id"):
            continue
        result = unit.get("Result", "")
        how = ENDED.get(unit.get("ExecMainCode", ""))
        out[unit["Id"]] = (result, f"{result}, {how} {unit['ExecMainStatus']}" if how else result)
    return out


def boot_units(systemctl):
    """{unit: its STOPPED properties} of the units the host starts at boot, or {} where
    SYSTEMCTL does not answer."""
    listed = answer([systemctl, "list-dependencies", "--plain", "--all", "--no-pager", "default.target"],
                    "systemctl list-dependencies")  # fmt: skip
    names = unit_guard.wanted(listed or "")  # the units the boot target pulls in
    if not names:
        return {}
    shown = answer([systemctl, "show", "--no-pager", f"--property={STOPPED}", "--", *names], "systemctl show")
    return unit_guard.parse(shown or "")


def boot_unclean(cfg):
    """(whether the host went down without a shutdown before its last boot, how many files of its
    journal were left out) by cluster_tools.boots; None where that cannot tell, or has no earlier
    boot."""
    told = []
    try:
        ends = boots.read(cfg.get("journalctl", "journalctl"), *journal_paths(cfg), told=told)[:-1]
    except (boots.NoAnswer, OSError) as e:
        print(f"host-evidence: {e}", file=sys.stderr)
        return None
    return (not ends[-1][1], len(told)) if ends else None


def journal_paths(cfg):
    return cfg.get("journal", boots.JOURNAL), cfg.get("machine_id", boots.MACHINE_ID)


def sel_events(ipmitool):
    """The last entries of the BMC's event log, newest last, those a day or more older
    than the newest left out: "2026-12-07 16:45:29 KST Power Supply PS1 Status, Presence
    detected (), Asserted"; an entry the BMC wrote before it knew the time keeps its words."""
    out, dated = [], []
    for line in lines(answer([ipmitool, "sel", "elist", "last", str(SEL_ENTRIES)], "ipmitool sel")):
        _, *cells = [cell.strip() for cell in line.split("|")]
        if len(cells) >= 3:
            at = sel_time(cells[0], cells[1])
            # The BMC's own wall clock, its zone as it says it.
            clock = (
                [dates.second(datetime.fromtimestamp(at, timezone.utc)), *cells[1].split()[1:]]
                if at
                else cells[:2]
            )
            out.append(" ".join(clock) + " " + ", ".join(c for c in cells[2:] if c))
            dated.append(at)
    newest = max((t for t in dated if t), default=None)
    return [e for e, t in zip(out, dated) if not (t and newest - t >= 86400)]


def sel_time(day, clock):
    """The BMC's "12/07/26", "16:45:29 KST" (ipmitool's in proc.LOCALE) as seconds on its
    own clock, or None ("Pre-Init": before the BMC knew the time)."""
    try:
        return calendar.timegm(time.strptime(f"{day} {clock.split()[0]}", "%m/%d/%y %H:%M:%S"))
    except (ValueError, IndexError):
        return None


def boot_facts(cfg, uptime):
    """{series: value} of how the host came to this boot (see the module's text)."""
    judged = boots.on_disk(*journal_paths(cfg))
    values = {prom.key("host_evidence_boots_judged"): int(judged)}
    found = boot_unclean(cfg) if judged and uptime < 86400 else None
    if found is None:
        return values
    unclean, left_out = found
    values[prom.key("host_evidence_boot_unclean")] = int(unclean)
    values[prom.key("host_evidence_journal_files_left_out")] = left_out
    ipmitool = cfg.get("ipmitool", "ipmitool")
    if unclean and SEL_AFTER <= uptime < SEL_UNTIL and os.path.exists(cfg.get("ipmi_device", IPMI_DEVICE)):
        name = "host_evidence_sel_event_info"
        kept = {k: 1 for k in prom.parse(read(cfg["textfile"]) or "") if k[0] == name}
        if not kept and shutil.which(ipmitool):  # once: the BMC is slow, and nothing changes
            kept = {
                prom.key(name, place=f"{n:02}", event=e): 1 for n, e in enumerate(sel_events(ipmitool), 1)
            }
        values.update(kept)
        supplies = {m[1] for k in kept if (m := SUPPLY.search(dict(k[1])["event"]))}
        if kept:
            values[prom.key("host_evidence_sel_supplies_detected")] = len(supplies)
    return values


def restarted_units(units, uptime):
    """{unit: seconds since it began to run} of UNITS that ended by themselves and were
    started again by systemd (see the module's text). UPTIME: seconds since boot."""
    out = {}
    for name, unit in units.items():
        if unit.get("ActiveState") != "active" or LOGIN_PROMPT.match(name):
            continue
        restarts, began = unit.get("NRestarts", ""), unit.get("ActiveEnterTimestampMonotonic", "")
        if (
            restarts.isdigit()
            and began.isdigit()
            and int(restarts)
            and int(began) >= STOPPED_AFTER * 1_000_000
        ):
            out[name] = uptime - int(began) / 1e6
    return out


def stopped_units(units):
    """The units of UNITS (boot_units) that ran and were stopped (see the module's text)."""
    out = []
    for name, unit in units.items():
        if unit.get("LoadState") != "loaded" or unit.get("ActiveState") != "inactive":
            continue
        try:  # microseconds since boot; 0 for never
            began, ended = (
                int(unit["ActiveEnterTimestampMonotonic"]),
                int(unit["InactiveEnterTimestampMonotonic"]),
            )
        except (KeyError, ValueError):
            continue
        if not began or ended - began < STOPPED_AFTER * 1_000_000:
            continue
        oneshot = unit.get("Type") == "oneshot"
        if name.endswith(".service") and (
            unit.get("TriggeredBy")
            or (oneshot and unit.get("RemainAfterExit") != "yes")
            or (oneshot and not unit.get("ExecStop") and not unit.get("ExecStopPost"))
        ):
            continue
        out.append(name)
    return out


def dns_answers(server, port=53, wait=DNS_WAIT):
    """Whether SERVER answers a DNS query (the root's name servers) at all."""
    query = (
        struct.pack(">HHHHHH", os.getpid() & 0xFFFF, 0x0100, 1, 0, 0, 0) + b"\0" + struct.pack(">HH", 2, 1)
    )
    try:
        family, kind, proto, _, address = socket.getaddrinfo(
            server, port, type=socket.SOCK_DGRAM, flags=socket.AI_NUMERICHOST
        )[0]
        with socket.socket(family, kind, proto) as s:
            s.settimeout(wait)
            s.connect(address)  # another host's datagram is no answer; a closed port is refused
            for _ in range(DNS_TRIES):
                s.send(query)
                try:
                    if s.recv(4096)[:2] == query[:2]:
                        return True
                except socket.timeout:
                    pass
    except OSError:
        pass
    return False


def dns_servers(path):
    """{nameserver of the resolv.conf PATH: whether it answers} (see the module's text)."""
    servers = re.findall(r"(?m)^\s*nameserver\s+(\S+)", read(path) or "")
    return {server: dns_answers(server) for server in dict.fromkeys(servers)}


# A table line of a ruleset (made, or with "delete"/"destroy" taken away again) or of
# `nft list tables`.
NFT_TABLE = re.compile(r"^(delete |destroy )?table (\w+) (\w+)(?: \{\}| \{)?$", re.M)


def tables_left(text):
    """The (family, name) of the tables TEXT leaves, its lines read in order as nft
    applies them: a ruleset that makes a table only to delete it (clearing what an older
    one loaded) leaves none."""
    left = set()
    for verb, family, name in NFT_TABLE.findall(text):
        (left.discard if verb else left.add)((family, name))
    return left


def missing_tables(run, nft):
    """The (family, name) of each nftables table a unit loaded and the kernel lacks (see
    the module's text)."""
    meant = set()
    try:
        notes = listed(run, ".loaded")
    except OSError as e:  # not known: the part has not answered
        print(f"host-evidence: nft: {run}: {e.strerror}", file=sys.stderr)
        PARTS["nft"] = False
        return []
    for note in notes:
        _, _, ruleset = (read(note) or "").strip().partition("  ")
        if ruleset.endswith(".nft"):
            meant |= tables_left(read(ruleset) or "")
    if not meant:
        return []
    held = answer([nft, "list", "tables"], "nft")
    return [] if held is None else sorted(meant - tables_left(held))


def frames(stack):
    """The functions of a kernel stack as /proc/<pid>/stack prints it, innermost first:
    "[<0>] kjournald2+0x26d/0x280" is kjournald2."""
    return [m.group(1) for line in lines(stack) if (m := FRAME.match(line))]


def waits_on(stack, table):
    """What STACK (frames) waits on by TABLE, or "other"."""
    for label, names in table:
        if any(name in frame for frame in stack for name in names):
            return label
    return "other"


def threads(proc_root):
    """{pid: comm} of this host's processes."""
    out = {}
    for pid in os.listdir(proc_root):
        if pid.isdigit():
            comm = read(os.path.join(proc_root, pid, "comm"))
            if comm:
                out[pid] = comm.strip()
    return out


def mount_of(proc_root, device):
    """Where DEVICE (the kernel's name: sdb1, dm-0) is mounted, by /proc/self/mountinfo,
    or "". Matched by its device number (/proc/partitions), as a mount's source names
    an LVM volume or a crypt device by its /dev/mapper name, never dm-N; by the
    source's name where the number is not listed."""
    number = ""
    for line in lines(read(os.path.join(proc_root, "partitions"))):
        fields = line.split()
        if len(fields) == 4 and fields[3] == device and fields[0].isdigit():
            number = f"{fields[0]}:{fields[1]}"
    for fields, after in path_placement.rows(read(os.path.join(proc_root, "self", "mountinfo")) or ""):
        source = after[1:2]
        if fields[2] == number or source and os.path.basename(source[0]) == device:
            return unescape_mount(fields[4])
    return ""


def blocked(base):
    """Whether the task of BASE (/proc/<pid> or a task directory) is in uninterruptible sleep."""
    return (read(os.path.join(base, "stat")) or "").rpartition(")")[2].split()[:1] == ["D"]


def holders(proc_root):
    """{(user, command): frames} of the tasks, every thread, asleep inside an open
    transaction (see the module's text)."""
    out = {}
    for pid in os.listdir(proc_root):
        tasks = os.path.join(proc_root, pid, "task")
        try:
            tids = os.listdir(tasks) if pid.isdigit() else []
        except OSError:  # gone meanwhile
            continue
        for base in (os.path.join(tasks, tid) for tid in tids):
            stack = frames(read(os.path.join(base, "stack"))) if blocked(base) else []
            if (
                waits_on(stack, NFSD_WAITS[:1]) == "the journal"
                or waits_on(stack, (("held", HOLDS),)) != "held"
            ):
                continue
            uid = uid_of(read(os.path.join(base, "status")))
            # a kernel worker's name carries its number: kworker/u96:3+flush-8:16
            command = (read(os.path.join(proc_root, pid, "comm")) or "").strip().partition("/")[0]
            if uid is not None and command:
                out.setdefault((name_of(uid), command), stack)
    return out


def journal_waits(proc_root, names, looks=LOOKS, sleep=time.sleep):
    """({(device, mountpoint, waits on): share of LOOKS} of the ext4 journal threads among
    NAMES ({pid: comm}) found waiting, {(user, command): share} of who held one open). A thread asleep in kjournald2 itself has nothing
    to commit; one whose stack cannot be read (not root, or it runs) is not waiting."""
    journals = {pid: m.group(1) for pid, comm in names.items() if (m := JOURNAL.match(comm))}
    seen, held_by, said = Counter(), Counter(), set()
    for look in range(looks if journals else 0):
        if look:
            sleep(GAP)
        open_handles = False
        for pid, device in journals.items():
            stack = frames(read(os.path.join(proc_root, pid, "stack")))
            if not stack or stack[0] == "kjournald2":
                continue
            label = waits_on(stack, JOURNAL_WAITS)
            seen[(device, label)] += 1
            open_handles |= label == "open handles"
            if (device, label) not in said:
                said.add((device, label))
                print(f"jbd2/{device} waits on {label}: {'; '.join(stack[:12])}", file=sys.stderr)
        for who, stack in holders(proc_root).items() if open_handles else ():
            held_by[who] += 1
            if who not in said:
                said.add(who)
                print(f"{who[0]} {who[1]} in an open transaction: {'; '.join(stack[:16])}", file=sys.stderr)
    waits = {(device, mount_of(proc_root, device), label): n / looks for (device, label), n in seen.items()}
    return waits, {who: n / looks for who, n in held_by.items()}


def nfsd_blocked(proc_root, names):
    """{waits on: threads} of the NFS server threads in uninterruptible sleep."""
    out = Counter()
    for pid, comm in names.items():
        if comm != "nfsd":
            continue
        if blocked(os.path.join(proc_root, pid)):
            out[waits_on(frames(read(os.path.join(proc_root, pid, "stack"))), NFSD_WAITS)] += 1
    return dict(out)


def collect(cfg, now=None, looks=LOOKS, sleep=time.sleep, uptime=None):
    """{series: value} of this host."""
    values = {}
    PARTS.clear()
    SPENT[0] = 0.0
    names = threads(cfg["proc_root"])
    waits, held_by = journal_waits(cfg["proc_root"], names, looks, sleep)
    for (user, command), share in held_by.items():
        values[prom.key("host_evidence_journal_holder_ratio", user=user, process=command)] = round(share, 3)
    for (device, mount, label), share in waits.items():
        labels = {"device": device, "mountpoint": mount, "waits_on": label}
        values[prom.key("host_evidence_journal_wait_ratio", **labels)] = round(share, 3)
    for label, count in nfsd_blocked(cfg["proc_root"], names).items():
        values[prom.key("host_evidence_nfsd_blocked", waits_on=label)] = count
    rule = jobs_only_rule(cfg.get("jobs_only", JOBS_ONLY))
    values[prom.key("host_evidence_jobs_only")] = 1 if rule else 0
    services = services_of(cfg, values)
    rule = {**rule, "services": services} if rule else rule
    uptime = time.clock_gettime(time.CLOCK_BOOTTIME) if uptime is None else uptime
    now = time.time() if now is None else now
    kept = prom.parse(read(cfg["textfile"]) or "")
    # The GPU processes first: their rule names the card. Off where no Slurm runs jobs:
    # there every GPU is in no job, and that is how it is used.
    # Where GPUs are used outside jobs (off) they are listed alone, for the usage reports.
    ended, left = [], []
    found = gpu_processes(cfg["nvidia_smi"], cfg["proc_root"])
    if cfg.get("gpu_outside_mode", enforcement.REPORT) != enforcement.OFF:
        removed, found = end_gpu_containers(cfg, found, now, services)
        ended, left = end_gpu_processes(cfg, found, uptime, services)
        ended = removed + ended
        left = owned_gpu_processes(cfg, left, services)
    else:
        left = [r for r in owned_gpu_processes(cfg, found, services) if r["owner"] == "person"]
        values[prom.key("host_evidence_gpu_outside_jobs_allowed")] = 1
    for device, gpu_type in gpu_types(cfg["nvidia_smi"], cfg["proc_root"], cfg.get("gres")).items():
        values[prom.key("host_evidence_gpu_type", device=device, gpu_type=gpu_type)] = 1
    values.update(forbidden.ended_series("gpu-outside-job", ended, kept, now))
    if rule:
        ranges = subordinate_ids(cfg.get("subuid", SUBUID))
        found = outside_jobs(cfg["proc_root"], rule, ranges, exempt_names(rule))
        gone, found = end_outside_jobs(cfg, rule, ranges, found, uptime)
        values.update(forbidden.ended_series("process-outside-job", gone, kept, now))
        for (user, command), count in Counter((r["user"], r["process"]) for r in found).items():
            values[prom.key("host_evidence_outside_job_processes", user=user, process=command)] = count
    if cfg.get("docker") and cfg["docker"]["mode"] != enforcement.OFF:
        values.update(containers_outside(cfg, kept, now, services))
    if cfg.get("login_leftovers"):
        values.update(login_leftovers.run(cfg["login_leftovers"], kept, now, proc_root=cfg["proc_root"]))
    if cfg.get("login_load"):
        values.update(login_load.run(cfg["login_load"], kept, now, proc_root=cfg["proc_root"]))
    for row in left:
        key = prom.key(
            "host_evidence_gpu_process_bytes",
            device=row["device"], user=row["user"], process=row["process"], owner=row["owner"],
        )  # fmt: skip
        values[key] = values.get(key, 0) + row["bytes"]
    limits, kills = login_limits(cfg["cgroup_root"])
    for user, n in limits.items():
        values[prom.key("host_evidence_user_memory_max_bytes", user=user)] = n
    everyone = people_limit(cfg["cgroup_root"])
    if everyone is not None:
        values[prom.key("host_evidence_people_memory_max_bytes")] = everyone
    for user, n in kills.items():
        values[prom.key(OOM_KILLS, user=user)] = n
    # Only where the logins have a limit, a person's own or everyone's together (the
    # reserve's): elsewhere a kill is the host's own OOM killer's.
    limited = {user: n for user, n in kills.items() if user in limits or everyone is not None}
    values.update(forbidden.ended_series(LOGIN_RULE, oom_killed(limited, kept), kept, now))
    outside = memory_outside_jobs(cfg["proc_root"], cfg["cgroup_root"])
    if outside is not None:
        values[prom.key("host_evidence_memory_outside_jobs_bytes")] = outside
    for source, table in (("login", login_memory(cfg["cgroup_root"])),
                          ("job", job_memory(cfg["proc_root"], cfg["cgroup_root"]))):  # fmt: skip
        for user, size in table.items():
            values[prom.key("host_evidence_user_memory_bytes", user=user, source=source)] = size
    for name, (result, detail) in failed_units(cfg["systemctl"]).items():
        # "name" as node_exporter's unit series have it
        values[prom.key("host_evidence_unit_failed_info", name=name, result=result, detail=detail)] = 1
    units = boot_units(cfg["systemctl"])
    for name in stopped_units(units):
        values[prom.key("host_evidence_unit_stopped_info", name=name)] = 1
    for family, table in missing_tables(cfg.get("run", RUN), cfg.get("nft", "nft")):
        values[prom.key("host_evidence_nft_table_missing_info", family=family, table=table)] = 1
    for server, up in dns_servers(cfg.get("resolv_conf", RESOLV_CONF)).items():
        values[prom.key("host_evidence_dns_server_up", server=server)] = int(up)
    values.update(boot_facts(cfg, uptime))
    for name, ago in restarted_units(units, time.clock_gettime(time.CLOCK_MONOTONIC)).items():
        values[prom.key("host_evidence_unit_restarted_timestamp_seconds", name=name)] = int(now - ago)
    values.update(part_times(kept, now))
    values[prom.key("host_evidence_last_success_timestamp_seconds")] = int(now)
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: host-evidence CONFIG.json", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        write_textfile(cfg["textfile"], prom.render(collect(cfg)))

    return run_main("host-evidence", body)


if __name__ == "__main__":
    sys.exit(main())
