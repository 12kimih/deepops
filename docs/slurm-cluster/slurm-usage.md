# Using Slurm

The basics for a user of a cluster [deployed with DeepOps](README.md). Commands run on a
login node; Slurm starts the work on the compute nodes.

- [Using Slurm](#using-slurm)
  - [The cluster's state](#the-clusters-state)
  - [Batch jobs](#batch-jobs)
  - [One command, several nodes](#one-command-several-nodes)
  - [One job, parts of different kinds](#one-job-parts-of-different-kinds)
  - ["Requested node configuration is not available"](#requested-node-configuration-is-not-available)
  - [Interactive jobs](#interactive-jobs)
  - [Containers](#containers)
  - [MPI](#mpi)
  - [More](#more)

## The cluster's state

```bash
$ sinfo
PARTITION AVAIL  TIMELIMIT  NODES  STATE NODELIST
batch*       up 3-00:00:00      1  alloc node1
batch*       up 3-00:00:00      8   idle node[2-9]
```

`idle` nodes are free, `mix` ones partly in use, `alloc` ones full, `drain` ones out of
service. `squeue` lists the jobs, `squeue --me` your own.

## Batch jobs

Write the work and what it needs into a script, and submit it:

```bash
#!/bin/bash
#SBATCH --job-name=train
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --time=4:00:00
#SBATCH --output=%x-%j.out

python train.py
```

```bash
sbatch job.sh        # Submitted batch job 1234
scontrol show job 1234
scancel 1234
seff 1234            # after it ended: how much of the request it used
```

A job sees only the GPUs it asked for: `CUDA_VISIBLE_DEVICES` is renumbered from 0.

## One command, several nodes

`srun` runs a command in the job, once per task:

```bash
$ srun --nodes=2 --ntasks-per-node=1 --label hostname
0: node1
1: node2
```

Inside a batch script it uses the job's allocation; on a login node it makes one of its
own and waits for it.

## One job, parts of different kinds

`sbatch` takes the parts of a heterogeneous job with a `:` between them, and
`srun --het-group=<n>` runs a command in one of them. Name the tasks and their CPUs (`-n`,
`-c`) in each such `srun`: without them a step takes the CPUs a task from the batch script's
environment, which are the first part's, and may start many more ranks than its own part has
tasks (measured: 24 for one).

```bash
#!/bin/bash
#SBATCH --gres=gpu:4
#SBATCH hetjob
#SBATCH --gres=gpu:4 --ntasks=2

srun --het-group=0 -n1 -c$SLURM_JOB_CPUS_PER_NODE_HET_GROUP_0 python serve.py &
srun --het-group=1 -n2 -c$((SLURM_JOB_CPUS_PER_NODE_HET_GROUP_1 / 2)) python train.py
wait
```

The variable holds the part's CPUs on its node; of a part on two nodes it reads `96(x2)`,
which `${SLURM_JOB_CPUS_PER_NODE_HET_GROUP_1%%[!0-9]*}` cuts to the number.

## "Requested time limit is invalid"

```
sbatch: error: Batch job submission failed: Requested time limit is invalid (missing or exceeds some limit)
```

`--time` is longer than any partition the job names allows (`TIMELIMIT` in `sinfo`), so the
job could never start. Ask for less time; work that needs more saves its state and goes on
in a next job. A job over any other limit of its partitions is refused as it is submitted
too, with Slurm's reason, and never waits in the queue for it.

## "Requested node configuration is not available"

Where `sinfo --version` says 26.05, on a node whose GPUs all hang on one CPU socket (`nvidia-smi topo -m`,
"NUMA Affinity"), a job of most of its GPUs is refused so when it asks for them by the task
(`--gpus-per-task=1 -n 8`, `--ntasks-per-gpu=1`) or in all (`--gpus=8 -n 8`): Slurm looks for
all their CPUs on that socket. Ask for them by the node; the tasks may then still take one
each:

```bash
#SBATCH --gres=gpu:8 --ntasks=8

srun --gpus-per-task=1 python train.py
```

## Interactive jobs

Where the site allows them:

```bash
srun --gres=gpu:1 --pty bash
```

The GPU stays yours until the shell exits. Start it inside `tmux` on the login node, so a
lost connection does not end it. While you have a job on a node you may also `ssh` to the
node; the session joins the job and ends with it.

## Containers

Run GPU containers through Pyxis (`--container-image`). The container is part of the job:
it gets exactly the job's GPUs, CPUs and memory, it ends with the job, and its usage is
accounted.

```bash
srun --gres=gpu:1 --container-image=nvcr.io#nvidia/pytorch:<tag> \
  --container-mounts="$PWD:/work" --container-workdir=/work python train.py
```

To build an image from a Dockerfile, or for anything else that needs a Docker-like command,
use rootless Podman inside the job
([Building container images with rootless Podman](../container/podman.md)): it runs as you,
as part of the job, so the job's limits and cleanup apply to it.

A `docker run` inside a job starts the container as a child of the Docker daemon, not of
the job, so Slurm's limits, cleanup and accounting do not apply to it. Use Docker only for
what neither Pyxis nor Podman can do, and then give the container the job's GPUs and
nothing more. Docker attaches no GPU unless asked (its default runtime is not `nvidia`):

```bash
docker run --rm --gpus "\"device=$SLURM_JOB_GPUS\"" IMAGE nvidia-smi
```

`SLURM_JOB_GPUS` holds the node's own GPU indices; `CUDA_VISIBLE_DEVICES` names the wrong
devices for Docker. Stop the container before the job ends; Slurm does not.

## MPI

Slurm starts the processes itself, through PMIx:

```bash
srun --ntasks=16 ./my-mpi-program
```

Use `srun` or `mpirun`, never one inside the other: `srun mpirun` starts `mpirun` once per
task. An MPI built without PMIx names its own protocol (`srun --mpi=pmi2`);
`srun --mpi=list` shows what the cluster has. Example:
["Hello, World" with MPI](../../workloads/examples/slurm/mpi-hello/README.md).

## More

- [Slurm's quick start](https://slurm.schedmd.com/quickstart.html) and
  [command summary](https://slurm.schedmd.com/pdfs/summary.pdf)
