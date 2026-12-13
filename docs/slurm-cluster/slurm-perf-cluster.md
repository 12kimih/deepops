# Slurm Perf Cluster

High-Performance Multi-Node Cluster Deployment Guide

- [Slurm Perf Cluster](#slurm-perf-cluster)
  - [Introduction](#introduction)
  - [Supported Distributions](#supported-distributions)
  - [Requirements](#requirements)
  - [Installation Steps](#installation-steps)
  - [Performance Validation](#performance-validation)
  - [Using Slurm](#using-slurm)
  - [Troubleshooting](#troubleshooting)
    - [Setup.sh fails due to unsupported ansible version](#setupsh-fails-due-to-unsupported-ansible-version)
    - [Connection to hosts via ansible refused/blocked](#connection-to-hosts-via-ansible-refusedblocked)
    - [Performance validation test hangs / timeouts](#performance-validation-test-hangs--timeouts)
    - [Performance validation test results are suboptimal](#performance-validation-test-results-are-suboptimal)

## Introduction

This guide utilizes a collection of playbooks to configure a cluster, deploy a workload manager, and verify performance.

It leverages open source tools such as Pyxis and Enroot to optimize Slurm for multi-node Deep Learning jobs beyond the cluster configuration described in the [DeepOps Slurm Deployment Guide](README.md). Additional details can be found [here](https://docs.nvidia.com/ngc/multi-node-bert-user-guide).

## Supported Distributions

These packages have been installed and tested with the following Linux distributions and hardware platforms:

- [NVIDIA DGX OS 6 or 7](https://docs.nvidia.com/dgx/dgx-os-server-release-notes/index.html#dgx-os-server-sw-versions)
- DGX A100
- Non-blocking InfiniBand switches with the DGX A100s [configured in InfiniBand mode](https://docs.nvidia.com/dgx/dgx1-user-guide/configuring-managing-dgx1.html#switching-from-ethernet-to-infiniband).
- Persistent network storage with [RAID cache](https://docs.nvidia.com/dgx/bp-dgx/storage.html#storage-nfs-cache-deep-learning) configured on DGX A100s

## Requirements

- 1 or more DGX servers (Worker nodes)
- 1 Server or laptop (Ansible provisioning machine)
- 1 Server or VM (Login node & Slurm controller)
- 1 or more NFS Servers (Could be the login node or one of the workers)
- Optional, 1 Server or VM (PXE provisioning machine)
- Internet access
- An ssh user that can be used to execute Slurm jobs, has sudo access, and can login to all hosts

## Installation Steps

1. Install a supported operating system on all nodes.

   Install a supported operating system on all servers via a 3rd-party solution such as [MAAS](https://maas.io/) or [Foreman](https://www.theforeman.org/), via an existing site-standard automated installer, or through server BMC/console.
   For new Ubuntu 24.04 or DGX OS 7 deployments, prefer Ubuntu autoinstall/cloud-init or MAAS.

   > NOTE: During OS installation, it is ideal if the identical user/password is configured. Otherwise, follow step 4 below to create an identical user across all nodes in the cluster.

2. Set up your provisioning machine.

   Install Ansible and required software on the provisioning machine.

   DeepOps uses a single provisioning machine to deploy all other software to the cluster. This process may take several minutes as ansible-galaxy roles are downloaded and python packages are installed. For more information on Ansible and why we use it, consult the [Ansible Guide](../deepops/ansible.md).

   ```bash
   # Install software prerequisites and copy default configuration
   # Starts ./config from config.example (inventory, group_vars, host_vars), if none exists
   ./scripts/setup.sh
   ```

3. Edit the Ansible inventory

   Edit the Ansible inventory file and verify connectivity to all nodes.

   Ansible uses an inventory which outlines the servers in the cluster and a set of group variables which playbooks use to customize deployment. Running `./scripts/setup.sh` in the previous step should have created the `config` directory.

   ```bash
   # Modify the Ansible inventory file
   # Especially the `all` and `slurm` sections
   vi config/inventory
   ```

   > NOTE: Be warned that `/etc/hostname` and `/etc/hosts` on each host will be modified to the name(s) specified in the inventory file, so it is best to use the actual names of the hosts.

   When modifying the inventory, if the hosts are not accessible from the provisioning node by their hostname, supply an `ansible_host`. For example:

   ```bash
   # in config/inventory...

   [all]
   login-node ansible_host=192.168.2.100
   worker-node-01 ansible_host=192.168.2.1
   worker-node-02 ansible_host=192.168.2.2

   ...

   [slurm-master]
   login-node

   [slurm-node]
   worker-node-01
   worker-node-02

   ```

4. Add or modify user(s) across cluster

   The ansible scripts assume a consistent user which has access to all nodes in the cluster.

   > Note: If a user with the same username, uid, and password exists on each node, skip this step. It is critical for the user to exist with the same uid across all nodes.

   ```bash
   # Add the user (login name and a fixed UID) to the people roster;
   # config.example/people.yml shows the format
   vi config/people.yml
   uv run scripts/deepops/people.py check
   ```

   Create the account with the same UID on every node, then give it a password with
   `passwd` (or install an SSH key).

   ```bash
   # NOTE: If SSH requires a password, add: `-k`
   # NOTE: If SSH user is different than current user, add: `-u <user>`
   ansible-playbook -K playbooks/generic/people.yml
   ```

5. Verify the configuration

   ```bash
   ansible all -m raw -a "hostname"
   ```

6. Edit the NFS configuration

   Update the NFS configuration.

   DeepOps configures NFS for sharing data and models across the cluster of nodes. NFS, or some sort of shared storage is important for multi-node deployments so that training data is accessible from all nodes.

   ```bash
   # The `nfs_exports` and `nfs_mounts` sections of `config/group_vars/slurm-cluster.yml`
   # Modify configuration as necessary to fit the environment, or just use the defaults
   vi config/group_vars/slurm-cluster.yml
   ```

7. Configure NFS across your cluster

   Run the nfs playbooks.

   > Note: This step can be skipped if NFS is already configured

   ```bash
   # NOTE: If SSH user is different than current user, add: `-u <user>`

   # create the NFS server (if not using an existing NFS server)
   ansible-playbook playbooks/generic/nfs-server.yml

   # mount the NFS shares to the clients
   ansible-playbook playbooks/generic/nfs-client.yml
   ```

8. Deploy optimized Slurm software using Ansible

   Run the cluster playbook.

   The `slurm-cluster.yml` playbook bootstraps the cluster, configures NFS, builds slurm & dependencies, and installs it, with enroot and pyxis (on by default: `slurm_install_enroot`, `slurm_install_pyxis`).

   ```bash
   # NOTE: If SSH user is different than current user, add: `-u <user>`
   ansible-playbook playbooks/slurm-cluster.yml
   ```

## Performance Validation

The `slurm-validation.yml` playbook connects to the login node and executes
the NCCL tests against all nodes and GPUs. Refer to
["Slurm Validation"](./README.md#slurm-validation) for details on running
the playbook. This checks both the correctness and the performance of the
cluster. For a full explanation of what these tests do and what the
[results mean](https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md)
see the official
[NCCL Tests documentation](https://github.com/NVIDIA/nccl-tests).

```bash
# Verify Slurm connectivity across all nodes
ansible-playbook playbooks/slurm-cluster/slurm-validation.yml
```

If the test is successful you should expect to see output similar to that below (run on a cluster of 4x DGX A100 nodes):

```console
#
#                                                     out-of-place                       in-place
#       size         count    type   redop     time   algbw   busbw  error     time   algbw   busbw  error
#        (B)    (elements)                     (us)  (GB/s)  (GB/s)            (us)  (GB/s)  (GB/s)
     1048576        262144   float     sum    135.3    7.75   15.02  7e-07    132.7    7.90   15.31  7e-07
     2097152        524288   float     sum    161.5   12.98   25.15  7e-07    161.3   13.00   25.18  7e-07
     4194304       1048576   float     sum    228.7   18.34   35.53  7e-07    226.9   18.48   35.81  7e-07
     8388608       2097152   float     sum    320.3   26.19   50.75  1e-06    313.7   26.74   51.80  1e-06
    16777216       4194304   float     sum    381.0   44.04   85.32  1e-06    381.6   43.97   85.19  1e-06
    33554432       8388608   float     sum    586.2   57.24  110.90  1e-06    581.3   57.72  111.84  1e-06
    67108864      16777216   float     sum   1079.5   62.16  120.44  1e-06   1080.6   62.11  120.33  1e-06
   134217728      33554432   float     sum   2281.2   58.84  114.00  1e-06   2137.8   62.78  121.64  1e-06
   268435456      67108864   float     sum   3083.1   87.07  168.69  1e-06   3129.9   85.76  166.17  1e-06
   536870912     134217728   float     sum   5657.1   94.90  183.87  1e-06   6000.6   89.47  173.35  1e-06
  1073741824     268435456   float     sum    11643   92.23  178.69  1e-06    11069   97.00  187.94  1e-06
  2147483648     536870912   float     sum    21874   98.18  190.22  1e-06    21929   97.93  189.74  1e-06
  4294967296    1073741824   float     sum    43557   98.61  191.05  1e-06    43440   98.87  191.56  1e-06
# Out of bounds values : 0 OK
# Avg bus bandwidth    : 113.289
#
```

> Note: These results validate connectivity and do not necessarily indicate optimal performance. The avg bus bandwidth does not matter much - pay attention to the `out-of-place busbw`. DGX A100 has 8x ConnectX-6 Mellanox InfiniBand cards to maintain consistency with internal NVSwitch/NVLink bandwidth. Maximal transfer rates can be close to 200 GB/s. The example above has an out-of-place busbw of 191.05 GB/s, which is in line with what we would expect for DGX A100 nodes networked with InfiniBand. For more background, see the following [blog post](https://devblogs.nvidia.com/scaling-deep-learning-training-nccl/).

## Using Slurm

The Slurm cluster is now configured to run high-performance multi-node Deep Learning training jobs.

For cluster usage review the official [Slurm documentation](https://slurm.schedmd.com/overview.html).

For examples of how to run BERT multi-node training jobs using this configuration, consult the [Multi-Node BERT User Guide](https://docs.nvidia.com/ngc/multi-node-bert-user-guide/).

## Troubleshooting

### Setup.sh fails due to unsupported ansible version

DeepOps pins Ansible and its other Python tools in `pyproject.toml` and `uv.lock` (installed by `setup.sh` with [uv](https://docs.astral.sh/uv/), which also provides the Python interpreter). If `setup.sh` fails to install them, install the locked set directly:

```bash
# on the provisioning node, from the DeepOps checkout
uv sync --locked
```

### Connection to hosts via ansible refused/blocked

DGX OS runs fail2ban, which bans an address after repeated failed logins. The deploy leaves an installed fail2ban alone unless `slurm_enable_fail2ban` puts it under DeepOps, which never bans `cluster_networks` (`fail2ban_ignoreip`). If the provisioning host was banned, unban it on that node:

```bash
sudo fail2ban-client set sshd unbanip <provisioning-host-address>
```

### Performance validation test hangs / timeouts

The last step of the deployment runs a validation test across all nodes and GPUs in the cluster. If this test appears to hang for longer than a few minutes or timeouts completely, it is helpful to diagnose issues that might be occurring directly from the slurm login node...

```bash
# on the slurm login node

# show running processes
sinfo

# show potential issues
sinfo -R
```

If errors are noticed when running `sinfo -R`, it's also helpful to search the logs for errors on the offending worker node(s)...

```bash
# on the offending worker node(s)
sudo journalctl -e | grep slurm
```

To re-run the test manually, from the slurm login node. Replace `registry.example.com/hpc/nccl-tests:latest` with your site's current NCCL tests image or a `.sqsh` image built by `playbooks/slurm-cluster/slurm-validation.yml`.

```bash
# on the slurm login node

# look up the running job
squeue

# cancel it
scancel <job_id>

# reset the node states
sudo scontrol update nodename=<node_names> state=idle

# run the test again, as a batch job (a site may refuse srun outside one)
sbatch --wait -o nccl-%j.out -N <num_nodes> --exclusive --ntasks-per-node=<num_gpus_per_node> --gpus-per-node=<num_gpus_per_node> \
  --wrap 'srun --mpi=pmix --container-image=registry.example.com/hpc/nccl-tests:latest all_reduce_perf -b 1M -e 4G -f 2 -g 1'
cat nccl-*.out
```

### Performance validation test results are suboptimal

If the validation test runs, but results are suboptimal, there are many factors that could affect this. Besides hardware and cabling issues, ensure the following...

```bash
# With MLNX_OFED or DOCA-OFED, nvidia_peermem (the driver's GPUDirect RDMA module) should
# be loaded: playbooks/nvidia-software/nvidia-peer-memory.yml loads it now and at every
# boot. On the distribution's own RDMA stack it cannot load; GPUDirect RDMA uses dma-buf
# (the open kernel modules), which NCCL detects itself.
$ lsmod | grep nvidia_peermem
```

Try running the test from the slurm login node, but with debug output enabled...

```bash
# from the slurm login node
$ NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,NET,GRAPH sbatch --wait -o nccl-%j.out -N <num_nodes> --exclusive --ntasks-per-node=<num_gpus_per_node> --gpus-per-node=<num_gpus_per_node> \
    --wrap 'srun --mpi=pmix --container-image=registry.example.com/hpc/nccl-tests:latest all_reduce_perf -b 1M -e 4G -f 2 -g 1'
$ cat nccl-*.out
```

Read the output for these lines (the validation playbook checks the transport between
nodes itself):

| Line | What it says |
|---|---|
| `NET/IB : Using [0]mlx5_0:1/IB ...` | the RDMA ports NCCL found; a port that is down is left out by itself, so `NCCL_IB_HCA` is not needed |
| `DMA-BUF is available on GPU device 0` | dma-buf GPUDirect RDMA is possible (open kernel modules) |
| `... via NET/IB/0/GDRDMA` | a connection between nodes with GPUDirect RDMA; NGC images use the HPC-X network plugin over the same adapters, `NET/SPCX/0/GDRDMA` |
| `... via NET/Socket/0` | sockets: the image lacks libibverbs and its providers, or the container the devices |
| `... via P2P/CUMEM`, `Connected NVLS tree` | inside a node over NVLink, NVLink SHARP on NVSwitch systems |

If `GDRDMA` is in the output and performance is still low, it is likely a hardware or
fabric issue (NCCL's [networking troubleshooting](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting/networking_troubleshooting.html)).
