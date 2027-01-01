# Hand changes on a host

`roles/host_drift` checks every hour what was changed on a host without a package or a
deepops role, and writes it as node_exporter metrics. A hand change shows nowhere until
someone looks, and the next deploy or package run may undo or redo it: once a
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
| `prompt_copies` | hand | `.dpkg-old`, `.dpkg-dist`, `.ucf-dist`, `.rpmnew`, `.rpmsave`, `.bak` and the like under `/etc` (see below) |
| `changed_conffiles` | hand | a package's conffile changed from what it ships (`dpkg --verify`, `rpm -Va`), unless a role records it as its edit or its own service rewrites it (`host_drift_data_conffiles`: a database the package ships as a conffile) |
| `hand_apt` | hand | an apt run a person typed in the last `host_drift_history_days` (apt's history; `host_drift_apt_tools` names the tools' command lines, see below) |
| `hand_dnf` | hand | a dnf run a person typed in the last `host_drift_history_days` (dnf's history database: a run with a command line, which dnf's API, used by Ansible's dnf module and dnf-automatic, never records, and without deepops' mark as its comment; `host_drift_dnf_tools` adds patterns of other tools' command lines) |
| `pam` | hand | a `/etc/pam.d/common-*` line pam-auth-update wrote but the file no longer has, a record that differs from what it wrote, or `pam_systemd` where sshd adopts logins into Slurm jobs; on the RHEL family each file `authselect check` finds edited outside authselect, or a `password-auth` line pam_slurm_adopt conflicts with (`pam_systemd`, `pam_localuser`) where sshd adopts logins |
| `apt_insecure` | hand | an apt setting that makes apt take what it cannot authenticate (apt-secure(8)), as `FILE: OPTION`: an apt.conf option apt reads as true (`APT::Get::AllowUnauthenticated`, `Acquire::AllowInsecureRepositories`, `Acquire::AllowWeakRepositories`, `Acquire::AllowDowngradeToInsecureRepositories`, `APT::Authentication::TrustCDROM`) by the file that names it, or a source's `trusted`, `allow-insecure`, `allow-weak` or `allow-downgrade-to-insecure` set to yes |
| `dnf_insecure` | hand | an enabled dnf repository that checks neither its packages' signatures (`gpgcheck`) nor its metadata's (`repo_gpgcheck`), its own or `dnf.conf`'s ("The default is False", dnf.conf(5)), as `FILE: [REPO] gpgcheck off` |
| `unclaimed_software` | hand | what stands right below the shared software tree (`sm_prefix`) that no component record claims, whole or in part: an install nothing updates and nothing removes. Looked for on one host, whose components install there: a Slurm cluster's primary controller, or each server of `server-cluster`, which has its own tree; the others have no count of this kind. An empty directory is none, nor what the filesystem keeps there itself (`.snapshots`, `lost+found`) |
| `removed_packages` | info | packages removed but not purged |
| `orphan_modules` | info | `/lib/modules` trees no package owns |
| `deepops_unrecorded` | info | a file a deepops role wrote (its name or text says so) that no component record claims: the role's gap |

A link to a package's own file (a maintainer script's, such as landscape's motd) is
not a hand change, nor is a file that says an installed package's script generated it
when that script names it (screen's tmpfiles entry), nor a backup such a script keeps to
put back when its package goes (systemd-resolved's copy of `/etc/resolv.conf`). The slow
kind (`changed_conffiles`) is read every `host_drift_full_hours` (24); between, each file
found then is read again, so one put back is no item; what a
package owns or a record claims is applied at every run, so a deploy that records a file
clears it at the next hourly run, not the next full one.

Each item keeps the time it was first seen. The items there at a host's first run (a
first deploy, or the first run of a version that keeps times) have none: they are the
standing list. An item that appears later is new for `host_drift_new_hours` (24), and
`sudo host-drift show` prints when each was first seen.

deepops' own apt runs are no hand change: each apt-get it runs carries
`-o DeepOps::Run=<role or program>` (`deepops_package_mark`, roles/deepops_paths; apt-get
accepts any `-o` option and apt records the command line in its history), and Ansible's
apt module, which no option of its own can mark, is known by its exact command line
(`/usr/bin/apt-get`, then its own options in its own order). A person's run that types
the module's options is still a person's. Runs from before the mark are settled like
any other item, by date (below).

A package upgrade leaves copies beside a configuration file: the version it replaced
(`.dpkg-old`, `.ucf-old`, adduser's `.update-old`; rpm's `.rpmsave`, `.rpmorig`), or its own
version beside a changed file (`.dpkg-dist`, `.ucf-dist`; rpm's `.rpmnew`). Ubuntu's installer
leaves the package sources it replaced (`.curtin.orig`). A replaced version goes; a package's
own goes once the file is what the installed package ships or a role's record claims
it. `package-copies.service` runs after each dpkg run and each dnf transaction
(roles/os_updates), so an upgrade cleans up after itself whoever ran it, and
`journalctl -u package-copies` keeps what each copy held. It leaves `.rpmsave` and `.rpmorig`:
there rpm put the host's own changed file, which the next host-baseline run settles;
the host-baseline run (roles/stale_files, rule type `prompt_copies`) does the same, and
also takes an editor's copy equal to its file. What stays is a hand change: a package's
version beside a file changed by hand, or a hand copy that differs, which a rule for that
host lets go once read (`stale_files_site_rules_here` in its host_vars). dpkg's working
files (`.dpkg-new`, `.dpkg-tmp`) are never touched. The lasting fix is the role's: a
setting written to a drop-in (`*.d/`) leaves the package's file as shipped, and no
upgrade leaves a copy.

`playbooks/generic/leftovers.yml` runs only these removals, without the rest of
host-baseline: no package goes, no service restarts, no reboot.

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
  - {item: /etc/systemd/logind.conf, kind: changed_conffiles, until: "2027-01-31",
     reason: "a hand setting until the role that owns it is deployed"}
```

`item` is a shell pattern on the item as `host-drift show` prints it; `reason` is
required. An entry no item matches is counted (`host_drift_allowances_unused`, listed by
`show`), so the list never outlives its items unseen. `until` (optional, `YYYY-MM-DD` on
the host's calendar) is the last day an entry holds: after it the entry accepts nothing,
its items report again (with `HostHandChanges` a day later; an item there before is never
new), and `show` lists it as `allowance_expired` (`host_drift_allowances_expired`).

A hand copy the site lets go is declared for removal in `stale_files_site_rules` (every
host) or `stale_files_site_rules_here` (one host), the rule types of
`roles/stale_files/library/stale_files.py` (`files` with `dirs` and a `pattern` on the
name, `glob`); the host-baseline run removes what they match, once (a later run finds
nothing). A path a package owns, a build's manifest lists or a component record claims
stops that run before anything is removed, naming it: the site's rules carry
`owned: refuse`. A unit file under `/etc/systemd/system` among them is stopped and
disabled before it goes, its timer or socket first. Before that, `playbooks/utilities/stale-files-diff.yml` shows what each
package's configuration file changed by no role sets, and each path the rules match against the file it shadows (by its name: a `.bak` or editor
copy, a dated copy such as `name.2025-01-31` or `name.20250131_120000`, Ansible's backup)
as a unified diff in the run's record, read-only; a copy or file not readable by everyone
(a secret's mode) or under `stale_files_diff_skip` is named and never shown. What deepops' own roles write or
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
`host_drift_allowances_unused`, `host_drift_allowances_expired`,
`host_drift_last_full_timestamp_seconds` and
`host_drift_last_success_timestamp_seconds`. Rules: `roles/prometheus/files/rules/host-drift.yml`.

| Alert | Severity | When |
|---|---|---|
| `HostHandChanges` | warning, class `backlog` | one alert a hand-class kind other than `pam`, `apt_insecure` and `dnf_insecure` that has items on any host for a day: its value the hosts, its evidence each item with the hosts it is on (at most 15, the rest counted) |
| `HostHandChangeNew` | warning | an item of a kind a person makes (`unowned_config`, `unit_overrides`, `changed_conffiles`, `hand_apt`, `hand_dnf`, `unclaimed_software`) appeared on a host since its first run, for 10 minutes |
| `HostPamStackDrift` | warning | the PAM stack is not what its PAM writer (pam-auth-update, authselect) records |
| `HostAptAcceptsUnsigned` | warning | apt accepts packages it cannot authenticate (`apt_insecure`), for 10 minutes |
| `HostDnfAcceptsUnsigned` | warning | dnf accepts packages it cannot authenticate (`dnf_insecure`), for 10 minutes |
| `HostDriftStale` | warning | no successful run for 3 hours |
| `HostDriftNeverReported` | warning | the unit is installed and never succeeded |
