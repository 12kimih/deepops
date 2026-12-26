---
name: deploy-slurm-cluster
description: Deploy a Slurm GPU cluster with DeepOps and prove it works. Use when asked to deploy, install, or rebuild Slurm on one or more GPU servers with this repository.
---

# Deploy a Slurm GPU cluster

## Preconditions

- Hosts on a platform the Slurm packages are built for (the keys of
  `slurm_build_images`, roles/slurm/defaults/main.yml), all on the build host's, that you may fully manage
  (driver installs may reboot them; no active users or workloads).
- SSH access from the provisioning machine to every host as a sudo-capable
  user.
- Run everything from the repository root.

## Procedure

1. Prepare the environment and verify it:

   ```bash
   git submodule update --init --recursive
   ./scripts/setup.sh   # also starts config/ (inventory, group_vars, host_vars) from config.example
   ```

2. Edit `config/inventory`: put the controller under `[slurm-master]` and
   compute nodes under `[slurm-node]` (a single machine can be both). Set
   the connection user in `[all:vars]` if not root.

3. Preflight: must pass before deploying:

   ```bash
   uv run python scripts/validation/deepops_doctor.py --remote --json
   ```

   Fix anything in `failures` (each check's `detail` says how) and rerun. New
   hosts that only accept a password get the controller's key once, on purpose:
   `uv run ansible-playbook -k playbooks/bootstrap/bootstrap-ssh.yml -l <new hosts>`
   (no deploy does this for you).

4. Deploy:

   ```bash
   uv run ansible-playbook -l slurm-cluster playbooks/slurm-cluster.yml
   ```

   This installs NVIDIA drivers, builds and configures Slurm, and sets up
   munge, NFS, and node health checks. Expect roughly 30 to 60 minutes on a
   first run.

5. Validate on a cluster node: the success signal is this, not the play
   recap:

   ```bash
   python3 scripts/validation/validate_slurm.py --json
   ```

   Require `"ok": true` with `gpu_job_ok: true` and
   `nodes_unavailable: 0`.

## Failure branches

- **Playbook fails on a transient error** (mirror timeout, apt lock,
  network blip): rerun the same playbook; it is idempotent. A converged
  rerun ends with `changed=0`.
- **`nvidia-smi` works in the validator's job but "fails" over SSH**:
  that is the login GPU-hide behavior, not an error (see AGENTS.md
  gotchas).
- **`gpu_job_ok: false` with driver errors**: follow
  `skills/diagnose-driver-install/`.
- **Node shows `down`, `idle+drain` or the like in `node_states`**: check
  `scontrol show node <name>` for the reason; after fixing, resume with
  `scontrol update nodename=<name> state=resume`.
- **Wrong or stale host facts after reprovisioning a node**: rerun with
  `--flush-cache`.
