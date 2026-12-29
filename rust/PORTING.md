# The Rust port

deepops' own programs move from Python to Rust, one whole program at a time, each proven to
behave as the Python does before it takes its place. Ansible, its playbooks and its plugins stay
Python, and with them every module they import.

- [What is ported, and in what order](#what-is-ported-and-in-what-order)
- [The programs](#the-programs)
- [What stays Python](#what-stays-python)
- [The contract](#the-contract)
- [The rules of the translation](#the-rules-of-the-translation)
- [Where a thing goes](#where-a-thing-goes)
- [Porting a program, step by step](#porting-a-program-step-by-step)
- [Decisions](#decisions)
- [Known differences](#known-differences)
- [Before a site's switch](#before-a-sites-switch)
- [What the pilot measured](#what-the-pilot-measured)
- [The map](#the-map)

## What is ported, and in what order

[`port.toml`](port.toml) puts every module of the `cluster_tools` package in one package of work, and
`tools/port_map.py check` (a part of `tools/check.sh lint`) says where the imports have left it: a new
module without a package, and a package that stands on one of its own wave. It refuses nobody for them: a
module the map does not name is not ported, and what imports it runs in Python until it is judged.

The packages of one wave share no file and no crate, so each has one agent:

| Wave | Package | Agent works in | Rust lines, an estimate |
|---|---|---|---|
| 0 | base | the shared crates | 10,000 |
| 1 | queue (the pilot) | `crates/ct-queue` | 3,900 |
| 1 | notify | `crates/ct-notify` | 8,000 |
| 1 | storage | `crates/ct-storage` | 12,000 |
| 1 | hosts | `crates/ct-hosts` | 11,000 |
| 1 | devices | `crates/ct-devices` | 9,500 |
| 2 | usage | `crates/ct-usage` | 11,000 |
| 2 | operations | `crates/ct-operations` | 10,000 |
| 3 | reports | `crates/ct-reports` | 11,000 |
| 4 | bot | `crates/ct-bot` | 15,000, if it is ported at all |

The estimate is twice the Python's lines: what the pilot and the shared crates came to, formatted and
with their unit tests, the tables both languages share aside. `operations` may start in wave 1 with what
stands on the base alone (failover_lease, gpu_diag_idle, ldap_*, node_recovery, package_mirror,
shadow_mirror, slurm_backup, slurm_share) and end with bans, maintenance_window and rolling_updates. `reports` may start with accounting,
energy_ledger, xlsx, usage_bill and ladder. `storage` can be two agents: the quotas and the scratch
space (disk_*, scratch_space, storage_scale) apart from the trees of people and projects.

The circles in the Python (rules, slack, cards, disk_report, qos, usage_report and six more import each
other) are cut where `port.toml` `[splits]` says.

## The programs

Each is a module with `main()`, run by a launcher `roles/cluster_tools_lib/templates/command.j2` writes
(`/usr/bin/python3 -I`, the package's directory first on `sys.path`). The package is one release, an
archive the controller builds, unpacks beside the live one on every host and switches to by one link
(`roles/cluster_tools_lib/files/release.py`). Its tests are in `tests/cluster-tools`,
`tests/cluster-tools-lib` and, for some, a suite named for the role; those that call the
command from outside (`common.run_tool`) can run the Rust, those that call its functions cannot, and
what they protect goes to a unit test in the crate.

Risk is what a wrong answer does: **high** ends jobs, processes, sessions or files, changes limits or
sends messages to people; **middle** changes a setting or a record on one host; **low** only shows or
measures.

| Program | Run by | Reads | Writes | Risk |
|---|---|---|---|---|
| sq, qos, usage and its subcommands | people, at a terminal; `usage actions --brief` at each login | scontrol, sacctmgr (or the host's share), Prometheus, the site and rules files, /proc and the own cgroup | stdout | low |
| banner | the deploy | arguments | stdout | low |
| cpus | shells, job prologs | the own cgroup and affinity | stdout | low |
| slurm_share | its socket | scontrol | its unix socket | middle: every `sq` on the host stands on it |
| metrics | a timer | scontrol, NVIDIA's /proc and /dev | textfile | low |
| usage_report | timers, hourly and weekly | Slurm, Prometheus | Slack, DMs, records, scancel | high |
| submit_holds | a timer | Prometheus | the hold file job_submit.lua reads | high |
| job_notice | slurmctld (MailProg) | its arguments, scontrol | Slack DMs | high |
| energy_ledger, status_mail, record_archive | timers | sacct, Prometheus, files | records, metrics, mail | middle |
| alert_notices, alert_acknowledged, slack_apps | a daemon, timers | Alertmanager, Slack | Slack, silences, textfile | middle |
| disk_quota | a timer, the bot over SSH, the deploy | repquota, xfs_quota, mmrepquota | limits, textfile | high |
| scratch_space, home_links, private_dirs, move_to_owners, people_renumber | timers, administrators | trees people write in | removals, moves, owners | high |
| shared_data (with its adoption) | a timer, the bot, systemd units | trees, systemd | owners, modes, moves | high |
| container_gc | a timer | container stores, the roster's left ids | removals | high |
| host_evidence | a timer, each minute on every host | /proc, cgroups, NVIDIA devices, Docker's socket, systemd | textfile, ends processes and containers | high |
| egress_metrics, neighbour_metrics | timers | /proc, nft, ip | textfile, ends tunnel programs | high |
| boots | the node health check, before each job | the journal, its own record of the boots | its record, stdout | middle: a node that it counts crashes on is drained |
| host_drift, units_kept, package_copies, tls_expiry, pin_watch, bmc_reachability, journald, user_path_check | timers | packages, units, certificates, BMCs | textfile | low |
| io_usage, fs_usage, nfsd_usage | a timer, two daemons over bpftrace | cgroups, bpftrace's output | textfile | low |
| io_fairness, login_reserve, service_budget, power_policy, raid_policy | the deploy, timers | cgroups, systemd, storcli | cgroup and device settings | middle |
| raid_metrics, disk_metrics, dcgm_diag, gres_topology | a timer, administrators, the deploy | storcli, smartctl, dcgmi, /sys | textfile, stdout | low |
| maintenance_window, rolling_updates | a timer, administrators | Slurm, systemd, logins | reservations, drains, reboots, Slack | high |
| node_recovery, gpu_diag_idle | timers | scontrol, ipmitool, ping, srun | node states, power cycles, reservations | high |
| node_fill | a timer | slurm.conf, scontrol | the nodes' Weight | middle: the order in which nodes fill |
| failover_lease | a daemon | the lease's database | the lease, systemd units | high |
| slurm_backup, ldap_backup, ldap_replication, shadow_mirror, package_mirror | timers | databases, LDAP, repositories | backups, mirrors, textfile | middle |
| ssh_rate | sshd through PAM, a timer | its record | its record; refuses sessions | high: a fault locks people out |
| bans, bot_serve | the bot over SSH | fail2ban | bans | high |

## What stays Python

| What | Lines | Why |
|---|---|---|
| Ansible's plugins and modules (`plugins/`, `roles/*/library`) | - | Ansible loads them as Python |
| The package's modules they import: config, cpus, deepops_marks, dpkg_status, enforcement, exits, fstypes, gres_topology, host_audit, logins, package_files, prom, proc, sizes, slurm, storage_scale, unit_guard, vocab | 3,500 | the filters and modules read by the same rules as the tools on the hosts. Both languages have them from now on; the judge's probe calls both on the same inputs at each check, so they cannot part |
| `scripts/deepops` | 17,800 | run from the checkout by whoever clones it, before anything is built, and by git hooks. They import Ansible, Jinja2, PyYAML or each other. A binary would need a toolchain where `uv` alone is enough |
| `check_cache.py` (with `test_scope.py`) of these | 1,600 | the one with a real cost: it reads strace logs of 100 MB, four seconds a step. Worth a Rust reader once the hosts' programs are done, with the Python as the way without a toolchain |
| `scripts/validation` | 7,500 | run from the checkout on any node of a cluster, by hand or by an agent; most of their time is the jobs they wait for |
| `scripts/docs`, `scripts/dashboards` | 8,700 | generators that read the package's own tables (`cli.Command`, rules, vocab) and the site's YAML. When a table's owner is Rust, they read it from `cluster-tools tables` instead |
| `roles/cluster_bot` | 7,700 | not decided. It is slack_bolt's Socket Mode, and it edits the roster in YAML with its comments kept (ruamel.yaml), which no Rust library does. Its time goes to waiting for Slack. Ported last, or left as the one Python program with the modules it needs |

## The contract

One run of one command is compared: its arguments, environment, standard input, files and the replies of
the programs it starts go in; standard output, standard error, the exit status, the files it leaves
(names, bytes, modes) and the list of programs it started with their arguments come out. All of it is
equal byte for byte, faults of the Python included. What may differ is in
[Known differences](#known-differences) and nowhere else; nobody adds to that list to make a case pass
without the case, both outputs and the reason in the commit.

The reference is Python 3.9, the oldest the package supports and the one the messages of `argparse` and
`json`, and the widths of characters, are taken from (newer versions word some of them otherwise).

[`judge/judge.py`](judge/judge.py) does the comparing, over the cases in `judge/cases/`:

    uv run rust/judge/judge.py run [PROGRAM ...] [--binary PATH]   every case, both programs
    uv run rust/judge/judge.py probe [--binary PATH]               the shared functions, on made-up values
    uv run rust/judge/judge.py prove                               breaks copies of the Python; each must be caught

`CLUSTER_TOOLS_BINARY=PATH` makes `tests/cluster-tools`' `common.run_tool` run the binary for the
programs it has, so the Python tests that call a command from outside judge the Rust too.

Both programs see one clock, which stands still (`judge/clock.c`, preloaded), the environment the case
gives and nothing of the host's; the programs they start are stand-ins that write down how they were
called. A case that must move the clock names a file as `JUDGE_NOW`. The stand-ins of a group of
programs are a directory of [`judge/fakes`](judge/fakes), which a case names.

A program that acts on people's files is judged on a tree the case makes (`FILES`, then `PREPARE` for
links, times and modes) and on a host it makes up (`HOST`, the settings of [`judge/host.c`](judge/host.c)):
other owners and filesystems, the accounts, the mount table, how full a filesystem is, a call that
fails, and a command run just before the nth act on a name, which is how a case swaps a directory for
a link at the worst moment. No owner is changed on the disk and nobody has to be root. It works by a
preloaded library, so it sees only what goes through the C library: code that is judged so uses the
standard library or `nix`, never `rustix`, whose system calls it cannot see. A setting neither run
came by fails the case.

What cannot be equal is masked by the case, wherever a run leaves it (its outputs, its calls, its files),
with the reason, and each mask used is printed; of a made-up name only the made-up part. A `.gz` file is
compared by its header and by what it holds. A failure the Python leaves to a traceback is a case with
`UNCAUGHT`: the exception's own text and the status 1 are compared, the frames are not.

Three parts of the judge are for what a run of one program with its files cannot show:

- **A server** (`Case.server`): a stand-in the program talks to, begun afresh for each of the two runs;
  what it was asked is compared as the programs started are. `judge/slack_stub.py` is a Slack and an
  Alertmanager. It stands behind an HTTPS proxy on loopback and answers for slack.com with a certificate
  made at the start, so a program's own address, its TLS and its proxy are judged as they are. Every other
  case has a proxy nobody listens at: no judged program can reach the internet.
- **A driver** (`Case.driver`): a crate whose library is judged, not a program: what it keeps between calls,
  what it asks of a server, and in which order. `crates/<crate>/judge/driver.py` and the crate's own binary
  `<crate>-driver` read the same calls, a line of JSON each, and answer each with a line. It is for a
  package's own library; a function of a shared crate is in the probe.
- **Time that passes** (`judge/clock.c`): where `JUDGE_NOW` names a file, a sleep of a second or more
  passes at once and moves both clocks of the program, so a daemon's rounds and a client's waits before its
  next try are judged by when they came. `JUDGE_END`, "SECONDS SIGNAL", ends a daemon by that signal at that
  time. A wait for a descriptor or a child stays real. A case that is about such a wait (a stand-in
  that never answers, thirty seconds) sets `JUDGE_PACE` to 10: the program and the stand-ins it starts
  then live ten times as fast, each limit still met before or after the same things.
  Where the program sleeps to an end by the monotonic clock, `SLEEPS_ALONE` has its sleeps alone move that
  clock on: else a busy host decides on which side of the end the last one falls.
- **Several asked at once**: which call came first says nothing where a program asks several hosts at a
  time. Such a case sets `TOGETHER`: its calls are compared in the order of their words, and each stand-in
  answers by whom it is asked for, not by its turn.
- **A file server that is gone** is a filesystem that takes every question and answers none
  ([`dead_mount.py`](../tests/lib/dead_mount.py)). Who waits there ends by no signal, so no node runs such a
  case: a run names those it left out, and `judge.py run --dead` runs them, in a virtual machine alone.
- **A sentence the case is about**: two programs that both miss their configuration agree, and a case of
  a dead file server has compared nothing. `says="no answer within 20 s"` fails it unless the Python says
  those words, in an output or a file it leaves.

**What no check runs.** The cases' made-up values come from fixed seeds and the programs run in one zone, so
that a run can be had again; what lies outside is looked at by hand or in a job of some night, by
`tools/check.sh far [SECONDS]` (`sbatch -c 48 -t 2:00:00`; half an hour and the seconds): every case with
the values of another seed (`judge.py run --shift N`) and in two other zones (`--zone`), the shared
functions with twenty more seeds, and the readers of Slurm's text and JSON fuzzed ([`fuzz/`](fuzz), with
cargo-fuzz), whose inputs then go through both languages (`judge.py probe --corpus`). It records nothing.
What it finds becomes a case, a value of the probe or a line of [Known differences](#known-differences). An
input it calls slow is a host list whose brackets multiply to millions of names (`a[2-62]b[1,2[2-62]002]`):
both languages make each one, the Python in more time.

A case fails, whatever both programs left, where a run shows nothing of the program: it did not start,
hung, was ended by a signal, met a stand-in that failed of itself (a command it does not have, a file that
is not there) rather than playing a failure, or was given a made-up reply of Slurm's that lacks a field.
Both programs would do so alike and count as equal. A case that is about such an end says so (`ABRUPT`,
with the reason). Cases in which neither program said, called or changed anything are named after each
run: their status alone was compared. `prove` counts a break apart that only keeps the Python from
running, and one that shows by a traceback alone.

## The rules of the translation

The guides these come from agree on them; where they did not, one was chosen.

1. **Port what the Python does, faults included.** A fault is marked `BUG(port): what` in the Rust, kept,
   and mended later in a change of its own, in both languages.
2. **Shape it as Rust.** The same functions, names and order of decisions, so the two can be read side by
   side; the values in structs and enums of their own, never a `Json` carried through the program. A
   reply or a config becomes a program's types where it is read.
3. **An error is a value.** No `unwrap`, no indexing, no slicing of strings (the lints refuse them); an
   `#[expect(..., reason)]` where one cannot fail. A library function returns its area's error type; a
   program's body returns `Failure`, whose text and exit status `ct_cli::run_main` gives.
4. **No failure thrown away in silence**: a comment says why it may be. No fallback nobody is told of.
5. **Order that is seen** comes from a list, a `BTreeMap` or an `IndexMap`, never from a `HashMap`.
6. **No async, no `unsafe`, no macros of ours.** Threads where something is waited for; a bound on every
   wait.
7. **One place for each thing the host is asked**: programs through `ct_sys::proc`, files that are
   replaced through `ct_sys::files`, accounts through `ct_sys::accounts`, output through
   `ct_sys::output`, HTTP through `ct_web`, a lock another process may hold through `ct_sys::files::lock`,
   which a signal ends. A root program on a tree people write in works on open
   handles (`nix`'s `openat`, `O_NOFOLLOW`), never on a path twice. `rustix` is for the terminal and for
   process handles alone: it makes its system calls itself, where nothing the judge preloads sees them.
8. **Python's arithmetic by its helper**: `//` and `%` are `div_euclid` and `rem_euclid` for a positive
   divisor, `ct_text::number::floor_div` for any; `round`, `:g`, `repr` of a float, `int()` and
   `str.split` are in `ct_text`.
9. **A new crate from outside** is a line in `[workspace.dependencies]` with what it is for, agreed on
   first: these programs run as root. `cargo deny check` holds the licences and the bans.
10. **A list of commands root runs has two readers** before it is merged (the shadow's `READS`, a front
    command's table): the one who wrote it and one who did not. Each line is read for what a free word
    could become, an option above all.
11. **Comments say why**, for a reader who never saw the Python. Nothing says "ported from".
12. **Every source a rule decides by is asked what the rule does while it is silent**, slow, or answers for
    some only. "None", "no answer" and "it cannot tell which" are three things, and an `Option` holds two of
    them. The judge finds no such fault: both programs do the same wrong thing. An exempt administrator's
    processes were ended so while the directory did not answer (`ct_sys::accounts::is_unnamed`;
    [testing](../docs/deepops/testing.md#what-a-rule-does-while-a-source-is-silent)).

## Where a thing goes

| Crate | Holds | Python |
|---|---|---|
| `ct-text` | characters, numbers, strings, JSON and the messages' languages, as Python has them | i18n, json, shlex, fnmatch |
| `ct-sys` | exit statuses, processes, signals, files, locks, accounts, time, output, disks, the mount table, whether a share answers | exits, proc, files, dates, blockdev, fstypes, path_placement, shares |
| `ct-term` | colours, widths, tables, the live view | render, live |
| `ct-site` | the site facts, configs and their check, modes, the rules' table, who is a person | site, config, enforcement, accounts, rules (its table) |
| `ct-slurm` | Slurm's JSON, words, host lists, jobs, GRES, TRES, sizes, accounting, gres.conf; whose a process is; acting on a job | slurm, vocab, sizes, job_cgroup, gres_topology (its reading) |
| `ct-web` | HTTP, the host's certificates and proxies | urllib |
| `ct-prom` | Prometheus' text format and API, counters in a textfile, the live figures of GPUs | prom, prometheus, gpu_live, files (its counters) |
| `ct-walk` | a tree walked once, folders sized and ranked | cleanup |
| `ct-state` | small documents replaced at once, in files or the failover hosts' database | state, mariadb |
| `ct-cli` | `Command`, what people type: options, help, completion. `plain`, what timers and deploys run: argparse's parser, help and messages | cli, argparse |
| `ct-probe` | the shared functions by name, for the judge | - |
| `cluster-tools` | the one binary: `cluster-tools PROGRAM ARGUMENTS` | the launchers |
| `ct-<package>` | the programs of a package of work, in its `PROGRAMS` | see [The map](#the-map) |

**One source for what both languages go by.** `tools/shared_tables.py` writes each crate's `tables.rs`
from the Python's own modules: palettes, messages, Slurm's states, reasons, fields and queries, the forms
of a size, the rules, the modes, exit statuses, keys. `tools/unicode_tables.py` does the same for the
widths and kinds of characters. Never edit them, never write such a table by hand: add it to the tool. A
check fails where one is not what the Python says. The functions that use the tables are written twice and
judged by `judge/probe.py`, which calls each pair with the same values at every check.

## Porting a program, step by step

1. Read the module, its tests, its callers and its config's role. Write down what it reads and writes.
2. **Its cases first**: `judge/cases/<module>.py` with `cases()` and `BREAKS`; `judge.py self <module>` must
   show no difference, `judge.py prove <module>` must miss none of the breaks (ten or more, each a
   mistake somebody could make). Cases: every option, every way to fail, empty, broken and odd inputs,
   made-up ones by a seed; stand-ins for the programs it starts in a directory of `FAKES`.
3. Write it in the package's crate, a module for each part, under 500 lines each; name it in `PROGRAMS`.
4. `judge.py run <module>` until nothing differs. When all differs, look at the case first.
5. A shared function that is new goes to its crate and to `ct-probe` with its Python in `judge/probe.py`.
6. `rust/tools/port_map.py ported <module>` writes down that its Rust is there.
7. `rust/tools/check.sh lint`, then commit, then `rust/tools/check.sh judge` in a batch job
   (`sbatch -c 16 -t 1:30:00`), on the commit: it judges what is not judged as it is now.

**Each program is judged by itself.** What a judgement proves holds for three things as they were: the
program's Python with every module of the package it can load, its crate with those it stands on (and
the toolchain, and what of `Cargo.lock` the hosts' binary is built from), and its cases. `tools/judged.py` makes one word of the three, the mark,
and keeps the marks of a run that differed nowhere under the commit it judged (`refs/rust-judged/`, in
this clone alone). A program is judged as long as its mark is there, and that of each module it can load
that has cases of its own. So:

- A change of the Python puts behind exactly the programs that can load what it changed. They run in
  Python on every host until the port follows and is judged; no check of anybody's fails for it.
  `tools/judged.py programs` says of each what put it behind.
- A change of a shared crate, of the toolchain or of a dependency the binary uses puts every program
  behind, one of a package's crate that package and those that stand on it. A crate of another binary of
  the workspace puts none behind.
- A shared function that the probe finds to differ keeps back the programs that load the module it is
  in; the others of that run are recorded.
- `tools/check.sh ready`, a step of the full check, says which programs a push puts behind, and warns of
  one the site runs in Rust, which the next deploy puts back on the Python. It refuses nothing: Python is
  what such a program runs in, and the job a push starts judges what is open.
- `tools/release_build.py` builds the binary of a commit and names the programs that are judged in it: a
  deploy gives a host the Rust of these alone ([SWITCH.md](SWITCH.md)).

A program whose cases have fewer breaks than any version of them before, on every way that led to the
commit, is refused before it is judged: a merge that loses some loses tests and nobody notices. One that
is right to go is said in the program's file of `judge/cases`, as `FEWER = (MOST, NOW, "why")`.

Work in a worktree and a branch of your own, in your crate, your case files and your line of the binary's
`PROGRAMS`; a change to a shared crate is small, of its own commit, and said to the others.

## Decisions

- **Target**: `x86_64-unknown-linux-gnu`, built on the oldest system there is (Rocky Linux 9, glibc 2.34),
  not a static `-musl` binary. The static one runs everywhere too, but musl reads /etc/passwd alone: it
  did not find an account that only the directory (SSSD) has, which this one and the Python find through
  the host's name service. The binary ran on Rocky Linux 9 and 10 and Ubuntu 24.04 and 26.04.
- **One binary**, not one a program: one file to copy and switch to, as the package is one release now,
  and what the programs share is in it once.
- **No serde.** The programs' words depend on what Python's `json` tells apart (a missing key and a null,
  an integer and a float) and on its error messages, and what they print is compared byte for byte.
  `ct_text::json` is that reader and writer, some 600 lines, judged on thousands of broken texts.
- **No clap.** What a wrong option says comes from argparse, and the help from our own definition of a
  command; `ct_cli` gives both.
- **jiff** for local time (chrono is unmaintained, RUSTSEC-2026-0543), **ureq** with rustls for HTTP
  without async, **nix** and **rustix** for what the standard library lacks, so no crate has `unsafe`.
- **A new version of a crate** is taken once it has been out for 14 days (`.cargo/config.toml`, which says how
  to take a security fix sooner); a crate that is unsound or unmaintained is refused anywhere in the tree.
- **The toolchain** is pinned in `rust-toolchain.toml`. Without root, rustup from <https://rustup.rs> with
  `RUSTUP_HOME` and `CARGO_HOME` below `~/.cache/rust-toolchain` (`rustup/`, `cargo/`), where
  `tools/check.sh` looks; `cargo install cargo-deny --locked` beside it for the dependencies' check.
  Builds go to a disk of the host's own, never beside the sources.

## Known differences

What the Rust does otherwise, on purpose; everything else that differs is a fault.

| Where | Python | Rust | Why |
|---|---|---|---|
| any program | ends with a traceback on input Slurm never gives (a GRES index list that is no list, a count that is no number) | takes it as none | a traceback is no contract |
| a number of Slurm's past 64 bits, or a memory whose MiB are past them in bytes | counted on; a host with one stands in the bracket of its family | no number, and a sum of counts stops there; the most memory there is, 8 EiB less a byte; the host stands beside the bracket | no counter of Slurm's and no host has it |
| a path of the mount table with a backslash before fewer than three octal digits, or before three past `\177` | the character of that number | the backslash as it stands; the byte of that number | the kernel escapes the blank, the tab, the line's end, the backslash and # alone, each with three digits (`mangle` in fs/proc_namespace.c) |
| JSON nested deeper than 900 | read, to about 990, the interpreter's limit | refused | no reply is; the limit is what a thread's stack holds |
| JSON input | keeps half a surrogate pair | reads it as "?", as the Python prints it | a Rust string cannot hold it |
| a program it starts | in a session of its own | in a process group of its own; a timeout kills the group as it did the session | the standard library has no stable way to start a session, and `unsafe` is not worth one |
| a second `--` on a command line | gives the next word the value `[]`, which no program expects | is that word | a fault of argparse, mended in later Pythons |
| the site facts | always `/etc/cluster-tools/cluster.json` | `$CLUSTER_TOOLS_SITE` names another file | the judge and the tests set it; the Python's tests patch the module |
| `sq -G` with a figure of NaN | a traceback | 0% | as the first |
| `sq -i` with a number of seconds no clock holds | a traceback | waits as long as one does, some 136 years | as the first |
| TLS failures | OpenSSL's words | rustls' words | two libraries |
| a server certificate that is its own issuer (`CA:TRUE`), or names its host only in the CN | taken where the host trusts it | refused; the program says so as for any server that does not answer (`CaUsedAsEndEntity`, or that the name is not valid) | rustls' rules ([Before a site's switch](#before-a-sites-switch)) |
| the words of an HTTP status | the server's | the standard's | the HTTP library keeps the number |
| a failure nobody caught (a case with `UNCAUGHT`) | a traceback, status 1 | the exception's own text after the program's name, status 1 | frames name lines of the Python |
| a reader of stdout that has gone | 120, but 0 where more than 8 KiB was written at once | 120 | the interpreter's buffer decided |
| names of files: a byte that is no UTF-8 beside a character from U+E000 on | sorts before it | sorts after most of them | how the byte is carried in a string |
| disk_quota, scratch_space: a config whose inner parts are of the wrong kind (limits that are a list, an exception without its factor, a uid that is a word, a scan pattern that is no absolute path) | a traceback, sometimes after the first commands ran, or no word where the part is not used yet | refused at once, naming the part, status 2 | read into types before anything is done |
| scratch_space: the walk's look at an entry | by its path, so through a link put in meanwhile | in the directory held open | a path is never used twice; the removal is the same |
| any walk of a tree (`ct_walk::walk`): a directory swapped for a link once it was looked at | the link is followed | passed over | a path is never used twice |
| scratch_space: a folder nested deeper than 989 below its unit | kept, at Python's recursion limit, some levels to either side by what the frames were | kept, at 989 | a limit of the interpreter |
| scratch_space: a Prometheus address that is no URL | a traceback | the notices' record counts as not read: nothing is removed | as the first row |
| disk_quota, scratch_space, shared_data: sizes whose sum is past 8 EiB (a person's sparse files) | counted on | the largest figure, 8 EiB less a byte | a figure has 64 bits, and none may end the run |
| shared-data, an answer that is no HTTP | http.client's words | the HTTP library's | two libraries |
| shared-data, a host name that is not ASCII | looked up in its IDNA form | refused as no address of a source | such a source has not been asked for; its name in xn-- form works |
| shared-data, members of a zip archive packed with bzip2 or LZMA | unpacked and checked | "not a whole zip archive: compression type 12 (bzip2)" | two more decoders for archives nobody has brought |
| people-renumber, a roster's or range's number outside 32 bits | taken, and fails at the first file | refused at load | no such number is an owner |
| people-renumber, the line that says how far the walk is | the first after the walks have begun, none where they end at once | at least one | said by a thread of its own |
| host_drift, egress_metrics: a pattern of the config with lookaround or a backreference | Python's re takes it | a config error naming it, status 2 | the regex crate has neither; no shipped pattern uses one |
| the programs of hosts: a config list or number of the wrong shape | a traceback, or the entry never matches | a config error naming the key, status 2 | a rule must not hold for nobody in silence |
| egress_metrics, neighbour_metrics: nft or ip fails or answers no JSON | a traceback, status 1 | one line, status 3 | as the first row |
| boots, host_evidence: a reply of journalctl that is JSON of another shape (a list for an entry, a time that is a word) | refused with the words of Python's TypeError | refused in words of its own, with the same status | as the first row |
| host_drift: a path that is no UTF-8 in its state | `\udcXX` | `\xNN` | how the byte is carried: the first run after the change shows such a path as new |
| host_drift: an apt history .gz cut short | a traceback | what else there is, is read | as the first row |
| container_conf: nobody reads the output | a traceback | ends silently with the same status | as the first row |
| mail: how it names itself to the server (EHLO) | the host's own name as Python finds it | the host's dotted name, or its address | - |
| mail: a server that takes CRAM-MD5 alone | logs in | the login is refused | PLAIN and LOGIN are offered, over TLS |
| mail: a display name longer than a line among several addresses | cut word by word, with empty encoded words | not cut so | the email package's folding |
| mail: an address that is not ASCII, or of odd syntax | passed on | refused | the server would refuse it later |
| slack: `answers`, a client that tells nobody and answers whoever asks (`to_the_asker`) | the cluster bot's alone | not there: `permit` refuses it | the bot is not ported; whoever ports it brings this |
| slack: `granted_scopes` where the transport fails | names the Python's exception | says what failed | as the first row |
| a CA file without a certificate in it | OpenSSL's words | other words | two libraries |
| job_notice: a token file that cannot be read | a traceback, status 1 | one line, status 3 | as the first row |
| banner: a command named by a module other than sq, qos or usage | drawn from that module | refused, "no command" | no person runs those by that name |
| maintenance_window: a job whose GPU detail does not match its nodes | "GPUs not attributed" is said once for each list that is sorted | once for each read of the jobs | a job's place is worked out once; no case shows it |
| node_recovery: Ctrl-C while nodes are asked | every question handed in is asked to its end, then the run ends | a question under way is cut off, the others are not begun | Ctrl-C ends a run at once; nothing is kept of a look that did not end, in either |
| ssh_rate: a block factor so large that a float overflows (about 65,000, after 64 repeats) | the gate fails and lets the login in | the longest block | no such overflow |
| submit_holds: an entry of `ends` without its days | a traceback once it is held | empty texts | as the first row |
| usage: `login_tmp` without its figures | the login limits are unknown | they are taken as 0 | the role writes both |
| usage login-node: a figure of the user slice that is no number, or a CPU period of 0 | a traceback | one line, status 3 | the kernel writes neither |
| failover_lease, slurm_backup, ldap_backup: Ctrl-C | a traceback | nothing said; the same is cleared away and it ends by the same signal | a traceback is no contract |
| failover_lease: Ctrl-C while the database is asked | ends its client at once | waits for it, 30 s at the most | the services are stopped after it either way |
| slurm_backup, ldap_backup: a .gz | deflated by zlib | other bytes and another size of the same content; the header is the same | two libraries; the archive in it is equal byte for byte |
| slurm_backup, ldap_backup: a .gz damaged inside | zlib's words | flate2's words | two libraries |
| slurm_backup, ldap_backup: "timed out after 0.99995 seconds" where nothing is captured | what was left when the wait began | "after 1 seconds" | - |
| slurm_backup: the restore test of a bz2 or xz archive | opens it | "file could not be opened successfully" | the program writes gzip alone |
| package_mirror: extended attributes of the metadata | copied | not copied | the hosts read the mirror by path and nothing sets any; labels and default ACLs are inherited from the directory. Not tried on a host with SELinux |
| node_recovery: an address past ASCII, or with a part that is empty or too long | looked up in its IDNA form, or refused in the codec's words | asked for as it is, in the C library's words | no node has one; either way it is left alone |
| slurm_backup, ldap_backup: a dead run's directory that cannot be removed | a line for each entry that stays | one line, for the first | the run goes on either way |
| maintenance_window: why a rehearsal cannot read the live config | the Python's words | other words | - |
| rolling_updates: an answer of Prometheus' of success without a result | a traceback | the updates are unknown | as the first row |
| status_mail: a mail server's refusal | with the name of Python's exception class (`SMTPDataError: (552, b'too big')`) | without it | as the first row |
| record_archive: a full disk | no file is named, or both names of a rename | the copy that found no room is named | the name helps |
| energy_ledger, usage_bill: a kept day, an accounting record or a setting with a value of another kind | a traceback, status 1; a few are taken (a figure below 0 or NaN, a user that is a number) | refused in words that name the file, the row and the key, status 2 (a reply of Slurm or Prometheus: 3); nothing is written or sent | a figure of the wrong kind bills a lab wrongly |
| energy_ledger `day`: a kept day that is a JSON object but no whole day | computed over, where it does not come by the damage | not computed over | the labs it kept would be lost |
| usage_bill: the workbook | deflated by zlib | other bytes; its members, their order, time, mode and content are the same | two libraries |
| the User-Agent of a request | `Python-urllib/3.x` | `deepops` | - |

Not judged: a live Slurm of thousands of jobs, a shared read's socket that answers, HTTPS and proxies,
Ctrl-Z in the live view, locales other than UTF-8 and C, Pythons newer than 3.9.

Only a run on a live host can show, before its program is switched ([`SHADOW.md`](SHADOW.md) has the way to
look at some of it with neither program able to act):

| Package | What |
|---|---|
| storage | a quota set on a real filesystem (`setquota`, `xfs_quota`, Storage Scale's commands); a removal on a large tree; the forced command behind a real `sshd` |
| hosts | real processes ended on a login host under load; dnf's and dpkg's databases of every platform; a real Docker's answers |
| operations | a drain, a reservation, a reboot and a power cycle on real nodes; the lease between real hosts; a restore test on the real databases; a mirror's snapshot of the real repositories |
| usage | ssh_rate behind `pam_exec` and its gate, with its time there; a real user slice's cgroup files; a quota asked as root for another person, on each kind of filesystem; `job_submit.lua` reading a holds file the Rust wrote; real answers of Slurm and Prometheus to `usage` as a whole |
| notify | a real Slack, Alertmanager and mail server, with their certificates |
| storage (people's trees) | a large tree renumbered or moved on Storage Scale; an adoption by a person's own account over their files; downloads from the real sources |
| devices | what `bpftrace` prints and that it lets go of a real kernel (fs_usage, nfsd_usage); real answers of `storcli`, `mmpmon`, `mmdiag`, `nvidia-smi` with its power limits, `dcgmi`; a real BMC's timing; writes the kernel refuses in sysfs, cgroupfs and PCI config space (power_policy, io_fairness, service_budget) |

Written in the shared crates, but not judged and without a test of its own, for no ported program uses it:
`ct_state` with its documents in the database (those in files are judged). The first package that uses it
puts it in the probe or in a case, and takes it off here.

## Before a site's switch

rustls refuses two kinds of server certificate that OpenSSL takes from a host that trusts them: one that
is its own issuer with `CA:TRUE` (what `openssl req -x509` makes by default), and one that names its host
only in the CN, without a subjectAltName. A program then says that the server does not answer. No
verifier of our own takes them in: these programs run as root. So, before a site runs a ported program:

1. List each `https` address its programs ask, with the hosts that ask: the Prometheus and Alertmanager
   addresses of the config, the addresses `pin_watch` looks at, a BMC's or a directory's web address where
   a program asks one.
2. From each of these hosts, as root, try each: `echo '["reach", "https://..."]' | ct-probe`. A status
   (`{"ok": 200}`, or 401, 404) is a server that was reached; `{"no": ...}` says why not.
3. Replace a certificate that is refused by one of `CA:FALSE` with a subjectAltName, from the site's CA
   (`roles/internal_ca`, whose certificates both libraries take) or its own.

## What the pilot measured

`sq` on one node of a cluster, its Slurm commands stand-ins, the median of 15 runs:

| Run | Python | Rust |
|---|---|---|
| `--help` | 113 ms, 26 MiB | 2.3 ms, 3 MiB |
| 28 nodes, 40 jobs | 155 ms, 29 MiB | 19 ms, 7 MiB |
| 1,000 nodes, 5,000 jobs | 1,103 ms, 88 MiB | 204 ms, 50 MiB |

A live Slurm takes its own time to answer on top, the same for both. The one binary, with every
program in it, is 19.9 MB, built for
`x86_64-unknown-linux-gnu` against glibc 2.34: it starts on Rocky 9 and 10 and on Ubuntu 24.04 and 26.04,
and finds a directory's account through NSS on each. A build for musl does not find one.

## The map

`rust/tools/port_map.py show` prints it: each package with its crates and what it stands on, each module
with its lines, its imports, the Python outside the package that needs it, and whether its Rust is there.
It is read from the sources each time and kept nowhere, for the Python moves without asking the Rust.
