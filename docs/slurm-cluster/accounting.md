# The Slurm accounting file

QoS, the account tree and every association's limits are declared in one file,
`slurm_accounting_file` (`config.example/files/slurm/accounting.yml`), and the people
in them come from the roster (`slurm_accounting_users: "{{ people_roster | people_accounting(hosts=slurm_cluster_hosts) }}"`,
[accounts.md](../deepops/accounts.md)). `playbooks/slurm-cluster/slurm-people.yml` makes the accounting database match it with `sacctmgr`
(`roles/slurm/library/slurm_accounting.py`); with `--check --diff` it shows the
commands first. A converged database plans no command.

```yaml
qos:
  high:
    priority: 30000
    preempt: [low]
    grp_tres: {gres/gpu: 8}           # in all, for the QoS
    max_tres_per_job: {gres/gpu: 4}
    max_submit_jobs_per_user: 200
defaults:
  member: {fairshare: 1, max_jobs: 8} # every association, unless its own says otherwise
accounts:
  team-a:
    parent: lab
    qos: [low, high]
    max_jobs: 16                      # per user, unless the member sets its own
    members: [alice, {user: bob, max_jobs: 2}]
```

## Teams and tiers

An account is a team and a QoS is a tier, the same for every team: `sbatch --qos=high` means one
thing to everyone, and a new team is one account, not another QoS that every partition, every
preemption list and every script must learn. Two limits this needs are not settings of Slurm's,
so they are keys of this file:

```yaml
qos:
  low:                                 # what a job naming none runs on (root's default_qos)
    priority: 10000
    flags: [DenyOnLimit]
    jobs: {cpu: {max_wall: 7-00:00:00}, gpu: {max_wall: 1-00:00:00}}
  high:
    priority: 30000
    preempt: [low]
    flags: [DenyOnLimit]
    jobs: {cpu: {max_wall: 1-00:00:00, max_cpus_per_user: 256}, gpu: {max_wall: 7-00:00:00}}
  project:                             # people of several teams, with GPUs of its own
    priority: 30000
    preempt: [low]
    flags: [DenyOnLimit]
    grp_tres: {gres/gpu:h100: 2}
    jobs: {gpu: {max_wall: 7-00:00:00}}
accounts:
  lab: {fairshare: 1, qos: [low, high], default_qos: low}
  team-a: {parent: lab, qos_gpus: {high: {a100: 8, h100: 4}}}
  team-b: {parent: lab, qos_gpus: {high: {a100: 4}}}
```

A project is a QoS and no account: its jobs run on their owner's own team account, so they
count in that person's fair share like any other, while the GPUs are counted by the QoS
(`grp_tres`). Its people are granted it by name (`people.yml`, `qos:`).

- **`jobs`** says which kinds of job a tier takes, `cpu` (without GPUs) and `gpu`, and what holds
  each: `max_wall`, and for `cpu` the CPUs one person's jobs hold at once (`max_cpus_per_user`).
  A kind left out is refused there. Slurm's `MaxWall` is one for both kinds: it gets the longest,
  and the submit policy holds each kind to its own, at submission and in an update. A QoS
  without `jobs` takes both, held by the settings below alone.
- **`qos_gpus`** says how many GPUs of each type the account's jobs of that tier hold at once, its
  sub-accounts' included. A type it does not name has no limit; `0` is none. `GrpTRES` on
  `gres/gpu` would count every job of the account, so preemptible `low` jobs would use up what
  `high` is to guarantee (`acct_policy.c` `_adjust_limit_usage`).
- **Both are counted by licenses** that nobody handles: the submit policy gives each GPU of such a
  job one `<qos>_<type>`, and each CPU of a job without GPUs one `cpu`, whatever the user asked
  for. The role declares them (`Licenses`, a million of each, so they never run out), tracks
  them (`AccountingStorageTRES`) and sets the limits (`GrpTRES=license/high_a100=8`,
  `MaxTRESPerUser=license/cpu=256`). `scontrol show assoc_mgr account=team-a flags=assoc` shows
  what is held.
- **A job over its team's limit waits** (`AssocGrpLicense`) until one of the team's ends, and
  stops no `low` job meanwhile. One that asks for more than the whole limit is refused at once,
  with the limit and whose it is. With several QoS to try (`--qos=high,low`) the licenses could
  be right for one alone, so such a GPU job is refused.
- **A project** that shares nothing with its members' teams is an account of its own with its own
  `fairshare`: it stands beside the people of the lab as one of them, its use lowers its own
  place and not its members'. With `qos: [high]` it brings them no second share of `low`.
- **`sq`, `qos` and `usage` show each team's quota** and what its jobs hold of it, and `sq` the team of
  each person and job. A team has one colour in all of them, by its place in this file, for the first
  eight teams; the name always stands in it.
- **A job that runs keeps its license**, so a limit changed later counts it. One submitted before
  the key was there has none and counts nowhere until it ends.

A person's own association settings are those of their roster entry,
`accounts: {team-a: {max_jobs: 2}}`, checked by `people.py check` with the same table.
Accounts every member holds alike, such as one per kind of node that the submit policy
charges (`slurm_job_submit_policy.accounts`), are the roster's `member_accounts`
(with `member_default_account`): a person added to the roster gets them, one who leaves
loses them, and a person's own options for one of them win.

## What each key means

Every setting `sacctmgr(1)` of the pinned Slurm has for a QoS, an association and an
account is a key, named after the option's long name in snake case
(`MaxTRESPU`, MaxTRESPerUser: `max_tres_per_user`). The tables below are generated from
the one table the module reads, compares and sets them by
(`plugins/module_utils/slurm_accounting_spec.py` `FIELDS`); `slurm_snapshot.py config`
drafts and reports by it too, so a setting it lacks shows there as not expressed.

- A key the table does not hold, or a value of the wrong kind, fails the run (and
  `people.py check`, for a member's options): a typo never passes as no limit.
- A limit left out is cleared (`-1`, a TRES map one TRES at a time), as is one a
  later version of the file drops. A description, an organization, an account's QoS
  and default QoS left out are left as they are; a member without its own QoS or
  default QoS has its account's, as Slurm resolves them.
- A count is a whole number. A time is a Slurm time (`MM`, `HH:MM:SS`, `D-HH:MM:SS`);
  `grace_time` is seconds. A TRES map is TRES to count (`{gres/gpu: 8, cpu: 64}`);
  memory (`mem`, `gres/gpumem`, a burst buffer) is MiB or carries a unit, `256G`,
  compared in MiB. The `*_mins` maps count TRES-minutes.
- `cpu` counts CPUs as Slurm does, threads where a core has several, not cores: on nodes
  of two threads a core, `{cpu: 256}` is 128 cores. Jobs are given whole cores (`CR_Core`),
  so the submit policy asks for each task's CPUs in whole cores
  (`job_submit.lua` `CORE_CPUS`), so a limit judges at submission the CPUs a job is
  allocated, and with `DenyOnLimit` refuses there one that could never start.
- Each TRES a limit names must be tracked (`AccountingStorageTRES`): slurmctld counts
  no other, so such a limit holds nothing and fails the run. With
  `require_gres_totals: true`, a maximum on a typed GPU (`gres/gpu:a100`) needs one on
  `gres/gpu`, at most the sum of the typed ones: a request naming no type counts
  against no typed limit.
- What a key does depends on `slurm.conf`, and Slurm takes a setting without effect
  without a word. The run refuses one, with the reason: a limit without `limits` (or
  `safe`, `all`) in `AccountingStorageEnforce`, a list of QoS that leaves out a declared
  one without `qos` there, a QoS that preempts without `PreemptType=preempt/qos`, a
  priority or a share whose `PriorityWeightQOS`, `PriorityWeightAssoc` or
  `PriorityWeightFairshare` is 0, Slurm's default.
- `defaults.account` and `defaults.member` state a setting once for every account
  (root aside) and every association; any setting may be defaulted but QoS (and an
  account's description).

- `preempt: all` is every other QoS the file declares, one added later too: for an
  emergency tier.

### QoS

<!-- BEGIN GENERATED: accounting-fields:qos -->
| Key | sacctmgr | Kind | Unset |
|---|---|---|---|
| `priority` | `Priority` | count | `0` |
| `preempt` | `Preempt` | names | none (cleared) |
| `preempt_mode` | `PreemptMode` | mode | `cluster` |
| `flags` | `Flags` | flags | none (cleared) |
| `grp_tres` | `GrpTRES` | TRES map | none (cleared) |
| `max_tres_per_user` | `MaxTRESPU` | TRES map | none (cleared) |
| `max_wall` | `MaxWall` | time (minutes) | none (cleared) |
| `usage_factor` | `UsageFactor` | number | `1.0` |
| `grace_time` | `GraceTime` | seconds | `0` |
| `preempt_exempt_time` | `PreemptExemptTime` | time (seconds) | none (cleared) |
| `grp_jobs` | `GrpJobs` | count | none (cleared) |
| `grp_jobs_accrue` | `GrpJobsAccrue` | count | none (cleared) |
| `grp_submit_jobs` | `GrpSubmitJobs` | count | none (cleared) |
| `grp_tres_mins` | `GrpTRESMins` | TRES map | none (cleared) |
| `grp_tres_run_mins` | `GrpTRESRunMins` | TRES map | none (cleared) |
| `grp_wall` | `GrpWall` | time (minutes) | none (cleared) |
| `limit_factor` | `LimitFactor` | number | none (cleared) |
| `max_jobs_accrue_per_account` | `MaxJobsAccruePA` | count | none (cleared) |
| `max_jobs_accrue_per_user` | `MaxJobsAccruePU` | count | none (cleared) |
| `max_jobs_per_account` | `MaxJobsPA` | count | none (cleared) |
| `max_jobs_per_user` | `MaxJobsPU` | count | none (cleared) |
| `max_submit_jobs_per_account` | `MaxSubmitJobsPA` | count | none (cleared) |
| `max_submit_jobs_per_user` | `MaxSubmitJobsPU` | count | none (cleared) |
| `max_tres_per_job` | `MaxTRES` | TRES map | none (cleared) |
| `max_tres_mins_per_job` | `MaxTRESMins` | TRES map | none (cleared) |
| `max_tres_per_account` | `MaxTRESPA` | TRES map | none (cleared) |
| `max_tres_per_node` | `MaxTRESPerNode` | TRES map | none (cleared) |
| `max_tres_run_mins_per_account` | `MaxTRESRunMinsPA` | TRES map | none (cleared) |
| `max_tres_run_mins_per_user` | `MaxTRESRunMinsPU` | TRES map | none (cleared) |
| `min_prio_threshold` | `MinPrioThresh` | count | none (cleared) |
| `min_tres_per_job` | `MinTRES` | TRES map (minimum) | none (cleared) |
| `usage_threshold` | `UsageThreshold` | number | none (cleared) |
| `description` | `Description` | text | left as it is |
<!-- END GENERATED: accounting-fields:qos -->

A preempted QoS without its own `grace_time` takes slurm.conf's `KillWait`, so a
preempted job gets as long to stop as one at its time limit.

### Associations: an account's and a member's

<!-- BEGIN GENERATED: accounting-fields:association -->
| Key | sacctmgr | Kind | Unset |
|---|---|---|---|
| `fairshare` | `Fairshare` | shares | `1` |
| `priority` | `Priority` | count | none (cleared) |
| `qos` | `QOS` | names | left as it is |
| `max_submit_jobs` | `MaxSubmitJobs` | count | none (cleared) |
| `grp_jobs` | `GrpJobs` | count | none (cleared) |
| `grp_jobs_accrue` | `GrpJobsAccrue` | count | none (cleared) |
| `grp_submit_jobs` | `GrpSubmitJobs` | count | none (cleared) |
| `grp_tres` | `GrpTRES` | TRES map | none (cleared) |
| `grp_tres_mins` | `GrpTRESMins` | TRES map | none (cleared) |
| `grp_tres_run_mins` | `GrpTRESRunMins` | TRES map | none (cleared) |
| `grp_wall` | `GrpWall` | time (minutes) | none (cleared) |
| `max_jobs` | `MaxJobs` | count | none (cleared) |
| `max_jobs_accrue` | `MaxJobsAccrue` | count | none (cleared) |
| `max_tres_per_job` | `MaxTRES` | TRES map | none (cleared) |
| `max_tres_mins_per_job` | `MaxTRESMins` | TRES map | none (cleared) |
| `max_tres_per_node` | `MaxTRESPerNode` | TRES map | none (cleared) |
| `max_wall` | `MaxWall` | time (minutes) | none (cleared) |
| `default_qos` | `DefaultQOS` | name | left as it is |
<!-- END GENERATED: accounting-fields:association -->

`max_jobs` counts a user's running jobs in the association, `max_submit_jobs` their
pending and running ones, `max_jobs_accrue` their pending ones that accrue age
priority; `max_tres_per_job`, `max_tres_mins_per_job` and `max_wall` hold each job,
`max_tres_per_node` each node of it. An account's hold its members and sub-accounts
that set none of their own (sacctmgr(1): "overridden if set directly on a user"); the
`grp_*` hold the association and its children together.

### Accounts

Besides `parent` (root by default) and `members`:

<!-- BEGIN GENERATED: accounting-fields:account -->
| Key | sacctmgr | Kind | Unset |
|---|---|---|---|
| `description` | `Description` | text | left as it is |
| `organization` | `Organization` | text | left as it is |
<!-- END GENERATED: accounting-fields:account -->

## Priority

One scale for every cluster, from deepops' `slurm.conf` defaults (`PriorityFlags`,
`PriorityWeightQOS`, `PriorityWeightFairshare`); a site states it again only to differ:

    priority = the QoS's priority + fair share (0 to 1000) - the job's --nice

| QoS | `priority` | A job there has |
| --- | --- | --- |
| `low` | 10000 | 10000 to 11000 |
| `high` | 30000 | 30000 to 31000 |
| `urgent`, the administrators' | 50000 | 50000 to 51000 |

- **The QoS priorities are the accounting file's.** The steps leave 20000 and 40000
  free for a tier between two, and `require_qos_tiers` fails a run in which one could reach the next. No tier
  is 0: Slurm keeps a job that waits at 1 or more, so there `--nice` would soon do nothing.
- **Fair share** is a rank, not an amount: who used the least lately has 1000, the next a step
  less. Use counts half after `PriorityDecayHalfLife` (Slurm's 7 days).
- **Waiting adds nothing** (`PriorityWeightAge`, Slurm's 0). Its points mean another number of
  ranks on each cluster, more the more people it has. Equal jobs go in the order they came.
- **Administrators first**: their account stands beside the lab's under `root` with
  `fairshare: 1000`, the lab's with `fairshare: 1`. Fair Tree compares the two accounts first,
  so the administrators' jobs lead their tier until they use a thousand times as much.
  The accounts below the lab's keep `fairshare: parent`, so its people compete one by one.
- **What a job uses** is the larger of its CPUs and its GPUs, each times the partition's
  `TRESBillingWeights` (`MAX_TRES`), not their sum. A GPU's weight at least the CPUs a GPU
  brings on any node makes a GPU cost the same everywhere, and leaves a job without GPUs to pay
  for its CPUs.

Slurm looks at the priority last. Before it come a QoS that may preempt the other job's, a
reservation, and the partition's `PriorityTier`. `sprio -l` shows each waiting job's parts.

## The QoS of a job that names none

Such a job takes its association's `default_qos`, which accounts and members inherit down
from the root account; where nothing gives one it falls to `normal`, a QoS of Slurm's own.
Give the root account the site's default and leave `normal` out of the file:

```yaml
accounts:
  root: {qos: [low, high], default_qos: low}    # root's own jobs run on it too
```

The deploy then writes it to `slurmdbd.conf` as `DefaultQOS`. Without that slurmdbd makes
`normal` anew at every start, whoever deleted it, and gives it to the root account of each
new cluster (`accounting_storage_mysql.c`; seen with 26.05.6 and 26.11.1). With
`slurm_accounting_prune: true` the run refuses a file that leaves out `normal` and gives
root no default, or one by which an account's or a member's jobs would fall to a QoS they
may not use.

## An emergency tier

An administrator who must test a node now cannot wait behind the queue. Give one QoS the
top priority and `preempt: all`, name it in every partition's `AllowQos`, and grant it to
each administrator:

```yaml
qos:
  urgent: {priority: 50000, preempt: all, max_wall: 1-00:00:00}
accounts:
  admin: {qos: [low], default_qos: low}
```

```bash
uv run scripts/deepops/people.py qos LOGIN --grant urgent --account admin --apply
```

On the account itself, every member of it holds the QoS, an administrator or not. The user
guide's tables leave out a QoS that administrators alone hold.

`sbatch -A admin -q urgent ...` then starts as soon as the jobs it preempts have ended:
each gets its QoS' `grace_time` and goes back to the queue to start over
(`PreemptMode=REQUEUE`), so ask for the fewest GPUs that do and have the container image
on the node's cache first. A job of the submit policy's own rules (GPU counts, interactive
jobs) is held to them on this QoS too, but where `gpus_per_node_by_qos` or
`interactive_gpu_qos` names it.

A job may be preempted any number of times. Slurm's own `MaxBatchRequeue` (5) counts each
preemption in which the job saved its state and exited by itself like a failed launch and
then holds the job (`launch failure limit exceeded requeued held`), so deepops sets it to
1000, no limit in effect. A job held before that goes on with `scontrol release <job>`.

A job that really fails at its launch does not need that count:

| What fails | What Slurm does |
|---|---|
| The node's prolog, or reading the user's environment | holds the job at the first failure (`launch failed requeued held`) and drains the node where the prolog failed |
| A SPANK plugin (ESPANK_JOB_FAILURE), as for a container that cannot be set up | ends the job; the node stays |
| `slurmstepd` before the script runs, for a reason of the node's | drains the node (`batch job complete failure`) and starts the job on another; `SlurmNodeOutOfService` tells of the node |

The first holds as long as `SchedulerParameters` has no `nohold_on_prolog_fail`; a site that
sets it gives `MaxBatchRequeue` a small number again.

## What the deploy removes

What the file and the roster do not list is reported (`unmanaged`) and left alone, and
`slurm_accounting_prune: true` deletes all of it. Without prune, three kinds go anyway,
so a person or a team taken out leaves nothing:

- **A listed user's other associations.** The roster states each person's accounts in
  full: an account taken from them (`people.py account <login> --remove A`) ends at the
  deploy, after their default account has moved to one they keep.
- **The associations of the people who left or are past their end**
  (`slurm_accounting_revoke`, by default `people | people_former(hosts=slurm_cluster_hosts)`). Leaving every account
  here, the user goes as a whole on this cluster, and sacctmgr removes the user's record
  too once no cluster holds an association of theirs.
- **An unlisted account left empty**: no member, and no sub-account that stays. It goes
  with its record (`delete account where name=A`), or on this cluster alone where another
  cluster in the database still has it. A user or account record that holds no
  association on any cluster goes as well: what removing an account with its members, or
  an account on one cluster, leaves behind.

One run removes at most a quarter of the cluster's associations and accounts
(`slurm_accounting_removal_limit: 0.25`, and always at least five): a plan that removes
more fails before it runs anything, in check mode too. A spec that lost its users (a
`slurm_accounting_users` that reads nobody) asks for exactly that. When a removal that
large is meant, read it with `--check --diff` and run once with
`-e slurm_accounting_removal_limit=1`.

A user's jobs keep running: an association they still run under is kept, with a warning,
and goes at the next deploy.

A QoS is the whole database's, not one cluster's, and slurmdbd takes a deleted one out of
every association without a word. So one the file does not list goes last, and only once no
cluster that runs has a use for it: an association, a partition (its own QoS, which no
association holds and no job names) or a reservation that names it, a job that waits or
runs. Until then it stays, and the run says what holds it, in the preview too. Of several
clusters converged together the last one deletes it. A QoS that `slurm.conf` names and the
file does not list fails the run: slurmctld does not start without it. Jobs that ended keep
its name in `sacct`.

A cluster the inventory does not have (the old name of a renamed one, or one an early
deploy made) is reported. `slurm_accounting_retired_clusters: [old-name]` deletes it, with
its associations and the accounts and users that only it had, unless a controller of it is
registered. The jobs it ran stay: `sacct -M old-name`.

### Renaming a QoS

Slurm changes the QoS of a waiting job and never of a running one, so an old name stays until
its last job has ended. `slurm_job_submit_policy.renamed_qos` (`{high_a: {qos: high}}`, with
`account:` where the new one is another account's) keeps the scripts that name the old one
running meanwhile and tells their owners the new name. A QoS a team had to itself becomes the tier
in the same way ([Teams and tiers](#teams-and-tiers)):

1. Declare the new QoS beside the old one in the accounting file, the accounts and the
   partitions' `AllowQos`; every QoS that preempts the new one preempts the old one as well.
   Name the new one alone in `slurm_job_submit_policy`, and deploy.
2. Move the waiting jobs, as root: `scontrol update jobid=<id> qos=<new>`, with
   the licenses the submit policy would give it where the job has none: `licenses=cpu:<CPUs>`
   on a CPU-only job (`cpu_job_license`), `licenses=high_a100:<GPUs>` where its team's GPUs are
   counted (`qos_gpus`). An array is named with its tasks alone,
   `366724_[86-92]`: `scontrol` refuses the `%9` that `squeue` writes after them. A job
   that is preempted or requeued later comes back on the old name and is moved the same way.
   The jobs that still run on a team's old QoS hold GPUs its account's limit does not count:
   lower the limit by as many (`sacctmgr modify account <team> set
   GrpTRES=license/high_a100=<rest>`) and raise it as they end, or the team gets both. `sq`,
   `qos` and `usage` show the lowered limit meanwhile. A deploy sets the limit the file says.
3. When `squeue` shows no job on the old name (`squeue --qos=<old> -t all`), take it out of
   the accounting file and `AllowQos`, and deploy. A deploy that finds a job still on it
   keeps it and says so.

Past jobs keep the old name in `sacct`; the usage reports count them all, under one name for
every QoS the site no longer has.

## The database server

slurmdbd keeps all of this in MariaDB, which `roles/mariadb` installs on the hosts of the
accounting database from MariaDB's own signed repository, the long-term series
`mariadb_branch` names, the same on Ubuntu (whose archive has MariaDB in universe, without
the security support main has) and on the RHEL family. `mariadb_branch: ""` takes the
distribution's.

A deploy never moves a server that runs. This does, one database host at a time, under
running jobs:

```bash
ansible-playbook -K playbooks/slurm-cluster/mariadb-upgrade.yml
```

It downloads every package the upgrade installs, takes a backup
(`slurm-backup@backup.service`; without one it refuses), stops slurmdbd and MariaDB,
installs the packages from the cache and starts both again. slurmctld keeps what it has for
slurmdbd meanwhile, a minute or two, however slow the mirror. An older series does not read
a newer one's data: the way back is that backup. With `--check` it lists what the upgrade
would install and remove, on a host that does not have MariaDB's repository yet too.

On the RHEL family MariaDB's packages (`MariaDB-server` and its parts) take the place of the
distribution's (`mariadb-server`), and a plugin of the distribution's server goes with it
(`mariadb-gssapi-server`). A setting the site put in `/etc/my.cnf.d/mariadb-server.cnf`
stays beside as `.rpmsave`; the other files there are read as before. The log goes to the
journal (`journalctl -u mariadb`).

A Galera cluster (three database hosts or more, every one of them up and in the run) goes
the way MariaDB's guide takes one: from each long-term series to the next, a host at a time
while the others serve, the one that holds the one-host services last
(`mariadb-galera-step.yml`, once per series, up to three in a run). Each host is waited for
until it is in step again before the next stops. A maintenance upgrade
(`playbooks/utilities/package-upgrade.yml`) takes the same steps when it upgrades MariaDB.

`-e mariadb_galera_together=true` takes them all at once instead
(`mariadb-galera-together.yml`): every server is backed up, they stop one after another, the packages are
upgraded side by side, straight to `mariadb_branch`, and the cluster starts again from the
last server to stop. It takes minutes, not a restart per host and series, and nothing
serves the database meanwhile: jobs run on, `sacct` and new associations wait, and the
one-host services stop until their lease is back. MariaDB's guide describes only the host
at a time.

## From a cluster deepops did not build

`scripts/deepops/slurm_snapshot.py config` drafts this file and the roster's accounts
from an export of the old database ([slurm-upgrade.md](slurm-upgrade.md)), each setting
by the same table; what it cannot state (an association on a partition, an
association's comment) is listed in its `NOT-EXPRESSED.txt`.
