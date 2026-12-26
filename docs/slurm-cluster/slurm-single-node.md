# Slurm on a single node

One GPU server as controller, login and compute node at once. It follows the
[Slurm deployment guide](README.md); this page holds only what differs.

- [Slurm on a single node](#slurm-on-a-single-node)
  - [Configuration](#configuration)
  - [Deploy](#deploy)
  - [GPUs outside a job](#gpus-outside-a-job)
  - [Using it](#using-it)

## Configuration

After `scripts/setup.sh`, put the host in both groups in `config/inventory`:

```ini
[all]
gpu01    ansible_host=10.0.0.10

[slurm-master]
gpu01

[slurm-node]
gpu01
```

The deploy sets the host's name to the one in the inventory. More compute nodes go in
`[slurm-node]` beside it: the first one can still be the login node as well.

In `config/group_vars/slurm-cluster.yml`:

```yaml
slurm_enable_nfs_server: false
slurm_enable_nfs_client_nodes: false

slurm_login_on_compute: true

slurm_allow_ssh_user:
  - "user1"
  - "user2"
```

A compute node admits by SSH only people with a job on it. `slurm_login_on_compute` makes
it a login node too, and `slurm_allow_ssh_user` names who may log in without a job. Every
run writes `/etc/localusers` from that list, and the cluster bot's account where there is
a bot: add a person there, never in the file, and
apply it with `--tags localusers`.

## Deploy

`--forks=1` keeps the controller's and the compute node's steps on the one host apart.
On the host itself:

```bash
ansible-playbook -K --forks=1 --connection=local -l slurm-cluster playbooks/slurm-cluster.yml
```

From another machine, without `--connection=local`.

The roles never reboot a host: a change that needs it (a new NVIDIA driver, a kernel
argument) leaves `/var/run/reboot-required`. Reboot by hand when that file appears, then
run the playbook again.

## GPUs outside a job

With `slurm_login_on_compute` an SSH session sees no GPU, so nobody computes on one
without a job (`roles/slurm/tasks/login-compute-setup.yml`). An administrator who needs
them, for a firmware update for example, opens a shell outside the session's limits:

```bash
nvidia-smi -L          # No devices found.
sudo systemd-run --scope --uid=root --gid=root -- bash
nvidia-smi -L          # every GPU
```

## Using it

Jobs, containers and monitoring work as on any DeepOps cluster:

- [Using Slurm](slurm-usage.md): jobs, GPUs and containers
- [Building images with rootless Podman](../container/podman.md)
- [Monitoring](slurm-monitor.md)
- [Removing Slurm](slurm-uninstall.md): run the controller's and the node's steps on the
  same host
