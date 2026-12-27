# The shadow: the Python and the Rust on one live moment

A judged program gives the same answer as the Python on every host we could make up. What we
could not make up is a host that has lived. The shadow stands between "judged" and "live": on a
real host it runs each program as its unit runs it there, first the Python that is live, then the
Rust, then the Python again, and says what the Rust did otherwise. None of the three can act.

    shadow.py plan --binary PATH                what would run here, and what it would settle
    shadow.py run [PROGRAM ...] --binary PATH   runs them; one line of JSON a program

`rust/tools/shadow.py` is the tool and `rust/tools/shadow_box.py` the box; neither is in the
released binary. Where `cluster_tools_lib_rust_shadows` is on, `roles/cluster_tools_lib`
(`tasks/shadow.yml`) installs them and the host runs its shadows by itself; elsewhere they are
copied to a host with the binary, run by root, and removed. `rust/judge/test_shadow.py` holds both to this page.

## Why a shadow cannot act

What a program could do to a host goes through its account, a process number, a file, a socket, a
system call or another program. The box closes each one, and does not depend on the program
being asked to be careful. Before the program starts the box tries the layers itself; one that
does not hold ends it.

| It cannot | Because | If that layer failed |
|---|---|---|
| end a process | it has a PID namespace of its own: the numbers it reads in the host's `/proc` name nothing it can signal, and a descriptor cannot be opened by them | it is an account without CAP_KILL, which may signal no other's process |
| write a live file | every mount is read-only, and the directories it writes are copies mounted over them | Landlock refuses a write by the file, whatever path leads to it (`/proc/1/root` too). A mode, an owner or a time is not Landlock's to refuse: there the second layer is that the account owns no file and has no capability to change another's |
| touch a job | Slurm's commands are stand-ins, and no socket reaches a daemon of Slurm's | it is an account without a job and without a right in Slurm |
| message anybody | no socket can be made, of any family; `mail`, `curl` and `ssh` are stand-ins | - |
| set the kernel, a disk or a card | seccomp refuses mounts, namespaces, modules, quotas, clocks, tracing and the rings that pass a filter by; no device but `null`, `zero`, `full` and `random` opens | it has two capabilities, both to read: CAP_DAC_READ_SEARCH and CAP_SYS_PTRACE |
| do it by another program | the commands it is known to start are stand-ins (below); any other runs in the same box | - |

Messages have one layer, not two: if seccomp let a socket by, a program could reach the network.
The box looks that it does not, each time.

**Commands.** A stand-in runs nothing. It asks the tool, outside the box, which has a list of
whole command lines that read, for each program (`READS`). One on the list is run once, by root,
and all three runs get that one answer: this is also what makes the moment the same for them. A
line is matched word by word, and a free word (a unit's name, a query's format) never begins with
`-` unless a `--` stands before it, so it cannot be an option. Any other command is refused with
status 1 and "shadow: this command is not run here", and the report has it. The questions reach
root as data, and its answers go where the program cannot write. This list is the one place where
root acts for a program, so it is where a mistake would count: a line there has to be one that
changes nothing. The test holds a row of commands that act, and an option in every free place,
against every list. Root runs each in an empty directory that goes with it, as storcli writes a log
where it runs. One line does more than read: `rpm -Va` and `rpm -Vf` run the verify scripts of
the packages, as root, which `host_drift` does in each live run too.

A command that has no stand-in runs in the box itself, by an account that may do nothing: the tool looks
for the commands in the system's directories, in Storage Scale's and where the config names them. One the config names is known by the config's key
(a vendor's build of `storcli`), and only if root alone can change the file and every directory above it.
Slurm's shared answers (`slurm_share`) are asked by a socket, so both sides are told of no share and
ask `scontrol`. `TMPDIR` is an empty directory of each run's own.

**Modes.** The config is the live one with each mode that ends or removes set to `report`, in a
copy. This is not what makes it safe; it makes the two say what they would do, where on
`enforce` they would say what they failed to do.

**What it costs the host.** At most twelve rounds of three runs of each program, most need one, at
nice 19, one after the other, and each reading command once a round. A program has 180 s and a
command 60 s. The outputs are in memory (`/run`), in a directory of root's, and go with the run. Two
programs read much: `scratch_space` walks the scratch space, on storage that others share, in each
run, so it is named by itself at a quiet hour with `--rounds 1`; and with `--forget`, which leaves what
each program remembers of its last run out of its copy, `host_drift` asks `rpm -Va --configfiles`,
which reads every packaged configuration file.

## By itself, on a timer

Where `cluster_tools_lib_rust_shadows` is on (off by default), a host runs its shadows itself
(`rust/tools/shadow_watch.py`, `roles/cluster_tools_lib/tasks/shadow.yml`). Every ten to fifteen minutes
one program has a turn: of those whose Rust was judged against the live Python and that have a unit
there, the one that has waited longest, if its last turn is `cluster_tools_lib_rust_shadow_hours` ago
(3, on a compute node 12). So the turns of a host are spread over the hours, and each host has its own.

**What it costs.** A round is two runs of the Python and one of the Rust, one after the other, each as
long as a live run or shorter, and most programs need one round. By the clock, in the first shadows: a
second or less for most, 4.5 s for `host_drift` on a controller, 32 s for `host_evidence` on a login
node, of which 30 are three watches of 10 s. What a turn used of a core is shown with its verdict
(`cluster_tools_shadow_cpu_seconds`). It runs in the slice of deepops' services, on a host with a
reserve on the CPUs and in the memory kept from jobs and people; there behind every other service
(`CPUWeight=idle`), with 2 GiB at most and 20 minutes. A compute node without a reserve gives it a turn
only while no job runs.

**When there is none.** Beside a deploy: steps of Ansible's, and `cluster-tools converge`, run as root and say so in their words. They
are looked for over ten seconds before a turn and after it, and the live release and the binary have to
be the same after as before; else the verdict counts for nothing. A deploy that is between two steps for
all of those ten seconds is not seen, and then only the second look is left. A program that is live in
Rust has its shadows for two days more, and then none. Never by the timer:

| Program | Why | What its turn stands on instead |
|---|---|---|
| `scratch_space` | it walks the scratch space, on storage that others share | a shadow by hand at a quiet hour, `--rounds 1` |
| `pin_watch` | it asks servers, and the box has no network: "same" says that both fail alike | the judge, whose servers answer; then its first live run, which shows a pin that moved or none |

**What is kept.** On the host, root's alone, in `/var/lib/deepops/cluster-tools-shadow`: the verdicts, and
for 14 days the lines of a difference, with signs for the names as in every report. The outputs
themselves go with the unit. On a node that boots from an image that directory is in memory, so its days
begin again at a boot; Prometheus has the earlier ones. node_exporter gets no line of any output:

| Series | Says |
|---|---|
| `cluster_tools_shadow_verdict{program,mark,verdict}` | the last verdict |
| `cluster_tools_shadow_rounds{program,mark}` | rounds that compared something |
| `cluster_tools_shadow_same_days{program,mark}` | days with a "same" |
| `cluster_tools_shadow_differed{program,mark}` | turns with a difference that came again at once |
| `cluster_tools_shadow_once{program,mark}` | turns with one that did not |
| `cluster_tools_shadow_cpu_seconds{program,mark}` | what the last turn used of a core |

`mark` stands for the program's Python, its Rust and its cases as they were judged. When one of them
moves, all this begins again for that program alone. "nothing compared", "moved", "once", "write refused"
and "not run" add no day. `cluster-tools-shadow status` says all this on the host, and why a program or
the host had no turn, and since when.

**A turn that differs is run again at once**, and counts as a difference only if the second says so too.
A number that moves by itself is called a difference when chance would put any of them on one side in
every round in fewer than one shadow of a hundred. That is a bound; made-up numbers without a fault gave
0.8 % of the turns with one such number, 0.5 % with 5, and 0.4 % with 40 or with 343. For a person who
looks on that is little. A cluster of thirty nodes makes hundreds of turns a day, and each false alarm
would stand until somebody settled it. Twice in a row it is one turn in 15,000 to 60,000. Where the second
does not differ, the verdict is `once`: no alert and no day of "same", and both reports are kept, so that a
difference that comes and goes is seen.

**A difference** alerts (`ClusterToolsShadowDiffers`) until the program's mark moves or an administrator
ends it, whatever later turns say: `cluster-tools-shadow show PROGRAM` has its lines, and
`cluster-tools-shadow settled PROGRAM WHY` ends it, for one that is the host's own and none of the port.
The command is root's, in `/usr/local/sbin`, which sudo's own path on Rocky Linux does not have:
`sudo /usr/local/sbin/cluster-tools-shadow show PROGRAM`.

**Root's commands, with nobody watching.** The timer adds no line to `READS`. What each means when it is
run by itself, once a round:

| Command | Unattended |
|---|---|
| `systemctl show`, `list-units`, `list-dependencies`; `loginctl list-sessions`, `show-session` | questions to systemd and logind, as the live runs ask them |
| `nft list`, `ip addr`, `ip neigh show` | the kernel's tables, as the live runs read them |
| `nvidia-smi --query-gpu`, `--query-compute-apps` | the driver's answers. On a card that hangs the call hangs as the live run's does, and is ended after 60 s |
| `ipmitool sel elist last N` | the BMC's log over the interface that the live run and the exporters use too |
| `storcli ... show ... J` | the RAID controller's answers; it writes a log where it runs, which goes with the directory |
| `scontrol show`, `listpids` | slurmctld answers each once a round, as it does the live run; `listpids` asks the node's own daemon |
| `rpm -qal`, `-qa`, `dpkg-query -W`, `apt-config`, `debconf-show`, `authselect check` | the package database, read as any query reads it |
| `rpm -Va --configfiles`, `rpm -Vf`, `dpkg --verify` | every packaged configuration file read, and the packages' verify scripts run as root. Only when the live state is `full_hours` old, so a shadow asks it seldom, and the live run does the same |
| `journalctl --header` | the journals' heads |
| `quotaon -p`, `repquota`, `lsattr`, `tune2fs -l`, `mmlsfs`, `mmrepquota` | quotas and attributes, read as the live run reads them |

## What is a difference

Exit status, output, errors, the commands asked for and every file written are compared. The
Rust runs between two Pythons, round after round, and a round is the last one as soon as nothing is
left open: one, for a program without a difference.

- **Words, their form, their order and how often they come** differ if both Pythons have a line and
  the Rust does not, or the other way round, in each of three rounds.
- **A number on which the Pythons agree** differs if the Rust has another in each of three rounds.
- **A number that moves by itself** (a person's memory, a job's) lies outside the two Pythons by
  chance: above both in a third of the rounds and below both in a third. So its side is counted. It
  differs if the Rust's is on the same side in every round, once there were enough rounds that chance
  would do that to any of the numbers in fewer than one shadow of a hundred: 5 rounds for one such
  number, 11 for 340. Up to 12 are run. If they are not enough the verdict is `moved`.
- **A series of many such numbers** differs if more of them lean to one side than chance allows
  (`leans`): a small fault in everybody's figure, which no single figure would show.

A fault smaller than what a number moves by, in that number alone, is not seen. `figures` in the
report says how the moving ones lay: above, between, below.

Runs that are alike and show nothing are no agreement: a program that did not start, or that
said, asked and wrote nothing, is told as `nothing compared`, and the exit status is 1 as for a
difference. So is `write refused`: the program writes a file the tool does not know, for which it
had no copy, and what the two say of that differs by itself. The names of such files in the configs
are `WRITTEN`; `tests/cluster-tools-lib/test_shadow_config.py` holds it to every path the roles
write in a config.

Every report has the version of both sides: the release of the live Python, which is the name of its
directory and made from its content, and the commit of the binary with the release that was judged
against (`cluster-tools --version`; `rust/tools/release_build.py` builds a binary that says so). A
difference between two versions of the Python would be read as one of the port, so each program is held
to the Python it was judged with: `release_build.py` writes the digests of the files it can load beside
the binary (`cluster-tools-COMMIT.json`, which goes to the host with it), and where one of them is
another on the host the program is not run and the report names the file. What else moved in the
release does not matter. Without that file the two releases have to be the same.

## What leaves the host

The report alone. A word stands in it only if the package's own source has the word and it is no
part of the name of an account, a home or this host; every other word is a sign (`<w3>`) and every
number too (`<n5>`), the same sign for the same word. So a line says which series or message
differs and in which place, and not about whom. A name that is an ordinary word of the source and
no account of this host's could still stand: a job's name `process`, say. Read a report before it
is sent on. `--keep` leaves the outputs themselves, with every name, for an administrator to look
at on the host.

## What a run settles

| Program | A run shows | It does not show |
|---|---|---|
| `host_evidence` | the real words of nvidia-smi, systemctl, loginctl, ipmitool and nft; a whole `/proc` with its size, order and odd names; the kernel's cgroup files; the time a run takes on them | dockerd's list (no socket); kernel stacks (they need CAP_SYS_ADMIN); an end carried out |
| `egress_metrics` | nft's JSON of the loaded tables, ip's of the addresses, every socket of the host and who holds it | what a tailscaled answers: each is held to share |
| `neighbour_metrics` | ip's JSON of the neighbour table | - |
| `host_drift` | the package database, changed files, the histories of apt and dnf, the audit log | with its state: `rpm -Va --configfiles`, which it asks once in `full_hours` and remembers between; `--forget` shows it |
| `package_copies` | the copies packages left | a copy removed |
| `container_gc` | the stores, their times and owners, what it would remove | a removal |
| `metrics` | slurmctld's JSON of every job and node | - |
| `io_usage` | io.stat, diskstats and the counters of every process | the parallel filesystem's counters: its commands are not on the list |
| `journald`, `log_search`, `tls_expiry`, `pin_watch` | the journals, queue files, certificates and pins there are | what a server answers |
| `raid_metrics`, `raid_policy`, `power_policy`, `io_fairness` | storcli's and nvidia-smi's words for the hardware there is, and what the policy would set | a setting made |
| `disk_quota`, `scratch_space`, `home_links` | the quota tools' words, the folders and homes there are, what would be set, removed or moved | the act; the folder sizes of `scan` |

A hung network mount shows only on a host that has one. `tests/lib/dead_mount.py` stands for it.

**The rest has no way to run without acting, or needs no box.** `shadow.py plan` says for each
what shows it instead: the ones that only print (`sq`, `cpus`, `gres_topology`,
`container_conf`) are run by hand, both, and compared; `login_reserve` has `--dry-run`; those that
move or renumber a person's files have `plan`; `fs_usage`, `nfsd_usage` and `dcgm_diag` load a
program into the kernel or take the cards, so an administrator runs them on a quiet or drained
host; what speaks to people is shown by the judge's stand-in for Slack, then in a channel of one's
own.

An end, a removal or a setting is never shown here. Those rest on the judge's cases, whose
processes and files are real in a namespace, and on the first live host.

## Before the first run

1. Build the binary with `rust/tools/release_build.py` and put it, with the `.json` beside it, on a disk
   of the host, not a home, where any account may run it. Read `READS`:
   each line is run by root on the host.
2. Run `plan` on the host. It reads the units and runs nothing of ours.
   Every `run` is a unit: `systemd-run --pipe --wait --collect --quiet -- /usr/bin/python3 -I -B
   shadow.py run ...`, with whole paths. From a session it refuses: its own reads and memory would
   count for that person's slice, which the programs measure.
3. Run one program that only measures (`neighbour_metrics`), then the rest of the host's.
4. Read the reports for a name before they leave the host.

It needs Linux 5.13 or newer with Landlock, x86_64 and Python 3.9. A host without one of these
gets no shadow: the tool says what is missing and ends.
