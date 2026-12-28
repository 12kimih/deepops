# [Ansible Guide](https://www.ansible.com/overview/how-ansible-works)

Ansible is a tool that automates the configuration of systems.

- [Ansible Guide](#ansible-guide)
  - [Ansible Setup](#ansible-setup)
    - [Requirements](#requirements)
    - [Passwordless configuration using SSH keys](#passwordless-configuration-using-ssh-keys)
    - [Password configuration](#password-configuration)
  - [Ansible Playbooks](#ansible-playbooks)
    - [Ansible playbook output](#ansible-playbook-output)
    - [Previewing a run (`--check --diff`)](#previewing-a-run---check---diff)
    - [Run history (ARA)](#run-history-ara)
  - [Ansible Usage](#ansible-usage)
    - [Useful commands](#useful-commands)
  - [Ansible Troubleshooting](#ansible-troubleshooting)
  - [Reference Documentation](#reference-documentation)

Install Ansible on any system which can access target nodes via SSH. This can be a laptop, small virtual machine, or cluster management server. This system is known in these docs as the provisioning node.

**Ansible is...**

- Agentless (there's nothing that needs to be installed on other nodes in the cluster)
- Idempotent (you can run the same playbook or task over and over again without repercussions - and tasks that do not require modification of the target nodes will result in Ansible skipping those tasks)
- Easy to maintain & scale (rather than custom scripts)
- Easy to read & use (via YAML playbooks, roles, and tasks)

## Ansible Setup

### Requirements

- Control machine with supported OS to run Ansible
- [Passwordless](#passwordless-configuration-using-ssh-keys) (SSH key) access from Ansible system to Universal GPU servers

`scripts/setup.sh` prepares the control machine on Ubuntu and RHEL-family systems. It installs [uv](https://docs.astral.sh/uv/), which provides the Python interpreter, then the locked environment in `.venv`, the Galaxy collections and roles, and Kubespray's environment in `.venv-kubespray`.

```bash
./scripts/setup.sh
```

The versions are set in one place each: Python tools in `pyproject.toml` and `uv.lock`, collections and Galaxy roles in `roles/requirements.yml` (installed by `scripts/deepops/galaxy.py`).

Commands in these docs are written as plain `ansible-playbook ...`. Run them through uv, `uv run ansible-playbook ...`, which first brings `.venv` in line with `uv.lock`; for an interactive shell, `source .venv/bin/activate` works too. The Kubernetes playbooks run from Kubespray's own environment instead: `source .venv-kubespray/bin/activate`.

### Passwordless configuration using SSH keys

Systems are easier to manage with Ansible if you don't have to type passwords. To configure SSH for passwordless
access using SSH keys. Run the following commands on the control machine where Ansible is installed:

```bash
# Generate an SSH keypair for the current user (hit enter to accept defaults)
ssh-keygen

# Copy the new SSH public key to each system that Ansible will configure
# where <username> is the remote username and <host> is the IP or hostname of the remote system
ssh-copy-id <username>@<host>
```

### Password configuration

To use Ansible without SSH keys, you can add flags to have ansible prompt for a password:

If SSH requires a password, add the `-k` flag

If sudo requires a password, add the `-K` flag

The sudo password is tried on one host before the others see it
(`plugins/callback/become_check.py`): every host tries it at once otherwise, and one typo
is a failed login per host, enough for an account directory to lock the account. When
that host refuses it, the run stops before the play's first task and names the host.
The host is the first of the first play that becomes through sudo over SSH; one that
wants no password (`NOPASSWD`) or is unreachable leaves the answer to the play's other
hosts. A cached sudo login neither counts nor changes (`sudo -k`). Anything but a refused
password is left to the run. `--check` and ad-hoc commands are covered too; a password
from the inventory (`ansible_become_password`) is not a typed one and is not tried first.
Where one host's password differs from the others', give that host its own
`ansible_become_password` (vaulted), or leave it out with `-l`.

A whole deploy (`slurm-cluster.yml`, `server-cluster.yml`, `slurm-cluster/slurm.yml` and the
Slurm upgrade) first looks for what would stop it later (`playbooks/generic/preflight.yml`,
`roles/preflight`) and names all of it at once, for every host, before any of them changes:

- a password the site config has to set (`slurm_db_password`, `grafana_cfg_pass`);
- the account Ansible connects as, left out of `slurm_allow_ssh_user` or
  `node_user_policy_jobs_only_users`: a compute node would refuse its next login, or end the
  deploy's own connection as a process outside every job;
- a `cluster_tools_system_reserve` that would leave people less than half of a login node or
  a standalone server;
- a port of a service the host gets for the first time that another program holds;
- a role the deploy runs there that is not ported to the host's platform.

Run `playbooks/generic/preflight.yml` alone to ask only that. A run of chosen `--tags` leaves
it out. The role that needs each of these still asks for it itself.

## Ansible Playbooks

[Ansible playbooks](https://docs.ansible.com/ansible/latest/user_guide/playbooks.html) are files which manage the configuration of remote machines.

### Ansible playbook output

- _Green_ indicates nothing changed as a result of the task
- _Yellow_ indicates something changed as a result of the task
- _Blue_ indicates the task was skipped
- _Red_ indicates the task failed

For more verbose output, add `-v`, `-vv`, `-vvv`, etc. flags.

A successful ansible-playbook run should provide a list of hosts changes and indicate no failures, for example:

```console
PLAY RECAP ************************************************************************************************************
localhost                  : ok=1    changed=0    unreachable=0    failed=0
node1                      : ok=401  changed=121  unreachable=0    failed=0
```

### Previewing a run (`--check --diff`)

`--check --diff` reports what a run would change without changing it. Ansible skips
`command` and `shell` tasks under `--check`, and this repository hides skipped tasks
(`display_skipped_hosts = False`), so a change made by a command would not show at
all. Tasks that change a host through a command therefore use `change_command` or
`change_shell` (`plugins/action`): they run exactly as `command` and `shell` do, and
under `--check` they report the command as a change, printed with `--diff`:

```console
TASK [bmc : Set the BMC LAN address] ****************************************
would run: ipmitool -I open lan set 1 defgw ipaddr 192.0.2.1
changed: [node1] => (item=defgw ipaddr)
```

A command that adds something only if it is missing (`sacctmgr add cluster`) names a
read-only probe with `unless:` (an argv; a pipe goes in `["sh", "-c", "..."]`). The
probe runs under `--check` too: when it exits 0, nothing runs and nothing is reported,
so the preview lists only what the run will add.

A command whose outcome only its output tells (`kubectl apply`, `sacctmgr add`) is
reported as a change under `--check` too: nothing ran, so the preview cannot know.
`tests/task-rules` enforces the convention (rule 19).

A unit is started, stopped, enabled or reloaded through `systemd_unit`
(`plugins/action`, rule 22), which runs as `ansible.builtin.systemd_service`. Under
`--check` a unit this run installs (a package's, a template's) does not exist yet;
`systemd_unit` previews what it would do to it instead of failing:

```console
TASK [fail2ban : Run fail2ban] ************************************************
would enable fail2ban
would start fail2ban
changed: [node1]
```

A role that restarts a unit it writes asks for `state: current`, never for a restart
where this run changed a file: a run that stopped between the write and the restart leaves
the file right, and the next one would restart nothing. `current` starts the unit and
restarts it where the host holds something newer than it runs with: its own files, those
the task names (`reads`), or the program, when a package replaced it.

```yaml
- name: Run the watch
  systemd_unit:
    name: example-watch.service
    enabled: true
    state: current
    reads: [/etc/example/watch.json]                     # beside the unit's own files
    written: "{{ watch_unit is changed or watch_config is changed }}"   # for a preview
    daemon_reload: due
```

`start: false` leaves a unit that is off as it is (a distribution's service a role takes
its settings away from). `reloads: true` is for a daemon that reads its `reads` again at a
reload (sshd, unbound): it is reloaded instead, and a reload somebody else made counts.
`own_files: false` leaves the unit's own files out, for a drop-in only systemd reads (when
to start the unit again). A restart through a handler is looked for by
`roles/restart_due` instead. `tests/restart-due/test_host_decides.py` holds both over the
whole tree, with what does otherwise and why.

A task that starts, restarts or enables a unit a role just wrote says `daemon_reload: due`
(rule 52): `systemd_unit` has systemd read its units again where something it reads changed
since it last did, by its own account of when that was
(`plugins/module_utils/systemd_reload.py`), whichever task or run changed it. One reload
serves a service and its timer, and a deploy that changes nothing reloads nothing. A reload
runs every generator while PID 1 answers nobody, for 90 s on a host whose mounted share is
silent. `daemon_reload: true` is for what only a package's own generator reads (sshd's
ports, for Ubuntu's `ssh.socket`), each listed with its reason in `tests/task-rules`. What
systemd says of a changed unit itself (`NeedDaemonReload`), and what it leaves out, is in
the record `conformance/restart_due.yml`.

A unit's drop-in (`/etc/systemd/system/<unit>.d/<name>.conf`) is written or removed
through `systemd_dropin` (`plugins/action`, rule 30): it makes the directory no package
ships, writes the file as `copy` does (previewed and diffed under `--check --diff`),
reloads systemd when the file changed, so a restart the task notifies sees it, and on
removal takes the directory too once nothing else is in it.

Every in-tree module returns a diff when it changes something (rule 21), so `--diff`
shows what it would remove, write or install, never only that it would. Files are
found through `find_present` (rule 25): a path not on the host (a directory this run
would make, a component a host never had) is an empty directory, not a warning.

A path a site may keep on a share (the software tree, homes, the scratch space, an archive)
is never the first thing a role looks at. A `stat`, `[ -e ]`, `realpath` or `findmnt
--target` below a hard NFS mount whose server is gone does not return, and no module has a
time of its own. `path_filesystem` (`plugins/action`) tells where a path is from the mount
table alone, and with `answering: true` asks the share itself for 20 seconds: the task then
fails, naming the share, before anything below it is touched. The programs of
`roles/cluster_tools_lib` ask the same way (`cluster_tools/shares.py`), and the component
record asks for the items it is given. `tests/path-filesystem` fails on a role that works
below such a path without asking and on any `findmnt --target`.

Every package is installed through `repo_package` (`plugins/action`, rule 35): apt or
dnf with their own arguments (`use: apt` or `use: dnf`; without it the host's package
manager, as `ansible.builtin.package` picks it). Under `--check` a repository the same run
adds (`roles/package_repos`) is neither written nor indexed, so its packages are still
unknown; the install then shows as the change it will be ("would install X from Y")
instead of failing the preview. Where it matters what the run would remove (the database
server's upgrade), the preview resolves against a throwaway copy of the host's repositories
with that one in it (`roles/package_repos`, `tasks_from: preview`) and lists the whole
transaction. What a run installs or upgrades is downloaded first, broken transfers tried again, within
`deepops_package_download_limit` in all (an hour, `roles/deepops_paths`), and installed from
the package manager's cache: a download that is not through by then fails with nothing
installed, and what came stays for the next run (`plugins/packages/bounded.sh`, for
`repo_package` and for every `apt-get` and `dnf` command line of the roles). An image or a
repository another command fetches (`docker pull`, `wwctl image import`, git) is ended after
`deepops_fetch_limit` (an hour) and tried three times in all, each going on from what came
before (`plugins/packages/fetched.sh`, `deepops_fetched`); a `docker run` of a task names
`--pull never`, its image fetched first.
A repository whose index changed after `repo_package` judged the install (`refuse`, the
packages held back) is judged and downloaded once more, and the task's message says so; one
that changes again fails with nothing installed.
And every install names its packages for the host's
record, so no role lists them a second time
([component state](component-state.md#the-packages-a-role-installs)). Removing a
package, refreshing the index and upgrading what is installed stay the modules'.

### One run at a time

A run of `ansible-playbook` that changes hosts (anything but `--check`) holds a lock on
its cluster until it ends (`plugins/callback/run_lock.py`, the locks themselves in
`scripts/deepops/deploy_lock.py`). A second such run stops before its first play and
names the run holding the lock (account, pid, start time, clone and command line): two
runs at once interfere, as when a rolling upgrade rebooted a node a Slurm deploy beside
it was configuring. The rule is one run that changes hosts per cluster, whatever its
playbook or `--limit`. Previews, ad-hoc commands and runs against another inventory
(molecule) are not held back.

The cluster is the system ID its inventory declares, `cluster_info.name`
(`roles/cluster_info_defaults`): the same cluster whatever account, clone or inventory
path a run uses. Its lock lives in `/run/deepops-locks`, which
`playbooks/utilities/ara-server.yml` lays down once (`roles/deploy_lock`: root's,
group the administrators' local group, `deepops_admin_group`, `sudo` or `wheel` by
default, mode 3770, made again at every boot by systemd-tmpfiles). Nobody outside that
group can enter it: flock(2) lets anyone who can open a lock file hold it, read only
too, and so stop every deploy. A run also holds its inventory's lock in the account's
own `~/.cache/deepops/run-locks` (0700). Where `/run/deepops-locks` is missing (a fresh
machine) or the account is not in its group, a run against a declared system ID says
so once and holds its own account's locks only; an inventory with no system ID gets
the account's lock alone, as molecule's do.

Every `ansible-playbook` run, previews too, also holds shared the lock of each clone it
reads (its own and the one its inventory is in), in the account's directory and in
`/run/deepops-locks`: a clone's lock, so a play run from a worktree or a commit hook's
copy of the tree never holds the shared checkout's sync back. `scripts/check.sh` gives
the plays its tests run lock directories of its own (`DEEPOPS_RUN_LOCKS`,
`DEEPOPS_SHARED_LOCKS`, in its scratch). `scripts/deepops/sync.py` holds them exclusive while
it moves the shared checkouts, the moves alone (its fetch before, its report of what
changed after, with them held shared so no other sync moves the trees it reads): a run
starting meanwhile waits for the moves up to `DEEPOPS_SYNC_WAIT` seconds (60), says so,
and is refused past that with the holder and how long it has held. sync.py refuses
while a run of any account reads them, naming it from the kernel's table of locks
(`/proc/locks`). The locks go with the process however it ends (a dead holder
never blocks), so nothing is left to clean up.

`deploy.py` and `people.py --apply` run several playbooks, each a run of its own. Each
waits for another's to end (`DEEPOPS_RUN_WAIT`, four hours there), so two people deploying
at once take turns. A playbook run by hand is refused at once.

A wide deploy can run an hour while newer commits reach the origin. `sync.py --wait [SECONDS]`
(an hour by default) takes its turn between two of its playbooks: it says for whom it waits,
holds none of the locks meanwhile, and the kernel wakes it as the last run lets go. `deploy.py`
holds the checkouts still under each playbook, lets a waiting sync move them before the next,
and where they moved asks what is behind again, through the moved checkout's own `deploy.py`,
says so in one line and goes on with that. It never runs a playbook twice on a host for the
same source, whether it ended well or not; what the move put behind again, or mended, it runs.
`deploy.py --stop` ends this account's running deploy of the clone's config after the playbook
it is in, the rest named as not run; one it runs of another config goes on (`Ctrl-C` ends the playbook too, and leaves its hosts half done). The closing
summary gives each playbook's time, the slowest first.

### A run that did not end well

A playbook records what it deployed on its hosts once it is finished there ([component
state](component-state.md)), and a few have a play after that on other hosts, or are cut
short between the two. The record alone cannot say so. `deploy.py` therefore notes each playbook with
its hosts before it starts it, and takes the note away when the run ended well
(`scripts/deepops/deploy_runs.py`). A run that failed, was killed or interrupted keeps it,
and the next `deploy.py` runs that playbook on those hosts again, saying why ("its last run
on ... did not end well"), whatever the monitoring says is behind, until one ends well:

- `-l`, `--only` and `--skip` choose among them as among the rest, and a run on some of the
  hosts finishes those alone;
- `--list` shows them, and `--check` previews them and changes no note;
- a host the playbook is no longer for (taken out of the inventory, its component gone)
  drops out, and one whose component the site holds back is said and not run;
- `--images` notes the build of the node images the same way.

The notes are in `/var/lib/deepops/deploy-runs` (`roles/deploy_lock`, the administrators' group's,
kept over a reboot), so whoever deploys next sees them. Where that is missing (until
`playbooks/utilities/ara-server.yml` ran again) they are the account's own, beside its
locks, and each deploy says so. A playbook run by hand is not noted: its failure is on the
terminal of whoever ran it, and one that ends well takes no note away, so `deploy.py` runs
the noted one once more.

### Run history (ARA)

Every `ansible-playbook` and `ansible` run is recorded by
[ARA](https://ara.recordsansible.org/) (pinned in `pyproject.toml`): its command line
options (`--check`, `--diff`, `--limit`), each task's result per host, output, diffs
and the recap. A skipped result is not one of them: it says nothing was done, nearly half
of all results were, and the run waited for each to be stored; the recap counts them. Nobody has to copy terminal output to show what a run did, and the
history stays. `ansible.cfg` loads `plugins/callback/ara_default.py`: ARA's own callback,
with the names and paths it sends kept within the 255 characters the server stores (it
refused a longer one, and the run went unrecorded). The records live in `~/.ara/server`
(owner-only), one database per operator. Where the server is installed, that path is a
link to `/var/lib/deepops-ara-<user>` on the deploy host's own disk: a home is shared
storage (an NFS mount, or disks every user's jobs read), and there a checkpoint of the
database once waited behind users' reads until results went unrecorded (2026-11-29). The
server's unit makes the link before every start, while nothing records: an existing
database is copied there (sqlite's online backup) and the old directory kept aside as
`~/.ara/server.moved-<time>`. The unit is ready only once gunicorn says so (`Type=notify`),
so a restart never leaves a run recording into a server still starting. Each playbook records only the warnings
shown while it ran, also when one command runs several. Ad-hoc commands are recorded too
(`bin_ansible_callbacks` in `ansible.cfg`), listed as `Ad-Hoc: <module>: <arguments>`,
shortened when long; the whole command stays in the run's arguments.

Recording goes through ARA's API server on the deepops host whenever the operator's own
one answers (`roles/ara_server`): a gunicorn service per operator, run as them over
their own `~/.ara/server`. `playbooks/utilities/ara-server.yml` (run through `uv run`,
which names the repository's uv) makes one for every administrator of the host, the
members of `deepops_admin_group`, at once; run it again when one joins. The server runs from a root-owned
environment under `/opt/deepops/ara`, never from a home, where SELinux lets systemd run
nothing and which may be an NFS mount: ARA and gunicorn at the versions `uv.lock` pins,
each dependency at its locked version and hash, on the interpreter its `requires-python`
names. Each build is a directory named by what went into it, so a changed pin builds a new
one beside the old, the unit moves to it, and a build no operator's unit runs is removed. It
listens on a unix socket in `/run/deepops-ara-<user>/` (0700, theirs alone), never on
a TCP port, which every account of a shared login node could read, write and take over;
a run uses only a socket owned by the person running it. One request's timeouts nest, so
a slow request is answered rather than dropped: sqlite's wait for its lock, then the
worker's, then the recorder's (`WORKER_TIMEOUT` and `RECORDER_TIMEOUT` in
`scripts/deepops/ara_server.py`); a test keeps the order. Its web view is reached from
your own machine through SSH, which forwards a local port to the socket:
`ssh -L 8000:/run/deepops-ara-<user>/ara.sock <deepops host>`, then
`http://127.0.0.1:8000` there. ARA's offline client, which starts its database
layer for every request, cost about 4 s a task (an 8-task play: 40 s offline, 7 s
through the server). With no server answering the run records offline, as before.

```bash
uv run ara playbook list                                  # runs, newest first
uv run ara result list --playbook <id> --status failed    # what failed
uv run ara result list --playbook <id> --changed          # what changed
uv run ara result show <id> --with-content                # one result: output, diff
uv run ara playbook list --label warnings                 # runs that showed a warning
uv run ara record list --playbook <id>                    # its warnings and deprecations
uv run ara task list --playbook <id> -c name -c warnings  # those a task result carried
uv run ansible-playbook -K playbooks/utilities/ara-server.yml  # the API server (your own, on a unix socket)
uv run ara playbook prune --days 365 --confirm            # drop old runs
```

Values a task marks `no_log` are recorded as censored and extra vars not at all; host
facts are kept with the run. Test playbooks (`scripts/check.sh`,
`scripts/deepops/molecule.py`) leave no record: they point `ANSIBLE_CALLBACK_PLUGINS`
at an empty directory.

### Where a deploy's time goes

Measured in December 2026 with ansible-core 2.22 on 32 made-up hosts (containers) that already had everything, and 48
cores for the controller; a deploy that changes little waits for the same things. `cluster-tools.yml` took 94 s:

| Tasks | Number | Seconds | A task |
|---|---|---|---|
| skipped on every host | 119 | 29 | 0.24 s |
| that ask no host (`set_fact`, `assert`, an include) | 36 | 18 | 0.5 s |
| that a host answers | 58 | 47 | 0.8 s |

- **One process does the work the others wait for.** The controller goes through the hosts one after the other: it puts
  a host's variables together, forks a process for the task, and takes its answer. A fork costs it some 5 ms (counted
  over 1950 of a trial playbook), most of it its own memory, which it has to copy again wherever it writes after it. The
  forked processes run side by side, the hosts too. On a real cluster, 97 playbooks previewed on 30 hosts in 100 minutes
  (with the comparison below on, which forks no more), the controller and its processes spent 69 minutes of system time.
- **So a task costs by its number of hosts**, whether it does anything or not: fewer tasks help, and an include around
  many that are skipped together.
- **A playbook that is behind for nothing costs as much as one that changes every host.** What counts as behind is what
  the files mean ([Component state](component-state.md)), and `land.py` says when a change puts many behind.

**What was tried and is not here.** Measured on real playbooks or replayed over 400 commits, but where it says otherwise:

- *Playbooks spared by their preview*, eight previews side by side: a third of a deploy's time at the very best, for a
  second way in which a host counts as current.
- *One `ansible-playbook` run for all playbooks*, so that facts are gathered once: 1237 s for 53 playbooks, against some
  1430 s apart. Facts were never the dear part.
- *Playbooks side by side on hosts they do not share*: 80 steps in place of 87, as most playbooks go to every host.
- *The widest shared files split by what their callers use*: 5 to 9 % fewer playbook runs for `systemd_unit`, next to
  nothing for the others.
- *A task's `when` looked at before the fork*, by the controller: 5 %, for one more part of ansible-core to follow. A
  dear condition even costs more there, one host after the other.
- *Python's garbage collector* stopped, or its memory frozen, before a fork: nothing (on a trial playbook alone).
- *Filters loaded before the first fork*: nothing. A real playbook has them loaded by then.
- *Joining the tasks that are skipped most* (`component_record`, `cluster_tools_lib`): under 4 % if all of them went.

Measure a change of this kind on real playbooks, by the time that passes, twice. A playbook made for the purpose misled
twice: it used no filter, and it mentioned one dear setting in every task.

### What a task costs the controller

A task that does nothing on a host still costs the controller its variables, and over
many hosts that is most of what a deploy that changes little waits for. What made
it dear, with the guard each has:

- **A setting is worked out again at every mention.** Ansible keeps no answer between
  two mentions of a variable, nor between tasks. A setting whose expression walks every
  host is paid for each time something that contains it is named. Have the filter answer
  in one pass over the hosts (`component_hosts` in `plugins/filter/components.py`), or
  settle the value once in a task. `tests/setting-cost` counts what one mention of each
  role setting of the Slurm deploy reads and refuses a dear one;
  `SETTING_COST_SAY=1` prints the dearest.
- **A role's settings are put together for each host of each task**, once for every way
  its dependencies lead to a role. A role of settings that names another one is paid for
  many times by every role above both, so the largest, `deploy_defaults`, is not named by
  a role that only holds settings: what uses such a role names it, a role in its
  `meta/main.yml`, a play in its `roles:`. `tests/role-dependencies` holds both sides of
  that, and refuses a role whose dependencies lead to its settings by too many ways.
- **Each role behind a role is a pass over every host**, once for every way to it, also
  when it only holds settings: Ansible marks its end for one host after the other. A role
  names a dependency that another of its dependencies brings in a comment
  (`# deepops_paths, through prometheus_paths: deepops_state_dir`), and one that many tasks
  include (`component_record`) as few as it can. A default read of a role that is reached by
  no dependency any more is refused (`scripts/validation/tests/test_shared_role_defaults.py`).
- **A block's tasks are skipped one by one**, each on every host, at the price of a light
  task. A guard over many tasks is therefore an `include_tasks` under the same `when`,
  which is one skip; `tests/skipped-blocks` refuses a large guarded block.
- **A loop of includes is paid once an item**, every task of it on every host. What a role
  does to a list of files is one task whose module takes the list and writes what differs:
  `cluster_commands` (a role's commands and their place in the record), `recorded_files`.
- **Every fact of a host is copied again for each task on it.** So no play gathers every
  package or unit as facts: `installed` (`plugins/action`) answers for the ones asked, as a
  result. What no task reads of the gathered facts stays out of them
  (`plugins/cache/inventory_facts.py`, `slim`).

**Facts are whole, or the host is refused.** Ansible's setup module catches an error of one of its
collectors and succeeds without that part: an interface that goes away while it is read, as a
container's does when it stops, took every network fact of the host with it. `gather_facts`
(`plugins/action`), which Ansible finds before its own for every play, and `read_facts` read again where a
collector said an error, three times. A host that still lacks a part whose absence no role would notice
(`NEEDED`, `plugins/module_utils/deepops_facts.py`) is refused with the collector's words; without
another part it goes on with a warning. A task that wants the facts again says `gather_facts:`.

**What ansible-core would put together again and again.** `scripts/deepops/kept_variables.py`, applied by the fact
cache `ansible.cfg` names, keeps a role's defaults and vars once they are put together, copies a host's facts once for each time they are set, and leaves the magic variable
`vars` empty, a stamped second copy of every variable of the host. Six playbooks with nothing to do on 32 hosts took
398 s before and 299 s with it. It holds for one version of ansible-core and for the text of the functions it stands
on: with any other, Ansible works its variables out by itself and says so in one line. Whoever moves the pin reads those functions
again (`READ`). Nothing may read `vars` (`tests/kept-variables`, and `config_lint.py magic-vars` for a site's
config); a variable by a name worked out is `lookup('vars', NAME)`. For one run:

```bash
DEEPOPS_KEPT_VARIABLES=off ansible-playbook ...              # ansible-core's own way
DEEPOPS_KEPT_VARIABLES=compare ansible-playbook --check ...  # both ways; stops at the first variable that differs
```

A comparison names the variable, the host and the task, never the value, and says at its end how many answers it
compared.

What every play pays is kept as cheap: a host's platform is judged once in a run
([Platforms](platforms.md#what-a-deploy-does-on-a-platform)), and how the roles depend on
one another, which a play's record needs, is read once for a state of the checkouts
(`role_records` in `scripts/deepops/component_source.py`).

## Ansible Usage

_Create server inventory_

```bash
# scripts/setup.sh started config/ from config.example: the inventory and its
# variables (docs/deepops/configuration.md)

# Review and edit the inventory file to set IPs/hostnames for servers
cat config/inventory

# Review and edit configuration under config/group_vars/*.yml
cat config/group_vars/all.yml
cat config/group_vars/slurm-cluster.yml
```

After creating an inventory file all `ansible` and `ansible-playbook` commands must be run in the `./deepops` directory or the inventory file must be provided with the `-i` flag (`-i config/inventory`).

_Run Commands_

To run arbitrary commands in parallel across nodes in the cluster, you can use ansible and the groups or hosts defined in the inventory file, for example:

```bash
# ansible <host-group> -a hostname
ansible all -a hostname
```

_Run Playbooks_

To run playbooks, use the `ansible-playbook` command:

```bash
# If sudo requires a password, add the -K flag

# ansible-playbook <host-group> playbooks/<playbook>.yml
ansible-playbook -l k8s_cluster,localhost -b playbooks/k8s-cluster.yml
```

### Useful commands

_Debugging_

Show host vars: `ansible all -m debug -a 'var=hostvars'`

## Ansible Troubleshooting

_SSH Connection_

Ansible is configured by default in DeepOps to use SSH multiplexing to speed up connections. If a target system changes and you have a persistent connection (`ControlPersist` is set to 5m in `ansible.cfg`), you may need to clean up the control socket to prevent connection errors:

```bash
find ~/.ssh -type s -delete
```

A module's shell on the host reads none of the login's startup files (`SHLVL` in
`ssh_args`, which `roles/sshd` accepts): they took most of the time a module did. A task
that runs without `become` so has no default modules and nothing of `~/.bashrc`; one that
needs them runs `bash -lc`. A host `playbooks/generic/sshd.yml` has not reached since, or an
account whose shell is not bash, reads them as before and is only slower.

_Facts of hosts outside the run_

Every run reads its own hosts' facts, once (about 3 s for nine hosts). Between runs only what a run needs of hosts it does not contact is kept, for 24 hours in `~/.cache/deepops/ansible-facts` (`plugins/cache/inventory_facts.py`): a host's names, system and addresses, what its hardware measures, and the record of its last deploy. A run limited with `-l` and the previews that contact no host read those.

After an address or the hardware of a host changed, include it in the next run, or add `--flush-cache` to drop what is kept. A run given another inventory with `-i` than the configured one keeps and reads none of it.

## Reference Documentation

Inventory reference: https://docs.ansible.com/ansible/latest/user_guide/intro_inventory.html

Variable configuration reference: https://docs.ansible.com/ansible/latest/user_guide/playbooks_variables.html
