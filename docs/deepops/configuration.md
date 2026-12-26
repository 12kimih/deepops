# Configuration

- [Configuration](#configuration)
  - [The DeepOps configuration directory](#the-deepops-configuration-directory)
  - [Modifying the Ansible inventory](#modifying-the-ansible-inventory)
  - [Modifying Ansible variables](#modifying-ansible-variables)
    - [Optional features](#optional-features)
    - [Role parameters](#role-parameters)
    - [Finding variables to change](#finding-variables-to-change)
    - [Which file should my variables go in?](#which-file-should-my-variables-go-in)
  - [Adding custom playbooks](#adding-custom-playbooks)
  - [Managing your configuration directory in Git](#managing-your-configuration-directory-in-git)
  - [Keeping secrets out of Git with Ansible Vault](#keeping-secrets-out-of-git-with-ansible-vault)
  - [Using multiple configuration directories for separate clusters](#using-multiple-configuration-directories-for-separate-clusters)

## The DeepOps configuration directory

When you first clone the DeepOps repository and run `scripts/setup.sh`, the setup script creates a new directory called `config` from the [`config.example` directory](../../config.example): the inventory and its variables (`inventory`, `group_vars/`, `host_vars/`), which Ansible reads from the inventory directory alone.
This directory is your DeepOps configuration directory, and contains the files that govern the behavior of the Ansible playbooks used by DeepOps.

Every other file of `config.example` (Helm values, Kubeflow manifests, `env.sh`, `requirements.yml`, the example playbooks) is the default the tools read while `config/` has none of its own (`deepops_config_file` in `scripts/common.sh`).
To change one, put your version at the same path under `config/`. A file left equal to `config.example`'s says nothing and would hide the next update, so `scripts/deepops/config_lint.py` refuses it (`--fix` deletes it).

In particular, the configuration includes:

- `config/inventory`: The [Ansible inventory file](https://docs.ansible.com/ansible/latest/user_guide/intro_inventory.html) that lists the hosts in your cluster
- `config/group_vars/all.yml`: An Ansible [variables file](https://docs.ansible.com/ansible/latest/user_guide/playbooks_variables.html) that contains variables we expect to work for all hosts
- `config/group_vars/k8s_cluster.yml`: Variables specific to deploying Kubernetes clusters
- `config/group_vars/slurm-cluster.yml`: Variables specific to deploying Slurm clusters
- `config/env.sh` (optional): Global variables that override default variable values for all `sh` files in `scripts/*`.
- `config/requirements.yml` (optional): An Ansible Galaxy [requirements file](https://docs.ansible.com/ansible/latest/galaxy/user_guide.html#installing-roles-and-collections-from-the-same-requirements-yml-file) that contains a list of custom Collections and Roles to install. Collections and Roles required by DeepOps are stored in a separate `roles/requirements.yml` file, which should not be modified.

It's expected that most DeepOps deployments will make changes to these files!
The inventory file will be different for every cluster;
but we also expect that most people will make changes to the Ansible variables that determine how DeepOps behaves.
While the example configuration contains good defaults (in our opinion!), every cluster is different, and a lot of the features in DeepOps can be configured or are optional.

For example, you may choose to:

- Enable or disable optional features, such as installing a container registry
- Change the version of software being installed, such as the Slurm version
- Or change the download URL used for a software install, if you want to point to a different mirror

However, unless you're developing changes to DeepOps itself, you should never have to make changes _outside your configuration directory_.
(If you do, that's a sign that we haven't made our playbooks configurable enough, and you should open an issue or PR to fix that!)

Ideally, we expect that all customizations for a specific cluster should be made in the configuration directory for that cluster.
There are a few exceptions to this in the [example workloads directory](../../workloads), but in most cases it should be possible to copy these to your config directory to manage with the rest of your configuration.

## Modifying the Ansible inventory

Every cluster deployed with DeepOps will have its own [Ansible inventory file](https://docs.ansible.com/ansible/latest/user_guide/intro_inventory.html).
This file defines the list of hosts that are in your DeepOps cluster, and has several sections depending on how your cluster is configured.

In general, we expect that there will always be a section labeled `[all]` that contains a list of every host in the cluster.
If you need to supply the IP addresses of your hosts, you will usually specify those IPs here as well.
For example:

```bash
[all]
my-cluster-controller      ansible_host=10.0.0.1
my-cluster-compute-01      ansible_host=10.0.0.2
my-cluster-compute-02      ansible_host=10.0.0.3
```

(Note that, by default, DeepOps will set the hostname of these machines to match the inventory hostname!
If you don't want this, you can set `deepops_set_hostname: false` using the instructions in [the next section](#modifying-ansible-variables).)

The example DeepOps inventory also includes groups for the different components of Kubernetes clusters (`kube_control_plane`, `etcd`, and `kube_node`),
and groups for the different components of Slurm clusters (`slurm-master` and `slurm-node`).
These groups are used by DeepOps to determine which playbooks run on which nodes for each type of cluster,
and you should add nodes to these groups based on how you want to lay out your cluster.
For example:

```bash
[slurm-master]
my-cluster-controller

[slurm-node]
my-cluster-compute-01
my-cluster-compute-02
```

If you want to further sub-divide your cluster, or target particular hosts with playbooks, you can add other inventory groups to this file!
A component's inventory group decides where it is installed: a component playbook runs on the whole cluster (`hostlist`, `slurm-cluster` by default) and converges every host to what its group says, present on the component's hosts (the [NFS server playbook](../../playbooks/generic/nfs-server.yml) installs the server on `slurm-nfs`, for example) and kept or removed elsewhere ([component state](component-state.md)). `--limit` or `-l` only narrows the hosts a play runs on; to move a component to other hosts, change its inventory group, not `hostlist`.

For more information on using Ansible inventory files, we recommend reading the [Ansible documentation](https://docs.ansible.com/ansible/latest/user_guide/intro_inventory.html).

## Modifying Ansible variables

After the inventory file, the next most common customization is to modify the Ansible variables used for your cluster.
These variables are included in the various files under [`config/group_vars`](../../config.example/group_vars).

### Optional features

DeepOps uses Ansible variables extensively as boolean "flags", to turn on and off optional features.
In different situations, you may want to enable features that DeepOps doesn't set up by default, or turn off features that are enabled by default.

For example, the [slurm-cluster playbook](../../playbooks/slurm-cluster.yml) automatically deploys a container registry on the Slurm controller (`slurm-master`) by default.
This is useful if you plan to use containers on your cluster, but you might not want to do this if you do all your development outside containers!
This feature can be disabled by setting `slurm_enable_container_registry: false` in your DeepOps configuration.

### Role parameters

Many of the Ansible roles in DeepOps are parameterized, allowing you to change values such as component versions, download URLs, or filesystem paths.

For example, the [OpenMPI role](../../roles/openmpi) installs the OpenMPI release set by `openmpi_version` in its defaults.
However, some applications still don't work with more recent versions of OpenMPI, and you may want to install an older release instead.
You can do this with an Ansible variable by setting `openmpi_version: "<older version>"`.

### Finding variables to change

At this point, the natural question is, "where can I find what variables are available to change?"
The [example configuration files](../../config.example/group_vars) list the most common parameters you may want to change.
In particular, these files contain all of the flags that enable or disable features in [k8s-cluster.yml](../../playbooks/k8s-cluster.yml) or [slurm-cluster.yml](../../playbooks/slurm-cluster.yml).

Every default lives in the `defaults` directory of one role, which may hold variables the example does not list; you override any of them from your configuration files.
The example follows the convention of `sshd_config` and Kubespray's sample inventory:

- `#name: value` shows the setting commented at exactly its default. Uncomment it only to change it.
- `#name: value  # example` shows a value a site might set (always so for a setting without a default).
- An uncommented line is a value the example site sets differently from the default.

Your `config/` should likewise hold only what differs from the defaults, so a default that improves in a later DeepOps reaches your cluster.
To keep a value even if its default changes, say why in a `# site:` comment right above it.
`scripts/deepops/config_lint.py` enforces this for both directories (`--fix` comments out or deletes a line that restates a default, and updates a stale commented default).

#### Sizes

Every size a configuration or a role sets (memory, disk, quota, retention, cache, a byte limit) is binary-round, in a binary unit: a power of two, or one and a half times one (16, 24, 32, 48, 64, 96, 128, 192, 256, 384).
So `128GB` of Prometheus history, never `130GB`; `48G` or `64G` of quota, never `50G`; `8T`, never `10T`.
`130` is `128 + 2`, a sum of two powers of two, but not of two neighbouring ones, and is refused.

Each size is written in the form the tool that reads it documents, and some of them spell a binary unit as a decimal one, which the setting's comment says:

| Reader | Write | Binary units | Decimal (never written) |
|--------|-------|--------------|--------------------------|
| systemd (`MemoryMax`, `journald`) | `32G` | `K`, `M`, `G`, `T` | none |
| Prometheus (`prometheus_retention_size`) | `128GB` | `KB`, `MB`, `GB`, `TB` are powers of two | none |
| Docker (`*_max_memory`, `docker_build_cache_max`, `default-shm-size`) | `8GB`, `512m` | `k`, `m`, `g`, with an optional `b` or `ib` | none |
| rsyslog (`rsyslog_client_queue_max_disk`) | `1g` | lower case `k`, `m`, `g` | upper case `K`, `M`, `G` |
| Kubernetes (`container_registry_storage_size`) | `96Gi` | `Ki`, `Mi`, `Gi` | `k`, `M`, `G` |
| quotas (`block_hard`) | `3T` | `K`, `M`, `G`, `T`; a bare number is KiB | none |
| a number in a setting named `_bytes`, `_mib`, `_gib` | `16384` | the name's unit | a name ending `_mb` or `_gb` |

[`plugins/module_utils/sizes.py`](../../plugins/module_utils/sizes.py) holds each form and the rule, and is the one reading of a size: the Ansible filter `size_bytes`, the cluster tools (`cluster_tools.sizes`) and the Slurm accounting spec read sizes through it.
`config_lint.py sizes` holds both config directories to it (the settings it knows are `SIZE_SETTINGS` there), and `tests/config-lint/test_sizes.py` holds the role defaults to it, failing on a default that looks like a size and is not named there.
A size a disk, a GPU or an upstream fixes is written as it is: a node's `RealMemory` and its partitions' `DefMemPerCPU` (its memory over its CPUs) are not checked, and any other such value carries `# as is: <whose figure>` on its line or the line above.
A measured figure in prose (a rate, what a run used) is written in binary units too, unless it quotes a tool that prints decimal ones (nccl-tests' GB/s).

Because defaults now reach your cluster with an upgrade, preview a deploy:

```bash
uv run python scripts/deepops/settings.py diff          # what the next deploy changes on each host
uv run python scripts/deepops/settings.py show <host>   # every setting, and where it comes from
uv run python scripts/deepops/settings.py compare <config> <config>   # what clusters of one code set differently
```

Each deploy ends by recording on every host what it deployed there (the deepops and config commits, as the custom fact `ansible_local.deepops_deploy`, by `roles/deploy_record`), so `diff` starts each host from its own last deploy, however that deploy was limited and whoever ran it.
A run with `--tags` is kept apart as the deploy's partial record and never replaces its last full run, the one `diff` starts from (a run of one area would otherwise mark every other area deployed).
The record is bookkeeping: it never counts as a change (a converged rerun stays `changed=0`) and `--check` does not write it.
It reads those records from what the controller keeps of each host's facts (`plugins/cache/inventory_facts.py`); when they are missing or expired it prints the command that refreshes them (`ansible ... -m ansible.builtin.setup -a filter=ansible_local`, which connects).
`--from <revision>` (with `--config-from <revision>`) starts every host from one revision instead.
Besides the values, `diff` names each config file a value reads (the roster `people.yml` through `people_roster`, the Slurm accounting file through `slurm_accounting_file`) whose content changed, with the settings that read it: such a value is the same text whatever the file holds.
Apart from that refresh, nothing connects to a host or decrypts a vaulted value.

### Which file should my variables go in?

**Group variables** are applied to all the hosts in an Ansible inventory group.
These variables are specified in files named for the inventory group used, in the `config/group_vars` directory:

<!-- BEGIN GENERATED: tree:config.example/group_vars -->
```text
├── config.example/group_vars
│   ├── all.yml
│   ├── k8s_cluster.yml
│   ├── ldap-server.yml
│   ├── netapp-trident.yml
│   ├── nis-master.yml
│   ├── server-cluster.yml
│   ├── slurm-cluster.yml
│   └── slurm-login.yml
```
<!-- END GENERATED: tree:config.example/group_vars -->

So, for example, variables in the `all.yml` file will apply to all the hosts in your inventory;
but variables in the `slurm-cluster.yml` file will only be used for hosts in the `slurm-cluster` inventory group.
If you add more inventory groups, you can add files to `group_vars` to apply variables to them.

**Host variables** are variables that should only be used for a specific host.
This kind of variable should be used for parameters that vary across each machine,
such as IP addresses,
or test configurations,
such as installing a different version of the NVIDIA driver on a host where you're testing an upgrade.
These variables go in files named for each host in the `host_vars` directory:

```bash
config/host_vars/
`-- gpu01
```

The variables in `host_vars/gpu01` would only be applied for a host named `gpu01`.

## Adding custom playbooks

In the process of setting up your cluster, you may want to write your own Ansible playbooks for features that DeepOps doesn't include!

For example, DeepOps doesn't (yet) include a playbook for installing the classic Linux game [Pingus](https://pingus.seul.org/).
If you wrote an Ansible playbook for installing Pingus on your cluster (to give your users a way to [entertain themselves while their code compiles](https://xkcd.com/303/)),
you would put it in your `config/playbooks` directory:

```bash
config/playbooks/
`-- pingus.yml
```

This playbook can then be run with Ansible like any other DeepOps playbook:

```
ansible-playbook config/playbooks/pingus.yml
```

And can make use of variables in your `config` directory like other playbooks.

## Managing your configuration directory in Git

We recommend creating a separate Git repository for managing your cluster configuration, so that you can track changes to your cluster independently of DeepOps changes and upgrades.
(The DeepOps [`.gitignore` file](../../.gitignore) is set up to facilitate this by ignoring directories that start with the string `config`, except for `config.example`.)

A good practice is to start a new Git repository from the configuration `scripts/setup.sh` creates (the inventory, `group_vars` and `host_vars` of config.example; every other file of config.example is a default the tools read while the site has none, so copy one into `config/` only to change it).
`setup.sh` also writes the repository's `.gitignore`, which keeps the vault password (`.vault-pass`) out of it; in a configuration made another way, write that file before the first `git add` ([its lines](managing-cluster-config.md#2-make-config-its-own-private-git-repo)):

```bash
./scripts/setup.sh
cd config
git init
git add -A
git commit -m "Start from the example configuration"
```

And then pushing this repository to a remote Git host, such as Github:

```bash
cd config/
git remote add origin <your-git-remote>
git push -u origin main
```

Once you have a repository set up, you can use it to track changes as you configure your cluster.
For example, if you change the version of Slurm being installed:

```bash
cd config/group_vars/

# Edit your Slurm configuration, e.g. pin slurm_version
vim slurm-cluster.yml

git add slurm-cluster.yml
git commit -m "Pin Slurm to <version>"
```

## Keeping secrets out of Git with Ansible Vault

Your `config` directory is ignored by Git by default, but if you version it in a
(private) repository as recommended above, you should still **encrypt any
secrets** rather than storing them in plain text. DeepOps uses
[Ansible Vault](https://docs.ansible.com/ansible/latest/vault_guide/index.html)
for this.

Typical values that should be encrypted include:

- `slurm_db_password` (the SlurmDBD database credential)
- The MUNGE key file (`slurm_munge_key_file`: [the MUNGE key](../slurm-cluster/munge-key.md)) and the Slurm repository signing key (`slurm_repo_signing_key_file`): vault-encrypted files the first play creates when missing (`roles/site_secrets`)
- `grafana_cfg_pass` (Grafana admin password)
- Container registry credentials (`docker_login_registries`, `standalone_container_registry_cache_username`/`password`)
- Any BMC/IPMI credentials used for provisioning (`bmc_password`)
- Slack credentials (`alertmanager_slack_api_url`, `slack_bot_token`)

Each secret is vaulted inline with `ansible-vault encrypt_string`, in the same
group_vars file as its plaintext neighbours; how to encrypt, read back and re-key a
value is in [Managing private cluster config](managing-cluster-config.md#4-secrets-via-ansible-vault-encrypted-values-grep-able-names).
`scripts/deepops/config_lint.py` refuses a vars file vaulted whole (check `vaulted`): its
setting names are unseen by everything that reads the config without the password (the
deploy preview, the component digests `deploy.py` judges by), so a change there would
reach no host.

So that you don't have to type the vault password on every run,
[`ansible.cfg`](../../ansible.cfg) already points Ansible at a password file. Ansible
does not start without that file, whether or not a run reads a vaulted value;
`scripts/setup.sh` makes one, with a random password, for the configuration it creates:

```ini
vault_password_file = ./config/.vault-pass
```

DeepOps' own Git ignores `.vault-pass` (and any `*.vault-pass` file), and so does the
`.gitignore` `setup.sh` writes in the configuration, whose repository is another one.
Store the password in a password manager and recreate the file on each admin
workstation: a configuration cloned there comes without it.

## Using multiple configuration directories for separate clusters

If you're running multiple clusters, you can keep their configuration in separate configuration directories within the same DeepOps repository clone:

```bash
config.cluster-0
`-- group_vars
config.cluster-1
|-- group_vars
`-- host_vars
config.cluster-2
|-- group_vars
|-- host_vars
`-- playbooks
```

These configuration directories can each have their own inventory files, Ansible variables, and playbooks.

You can then run Ansible for each of the clusters independently by specifying the inventory file on the command line:

```bash
ansible-playbook -i config.cluster-1/inventory playbooks/slurm-cluster.yml
```
