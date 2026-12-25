# Upstream conformance records

Every piece of external software a role installs is to be installed and run the way
its own official documentation for the pinned version says. A conformance record
writes down which documents were read for which version, what they require, what in
the code meets each requirement, and what the role assumes about the software. The
gate in `scripts/check.sh` keeps the record and the code together: when a pin moves,
a variable or task is renamed, or a switch is added, the check fails until the record
is updated.

The records are in `conformance/`, one file per component of the registry
(`deepops_component_registry` or `deepops_managed_roles` in
`roles/deploy_defaults/vars/main.yml`; a role directory for pins outside a
component, such as the validation images in `roles/deploy_defaults`). A file holds one
record per upstream package the component installs.

```bash
scripts/deepops/conformance.py check               # the gate
scripts/deepops/conformance.py open                # the open requirements, soonest date first
scripts/deepops/conformance.py list                # every record, and components without one
scripts/deepops/conformance.py bump enroot VERSION # what to re-read before moving a pin
```

## What the gate refuses

- A version pin in the roles without a record: every `# upstream:` pin
  (`scripts/deepops/upstream.py`) and every pinned image
  (`scripts/deepops/image_pins.py`) under `roles/`.
- A record whose `version` is not what its pin says now. A feature release needs the
  record refreshed; a patch release needs a `patches:` entry naming its release notes.
  The failure prints the release notes URL and every document of the record, with
  the version in its URL replaced by the new one where the URL names it.
- A code anchor that no longer resolves.
- A default of a recorded role that switches what the role installs or enables
  (a boolean, or a name ending in `_packages`, `_package`, `_plugins`, `_modules`,
  `_features`, `_caps`, `_capabilities`) that no requirement or assumption names.
- A conforming requirement on such a default (a value, not a Jinja expression over
  others) without `expect`, or an `expect` of a conforming requirement that the code
  does not meet.
- A requirement that a user command needs, judged `deviates` or `not-applicable`.
- An `open` requirement past its date in a component the change touches
  ([Deadlines](#deadlines)); in any other component it is a warning line.
- A parked component that a config switches on ([Parked components](#parked-components)).

The rule on defaults is what catches a role that leaves out a package the installation
guide lists for a user operation: the package switch must be named by a requirement
quoting the guide, a conforming requirement states the value the guide asks for, and a
user command that needs it cannot be argued away as a deviation. The tests in
`tests/conformance` show each refusal; the first version of enroot's record, run on
the tree before the `enroot_install_caps` fix, failed with
`caps-package: expects enroot_install_caps true, the code has false`.

## A record

```yaml
---
upstreams:
  - name: enroot
    pin: roles/enroot/defaults/main.yml#enroot_version   # file#key: the tool reads it
    scheme: semver
    version: "4.2.1"                 # the version this record was written for
    roles: [enroot]                  # the roles whose code it judges
    release_notes: https://github.com/NVIDIA/enroot/releases/tag/v4.2.1
    documents:                       # every official document read, for this version
      - {url: https://raw.githubusercontent.com/NVIDIA/enroot/v4.2.1/doc/installation.md,
         title: Installation, read: 2026-12-06}
    patches:                         # patch releases acknowledged since (optional)
      - {version: "4.2.2", notes: <release notes URL>, read: <date>, note: <what changed for us>}
    requirements:
      - id: caps-package
        text: The +caps package "Grants extra capabilities to unprivileged users ..."
        source: https://raw.githubusercontent.com/NVIDIA/enroot/v4.2.1/doc/installation.md
        code: [roles/enroot/defaults/main.yml#enroot_install_caps]
        expect: {enroot_install_caps: true}    # or {var: {contains: [...], excludes: [...]}};
                                               # per OS family: {contains: {Debian: [...]}}
        verdict: conforms            # conforms, deviates, not-applicable, open
    assumptions:                     # what the role relies on that is not a requirement
      - id: helpers-capset
        kind: file-capability        # config-path, service, port, file-capability,
                                     # maintainer-script, path, other
        text: Both image helpers always call capset for their capabilities.
        source: https://raw.githubusercontent.com/NVIDIA/enroot/v4.2.1/bin/enroot-aufs2ovlfs.c
        code: [roles/enroot/vars/main.yml#enroot_helper_capabilities]
    commands:                        # what users run with it
      - {command: "enroot import docker://IMAGE", needs: [caps-package], smoke: <anchor>}
    own_settings:                    # booleans that are deepops' own, with the reason
      <variable>: <why it is no upstream capability>
```

- `pin`: `path#key`. In a YAML file the key is a top-level variable (a dotted path
  for scheme `distro`); elsewhere (a Dockerfile) it is text on the pinned line. The
  version is the value, an image's tag, or the newest match of `version_from` (a
  regular expression with one group, over the variable's lines).
- `scheme`: `semver` and `calendar` (the first two numbers name a feature release; a
  change in the rest is a patch), `paired` (two versions joined by `-`, both patches),
  `branch` (every change is a feature release: a driver branch), `distro` (the pin is
  `roles/platforms/vars/main.yml#deepops_platforms`, read as the platforms the
  record's `roles` are ported to ([Platforms](platforms.md)), or a mapping keyed by
  platform, such as the platforms the Slurm packages are built for,
  `roles/slurm/defaults/main.yml#slurm_build_images`; `version` lists the
  platforms the record was written for, `unaudited` the others, with
  `unaudited_reason`). A package taken from the distribution without a version pin is
  each platform's own package: its record uses `distro`, and a role ported to a new
  platform needs the record read again for it, from that distribution's documents. A
  platform the role is still pending on may be named already: the documents are read
  first, and the scenarios pass after.
  `packages` (a package name per platform of the record) with `upstream` (where its
  project's releases are published, as a pin's upstream line: `git` or `pypi`) lets
  `scripts/deepops/upstream.py --distro` show how far the distribution's version is
  behind ([Component versions](versions.md)).
- `source`: a document of the record (its `#anchor` is kept), or `observed: <what was
  run and on which release>` for a fact read from an installed package.
- Code anchors: `path`, or `path#name`, where the name is a variable or any key of a
  YAML file, or the name of a task, handler or play in it; in any other file, text it
  holds. Prefer variables and task names to text: they move less.
- `verdict: deviates` and `not-applicable` need `reason`. `open` is a reported
  finding being fixed: it needs `finding` (the report's id), and passes until its date
  ([Deadlines](#deadlines)): `class: risk` for a finding its report rated a risk, and
  `until` (a date) to be due before its class's date. `open` lists them; a fix sets
  the verdict.
- `audit: pending` with `reason`: the record tracks the version only (no documents
  read yet). A pin move then reminds whoever moves it that this is the moment to write
  the record. `list` shows every pending record.
- `commands[].smoke`: an anchor in the validator that runs the command as a user
  (`scripts/validation`), when one exists. `bump` prints the commands to try after
  an upgrade, and the user-path steps that prove the component: the registry's
  `user:` list for it (`roles/deploy_defaults/vars/main.yml`), which the suite in
  `scripts/validation/validate_user_paths.py` runs.

## Where a package comes from

Each piece of software is taken from the first of these that has it, so its security
fixes reach the hosts without deepops in the way:

1. The distribution, for the operating system's own parts (the kernel, systemd,
   OpenSSH, sudo, SSSD, nftables, chrony): its maintainers backport security fixes and
   the hosts' unattended updates install them. A newer release comes with the next
   platform (a `distro` record).
2. The project's own signed package repository, where it has one (nginx.org, Docker,
   NVIDIA, Grafana): the repository's key is pinned by checksum.
3. The project's own release files, pinned by checksum, for what the distribution ships
   without security support (Ubuntu's universe) and the project publishes itself
   (fail2ban's signed `.deb`, TigerVNC's packages).

`upstream.py --distro` shows what tier 1 lags behind, so a package that should move to
tier 2 or 3 is seen.

## Deadlines

An open requirement is due on its class's date in `conformance/deadlines.yml`, the one
file that sets them (`due:`, a date for each class), or on its own `until` when that is
earlier (never later: the class's date holds for every item of it):

| Class | Which items | Set by |
|---|---|---|
| `user` | a requirement a user command needs (`commands[].needs`) | derived |
| `risk` | a finding its report rated a risk | `class: risk` on the item |
| `other` | every other open requirement | the default |

Past its date, an item fails a change that touches its component: the record's file,
a file under one of its `roles`, its pin's file, or a file one of its code anchors
names. The change is what differs from the merge base with `origin/main`, staged,
unstaged and untracked files included; where git cannot say (no `origin/main`), every
component counts as touched. For a change that touches none of that, the item is a
`warning:` line, which `scripts/check.sh` shows although the step passes. Nothing past
its date: nothing is said.

## Parked components

A component no site deploys by default can be parked: a `parked:` mapping at the top
of its file, beside `upstreams:`.

```yaml
parked:
  reason: "off unless a Kerberos realm is set"
  switch: "{{ kerberos_client_realm_name | length > 0 }}"  # only where the registry has none
```

Its open requirements have no date, and the check's `summary:` lines name it with its
open count. The switch is the registry's (the component's `rules` in
`roles/deploy_defaults/vars/main.yml`), or, for a managed role the registry does not
switch, the record's own `switch`. The gate renders each switch for every host of
`config.example` and of the site config (`DEEPOPS_CONFIG_DIR`, else `config/`), as a
deploy resolves its settings (a config with no hosts: its `all` group); where one
renders true, or needs what only a host knows, the check fails until `parked:` is taken
out and the items have their dates again. A parked component with no switch at all (a
playbook run by hand) is said so in the summary: un-park it before running it.

## Adding a component

1. Read the component's official documentation for the pinned version end to end:
   installation, prerequisites, configuration reference, upgrade notes, security
   notes, known issues, release notes.
2. Write `conformance/<component>.yml`: one requirement per documented requirement,
   prerequisite or recommended practice, with the code that meets it; an assumption
   for each fact the role relies on (the config path the image reads, the service
   name, default ports, file capabilities, what the package scripts do on upgrade and
   removal); the commands users run.
3. Run `scripts/deepops/conformance.py check`. It names every switch in the role's
   defaults that the record does not account for.

## Moving a pin

1. `scripts/deepops/conformance.py bump <component> <version>` prints whether the
   move is a patch or a feature release, the release notes and the documents to read
   for the new version, and every assumption and requirement by the document that
   states it.
2. A patch release: read the release notes; if they touch nothing in the record, add a
   `patches:` entry (a few minutes). Otherwise, or for a feature release: read the
   documents again, judge each requirement and assumption again, update `version`,
   each document's URL and `read` date, and clear `patches`.
3. Move the pin, run the check, and after deploying run the commands the record lists.

## Open requirements and pending records

<!-- BEGIN GENERATED: conformance -->
| Component | Upstream | Version | Record | Open (finding, due and class) |
|---|---|---|---|---|
| alertmanager | Alertmanager | `v0.35.0` | 12 requirements | `idle-timeout-fix` (monitoring Alertmanager STALE-VERSION (v0.35.1 idle timeout fix), 2027-01-05 other)<br>`api-auth` (monitoring Alertmanager RISK (unauthenticated API open to users), 2026-12-31 risk)<br>`reload` (monitoring Alertmanager DEVIATION (restart instead of reload), 2027-01-05 other) |
| apptainer | Apptainer | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| ara_server | ARA Records Ansible (server) | `1.8.0` | 7 requirements |  |
| bmc | ipmitool | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 13 requirements | `fan-mode` (Supermicro publishes no reference of its raw fan mode command, 2027-01-05 other)<br>`cipher-suite` (os-base BMC cipher suite pinned to 3: its reason is an unverified claim contradicted by lanplus.c, 2027-01-05 other)<br>`exec-quotes` (os-base BMC unverified claim (exec honours only double quotes), 2027-01-05 other)<br>`kcs-password-format` (cannot verify: the IPMI 2.0 specification could not be fetched (KCS without credentials, 16 or 20-byte passwords), 2027-01-05 other)<br>`raw-layouts` (cannot verify: the IPMI 2.0 specification could not be fetched (raw command layouts), 2027-01-05 other) |
| bmc | systemd-shutdown (cold reboot hook) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 3 requirements | `parallel-mdadm` (cannot verify: whether a cold-reboot host has an external-metadata RAID array (the node was unreachable), 2027-01-05 other) |
| break_glass | pam_exec, pam-auth-update and authselect | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements |  |
| bubblewrap | bubblewrap (Ubuntu package) | `ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| bubblewrap | bubblewrap (Rocky Linux package) | `rocky-9, rocky-10` | 2 requirements |  |
| chrony | chrony | `ubuntu-24.04, ubuntu-26.04` | 13 requirements |  |
| chrony | chrony (Rocky Linux package) | `rocky-9, rocky-10` | 15 requirements |  |
| cluster_bot | slack-bolt | `1.31.1` | 2 requirements |  |
| cluster_bot | slack-sdk | `3.53.0` | 3 requirements |  |
| cluster_bot | ruamel.yaml | `0.19.1` | 1 requirements |  |
| cluster_sudoers | sudo | `ubuntu-24.04` | 6 requirements |  |
| cluster_sudoers | sudo (Rocky Linux package) | `rocky-9, rocky-10` | 8 requirements |  |
| cluster_sudoers | sudo-rs, and the original sudo beside it (Ubuntu 26.04 packages) | `ubuntu-26.04` | 5 requirements |  |
| cluster_tools | systemd resource control (slices, set-property) | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| coredump | systemd-coredump | `ubuntu-24.04, ubuntu-26.04` | 7 requirements | `stored-cores-age` (monitoring coredump CONTRADICTS-DOCS (cores stay two weeks), 2027-01-05 other)<br>`job-core-limit` (monitoring coredump unverified claim (job core size limit), 2026-12-31 user)<br>`user-path` (monitoring coredump NO-SMOKE-TEST (user path), 2026-12-31 user) |
| coredump | systemd-coredump (Rocky Linux package) | `rocky-9, rocky-10` | 6 requirements |  |
| crash_restart | Linux and systemd (restart after a crash) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| cuda | CUDA toolkit (system, the driver branch's CUDA major) | `620` | 5 requirements | `repo-driver-packages` (nvidia F12, 2027-01-05 other) |
| cuda_host_compiler | CUDA host compilers (each platform's GCC packages) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| cuda_toolkit | CUDA Toolkit (runfiles) | `13.5.0` | 14 requirements |  |
| dcgm | DCGM (major in the package name) | `4` | 16 requirements |  |
| dcgm | DCGM installation on each platform (CUDA repository, apt and dnf) | `rocky-10, rocky-9, ubuntu-24.04` | 10 requirements |  |
| dcgm_exporter | dcgm-exporter | `4.7.0-4.9.0-distroless` | 6 requirements | `host-engine` (nvidia F17, 2027-01-05 other)<br>`profiling-conflict` (nvidia F16, 2026-12-31 user)<br>`claim-counters-file` (nvidia F21 unverified claim (G-C5), 2027-01-05 other)<br>`claim-host-label` (cannot verify: the series carry instance, no Hostname label was present to check (nvidia G-C4), 2027-01-05 other) |
| default_target | systemd (the default target) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| deploy_defaults | NGC CUDA container (validation) | `13.5.1-base-ubuntu24.04` | pending |  |
| deploy_defaults | NGC PyTorch container (validation) | `26.12-py3` | pending |  |
| deploy_defaults | NCCL tests (validation) | `2.22.0` | pending |  |
| deploy_defaults | NGC TensorFlow container (validation) | `25.02-tf2-py3` | pending |  |
| deploy_defaults | Python container (validation) | `3.15-slim` | pending |  |
| deploy_defaults | Alpine container (user-path suite) | `3.25` | pending |  |
| disk_quota | quota tools (quota) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 13 requirements | `quotacheck-live` (storage D1, 2027-01-05 other)<br>`nfs-write-errors` (storage D2, 2026-12-31 user)<br>`io-class` (storage D3 unverified claim, 2027-01-05 other) |
| dns_resolver | unbound | `ubuntu-24.04, ubuntu-26.04` | 6 requirements | `upgrade-restart` (os-base D-F2, 2027-01-05 other) |
| dns_resolver | systemd-resolved | `ubuntu-24.04, ubuntu-26.04` | 5 requirements | `docker-resolv-conf` (os-base D-F5 unverified claim, 2027-01-05 other) |
| dns_resolver | unbound (Rocky Linux package) | `rocky-9, rocky-10` | 3 requirements |  |
| dns_resolver | NetworkManager | `rocky-9, rocky-10` | 2 requirements |  |
| docker | Docker Engine | `29.10.0` | 16 requirements | `firewall-nft` (containers D3, 2027-01-05 other)<br>`login-credential-store` (containers D5, 2027-01-05 other) |
| easybuild | EasyBuild | `5.4.2` | 11 requirements |  |
| easybuild | setuptools (for EasyBuild) | `82.0.1` | pending |  |
| egress_policy | nftables | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 14 requirements |  |
| enroot | enroot | `4.2.1` | 21 requirements | `check-tool` (containers E5, 2027-01-05 other)<br>`credentials` (containers E2, 2026-12-31 user) |
| fail2ban | fail2ban | `1.1.1` | 12 requirements | `shared-address-ban` (identity F2B-1, 2027-01-05 other) |
| fail2ban | fail2ban (EPEL package) | `rocky-9, rocky-10` | 12 requirements |  |
| fs_usage | bpftrace | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 7 requirements |  |
| galera | MariaDB Galera Cluster | `ubuntu-24.04` | 8 requirements |  |
| gpu_operator | GPU Operator chart | `v26.7.3` | pending |  |
| gpu_operator | GPU Operator driver | `620.70.10` | pending |  |
| gpu_operator | GPU Operator on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 3 requirements |  |
| grafana | Grafana | `13.4.0` | 13 requirements | `provisioning-folders-claim` (monitoring Grafana unverified claim (provisioning and folders), 2027-01-05 other) |
| grafana | VictoriaLogs data source plugin | `0.36.1` | 2 requirements |  |
| grafana | Grafana's container on the host (SELinux, AppArmor, host firewall, the host's Python) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 3 requirements |  |
| host_baseline | apt (absent pins and package removal) | `ubuntu-24.04, ubuntu-26.04` | 9 requirements | `rc-purge-unguarded` (os-base HB-1, 2027-01-05 other)<br>`postrm-blind-spots` (os-base HB-2, 2027-01-05 other)<br>`guard-scope` (os-base HB-3, 2027-01-05 other)<br>`ufw-prerm` (os-base HB unverified claim (ufw prerm), 2027-01-05 other)<br>`xfs-remount` (os-base HB unverified claim (XFS remount), 2027-01-05 other) |
| host_baseline | dnf and rpm (package removal) | `rocky-9, rocky-10` | 11 requirements | `no-purge` (rpm scriptlets are not judged before a removal (EL port, 2026-12-10), 2027-01-05 other) |
| host_baseline | systemd-sysctl and procps sysctl (sysctl.d) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements | `key-syntax` (os-base sysctl key normalisation, 2027-01-05 other)<br>`coredump-postinst` (os-base sysctl core_pattern reset by systemd-coredump upgrade, 2027-01-05 other) |
| host_evidence | Linux cgroup v2 memory | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| hpcsdk | NVIDIA HPC SDK | `26` | 4 requirements |  |
| hpcsdk | NVIDIA HPC SDK (minor) | `9` | 1 requirements |  |
| ipmi_exporter | IPMI exporter | `v1.11.1` | 3 requirements | `local-metrics-container` (monitoring IPMI exporter DEVIATION (local metrics from a root container), 2027-01-05 other)<br>`remote-endpoint` (monitoring IPMI exporter DEVIATION (multi-target endpoint open), 2027-01-05 other) |
| job_scratch | xfsprogs and mdadm | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 4 requirements |  |
| journald | systemd-journald | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 10 requirements |  |
| k8s-internal-container-registry | twuni docker-registry chart | `2.1.0` | pending |  |
| k8s-internal-container-registry | Registry chart on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| k8s_gpu_feature_discovery | GPU Feature Discovery chart | `0.20.2` | pending |  |
| k8s_gpu_feature_discovery | GPU Feature Discovery on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| k8s_gpu_plugin | NVIDIA device plugin chart | `0.20.2` | pending |  |
| k8s_gpu_plugin | NVIDIA device plugin on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| k8s_nfs_client | nfs-subdir-external-provisioner chart | `4.0.18` | pending |  |
| k8s_nfs_client | NFS provisioner on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| kerberos_client | MIT Kerberos client (krb5-user) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements | `role-state` (identity KRB-1, parked other)<br>`selinux-package` (identity KRB-2 c, parked other) |
| ldap_server | OpenLDAP slapd | `ubuntu-24.04, ubuntu-26.04` | 17 requirements | `off-host-backup` (identity LDAP-4, 2027-01-05 other)<br>`server-side-expiry` (identity LDAP-3, 2027-01-05 other)<br>`hash-scheme` (identity LDAP-5, 2027-01-05 other)<br>`stop-before-purge` (identity LDAP-7 unverified claim, 2027-01-05 other) |
| ldap_server | 389 Directory Server | `rocky-9, rocky-10` | 18 requirements |  |
| lmod | Lmod | `9.5.1` | 21 requirements |  |
| local_tmp | systemd mounts and util-linux wipefs (systemd, util-linux) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 8 requirements |  |
| locale | glibc locales, locale.conf and the time zone (Rocky Linux packages) | `rocky-9, rocky-10` | 3 requirements |  |
| locale | glibc locales, locale.conf and the time zone (Ubuntu packages) | `ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| log_search | VictoriaLogs | `v1.57.0` | 8 requirements |  |
| log_search | rsyslog (the feed to VictoriaLogs) | `ubuntu-24.04, rocky-9, rocky-10` | 2 requirements |  |
| login_private_dirs | pam_namespace (libpam-modules, pam) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 8 requirements | `last-in-session` (storage L1, 2026-12-31 user) |
| login_shells | bash and zsh (Rocky Linux packages) | `rocky-9, rocky-10` | 5 requirements |  |
| login_shells | bash and zsh (Ubuntu packages) | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| maintenance | dnf (upgrade and reboot hint) | `rocky-9, rocky-10` | 6 requirements |  |
| mariadb | MariaDB Server | `12.3` | 7 requirements |  |
| miniforge | Miniforge | `26.11.0-0` | 6 requirements |  |
| mofed | NVIDIA DOCA (MOFED) | `3.2.3` | 3 requirements | `driver-after-ofed` (nvidia M3, parked other)<br>`install-guide` (nvidia 10.4 unverified claim (DOCA-Host installation guide not read), parked other) |
| mofed | nvidia_peermem (ships with the driver branch) | `620` | 2 requirements |  |
| netapp-trident | Trident | `26.10.2` | pending |  |
| netapp-trident | Trident operator chart | `100.2610.2` | pending |  |
| netapp-trident | Trident on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 2 requirements |  |
| netplan | netplan.io | `ubuntu-24.04, ubuntu-26.04` | 11 requirements | `try-rollback` (os-base N1, 2027-01-05 other)<br>`state-virtual-devices` (os-base N4, 2027-01-05 other)<br>`verify-revert` (os-base N5, 2027-01-05 other)<br>`arm-first-collect` (os-base N2, 2027-01-05 other)<br>`one-host-at-a-time` (os-base N3, 2027-01-05 other)<br>`reconfigure-blip` (cannot verify: networkctl(1) does not say whether reconfigure drops a link's addresses for a moment, 2027-01-05 other) |
| nfs | NFS server (nfs-kernel-server) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 17 requirements | `thread-signal` (storage N2 unverified claim, 2027-01-05 other)<br>`thread-memory` (storage N3 unverified claim, 2027-01-05 other)<br>`dirty-removal` (storage N5, 2027-01-05 other)<br>`oneshot-restart` (storage N1, 2027-01-05 other)<br>`network-tuning` (storage N4 unverified claim, 2027-01-05 other) |
| nfs_client | NFS client (nfs-common) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 5 requirements | `no-automount-home` (storage N8 unverified claim, 2027-01-05 other) |
| nfsd_usage | bpftrace | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 7 requirements |  |
| nginx | nginx packages | `1.30` | 3 requirements |  |
| nginx_docker_cache | docker-registry-proxy | `0.8.0` | 4 requirements | `no-proxy` (containers N1, parked other) |
| nhc | LBNL Node Health Check | `1.5.1` | 5 requirements | `cycle-claim` (scheduler S13 unverified claim, 2027-01-05 other) |
| nis_client | ypbind-mt | `ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| nis_server | ypserv | `ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| node_exporter | node_exporter | `v1.13.1` | 8 requirements | `tmpfiles-order-claim` (monitoring node_exporter unverified claim (tmpfiles ordering), 2027-01-05 other) |
| node_exporter | node_exporter's container on the host (AppArmor, SELinux, host firewall) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements |  |
| node_recovery | ipmitool | `rocky-9, ubuntu-24.04` | 4 requirements |  |
| node_user_policy | cronie, at, polkit and systemd user managers (Rocky Linux packages) | `rocky-9, rocky-10` | 5 requirements |  |
| node_user_policy | cron, at, polkitd and systemd user managers (Ubuntu packages) | `ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| nvidia-dgx | DGX driver branch (DGX OS 7's driver package, the Red Hat module stream) | `580` | 10 requirements | `system-packages` (nvidia X2, parked other)<br>`kernel-and-tools` (nvidia X3, parked other)<br>`driver-pinning` (nvidia X4, parked other)<br>`doca-ofed` (nvidia X8, parked other)<br>`persistenced-user` (nvidia 12.2 (persistenced as root), parked other)<br>`other-platforms` (cannot verify: the DGX Red Hat user guide was not read (nvidia section 12.1), parked other) |
| nvidia-mig-manager | mig-parted | `0.15.2` | pending |  |
| nvidia-mig-manager | MIG Manager package on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| nvidia-network-operator | Network Operator chart | `26.10.1` | pending |  |
| nvidia-network-operator | Kubeflow MPI Operator | `v0.8.2` | pending |  |
| nvidia-network-operator | Network Operator on each operating system | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| nvidia_container_toolkit | NVIDIA Container Toolkit | `1.20.2-1` | 12 requirements |  |
| nvidia_container_toolkit | NVIDIA Container Toolkit's distribution packages (prerequisites and libraries) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| nvidia_driver | NVIDIA GPU driver | `620` | 43 requirements | `return-thunk-blobs` (R620 precompiled objects without return thunks (kernel warning at load), 2027-01-05 other)<br>`hopper-vbios` (R620 release notes (Hopper VBIOS), 2027-01-05 other)<br>`repo-headers` (nvidia F7, 2027-01-05 other)<br>`archive-pin-reach` (nvidia F4, 2027-01-05 other)<br>`removal-list` (nvidia F5, 2027-01-05 other)<br>`profiling-counters` (nvidia F16, 2026-12-31 user)<br>`claim-module-license` (nvidia F9 unverified claim (C11), 2027-01-05 other) |
| openhpc_repos | OpenHPC 3.x repository (Rocky Linux 9) | `3.7` | 6 requirements |  |
| openhpc_repos | OpenHPC 4.x repository (Rocky Linux 10) | `4.2.1` | 6 requirements |  |
| openhpc_software | OpenHPC 3.x development components (Rocky Linux 9) | `3.7` | 5 requirements |  |
| openhpc_software | OpenHPC 4.x development components (Rocky Linux 10) | `4.2.1` | 5 requirements |  |
| openmpi | Open MPI | `5.0.11` | 4 requirements | `external-pmix` (scheduler 8 deviation (internal PMIx), its reason an unverified claim, parked other)<br>`v5-configure-claim` (scheduler 8 unverified claim (v5 configure options), parked other) |
| os_updates | unattended-upgrades | `ubuntu-24.04, ubuntu-26.04` | 11 requirements | `held-services` (os-base OSU-1, 2027-01-05 other)<br>`reboot-program-timeout` (os-base OSU-2, 2027-01-05 other)<br>`reexec-hang` (os-base OSU unverified claim (daemon-reexec hang), 2027-01-05 other) |
| os_updates | needrestart | `ubuntu-24.04, ubuntu-26.04` | 2 requirements | `outdated-services-seen` (os-base OSU-3, 2027-01-05 other) |
| os_updates | Ubuntu archive sources (apt) | `ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| os_updates | Rocky Linux repositories (dnf) | `rocky-9, rocky-10` | 2 requirements |  |
| os_updates | dnf-automatic | `rocky-9, rocky-10` | 6 requirements |  |
| package_mirror | dnf reposync and createrepo_c (Rocky Linux packages) | `rocky-9, rocky-10` | 6 requirements |  |
| package_repos | dnf repositories, CRB and EPEL (package_repos) | `rocky-9, rocky-10` | 12 requirements |  |
| package_repos | apt sources, keys and pins (package_repos) | `ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| people | shadow-utils (Rocky Linux package) | `rocky-9, rocky-10` | 5 requirements |  |
| people | shadow (Ubuntu's passwd package) | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| podman | Podman (Ubuntu package) | `ubuntu-24.04` | 10 requirements |  |
| podman | Podman (Ubuntu 26.04 package) | `ubuntu-26.04` | 7 requirements |  |
| podman | Podman (Rocky Linux packages) | `rocky-9, rocky-10` | 10 requirements | `storage-selinux` (podman storage label on an SELinux host, 2027-01-05 other) |
| prometheus | Prometheus | `v3.17.0` | 10 requirements | `slurm-scrape-interval` (monitoring Prometheus DEVIATION (slurmctld scrape interval), 2027-01-05 other)<br>`backups` (monitoring Prometheus DEVIATION (no TSDB backup), 2027-01-05 other) |
| prometheus | Prometheus's and Alertmanager's containers on the host (their volume, SELinux, AppArmor, host firewall) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 4 requirements |  |
| pyxis | Pyxis | `0.24.0` | 14 requirements | `helper-deps` (containers P2 unverified claim, 2027-01-05 other)<br>`run-size` (containers P3 unverified claim, 2027-01-05 other)<br>`job-private-tmp` (cannot verify: only a real Pyxis job on a node shows it, and the registry path cannot run until enroot's fix (containers E1) is deployed, 2027-01-05 other) |
| raid_metrics | Broadcom StorCLI | `rocky-9, ubuntu-24.04` | 9 requirements | `paused-check-later` (cannot verify: neither 2022 guide says; raid-one-check acts on the state it finds every 5 minutes, 2027-01-05 other)<br>`current-manual` (cannot verify: the 2022 guides were read for the background checks only, and the latest storcli and its release notes not at all, 2027-01-05 other) |
| rdma_core | rdma-core (distribution packages) | `rocky-9, rocky-10, ubuntu-24.04` | 4 requirements |  |
| root_access | OpenSSH server, root's authorized_keys | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| rsyslog_client | rsyslog (client) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 8 requirements |  |
| rsyslog_server | rsyslog (server) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 12 requirements | `rhel-guide` (cannot verify: Red Hat's remote logging chapter for RHEL 9 and 10 refused automated reads (HTTP 403), 2027-01-05 other) |
| runai | KAI Scheduler chart | `v0.18.11` | pending |  |
| runai | Run:ai control plane chart | `3.0.33` | pending |  |
| runai | HAProxy kubernetes-ingress chart | `1.58.3` | pending |  |
| runai | Gateway API CRDs | `v1.4.0` | pending |  |
| runai | kgateway | `v2.2.9` | pending |  |
| serial_console | GRUB serial terminal and kernel console | `ubuntu-24.04, ubuntu-26.04` | 7 requirements | `mkconfig-new` (os-base serial console unverified claim (grub.cfg.new), 2027-01-05 other) |
| serial_console | GRUB serial terminal and kernel console (Rocky Linux) | `rocky-9, rocky-10` | 6 requirements |  |
| shared_data_watch | Linux fanotify | `ubuntu-24.04, ubuntu-26.04, rocky-10` | 6 requirements |  |
| slurm | Slurm | `26.11.1` | 69 requirements | `adopt-deny` (scheduler S2, 2026-12-31 user)<br>`sshd-usepam` (cannot verify: the repository does not manage sshd's UsePAM or AuthenticationMethods (Ubuntu defaults UsePAM yes, KbdInteractiveAuthentication no) and the compute nodes were not reachable, 2027-01-05 other)<br>`firewall-slurmd` (cannot verify: the ingress policy is another group's role, 2027-01-05 other)<br>`prolog-no-slurm-commands` (scheduler S3, 2027-01-05 other)<br>`prologflags-serial` (scheduler S4, 2027-01-05 other)<br>`namespace-restart` (scheduler S5, 2027-01-05 other)<br>`cuda-device-order` (scheduler S12, 2027-01-05 other)<br>`reboot-resume-timeout` (scheduler S17, 2027-01-05 other)<br>`metrics-interval` (scheduler S6, 2027-01-05 other)<br>`db-placeholder-password` (scheduler S14, 2027-01-05 other)<br>`prolog-timeout-claim` (scheduler 1.4 unverified claim (PrologEpilogTimeout default), 2027-01-05 other)<br>`adopt-fatal-claim` (scheduler 1.4 unverified claim (pam_slurm_adopt fatal), 2027-01-05 other)<br>`removeipc-claim` (scheduler 1.4 unverified claim (RemoveIPC, Slurm FAQ not read), 2027-01-05 other)<br>`autodetect-claim` (scheduler 1.4 unverified claim (AutoDetect=nvml), 2027-01-05 other) |
| slurm | Build images (Slurm packages) | `rocky-10, rocky-9, ubuntu-24.04` | pending |  |
| slurm | MUNGE | `rocky-10, rocky-9, ubuntu-24.04` | 4 requirements |  |
| slurm | PMIx and hwloc (Slurm runtime) | `rocky-10, rocky-9, ubuntu-24.04` | 7 requirements |  |
| slurm_exporter | Ubuntu build image (Slurm exporter) | `24.04` | pending |  |
| slurm_exporter | Go build image (Slurm exporter) | `1.27` | pending |  |
| sshd | OpenSSH server | `ubuntu-24.04, ubuntu-26.04` | 13 requirements | `hosts-equiv` (identity SSH-2, 2027-01-05 other) |
| sshd | OpenSSH server (Rocky Linux package) | `rocky-9, rocky-10` | 24 requirements | `el-hosts-equiv` (identity SSH-2, 2026-12-31 user) |
| sssd_client | SSSD | `ubuntu-24.04, ubuntu-26.04` | 16 requirements | `server-side-access` (identity LDAP-3, 2027-01-05 other)<br>`no-nscd` (identity SSSD-2 unverified claim, 2027-01-05 other) |
| sssd_client | SSSD and authselect (Rocky Linux) | `rocky-9, rocky-10` | 8 requirements |  |
| stale_files | rpm (configuration file copies) | `rocky-9, rocky-10` | 4 requirements |  |
| stale_files | dpkg and ucf (configuration file copies) | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| standalone_container_registry | CNCF Distribution (registry image) | `3.1.4` | 10 requirements |  |
| storage_scale_client | IBM Storage Scale | `5.2.3-6.5` | 27 requirements |  |
| storage_scale_client | IBM Storage Scale GSKit (gpfs.gskit) | `8.0.55-19.1` | 1 requirements |  |
| thanos | Thanos | `v0.42.5` | 5 requirements |  |
| tigervnc | tigervnc | `1.16.2` | 5 requirements |  |
| tigervnc | tigervnc-server (Rocky Linux package) | `rocky-9` | 3 requirements |  |
| warewulf | Warewulf | `4.7.2` | 37 requirements |  |
| warewulf | Warewulf node images (warewulf-rockylinux) | `10.3` | 4 requirements |  |
| warewulf | The distribution's DHCP, TFTP and iPXE packages under Warewulf | `rocky-9, rocky-10` | 2 requirements |  |
| web_gateway | nginx | `1.30` | 7 requirements |  |
<!-- END GENERATED: conformance -->
