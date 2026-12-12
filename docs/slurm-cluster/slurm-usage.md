# Using Slurm

The basics for a user of a cluster [deployed with DeepOps](README.md). Commands run on a
login node; Slurm starts the work on the compute nodes.

- [Using Slurm](#using-slurm)
  - [The cluster's state](#the-clusters-state)
  - [Batch jobs](#batch-jobs)
  - [One command, several nodes](#one-command-several-nodes)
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
