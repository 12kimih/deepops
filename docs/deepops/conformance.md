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
- A change that alters what an `open` requirement's code anchor names and leaves the
  requirement as it was ([Judged with the mend](#judged-with-the-mend)).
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
                                     # (used_by: the scripts or playbooks that run it, where
                                     # no role installs it: a chart of scripts/k8s, a test image)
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

- `documents`: `read` is the day the text was read for this version, and the title says
  which part where it was not all. A site that turns automated readers away (HTTP 403, a
  browser check) gets `refused`, the day it did, in place of `read`: nobody goes round it,
  and what a requirement takes from such a page is what stood there when it was written,
  for a person to read again. Where a package ships the same text, that is the source.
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
  `until` (a date) to be due before its class's date; `looked` (a date), read again and
  still open ([Judged with the mend](#judged-with-the-mend)). `open` lists them; a fix sets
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
   NVIDIA, Grafana): the repository's key is pinned by checksum. The unattended updates
   take from it only where its role says so (`unattended`, roles/package_repos: nginx,
   within its pinned branch); the rest wait for a maintenance window.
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

### Judged with the mend

Whoever mends an open requirement judges it in the same change: verdict, text and
anchors, as any other. The gate reminds of it. When the change (against the merge base
with `origin/main`) alters the variable, task or text an open requirement's `code` names,
the comment above it included, and the requirement still reads as before, the check
fails and names both. If the change is about something else, `looked: <today>` on the
requirement says that it was read again and still stands. So an open requirement names
places, never a whole file or role: `path#variable`, `path#task`, `path#text`. A mend that
is made somewhere else altogether is not seen by it; the date is what brings that one
back. (2026-12-28: 68 of 103 open requirements were met by the code already, and their records
never changed.)

## Parked components

A component no site deploys by default can be parked: a `parked:` mapping at the top
of its file, beside `upstreams:`.

```yaml
parked:
  reason: "off unless a server is named"
  switch: "{{ some_role_server | length > 0 }}"  # only where the registry has none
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
| alertmanager | Alertmanager | `v0.35.0` | 13 requirements |  |
| apptainer | Apptainer | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| ara_server | ARA Records Ansible (server) | `1.8.0` | 7 requirements |  |
| bmc | ipmitool | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 13 requirements |  |
| bmc | systemd-shutdown (cold reboot hook) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 3 requirements |  |
| break_glass | pam_exec, pam-auth-update and authselect | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements |  |
| bubblewrap | bubblewrap (Ubuntu package) | `ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| bubblewrap | bubblewrap (Rocky Linux package) | `rocky-9, rocky-10` | 2 requirements |  |
| chrony | chrony | `ubuntu-24.04, ubuntu-26.04` | 15 requirements |  |
| chrony | chrony (Rocky Linux package) | `rocky-9, rocky-10` | 17 requirements |  |
| cluster_bot | slack-bolt | `1.31.1` | 2 requirements |  |
| cluster_bot | slack-sdk | `3.53.0` | 3 requirements |  |
| cluster_bot | ruamel.yaml | `0.19.1` | 1 requirements |  |
| cluster_sudoers | sudo | `ubuntu-24.04` | 7 requirements |  |
| cluster_sudoers | sudo (Rocky Linux package) | `rocky-9, rocky-10` | 9 requirements |  |
| cluster_sudoers | sudo-rs, and the original sudo beside it (Ubuntu 26.04 packages) | `ubuntu-26.04` | 6 requirements |  |
| cluster_tools | systemd resource control (slices, set-property) | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| coredump | systemd-coredump | `ubuntu-24.04, ubuntu-26.04` | 7 requirements |  |
| coredump | systemd-coredump (Rocky Linux package) | `rocky-9, rocky-10` | 6 requirements |  |
| crash_restart | Linux and systemd (restart after a crash) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| cuda | CUDA toolkit (system, the driver branch's CUDA major) | `620` | 6 requirements |  |
| cuda_host_compiler | CUDA host compilers (each platform's GCC packages) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| cuda_toolkit | CUDA Toolkit (runfiles) | `13.5.0` | 14 requirements |  |
| dcgm | DCGM (major in the package name) | `4` | 17 requirements |  |
| dcgm | DCGM installation on each platform (CUDA repository, apt and dnf) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 10 requirements |  |
| dcgm_exporter | dcgm-exporter | `4.7.0-4.9.0-distroless` | 6 requirements |  |
| default_target | systemd (the default target) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| deploy_defaults | NGC CUDA container (validation) | `13.5.1-base-ubuntu24.04` | 1 requirements |  |
| deploy_defaults | NGC PyTorch container (validation) | `26.12-py3` | 2 requirements |  |
| deploy_defaults | NCCL tests (validation) | `2.22.0` | 1 requirements |  |
| deploy_defaults | NGC TensorFlow container (validation) | `25.02-tf2-py3` | 1 requirements |  |
| deploy_defaults | Python container (validation) | `3.15-slim` | 1 requirements |  |
| deploy_defaults | Alpine container (user-path suite) | `3.25` | 1 requirements |  |
| deploy_defaults | MetalLB chart | `0.16.2` | 6 requirements |  |
| deploy_defaults | kube-prometheus-stack chart | `92.14.0` | 4 requirements |  |
| disk_quota | quota tools (quota) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 13 requirements |  |
| dns_resolver | unbound | `ubuntu-24.04, ubuntu-26.04` | 7 requirements |  |
| dns_resolver | systemd-resolved | `ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| dns_resolver | unbound (Rocky Linux package) | `rocky-9, rocky-10` | 3 requirements |  |
| dns_resolver | NetworkManager | `rocky-9, rocky-10` | 2 requirements |  |
| docker | Docker Engine | `29.10.0` | 17 requirements |  |
| easybuild | EasyBuild | `5.4.2` | 11 requirements |  |
| easybuild | setuptools (for EasyBuild) | `82.0.1` | 4 requirements |  |
| egress_policy | nftables | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 16 requirements |  |
| enroot | enroot | `4.2.1` | 22 requirements |  |
| fail2ban | fail2ban | `1.1.1` | 13 requirements |  |
| fail2ban | fail2ban (EPEL package) | `rocky-9, rocky-10` | 12 requirements |  |
| fs_usage | bpftrace | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 7 requirements |  |
| galera | MariaDB Galera Cluster | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 15 requirements |  |
| gpu_operator | GPU Operator chart | `v26.7.3` | 18 requirements |  |
| gpu_operator | GPU Operator driver | `620.70.10` | 6 requirements |  |
| gpu_operator | GPU Operator on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 4 requirements |  |
| grafana | Grafana | `13.4.0` | 20 requirements | `secret-key` (apps reading of 2026-12-28 (the published secret_key), 2026-12-31 risk) |
| grafana | VictoriaLogs data source plugin | `0.36.1` | 2 requirements |  |
| grafana | Grafana's container on the host (SELinux, AppArmor, host firewall, the host's Python) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 3 requirements |  |
| host_baseline | apt (absent pins and package removal) | `ubuntu-24.04, ubuntu-26.04` | 9 requirements |  |
| host_baseline | dnf and rpm (package removal) | `rocky-9, rocky-10` | 11 requirements |  |
| host_baseline | systemd-sysctl and procps sysctl (sysctl.d) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements |  |
| host_evidence | Linux cgroup v2 memory | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| hpcsdk | NVIDIA HPC SDK | `26` | 6 requirements |  |
| hpcsdk | NVIDIA HPC SDK (minor) | `9` | 1 requirements |  |
| ipmi_exporter | IPMI exporter | `v1.11.1` | 5 requirements |  |
| job_scratch | xfsprogs and mdadm | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 5 requirements |  |
| journald | systemd-journald | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 10 requirements |  |
| k8s-internal-container-registry | twuni docker-registry chart | `3.0.0` | 7 requirements |  |
| k8s-internal-container-registry | Registry chart on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| k8s_gpu_plugin | NVIDIA device plugin chart | `0.20.2` | 10 requirements |  |
| k8s_gpu_plugin | NVIDIA device plugin on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| k8s_nfs_client | nfs-subdir-external-provisioner chart | `4.0.18` | 5 requirements |  |
| k8s_nfs_client | NFS provisioner on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| kubespray | Kubespray | `2.32.0` | 10 requirements |  |
| ldap_server | OpenLDAP slapd | `ubuntu-24.04, ubuntu-26.04` | 23 requirements |  |
| ldap_server | 389 Directory Server | `rocky-9, rocky-10` | 20 requirements |  |
| lmod | Lmod | `9.5.1` | 22 requirements |  |
| local_tmp | systemd mounts and util-linux wipefs (systemd, util-linux) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 9 requirements |  |
| locale | glibc locales, locale.conf and the time zone (Rocky Linux packages) | `rocky-9, rocky-10` | 3 requirements |  |
| locale | glibc locales, locale.conf and the time zone (Ubuntu packages) | `ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| log_search | VictoriaLogs | `v1.57.0` | 8 requirements |  |
| log_search | rsyslog (the feed to VictoriaLogs) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 2 requirements |  |
| login_private_dirs | pam_namespace (libpam-modules, pam) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 9 requirements |  |
| login_shells | bash and zsh (Rocky Linux packages) | `rocky-9, rocky-10` | 5 requirements |  |
| login_shells | bash and zsh (Ubuntu packages) | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| maintenance | dnf (upgrade and reboot hint) | `rocky-9, rocky-10` | 6 requirements |  |
| mariadb | MariaDB Server | `12.3` | 8 requirements |  |
| miniforge | Miniforge | `26.11.0-0` | 6 requirements |  |
| mofed | NVIDIA DOCA (MOFED) | `3.6.1` | 10 requirements | `driver-after-ofed` (nvidia M3. The driver guide gives the way ("Automatic rebuild of nvidia-peermem", optional-components.html): BUILD_DEPENDS[4]="mlnx-ofed-kernel" and BUILD_DEPENDS_REBUILD="yes" in /etc/dkms/nvidia.conf, "prior or after installing the GPU driver or the OFED components", the number being nvidia-peermem's in /usr/src/nvidia-*/dkms.conf; where OFED came after the driver, dkms uninstall, build --force and install of nvidia. To try on each platform with the driver's DKMS modules, the precompiled ones having no source, parked other) |
| mofed | nvidia_peermem (ships with the driver branch) | `620` | 2 requirements |  |
| netapp-trident | Trident | `26.10.2` | 4 requirements |  |
| netapp-trident | Trident operator chart | `100.2610.2` | 5 requirements |  |
| netapp-trident | Trident on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 3 requirements |  |
| netplan | netplan.io | `ubuntu-24.04, ubuntu-26.04` | 12 requirements |  |
| nfs | NFS server (nfs-kernel-server) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 20 requirements |  |
| nfs_client | NFS client (nfs-common) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 5 requirements |  |
| nfsd_usage | bpftrace | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 7 requirements |  |
| nginx | nginx packages | `1.30` | 6 requirements |  |
| nginx_docker_cache | docker-registry-proxy | `0.8.0` | 5 requirements |  |
| nhc | LBNL Node Health Check | `1.5.1` | 7 requirements |  |
| nis_client | ypbind-mt | `ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| nis_server | ypserv | `ubuntu-24.04, ubuntu-26.04` | 5 requirements |  |
| node_exporter | node_exporter | `v1.13.1` | 9 requirements |  |
| node_exporter | node_exporter's container on the host (AppArmor, SELinux, host firewall) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 6 requirements |  |
| node_recovery | ipmitool | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| node_user_policy | cronie, at, polkit and systemd user managers (Rocky Linux packages) | `rocky-9, rocky-10` | 7 requirements |  |
| node_user_policy | cron, at, polkitd and systemd user managers (Ubuntu packages) | `ubuntu-24.04, ubuntu-26.04` | 6 requirements |  |
| nvidia-dgx | DGX driver branch (DGX OS 7's driver package, the Red Hat module stream) | `580` | 10 requirements | `system-packages` (nvidia X2, parked other)<br>`kernel-and-tools` (nvidia X3, parked other)<br>`driver-pinning` (nvidia X4, parked other)<br>`doca-ofed` (nvidia X8, parked other) |
| nvidia-mig-manager | mig-parted | `0.15.2` | 5 requirements |  |
| nvidia-mig-manager | MIG Manager package on each operating system | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 1 requirements |  |
| nvidia-network-operator | Network Operator chart | `26.10.1` | 12 requirements |  |
| nvidia-network-operator | Kubeflow MPI Operator | `v0.8.2` | 2 requirements |  |
| nvidia-network-operator | Network Operator on each operating system | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| nvidia_container_toolkit | NVIDIA Container Toolkit | `1.20.3-1` | 14 requirements |  |
| nvidia_container_toolkit | NVIDIA Container Toolkit's distribution packages (prerequisites and libraries) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| nvidia_driver | NVIDIA GPU driver | `620` | 43 requirements |  |
| openhpc_repos | OpenHPC 3.x repository (Rocky Linux 9) | `3.7` | 6 requirements |  |
| openhpc_repos | OpenHPC 4.x repository (Rocky Linux 10) | `4.2.1` | 6 requirements |  |
| openhpc_software | OpenHPC 3.x development components (Rocky Linux 9) | `3.7` | 5 requirements |  |
| openhpc_software | OpenHPC 4.x development components (Rocky Linux 10) | `4.2.1` | 5 requirements |  |
| openmpi | Open MPI | `5.0.11` | 5 requirements |  |
| os_updates | unattended-upgrades | `ubuntu-24.04, ubuntu-26.04` | 14 requirements |  |
| os_updates | needrestart | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| os_updates | Ubuntu archive sources (apt) | `ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| os_updates | Rocky Linux repositories (dnf) | `rocky-9, rocky-10` | 2 requirements |  |
| os_updates | dnf-automatic | `rocky-9, rocky-10` | 8 requirements |  |
| package_mirror | dnf reposync and createrepo_c (Rocky Linux packages) | `rocky-9, rocky-10` | 6 requirements |  |
| package_repos | dnf repositories, CRB and EPEL (package_repos) | `rocky-9, rocky-10` | 12 requirements |  |
| package_repos | apt sources, keys and pins (package_repos) | `ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| people | shadow-utils (Rocky Linux package) | `rocky-9, rocky-10` | 5 requirements |  |
| people | shadow (Ubuntu's passwd package) | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| podman | Podman (Ubuntu package) | `ubuntu-24.04` | 10 requirements |  |
| podman | Podman (Ubuntu 26.04 package) | `ubuntu-26.04` | 7 requirements |  |
| podman | Podman (Rocky Linux packages) | `rocky-9, rocky-10` | 10 requirements |  |
| prometheus | Prometheus | `v3.17.0` | 12 requirements |  |
| prometheus | Prometheus's and Alertmanager's containers on the host (their volume, SELinux, AppArmor, host firewall) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 4 requirements |  |
| pyxis | Pyxis | `0.24.0` | 14 requirements |  |
| raid_metrics | Broadcom StorCLI | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 9 requirements | `supported-systems` (no document read names a release deepops deploys to; the tool is the package the site brings, seen at work with a controller on Rocky Linux 9 and Ubuntu 24.04 alone, 2027-01-05 other) |
| rdma_core | rdma-core (distribution packages) | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| restart_due | systemd | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 9 requirements |  |
| root_access | OpenSSH server, root's authorized_keys | `rocky-9, rocky-10, ubuntu-24.04, ubuntu-26.04` | 3 requirements |  |
| rsyslog_client | rsyslog (client) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 9 requirements |  |
| rsyslog_server | rsyslog (server) | `ubuntu-24.04, ubuntu-26.04, rocky-9, rocky-10` | 14 requirements |  |
| runai | KAI Scheduler chart | `v0.18.11` | 5 requirements |  |
| runai | Run:ai control plane chart | `3.0.33` | 9 requirements |  |
| runai | HAProxy kubernetes-ingress chart | `1.58.3` | 4 requirements |  |
| runai | Gateway API CRDs | `v1.4.0` | 2 requirements |  |
| runai | kgateway | `v2.4.9` | 5 requirements |  |
| serial_console | GRUB serial terminal and kernel console | `ubuntu-24.04, ubuntu-26.04` | 8 requirements |  |
| serial_console | GRUB serial terminal and kernel console (Rocky Linux) | `rocky-9, rocky-10` | 7 requirements |  |
| shared_data_watch | Linux fanotify | `ubuntu-24.04, ubuntu-26.04, rocky-10` | 6 requirements |  |
| slurm | Slurm | `26.11.1` | 107 requirements | `drain-one-gpu` (A bad GPU takes its whole node out today. To design, for 26.11 and later alone: which check decides (the XIDs and the row remapping name one GPU, check_nv_gpu_count and a fault of the driver or the fabric do not and go on taking the node); by UUID, as the Slurm index can differ from nvidia-smi's; a job for every GPU of the node never starts on a degraded one, so MaxDrainedTres and a time after which the node goes to repair anyway; the way back is the repair's, State=UNDRAIN with the rest left drained, and a reset in place needs the node's other jobs gone, which is why the reboot drains it first, 2027-01-05 other) |
| slurm | Build images (Slurm packages) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| slurm | MUNGE | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 4 requirements |  |
| slurm | PMIx and hwloc (Slurm runtime) | `rocky-10, rocky-9, ubuntu-24.04, ubuntu-26.04` | 7 requirements |  |
| sshd | OpenSSH server | `ubuntu-24.04, ubuntu-26.04` | 14 requirements |  |
| sshd | OpenSSH server (Rocky Linux package) | `rocky-9, rocky-10` | 24 requirements |  |
| sssd_client | SSSD | `ubuntu-24.04, ubuntu-26.04` | 16 requirements |  |
| sssd_client | SSSD and authselect (Rocky Linux) | `rocky-9, rocky-10` | 8 requirements |  |
| stale_files | rpm (configuration file copies) | `rocky-9, rocky-10` | 4 requirements |  |
| stale_files | dpkg and ucf (configuration file copies) | `ubuntu-24.04, ubuntu-26.04` | 2 requirements |  |
| standalone_container_registry | CNCF Distribution (registry image) | `3.1.4` | 11 requirements |  |
| storage_scale_client | IBM Storage Scale | `5.2.3-6.5` | 27 requirements |  |
| storage_scale_client | IBM Storage Scale GSKit (gpfs.gskit) | `8.0.55-19.1` | 1 requirements |  |
| thanos | Thanos | `v0.42.5` | 5 requirements |  |
| tigervnc | tigervnc | `1.16.2` | 5 requirements |  |
| tigervnc | tigervnc-server (Rocky Linux package) | `rocky-9` | 3 requirements |  |
| warewulf | Warewulf | `4.7.2` | 43 requirements |  |
| warewulf | Warewulf node images (warewulf-rockylinux) | `10.3` | 4 requirements |  |
| warewulf | The distribution's DHCP, TFTP and iPXE packages under Warewulf | `rocky-9, rocky-10` | 2 requirements |  |
| web_gateway | nginx | `1.30` | 8 requirements |  |
<!-- END GENERATED: conformance -->
