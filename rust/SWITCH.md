# The switch: a host moves program by program, and back within seconds

After the shadow ([SHADOW.md](SHADOW.md)) a program is ready to be live in Rust. This page says how
one host takes one program over, how it goes back, how a deploy and a node image carry that, what
watches the first days, and which program goes when.

What is here: the launcher (`roles/cluster_tools_lib/templates/command.j2`), the command
`cluster-tools-side` (`files/side.py`), `release.py rust`, the tasks of a deploy
(`tasks/release.yml`, `tasks/side.yml`), the units, the alerts, and the job that builds and judges
(`rust/tools/release_build.py`). With an empty list, which is the default, a host has the launcher, which
does what it did before, and the binary beside the package, which nothing runs.

**The first condition.** No program goes over on any host before the molecule scenario
`cluster_tools_lib/side` has passed with a real systemd: it is what shows that a failing unit takes its
program back. It passed on 2026-12-27 on each platform (Ubuntu 24.04 and 26.04, Rocky Linux 9 and
10), and passes again before a change of the way over goes to a host.

## One host, one program

Two files say which side runs, in `/etc/cluster-tools/rust`:

| File | Put there by | Says |
|---|---|---|
| `PROGRAM` | a deploy | the Rust is wanted |
| `PROGRAM.held` | a person, the config, or the program's own failure | not to run it; it has the reason and the time |

The launcher of every command looks at both each time it starts. Where the Rust is wanted, not held
back, and the live release has it for this program, it becomes the binary (`exec`: the same
process, so systemd, Slurm and a shell see one program and its exit status). In every other case
the Python below runs, as before. If the binary cannot be started the launcher says so and runs
the Python.

Both sides read the same config and the same state and write the same files, which is what the
judge compares, so nothing is converted in either direction.

    cluster-tools-side status                 which side each program is on, and why
    cluster-tools-side back PROGRAM WHY       the Python, at once
    cluster-tools-side again PROGRAM          the Rust again

(In `/usr/local/sbin`, which sudo's own path on Rocky Linux does not have: name it whole there.)

`back` writes one file and asks the launcher which side it would run now. The next start is on the
Python: for a timer's program that is its next run, for a person's command the next call. A service
that runs all the time is restarted onto the other side. A timer's run that is under way is let
end, since a program that acts and is stopped halfway leaves half; to end one that hangs, stop its
unit.

**The way back is tried first.** Before a program stays on the Rust, `cluster-tools-side apply`
holds it back, lets it go, holds it back and lets it go again, and asks each of its launchers every
time. A launcher that does not follow (one an older deploy wrote reads no file) leaves the program
on the Python, and the deploy fails with its name. It is tried again when a launcher's text
changes. This tries the choice of the side, not the program: nothing of the program runs.

**To try one by hand** there is `CLUSTER_TOOLS_SIDE=rust COMMAND`, on a host that has the binary,
and `python` for the other way round. It needs no file and changes nothing for anybody else. A
service's environment is its unit's and sudo drops the variable, so it does not reach what root
runs unless root sets it; a person can choose only between two programs that do the same.

**What it costs.** The interpreter still starts, to read two files and hand over: about 10 ms a
start, measured on one compute node. For what a timer starts that is nothing; for what runs at each
login see "Commands of a login" below.

## One release has both sides

    /usr/local/lib/cluster-tools/releases/HASH/cluster_tools/     the Python
    /usr/local/lib/cluster-tools/releases/HASH/cluster-tools      the Rust judged against it
    /usr/local/lib/cluster-tools/releases/HASH/rust/PROGRAM       a link to it: this one was equal
    /usr/local/lib/cluster-tools/cluster_tools -> releases/HASH/cluster_tools

`HASH` is the Python's content, and `cluster-tools --version` says which `HASH` the binary was
judged against. `release.py rust` refuses any other. The launcher finds `rust/PROGRAM` through the
live link, so the one atomic switch of a release moves both sides, a rollback takes both back, and
a host never runs a Rust and a Python of different versions. A program the judge has no cases for has
no link and runs in Python.

**The binary belongs to the release.** The push that changes the Python (or the Rust) starts a job
that builds the binary and judges it: `scripts/push.sh` calls `release_build.py pushed`, which does
nothing until the clone says once where and how:

    git config deepops.rustBuilds DIR
    git config deepops.rustBuildJob "sbatch -c 16 -t 1:30:00 --wrap"

The job works in a clone of its own. It builds the binary and writes `DIR/HASH/cluster-tools` and
`judged.json`: the digest, the programs that are judged at this commit, and of every other one what put it
behind. That takes some minutes. Then it judges what is not judged as it is now (`rust/tools/check.sh
judge`), a quarter of an hour where much is open, which leaves a record in the clone
(`rust/tools/judged.py`), and writes `judged.json` anew where that added a program. **A program runs in Rust
only as it was judged**: with its Python, every module that can load, its Rust and its cases. A commit that
moves the Python of three programs puts these three behind and no other, until their port is judged; a
difference found in one holds back that one and what uses it. A case with a filesystem that answers nothing
is not run on a node: `left_out` of `judged.json` says of how many cases a program was not judged, which
only `judge.py run --dead` in a virtual machine shows. A push that changes neither the Python, the Rust nor
what judges them starts nothing, and a delivery that a later push has overtaken ends by itself.

The deploy takes the binary with the package (`cluster_tools_lib_rust_builds: DIR`), gives the host the
Rust of the programs named in it, and says of each listed one that is behind which commit moved it. One
that comes before the job is through finds no binary, and the host runs that release's Python until the
next deploy: never a Rust that lacks a fix. After a day `ClusterToolsRustNotJudged` says so.

## A deploy

    cluster_tools_lib_rust_programs: [neighbour_metrics, ...]   # per host, group or site
    cluster_tools_lib_rust_held: {sq: the reason}               # of those, not now

1. The release is built, unpacked and checked as now (`tasks/release.yml`).
2. The binary judged against it is compared by its SHA-256 and copied beside the package, and
   `release.py rust` makes a link for each judged program.
3. The release goes live by the one switch.
4. Last, when every role has written its commands (`tasks/side.yml`, in the package's playbook and
   at the end of a site deploy): `cluster-tools-side apply`. It takes over what is new in the list,
   takes back what left it, writes `OnFailure=` for the units of the listed programs and a drop-in
   by which `cluster-tools-side.timer` names them (systemd forgets when a unit ran that nothing
   loaded names, and the verdict on a failure is read from that), and says what is held back and
   what has no judged binary. A program the host has no command for is passed
   over, as one list serves many hosts; a name the binary does not have fails the deploy.

`--check` runs `cluster-tools-side apply --check` with the new list and shows what would change. A
playbook of one role does not run step 4: a command it brings to a host for the first time starts
on the Python and goes over with the next run of `playbooks/slurm-cluster/cluster-tools.yml`.

The first step on a cluster is a whole deploy with an empty list: it brings the new launcher to
every command and the binary beside the package, where it lies ready. The Python does all the work.

## A hold stays

| Held by | Over a deploy | Over a reboot | In a node image |
|---|---|---|---|
| a person, `cluster-tools-side back` | stays | stays, where the host has a disk | not: the node has its files from the image at each boot |
| the config, `cluster_tools_lib_rust_held` | stays while it is there | stays | stays, once the image is built |
| its own failure | stays until `again` | as a person's | as a person's |

A hold a person made on a node that boots from an image is gone at its next boot, and a reboot is
just what follows trouble. `back` says so at once and `ClusterToolsHoldForgotten` after some minutes,
until the config has the hold too: that is the one place both the nodes and the image read. An image is
built by the same roles in a chroot, and `apply` needs no running systemd there.
`ClusterToolsHeldBack` reminds of every other hold.

The node cannot remember it by itself. `roles/textfile_keep` puts files back at boot from
`/var/lib/deepops`, which on such a node is in memory as the rest of its root is. A disk of its own,
where it has one, serves one use (docs/deepops/local-disks.md): job directories, which are cleared, or
people's temporary files; and a node without one would forget all the same. So the way is the config.

## Component records

`cluster_tools_side` claims the command, its config, its units, the directory and each
drop-in, so neither the hand-change report nor `stale_files` counts them; with an empty list all of
it is removed and the claim is empty. The binary is below the library's directory, which the
library's claim has already. The settings are values the role's own code reads, so they are in its
source digest (docs/deepops/component-state.md): a host whose list is behind the config is named,
and `deploy.py` runs the playbook. A hold of a person's is no part of the record: it is a state of
the host, with a series and an alert of its own.

## What watches the first days

**A failure.** `OnFailure=` of the unit runs `cluster-tools-side failed UNIT`:

| The program | What happens | Whose fault |
|---|---|---|
| measures, or sets what the host is declared to have (`REPEATABLE` in `side.py`) | it goes back and its unit is started once more at once, on the Python | the Rust's, if that comes through |
| acts on people, jobs, files or messages, and every program not in that list | it goes back and nothing is started: it may have failed in the middle of an act. Its timer's next turn runs the Python | that run says it |
| acts and runs all the time (`alert_notices`) | it goes back and is started on the Python: it has no next turn | the Rust's, once it stayed up for 5 minutes |

Where the Python fails too, neither side is blamed: the program is on the Rust again, and
`ClusterToolsInputFault` says that the fault is in what both were given. `ClusterToolsRustFailed` is
the alert for the other two. A unit that systemd starts again by itself (`Restart=`) fails, and
goes back, only after its last attempt.

**Run time.** `cluster_tools_run_seconds` has the Python's last run before the switch and the
Rust's last one; `ClusterToolsRustSlow` tells of more than twice as long and 5 s more, for an hour.
No way back by itself: a slow run is no wrong one.

**Wrong answers: the shadow in reverse.** The Rust is live and acts; once a day for the first two
days on a host `rust/tools/shadow.py run PROGRAM` runs both in the box on the same moment. The tool
is the same as before the switch: it asks the launcher for the Python by the variable (without that
it would compare the Rust to itself, which `test_side.py` holds), and the live side has no part in
it. An administrator starts it, as every shadow run. The programs the shadow cannot run have only
their exit status and what people read; this is why they go late.

**A person's command** (`sq`) and what Slurm starts (`job_notice`) have no unit, so nothing takes
them back by itself. Administrators use them by the variable for some days first.

## The order

**Where.** Each program goes over in four steps, and the next one comes only if in the days of the
last one it was not held back, failed on no host, and the shadow in reverse found nothing:

| Step | Days | And at least |
|---|---|---|
| one host, whose loss costs least; never a login node or a controller first, but for a program that runs there alone | 2 | 3 runs by its timer |
| every host of its kind | 5 | |
| the whole cluster | 14 | one deploy of the package and one reboot of a host |
| the other clusters, one after the other, each with one host first | 2 and 14 each | |

The days alone would pass a program that runs once a day after two runs; so the runs count too.

A program that has its unit on the controller alone has no lesser host to begin on. For the first group
that is so on the clusters seen so far (`journald`, `log_search`, `pin_watch`, `raid_metrics`,
`tls_expiry`; `neighbour_metrics` runs nowhere there). In place of the first host it has a day of
shadows on the controller, some hours apart, all "same", before it goes over there.

**Read from Prometheus.** Hosts run their shadows by themselves ([SHADOW.md](SHADOW.md), "By itself, on a
timer"). A program is ready for its first step when it was "same" on a host of the kind it starts on for a
day, and differed nowhere. For each program as it is judged now:

    count by (program, mark) (cluster_tools_shadow_same_days > 0)       same on N hosts
    sum by (program, mark) (cluster_tools_shadow_rounds)                over M rounds
    max by (program, mark) (cluster_tools_shadow_same_days)             D days, on the host with most
    sum by (program, mark) (cluster_tools_shadow_differed)              0, or it does not go

The groups below say what a fault would cost, and so stay the order; which program of a group goes first is
the one with the most hosts and days. A program that no timer can show has its reason and what its turn
stands on in the same section of SHADOW.md; `tls_expiry` has its own below.

**Which.** By what a fault would cost, and by whether it would show. A group starts when the one
before it has finished its 5 days on a kind of host.

| Group | Programs | A fault costs |
|---|---|---|
| 1. Reads one thing, writes a metric | `neighbour_metrics`, `journald`, `log_search`, `tls_expiry`, `pin_watch`, `raid_metrics` | a gap in a graph or a false alert; the next run mends it |
| 2. Measures much, many readers | `host_drift`, `metrics`, `io_usage`, `fs_usage`, `nfsd_usage`, `bmc_reachability` | wrong usage in reports and accounts, which stay in the history; load on the host |
| 3. Prints for a person | `sq`, `gres_topology`, `container_conf`, then `cpus` | a wrong answer in front of everybody; `cpus` sets the thread counts of every job |
| 4. Sets what it declares, and would set it again | `power_policy`, `raid_policy`, `io_fairness`, `login_reserve`, `service_budget`, `units_kept` | a host slower or with a wrong limit until it is set again |
| 5. Speaks to people | `job_notice`, `alert_notices`, `alert_acknowledged`, `slack_apps`, `bot_serve` | a message lost, doubled or to the wrong person: it cannot be taken back, and a lost alert does not show |
| 6. Ends, moves or removes; one program at a time, those with a mode on `report` first | `host_evidence`, `egress_metrics`, `disk_quota`, `container_gc`, `package_copies`, `scratch_space`, `home_links`, `shared_data`, `private_dirs`, `dcgm_diag`, `user_path_check` | a person's process or files |
| never by the switch | `people_renumber`, `move_to_owners` | they run once, by hand, with their `plan` read first |

The programs ported since this table was drawn up join by the same rule: `energy_ledger`, `slurm_backup`,
`slurm_share` and `status_mail` with 2 or 5, `record_archive` and `package_mirror` with 6, and at
the very end those that act on jobs, nodes or logins: `usage_report`, `node_recovery`,
`rolling_updates`, `maintenance_window`, `failover_lease`, `bans`, `submit_holds`.

## What the shadows have shown

The evidence each program's turn stands on: a program starts its first step only with "same" here from
a host of the kind it starts on. Later shadows are added as rows, with the release of the Python and
the commit of the binary; a verdict stands for its release alone, and for a later one as far as the
program's Python and Rust are the same. No name of a host stands here.

**Release `0178856523700863`, binary `2b2de6223`, 2026-12-26 at 16:37**, the same cluster, each program as
a unit, up to 5 rounds, by an administrator. The numbers are lines compared; nothing was refused and
nothing left on a host:

| Program | Compute node with jobs | Second login node | Controller |
|---|---|---|---|
| `egress_metrics` | same, 131 | same, 35 | same, 35 |
| `io_usage` | same, 79 | same, 99 | same, 79 |
| `host_drift` | same, 426 | same, 393 | same, 765 |
| `host_evidence` | same, 31, 3 rounds | same, 51, 3 rounds, no lean | same, 20 |
| `container_gc` | same, 33 | same, 23 | same, 23 |
| `power_policy` | same, 2 | no card: nothing compared | - |
| `journald` | - | - | same, 9 |
| `metrics` | - | - | same, 201 |
| `disk_quota`, its metrics | - | - | same, 3,512 |
| `raid_metrics` | - | - | same, 65 |
| `raid_policy` | - | - | same, 7 |

**Release `e1ff7c4c4a45d2c8`, binary `8d61b01b2`, 2026-12-26**, one cluster, each host once, by an
administrator:

| Program | Compute node, idle | Compute node, two jobs | Login node, 43 people | Controller |
|---|---|---|---|---|
| `egress_metrics` | same | same | same | same |
| `io_usage` | same | same | same | same |
| `host_drift` | same, also with `--forget` | - | same | same |
| `host_evidence` | same | same | same, see below | same |
| `container_gc` | same | - | same | same |
| `power_policy` | same | same | no card | no card |
| `journald` | - | - | - | same |
| `metrics` | - | - | - | same |
| `disk_quota`, its metrics | - | - | - | same |
| `tls_expiry` | - | - | - | none declared: nothing compared |
| `raid_metrics`, `raid_policy` | - | - | - | same |

`-`: no verdict from that host. Without one from any host, and so without evidence:

| Program | Why |
|---|---|
| `neighbour_metrics`, `package_copies`, `log_search`, `scratch_space`, `home_links`, `io_fairness` | no unit on this cluster's hosts asked: the controller, one login node, compute nodes |
| `pin_watch` | its shadow says "same", but the box has no network: both sides fail alike. The judge has servers that answer; its first live run is the rest |
| `tls_expiry` | with no certificate declared on a host it writes an empty file, live as in the shadow, so there is nothing to compare. It stands on the judge alone there, whose cases have certificates; a host that declares one shows it |

`host_evidence` among 43 people needed 3 rounds: 40 of its figures moved by themselves, and over the
rounds the Rust's lay above both Pythons 21 times, between them 84 times and below them 15 times, with
no series leaning to one side. An earlier form of the tool had told it as "differs", as it took a
figure outside the two Pythons for a difference.

In time the Rust took between a third of what the Python takes and nearly as long (`host_evidence` on
the login node watches for 10 s in both): `container_gc` 0.06 s for 0.16,
`metrics` 0.27 for 0.42, `disk_quota` 0.67 for 0.77, `host_drift` 1.20 for 1.63 on the controller.

What no shadow shows, and the first live run of each has to: an end, a removal or a setting carried
out; what a server answers (`pin_watch`, a tailscaled, dockerd); the kernel stacks in
`host_evidence`; and every program without a way to run in the box, which `shadow.py plan` names with
what shows it instead.

## When a program's Python goes

Two of everything is for the way over, not for good, but for the two programs that say what is
charged ([below](#the-bill-and-the-energy-ledger-stay-in-both)). Any other program loses its Python when it has been on
the Rust for **30 days on every host of every cluster** that runs it, without a hold and without
`ClusterToolsRustFailed`, and over at least one release of the package in that time. Prometheus
says it: `cluster_tools_rust` was 1 throughout on every host that has it. Then, in one commit a
program:

1. **The judge's cases stay as its tests.** `judge.py record PROGRAM` (to be written with the first
   one) writes what the Python answers to each case, with the masks, into
   `rust/judge/expected/PROGRAM`; from then on the judge compares the Rust to that. A change of
   behaviour is then a change of that file, read in the review like any other. The breaks (`prove`)
   break the Python and go with it.
2. **The module goes** from `cluster_tools`, with the tests that call it from inside; the ones that
   call the command stay and run the binary. A module other Python still imports (the bot, a
   program not yet over) stays until the last of them is gone: `tool_modules.py` names them. Its
   Rust twin is judged by the probe until then.
3. **The command becomes the binary's**: no launcher, a link to the live release's `rust/PROGRAM`,
   and the binary finds the program by the name it was called by (to be written then too). The
   10 ms go with the launcher.
4. **A deploy needs the binary** from then on. A release without it is refused before it goes live,
   as there is nothing to fall back to; the way back is the release before it.

Findings are fixed in the Rust alone from that commit on. Until then a fix goes into both: the
Python first, as the judge takes it for the truth.

**Open, and not needed before that day**: `judge.py record`, and the binary that finds its program by
the name it was called by. The first program can come to this 30 days after its last cluster at the
earliest.

### The bill and the energy ledger stay in both

`usage_bill.py` and `energy_ledger.py` are kept for good, beside the Rust and beside whatever scripts a
site billed by before them. What a lab is charged can then be worked out anew by a second program, years
later too, and shown to come to the same. For these two the four steps above are never taken:

- They stay in `cluster_tools` with every module they import (`accounting`, `xlsx`, `mail` and the shared
  ones among them) and with their tests, whatever else of the package has gone. `usage_bill` is called by
  `usage_report --bill` alone: where that program's Python goes, the commit gives the bill a command of
  its own first.
- The judge goes on running both sides on their cases, breaks included; nothing is recorded in the
  Python's place.
- A change of what is counted, and a fault found, goes into both in one change, the Python first.

## Commands of a login, last

What runs at each login (`ssh_rate`, `usage actions --brief`) is in no group above: it goes last. The
proposal:

- They go over by the launcher everybody has. It costs a login the 10 ms and the binary's own start.
- When their Python goes (above), the command is the link, and the interpreter is out of the login.
- Should the 10 ms count before that: a launcher in `sh` with the same two files, which took about
  3 ms on the same node, and which hands over to the Python launcher beside it in every other case. It
  is a second launcher to keep in step with the first, so only for these, and only once a login has
  been measured to be slower for it.

## What could still go wrong

- **The way back depends on the Python being there.** It is the same release's, which is checked and
  compiled at each deploy. A host without a working `/usr/bin/python3` runs neither side: the
  launcher is Python too. That is as it is today.
- **State written by a faulty Rust stays.** `back` changes who writes next, not what was written.
  For the programs with state (`state`, `history` in their configs) copy the state before the
  switch, and look at it before the Python goes on from it.
- **A failure that is not of the port**, gone by the Python's run (a server that was away for a
  minute), blames the Rust wrongly. That is the safe side, and `again` is one command.
- **An exit status of 0 and a wrong answer** is seen by the shadow alone.
- **A program that acts and failed** is off for one turn of its timer, a day for some. That is the
  price of never starting an act twice.

## What has been tried

`tests/cluster-tools-lib/test_side.py` and `test_release_build.py`: the launcher, the command and
the release tool themselves, with stand-ins for the binary, the judge and systemctl. The molecule
scenario `cluster_tools_lib/side` is for the same with systemd: a unit whose Rust fails, its next
turn on the Python, the verdict, and a deploy over a person's hold. It has passed on every platform
(the first condition, above). Its plays have run too, with a stand-in for systemctl, in a mount namespace with every directory they write in memory:
the program went over, an empty list took everything away again, and a second run of that changed
nothing.

The job after a push has run once as a push would start it, on 05e2eaca6: in 21 minutes on 48 CPUs it
judged the commit whole (19,994 cases and 110 functions, no difference), built the binary with 61
programs, put it where a deploy takes it from and left its record in the clone it came from. Asked
again for the same commit it starts nothing. No deploy has taken a binary from there yet.
