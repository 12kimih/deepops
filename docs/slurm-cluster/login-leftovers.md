# Login leftovers

A login node collects what people leave behind: a program started with `nohup` that
waits for nothing, an agent CLI of a connection that dropped, an editor's server nobody
connects to any more, a tmux session not attached for a month, a process stopped with
Ctrl-Z and forgotten, the processes of someone who left. Each holds memory, processes
and file handles inside its owner's limits (the login limits, `cluster_tools_user_slice_limits`)
and keeps their session, `/dev/shm` and runtime directory alive. The rule
`login-leftovers` (`cluster_tools.login_leftovers`, run each minute by
`roles/host_evidence` on `slurm-login` and `server-cluster` hosts) finds them and,
kind by kind, ends them or only records what it would end.

## What is kept, and how it is told apart

People keep work running after logout on purpose, and a login node is where they do it.
The rule therefore never asks whether a process outlived its session; it asks whether
anyone still uses it, from four facts:

| Fact | Read from |
|---|---|
| Whether its owner is logged in now | logind's sessions (`loginctl show-session`): an SSH or terminal session in state `active` or `online`. A cron job's session is no one at the keyboard. |
| What it belongs to | The process tree: a terminal multiplexer's server (`tmux`, `screen`, `zellij`, `abduco`, `dtach`, `mosh-server`, by the executable, with no terminal) and everything under it; an editor's or notebook's server (an executable in the folder VS Code, VSCodium, Cursor, Windsurf, JetBrains' IDEs or Zed installs its server in below the home, `cluster_tools.editors`, by the path the kernel gives, which a program cannot rename; Jupyter by its command) and everything under it, with the shell that started it. |
| Whether a multiplexer is attached | A client of the same program, a process with a terminal, run by the owner. |
| Whether it does anything | The CPU time of its tree (it and every descendant, with the CPU of the children each reaped) in every minute's interval: below `login_leftovers_cpu_percent` of one core throughout is no use. |

Never judged by the tree kinds: a tree with a Slurm client (`srun`, `salloc`,
`sattach`, `sbatch --wait`) in it, since ending the client ends the job; the user
manager (`user@UID.service`), which logind stops after the last session; an SSH
session's own processes.

## Kinds

Each kind has a mode in `roles/deploy_defaults` (`login_leftovers_<kind>_mode`:
`enforce`, the default, `report` or `off`) and a threshold. Every span counts from the
first run that saw the fact: the host remembers presence, attachment and CPU in
`/var/lib/host-evidence/login-leftovers.json`, and a host that lost the file starts
every span again. Time without a run (more than 10 minutes) counts for no span: nobody
saw who logged in meanwhile.

| Kind | Found when | Action | Threshold (default) |
|---|---|---|---|
| `former` | the owner's login has ended (the roster: `status: left`, or past `ends` and `people_leave_grace_days`) | every process ended | none |
| `stopped` | stopped (state T) this long, under no multiplexer and no editor's server (judged with their tree) | the process ended | `login_leftovers_stopped_hours` (72) |
| `ide` | an editor's or notebook's server, its owner with no login and its tree unused this long | the tree ended; the editor starts its server again at the next connection | `login_leftovers_ide_hours` (12) |
| `multiplexer` | a multiplexer's server whose owner ran no client of it (mosh: had no login) and whose tree was unused this long | the tree ended | `login_leftovers_multiplexer_days` (30) |
| `idle` | a process of someone with no login this long, under no multiplexer and no editor's server, its tree unused this long | the tree ended | `login_leftovers_idle_hours` (24) |
| `zombie` | exited, not reaped by its parent this long | SIGCHLD to the parent, a person's own process only (never PID 1 or a systemd manager); a parent that is itself a leftover goes with its own kind | `login_leftovers_zombie_minutes` (60) |
| `stuck` | in uninterruptible sleep (state D) this long | none: no signal ends it; it usually waits on storage. Alert `LoginProcessStuck` to the administrators | `login_leftovers_stuck_minutes` (30) |

An end is `cluster_tools.forbidden`'s: SIGTERM, SIGKILL after its grace, each process
judged again right before (still that process, its owner's, in their user slice and in
no job), and the owner's sessions asked again first, so someone who logged in that
minute keeps everything. Ending a person's last leftovers ends their session scopes, so
logind then removes their `/dev/shm` objects (`RemoveIPC=yes`, roles/slurm) and
`/run/user/UID`.

## Record and alerts

Each process found is one line in the unit's journal the first time it crosses its
threshold, naming the rule, the kind and the reason (`journalctl -u host-evidence -g
login-leftovers`): `would end` on report, `ended` (or why not) on enforce. The host
publishes `host_evidence_login_leftover_processes{user,kind,process,mode}` for what is
still there, `host_evidence_login_stuck_processes{user,process}`, and
`rule_ended_timestamp_seconds{rule="login-leftovers",user,kind,process}` for an hour
after an end. Alerts (group `login-leftovers` of `roles/prometheus/files/rules/host-evidence.yml`):
`LoginLeftoverProcess` and `LoginLeftoverEnded` are the person's (class user: `usage`
shows them; a DM only of an end, where the cluster tells people,
`cluster_notify_medium`), `LoginProcessStuck` the administrators'.

## Enforce and report

Every kind is on `enforce` by default, as every other rule of the cluster: what a kind
judges is ended at once, and nothing waits for a notice (a removal of files alone does,
`cluster_removal_requires_notice`). A kind set to `report` in `config/group_vars`
(`login_leftovers_idle_mode: report`) ends nothing and records each process it would
have ended, with its reason; `playbooks/slurm-cluster/host-evidence.yml` (on standalone
servers the `server-cluster.yml` run) applies a change. The users' docs state each kind
and its mode from the rule's own values (the `rule:login-leftovers` block).

## Why this and not the standard switches alone

- logind's `KillUserProcesses=yes` ends a session's processes at logout, which "will
  break tools like screen and tmux, unless they are moved out of the session scope"
  ([logind.conf(5)](https://www.freedesktop.org/software/systemd/man/latest/logind.conf.html)),
  and every `nohup` training launcher with them. `KillExcludeUsers=` exempts people by
  name, not work by use. Both stay as the distributions ship them (no).
- `StopIdleSessionSec=` (systemd 252) stops a session whose idle hint has been set for
  that long, the whole scope with its multiplexer; SSH sessions do not report idleness
  (on a measured login node every SSH session's idle hint was unset), so it would judge
  nothing or the wrong thing.
- Per-user cgroup limits (the login limits; Arbiter2 at the University of Utah throttles
  the same way, by penalty tiers) bound what each person's processes use together, not
  how long idle ones stay; leftovers spend the limit of the person who left them.
- What stays with the standard tools: `/tmp` and `/var/tmp` (each person's own instance,
  roles/login_private_dirs, aged by tmpfiles.d as the distribution ages the shared
  ones), `/dev/shm` (`RemoveIPC=yes` at the last logout), `/run/user/UID` (logind,
  removed at the last logout), and the rootless container stores (roles/container_storage_gc:
  podman's storage and enroot's layer cache, unused for `cluster_user_cache_days`).
  One gap: enroot's unpacked containers (`ENROOT_DATA_PATH`, `/tmp/enroot-data/user-UID`
  on a cluster host) have a tmpfiles.d line of their own (roles/enroot), and
  systemd-tmpfiles does not age a path that has its own entry while cleaning its
  parent: nothing removes them until the host reboots (a login node whose root is in
  memory) or the person does.
