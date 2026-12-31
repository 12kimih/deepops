# The job environment: per-user directories around Slurm jobs

Containers in jobs (Enroot and Pyxis, rootless Podman) keep per-user state on each
node. This page lists every such directory, the one setting that places it, and what
creates and removes it. The prolog, task prolog and epilog parts live in
`roles/slurm/templates/etc/slurm/` (`prolog.d`, `task-prolog.d`, `epilog.d`), run in
name order by `shared/bin/run-parts.sh` (prolog, epilog) and `task-prolog.sh`.

| Directory | Set by (one place) | Created | Removed |
|---|---|---|---|
| Job runtime dir, the job's `XDG_RUNTIME_DIR` (`/run/slurm-users/job-<job ID>`) | `slurm_user_runtime_root` | prolog `40-all-runtime-dir` (root, 0700, owned by the user) | epilog `50-all-runtime-dir`, with the job |
| enroot runtime (`/run/enroot/user-<uid>`) | `enroot_runtime_path`, written to `/etc/enroot/enroot.conf.d/90-deepops.conf` | `roles/enroot`, per roster person, at every boot (tmpfiles.d); prolog `50-all-enroot-dirs` when missing | its contents: epilog `50-lastuserjob-all-enroot-dirs`, last job; the directory stays |
| enroot data, unpacked containers (`/tmp/enroot-data/user-<uid>`) | `enroot_data_path` (same file) | the host's: `roles/enroot`, per roster person; prolog `50-all-enroot-dirs` when missing. In a job: enroot, in the job's `/tmp` | in a job: with the job's `/tmp`; the host's contents: epilog `50-lastuserjob-all-enroot-dirs`, last job; the directory stays |
| enroot cache, image layers (`/var/lib/enroot-cache/user-<uid>`; on a node whose root filesystem is memory, `/tmp/enroot-cache/user-<uid>` in the job's own `/tmp`, gone with the job) | `enroot_cache_path` (same file) | `roles/enroot`, per roster person; prolog `50-all-enroot-dirs` when missing | `container-storage-gc` daily (made again empty): unused for `container_storage_gc_unused_days`, user left, or disk full |
| pyxis runtime (`/run/pyxis/<uid>`) | `slurm_pyxis_runtime_path` (plugstack.conf) | pyxis | its squashfs files by pyxis; the directory is empty after each step |
| podman storage (`/var/lib/podman-storage/<uid>`) | `podman_storage_root`, written to `/etc/containers/storage.conf` | `roles/podman`, per roster person; prolog `51-all-podman-dir` when missing | `container-storage-gc` daily, as for the enroot cache |
| podman state: run root, pause process, container database, locks (`$XDG_RUNTIME_DIR/containers`, `libpod`) | the job runtime dir and the `containers.conf` in it (`CONTAINERS_CONF_OVERRIDE`), task prolog `51-podman-state` | podman | epilog `50-all-runtime-dir`: the job's containers in the podman storage first, then the directory |
| podman volumes (`/tmp/podman-<job ID>/volumes`) | the same file | podman, in the job's `/tmp` | with the job |

The prolog, epilog and cleanup read the enroot and podman paths from the tools' own
files at run time through one reader (`cluster_tools.container_conf`, which
`roles/slurm` also ships into `shared/lib`), so a path changed in one setting is
followed everywhere. As in enroot, the first file that sets a key wins: `enroot.conf`,
then `enroot.conf.d/*.conf` in name order.

Podman's images are the person's, shared by all their jobs on the node; its state is each
job's own. Rootless podman joins the mount namespace of the pause process it finds in its
runtime directory, so with one directory a person a second job's podman saw the first
job's `/tmp`: a build copied the other job's files. Where a job's processes are killed, the
containers they ran stay in the image store; the epilog removes those of that job alone
(`shared/bin/podman-job-clear.sh`: the ones in the job's own database, and a killed
build's by the layers the job had mounted), as the user, in a service that ends after a
minute at most. What a crashed node left goes with the store (`container-storage-gc`).

The parents of the enroot and podman directories are root's, mode 0755, and each
person's directory in them is theirs, mode 0700, made by the system (the roles, the
prolog as root), never by the user: enroot uses whatever directory is in a user's place
and takes cached layers by file name, so under a parent anyone could write to
one user could make another's directory first and plant layers in it. Under
a parent others may write to (a site's own layout) the prolog leaves the directory to
the user. The roles refuse a path whose parent other programs use (`/tmp/enroot-$(id -u)`,
which would close `/tmp` itself) before they change anything (`roles/user_dir_parents`).

An enroot directory, once made, stays, and every job's prolog makes the job user's on
the host when it is missing, the data path too although a job has its own `/tmp`:
enroot makes all three paths (`mkdir -p`, as the user) before any command, and Pyxis's
job epilog runs `enroot list` as the job user on the host, outside the job, at every job
end (`container_scope=job`). A path missing under a parent only root may write to fails
that epilog, and Slurm drains the node ("Epilog error"). The last job's epilog
therefore empties the runtime and data directories instead of removing them (the rule
is stated once, in `roles/enroot_defaults`). For the same reason Slurm loads Pyxis only
where enroot runs: a deploy installs enroot first, `roles/slurm` leaves the plugstack
entry out where it does not run, `roles/enroot` refuses its removal while the entry is
there, and a new enroot version replaces the old one in one package transaction.

## Task prolog

`TaskProlog=/etc/slurm/task-prolog.sh` runs as the job user before every task of every
step. In a Pyxis step it runs inside the container: slurmstepd calls Pyxis's task_init,
which enters the container, before it runs the task prolog (`exec_task`,
`src/slurmd/slurmstepd/task.c`). So the prolog and its parts name a static busybox as
their interpreter (`slurm_task_shell`, a link to the distribution's static busybox),
whose applets need nothing from the image, and `roles/pyxis` binds the prolog, its
`task-prolog.d` and that interpreter into every container (an enroot mount file,
`pyxis_task_prolog_mounts_file`); the deploy stops when the TaskProlog slurmd runs
lacks a mount or a static interpreter. Inside a container `65-thread-counts` sets
nothing: its command is the host's Python. Each executable part in `task-prolog.d` prints `export NAME=value` lines, which
Slurm applies to the task's environment
([prolog and epilog guide](https://slurm.schedmd.com/prolog_epilog.html)). Only
`export` and `unset` lines pass, and `print` ones, which Slurm writes to the task's
output; a part gets 10 seconds, and a failing part is
skipped: a task prolog that fails cancels the task. Pyxis builds its container
environment from the job's submitted environment, not from these exports.

`40-batch-step-id` unsets `SLURM_STEP_ID` and `SLURM_STEPID` in the batch step, where
the oldest Slurm these scripts serve (`_slurm_jobs_oldest`, roles/slurm) sets them to -5;
the release the role pins sets neither. Open MPI 4's Slurm support reads a step id beside
`SLURM_NODELIST` as a step srun launched, so a program started without `srun` or
`mpirun` in a batch script (an MPI singleton) tried to reach a PMIx server that is not
there and aborted. The steps srun starts keep their id.

## Inside a node

The tasks of a step reach each other's GPUs over NVLink (NCCL's P2P and, on NVSwitch
systems, NVLink SHARP) only when each task may open them: CUDA IPC needs both GPUs.
`--gpus-per-node` gives every task the node's GPUs. `--gpus-per-task` binds each task to
its own, and Slurm's cgroup then holds that GPU alone; in a Pyxis container, whose
devices are those of the task that made it, every other task found no GPU at all (one
node, eight tasks: seven failed, the job hung). The job environment therefore sets
`SLURM_GRES_FLAGS=allow-task-sharing` (`user_environment_defaults`), srun's
`--gres-flags=allow-task-sharing`: each task keeps its own GPU in `CUDA_VISIBLE_DEVICES`
and may open the step's other GPUs on the node, and the same allreduce ran over NVLink
SHARP as with `--gpus-per-node`. A step of its own (`srun --exact --gpus=1`) still sees
its GPU alone, and a `--gres-flags` the user gives replaces it.

## Memory that programs take and give back

Every job starts with `GLIBC_TUNABLES=glibc.malloc.hugetlb=1` (`user_environment_defaults`):
glibc's malloc asks the kernel for huge pages and grows and shrinks its heap by one, where
it otherwise gives a few MiB back after each use and takes them again, a page fault for
every 4 KiB. One process hardly notices; a data loader with a worker on each core does,
because the page faults of all of them slow one another. A PyTorch `DataLoader` over JPEG
files went from 9800 to 13400 images a second on two sockets of 40 cores and from 4600 to
11300 on two of 64. glibc 2.35 and newer read it, in a container too, and it is the
default there on AArch64; an older glibc and musl ignore it.

The kernel's switch for every program (`/sys/kernel/mm/transparent_hugepage/enabled`) stays
at `madvise`: `always` brought no gain, and took this one away, as glibc asks for huge
pages only at `madvise`. `export GLIBC_TUNABLES=glibc.malloc.hugetlb=0` in the batch script turns it
off, for a program whose memory grows by it. PyTorch's own tuning guide names jemalloc and
TCMalloc (`LD_PRELOAD`), which replace glibc's malloc and with it this setting.

## Between nodes

A job uses the InfiniBand adapters without a setting of its own: the verbs devices are
open to it, locked memory is unlimited, and NCCL and UCX choose the active ports
themselves. What decides whether they can is the software they run in:

| The program runs | What it needs | Who brings it |
|---|---|---|
| On the host (conda, uv, modules) | libibverbs and the adapter's provider | `roles/rdma_core` |
| On the distribution's UCX (its Open MPI) | `ucx-ib`: UCX uses TCP without it | `roles/rdma_core` |
| In a container | The devices, and the libraries in the image | enroot's hook gives the devices (`50-mellanox.env`); the image must hold `libibverbs1` and `ibverbs-providers`, as NVIDIA NGC's framework images do |

Without InfiniBand, on nodes that run Docker, an Open MPI job of several nodes can hang in
its first collective, or end with "Open MPI failed to TCP connect to a peer MPI process":
Open MPI uses every network that is up, Docker's bridge (`docker0`) among them. Name the
cluster's own network:

```bash
OMPI_MCA_btl_tcp_if_include=10.0.0.0/16 srun --mpi=pmix ./program   # the cluster's network
```

With mpirun it is the option `--mca btl_tcp_if_include`.

Never set `btl_tcp_if_exclude` for everybody instead, in the environment or in Open MPI's
parameter file: beside it a person's own `btl_tcp_if_include` ends the program ("Two
mutually-exclusive MCA variables were specified").

An image without the libraries runs all the same, over TCP, and NCCL says so only at
`NCCL_DEBUG=INFO`: an allreduce over two nodes of eight GPUs ran at 2.5 GB/s with a
plain CUDA image and at 94 GB/s with the two packages in it. `70-image-rdma` prints one
line in the output of such a step (several nodes, GPUs, an adapter in the container, no
libraries). `MELLANOX_VISIBLE_DEVICES=none` at submission keeps the adapters out of the
container, and the line away.

GPUDirect RDMA (adapter to GPU memory) needs no setting either. Under MLNX_OFED or
DOCA-OFED it goes through `nvidia_peermem`; on the distribution's RDMA stack, with the
open kernel modules, through dma-buf, which NCCL and UCX detect themselves (NCCL's GPU
troubleshooting guide). At `NCCL_DEBUG=INFO` NCCL prints `DMA-BUF is available on GPU
device N`, and each connection between nodes `via NET/IB/<n>/GDRDMA` (NGC images name
their HPC-X plugin over the same adapters, `NET/SPCX`); a port that is down is left out
without `NCCL_IB_HCA`. `NCCL WARN Call to ibv_query_port_speed failed ... errno 93` comes
from an image whose libibverbs is newer than the host kernel's verbs interface: NCCL then
reads the port's speed the older way and uses the port at its full rate.

Under `srun`, Open MPI starts with `MpiDefault` (PMIx). MPICH built for PMI-2 needs
`srun --mpi=pmi2` (or its own `mpirun`): with PMIx every task is rank 0 of 1.

## Threads and builds sized to the CPUs

A library or build tool left to itself starts one thread or compiler per CPU of the node
(OpenMP, BLAS, Rayon, Go, Python's `os.cpu_count()`, ninja under PyTorch's extension
builds, cargo, make): far more than a login's CPU quota or a job's share, and throttled for
it. `user_environment_cpu_knobs` (`roles/user_environment_defaults`) is the one table of
the variables that size them: each one's kind, what reads it, its own default and the doc
that says so, and the knobs left out on purpose. Each is set from `cluster_tools.cpus`,
the one count the repository's own tools use too:

| Kind | In a login (`/etc/profile.d`, `roles/cluster_tools`) | In a task (`task-prolog.d/65-thread-counts`) |
|---|---|---|
| `threads` | the CPUs the login may use: its cpuset, capped by every cgroup CPU quota above it (a login node's per-person slice) | each worker's share: `--cpus-per-task` when given, else the job's CPUs on the node over its tasks there or its GPUs there, whichever is more (torchrun starts one worker per GPU) |
| `build` | the same | the job's CPUs on the node |

An entry's `value` is what the variable gets, `{n}` the number (`MAKEFLAGS=-j{n}`;
`NVCC_THREADS=1`, so flash-attn's `MAX_JOBS` compilers do not each start four threads).
One function (`plugins/filter/user_environment.py`, `cpu_knob_lines`) writes the profile
file and the task prolog part from the table, and the user docs list it
(`scripts/docs/site_facts.py`, `threads`).

`CLUSTER_CPUS` and `CLUSTER_BUILD_JOBS` carry the numbers set, so a task replaces a value
its login set and keeps one the user chose: a person's own value wins in both. `[]` sets
none.

## Core dumps

A crash in a job goes to `systemd-coredump` on its node (`roles/coredump`): the journal
gets the process, the user and the signal, and the core itself is stored when the
process's limit allows one. That limit is the submitting shell's `ulimit -c`, 0 unless
raised (where `PropagateResourceLimits` leaves `CORE` out, slurmd's own). In the batch
script:

```bash
ulimit -c unlimited
srun ./program
coredumpctl list              # your own crashes on this node, the newest last
coredumpctl debug             # the newest one in gdb
```

The core stays on the node that ran the process, readable by its owner alone, for as long
as the distribution keeps it (two weeks on most), so look at it from a job there, or copy
it away with `coredumpctl dump -o FILE`. A program that uses GPUs can hold hundreds of
GiB: raise the limit for the run that looks for the crash, not for every job. The user
path suite's `job_core_dump` step proves this as an ordinary user.

## Per tool

- **Enroot** (`roles/enroot`, `enroot_version`, standard build): configured in
  `enroot.conf.d/90-deepops.conf` as the
  [pyxis setup guide](https://github.com/NVIDIA/pyxis/wiki/Setup) recommends, except
  `ENROOT_MOUNT_HOME y` (the NFS homes are expected inside containers).
- **Pyxis** (packaged and configured by `roles/slurm`, `slurm_pyxis_version`): `container_scope=job` names a job's
  containers after the job and removes them in pyxis' own job epilog, which runs
  `enroot list` and `enroot remove` as the job user on the host (`pyxis_slurmd.c`).
  With the data path in a per-job `/tmp` that epilog sees only the host's directory,
  never the job's containers: those go with the job's `/tmp`. `use_enroot_load=1` takes only registry images
  and squashfs files: a `podman://` image is imported to a squashfs file first
  (`enroot import`, see [rootless Podman](../container/podman.md)). The PMIx settings
  for slurmd (`roles/slurm/tasks/compute.yml`) are the guide's.
- **NVIDIA Container Toolkit** (`roles/nvidia_container_toolkit`, `nvidia_container_toolkit_version`): enroot's
  `98-nvidia.sh` hook uses `nvidia-container-cli`; podman uses the CDI specification
  the package's `nvidia-cdi-refresh` units keep, which the role keeps enabled and
  `nvidia-mig.yml` refreshes after a MIG change.
- **Podman** (`roles/podman`): see [rootless Podman](../container/podman.md).
