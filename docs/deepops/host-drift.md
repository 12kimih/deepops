# Hand changes on a host

`roles/host_drift` checks every hour what was changed on a host without a package or a
deepops role, and writes it as node_exporter metrics. A hand change shows nowhere until
someone looks, and the next deploy or package run may undo or redo it: on 2026-12-02 a
hand edit had kept `pam_systemd` off on the compute nodes, `pam-auth-update` still
recorded it on, and break_glass's run of that tool put it back on every node, so SSH
logins left their jobs' cgroups.

Switch: `slurm_enable_host_drift` (component `host_drift`), on for every host of the
cluster by default. Playbook: `playbooks/generic/host-drift.yml`. The check is
`cluster_tools.host_drift` on `plugins/module_utils/host_audit.py`, the same audit core
the on-demand report `playbooks/utilities/stale-files.yml` uses (the module ships in the
cluster_tools package beside its own modules).

## What it finds

| Kind | Class | What |
|---|---|---|
| `unowned_config` | hand | a file in `host_audit_config_dirs` (roles/deepops_paths: profile.d, cron, sudoers.d, apt, sysctl.d, modprobe.d, udev, `/usr/local/{bin,sbin,libexec}`, ...) no package owns and no component record claims |
| `unit_overrides` | hand | a unit file or drop-in under `/etc/systemd/system` no package owns |
| `prompt_copies` | hand | `.dpkg-old`, `.ucf-dist`, `.bak` and the like under `/etc` that still differ from the file they sit beside (see below) |
| `changed_conffiles` | hand | a package's conffile changed from what it ships (`dpkg --verify`), unless a role records it as its edit or its own service rewrites it (`host_drift_data_conffiles`: a database the package ships as a conffile, such as Dex's) |
| `hand_apt` | hand | an apt run a person typed in the last `host_drift_apt_days` (apt's history; `host_drift_apt_tools` names the tools' command lines, see below) |
| `pam` | hand | a `/etc/pam.d/common-*` line pam-auth-update wrote but the file no longer has, a record that differs from what it wrote, or `pam_systemd` where sshd adopts logins into Slurm jobs |
| `removed_packages` | info | packages removed but not purged |
| `orphan_modules` | info | `/lib/modules` trees no package owns |
| `deepops_unrecorded` | info | a file a deepops role wrote (its name or text says so) that no component record claims: the role's gap |

A link to a package's own file (a maintainer script's, such as landscape's motd) is
not a hand change. The slow kinds (`changed_conffiles`, `removed_packages`,
`orphan_modules`) are read every `host_drift_full_hours` (24) and reused between; what a
package owns or a record claims is applied at every run, so a deploy that records a file
clears it at the next hourly run, not the next full one.

Each item keeps the time it was first seen. The items there at a host's first run (a
first deploy, or the first run of a version that keeps times) have none: they are the
standing list. An item that appears later is new for `host_drift_new_hours` (24), and
`sudo host-drift show` prints when each was first seen.

deepops' own apt runs are no hand change: each apt-get it runs carries
`-o DeepOps::Run=<role or program>` (`deepops_apt_mark`, roles/deepops_paths; apt-get
accepts any `-o` option and apt records the command line in its history), and Ansible's
apt module, which no option of its own can mark, is known by its exact command line
(`/usr/bin/apt-get`, then its own options in its own order). A person's run that types
the module's options is still a person's. Runs from before the mark are settled like
any other item, by date (below).

A package upgrade leaves a prompt copy beside a configuration file someone changed: its
own version as `.dpkg-dist` or `.ucf-dist`, or the old file as `.dpkg-old`. The
host-baseline run (roles/stale_files, rule type `prompt_copies`) removes a copy that
holds nothing the host lacks: one equal to the file, or a package's offer beside a file
that is already what the installed package ships. One that still differs stays in this
list until a person has read it; then a rule for that host lets it go
(`stale_files_site_rules_here` in its host_vars). The lasting fix is the role's: a
setting written to a drop-in (`*.d/`) leaves the package's file as shipped, and no
upgrade leaves a copy.

`sudo host-drift show` on the host prints the last run's whole list, by kind, and the
allowances that matched nothing.

## Settling an item

Each item goes one of three ways: the role that should own it takes it over (its
setting or template), it goes (`stale_files_site_rules`, then
`playbooks/utilities/stale-files.yml` or the role that removes it), or the site accepts
it as it is:

```yaml
# config/group_vars/<group>: every host of the group
host_drift_allowed:
  - {item: "* apt install iotop", kind: hand_apt, reason: "a diagnostic tool"}
# config/host_vars/<host>: that host's own, beside the group's
host_drift_allowed_here:
  - {item: /etc/fstab.bak, reason: "the installer's copy, kept for reference"}
```

`item` is a shell pattern on the item as `host-drift show` prints it; `reason` is
required. An entry no item matches is counted (`host_drift_allowances_unused`, listed by
`show`), so the list never outlives its items unseen. What deepops' own roles write or
edit in place is no item: each role records it in the component record
(roles/component_record: `file:`, `dir:`, and `edit:` for a package's or the system's
file it edits in place, which is claimed and never removed), a component with its items,
any other role and the shared writers (an apt repository, a cluster command) with a
claim (`tasks_from: claim`). `tests/host-drift/test_role_claims.py` holds every file a
role writes where this report looks to the role's record declaration.

A role writes its record when it runs. One the site holds back from its deploy
(`deepops_deploy_holds`) records what it writes without running: its `tasks/claim.yml`
holds only its claims, and `playbooks/utilities/record-claims.yml` runs them alone,
writing the record and nothing else.

## Metrics and alerts

`host_drift_items{kind,class}`, `host_drift_new_items{kind,class}`,
`host_drift_allowed_items{kind}`, `host_drift_item_info{kind,item}` (at most
`host_drift_info_limit` a kind, the new ones first),
`host_drift_new_item_timestamp_seconds{kind,item}` (when each new item was first seen),
`host_drift_allowances_unused`, `host_drift_last_full_timestamp_seconds` and
`host_drift_last_success_timestamp_seconds`. Rules: `roles/prometheus/files/rules/host-drift.yml`.

| Alert | Severity | When |
|---|---|---|
| `HostHandChanges` | warning, class `backlog` | one alert a hand-class kind other than `pam` that has items on any host for a day: its value the hosts, its evidence each item with the hosts it is on (at most 15, the rest counted) |
| `HostHandChangeNew` | warning | an item of a kind a person makes (`unowned_config`, `unit_overrides`, `changed_conffiles`, `hand_apt`) appeared on a host since its first run, for 10 minutes |
| `HostPamStackDrift` | warning | the PAM stack is not what pam-auth-update records |
| `HostDriftStale` | warning | no successful run for 3 hours |
| `HostDriftNeverReported` | warning | the unit is installed and never succeeded |
