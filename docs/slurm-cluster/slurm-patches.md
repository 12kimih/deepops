# Slurm built with a patch

`roles/slurm` builds Slurm's packages from SchedMD's release with the changes `slurm_patches`
names, each a file of `roles/slurm/files/patches` whose head says what it does. Both are on by
default; `slurm_patches: []` builds the release unchanged, as a site that holds another
`slurm_version` needs. A patch adds what Slurm has no setting for; what a setting can do stays a
setting.

| Patch | What it adds |
|---|---|
| `nodedefaults` | `DefCpuPerGPU` and `DefMemPerCPU` for each node, the fullest GPU node first, and jobs with and without GPUs that neither wait for nor preempt each other |
| `preemptgrace` | A waiting job preempts no further job while the first is in its grace time |

## nodedefaults

Slurm has one `DefCpuPerGPU` and one `DefMemPerCPU` for a whole partition. Nodes of one GPU
type that differ in cores, memory or number of GPUs then need a partition each, or some leave
cores idle. But Slurm tries the partitions of a job one after another, and a job that may
preempt others does so in the first that lets it, though the next has a free GPU
([One partition a GPU type](slurm-conf.md#one-partition-a-gpu-type)).

With the patch a node says its own numbers, so all of them stand in one partition:

```text
NodeName=gpu01 CPUs=192 Gres=gpu:a:8 DefCpuPerGPU=20 DefMemPerCPU=2528 ...
NodeName=gpu02 CPUs=288 Gres=gpu:a:8 DefCpuPerGPU=32 DefMemPerCPU=1664 ...
PartitionName=a   Nodes=gpu[01-02] ...
PartitionName=cpu Nodes=gpu[01-02] PriorityTier=0 ...
```

- **A GPU job gets the numbers of the node it starts on**: 20 CPUs a GPU on `gpu01`, 32 on
  `gpu02`. A job requeued from one to the other gets the other's. A job that says its own CPUs
  or memory keeps them, and a node without the keys goes by its partition's.
- **A job without GPUs leaves a node's free GPUs their CPUs**: with three of `gpu01`'s GPUs
  free, 60 CPUs stay free for them, whatever partition the job is in. So one partition for CPU jobs
  over every node does, and no `<partition>.cpu` is made. They are counted, not named cores: a
  node that sets `RestrictedCoresPerGPU` keeps to that instead.
- **Among nodes of one `Weight` a GPU job takes the one with the fewest free GPUs that holds
  it**, at the moment it starts. Each node's `Weight` stays what `slurm.conf` says.
- **Jobs with GPUs and jobs without neither wait for nor preempt each other** on a node with
  `DefCpuPerGPU`. Slurm plans by whole nodes: a job without GPUs that would still run when a
  waiting GPU job is planned to start there waited, though the two share no CPU. And a job
  preempted ones of the other kind too, whose end gave it nothing. A job that asks for the whole
  node, for memory of its own or for more CPUs than its GPUs bring counts as both kinds.
- **A waiting job whose CPUs were set by hand gets its node's again**:
  `scontrol update JobId=<job> CPUsPerTask=1 MinCPUsNode=1 NumCPUs=1`, then
  `scontrol update JobId=<job> CpusPerTres=`. Stock Slurm keeps the job's one CPU a task after that.

It changes no message between the daemons, no file slurmctld keeps and nothing in the accounting.

It also mends an error of 26.11.1 that shows where a job is offered to several partitions: the
GPUs found for it in one stayed counted in the next (`gres_list_req_accum`).

### Settings

```yaml
# config/group_vars/slurm-cluster.yml
slurm_partitions:
  - {PartitionName: a, Nodes: "gpu[01-02]", Default: true}
  - {PartitionName: cpu, Nodes: "gpu[01-02]", PriorityTier: 0}
slurm_job_submit_policy:
  gpu_partitions: {a: [a]}
  cpu_partitions: cpu
  gpu_nodes_shared: true
  force_cpu_partition: true   # a CPU job goes to cpu, whatever partition it names
```

Each node's two numbers are `auto` (`slurm_node_policy_defaults`): what a partition of that
node alone would have ([Sizes](slurm-conf.md#sizes)). A site's own number, for a node
(`slurm_node_conf`), for all (`slurm_node_policy`) or for the node's partition, takes its place:
`DefCpuPerGPU` in cores, `DefMemPerCPU` in MiB. `PriorityTier: 0` has the GPU jobs looked at
first ([Who waits for whom](slurm-conf.md#who-waits-for-whom)).

The patch counts CPUs, so `SelectTypeParameters` may not hold `CR_ONE_TASK_PER_CORE` on nodes of
two threads a core; the deploy refuses the two together.

## preemptgrace

A job that preempts another waits until that one has gone, and Slurm preempts no more for it
meanwhile: for `KillWait` plus `MessageTimeout` from the moment it chose. The grace time
(`GraceTime`) of the preempted job is not in that sum, and its end is only looked for every
30 seconds. Where the grace time is about as long as `KillWait` (as a QoS without a `grace_time`
of its own has it, [accounting.md](accounting.md)), the waiting job is tried again before its room is
free, finds none and preempts another job, whose place it then does not take.

With the patch the time starts once the jobs it preempted are out of their grace time. It has no
setting and no key in `slurm.conf`; slurmctld alone uses it. Without preemption it does nothing.

On a full cluster with a grace time of 40 seconds and `KillWait` 10 (26.11.1), four jobs of
one GPU preempted six without it.

## Turning them on under running jobs

Every daemon and command of a Slurm without the patch stops at a key it does not know. The
role therefore writes a patch's keys only once the packages of every host carry it; until then `slurm.conf`
is what an unpatched Slurm needs, with the CPU jobs' partitions beside each GPU partition.
The packages' version names the patch (`+nodedefaults3`: its name and revision), and `slurm.yml` installs them like any
other build of the same release: slurmctld and each slurmd restart, running jobs go on.

On a cluster that runs a Slurm without them, in two deploys:

1. The packages, `slurm.conf` as it was:

   ```yaml
   slurm_node_policy: {DefCpuPerGPU: null, DefMemPerCPU: null}   # beside the site's own keys
   ```

2. The partitions: take the two `null` lines out and change to one partition a GPU type, the old
   ones kept closed until their jobs have ended
   ([the steps](slurm-conf.md#one-partition-a-gpu-type)).

Rehearse it before the first deploy, with the packages the role built and those that run
(`slurm_repo_dir` keeps both; one build in each directory; `.deb` or `.rpm` files), on any host
with Docker:

```bash
uv run scripts/deepops/slurm_rehearsal.py <new packages> --from <the ones that run>
```

It runs the role's `slurm.conf` and submit policy on ten containers: jobs of every kind go over
both steps and the way back, and more are placed on nodes filled at random. On 26.11.1
(2026-12-30) every running job kept its node and start time, started new steps afterwards and
ended well, and of 23 jobs with room somewhere none preempted another and each took the fullest
node. Jobs with and without GPUs are placed beside each other too: on 2026-12-31, with GPU jobs
waiting for every node, nine of nine CPU jobs that would outlast the wait started at once, and
of the jobs preempted for three GPUs all three held a GPU. The RPMs, built on Rocky Linux 9, did the
same on 2027-01-01.

## Without them

A new cluster sets `slurm_patches: []`. On one that runs with them, `preemptgrace` just leaves `slurm_patches`. For `nodedefaults` the keys go first. Deploy with both numbers `null` as above and every partition of unlike nodes
divided again, then take the patch out of `slurm_patches` and deploy. The role refuses the
second while the running `slurm.conf` still has a key of the patch.

## A new Slurm release

Each patch must fit the pinned release exactly (`patch --fuzz=0`). One that does not stops the
build, before any package is published or a host touched. Then, before the pin moves:

1. Unpack the new release, apply the patch and work over what does not fit; write the result
   back to its file with its head, and raise its number in `slurm_patch_revisions` where the file changed.
2. Read the release's changes to the functions it touches (its head names them), and leave the patch out
   once Slurm does the same itself.
3. `scripts/deepops/slurm_parameters.py` reads the keys of the release and of each patch from the source.
4. Build, rehearse (`slurm_rehearsal.py`), then deploy ([slurm-upgrade.md](slurm-upgrade.md)).
