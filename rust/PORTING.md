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
`tools/port_map.py check` (a step of `scripts/check.sh`) holds it to the imports as they are: a new
module without a package, a package that stands on one of its own wave, and a ported module whose
Python changed afterwards all fail. The table under [The map](#the-map) is written by it.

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
| host_drift, units_kept, package_copies, tls_expiry, pin_watch, bmc_reachability, journald, user_path_check | timers | packages, units, certificates, BMCs | textfile | low |
| io_usage, fs_usage, nfsd_usage | a timer, two daemons over bpftrace | cgroups, bpftrace's output | textfile | low |
| io_fairness, login_reserve, service_budget, power_policy, raid_policy | the deploy, timers | cgroups, systemd, storcli | cgroup and device settings | middle |
| raid_metrics, dcgm_diag, gres_topology | a timer, administrators, the deploy | storcli, dcgmi, /sys | textfile, stdout | low |
| maintenance_window, rolling_updates | a timer, administrators | Slurm, systemd, logins | reservations, drains, reboots, Slack | high |
| node_recovery, gpu_diag_idle | timers | scontrol, ipmitool, ping, srun | node states, power cycles, reservations | high |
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
  time. A wait for a descriptor or a child stays real.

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
   `ct_sys::output`, HTTP through `ct_web`. A root program on a tree people write in works on open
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

## Where a thing goes

| Crate | Holds | Python |
|---|---|---|
| `ct-text` | characters, numbers, strings, JSON and the messages' languages, as Python has them | i18n, json, shlex, fnmatch |
| `ct-sys` | exit statuses, processes, signals, files, locks, accounts, time, output, disks | exits, proc, files, dates, blockdev |
| `ct-term` | colours, widths, tables, the live view | render, live |
| `ct-site` | the site facts, configs and their check, modes, the rules' table, who is a person | site, config, enforcement, accounts, rules (its table) |
| `ct-slurm` | Slurm's JSON, words, host lists, jobs, GRES, TRES, sizes, accounting, gres.conf; whose a process is; acting on a job | slurm, vocab, sizes, job_cgroup, gres_topology (its reading) |
| `ct-web` | HTTP, the host's certificates and proxies | urllib |
| `ct-prom` | Prometheus' text format and API, counters in a textfile, the live figures of GPUs | prom, prometheus, gpu_live, files (its counters) |
| `ct-walk` | a tree walked once, folders sized and ranked, the mount table, network filesystems | cleanup, fstypes |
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
6. `rust/tools/port_map.py ported <module>` records the Python it was judged against: a later change to
   that file fails the check until the Rust follows.
7. `rust/tools/check.sh lint` and `judge`, in a batch job.

**What a push judges, and what a host may run.** `rust/tools/check.sh judge`, a step of the full check,
runs the cases of the programs whose Python, Rust or cases differ from origin/main, with every program that
imports a changed module or stands on a changed crate, and says which it left out
(`tools/port_map.py affected`). What all are built on or judged with (the shared crates, the judge itself,
`Cargo.lock`, the toolchain's pin) means every program, unless the same content was judged whole already.
`rust/tools/check.sh whole` judges everything and records the commit it judged
(`tools/judged.py`, a ref under `refs/rust-judged/` of this clone): a batch job of its own,
`sbatch --qos=short -c 16 -t 1:30:00`, on a tree without changes. `tools/release_build.py` builds a binary
for a host only from a commit with such a record of its own; the record of an equal one does not do.
`tools/release_build.py deliver` does both, and puts the binary where a deploy takes it from; a push starts it
where the clone says how ([SWITCH.md](SWITCH.md)).

A program that has fewer breaks than at the last whole judgement of this clone fails both: a merge that
loses some loses tests and nobody notices. One that is right to go is said in the program's file of
`judge/cases`, as `FEWER = (BEFORE, NOW, "why")`, which holds for that one step.

One difference in any case refuses the whole commit, not only the program that differs: production moves
only once equality is proven whole. A refusal costs the push that mends the difference, and nothing stops
meanwhile: the Python is there. To withhold one program would cost a judgement, made by hand and
sometimes wrong, of which modules others share.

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
- **The toolchain** is pinned in `rust-toolchain.toml`. Without root, rustup from <https://rustup.rs> with
  `RUSTUP_HOME` and `CARGO_HOME` below `~/.cache/rust-toolchain` (`rustup/`, `cargo/`), where
  `tools/check.sh` looks; `cargo install cargo-deny --locked` beside it for the dependencies' check.
  Builds go to a disk of the host's own, never beside the sources.

## Known differences

What the Rust does otherwise, on purpose; everything else that differs is a fault.

| Where | Python | Rust | Why |
|---|---|---|---|
| any program | ends with a traceback on input Slurm never gives (a GRES index list that is no list, a count that is no number) | takes it as none | a traceback is no contract |
| JSON input | keeps half a surrogate pair | reads it as "?", as the Python prints it | a Rust string cannot hold it |
| a program it starts | in a session of its own | in a process group of its own; a timeout kills the group as it did the session | the standard library has no stable way to start a session, and `unsafe` is not worth one |
| a second `--` on a command line | gives the next word the value `[]`, which no program expects | is that word | a fault of argparse, mended in later Pythons |
| the site facts | always `/etc/cluster-tools/cluster.json` | `$CLUSTER_TOOLS_SITE` names another file | the judge and the tests set it; the Python's tests patch the module |
| `sq -G` with a figure of NaN | a traceback | 0% | as the first |
| TLS failures | OpenSSL's words | rustls' words | two libraries |
| a server certificate that is its own issuer (`CA:TRUE`), or names its host only in the CN | taken where the host trusts it | refused; the program says so as for any server that does not answer (`CaUsedAsEndEntity`, or that the name is not valid) | rustls' rules ([Before a site's switch](#before-a-sites-switch)) |
| the words of an HTTP status | the server's | the standard's | the HTTP library keeps the number |
| a failure nobody caught (a case with `UNCAUGHT`) | a traceback, status 1 | the exception's own text after the program's name, status 1 | frames name lines of the Python |
| a reader of stdout that has gone | 120, but 0 where more than 8 KiB was written at once | 120 | the interpreter's buffer decided |
| names of files: a byte that is no UTF-8 beside a character from U+E000 on | sorts before it | sorts after most of them | how the byte is carried in a string |
| disk_quota, scratch_space: a config whose inner parts are of the wrong kind (limits that are a list, an exception without its factor, a uid that is a word) | a traceback, sometimes after the first commands ran, or no word where the part is not used yet | refused at once, naming the part, status 2 | read into types before anything is done |
| scratch_space: the walk's look at an entry | by its path, so through a link put in meanwhile | in the directory held open | a path is never used twice; the removal is the same |
| scratch_space: a folder nested deeper than 989 below its unit | kept, at Python's recursion limit, some levels to either side by what the frames were | kept, at 989 | a limit of the interpreter |
| scratch_space: a Prometheus address that is no URL | a traceback | the notices' record counts as not read: nothing is removed | as the first row |
| disk_quota, scratch_space, shared_data: sizes whose sum is past 8 EiB (a person's sparse files) | counted on | the largest figure, 8 EiB less a byte | a figure has 64 bits, and none may end the run |
| move-to-owners: a directory with something in it stands where the subdirectory was just made | gets the owner and the mode meant for the new one | the entry is blocked | the home's owner could put another's directory there and be given it |
| shared-data adopt: no link stands where the link to a moved file was just made | what stands there gets the requester as its owner | it keeps its owner | as above |
| shared-data, an answer that is no HTTP | http.client's words | the HTTP library's | two libraries |
| shared-data, a host name that is not ASCII | looked up in its IDNA form | refused as no address of a source | such a source has not been asked for; its name in xn-- form works |
| shared-data, members of a zip archive packed with bzip2 or LZMA | unpacked and checked | "not a whole zip archive: compression type 12 (bzip2)" | two more decoders for archives nobody has brought |
| people-renumber, a roster's or range's number outside 32 bits | taken, and fails at the first file | refused at load | no such number is an owner |
| people-renumber, the line that says how far the walk is | the first after the walks have begun, none where they end at once | at least one | said by a thread of its own |
| host_drift, egress_metrics: a pattern of the config with lookaround or a backreference | Python's re takes it | a config error naming it, status 2 | the regex crate has neither; no shipped pattern uses one |
| the programs of hosts: a config list or number of the wrong shape | a traceback, or the entry never matches | a config error naming the key, status 2 | a rule must not hold for nobody in silence |
| egress_metrics, neighbour_metrics: nft or ip fails or answers no JSON | a traceback, status 1 | one line, status 3 | as the first row |
| host_drift: a path that is no UTF-8 in its state | `\udcXX` | `\xNN` | how the byte is carried: the first run after the change shows such a path as new |
| host_drift: an apt history .gz cut short | a traceback | what else there is, is read | as the first row |
| container_conf: nobody reads the output | a traceback | ends silently with the same status | as the first row |
| mail: how it names itself to the server (EHLO) | the host's own name as Python finds it | the host's dotted name, or its address | - |
| mail: a server that takes CRAM-MD5 alone | logs in | the login is refused | PLAIN and LOGIN are offered, over TLS |
| mail: a display name longer than a line among several addresses | cut word by word, with empty encoded words | not cut so | the email package's folding |
| mail: an address that is not ASCII, or of odd syntax | passed on | refused | the server would refuse it later |
| slack: `granted_scopes` where the transport fails | names the Python's exception | says what failed | as the first row |
| a CA file without a certificate in it | OpenSSL's words | other words | two libraries |
| job_notice: a token file that cannot be read | a traceback, status 1 | one line, status 3 | as the first row |
| banner: a command named by a module other than sq, qos or usage | drawn from that module | refused, "no command" | no person runs those by that name |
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
| node_recovery: an address past ASCII | looked up in its IDNA form | the run ends with an error and cycles nothing | no node has one, and the error is the safe side |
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

<!-- port_map.py: begin -->
| Wave | Package | Lines | Crates | Stands on | Why Rust helps |
|---|---|---|---|---|---|
| 0 | base | 5,580 | ct-text, ct-sys, ct-term, ct-site, ct-slurm, ct-web, ct-prom, ct-walk, ct-state, ct-cli | - | what more than one package uses, ported once and judged function by function |
| 1 | queue | 1,659 | ct-queue | base, usage | the pilot: read-only, run by everyone all day, start-up time felt at each use |
| 1 | notify | 4,192 | ct-notify | base, usage | the Slack client, its cards and the ledger of what was told: usage, reports, operations and the bot stand on it |
| 1 | storage | 6,387 | ct-storage | base | root programs on trees people write in: handles instead of paths (openat2) are the gain |
| 1 | hosts | 6,094 | ct-hosts | base, devices | every minute on every node over all of /proc: the most CPU the package takes from jobs |
| 1 | devices | 4,836 | ct-devices | base | many small exporters and appliers with one shape each: probes that run for months, timers of a minute |
| 2 | usage | 5,565 | ct-usage | base, notify, reports, storage | the rules people meet and the commands that show them; a login prints one of them |
| 2 | operations | 5,576 | ct-operations | base, notify, storage, usage | state machines that drain, reboot and back up: enums for their states, exhaustive matches |
| 3 | reports | 5,962 | ct-reports | base, hosts, notify, storage, usage | the hourly and weekly reports, the bill and the energy ledger; the idle GPU rule that cancels jobs |

| Module | Lines | Package | Uses | Python that stays needs it | State |
|---|---|---|---|---|---|
| accounting | 85 | reports | slurm | - | ported |
| accounts | 110 | base | site | - | ported |
| action_usage | 132 | usage | actions, cli, dates, exits, i18n, io_report, render, rules, usage | - | ported |
| actions | 117 | notify | files, notices, prom | `site_facts.py` | ported |
| alert_acknowledged | 353 | notify | cli, config, exits, files, prom | `validate_monitoring.py` | ported |
| alert_notices | 360 | notify | alert_acknowledged, cards, cli, config, dates, emoji, exits, rich, site, slack | - | ported |
| banner | 128 | usage | cli, config, render | - | ported |
| bans | 142 | operations | bot_serve, cli, exits, proc | `tool_modules.py` | ported |
| blockdev | 70 | base | - | - | ported |
| bmc_reachability | 162 | devices | cli, config, exits, files, prom | `validate_monitoring.py` | ported |
| bot_serve | 151 | storage | exits, proc | - | ported |
| cards | 356 | notify | earlier_titles, emoji, i18n, rich, rules, site, slack | `terms.py`, `site_facts.py` | ported |
| cleanup | 361 | base | fstypes, prom | `storage_person.py`, `validate_monitoring.py` | ported |
| cli | 586 | base | exits, i18n, render, site | `site_facts.py` | ported |
| config | 162 | base | exits | `enforcement.py` | ported |
| container_conf | 71 | hosts | - | - | ported |
| container_gc | 430 | hosts | cleanup, cli, config, container_conf, enforcement, exits, files, proc, procfs, prom | `blocks.py` | ported |
| cpus | 127 | devices | - | `user_environment.py`, `molecule.py`, `test_user_paths.py`, `validate_user_paths.py` | ported |
| dates | 80 | base | i18n | - | ported |
| dcgm_diag | 138 | devices | cli, exits, proc | - | ported |
| deepops_marks | 49 | hosts | - | `host_audit.py`, `component_record.py`, `marked_file.py` | ported |
| disk_increase | 261 | storage | bot_serve, config, exits, state | - | ported |
| disk_quota | 1,217 | storage | cleanup, cli, config, disk_increase, exits, files, proc, prom, sizes, state, storage_scale | `mounts.py`, `sizes.py`, `site_facts.py` | ported |
| disk_report | 745 | usage | cards, dates, i18n, prom, render, rules, site, slack | - | ported |
| disk_usage | 415 | usage | cli, disk_report, exits, io_report, render, rules, scratch_space, usage | `storage_person.py` | ported |
| docker_containers | 155 | hosts | accounts, forbidden, unix_http | - | ported |
| dpkg_status | 52 | hosts | - | `dpkg.py` | ported |
| earlier_titles | 14 | notify | - | - | ported |
| egress_metrics | 765 | hosts | cli, config, enforcement, exits, files, forbidden, proc, procfs, prom, unix_http | `blocks.py` | ported |
| emoji | 36 | notify | - | - | ported |
| energy_ledger | 861 | reports | accounting, cli, config, files, prom, prometheus, slurm | `people.py` | ported |
| enforcement | 66 | base | config, exits | `enforcement.py` | ported |
| exits | 39 | base | - | - | ported |
| failover_lease | 200 | operations | exits, files, mariadb, proc | - | ported |
| files | 190 | base | dates, prom | - | ported |
| forbidden | 153 | hosts | enforcement, procfs, prom | `validate_monitoring.py` | ported |
| fs_rule | 189 | reports | enforcement, ladder, login_procs, procfs | - | ported |
| fs_usage | 497 | devices | cleanup, config, files, io_usage, job_cgroup, nfsd_usage, proc, procfs, prom | - | ported |
| fstypes | 60 | base | - | `mounts.py`, `validate_user_paths.py` | ported |
| gpu_diag_idle | 767 | operations | cli, config, dates, exits, files, prom, slurm, vocab | - | ported |
| gpu_live | 106 | base | prometheus | - | ported |
| gpu_usage | 348 | usage | cli, exits, prometheus, render, rules, site, slurm, usage, usage_report | - | ported |
| gres_topology | 285 | devices | exits, slurm | `slurm_gres.py` | ported |
| home_links | 312 | storage | accounts, cleanup, cli, config, exits, files, fstypes, proc | `validate_user_paths.py` | ported |
| host_audit | 827 | hosts | deepops_marks, dpkg_status, package_files | `host_audit.py`, `component_record.py`, `stale_files.py` | ported |
| host_drift | 338 | hosts | cli, config, exits, files, host_audit, package_files, proc, prom | `host_audit.py` | ported |
| host_evidence | 1,200 | hosts | accounts, cli, config, dates, docker_containers, enforcement, exits, files, forbidden, gres_topology, job_cgroup, login_leftovers, login_load, proc, procfs, prom, unit_guard | - | ported |
| i18n | 216 | base | - | `site_facts.py` | ported |
| io_fairness | 168 | devices | blockdev, config, files, prom | `io_fairness.py` | ported |
| io_load | 238 | usage | cli, disk_report, exits, io_report, render, rules, slurm, usage | `storage_person.py` | ported |
| io_report | 358 | usage | disk_report, enforcement, i18n, render, slack, vocab | `nfs_stalls.py` | ported |
| io_usage | 539 | devices | blockdev, config, files, job_cgroup, proc, procfs, prom | - | ported |
| job_cgroup | 149 | base | procfs | - | ported |
| job_notice | 248 | notify | config, files, notices, render, slack, slurm, vocab | - | ported |
| journald | 86 | devices | cli, exits, files, proc, prom, tmpfiles_age | - | ported |
| ladder | 139 | reports | slurm, vocab | - | ported |
| ldap_backup | 260 | operations | config, proc, slurm_backup | - | ported |
| ldap_replication | 87 | operations | config, files, proc, prom | - | ported |
| live | 163 | base | - | - | ported |
| log_search | 56 | devices | cli, exits, files, prom | - | ported |
| login_leftovers | 565 | hosts | accounts, config, dates, enforcement, files, forbidden, job_cgroup, proc, procfs, prom | `people.py` | ported |
| login_load | 290 | hosts | cleanup, config, enforcement, files, forbidden, job_cgroup, login_leftovers, procfs, prom, slurm | - | ported |
| login_procs | 261 | hosts | accounts, blockdev, forbidden, job_cgroup, procfs | - | ported |
| login_reserve | 206 | devices | cli, exits, files, proc, service_budget, sizes | `slurm_conf.py` | ported |
| login_usage | 44 | usage | cli, rules, usage | - | ported |
| logins | 117 | storage | - | - | ported |
| mail | 96 | notify | config | - | ported |
| maintenance_window | 1,996 | operations | accounts, cards, cli, config, dates, enforcement, exits, files, i18n, job_cgroup, move_to_owners, notices, private_dirs, proc, prom, rich, slack, slurm, vocab | `maintenance_window.py` | ported |
| mariadb | 30 | base | proc | - | ported |
| metrics | 265 | devices | cli, exits, files, gres_topology, prom, site, slurm, vocab | `slurm_gpu_allocation.py`, `validate_monitoring.py` | ported |
| move_to_owners | 225 | storage | cli, config, exits, files, logins | - | ported |
| neighbour_metrics | 167 | hosts | cli, config, exits, files, proc, prom | - | ported |
| nfsd_usage | 223 | devices | cleanup, config, files, proc, prom | - | ported |
| node_recovery | 428 | operations | cli, config, enforcement, exits, files, proc, prom, slurm, vocab | - | ported |
| notices | 170 | notify | config, slack | `blocks.py`, `site_facts.py` | ported |
| package_copies | 68 | hosts | cli, host_audit, package_files | - | ported |
| package_files | 203 | hosts | - | `host_audit.py`, `staged_install.py`, `stale_files.py` | ported |
| package_mirror | 297 | operations | cli, config, dates, exits, files, proc, prom | - | ported |
| people_renumber | 662 | storage | cleanup, cli, config, exits, files, procfs | - | ported |
| person_alerts | 443 | usage | disk_report, enforcement, i18n, io_report, render, rules, slack, vocab | `site_facts.py` | ported |
| pin_watch | 109 | devices | files, prom | - | ported |
| power_policy | 381 | devices | config, files, proc, prom | - | ported |
| private_dirs | 583 | storage | accounts, cleanup, cli, config, exits, files, proc | - | ported |
| proc | 166 | base | - | `deepops_doctor.py`, `slurm_job.py`, `test_validation_scripts.py`, `validate_finetune.py`, `validate_k8s.py`, `validate_runai.py`, `validate_slurm.py`, `validate_user_paths.py` | ported |
| procfs | 94 | base | cleanup | - | ported |
| prom | 63 | base | - | `raid.py`, `user_paths_record.py` | ported |
| prometheus | 71 | base | exits, render | `job_qos_history.py`, `validate_monitoring.py`, `validate_user_paths.py` | ported |
| qos | 589 | usage | cli, config, render, rules, site, slurm, vocab | - | ported |
| raid_metrics | 417 | devices | cli, config, exits, files, prom, storcli | `raid.py` | ported |
| raid_policy | 482 | devices | cli, config, exits, raid_metrics, storcli | - | ported |
| record_archive | 250 | reports | cleanup, config, dates, files | - | ported |
| render | 834 | base | i18n | `blocks.py` | ported |
| rich | 618 | notify | - | `notices.py` | ported |
| rolling_updates | 545 | operations | cli, config, disk_report, exits, files, gpu_diag_idle, prom, prometheus, slurm, vocab | - | ported |
| rules | 1,216 | usage | config, dates, disk_report, emoji, enforcement, exits, i18n, io_report, notices, person_alerts, prometheus, qos, render, site, sizes, slurm, ssh_rate, submit_holds, usage_report, user_quota, vocab | `blocks.py`, `site_facts.py` | ported |
| scratch_space | 1,354 | storage | accounts, bot_serve, cleanup, cli, config, enforcement, exits, files, proc, prom, prometheus, render, slurm, vocab | - | ported |
| service_budget | 135 | devices | cli, exits, proc | - | ported |
| shadow_mirror | 125 | operations | config, proc | `directory.py` | ported |
| shared_data | 863 | storage | bot_serve, cleanup, cli, config, enforcement, exits, files, logins, proc, prom, prometheus, shared_data_adopt | `shared-data-watch.py` | ported |
| shared_data_adopt | 541 | storage | exits, files | `data_manifest.py` | ported |
| site | 81 | base | - | `config_lint.py`, `checks.py`, `readme.py`, `site_facts.py`, `validate_user_paths.py` | ported |
| site_usage | 356 | reports | cards, config, dates, prometheus, render, slack | - | ported |
| sizes | 282 | base | - | `byte_sizes.py`, `config_lint.py`, `validate_user_paths.py` | ported |
| slack | 1,525 | notify | cards, dates, files, prom, render, rich | `validate_monitoring.py` | ported |
| slack_apps | 299 | notify | cli, config, exits, files, prom, slack | - | ported |
| slurm | 945 | base | exits, proc, render, sizes, vocab | `slurm_conf.py`, `slurm_gres.py`, `slurm_node.py`, `slurm_snapshot.py`, `generate.py`, `site_facts.py`, `job_qos_history.py`, `validate_finetune.py`, `validate_slurm.py`, `validate_user_paths.py` | ported |
| slurm_backup | 596 | operations | cleanup, config, files, proc, prom | - | ported |
| slurm_share | 133 | operations | exits, slurm | - | ported |
| sq | 1,659 | queue | cli, dates, exits, gpu_live, live, qos, render, site, slurm, vocab | - | ported |
| ssh_rate | 365 | usage | accounts, config, dates, exits, files, prom, render | `site_facts.py` | ported |
| state | 188 | base | config, exits, files, mariadb | - | ported |
| status_mail | 305 | reports | config, files, mail, prometheus, site | - | ported |
| storage_scale | 101 | storage | - | `storage_scale.py` | ported |
| storcli | 102 | devices | exits, proc | - | ported |
| submit_holds | 186 | usage | cli, config, dates, disk_report, exits, files, prom, prometheus | `site_facts.py` | ported |
| submit_usage | 66 | usage | cli, rules, slurm, usage | - | ported |
| tls_expiry | 163 | devices | files, prom | - | ported |
| tmpfiles_age | 153 | devices | cleanup, prom | - | ported |
| unit_guard | 250 | hosts | - | `unit_guard.py` | ported |
| units_kept | 116 | hosts | exits, files, proc, unit_guard | - | ported |
| unix_http | 134 | hosts | proc | - | ported |
| usage | 240 | usage | cli, config, exits, prometheus, render, rules, site | - | ported |
| usage_bill | 549 | reports | accounting, config, dates, energy_ledger, files, mail, site, slurm, xlsx | - | ported |
| usage_report | 3,091 | reports | actions, cards, config, dates, disk_report, enforcement, files, fs_rule, i18n, io_report, ladder, login_procs, notices, person_alerts, proc, prom, prometheus, qos, render, rich, rules, scratch_space, site, site_usage, slack, slurm, ssh_rate, usage_bill, vocab | `job_qos_history.py` | ported |
| user_path_check | 142 | devices | cli, config, exits, files, proc, prom, state | - | ported |
| user_quota | 52 | usage | - | - | ported |
| vocab | 468 | base | - | `slurm_node.py`, `site_facts.py`, `slurm_job.py`, `test_validation_scripts.py`, `validate_slurm.py` | ported |
| xlsx | 137 | reports | - | - | ported |
<!-- port_map.py: end -->
