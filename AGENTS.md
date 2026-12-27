# DeepOps agent operating guide

This file is the entry point for AI agents (and new humans) operating this
repository. DeepOps deploys and manages GPU clusters (Slurm or Kubernetes on
NVIDIA GPU servers) with Ansible. Everything here is driven by playbooks
against an inventory you control; there is no server component.

Load only what the task needs: this file for orientation and the golden
paths, `docs/` for depth, `skills/` for step-by-step procedures with failure
handling.

## Repository map

| Path | Purpose |
|------|---------|
| `playbooks/` | Entry points. `slurm-cluster.yml`, `k8s-cluster.yml` and `server-cluster.yml` (standalone servers) are the top-level deploys; subdirectories hold component playbooks. |
| `roles/` | Ansible roles (NVIDIA drivers, container toolkit, DGX software, monitoring, Slurm, storage). |
| `config.example/` | Template configuration. Copy to `config/` and edit; never edit `config.example/` for a deployment. |
| `config/` | Your site configuration and inventory (git-ignored; created by you). |
| `scripts/validation/` | Machine-readable preflight and post-deploy validation. Start here to know if anything worked. |
| `scripts/` | Setup and helper scripts (`setup.sh` installs Ansible and dependencies). |
| `submodules/kubespray` | Kubernetes deployment engine. Must be initialized before Kubernetes work. |
| `docs/` | Topic documentation: `deepops/`, `slurm-cluster/`, `k8s-cluster/`, `container/`, `airgap/`. |
| `skills/` | Reusable agent procedures with preconditions, commands, expected output, and failure branches. |
| `conformance/` | Per external component: the official documents read for its pinned version, the requirements and assumptions taken from them, and the code that meets each (`docs/deepops/conformance.md`). |
| `rust/` | deepops' own programs as they move from Python to Rust, and the judge that proves each equal (`rust/PORTING.md`). A host runs one only where its configuration names it (`rust/SWITCH.md`); by default none. |

## First-time setup (once per provisioning machine)

```bash
git submodule update --init --recursive
./scripts/setup.sh                      # uv, the locked .venv, Galaxy collections, .venv-kubespray, config/ with its vault password
$EDITOR config/inventory                # setup.sh started config/ from config.example
ansible-playbook -k playbooks/bootstrap/bootstrap-ssh.yml   # only for hosts that still take a password
ansible-playbook -K playbooks/utilities/ara-server.yml    # once: the run history's server, the shared deploy locks
uv run python scripts/validation/deepops_doctor.py --json   # verify before deploying
```

Commands below are written as plain `ansible-playbook`; run them as
`uv run ansible-playbook ...`, which keeps `.venv` equal to `uv.lock`. The
Kubernetes playbooks run from `.venv-kubespray` instead (the playbook stops
early otherwise). Versions live in `pyproject.toml`/`uv.lock` and
`roles/requirements.yml`; see `docs/deepops/ansible.md`.

The doctor must report `"ok": true` (or you must understand every failure)
before you run any cluster playbook. With `--remote` it also proves SSH
reachability to every inventory host.

## Golden path: Slurm GPU cluster

```bash
# inventory groups: slurm-master, slurm-node (see config.example/inventory)
ansible-playbook -l slurm-cluster playbooks/slurm-cluster.yml
python3 scripts/validation/validate_slurm.py --json    # run on a cluster node (--reservation <name> in a maintenance window)
python3 scripts/validation/validate_user_paths.py --json   # as an ordinary user, login node
```

The validator must report `"ok": true` with `gpu_job_ok: true`, and the user-path
suite `"ok": true`: playbooks run as root and cannot prove a user's path, so run it
as an ordinary user after every deploy that changed a component users use (its job
tiers, `--tiers job-cpu,job-gpu --qos <QoS>`, are opt-in; docs/deepops/validation.md). See
`skills/deploy-slurm-cluster/` for the full procedure and failure branches.

## Golden path: Kubernetes GPU cluster

```bash
# inventory groups: kube_control_plane, etcd, kube_node (see config.example/inventory)
ansible-playbook -l k8s_cluster playbooks/k8s-cluster.yml
python3 scripts/validation/validate_k8s.py --json --cuda-smoke
```

The validator must report `"ok": true` with `cuda_smoke_ok: true`. See
`skills/deploy-k8s-gpu-cluster/` for the full procedure and failure branches.

## Golden path: standalone GPU servers

Hosts kept alike that run neither Slurm nor Kubernetes; people log in to each directly.

```bash
# inventory groups: server-cluster, server-metric (see config.example/inventory)
ansible-playbook -l <first-host> playbooks/server-cluster.yml --check --diff
ansible-playbook -l server-cluster playbooks/server-cluster.yml
```

They run the component playbooks of the other kinds, switched by `server_enable_*`
(`roles/deploy_defaults/defaults/main.yml`). Deploy one host first. See
`docs/deepops/multi-cluster.md`, Kinds of clusters.

## Choose a model workflow

Start with `skills/model-workflows/` to distinguish cached inputs, single-node
inference and training. Use the documented cache, serving and fine-tuning
readiness paths below. Fine-tuning has no training recipe or training-result
validator here yet; obtain a reviewed recipe and success criteria rather than
reporting readiness as training success. Multi-node workflows are not supported
by these skills.

## Golden path: shared model cache

Use `playbooks/model-cache.yml` only on an approved, existing NFS mount and one
explicit `model-cache-warmer` host. Share the hub cache read-only (users read it
through `SHARED_HF_HUB_CACHE`, never as their `HF_HUB_CACHE`), never credentials or
`HF_HOME`. A designated writer downloads immutable model revisions; consumers
use local snapshot paths and read-only mounts.

Run `scripts/validation/validate_model_cache.py --json` as the actual consumer,
with an explicit cache, repository, commit and required-file list. Require exit
`0` and `"ok": true`; this proves file readability, not inference or complete
model coverage. See `skills/manage-model-cache/` and
`docs/model-workflows/shared-cache.md` for commands and failure branches.

## Golden path: single-node model serving

Use `skills/serve-model/` and follow `docs/model-workflows/vllm-quickstart.md`
inside an approved, isolated GPU allocation. Use the pinned local snapshot, one GPU, and a loopback-only endpoint.
After startup, run `scripts/validation/validate_vllm.py --json` with the expected
served model name and the cache validator's explicit inputs. This submits one
small completion request; it does not start a server or download models. Require
exit `0` and `ok: true`, but do not treat this as revision attestation, GPU-use
proof, or a performance result. Never run it against someone else's service
without permission. No live testing is implied by offline fixtures.

## Golden path: fine-tuning readiness (not training)

Use `skills/finetune-model/` for the readiness-only scope. Run
`scripts/validation/validate_finetune.py --json` as the consumer on the selected
Slurm compute host, with explicit node, partition, digest-pinned image and cache
inputs. It checks scheduler availability, idle GPU capacity, local container
support and the supported model file layout. Exit `0` and `status: ready` mean
preparation only; `training_validated` is always false. No job runs by default.
The optional `--gpu-smoke` requires separate authorization and proves only a
single-GPU container probe. See `docs/model-workflows/finetune-readiness.md` for
limits, failure reasons and the distinction from training success.

## Rules for operating this repository

1. **Validate, don't assume.** Run the doctor before deploying and the
   matching validator after. A playbook finishing with `failed=0` is not the
   success signal; the validator's `"ok": true` is. Read what a run did from its
   ARA record (`uv run ara playbook list`, `docs/deepops/ansible.md`), not from
   pasted terminal output.
2. **Never run a cluster playbook against an unreviewed inventory.** These
   playbooks install drivers, change container runtimes, and can reboot
   machines. Confirm the inventory lists exactly the intended hosts
   (`ansible-inventory --list`, or the doctor's host count) first.
3. **Driver installs can reboot nodes.** Schedule accordingly; never point a
   first-time deploy at hosts with active users or workloads.
4. **Preview when unsure.** `ansible-playbook --check --diff -l <host>` shows
   most pending changes without applying them (some tasks don't support
   check mode). Use `--limit` to scope any run.
5. **Playbooks are idempotent; reruns are the normal recovery path.** After a
   transient failure (package mirror timeout, network blip), rerun the same
   playbook. A converged rerun reports `changed=0`.
6. **Configuration lives in `config/`, not in role defaults.** Override
   variables in `config/group_vars/`; do not edit roles for site-specific
   values. `config/` holds only what differs from the defaults
   (`config.example` shows each default commented); before a deploy,
   `scripts/deepops/settings.py diff` lists what changes on each host since
   its last deploy (each host records it).
7. **Install each external package as its own documentation for the pinned version
   says.** Its record in `conformance/` lists the documents read for that version,
   the requirements taken from them with the code that meets each, and the role's
   assumptions about the software. Before moving a pin, run
   `scripts/deepops/conformance.py bump <component> <version>` and read what it lists
   (a patch release: its release notes); a comment in a role about upstream behavior
   is a claim, true only with a source in the record. `scripts/check.sh` fails on a
   pin the record was not written for, a dead code anchor, or a package switch in a
   role's defaults that no requirement names.

## Optional: KAI Scheduler / Run:ai (off by default)

`runai_mode: kai` (or the experimental `platform`) plus
`playbooks/k8s-cluster/runai.yml` adds GPU-aware queues and fractional GPUs on top
of the GPU Operator. The two modes exclude each other. Verify with
`python3 scripts/validation/validate_runai.py --json` and require `"ok": true`.
Memory-limited fractions (`runai_kai_gpu_fractioning`) need a GPU Operator and a driver
at the minimums in `roles/runai` (`runai_gpu_operator_min_version`, `runai_gpu_fractioning_min_driver_major`) or newer, which the role will not install for you. See
`skills/deploy-runai-kai/` and `docs/k8s-cluster/runai.md`.

## Gotchas that look like failures but are not

- **`nvidia-smi` over SSH reports "No devices were found" on Slurm nodes.**
  DeepOps hides GPUs from ordinary SSH sessions on cluster nodes; GPUs are
  visible inside Slurm jobs. Test with
  a GPU batch job running `nvidia-smi`, or `validate_slurm.py`, never with bare SSH
  `nvidia-smi`.
- **A `-l` run knows the hosts it leaves out from an earlier run's facts**
  (names, addresses, hardware; `plugins/cache/inventory_facts.py`): after a host
  was replaced or reinstalled, include it in the run or add `--flush-cache`.
- **Open vs proprietary NVIDIA kernel modules matter per GPU generation.**
  Turing and newer support the open kernel modules; older GPUs (e.g. Pascal)
  need `nvidia_driver_kernel_modules: proprietary` on `nvidia_driver_branch: "580"`,
  the last branch for them (the default R620 ships open modules only, and the
  role refuses it on such a host). A wrong choice
  produces `nvidia-smi: No devices were found` after a clean-looking install.
  See `skills/diagnose-driver-install/`.
- **Kubernetes playbooks fail on syntax/imports if `submodules/kubespray` is
  not initialized**: the error mentions missing `kubespray_defaults` roles,
  not submodules. Run `git submodule update --init --recursive`.

## Contributing changes

Move a shared checkout (the clone deploys run from, and its config) only with
`scripts/deepops/sync.py`: it fast-forwards both and refuses while a deploy runs
(`--wait`: between two of its playbooks, and the deploy plans the rest again).
Then deploy with `uv run scripts/deepops/deploy.py` (a first host with `-l`): it runs every
playbook some host is behind on, each by itself, so nothing is left to be remembered.

Commit messages follow one standard, checked on commit and push
(`scripts/deepops/commit_message.py`): a `<type>(<scope>): <summary>` subject of at
most 72 characters, a blank line, a body wrapped at 72, plain ASCII.

One command from edits to main: `uv run scripts/deepops/land.py -m MESSAGE PATH...` commits
with the hooks, checks (in a batch job where there are any), rebases and pushes through
`scripts/push.sh`; `docs/deepops/testing.md`, Linting. By hand:

Run before pushing: `scripts/check.sh` (every check CI runs; the pre-commit hook
runs `scripts/check.sh --fast`). `scripts/push.sh` rebases onto origin/main, runs the
full check and pushes; worktrees push one at a time in the order they came (each checked once, on what it is pushed onto; the pushes waiting behind the first are checked and pushed with it, one check for all), and a push whose base moved meanwhile is checked again first. Public CI runs lint,
setup, and molecule checks on every PR. Deployment-affecting changes need
GPU-backed validation evidence in the PR body.

This repository is public and site-agnostic. Never commit a site's facts (hostnames,
addresses, ports, hardware and partition names, accounts, member IDs) or secrets, in
code, tests, docs or commit messages; use generic placeholders. The sensitive-guard
hooks enforce this on commit, commit message and push, with the site's private rule
list in `config/sensitive-patterns` (template: `config.example/sensitive-patterns`).
`scripts/setup.sh` installs the hooks; see `docs/deepops/testing.md`.
