# "Hello, World" with MPI on a Slurm cluster

Builds a small MPI program and runs it as a batch job. It needs a deployed cluster
([Slurm guide](../../../../docs/slurm-cluster/README.md)) and a directory every node
shares, `/shared` here.

1. Have an MPI on every node: the site's module, or `slurm_cluster_install_openmpi: true`
   in `config/group_vars/slurm-cluster.yml` and a deploy
   (`playbooks/slurm-cluster/openmpi.yml` alone does it).

2. Copy the source and the job script to the shared directory:

   ```bash
   scp workloads/examples/slurm/mpi-hello/{mpi-hello.c,hello-job.sh} login:/shared/
   ```

3. On the login node, build the program:

   ```bash
   cd /shared
   mpicc -o mpi-hello mpi-hello.c
   ```

4. Submit the job and read its output:

   ```bash
   sbatch hello-job.sh
   cat hello-job.out
   ```

   ```
   Hello from process 0 of 2 on host node01
   Hello from process 1 of 2 on host node01
   ```

`hello-job.sh` starts the program with `srun`, which Slurm's PMIx plugin connects to
Open MPI. More: [Slurm's MPI guide](https://slurm.schedmd.com/mpi_guide.html).
