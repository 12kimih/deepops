# Job-scoped epilog cleanup

When a job ends, the Slurm epilog cleans up after it without touching the other jobs
of the same user that run on the node.

## What is removed, and when

The epilog's parts (`/etc/slurm/epilog.d/*-lastuserjob-*`) remove what a user left
behind on the node: stray processes, files in `/tmp` and `/dev/shm`, System V IPC
objects and POSIX message queues, enroot containers, and the user's SSH access entry.
They run only after the user's last job on the node, and only on a node people reach
through jobs alone.

On a node people also log in to (`slurm_node_takes_logins`) none of them runs. By default
that is each host of `slurm-login` (a login node that computes, a standalone server that
schedules its own GPUs) and every node under `slurm_login_on_compute`. A process in no job
there is someone's shell, desktop or tmux session, and Slurm has already killed the ending
job's own. What a crashed job left in System V IPC or in a container directory stays until
its owner removes it or the host reboots.

Whether another job is there is read from the node itself. Every process of a Slurm job
lives under the job's cgroup, and the epilog reads `/proc/<pid>/cgroup` to tell whether a
process is in one. It reads the cgroup structure, not a name: on cgroup v2 a job's
directory is a child of `slurmstepd.scope` other than `system` (Slurm names it by the
job's SLUID since 26.05, `job_<id>` before), on cgroup v1 a child of
`/slurm/uid_<uid>`. It needs no job id: before the epilog runs, Slurm has killed
the ending job's processes, so a process still in a job cgroup is another job's,
or one of the ending job's that Slurm could not kill. Per process:

| Process is in | Epilog does |
|---|---|
| a job cgroup | never touches it, and defers the per-user cleanup |
| no job cgroup (an orphan, for example a leftover daemon) | kills it only when the user has no other job on the node |
| Slurm's hierarchy but in no job, or a cgroup entry it cannot read or recognise | leaves it alone, logs it and defers the per-user cleanup |

The file cleanup (`/tmp`, `/dev/shm`), enroot directory removal, and SSH access
removal are per user, because files carry a user id and not a job id. They run only when
neither the node's job records nor its cgroups show another job of that user. If that
check cannot be completed, the cleanup is skipped and logged, then happens when the
user's next job ends. A skipped cleanup is a delay, not a loss.

### Asked of the node, never of the controller

Slurm's prolog and epilog page says these scripts "should not call Slurm commands
(e.g. squeue, scontrol, sacctmgr, etc)". The epilog asks the node instead:

- the job records: the prolog writes one file per job under `slurm_job_records_dir`
  (`/run/slurm-jobs`, root's alone) holding the job's uid, and the epilog removes its
  own before it asks. A job allocated on the node with no step running, or a
  suspended one, has its record. A record whose epilog never ran only defers that
  user's cleanup on the node until the next reboot empties `/run`. Jobs started
  before the records existed have none; their processes still count.
- the cgroups, as above.
- whether the job had the node to itself (the `*-exclusive-*` parts) comes from
  `SLURM_JOB_EXCLUSIVE`, which slurmd sets from the job's credential.

With `PrologFlags=Serial` (the role's) slurmd runs one prolog or epilog at a time on
a node, so a job placed there while an epilog runs starts its prolog, and records
itself, only after it.

### Limits

- A site's own `*-lastuserjob-*` script under `/etc/slurm/epilog.d` follows the same
  guard.
- Accounts listed in `/etc/slurm/localusers.backup`, and root, are exempt.
- It needs cgroup process tracking (`ProctrackType=proctrack/cgroup`, the DeepOps
  default). With another process tracker the epilog cannot tell which job a process
  belongs to and goes by the job records alone.
- Processes started outside Slurm while a job is finishing, for example over
  SSH, are not protected: they are not part of any job, so they count as
  unassigned and can be removed when the user's last job ends.

## Per-job `/tmp`, `/var/tmp` and `/dev/shm`

Each job gets its own empty `/tmp`, `/var/tmp` and `/dev/shm`, removed with
everything in them when the job ends, through Slurm's `namespace/linux` plugin.
The role writes `namespace.yaml` next to `slurm.conf` on the controller
(slurmctld serves it to every slurmd), names the plugin in `slurm.conf`
(`NamespaceType=namespace/linux`, with `Contain` in `PrologFlags`), and takes
both from one setting:

```yaml
slurm_job_private_dirs: [/tmp, /var/tmp, /dev/shm]   # [] turns it off
slurm_job_private_base: /var/spool/slurmd-private    # node-local disk
```

`/dev/shm` is always a fresh tmpfs; the other directories are bind mounts backed
by `slurm_job_private_base`, mounted `nodev,nosuid`. SSH sessions that
`pam_slurm_adopt` adopts into the job see the job's copies. The plugin needs
cgroup v2, which the role checks on every compute node. A site's own
`slurm_conf_template` must follow the setting too: the controller refuses a
template whose `NamespaceType` disagrees with it, or one that still uses the
deprecated `JobContainerType`.

When `/tmp` and `/dev/shm` are both per job, the epilog skips its own file
cleanup under them, which would reach only the host's copies. Inside the job
enroot makes its paths under a per-job directory itself (by default its data
path, `/tmp/enroot-data/user-<uid>`); the enroot prolog still makes the host's
copy, which Pyxis's job epilog needs ([job environment](job-environment.md)).

Changing either setting changes `namespace.yaml`, which slurmd applies only when it
restarts ("scontrol reconfigure is not sufficient") and which "can be disruptive to
jobs already running on the node" (`namespace.yaml(5)`). The controller therefore
refuses the change while any compute node is not drained or runs a job, naming them;
with every node drained and empty, the run writes it and each node restarts slurmd,
staying drained until you resume it. `-e slurm_namespace_undrained_ok=true` goes ahead
anyway. https://slurm.schedmd.com/namespace.yaml.html

### A filesystem of their own (`--tmp`)

On a node whose only disk is the root filesystem, the base shares it with the OS,
slurmd, its logs and the container caches: one job that fills its `/tmp` fills
them all, fails the other jobs on the node and drains it. `slurm_enable_job_scratch:
true` (`roles/job_scratch`, on `slurm-node`, before Slurm in the deploy) gives the
base an XFS filesystem of its own on every compute node alike: an image
preallocated on the root filesystem (`job_scratch_file`, at most `job_scratch_size`,
70% by default: a node whose root filesystem holds more gets a smaller image that
keeps `job_scratch_reserve` free, and the preview says each node's size) and
loop-mounted at the base
(`nodev,nosuid,noatime`, with `prjquota` so a limit per job needs no remount).
slurmd starts only with it mounted.

A node with empty disks of its own takes them instead (`local_disk_devices`,
[local disks](../deepops/local-disks.md)): one is
formatted as it is, several are striped into one md RAID 0 first, and the filesystem
is labelled `job-scratch` and mounted by its label, so every boot finds it whatever
names the kernel gave the disks. A Warewulf node gets the mount from its own entry in
`nodes.conf` (`roles/warewulf`; Warewulf writes a node's `/etc/fstab` at every boot),
its image the tools and slurmd's ordering, and a run on the booted node makes the
filesystem once (`playbooks/slurm-cluster/job-scratch.yml`). That is the way for a node whose root filesystem
lives in memory (a Warewulf node), where the base would otherwise be memory a job's
`/tmp` takes from its own allocation. The role formats only whole disks that hold
nothing (no partition table, filesystem or array metadata) and stops on any other,
unless `local_disk_wipe` names it; a
boot that does not find the filesystem in a minute goes on without it, and slurmd then
stays stopped, so the node shows down rather than running jobs with their `/tmp` in
memory. A node image never holds an image file or a mount: nodes of one image that
have no disks keep their directories as before.

Slurm learns each node's size: `TmpFS` is the base, and each node's `TmpDisk` the
filesystem's size in whole GiB (a local fact read on every deploy), so a job asks
for space with `--tmp=512G` and runs only where that much exists. A job that asks
for none may still use what is free; the filesystem bounds them all together.

The first deploy needs the node idle: mounting over the base would hide the
directories of running jobs, and the role stops if it finds any. A larger
`job_scratch_size` later grows the filesystem in place (running jobs keep their
files); XFS cannot shrink, so a smaller one stops the role. Turning it off removes
the fstab entry, slurmd's ordering and the image; the mount and its space go at
the next boot.

## IPC objects

System V shared memory segments, semaphores and message queues, and POSIX
message queues (`/dev/mqueue`), are kernel objects, not files in a directory a
job could get its own of: they outlive the processes that made them, and an MPI
or NCCL job that crashes leaves them behind. systemd-logind removes a user's at
their last logout; the role turns that on for login nodes (`RemoveIPC=yes`,
Ubuntu's default and not Rocky Linux's) and off for computing nodes
(`RemoveIPC=no`, `slurm_fix_shm`), since a job is no login and a logout must
not pull them from a running job. `epilog.d/43-lastuserjob-ipc` removes them
instead when the user's last job on the node ends, as logind would. Accounts in
`localusers.backup` keep theirs, as they keep their processes. POSIX shared
memory and semaphores are files in `/dev/shm`, covered above.

## Enroot and Pyxis

The enroot cleanup empties the user's runtime and data directories when their
last job on the node ends, and keeps the directories, which enroot run by
Pyxis's job epilog needs at every job end ([job environment](job-environment.md)). With a per-job `/tmp` (above), the default data path
is per job already, so a job's unpacked containers go with it. If you want containers that disappear with the job, Pyxis has a
container scope setting for job-lifetime containers; see the Pyxis documentation
for your version.

## Processes Slurm cannot kill

A process that waits on a FUSE mount (`sshfs`, a container's `squashfuse`) whose daemon
answers no more survives `SIGKILL`. Slurm waits `UnkillableStepTimeout`, runs
`UnkillableStepProgram` and drains the node ("Kill task failed"), whatever the program did.

The role's program (`shared/bin/unkillable-step.sh`) aborts the FUSE connections that hold
such processes, which ends them. It aborts one only where all of this is so:

- it belongs to the user of a process of the job that did not end;
- a request waits on it, and still does two seconds later on the same connection;
- nobody else has it: no process outside the job has it mounted, or, where the host has, the
  user has no process outside the job on the node.

Where every process of the job then ends, the job's epilog (`epilog.d/15-all-unkillable-step`)
returns the node to service, if Slurm drained it for this job and for nothing else since. In
any other case the node stays drained, as before: a process that waits on a dead NFS server
or a device is no matter of FUSE. `journalctl -t slurm-unkillable` says what was done and why.

## Checking what the epilog did

Each epilog logs through `logger -t slurm-epilog` and `-t slurm`. Typical lines:

```
slurm-epilog: Job-scoped process cleanup for alice job 4711: killed 3, spared 12, unclassified 0
slurm: Another job of alice has processes on this node (found by cgroup); not running the last-user-job scripts.
```

## Testing

The unprivileged unit tests are in `tests/slurm-epilog/run-tests.sh` and run in CI.
They use a fake `/proc` and cover both cgroup layouts.
