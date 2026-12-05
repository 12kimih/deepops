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
scripts/deepops/conformance.py bump enroot 4.3.0   # what to re-read before moving a pin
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
        expect: {enroot_install_caps: true}    # or {var: {contains: [...], excludes: [...]}}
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
  (`scripts/validation`), when one exists; `bump` prints the commands to try after
  an upgrade.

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
| alertmanager | Alertmanager | `v0.35.0` | pending |  |
| cluster_bot | slack-bolt | `1.30.0` | pending |  |
| cluster_bot | slack-sdk | `3.48.0` | pending |  |
| cluster_bot | ruamel.yaml | `0.19.1` | pending |  |
| cuda_toolkit | CUDA Toolkit (runfiles) | `13.5.0` | 8 requirements | `host-compiler` (nvidia F13, 2027-01-05)<br>`driver-bound` (nvidia F10, 2027-01-05) |
| dcgm_exporter | dcgm-exporter | `4.7.0-4.9.0-distroless` | pending |  |
| deploy_defaults | NGC CUDA container (validation) | `13.5.0-base-ubuntu24.04` | pending |  |
| deploy_defaults | NGC PyTorch container (validation) | `26.11-py3` | pending |  |
| deploy_defaults | NGC TensorFlow container (validation) | `25.02-tf2-py3` | pending |  |
| deploy_defaults | Python container (validation) | `3.15-slim` | pending |  |
| docker | Docker Engine | `29.10.0` | pending |  |
| easybuild | EasyBuild | `5.4.2` | pending |  |
| easybuild | setuptools (for EasyBuild) | `82.0.1` | pending |  |
| enroot | enroot | `4.2.1` | 17 requirements | `check-tool` (containers E5, 2027-01-05)<br>`credentials` (containers E2, 2027-01-05)<br>`upgrade` (containers E4, 2027-01-05) |
| gpu_operator | GPU Operator chart | `v26.7.3` | pending |  |
| gpu_operator | GPU Operator driver | `580.196.07` | pending |  |
| grafana | Grafana | `13.3.1` | pending |  |
| hpcsdk | NVIDIA HPC SDK | `26` | pending |  |
| hpcsdk | NVIDIA HPC SDK (minor) | `9` | pending |  |
| ipmi_exporter | IPMI exporter | `v1.10.1` | pending |  |
| k8s-internal-container-registry | twuni docker-registry chart | `2.1.0` | pending |  |
| k8s_gpu_feature_discovery | GPU Feature Discovery chart | `0.20.2` | pending |  |
| k8s_gpu_plugin | NVIDIA device plugin chart | `0.20.2` | pending |  |
| k8s_nfs_client | nfs-subdir-external-provisioner chart | `4.0.18` | pending |  |
| lmod | Lmod | `9.4.5` | pending |  |
| mofed | NVIDIA DOCA (MOFED) | `3.2.3` | pending |  |
| netapp-trident | Trident | `26.10.1` | pending |  |
| netapp-trident | Trident operator chart | `100.2610.1` | pending |  |
| nginx_docker_cache | docker-registry-proxy | `0.8.0` | pending |  |
| nhc | LBNL Node Health Check | `1.5.1` | pending |  |
| node_exporter | node_exporter | `v1.13.1` | pending |  |
| nvidia-dgx | DGX OS 6 driver branch | `550` | pending |  |
| nvidia-mig-manager | mig-parted | `0.15.2` | pending |  |
| nvidia-network-operator | Network Operator chart | `26.10.0` | pending |  |
| nvidia-network-operator | Kubeflow MPI Operator | `v0.8.2` | pending |  |
| nvidia_container_toolkit | NVIDIA Container Toolkit | `1.20.2-1` | pending |  |
| nvidia_driver | NVIDIA GPU driver | `580` | pending |  |
| open_ondemand | Open OnDemand | `4.2.5` | pending |  |
| open_ondemand | ondemand-dex | `2.45.1.2` | pending |  |
| open_ondemand | Node.js (NodeSource) | `22.23.5-1nodesource1` | pending |  |
| openmpi | Open MPI | `5.0.11` | pending |  |
| prometheus | Prometheus | `v3.16.0` | pending |  |
| pyxis | Pyxis | `0.24.0` | pending |  |
| runai | KAI Scheduler chart | `v0.18.8` | pending |  |
| runai | Run:ai control plane chart | `3.0.26` | pending |  |
| runai | HAProxy kubernetes-ingress chart | `1.57.1` | pending |  |
| runai | Gateway API CRDs | `v1.4.0` | pending |  |
| runai | kgateway | `v2.2.9` | pending |  |
| slurm | Slurm | `26.05.6` | pending |  |
| slurm | Ubuntu build images (Slurm packages) | `24.04` | pending |  |
| slurm_exporter | Ubuntu build image (Slurm exporter) | `24.04` | pending |  |
| slurm_exporter | Go build image (Slurm exporter) | `1.27` | pending |  |
| standalone_container_registry | CNCF Distribution (registry image) | `3.1.2` | 7 requirements | `config-path` (registry config path: the role mounts /etc/docker/registry (the 2.x path), so registry:3 runs on its built-in configuration; the audit's row marked it CONFORMS in error, 2027-01-05)<br>`delete-enabled` (containers R1, 2027-01-05) |
<!-- END GENERATED: conformance -->
