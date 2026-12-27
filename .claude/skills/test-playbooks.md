---
name: test-playbooks
description: Test Ansible playbooks across Ubuntu versions on target machines
---

## Prerequisites
- `scripts/setup.sh` has run; run Ansible as `uv run ansible-playbook ...` (Kubernetes playbooks: `source .venv-kubespray/bin/activate` first)
- Target machines provisioned and accessible via SSH
- Inventory configured: either `config/inventory` (static) or `config/maas-inventory.yml` (MAAS dynamic)

## Steps
1. Verify connectivity: `uv run ansible -m ping all`
2. Run playbook: `uv run ansible-playbook playbooks/<playbook>.yml`
3. Verify results (check playbook output, run smoke tests on targets)
4. To test another OS version: reprovision targets with the new OS, re-run playbook, verify again

## Test Matrix
| Playbook | Inventory groups needed |
|----------|------------------------|
| k8s-cluster.yml | kube_control_plane, kube_node, etcd |
| slurm-cluster.yml | slurm-master, slurm-node |
| ngc-ready-server.yml | (any host group) |

Each on Ubuntu 24.04 and on every other release its components are offered on (docs/deepops/platforms.md).

## MAAS Users
If using MAAS dynamic inventory (`scripts/maas_inventory.py`), the deploy script automates provisioning:
```bash
./scripts/maas_deploy.sh --status                      # check VM state
./scripts/maas_deploy.sh --os noble --profile k8s      # deploy + tag for K8s
./scripts/maas_deploy.sh --os resolute --profile slurm # deploy + tag for Slurm
./scripts/maas_deploy.sh --profile k8s --tags-only     # re-tag without redeploying
./scripts/maas_deploy.sh --release                     # release VMs
```
Profiles assign MAAS tags that the dynamic inventory maps to Ansible groups:
- **k8s**: first machine = `kube_control_plane` + `etcd`, remaining = `kube_node`
- **slurm**: first machine = `slurm-master`, remaining = `slurm-node`

## Group Naming
- K8s groups use underscores: `kube_control_plane`, `kube_node`, `k8s_cluster`
- Slurm groups use hyphens: `slurm-master`, `slurm-node`, `slurm-cluster`
