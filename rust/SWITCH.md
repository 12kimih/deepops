# The switch: a host moves program by program, and back within seconds

After the shadow ([SHADOW.md](SHADOW.md)) a program is ready to be live in Rust. This page says how
one host takes one program over, how it goes back, how a deploy and a node image carry that, what
watches the first days, and which program goes when.

What is here and tested: the launcher (`roles/cluster_tools_lib/templates/command.j2`), the tool
(`files/side.py`), and `release.py rust`, which puts the binary beside the package. With no file
and no binary on a host the launcher does what it did before. What is still to be written is at the
end; until then no deploy moves a program.

## One host, one program

Two files say which side runs, in `/etc/cluster-tools/rust`:

| File | Put there by | Says |
|---|---|---|
| `PROGRAM` | a deploy | the Rust is wanted |
| `PROGRAM.held` | a person, or the program's own failure | not to run it; it has the reason and the time |

The launcher of every command looks at both each time it starts. Where the Rust is wanted, not held
back, and the live release has a binary, it becomes the binary (`exec`: the same process, so
systemd, Slurm and a shell see one program and its exit status). In every other case the Python
below runs, as before. If the binary cannot be started the launcher says so and runs the Python.

Both sides read the same config and the same state and write the same files, which is what the
judge compares, so nothing is converted in either direction.

    side.py status                 which side each program is on, and why
    side.py back PROGRAM WHY       the Python, at once
    side.py again PROGRAM          the Rust again

`back` writes one file and asks the launcher which side it would run now. The next start is on the
Python: for a timer's program that is its next run, for a person's command the next call. A service
that runs all the time is restarted onto the other side. A timer's run that is under way is let
end, since a program that acts and is stopped halfway leaves half; to end one that hangs, stop its
unit.

**The way back is tried first.** Before a program stays on the Rust, `side.py set` holds it back,
lets it go, holds it back and lets it go again, and asks each of its launchers every time. A
launcher that does not follow (one an older deploy wrote reads no file) leaves the program on the
Python, and the deploy fails with its name. This tries the choice of the side, not the program:
nothing of the program runs.

**To try one by hand** there is `CLUSTER_TOOLS_SIDE=rust COMMAND`, on a host that has the binary,
and `python` for the other way round. It needs no file and changes nothing for anybody else. A
service's environment is its unit's and sudo drops the variable, so it does not reach what root
runs unless root sets it; a person can choose only between two programs that do the same.

**What it costs.** The interpreter still starts, to read two files and hand over: about 10 ms a
start, measured on one compute node, against 3 ms if the launcher were a shell script. A shell
script would need the Python's launcher as a second file, so there would be two files to keep in
step; the 7 ms are worth it while both sides are there. When a program's Python goes, its command
becomes a link or a two-line script and the 10 ms go with it.

## One release has both sides

The binary lies in the release's directory beside the package:

    /usr/local/lib/cluster-tools/releases/HASH/cluster_tools/     the Python
    /usr/local/lib/cluster-tools/releases/HASH/cluster-tools      the Rust judged against it
    /usr/local/lib/cluster-tools/cluster_tools -> releases/HASH/cluster_tools

`HASH` is the Python's content, and `cluster-tools --version` says which `HASH` the binary was
judged against. `release.py rust` refuses any other. The launcher finds the binary through the live
link, so the one atomic switch of a release moves both sides, a rollback takes both back, and a
host never runs a Rust and a Python of different versions.

So a deploy of a changed Python, before its binary exists, puts every program of the host on the
Python until the binary comes. That is meant: the alternative is a Rust that lacks a fix the
Python has. It also has a price: while both sides live, each change of the Python wants the judge
and a build before the hosts are back on the Rust. Changes of the package should then come in
batches, and a program that has been live long enough should lose its Python soon.

## A deploy

Two settings, both of the role `cluster_tools_lib`:

    cluster_tools_lib_rust: {path: ..., sha256: ..., python: HASH}   # what release_build.py prints
    cluster_tools_lib_rust_programs: [neighbour_metrics, ...]        # per host, group or site

1. The release is built, unpacked and checked as now.
2. Where `python` is this release, the binary is copied, its SHA-256 compared and `release.py rust`
   run, before the release goes live. Where it is another, the deploy says so and goes on without.
3. The release goes live by the one switch.
4. At the end of the play, once every role has written its launchers: `side.py set PROGRAM...` with
   the host's list. It takes over what is new in the list, takes back what left it, and leaves
   alone what is held back, which it names. A program the host has no command for is skipped, as
   one list serves many hosts; one the binary does not have fails the deploy.

The first step on a cluster is a whole deploy with an empty list: it brings the new launcher to
every command, and nothing else changes.

`--check` prints what `set` would change (to be written: `set --check`).

## A node image

An image is built by the same roles in a chroot, so it carries the release with both sides and the
files of its list. `side.py` needs no running systemd for `set`: without one it knows no unit, so
the run times of the Python are missing, and nothing is restarted.

What `back` does on a node is gone at its next boot, when the node is again as its image has it.
`side.py back` says so there. For good, take the program off the list and build the image. If a
program went back by itself, the same failure sends it back again after the boot. A cluster of
image nodes starts with one node outside the image: `side.py set` on it by hand, then the image.

## Component records

- The role's claim gets `dir:/etc/cluster-tools/rust`, so neither the hand-change report nor
  `stale_files` counts the files. The binary is below the library's directory, which the role claims
  already.
- Both settings are values the role's own code reads, so they are in its source digest
  (docs/deepops/component-state.md, "Fixed but never deployed"): a host whose list or binary is
  behind the config is named by the alert there is for it, and `deploy.py` runs the playbook.
- A program held back is not in the record. It is a state of the host, not of the config, and has
  its own series and alert.

## What watches the first days

| What | How | What happens |
|---|---|---|
| Exit status | `OnFailure=` of the unit runs `side.py failed UNIT` | the program goes back and the unit is started once on the Python. If that works, the program stays back and the alert says so. If the Python fails too, the Rust is not to blame and is back; the unit stays failed, as it would have |
| A unit that runs all the time | the same | its start on the Python counts as working as soon as systemd says it started, so it stays back also when both fail |
| Run time | `cluster_tools_run_seconds{side="python"}`, taken at the switch, and `{side="rust"}`, the last run | an alert where the Rust takes more than twice as long, and more than 5 s longer, for an hour. No way back by itself: a slow run is no wrong one |
| Which side | `cluster_tools_rust`, `cluster_tools_rust_held` | an alert for a program held back, and one for a program that is wanted in Rust and runs in Python for a day (no binary for the release) |
| Wrong answers | the shadow in reverse | see below |
| A person's command (`sq`) | nothing counts its failures | administrators use it by the variable for some days first |

`OnFailure=` starts a program a second time. For a program that acts this is what its timer does at
the next run, and each one takes up from its state; but it is the reason the handler is only on the
units of programs in the list and goes with the Python.

**The shadow in reverse.** The Rust is live and acts; once a day for the first week
`rust/tools/shadow.py run PROGRAM` runs both in the box on the same moment. The tool is the same as
before the switch: it asks the launcher for the Python by the variable (without that it would
compare the Rust to itself, which `test_side.py` holds), and the live side has no part in it. It is
started by an administrator, as every shadow run is. The programs the shadow cannot run have only
their exit status and the reports people read; this is why they go late.

## The order

By what a fault would cost, and by whether it would show. Each group goes when the one before has
been live on every host for the days given without a program held back.

| Group | Programs | A fault costs | Days |
|---|---|---|---|
| 1. Reads one thing, writes a metric | `neighbour_metrics`, `journald`, `log_search`, `tls_expiry`, `pin_watch`, `raid_metrics` | a gap in a graph or a false alert; the next run mends it | 2 on one host, 2 on all |
| 2. Measures much, many readers | `host_drift`, `host_evidence`, `metrics`, `io_usage`, `fs_usage`, `nfsd_usage`, `bmc_reachability` | wrong evidence in alerts and wrong usage in reports and accounts, which stay in the history; load on the host | 7 |
| 3. Prints for a person | `sq`, `cpus`, `gres_topology`, `container_conf` | a wrong answer in front of everybody; `cpus` sets the thread counts of every job, so it goes last here | 7 |
| 4. Sets what it declares, and would set it again | `power_policy`, `raid_policy`, `io_fairness`, `login_reserve`, `service_budget`, `units_kept` | a host slower or with a wrong limit until it is set again | 7 |
| 5. Speaks to people | `job_notice`, `alert_notices`, `alert_acknowledged`, `slack_apps`, `bot_serve` | a message lost, doubled or to the wrong person: it cannot be taken back, and a lost alert does not show | 7 |
| 6. Ends, moves or removes | `egress_metrics` (ends tunnels), `disk_quota`, `container_gc`, `package_copies`, `scratch_space`, `home_links`, `shared_data`, `private_dirs`, `dcgm_diag`, `user_path_check` | a person's process or files | 14, one program at a time; the ones that have a mode start on `report` |
| never by the switch | `people_renumber`, `move_to_owners` | they run once, by hand, with their `plan` read first | - |

The programs that are not ported yet join by the same rule: `energy_ledger`, `slurm_backup`,
`slurm_share` and `status_mail` with 2 or 5, `record_archive` and `package_mirror` with 6, and at
the very end those that act on jobs, nodes or logins: `usage_report`, `node_recovery`,
`rolling_updates`, `maintenance_window`, `failover_lease`, `bans`, `submit_holds`.

Within a group: one host of a kind first, chosen as one whose loss costs least; then the rest of
the kind; then the next kind. A login node and a controller are never the first of a group.

## What could still go wrong

- **The way back depends on the Python being there.** It is the same release's, which is checked and
  compiled at each deploy. A host without a working `/usr/bin/python3` runs neither side: the
  launcher is Python too. That is as it is today.
- **State written by a faulty Rust stays.** `back` changes who writes next, not what was written.
  For the programs with state (`state`, `history` in their configs) copy the state before the
  switch, and look at it before the Python goes on from it.
- **A failure that is not of the port** (a network gap during the Rust's run, gone by the Python's)
  sends the program back wrongly. That is the safe side, and `again` is one command.
- **An exit status of 0 and a wrong answer** is seen by the shadow alone.

## Still to be written, once this is agreed

The steps 2 and 4 of a deploy as tasks, with `set --check`; `side.py` installed as a command, with
the timer that writes its metrics; the `OnFailure=` drop-in for the listed programs' units; the
alerts and their page; the claim; and a molecule run that takes a program over and back in a
container with systemd. `failed`, `renew` and `metrics` have been tested against a stand-in for
systemctl only.
