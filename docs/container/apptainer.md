# Apptainer

[Apptainer](https://apptainer.org/) is the HPC container runtime formerly called
Singularity: the `singularity` command, SIF images and `SINGULARITY_` variables still
work. DeepOps installs it on every host of the Slurm cluster with
`slurm_enable_apptainer: true` (`roles/apptainer`), from each platform's documented
package source: EPEL on Rocky Linux, the project's PPA on Ubuntu.

It is installed **without setuid**: containers run in unprivileged user namespaces, as
the user who starts them. The role never installs the setuid package (`apptainer-suid`)
and leaves an earlier setuid installation, Apptainer's or SingularityCE's, for the site
to remove. Enroot and Pyxis (`srun --container-image`) remain the runtime
DeepOps validates for multi-node jobs; Apptainer is for users whose workflows and images
already use it.

## Running an image

Pull an image once into a SIF file, then run from the file. Pin the image by its digest;
Apptainer takes a reference with a digest or a tag, not both:

```bash
apptainer pull alpine.sif docker://alpine@sha256:<digest>
apptainer exec alpine.sif cat /etc/os-release
```

In a job, with the job's GPUs (`--nv` brings the host's NVIDIA driver into the
container):

```bash
srun --gres=gpu:1 apptainer exec --nv cuda.sif nvidia-smi -L
```

## Limits on shared file systems

From the [admin guide](https://github.com/apptainer/apptainer-admindocs/blob/1.6/installation.rst)
("Filesystem support / limitations"):

- Running SIF files from NFS, GPFS or Lustre works without restriction.
- `--fakeroot`, and a writable `--overlay` directory, do not work on NFS, GPFS or Lustre:
  keep them, and `APPTAINER_TMPDIR`, on local disk such as the job's `/tmp`.
- Pulling the same remote image from many tasks at once can race in a shared cache
  (`~/.apptainer/cache`): pull once to a SIF file, then run that file in the parallel step.
  In a job the cache is the job's own `/tmp/apptainer-cache` (`APPTAINER_CACHEDIR`, from
  `user_environment_defaults`), so its layers never land on the shared home.

Private registries: see [Docker login](docker-login.md#singularity).
