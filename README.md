# DeepOps

**English** | [한국어](README.ko.md)

Ansible playbooks that turn GPU servers into a Slurm or Kubernetes cluster and keep them that way.

DeepOps runs from one machine over SSH. You describe your servers in a configuration directory, run a playbook, and check the result with a validator. Running the same playbook again changes only what differs. This repository is a maintained fork of [NVIDIA DeepOps](https://github.com/NVIDIA/deepops).

## What it deploys

| Area | Includes | Guide |
|---|---|---|
| Slurm cluster | Scheduler, accounting, job policy, node health checks, container jobs (Enroot, Pyxis) | [Slurm](docs/slurm-cluster/README.md) |
| Kubernetes cluster | Kubespray, NVIDIA GPU Operator, ingress, storage, monitoring | [Kubernetes](docs/k8s-cluster/README.md) |
| GPU software | Driver, container toolkit, DCGM, CUDA versions as modules | [Modules](docs/slurm-cluster/software-modules.md) |
| Accounts | A roster of people, LDAP, SSH keys, administrators' rights | [Accounts](docs/deepops/accounts.md) |
| Storage | NFS, scratch space, disk quotas, IBM Storage Scale clients | [NFS](docs/slurm-cluster/slurm-nfs.md) |
| Monitoring | Prometheus, Grafana, alerts and reports in Slack | [Monitoring](docs/slurm-cluster/slurm-monitor.md) |
| Node images | Stateless nodes booted from images with Warewulf 4 | [Warewulf](docs/slurm-cluster/warewulf.md) |

Components have switches, and most are removed again when switched off. The [component table](docs/deepops/choosing-roles-and-playbooks.md) lists them all.

## What is here

| Path | Contents |
|---|---|
| `playbooks/` | What a deploy runs: a cluster's whole deploy, and each component's own |
| `roles/` | The roles the playbooks apply, one per component |
| `config.example/` | The configuration a cluster starts from |
| `scripts/` | Setup, deploy, validation, and the docs and site tools |
| `docs/` | How each part works and is set |
| `skills/` | Procedures for an AI agent, each with its failures |
| `conformance/` | What each external package's documents ask, and where the code meets it |
| `tests/` | The tests `scripts/check.sh` runs |

## Repositories

One copy of DeepOps serves any number of clusters. Each cluster adds two repositories of its own, named after it.

| Repository | Contents | Visibility |
|---|---|---|
| `deepops` (this one) | The code: roles, playbooks, tools, the docs site toolkit | Public |
| `<cluster>-config` | Inventory, settings, people, encrypted secrets; checked out as `config/` | Private |
| `<cluster>-docs` | The user guide people read, published as a website | Public |

Nothing about a real cluster belongs in this repository. See [Several clusters from one DeepOps](docs/deepops/multi-cluster.md).

## Requirements

- **One machine to deploy from**, running Ubuntu 24.04, Ubuntu 26.04, Rocky Linux 9 or Rocky Linux 10. It can be a cluster node.
- **Servers with one of those systems installed**, reachable over SSH by an account that can use `sudo`. Ubuntu 24.04 covers the most roles; [Platforms](docs/deepops/platforms.md) lists what each system still lacks.
- **One scheduler per cluster.** Slurm and Kubernetes on the same servers is not supported.

## Quick start

> Playbooks install drivers and can reboot servers. Run them only on servers you are free to interrupt.

1. Get the code and prepare the machine. This also creates `config/` from the example.

   ```bash
   git clone https://github.com/12kimih/deepops.git
   cd deepops
   git submodule update --init --recursive
   ./scripts/setup.sh
   ```

2. Describe your cluster: the servers in `config/inventory`, the settings in `config/group_vars/`.

3. Check the setup before changing anything.

   ```bash
   uv run python scripts/validation/deepops_doctor.py --json --remote
   ```

4. Deploy Slurm. For Kubernetes, follow [its guide](docs/k8s-cluster/README.md), which uses an environment of its own.

   ```bash
   uv run ansible-playbook -K -l slurm-cluster playbooks/slurm-cluster.yml
   ```

5. Check the result on a cluster node. `"ok": true` means it works; a playbook that ends without errors does not prove it.

   ```bash
   python3 scripts/validation/validate_slurm.py --json
   ```

## Documentation

| Guide | For |
|---|---|
| [Documentation index](docs/README.md) | Finding your way around |
| [Configuration](docs/deepops/configuration.md) | Configuring a cluster |
| [Managing the configuration](docs/deepops/managing-cluster-config.md) | Keeping a cluster's configuration private |
| [Updating](docs/deepops/update-deepops.md) | Updating a running cluster |
| [Validation](docs/deepops/validation.md) | Checking that a cluster works |
| [Versions](docs/deepops/versions.md) | Every pinned version |
| [AGENTS.md](AGENTS.md) and [skills](skills/README.md) | Operating it with an AI agent |

## Contributing

Report bugs in [this repository's issues](https://github.com/12kimih/deepops/issues). Before you open a pull request, run `scripts/check.sh` and read [Contributing changes](AGENTS.md#contributing-changes). A change that belongs in the original project goes to [NVIDIA DeepOps](https://github.com/NVIDIA/deepops), as [CONTRIBUTING.md](CONTRIBUTING.md) describes.

## License

[BSD 3-Clause](LICENSE). The original work is copyright NVIDIA Corporation.
