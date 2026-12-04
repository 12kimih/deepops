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
| `changed_conffiles` | hand | a package's conffile changed from what it ships (`dpkg --verify`) |
| `hand_apt` | hand | an apt run a person typed in the last `host_drift_apt_days` (apt's history; `host_drift_apt_tools` names the tools' command lines) |
| `pam` | hand | a `/etc/pam.d/common-*` line pam-auth-update wrote but the file no longer has, a record that differs from what it wrote, or `pam_systemd` where sshd adopts logins into Slurm jobs |
| `removed_packages` | info | packages removed but not purged |
| `orphan_modules` | info | `/lib/modules` trees no package owns |
| `deepops_unrecorded` | info | a file a deepops role wrote (its name or text says so) that no component record claims: the role's gap |

A link to a package's own file (a maintainer script's, such as landscape's motd) is
not a hand change. The slow kinds (`changed_conffiles`, `removed_packages`,
`orphan_modules`) are read every `host_drift_full_hours` (24) and reused between.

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
# config/host_vars/<host> (or group_vars)
host_drift_allowed:
  - {item: /etc/fstab.bak, reason: "the installer's copy, kept for reference"}
  - {item: "* apt install iotop", kind: hand_apt, reason: "a diagnostic tool"}
```

`item` is a shell pattern on the item as `host-drift show` prints it; `reason` is
required. An entry no item matches is counted (`host_drift_allowances_unused`, listed by
`show`), so the list never outlives its items unseen. What deepops' own roles write or
edit in place is no item: each role records it in the component record
(roles/component_record: `file:`, `dir:`, and `edit:` for a package's or the system's
file it edits in place, which is claimed and never removed), a component with its items,
any other role and the shared writers (an apt repository, a cluster command) with a
claim (`tasks_from: claim`).

## Metrics and alerts

`host_drift_items{kind,class}`, `host_drift_allowed_items{kind}`,
`host_drift_item_info{kind,item}` (at most `host_drift_info_limit` a kind),
`host_drift_allowances_unused`, `host_drift_last_full_timestamp_seconds` and
`host_drift_last_success_timestamp_seconds`. Rules: `roles/prometheus/files/rules/host-drift.yml`.

| Alert | Severity | When |
|---|---|---|
| `HostHandChanges` | warning | a hand-class kind other than `pam` has items for 10 minutes |
| `HostPamStackDrift` | warning | the PAM stack is not what pam-auth-update records |
| `HostDriftStale` | warning | no successful run for 3 hours |
| `HostDriftNeverReported` | warning | the unit is installed and never succeeded |
