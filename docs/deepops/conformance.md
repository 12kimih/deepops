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
- An `open` requirement past its `until` date.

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
  `galaxy_info.platforms` in a role's meta, or, for a role whose meta lists none, the
  Ubuntu releases the Slurm cluster is built for,
  `roles/slurm/defaults/main.yml#slurm_deb_build_images`; `version` lists the
  platforms the record was written for, `unaudited` the others, with
  `unaudited_reason`). A package taken
  from the distribution without a version pin is Ubuntu 24.04's package: its record
  uses `distro`, and a new platform in the role's meta needs the record read again.
- `source`: a document of the record (its `#anchor` is kept), or `observed: <what was
  run and on which release>` for a fact read from an installed package.
- Code anchors: `path`, or `path#name`, where the name is a variable or any key of a
  YAML file, or the name of a task, handler or play in it; in any other file, text it
  holds. Prefer variables and task names to text: they move less.
- `verdict: deviates` and `not-applicable` need `reason`. `open` is a reported
  finding being fixed: it needs `finding` (the report's id) and `until` (a date), and
  passes until that date. `open` lists them; a fix sets the verdict.
- `audit: pending` with `reason`: the record tracks the version only (no documents
  read yet). A pin move then reminds whoever moves it that this is the moment to write
  the record. `list` shows every pending record.
- `commands[].smoke`: an anchor in the validator that runs the command as a user
  (`scripts/validation`), when one exists. `bump` prints the commands to try after
  an upgrade, and the user-path steps that prove the component: the registry's
  `user:` list for it (`roles/deploy_defaults/vars/main.yml`), which the suite in
  `scripts/validation/validate_user_paths.py` runs.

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
| Component | Upstream | Version | Record | Open (finding, until) |
|---|---|---|---|---|
| alertmanager | Alertmanager | `v0.35.0` | 8 requirements | `idle-timeout-fix` (monitoring Alertmanager STALE-VERSION (v0.35.1 idle timeout fix), 2027-01-05)<br>`api-auth` (monitoring Alertmanager RISK (unauthenticated API open to users), 2027-01-05)<br>`repeat-vs-retention` (monitoring Alertmanager CONTRADICTS-DOCS (repeat_interval beyond data.retention), 2027-01-05)<br>`reload` (monitoring Alertmanager DEVIATION (restart instead of reload), 2027-01-05) |
| ara_server | ARA Records Ansible (server) | `1.8.0` | 6 requirements | `migrate-before-start` (monitoring ARA RISK (no SQL migration before the server starts), 2027-01-05) |
| bmc | ipmitool | `Ubuntu noble` | 10 requirements | `cipher-privs` (os-base BMC cipher_privs: written per suite-list entry, ipmitool(1) says per suite number (unverified claim in plugins/filter/bmc.py), 2027-01-05)<br>`cipher-suite` (os-base BMC cipher suite pinned to 3: its reason is an unverified claim contradicted by lanplus.c, 2027-01-05)<br>`exec-quotes` (os-base BMC unverified claim (exec honours only double quotes), 2027-01-05)<br>`kcs-password-format` (cannot verify: the IPMI 2.0 specification could not be fetched (KCS without credentials, 16 or 20-byte passwords), 2027-01-05)<br>`raw-layouts` (cannot verify: the IPMI 2.0 specification could not be fetched (raw command layouts), 2027-01-05) |
| bmc | systemd-shutdown (cold reboot hook) | `Ubuntu noble` | 3 requirements | `parallel-mdadm` (cannot verify: whether a cold-reboot host has an external-metadata RAID array (the node was unreachable), 2027-01-05) |
| bubblewrap | bubblewrap (Ubuntu package) | `Ubuntu noble` | 4 requirements |  |
| cachefilesd | cachefilesd | `24.04` | 6 requirements | `secctx` (storage C1, 2027-01-05)<br>`nfs-fsc` (storage C2, 2027-01-05)<br>`cull-values` (storage C3, 2027-01-05) |
| chrony | chrony | `Ubuntu noble` | 8 requirements | `dhcp-sourcedir` (os-base T3, 2027-01-05)<br>`orphan-peers` (os-base T1, 2027-01-05)<br>`one-time-daemon` (cannot verify: the package metadata (chrony and systemd-timesyncd both provide time-daemon) was not read; the report's row judged it CONFORMS on the role's comment (T-C4), 2027-01-05) |
| cluster_bot | slack-bolt | `1.30.0` | pending |  |
| cluster_bot | slack-sdk | `3.48.0` | pending |  |
| cluster_bot | ruamel.yaml | `0.19.1` | pending |  |
| cluster_sudoers | sudo | `Ubuntu noble` | 5 requirements |  |
| coredump | systemd-coredump | `Ubuntu noble` | 6 requirements | `stored-cores-age` (monitoring coredump CONTRADICTS-DOCS (cores stay two weeks), 2027-01-05)<br>`job-core-limit` (monitoring coredump unverified claim (job core size limit), 2027-01-05)<br>`user-path` (monitoring coredump NO-SMOKE-TEST (user path), 2027-01-05) |
| cuda | CUDA toolkit (system, the driver branch's CUDA major) | `580` | 4 requirements | `repo-driver-packages` (nvidia F12, 2027-01-05)<br>`driver-bound` (nvidia F11, 2027-01-05) |
| cuda_toolkit | CUDA Toolkit (runfiles) | `13.5.0` | 8 requirements |  |
| dcgm | DCGM (major in the package name) | `4` | 8 requirements | `enable-verify` (nvidia F22, 2027-01-05)<br>`gpu-less-host` (nvidia F19, 2027-01-05)<br>`upgrade-together` (nvidia F20, 2027-01-05)<br>`claim-3x-cuda12` (nvidia F21 unverified claim (G-C1), 2027-01-05)<br>`claim-service-name` (nvidia F21 (G-C3 partly wrong), 2027-01-05) |
| dcgm_exporter | dcgm-exporter | `4.7.0-4.9.0-distroless` | 6 requirements | `host-engine` (nvidia F17, 2027-01-05)<br>`profiling-conflict` (nvidia F16, 2027-01-05)<br>`claim-counters-file` (nvidia F21 unverified claim (G-C5), 2027-01-05)<br>`claim-host-label` (cannot verify: the series carry instance, no Hostname label was present to check (nvidia G-C4), 2027-01-05) |
| deploy_defaults | NGC CUDA container (validation) | `13.5.0-base-ubuntu24.04` | pending |  |
| deploy_defaults | NGC PyTorch container (validation) | `26.11-py3` | pending |  |
| deploy_defaults | NGC TensorFlow container (validation) | `25.02-tf2-py3` | pending |  |
| deploy_defaults | Python container (validation) | `3.15-slim` | pending |  |
| deploy_defaults | Alpine container (user-path suite) | `3.20` | pending |  |
| disk_quota | quota tools (quota) | `Ubuntu noble` | 12 requirements | `quotacheck-live` (storage D1, 2027-01-05)<br>`nfs-write-errors` (storage D2, 2027-01-05)<br>`io-class` (storage D3 unverified claim, 2027-01-05) |
| dns_resolver | unbound | `Ubuntu noble` | 6 requirements | `reload-keep-cache` (os-base D-F1, 2027-01-05)<br>`upgrade-restart` (os-base D-F2, 2027-01-05) |
| dns_resolver | systemd-resolved | `Ubuntu noble` | 7 requirements | `stop-under-containers` (os-base D-F3, 2027-01-05)<br>`empty-dns-reset` (os-base D-F4 unverified claim, 2027-01-05)<br>`docker-resolv-conf` (os-base D-F5 unverified claim, 2027-01-05) |
| docker | Docker Engine | `29.10.0` | 12 requirements | `conflicting-packages` (containers D2, 2027-01-05)<br>`firewall-nft` (containers D3, 2027-01-05)<br>`login-credential-store` (containers D5, 2027-01-05)<br>`prune-until` (containers D4, 2027-01-05) |
| easybuild | EasyBuild | `5.4.2` | 11 requirements | `sdist-claim` (user-env E1 unverified claim (sdists use setup.py), 2027-01-05)<br>`completed-claim` (user-env E1 unverified claim (eb COMPLETED line), 2027-01-05) |
| easybuild | setuptools (for EasyBuild) | `82.0.1` | pending |  |
| egress_policy | nftables | `Ubuntu noble` | 10 requirements | `flush-others` (os-base F3, 2027-01-05)<br>`dynamic-sets` (os-base F6, 2027-01-05) |
| enroot | enroot | `4.2.1` | 17 requirements | `check-tool` (containers E5, 2027-01-05)<br>`credentials` (containers E2, 2027-01-05)<br>`upgrade` (containers E4, 2027-01-05) |
| fail2ban | fail2ban | `Ubuntu noble` | 6 requirements | `shared-address-ban` (identity F2B-1, 2027-01-05)<br>`portal-jail` (identity F2B-2, 2027-01-05) |
| gpu_operator | GPU Operator chart | `v26.7.3` | pending |  |
| gpu_operator | GPU Operator driver | `580.196.07` | pending |  |
| grafana | Grafana | `13.3.1` | 8 requirements | `security-fixes` (monitoring Grafana STALE-VERSION (13.3.2 security fixes), 2027-01-05)<br>`auth-proxy` (monitoring Grafana RISK (auth proxy header spoofable by local users), 2027-01-05)<br>`database-backup` (monitoring Grafana DEVIATION (no database backup before an upgrade), 2027-01-05)<br>`log-filter-claim` (monitoring Grafana unverified claim (search-manifest-watcher), 2027-01-05)<br>`provisioning-folders-claim` (monitoring Grafana unverified claim (provisioning and folders), 2027-01-05)<br>`user-path` (monitoring Grafana NO-SMOKE-TEST (portal user path), 2027-01-05) |
| host_baseline | apt (absent pins and package removal) | `24.04` | 9 requirements | `rc-purge-unguarded` (os-base HB-1, 2027-01-05)<br>`postrm-blind-spots` (os-base HB-2, 2027-01-05)<br>`guard-scope` (os-base HB-3, 2027-01-05)<br>`ufw-prerm` (os-base HB unverified claim (ufw prerm), 2027-01-05)<br>`xfs-remount` (os-base HB unverified claim (XFS remount), 2027-01-05) |
| host_baseline | systemd-sysctl and procps sysctl (sysctl.d) | `24.04` | 5 requirements | `key-syntax` (os-base sysctl key normalisation, 2027-01-05)<br>`coredump-postinst` (os-base sysctl core_pattern reset by systemd-coredump upgrade, 2027-01-05) |
| hpcsdk | NVIDIA HPC SDK | `26` | 4 requirements |  |
| hpcsdk | NVIDIA HPC SDK (minor) | `9` | 1 requirements |  |
| ipmi_exporter | IPMI exporter | `v1.10.1` | 3 requirements | `local-metrics-container` (monitoring IPMI exporter DEVIATION (local metrics from a root container), 2027-01-05)<br>`remote-endpoint` (monitoring IPMI exporter DEVIATION (multi-target endpoint open), 2027-01-05) |
| journald | systemd-journald | `Ubuntu noble` | 4 requirements | `keep-free-cap` (monitoring journald CONTRADICTS-DOCS (SystemKeepFree capped at 4G), 2027-01-05) |
| k8s-internal-container-registry | twuni docker-registry chart | `2.1.0` | pending |  |
| k8s_gpu_feature_discovery | GPU Feature Discovery chart | `0.20.2` | pending |  |
| k8s_gpu_plugin | NVIDIA device plugin chart | `0.20.2` | pending |  |
| k8s_nfs_client | nfs-subdir-external-provisioner chart | `4.0.18` | pending |  |
| kerberos_client | MIT Kerberos client (krb5-user) | `` | 5 requirements | `role-state` (identity KRB-1, 2027-01-05)<br>`pam-profile` (cannot verify: the profile's Default: was not read, the package is not installed (identity KRB-2 b), 2027-01-05)<br>`selinux-package` (identity KRB-2 c, 2027-01-05)<br>`boolean-syntax` (cannot verify: the krb5.conf page does not say whether True is read as true (identity KRB-2 d), 2027-01-05) |
| ldap_server | OpenLDAP slapd | `Ubuntu noble` | 13 requirements | `off-host-backup` (identity LDAP-4, 2027-01-05)<br>`server-side-expiry` (identity LDAP-3, 2027-01-05)<br>`password-policy` (identity LDAP-2, 2027-01-05)<br>`hash-scheme` (identity LDAP-5, 2027-01-05)<br>`stop-before-purge` (identity LDAP-7 unverified claim, 2027-01-05) |
| lmod | Lmod | `9.4.5` | 13 requirements | `rhel-packages` (cannot verify: no RHEL host to run it on; the deviation from TACC's list is unwritten, 2027-01-05)<br>`easybuild-tree-unowned` (user-env E3, 2027-01-05)<br>`bashrc-ssh-claim` (user-env 1.4 unverified claim (bash.bashrc over ssh), 2027-01-05) |
| login_private_dirs | pam_namespace (libpam-modules) | `Ubuntu noble` | 6 requirements | `last-in-session` (storage L1, 2027-01-05)<br>`outside-session` (cannot verify: not checked against Open OnDemand's nginx_stage (storage L2), 2027-01-05) |
| mofed | NVIDIA DOCA (MOFED) | `3.2.3` | 3 requirements | `driver-after-ofed` (nvidia M3, 2027-01-05)<br>`install-guide` (nvidia 10.4 unverified claim (DOCA-Host installation guide not read), 2027-01-05) |
| mofed | nvidia_peermem (ships with the driver branch) | `580` | 3 requirements | `load-peermem` (nvidia M1, 2027-01-05)<br>`claim-r470` (nvidia 10.4 unverified claim (R470.42.01), 2027-01-05) |
| netapp-trident | Trident | `26.10.1` | pending |  |
| netapp-trident | Trident operator chart | `100.2610.1` | pending |  |
| netplan | netplan.io | `Ubuntu noble` | 10 requirements | `try-rollback` (os-base N1, 2027-01-05)<br>`state-virtual-devices` (os-base N4, 2027-01-05)<br>`verify-revert` (os-base N5, 2027-01-05)<br>`arm-first-collect` (os-base N2, 2027-01-05)<br>`one-host-at-a-time` (os-base N3, 2027-01-05)<br>`reconfigure-blip` (cannot verify: networkctl(1) does not say whether reconfigure drops a link's addresses for a moment, 2027-01-05) |
| nfs | NFS server (nfs-kernel-server) | `Ubuntu noble` | 15 requirements | `thread-signal` (storage N2 unverified claim, 2027-01-05)<br>`thread-memory` (storage N3 unverified claim, 2027-01-05)<br>`dirty-removal` (storage N5, 2027-01-05)<br>`oneshot-restart` (storage N1, 2027-01-05)<br>`network-tuning` (storage N4 unverified claim, 2027-01-05) |
| nfs_client | NFS client (nfs-common) | `Ubuntu noble` | 5 requirements | `no-automount-home` (storage N8 unverified claim, 2027-01-05) |
| nfsd_usage | bpftrace | `Ubuntu noble` | 5 requirements |  |
| nginx_docker_cache | docker-registry-proxy | `0.8.0` | 4 requirements | `no-proxy` (containers N1, 2027-01-05) |
| nhc | LBNL Node Health Check | `1.5.1` | 4 requirements | `cycle-claim` (scheduler S13 unverified claim, 2027-01-05) |
| node_exporter | node_exporter | `v1.13.1` | 7 requirements | `tmpfiles-order-claim` (monitoring node_exporter unverified claim (tmpfiles ordering), 2027-01-05) |
| nvidia-dgx | DGX OS 6 driver branch | `550` | pending |  |
| nvidia-dgx | DGX OS 7 driver branch (in the driver package name) | `580` | 10 requirements | `system-packages` (nvidia X2, 2027-01-05)<br>`kernel-and-tools` (nvidia X3, 2027-01-05)<br>`driver-pinning` (nvidia X4, 2027-01-05)<br>`doca-ofed` (nvidia X8, 2027-01-05)<br>`persistenced-user` (nvidia 12.2 (persistenced as root), 2027-01-05)<br>`other-platforms` (cannot verify: the DGX OS 6 and DGX Red Hat user guides were not read (nvidia section 12.1), 2027-01-05) |
| nvidia-mig-manager | mig-parted | `0.15.2` | pending |  |
| nvidia-network-operator | Network Operator chart | `26.10.0` | pending |  |
| nvidia-network-operator | Kubeflow MPI Operator | `v0.8.2` | pending |  |
| nvidia_container_toolkit | NVIDIA Container Toolkit | `1.20.2-1` | 9 requirements | `eol-packages` (nvidia K-C3 unverified claim, 2027-01-05) |
| nvidia_driver | NVIDIA GPU driver | `580` | 28 requirements | `repo-headers` (nvidia F7, 2027-01-05)<br>`rhel-streams` (nvidia F6, 2027-01-05)<br>`rhel-epel` (nvidia F7, 2027-01-05)<br>`lts-branch` (nvidia F1, 2027-01-05)<br>`archive-pin-reach` (nvidia F4, 2027-01-05)<br>`removal-list` (nvidia F5, 2027-01-05)<br>`profiling-counters` (nvidia F16, 2027-01-05)<br>`claim-open-default` (nvidia F9 unverified claim (C2), 2027-01-05)<br>`claim-vendor-persistenced` (nvidia F9 unverified claim (C4), 2027-01-05)<br>`claim-rhel-fm-profile` (nvidia F9 unverified claim (C10), 2027-01-05)<br>`claim-module-license` (nvidia F9 unverified claim (C11), 2027-01-05) |
| open_ondemand | Open OnDemand | `4.2.5` | 23 requirements | `export-none` (user-env O3, 2027-01-05)<br>`allowlist-scope` (user-env O6 (C6), 2027-01-05)<br>`upgrade` (user-env O5, 2027-01-05)<br>`rebuild-branch` (user-env O1, 2027-01-05)<br>`restart-puns-claim` (user-env C11 unverified claim, 2027-01-05)<br>`apt-delay-claim` (user-env C12 unverified claim, 2027-01-05)<br>`sudoers-claim` (user-env C13 unverified claim, 2027-01-05)<br>`a2dismod-claim` (user-env C14 unverified claim, 2027-01-05)<br>`nav-bar-claim` (user-env C15 unverified claim, 2027-01-05) |
| open_ondemand | ondemand-dex | `2.45.1.2` | 8 requirements | `remote-user-claim` (user-env O6 (C3), 2027-01-05)<br>`telemetry-all-interfaces` (user-env O4, 2027-01-05) |
| open_ondemand | Node.js (NodeSource) | `22.23.5-1nodesource1` | 1 requirements |  |
| openmpi | Open MPI | `5.0.11` | 3 requirements | `external-pmix` (scheduler 8 deviation (internal PMIx), its reason an unverified claim, 2027-01-05)<br>`v5-configure-claim` (scheduler 8 unverified claim (v5 configure options), 2027-01-05) |
| os_updates | unattended-upgrades | `Ubuntu noble` | 11 requirements | `held-services` (os-base OSU-1, 2027-01-05)<br>`reboot-program-timeout` (os-base OSU-2, 2027-01-05)<br>`reexec-hang` (os-base OSU unverified claim (daemon-reexec hang), 2027-01-05) |
| os_updates | needrestart | `Ubuntu noble` | 2 requirements | `outdated-services-seen` (os-base OSU-3, 2027-01-05) |
| podman | Podman (Ubuntu package) | `24.04` | 10 requirements | `network-backend` (containers M2, 2027-01-05)<br>`short-names` (containers M1, 2027-01-05)<br>`apparmor-runtime` (containers M3 unverified claim, 2027-01-05) |
| prometheus | Prometheus | `v3.16.0` | 8 requirements | `slurm-scrape-interval` (monitoring Prometheus DEVIATION (slurmctld scrape interval), 2027-01-05)<br>`backups` (monitoring Prometheus DEVIATION (no TSDB backup), 2027-01-05) |
| pyxis | Pyxis | `0.24.0` | 13 requirements | `helper-deps` (containers P2 unverified claim, 2027-01-05)<br>`run-size` (containers P3 unverified claim, 2027-01-05)<br>`job-private-tmp` (cannot verify: only a real Pyxis job on a node shows it, and the registry path cannot run until enroot's fix (containers E1) is deployed, 2027-01-05) |
| raid_metrics | Broadcom StorCLI | `24.04` | 6 requirements | `background-work` (storage R2, 2027-01-05)<br>`last-run-date` (cannot verify: the 2013 manual does not settle what show patrolread and show cc print on current firmware (storage R4), 2027-01-05)<br>`current-manual` (cannot verify: the current Broadcom StorCLI / 12Gb/s MegaRAID Tri-Mode Software User Guide and the latest storcli were not read, 2027-01-05) |
| rsyslog_client | rsyslog (client) | `24.04` | 3 requirements | `forward-queue` (monitoring rsyslog CONTRADICTS-DOCS (forwarding without a queue), 2027-01-05) |
| rsyslog_server | rsyslog (server) | `Ubuntu noble` | 5 requirements | `retention` (monitoring rsyslog RISK (client log retention not taking effect), 2027-01-05)<br>`udp-listener` (monitoring rsyslog DEVIATION (unused UDP listener), 2027-01-05)<br>`allowed-sender-legacy` (cannot verify: whether the imtcp and imudp AllowedSender parameters exist in 8.2312 (only the current docs were read), 2027-01-05) |
| runai | KAI Scheduler chart | `v0.18.8` | pending |  |
| runai | Run:ai control plane chart | `3.0.26` | pending |  |
| runai | HAProxy kubernetes-ingress chart | `1.57.1` | pending |  |
| runai | Gateway API CRDs | `v1.4.0` | pending |  |
| runai | kgateway | `v2.2.9` | pending |  |
| serial_console | GRUB serial terminal and kernel console | `24.04` | 7 requirements | `mkconfig-new` (os-base serial console unverified claim (grub.cfg.new), 2027-01-05) |
| slurm | Slurm | `26.05.6` | 47 requirements | `mysql-settings` (scheduler S1, 2027-01-05)<br>`adopt-deny` (scheduler S2, 2027-01-05)<br>`sshd-usepam` (cannot verify: the repository does not manage sshd's UsePAM or AuthenticationMethods (Ubuntu defaults UsePAM yes, KbdInteractiveAuthentication no) and the compute nodes were not reachable, 2027-01-05)<br>`firewall-slurmd` (cannot verify: the ingress policy is another group's role, 2027-01-05)<br>`prolog-no-slurm-commands` (scheduler S3, 2027-01-05)<br>`prologflags-serial` (scheduler S4, 2027-01-05)<br>`namespace-restart` (scheduler S5, 2027-01-05)<br>`cuda-device-order` (scheduler S12, 2027-01-05)<br>`upgrade-backup` (scheduler S8, 2027-01-05)<br>`reboot-resume-timeout` (scheduler S17, 2027-01-05)<br>`metrics-interval` (scheduler S6, 2027-01-05)<br>`db-placeholder-password` (scheduler S14, 2027-01-05)<br>`prolog-timeout-claim` (scheduler 1.4 unverified claim (PrologEpilogTimeout default), 2027-01-05)<br>`adopt-fatal-claim` (scheduler 1.4 unverified claim (pam_slurm_adopt fatal), 2027-01-05)<br>`removeipc-claim` (scheduler 1.4 unverified claim (RemoveIPC, Slurm FAQ not read), 2027-01-05)<br>`autodetect-claim` (scheduler 1.4 unverified claim (AutoDetect=nvml), 2027-01-05) |
| slurm | Ubuntu build images (Slurm packages) | `24.04` | pending |  |
| slurm | MUNGE | `24.04` | 4 requirements |  |
| slurm | PMIx and hwloc (Slurm runtime) | `24.04` | 4 requirements |  |
| slurm_exporter | Ubuntu build image (Slurm exporter) | `24.04` | pending |  |
| slurm_exporter | Go build image (Slurm exporter) | `1.27` | pending |  |
| sshd | OpenSSH server | `Ubuntu noble` | 11 requirements | `socket-rollback` (identity SSH-1, 2027-01-05)<br>`hosts-equiv` (identity SSH-2, 2027-01-05)<br>`accept-env` (identity SSH-3 unverified claim, 2027-01-05) |
| sssd_client | SSSD | `Ubuntu noble` | 12 requirements | `server-side-access` (identity LDAP-3, 2027-01-05)<br>`no-nscd` (identity SSSD-2 unverified claim, 2027-01-05)<br>`nss-databases` (identity section 5 (nsswitch) unverified claim, 2027-01-05) |
| standalone_container_registry | CNCF Distribution (registry image) | `3.1.2` | 7 requirements |  |
<!-- END GENERATED: conformance -->
