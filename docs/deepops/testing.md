# Testing

DeepOps Testing, CI/CD, and Validation

- [Testing](#testing)
  - [Linting](#linting)
  - [DeepOps end-to-end testing](#deepops-end-to-end-testing)
    - [Testing Method](#testing-method)
  - [DeepOps Ansible role testing](#deepops-ansible-role-testing)
    - [Running the scenarios](#running-the-scenarios)
    - [Defining Molecule tests for a role](#defining-molecule-tests-for-a-role)
  - [DeepOps Deployment Validation](#deepops-deployment-validation)

## Linting

`scripts/deepops/land.py -m MESSAGE PATH...` takes edits to origin's main in one command:
the commit with its hooks, the check, the rebase and the push. Its commit hook runs the
whole check (`DEEPOPS_CHECK_WHOLE`) and records it for the tree committed, so the push finds
it proved; after a rebase only the steps whose inputs it changed run. Where the host
submits to Slurm and the checkout is on shared storage, both run in a batch job (`--here`:
on this host), the push always here, through the queue below. A series is one landing too:
`-m MESSAGE PATH... --then -m MESSAGE PATH...` makes a commit of each, in that order, and the last
one's hook proves them all. It says what a job still waits for, and of each stage what
ran, what the step cache had and how long it took. What a site's jobs need besides is the
clone's to say: `git config deepops.landJob "OPTIONS"` (for `sbatch`, which also reads its
own `SBATCH_*` variables) and `git config deepops.landSetup FILE` (a shell file the job
reads first, for a toolchain the nodes lack).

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
push that died holds no place. `scripts/check.sh` takes its share of
the CPUs among the runs alive again before each step, so a run that began beside
others speeds up when they end.

What keeps the queue short:
- A step that runs past its limit and has stopped working (its CPU time still for a
  minute) is ended and fails, its log saying what each of its processes waited on in the
  kernel. The limit is five times its last time, at least 5 and at most 20 minutes
  (`check_times.py`; `CHECK_STEP_LIMIT` sets another, 0 none). A step still using CPU is
  slow, not stuck, as on a loaded host, and runs on, up to an hour.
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
- The commit hook's check (`--fast`) runs the unit tests the branch's change can reach
  (`scripts/deepops/test_scope.py`), by what each read when it last ran traced on any
  host (the step cache's record, below): a test that read a changed file, looked up a
  path the change adds or removes, listed a directory (or read git's list of tracked
  files) the change adds a name to or takes one from, or never ran traced. A test
  that scans the tree read every file it scanned, so it is reached by a change to any of
  them, and no test declares what it reads. Every quick test runs when the change
  touches what all tests stand on (`tests/lib`, `scripts/check.sh`, `uv.lock`,
  `ansible.cfg`, ...) or with `CHECK_ALL_TESTS=1`. A test of a slow suite (a `.slow`
  file in it) runs only when the change reaches what it read in a full check;
  never traced, it is left to the full check. The full check at push runs
  them all. It lints the changed Ansible files one role at a time, each group cached by
  what it read.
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
configuration (which syntax-checks every playbook and role) and the unit suites.
`ansible-lint` runs in parts, each role and each playbook a step of its own
([`scripts/deepops/lint_paths.py`](../../scripts/deepops/lint_paths.py)): side by side they
take a minute where one run over the tree took ten, and a run lints again only the parts
whose files changed. The commit hook's parts are the push's, so what passed at the commit
is not linted again. [`scripts/deepops/ansible_lint.py`](../../scripts/deepops/ansible_lint.py)
is `ansible-lint` without its own syntax check of each playbook an import names (each is a
part that checks it) and without the three starts of Ansible with which each part asked for
its settings, its release and its plugins. The few tools it runs from
outside `.venv` (Lua 5.4, and strace for its step cache) are listed in it once: `scripts/setup.sh` and CI install the
missing ones (`scripts/check.sh --missing-tools`). Go is no host's: the checks run the release
[`scripts/deepops/go_tool.py`](../../scripts/deepops/go_tool.py) pins by version and digest,
fetched once and kept beside the clone's git objects, so a compute node needs nothing
prepared. CI runs the check in
[checks.yml](../../.github/workflows/checks.yml), and the pre-commit hook runs
`scripts/check.sh --fast` on each commit. The hook
([`scripts/deepops/pre-commit.sh`](../../scripts/deepops/pre-commit.sh)) runs the
checks on a copy of what is staged, in a throwaway worktree: the working tree is never
stashed or touched (a shared clone's other edits stay put), nothing untracked in it
counts, and a fix a hook would make is shown for you to apply. To skip roles that have known issues or are
still in development, list them under `exclude_paths` in `.ansible-lint`.

A worktree for a change is made by
[`scripts/deepops/worktree.py`](../../scripts/deepops/worktree.py): `worktree.py add
<name>` makes `<clone>.worktrees/<name>` on a branch of that name (a path instead puts
it there), beside the clone and never inside it, where the linters and `git grep` would
walk it. It starts at origin's main with what no commit holds (links to the clone's site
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

A run's copy of the tree is a git worktree in that directory, locked with the host's
name and the run's process (`git worktree add --lock`). The clone may be on shared storage
that several hosts use, each with its own `/tmp`: `git worktree prune` drops every worktree
it cannot see, so on one host it dropped the worktrees of another host's runs, and git
failed in them. These scripts never prune; each removes only the entries of runs that are
gone (`scratch_prune_worktrees`): of its own host's, those whose process ended, since a
Slurm job there may have a `/tmp` of its own; of any host's, those two days old. A worktree of your own in a host's `/tmp`, beside a
clone on shared storage, wants the same: `git worktree lock` it.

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

### A step whose inputs did not change is not run again

All of the check's thousand steps are some 13,000 CPU-seconds, whatever a commit changes.
`scripts/check.sh` therefore keeps each step's pass with what the step read
([`scripts/deepops/check_cache.py`](../../scripts/deepops/check_cache.py)), and a later
run whose step finds all of it as it was prints `cached` for it and does not run it; the
summary counts the steps run and cached. What a step read is what the kernel saw it do:
it runs under `strace`, which follows every process it starts (Python, Ansible and its
workers, git, Lua, Go) and logs each file it opened, looked up (absent ones too), ran or
listed, so no step declares its inputs and none can forget one. They are kept by what
they are: a tracked file by its blob in the index (a hook's copy of the tree is never
hashed), an untracked one by what stood there when the run began, a listed directory by
its names, the site config by content, git's index by its entries (read only by a `git ls-files`
of names: by what git answers to it, so a new file runs again the steps whose pathspecs name
it) and its refs and `HEAD` by
content where something else than such a question read them (what only found the repository has
read neither: a hook's tree, a push's and a checkout are one), a submodule by its commit, `/proc` and `/sys` by content (the mount table without
the mounts containers and login sessions bring; the counters, the free memory and the
other processes, which no two runs see alike, not at all), the scratch root's other runs not at all, and anything else
(`.venv`, the collections, the interpreters, `/etc`) by mode, owner and content, a
directory by its names; a file on shared storage, one file on every host, by size,
modification time and inode. Three things count for less than the file they name, since the
step learned less. A file it only looked at, never opened, counts by its being there, its
kind, its mode and owner and whether it is empty: Ansible's search for the distribution
looks at every name in `/etc`, and a deploy that wrote one ran two hundred tests again (the
files whose tools compare times, `.py` and `.go` among them, and the site config's count whole). A directory
Python lists to find a module counts by the names asked for, not by all it holds: a finder
of our own ([`sitecustomize.py`](../../scripts/deepops/by_name/sitecustomize.py)) says to the trace which
module was looked for where. And a question to git (`ANSWERS`: a diff, a status, a file at a
revision) counts by git's answer, asked again, not by `HEAD` and the index it is worked out from, so a
commit runs again only the steps it gives another answer. A listing of `/etc`, and of no other directory, is
as it was where its names were the same before the step and after it, whatever a deploy wrote there
meanwhile (`SAME_NAMES`): each file is written under a name of the moment first, and the steps that look for
the distribution there lost their passes for as long as a deploy ran. Not seen is a name that came and
went while the step ran. The kernel's release counts for every step, the host's name
and addresses for one that starts a program to say them, and whether it has an address in
a family for one that looks a name up. What only names a host (its name, addresses, board)
counts until the step has passed on two hosts; from then on a pass of any host is good where
nothing else differs. The command and its environment are part of the key, with
the run's own paths taken out, so the hook's throwaway tree, a push's and a checkout are
the same tree, and a step that passed in one is cached in the others. For that each has the
same links (`.venv`, `config/`, the collections), judged by where they lead, the
environment and the site config count as one place under every name a step has for them,
and `check.sh` always names the config (`DEEPOPS_CONFIG_DIR`). A step gets the variables that name
the account, the language, the check and its tools, and one `PATH`: a batch job's shell, a
login's and a hook's give the same steps. What of a shell's `PATH` is left out the check
says at its start, and `DEEPOPS_CHECK_PATH` names directories to keep, which are then an
input. A directory of stand-ins for the system's own commands (a guard on `rm`, say) stays
first by itself and is no input: what the steps run is what it is there to watch. A test
that builds a `PATH` of its own names the programs it means by their full path
(`tests/lib/sandbox_path.py`).

A pass is not kept when the step failed, reached the network or a service on the host it
did not start itself, changed a file it had read, found an input changed while it ran,
or is one of the steps named in `UNCACHED` with its reason. A pass is good until the next
midnight in the host's zone or in the zone the unit tests run in: a check that
reads the date (a conformance requirement past its date) passes today and may fail
tomorrow, and the trace does not show the clock. The linters (`TIMELESS`) read no date:
their passes stay until their inputs change. A step's result line says why its pass
was not kept (`not kept: ...`); a run says in one line why its
steps have no pass to take, by how many: another day, another `check.sh`, a variable that
differs, an input by its name. `CHECK_CACHE_WHY=1` has it say that of each step. What asks
this host's session list or its resolver is never kept.

`CHECK_NO_CACHE=1` runs every step, untraced. CI sets it
([checks.yml](../../.github/workflows/checks.yml); any run with `CI` set is the same):
CI runs every step on every push, on runners of its own that start empty, and so is the
safeguard of the cache: a pass wrongly taken here is a failed run there, of the same commit,
the same hour. That is why no host of a site runs the whole check uncached by a timer. Look
at CI's result for what a push left red; a step that fails there and is `cached` here is a
fault of the cache, to be mended in it. The push's
own check (`scripts/push.sh`) uses the cache like any other: it is keyed by contents, so
a sound cache hit is as good as a run, and the tree a push checks after its rebase is
cached step by step wherever its inputs are a tree that passed before. The passes are kept
in the clone's shared git directory (`deepops-check-cache`), so every worktree has them on
every host that sees the clone: a check in one batch job finds what another proved,
wherever it ran, and hosts that differ in what a step read have a pass each. Each run
writes one file at its end, also when it failed or was stopped; many become one, without
the passes of an earlier day and, past `MAX_BYTES`, the least recently used.

What it cannot see, and so trusts: an environment variable it leaves out of the key
(`VOLATILE_ENV`: the check's own switches); the host's name where a program asks the kernel
for it as it starts (every shell does); a tracked file's modification time; and the tools' own caches (Python bytecode, the code of
Ansible's module archives that `sitecustomize.py` keeps, Go's build cache), which
are left out of the inputs because the tools key them by their sources. `strace` costs a
traced step some CPU (a unit test of Ansible runs measured on a loaded host: 109
CPU-seconds plain, 129 traced; reading its trace of 98 MB, 4 seconds more): the first run
of a day is that much slower than an uncached one, every later one runs only what
changed.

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

### What a rule does while a source is silent

A program that ends, removes, moves, cancels or refuses goes by what other things tell it: the
directory, Slurm, Prometheus, logind, a file of its own. For each of them its tests answer one
question: what does it do while that source is silent, slow, or answers for some only? Three
answers are never one: the source says "none", it did not answer, and it cannot tell which. Where
the program cannot know, it acts on nobody, says so in its journal and in a metric, and an alert
names the host.

The directory is the hard one. `getpwuid(3)`, `getent` and `nss_sss` itself say "no such account"
for an account that never was and for everybody's while sssd is out of reach. An exemption is a
list of logins, so an exempt administrator without a name was on no list, and
`host_evidence` ended their processes (2026-12-26). Every rule passes `accounts.unnamed` now
(`cluster_tools.forbidden`, `cluster_tools.ladder`).

No comparison finds such a fault, as two versions of a program do the same wrong thing. It is found by
reading what a rule decides by and asking the question of each.

### Secrets and site data

[`scripts/deepops/sensitive_guard.py`](../../scripts/deepops/sensitive_guard.py) keeps
secrets and site-specific facts out of history. `scripts/setup.sh` wires it into
three hooks: staged lines (pre-commit), the commit
message (commit-msg) and every commit a push would publish (pre-push).

- Built-in rules catch generic secret formats (private keys, Slack, GitHub and AWS
  tokens, webhooks).
- Site rules live in each site's private config repository, `config/sensitive-patterns`
  (copy [`config.example/sensitive-patterns`](../../config.example/sensitive-patterns)),
  so the list itself is never published. Each rule names its generic replacement. A
  machine that deploys several sites names every site's file, one value each, and the
  guard applies them all with the checkout's own, whatever config a worktree links:

  ```bash
  git config --add deepops.sensitivePatterns /path/to/other-site-config/sensitive-patterns
  ```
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
would hand them only the first ref. The same guards, as pre-push.sh lists them, judge
each commit as it is made (`scripts/deepops/commit-guards.sh`, from the commit-msg hook:
the commit about to be made, from what is staged and its message, with the parents it
will have, an amend's too) together with the branch's earlier commits that origin/main
lacks: a stack is pushed whole, so what a push would refuse in any of them fails the
commit. `scripts/push.sh` runs them on what it will push right after its rebase, before
any check: they read only the commits, and a refusal at the push itself came after a
full check of 13 minutes. `scripts/setup.sh` installs the hooks from the
main worktree only (`scripts/deepops/install-hooks.sh`): they are shared by every
worktree of the clone, and the site rules (`config/sensitive-patterns`) are read from
the main worktree too. It installs the configuration's hooks in `config/`; any other
clone of the configuration gets them with `scripts/deepops/install-hooks.sh --config DIR`.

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

The goal of DeepOps validation is to prevent bugs from being introduced into the code base and to identify when changes in third-party platforms have affected the DeepOps deployment mechanisms. In general, Kubernetes and Slurm deployment issues are detected and resolved with urgency. Many components of DeepOps are third-party open source tools that may silently fail or change without notice. The team will make a best-effort to resolve these issues and include regression tests, however there may be times where a fix is unavailable; the component's own community is then best equipped to help.

### Testing Method

DeepOps currently uses these testing layers:

- GitHub Actions for public pull request checks, including setup, linting, CodeQL, and every role's Molecule scenarios.
- Focused local validation for changed playbooks, roles, scripts, and documentation before opening or updating a pull request.
- GPU-backed deployment validation for changes that affect Slurm, Kubernetes, drivers, container runtimes, DGX platform software, or workload examples.

If a change requires GPU-backed validation, document the validation environment and results in the pull request. If that validation cannot be run, say so there.

### Tests of a filesystem that answers nothing

What a program does beside a file server that is gone is tried on a filesystem that stops
answering (`tests/lib/dead_mount.py`). A process that waits there ends at no signal, so these
tests run in a virtual machine alone and are skipped elsewhere, on a node or a login host of a
cluster too: a run that is killed there can leave a process no one can end. The check says at
its end which tests it skipped, by reason, these among them. This runs them for real, in
a machine that can be thrown away (CI's runner is one), and fails when one of them is
skipped there:

```bash
uv run scripts/deepops/guest_tests.py
```

With `--skipping` it runs every file in which a test skips itself somewhere, for want of Docker, a
daemon or a tool, the container tests too, and fails where a test is skipped that a guest of this
system could have run. It wants a bare Ubuntu and a bare Rocky Linux guest, one run each, by a user
of Docker's group in a login session of their own (`ssh`, not `su` from root's): worth it before a
wave of deploys, not at each landing. On Ubuntu the
tests that make namespaces need `kernel.apparmor_restrict_unprivileged_userns` at 0 in the guest.
With 16 CPUs a run took 20 to 27 minutes, most of it the images of the container suites.

```bash
sudo apt-get install -y $(python3 scripts/deepops/guest_tests.py --packages)   # or dnf, EPEL and Docker's repository added
uv run scripts/deepops/guest_tests.py --skipping -j 8
```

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
uv run scripts/deepops/molecule.py reached               # those that stand on this branch's change
uv run scripts/deepops/molecule.py test -j 4 --from origin/main  # run them
```

A change to a role other roles build on (`component_record`, `host_baseline`, an action
plugin) is shown by their scenarios. `reached` works out which ones from the roles' own
dependencies and includes (`scripts/deepops/scenarios_reached.py`), each with the changed
file it stands on, and the full `scripts/check.sh` ends with their number and the command.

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

The `warewulf` scenario imports two operating system images. Where `DEEPOPS_MOLECULE_KEPT`
names a directory, the first run leaves their layers there, and a later one takes from them
what is unchanged and asks the registry for the manifests alone. Warewulf refuses a layer that
is damaged there ("Digest did not match"): delete the directory's `warewulf` then.

On a Docker host with AppArmor, the host's profiles attach by a program's path, inside the
containers too, whatever `security_opts` says. Ubuntu 24.04's `unix-chkpwd` denies a Rocky
Linux 9 container's `unix_chkpwd` its `/etc/shadow`: `sudo` fails there before the role's
first task ("PAM account management error"). Unload that profile for the runs, as CI does
(`sudo apparmor_parser -R /etc/apparmor.d/unix-chkpwd`; a reboot loads it again).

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

After a deploy, run the validators: they, not a playbook's `failed=0`, say that the cluster
works ([validation](validation.md)). Small jobs to try by hand are in
[`workloads/examples/`](../../workloads/examples/).
