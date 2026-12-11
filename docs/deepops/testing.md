# Testing

DeepOps Testing, CI/CD, and Validation

- [Testing](#testing)
  - [Linting](#linting)
  - [DeepOps end-to-end testing](#deepops-end-to-end-testing)
    - [Testing Method](#testing-method)
    - [Tests](#tests)
  - [DeepOps Ansible role testing](#deepops-ansible-role-testing)
    - [Running the scenarios](#running-the-scenarios)
    - [Defining Molecule tests for a role](#defining-molecule-tests-for-a-role)
  - [DeepOps Deployment Validation](#deepops-deployment-validation)

## Linting

`scripts/push.sh` pushes a checkout's commits to origin's main the safe way: it takes
its place in a queue in the clone's shared git directory, and when it is first it holds
the lock through its rebase onto origin/main, the full check and the push, so worktrees
push one at a time in the order they came, each checked once on what it is pushed onto
(the pushes waiting behind the first ride with it: one check and one push for all; a
failed one of those is then checked alone, `DEEPOPS_PUSH_TRAIN=0` for none)
and with the machine to itself. If origin/main moved under the check all the same (a
push made without the script), it rebases and checks again, so what is pushed is always
what was checked. If only the site config's origin moved, the full check stands and
just the steps that judge the config run on its new commit (`check.sh --config`). A waiting push says behind whom, and a
push that died holds no place. Checking at the same time and pushing in turn was the
earlier way: every push made the checks of the others stale, so the later of two
always checked twice and ten starved each other. `scripts/check.sh` takes its share of
the CPUs among the runs alive again before each step, so a run that began beside
others speeds up when they end.

What keeps the queue short:
- A step that runs past its limit is ended and fails, its log saying what each of its
  processes waited on in the kernel: five times its last time, at least 5 and at most 20
  minutes (`check_times.py`; `CHECK_STEP_LIMIT` sets another, 0 none).
- Only a commit whose tree passed the full check joins the queue: push.sh rebases it
  onto origin/main first (a conflict ends the push there), runs the check when no
  pass is recorded for the rebased tree, and a failure there never queues. A
  full pass on a committed tree is recorded (in the clone's git directory, by the tree
  and the site config's tree), and the queue's check is skipped when that very pair
  passed, that is when nothing landed meanwhile.
- A push's check stops at its first failure (`CHECK_FAIL_FAST`), the other steps
  stopped: a failed push costs the queue that much.
- `DEEPOPS_PUSH_URGENT=1` puts a push at the head of the queue, behind the one checking
  now; it carries no train and is checked alone, at the head, with no check before.
- The commit hook's check (`--fast`) runs the unit test files the branch's change can
  reach (`scripts/deepops/test_scope.py`: a test that is changed, in a changed suite, or
  names a changed file, module or role), every one when the change touches what all
  tests stand on (`tests/lib`, `scripts/check.sh`, `uv.lock`, `ansible.cfg`, ...) or
  `CHECK_ALL_TESTS=1`. The full check at push runs them all.
- CI runs the check as parallel jobs, `CHECK_SHARD=K/N` each (every step in exactly one).

The check reads the site config (`DEEPOPS_CONFIG_DIR`; by default the checkout's
`config/`, else the clone's; `none` checks without one, and with no config at all the
push is refused) at its origin's main. Its pages carry blocks generated from deepops: a
change that makes them stale regenerates them in the push's throwaway config tree,
commits them there and pushes that commit to the config's origin right after deepops,
so the two land together. The config's own commit hook
([`scripts/deepops/config-pre-commit.sh`](../../scripts/deepops/config-pre-commit.sh))
judges its pages by deepops' origin/main, the deepops `scripts/deepops/sync.py` brings
in (or by `DEEPOPS_REV` when push.sh names it), never by the shared clone's HEAD, which
stays behind main until it is synced.

`scripts/check.sh` runs every repository check: the style normalizer, generated docs,
yamllint, `ansible-lint` with the project [`.ansible-lint`](../../.ansible-lint)
configuration, playbook syntax checks and the unit suites. The few tools it runs from
outside `.venv` (Lua 5.4, Go) are listed in it once: `scripts/setup.sh` and CI install the
missing ones (`scripts/check.sh --missing-tools`). CI runs it in
[checks.yml](../../.github/workflows/checks.yml), and the pre-commit hook runs
`scripts/check.sh --fast` on each commit. The hook
([`scripts/deepops/pre-commit.sh`](../../scripts/deepops/pre-commit.sh)) runs the
checks on a copy of what is staged, in a throwaway worktree: the working tree is never
stashed or touched (a shared clone's other edits stay put), nothing untracked in it
counts, and a fix a hook would make is shown for you to apply. To skip roles that have known issues or are
still in development, list them under `exclude_paths` in `.ansible-lint`.

A worktree for a change is made by
[`scripts/deepops/worktree.py`](../../scripts/deepops/worktree.py): `worktree.py add
<path>` starts it at origin's main with what no commit holds (links to the clone's site
config and Galaxy content, the Kubespray checkout) and with `.venv` linked to the
environment of its `uv.lock`, which the worktrees at the same lock share
(`<clone>.venvs/<hash>`; an environment of its own in every worktree is some 12,800
files). A branch that changes the lock gets its own environment at its next check;
`worktree.py envs` lists them and `worktree.py prune` removes the ones no worktree uses.

What a run of the check, the hooks or `scripts/push.sh` needs for its own time (the copy
of the staged tree, the logs, the temporary files of the tests and of Ansible) lives in
one directory of that run under `/tmp/repo-scratch-<uid>`
([`scripts/deepops/scratch.sh`](../../scripts/deepops/scratch.sh)), removed when the run
ends. A run that is killed outright cannot remove it: the next run does, as soon as no
process of the killed run is left. `DEEPOPS_SCRATCH_ROOT` names another place. The name
is predictable, so it is used only as the account's own directory (`private_dir`: made
0700, a link or a directory another account owns refused, with what to do); the
check slots below live in it.

The caches the checks read (uv, pip, pre-commit, Go, Python bytecode
where a prefix is set, `XDG_CACHE_HOME`) move to `<scratch root>/cache` when they are on
another filesystem than the scratch root, such as a busy shared home (`local_caches`);
the first run there fills them.

At most a few checks of one account run at once on a host, however they were started
(a commit hook, by hand, `scripts/push.sh` and its train): each first holds a check slot,
a file under `<scratch root>/check-slots` locked with flock for its life, which the
kernel releases when the run ends however it ends. There is one slot per
`CHECK_SLOT_CPUS` (4) CPUs the account may use (the cgroup v2 `cpu.max` quotas,
`cluster_tools/cpus.py`), the last of them kept for commit hooks (`--fast`) and at least
one for any check, and one more kept for `scripts/push.sh`'s check
(`DEEPOPS_CHECK_PRIORITY=push`), so a push never waits behind commit hooks, nor a hook
behind full checks alone. Waiting checks are served in the order they came. A check that
finds every slot held says which runs hold them at once and every
`CHECK_SLOT_SAY` seconds (60), on the terminal too (a commit hook's own output shows
only when it ends). A running check takes its share of the CPUs among the slots held,
again before each step; the push's check has two shares.

Linting never evaluates a condition. `tests/fact-guards` fails on a task that reads a
fact an earlier task set only under a condition the read does not stand under: a
skipped `set_fact` leaves the name undefined, unlike a skipped task's `register`.
[`tests/lib/fact_guards.py`](../../tests/lib/fact_guards.py) says what it follows and
what it cannot see; `python3 tests/lib/fact_guards.py FILE...` checks the files given.
It also fails on a name read that nothing in the repository defines
([`tests/lib/undefined_names.py`](../../tests/lib/undefined_names.py)), on a register or
a set_fact that takes a setting's name outside the role that defines it, and on a
template inside a string of an expression, which never renders
([`tests/lib/setting_names.py`](../../tests/lib/setting_names.py)).

Do not run a whole-file `ansible-lint --fix`: it re-serializes every file it touches
(it has folded long commands, capitalized a Jinja filter and renamed handlers
without their `notify:` callers). Make targeted edits and read `git diff`.

### A check never acts on its host

The checks may run on a live controller, as someone who may use Docker and operate
Slurm. `scripts/check.sh` and a test run alone (`tests/lib/strict_unittest.py`) put
`tests/lib/host_guard.py` in force: the host's own `docker`, `podman`, `systemctl`,
`scontrol`, `sudo`, `ssh` and the like stand behind a guard that refuses and records the
call (`systemctl show` and other reads pass), and `DOCKER_HOST` names no socket. A step
that reached for the host fails with the call and its caller. A test that needs
containers goes through `tests/lib/containers.py`, which labels what it starts and
refuses to touch anything else.

### Secrets and site data

[`scripts/deepops/sensitive_guard.py`](../../scripts/deepops/sensitive_guard.py) keeps
secrets and site-specific facts out of history. `scripts/setup.sh` wires it into
three hooks: staged lines (pre-commit), the commit
message (commit-msg) and every commit a push would publish (pre-push).

- Built-in rules catch generic secret formats (private keys, Slack, GitHub and AWS
  tokens, webhooks).
- Site rules live in the site's private config repository, `config/sensitive-patterns`
  (copy [`config.example/sensitive-patterns`](../../config.example/sensitive-patterns)),
  so the list itself is never published. Each rule names its generic replacement.
- A rule names only what identifies the site (its domain, public addresses, storage,
  partition and account names). A name every example cluster uses (`node01`,
  `login01`, a private range, a role's name) identifies nothing, and matches the
  public tree: `scripts/check.sh` runs `sensitive_guard.py tree`, which must report
  nothing with the site's rules in place.
- Findings print the place and the rule, never the matched text. Mark a deliberate
  line with `sensitive-guard: allow`.

```bash
scripts/deepops/sensitive_guard.py tree                       # every tracked file
scripts/deepops/sensitive_guard.py history main ^upstream/master   # our commits
scripts/deepops/sensitive_guard.py replace-text > rules.txt   # git filter-repo --replace-text input
```

If something did reach a pushed commit, rewrite only your own commits with
`git filter-repo --replace-text rules.txt --refs <first-bad>^..main` (the range keeps
upstream commits and their signatures intact), force-push with lease, and ask GitHub
Support to purge cached views of the old commits.

### Silent reverts

Several people pushing to one branch meet a quiet failure: a commit built on an
out-of-date copy of a file, committed on top of newer history, puts the file back to an
older version and undoes the commits in between without anyone saying so.
[`scripts/deepops/no_silent_revert.py`](../../scripts/deepops/no_silent_revert.py), a
pre-push hook, refuses such a commit and names the commits it would undo. A commit that
means it names a commit it undoes in its message (as `git revert` writes "This reverts
commit <hash>.") and passes; merges are checked against their first parent. Rebase onto the
remote and redo the change otherwise. Both push guards run from git's own pre-push hook,
[`scripts/deepops/pre-push.sh`](../../scripts/deepops/pre-push.sh), and check exactly
the commits each pushed ref sends, a detached HEAD's too
([`scripts/deepops/push_range.py`](../../scripts/deepops/push_range.py)); pre-commit
would hand them only the first ref. `scripts/setup.sh` installs the hooks from the
main worktree only: they are shared by every worktree of the clone, and the site rules
(`config/sensitive-patterns`) are read from the main worktree too.

```bash
scripts/deepops/no_silent_revert.py range origin/main..HEAD   # before pushing by hand
```

The same undoing starts locally when one clone has several worktrees: a branch checked
out in one of them, moved from another (`checkout -B`, `branch -f`, `update-ref`),
leaves the first worktree's index and files at the old commit, so its next commit
reverts everything in between. git 2.44 refuses `checkout -B` there; older git does not.
[`scripts/deepops/branch-guard.sh`](../../scripts/deepops/branch-guard.sh), the
reference-transaction hook `scripts/setup.sh` installs in this repository and in the
site config's, refuses any such move: a branch moves only from the worktree that has it
checked out. Work in another worktree on a detached HEAD or a branch of its own.

## DeepOps end-to-end testing

Public DeepOps pull requests are validated with GitHub Actions for setup, linting, CodeQL, and every role's Molecule scenarios. Those checks catch many packaging and role-regression issues, but they do not replace deployment validation on real GPU systems.

DeepOps also retains a legacy Jenkins/Vagrant test harness in the [jenkins](../../workloads/jenkins) and [virtual](../../virtual) directories. Treat those files as community-supported reference material unless maintainers explicitly say a Jenkins job is still authoritative. New release validation should record the exact environment, operating system, GPU stack, and workload checks used for the pull request or release.

The goal of DeepOps validation is to prevent bugs from being introduced into the code base and to identify when changes in third-party platforms have affected the DeepOps deployment mechanisms. In general, Kubernetes and Slurm deployment issues are detected and resolved with urgency. Many components of DeepOps are third-party open source tools that may silently fail or change without notice. The team will make a best-effort to resolve these issues and include regression tests, however there may be times where a fix is unavailable. Historically, this has been an issue with Rook-Ceph and Kubeflow, and those GitHub communities are best equipped to help with resolutions.

### Testing Method

DeepOps currently uses these testing layers:

- GitHub Actions for public pull request checks, including setup, linting, CodeQL, and every role's Molecule scenarios.
- Focused local validation for changed playbooks, roles, scripts, and documentation before opening or updating a pull request.
- GPU-backed deployment validation for changes that affect Slurm, Kubernetes, drivers, container runtimes, DGX platform software, or workload examples.
- Legacy Jenkins/Vagrant jobs as reference material for operators who still run that harness.

If a change requires GPU-backed validation, document the validation environment and results in the pull request. If that validation cannot be run, state the gap explicitly instead of relying on the legacy Jenkins matrix.

### Tests

A short description of the historical Jenkins test matrix is outlined below. The full suite of legacy jobs can be reviewed in the [jenkins](../../workloads/jenkins) directory. These rows are not a promise of current public CI coverage; check the pull request's GitHub Actions and validation notes for current status.

**Validation Matrix**

| Test                                                | [PR](../../workloads/jenkins/Jenkinsfile) | [Nightly](../../workloads/jenkins/Jenkinsfile-nightly) | [Nightly Multi-node](../../workloads/jenkins/Jenkinsfile-multi-nightly) | Comments                             |
| --------------------------------------------------- | ----------------------------------------- | ------------------------------------------------------ | ----------------------------------------------------------------------- | ------------------------------------ |
| Ubuntu 18.04                                        | x                                         | x                                                      | x                                                                       | Legacy Jenkins/Vagrant reference only |
| Ubuntu 20.04                                        |                                           | x                                                      | x                                                                       | Legacy Jenkins/Vagrant reference only |
| Ubuntu 22.04                                        |                                           |                                                        |                                                                         | setup.sh GitHub Action               |
| Ubuntu 24.04                                        |                                           |                                                        |                                                                         | setup.sh and Molecule GitHub Actions |
| CentOS 7                                            |                                           | x                                                      | x                                                                       | Legacy Jenkins/Vagrant reference only |
| CentOS 8                                            |                                           |                                                        | x                                                                       | Legacy Jenkins/Vagrant reference only |
| DGX OS                                              |                                           |                                                        |                                                                         | Syntax-checked only; full validation requires DGX hardware |
| RHEL                                                |                                           |                                                        |                                                                         | DGX software-stack role syntax-checked only; full validation requires DGX hardware and subscriptions |
| 1 mgmt node                                         | x                                         | x                                                      |                                                                         |                                      |
| 3 mgmt nodes                                        |                                           |                                                        | x                                                                       |                                      |
| 1 gpu node                                          | x                                         | x                                                      |                                                                         |                                      |
| 2 gpu nodes                                         |                                           |                                                        | x                                                                       |                                      |
| Deploys Slurm                                       | x                                         | x                                                      | x                                                                       |                                      |
| Verify GPU workload with srun                       | x                                         | x                                                      | x                                                                       |
| Verify Slurm nfs mount                              | x                                         | x                                                      | x                                                                       |                                      |
| Verify basic mpi job in Slurm                       | x                                         | x                                                      | x                                                                       |                                      |
| Verify basic enroot job in Slurm                    | x                                         | x                                                      | x                                                                       | x                                    |
| Verify rsyslog setup in Slurm                       | x                                         | x                                                      | x                                                                       |                                      |
| Verify rsyslog setup in K8s                         | x                                         | x                                                      | x                                                                       |                                      |
| Deploys K8s (No GPU Operator)                       | x                                         | x                                                      | x                                                                       |                                      |
| Deploy & validate K8s (GPU Operator)                |                                           | x                                                      | x                                                                       |                                      |
| Verify Device Plugin is working                     | x                                         | x                                                      | x                                                                       |
| Verify GPU Feature Discovery is labeling nodes      | x                                         | x                                                      | x                                                                       |
| Verify GPU workload in K8s                          | x                                         | x                                                      | x                                                                       |
| Verifies Ingress configuration                      | x                                         | x                                                      |
| Verifies local Docker registry                      | x                                         | x                                                      | x                                                                       |
| Verifies local Docker mirror                        | x                                         | x                                                      | x                                                                       |
| Verify Grafana loads (no metric verification        | x                                         | x                                                      | x                                                                       |
| Verify GPU dashboard loads                          | x                                         | x                                                      | x                                                                       |
| Test Kubeflow deployment (with Dex)                 |                                           | x                                                      | x                                                                       |
| Test Kubeflow deployment (without Dex)              |                                           | x                                                      | x                                                                       |
| Execute GPU workload with Kubeflow pipeline         |                                           | x                                                      | x                                                                       |
| Verify GPU dashboard metrics are configured in DCGM | x                                         | x                                                      | x                                                                       | x                                    |
| Airgap testing                                      |                                           |                                                        |                                                                         | No testing support                   |
| Verify multinode job in K8s                         |                                           |                                                        |                                                                         | No testing support                   |
| Verify Ceph deployment                              |                                           |                                                        |                                                                         | Support dropped                      |
| MAAS Deployment                                     |                                           |                                                        |                                                                         | Used regularly, no automated testing |
| MIG configuration                                   |                                           |                                                        |                                                                         | No testing support                   |

## DeepOps Ansible role testing

Roles can carry [Ansible Molecule](https://molecule.readthedocs.io/en/latest/) scenarios,
which run the role alone in a container and catch what the end-to-end tests do not.
Every scenario (`roles/<role>/molecule/<scenario>/molecule.yml`) is tested for each push
and pull request, one CI job each: the matrix is `scripts/deepops/molecule.py list`, never
a hand list, and a scenario CI leaves out is in its `EXCLUDED` with the reason. Molecule
runs only in CI or on a workstation: `scripts/check.sh` and the commit hooks never start
it, and `molecule.py test` refuses on a host DeepOps deployed (one with its component or
deploy record), because the container gets `SYS_ADMIN` and the host's cgroup tree
(and `SYS_PTRACE` and `NET_ADMIN`, which act only inside the container's own process
and network namespaces).

Molecule runs the role in a Docker container with systemd, so services start and
restart as on a node. The container is never privileged and gets no host devices: it
is a node without special hardware, so a role there can never configure the Docker
host's own (a privileged run once set the host BMC's address). Roles that need
specific hardware (GPUs, a BMC), reboot, or change the kernel test only the parts a
container allows: a component's absent path, and the refusal where the hardware or a
site input is missing (see the [bmc](../../roles/bmc/molecule/default/verify.yml)
scenario). A role that starts containers of its own (the Slurm package build) has no
scenario: Docker inside the container needs the privilege it never gets, and
`validate_slurm.py` on a cluster is its test.

### Running the scenarios

From the repository root, after `scripts/setup.sh` (Docker, `.venv`, Galaxy content):

```bash
uv run scripts/deepops/molecule.py test                  # every scenario
uv run scripts/deepops/molecule.py test sshd nhc/absent  # a role's, or one
uv run scripts/deepops/molecule.py test -j 8 sshd@rocky-9 sshd@rocky-10  # 8 at once
```

Each run has a container named after its role and platform and a working directory of
its own, so any runs can go at once on one Docker host, of one scenario on several
platforms too. With `-j N` the tool runs N at once, shares this run's CPUs among them
and writes each run's output to a log beside its working directory (it prints the path).
Each container's systemd holds about a dozen of root's inotify instances, which the
kernel caps per user (`fs.inotify.max_user_instances`, 128 by default): past the cap the
next container's systemd stops at once and its run fails at its first task ("Failed to
create temporary directory"). The tool runs no more at once than the free instances
leave room for, and says so; on a host that runs many, raise the cap
(`sysctl -w fs.inotify.max_user_instances=1024`, or a file in `/etc/sysctl.d/`).
Where Docker keeps its storage in memory (a diskless host's tmpfs root), every file a
container writes is memory charged to that container, and a scenario that writes a node
image or installs a CUDA toolkit outgrows the 4g default and is killed: the tool then
gives each of the containers it runs at once an equal share of what that storage has
free (its free space or the host's available memory, the lesser), never under 4g
(`DEEPOPS_MOLECULE_MEMORY` chooses otherwise).

### Defining Molecule tests for a role

Everything scenarios share is in [`.config/molecule/config.yml`](../../.config/molecule/config.yml),
which Molecule merges under every scenario: the platform (Ubuntu 24.04 with systemd,
pinned by digest), the driver, and the repository's Ansible paths (Galaxy roles and
collections, `plugins/module_utils`, `plugins/filter`). A scenario states only what it
adds:

1. Create `roles/<role>/molecule/default/` with `converge.yml` (the play that applies
   the role) and, ideally, `verify.yml` (checks that it did, see
   [default_target](../../roles/default_target/molecule/default/verify.yml)) and
   `prepare.yml` (anything the container lacks that a node has).
2. Write `molecule.yml` with only the scenario's own settings: inventory vars
   (`provisioner.inventory.group_vars`), groups (`provisioner.inventory.hosts`), a test
   sequence. With nothing to add it reads `{}`. Never restate `platforms`: a list in a
   scenario replaces the shared one.
3. A component's removal is a scenario of its own (`molecule/absent/`): present, then
   absent, then a rerun that changes nothing.
4. Run `uv run scripts/deepops/molecule.py test <role>`; CI picks the scenario up by itself.

## DeepOps Deployment Validation

The Slurm and Kubernetes deployment guides both document cluster verification steps. These should be run during the installation process to validate a GPU workload can be executed on the cluster.

Additional services such as Kubeflow or Monitoring may have additional validation steps that are documented in the corresponding DeepOps READMEs and the official documentation.

For workloads that can be used as post-deployment validation, see the example workloads for [k8s](../../workloads/examples/k8s/) and [slurm](../../workloads/examples/slurm).
