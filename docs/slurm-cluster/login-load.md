# Login load

Two things a person starts on a login node cost everyone on the cluster, and go on for days:

- **A loop that asks the scheduler** (`watch -n 1 squeue`, a script of `sinfo` and `sleep 1`).
  slurmctld holds each person to a rate (`SlurmctldParameters=rl_enable`) and the client
  waits and asks again, so the loop is slowed and never ends: one was refused 90,000 times
  a day for six days, and every refusal is an answer slurmctld gives.
- **A tool that weighs a tree** (`du`, `ncdu`, `dust`) on the shared storage. It reads
  every entry from the file servers, for hours on a large tree; `usage storage` has a
  person's own figures from the file system's own count.

The rule `login-load` (`cluster_tools.login_load`, run each minute by `roles/host_evidence`
on `slurm-login` and `server-cluster` hosts) ends the program.

| Kind | Found when | Threshold (default) | Mode |
|---|---|---|---|
| `polling` | a program started Slurm's query clients (`squeue`, `sinfo`, `sacct`, `sstat`, `sprio`, `sshare`, `sdiag`, `scontrol`, `sacctmgr`, `sreport`) with the same arguments more often than every 2 s (`cluster_tools.slurm.ASK_SECONDS`), in every run for this long | `login_load_polling_minutes` (10) | `login_load_polling_mode` |
| `tree-size` | `du`, `ncdu`, `dust`, `gdu`, `dua`, `diskus`, `pdu`, `dutree` or `erd` with a directory of a shared file system (`fs_usage_filesystems`) open, running this long | `login_load_tree_size_seconds` (60) | `login_load_tree_size_mode` |

A `tree-size` program that a schedule started (cron, at, or a service of the person's own
systemd) is left to finish: what started it reads its answer, and a backup whose `du` was
ended took the missing size for an empty folder.

Each mode is `enforce` (the default), `report` (published and recorded, nothing ended) or
`off`.

## How a loop is told from work

A poller is counted by what happens, never by its name. Each run watches the host's new
processes for ten seconds and charges each client to the nearest program that was there
before: the `watch`, the shell script, the Python loop. What counts is how often it asks the
same question (the client and its arguments, a number in them as any number, so a loop over
job ids is one question). The limit is the interval `sq -i` takes at the least, one figure
for both: one redraw of `sq` asks several things of each cluster it shows, so a count of the
clients ended what `sq` offers. A sample cannot tell 2 s from a little less: a loop is found
from about every 1.6 s down. A workflow manager asks a few times a minute, far below.

The program and everything it started are ended, SIGTERM first, each judged again right
before (`cluster_tools.forbidden`, as the [login leftovers](login-leftovers.md)). The shell
that leads a session on a terminal is never ended, since that ends the person's session:
a loop typed at its prompt is `LoginLoadProcess`, for the administrators.

## What is said

`LoginLoadEnded` names each end; its person is told where the cluster tells people, and
finds it in `usage actions` everywhere. `journalctl -u host-evidence -g login-load` on the
host has each process and why.
