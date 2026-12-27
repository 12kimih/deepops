# Energy ledger

The energy ledger (`roles/energy_ledger`, `cluster_tools.energy_ledger`) records each
Slurm job's energy, day by day, and reports each lab's share of the cluster's energy
over a month. It runs on the first controller once a day and keeps its own files. The
usage bill (`roles/slurm_usage_report`) weighs CPU-hours and GPU-hours by fixed rates, or
with `slurm_usage_report_bill_by_energy: true` shares each lab's energy from this ledger. Turn it on with `slurm_enable_energy_ledger: true` (it needs the monitoring
stack, `slurm_enable_monitoring`) and deploy `playbooks/slurm-cluster/energy-ledger.yml`
with `-l` set to the first controller.

## What it reads

For each compute node (every Slurm node) and each minute of the day:

- **Wall power**, `host:wall_power_watts` (`roles/prometheus/files/rules/power.yml`): the
  ACPI power meter where the node has one, else the BMC's DCMI reading. A node with
  neither has no wall power; see [Monitoring](slurm-monitor.md). Every other host with a
  wall power (controllers, login nodes, storage) is a **shared host**.
- **Each GPU's energy**: the increase of its energy counter
  (`DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL`), else its board power times the minute.
- **The job holding each GPU**: Slurm's allocation (`slurm_gpu_allocated`, from
  `roles/slurm_metrics`) on the DCGM GPU it names (`host_gpu:dcgm_slurm_device:info`,
  `roles/prometheus/files/rules/slurm.yml`). That mapping exists only on nodes where
  Slurm's GPU index is proven to be the GPU DCGM reports (the alert
  GpuSlurmIndexUnproven says where it is not).

From Slurm's accounting (`sacct`, every run of every job that overlaps the day): each
run's nodes, allocated CPUs and GPUs, start and end. A job requeued or preempted has one
row per run, each for its own time. Steps run inside their job's allocation and are not
counted apart. A run on several nodes holds an even part of its CPUs and GPUs on each
(exact for whole nodes and for a single node).

Each node's **ratings** come from its `power_rating` fact (`roles/facts`), read from the
hardware: each GPU's enforced power limit (`nvidia-smi enforced.power.limit`), and each
CPU package's long-term limit (RAPL PL1, `/sys/class/powercap/intel-rapl:N`
`constraint_0`) shared among the logical CPUs online on it. A host whose hardware gives
none (a CPU without a RAPL package domain, a GPU without a driver that answers) needs
`energy_ledger_ratings` for that node.

## Three figures per run

Each run's row carries all three, computed by the same rules over the same minutes.

| Figure | What it is | When it fits |
|---|---|---|
| measured | Each GPU's measured energy to the run holding it; the rest of the node's wall energy (CPUs, memory, fans, disks, idle draw) split among the node's runs by allocated CPUs. | What a run used. It needs every GPU's metrics and their mapping to jobs; without them the figure is marked incomplete. A run that reserves GPUs and leaves them idle pays little. |
| rated | What the run held at its units' ratings: its GPUs' enforced limits and its CPUs' share of their package limit, times the time held. Nothing measured. | A tariff known in advance and independent of the monitoring; it ignores how a node's real draw compares with its ratings. |
| allocated | The node's measured wall energy split among its runs by their share of the node's rated power (figure 2's weights); the share no run held goes to the common pool. | What a run reserved, priced at what the node really drew: it charges an idle reserved GPU, and the runs and the pool add up to the measured total. The figure a bill by energy would use. |

The allocated figure of a node's runs plus its idle share equals its measured wall
energy for every minute that was measured; a node overbooked by its runs (more than its
rated power held) is shared among them without making energy.

A run accounting holds as running and the controller does not know (Slurm calls it a
runaway job) is charged like any other, day after day, and takes its share from the runs
really there. It cannot be told from one whose end slurmdbd has not received yet, so
nothing is left out of the figures: the report says how many there were, their hours and
what they were charged, and the alert EnergyLedgerUnknownRuns asks to look.

## The common pool

Energy no run is charged for:

- each compute node's unheld share (idle nodes and idle parts of nodes), by partition;
- the shared hosts' wall energy;
- the runs of maintenance, as a line of their own: a run in a maintenance reservation
  (one named in `energy_ledger_maintenance_reservations`, or any with Slurm's MAINT flag,
  such as the maintenance window's and gpu-diag-idle's) or in a partition only the
  administrators may use. The rule is the one the usage bill uses
  (`cluster_tools.accounting`).

`energy_ledger_pool_split` decides how the report shares it among the labs:

- `equal` (default): each day's pool is split equally among the labs active that day, a
  lab being active on a day when at least one of its members is (the people roster: a
  member counts until their `ends`). A lab that joins or leaves within the month shares
  by the days it was active. A day no lab was active keeps its pool unshared, shown in
  the report.
- `users`: the period's pool is split equally among the labs that ran at least one job in
  it, however small. Runs in maintenance and those of the bill's excluded logins do not
  count, nor does `(unassigned)`. With no such lab the pool stays unshared.
- `direct`: the period's pool is split in proportion to each lab's allocated energy.

A lab is the roster attribute `energy_ledger_group_attribute` (the same one the bill
groups by, `slurm_usage_report_bill_group_attribute`); with none, the Slurm account. A
person not in the roster on that day is `(unassigned)`. The labs active on a day and
each person's lab are kept in the day's file from its first computation, so a day
computed again after someone left still charges their lab, and someone who moves is charged
to each lab for their days in it. A mistake of the roster is no move: once it is corrected
there, `energy-ledger day --from DAY --to DAY --labs-of-now` puts everyone under their lab
of now on those days and computes nothing again. It would undo a real move within them.

## Gaps

A minute without a sample is interpolated between its neighbours when the gap is
`energy_ledger_max_gap_minutes` (5) or shorter; one at midnight has its neighbours in the
day before or after. A longer gap is not guessed: its energy
goes to no one and the day is marked incomplete, with the minutes missing per node. The
report charges a run its rated figure for the minutes its nodes were not measured, beside
its allocated one for those that were, and says how many kWh the ratings gave and on which
days; so does the bill. (A day computed before these minutes were kept apart gives such a
run its rated figure for the whole day; computed again it does not.) A
GPU node whose GPU metrics are missing has no measured figure that day; the rated and
allocated figures stand. A GPU run that no GPU names as its own (the mapping above is
missing) is marked as well. Neither makes the day incomplete, since no bill uses the
measured figure: the report has a line of its own for them. Which GPU a run holds is written
once a minute, so each run's first minute or two name no holder; the line says how many of a
node's minutes were those.

## Files and commands

`energy_ledger_dir` (`/var/lib/energy-ledger`) holds one JSON file per day under `days/`
and the monthly reports under `reports/`; `roles/slurm_backup` archives the directory
with the controller's other state. A day can be computed again while Prometheus keeps
its data (`prometheus_retention_time`); one it holds less of than when the day was
computed stays as it is. So does one whose file cannot be read or is damaged: computed
over, it would charge that day to the labs of today. Every command that needs it fails and
names the file, until it is put back from a backup or, with none, moved away:

```bash
sudo /usr/local/sbin/energy-ledger day /etc/energy-ledger.json --date 2026-01-31
sudo /usr/local/sbin/energy-ledger day /etc/energy-ledger.json --from 2026-01-10 --to 2026-01-31
sudo /usr/local/sbin/energy-ledger day /etc/energy-ledger.json --from 2026-01-10 --to 2026-01-12 --labs-of-now
sudo /usr/local/sbin/energy-ledger report /etc/energy-ledger.json --month 2026-01
sudo /usr/local/sbin/energy-ledger report /etc/energy-ledger.json --from 2026-01-10 --to 2026-02-09 --json
```

The daily timer (`energy_ledger_schedule`) computes yesterday and any day the ledger
lacks within `energy_ledger_catch_up_days`; a day that cannot be computed fails the run and
keeps none of the others back; on the 1st it writes the month that ended to
`reports/`, and fails where a day of it is missing. Its metrics (`energy_ledger_last_success_timestamp_seconds`,
`energy_ledger_month_kwh{lab,figure}`, `energy_ledger_month_incomplete_days`,
`energy_ledger_unknown_runs`, `energy_ledger_unknown_run_hours`) feed the GPU allocation
dashboard's last panels and the alerts EnergyLedgerStale and EnergyLedgerUnknownRuns.

## Report

Per lab: allocated kWh (direct), its common share, the total and its percent of all
labs' totals, with the measured and rated figures and their percents beside them for
comparison; then the pool by kind (idle per partition, shared hosts, maintenance) and
the days that were incomplete. `energy_ledger_bill_figure` names the figure a bill by
energy would use (default: none, all three shown).

With `slurm_usage_report_bill_by_energy: true` the bill's last table is this report's
totals over the bill's own period, mailed with it, and its hours go by the ledger's labs too,
each day's by the lab the person had that day; who has hours under two labs is named with the
day they changed. The runs of
`slurm_usage_report_bill_exclude` are part of the common pool. A day the ledger lacks
refuses the bill: compute it (`energy-ledger day --date`) and start the bill again.
