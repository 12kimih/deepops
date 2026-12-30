# DeepOps documentation

Every guide, by what you want to do. New here? Start with the [main README](../README.md), then the deployment guide of your scheduler.

## Start

| Guide | What it covers |
|---|---|
| [Slurm deployment](slurm-cluster/README.md) | A Slurm cluster from the operating system up |
| [Kubernetes deployment](k8s-cluster/README.md) | A Kubernetes cluster from the operating system up |
| [One server](ngc-ready/README.md) | Driver, Docker and GPU containers on one server, no scheduler |
| [Installing the operating system](pxe/README.md) | Network installation, with [MAAS](pxe/maas.md) as the worked example |
| [Platforms](deepops/platforms.md) | Supported operating systems and what each still lacks |
| [Without Internet access](airgap/README.md) | Mirrors of [apt](airgap/mirror-apt-repos.md), [RPM](airgap/mirror-rpm-repos.md), [image](airgap/mirror-docker-images.md) and [HTTP](airgap/mirror-http-files.md) sources, and [one server from them](airgap/ngc-ready.md) |

## Configure

| Guide | What it covers |
|---|---|
| [Configuration](deepops/configuration.md) | How settings work and where each belongs |
| [Managing the configuration](deepops/managing-cluster-config.md) | Keeping it in a private repository, with encrypted secrets |
| [Several clusters](deepops/multi-cluster.md) | One DeepOps for many clusters, their names and Slack apps |
| [Choosing roles and playbooks](deepops/choosing-roles-and-playbooks.md) | Every component, and which of two alike to take |
| [Component state](deepops/component-state.md) | What switching a component off removes |
| [Naming](deepops/naming.md) | Names of settings, files and units |
| [Utility playbooks](deepops/utilities.md) | The playbooks run by hand |

## Operate

| Guide | What it covers |
|---|---|
| [Ansible](deepops/ansible.md) | The environment, previews and the run history |
| [Updating](deepops/update-deepops.md) | Moving a running cluster to newer components |
| [Versions](deepops/versions.md) | Every pinned version |
| [Validation](deepops/validation.md) | Checks before and after a deploy |
| [The services' budget](deepops/service-budget.md) | What the system keeps from jobs and people, and how deepops' own services share it |
| [Maintenance windows](deepops/maintenance-window.md) | Planned downtime |
| [Package mirror](deepops/package-mirror.md) | Dated snapshots of the package repositories on shared storage |
| [Hand changes](deepops/host-drift.md) | Finding what was changed on a host outside DeepOps |
| [Home links](deepops/home-links.md) | People's caches and installs on a server's data disk, as links |
| [Boot failures](deepops/boot-failures.md) | What keeps a node from starting |
| [Remote management](deepops/bmc.md) | BMC, IPMI, power and console |
| [Restart after a crash](deepops/crash-restart.md) | What brings a host back after a power cut, a panic or a freeze |
| [Disk health](deepops/disk-health.md) | Each disk's own verdict, an SSD's wear and errors, as alerts |
| [RAID controllers](deepops/raid.md) | Their health and cache policy |

## People and access

| Guide | What it covers |
|---|---|
| [Accounts](deepops/accounts.md) | The roster, LDAP or NIS, SSH keys, portal login |
| [Administrator rights](slurm-cluster/cluster-sudo-netgroup.md) | `sudo` from the directory |
| [Login sessions](deepops/ssh-rate.md) | How many new SSH sessions a person may open |
| [Private /tmp at login](slurm-cluster/login-private-dirs.md) | Each login's own `/tmp` |
| [Login leftovers](slurm-cluster/login-leftovers.md) | What people leave running on a login node, kept or cleaned |
| [Login load](slurm-cluster/login-load.md) | Programs there that load the scheduler or the shared storage, ended |
| [Cluster bot](slurm-cluster/cluster-bot.md) | Requests in Slack |
| [User docs site](deepops/docs-site.md) | The website a cluster's users read; [writing rules](deepops/docs-site-writing.md) in Korean |
| [Korean texts](deepops/korean-style.md) | How every Korean text is written (in Korean), and the [glossary](deepops/terms.md) its words come from |

## Slurm

| Guide | What it covers |
|---|---|
| [Using Slurm](slurm-cluster/slurm-usage.md) | Commands and first jobs |
| [Config files from settings](slurm-cluster/slurm-conf.md) | `slurm.conf` and the files beside it |
| [GPUs through NVML](slurm-cluster/nvml.md) | How Slurm finds GPUs |
| [Accounting](slurm-cluster/accounting.md) | Accounts, QoS and limits |
| [Slurm built with a patch](slurm-cluster/slurm-patches.md) | Sizes for each node, one partition a GPU type |
| [Upgrades and renaming](slurm-cluster/slurm-upgrade.md) | Packages, versions and the cluster's name |
| [Job environment](slurm-cluster/job-environment.md) | Directories, caches and containers in a job |
| [Prolog and epilog](slurm-cluster/slurm-prolog-epilog/README.md) | Scripts before and after a job |
| [Cleanup after a job](slurm-cluster/epilog-job-scoped-cleanup.md) | What is stopped and removed |
| [Docker in jobs](slurm-cluster/docker-in-slurm-jobs.md) | Giving jobs Docker |
| [Graphics and video](slurm-cluster/gpu-graphics.md) | Rendering on GPUs in a job |
| [Performance example](slurm-cluster/slurm-perf-cluster.md) | A cluster tuned for multi-node jobs |
| [One node](slurm-cluster/slurm-single-node.md) | Slurm on a single server |
| [Large deployments](slurm-cluster/large-deployments.md) | Separate login, monitoring and storage servers |
| [MUNGE key](slurm-cluster/munge-key.md) | The key all nodes share |
| [Uninstalling](slurm-cluster/slurm-uninstall.md) | Taking Slurm off |
| [Warewulf node images](slurm-cluster/warewulf.md) | Stateless nodes |

## Kubernetes

| Guide | What it covers |
|---|---|
| [Using Kubernetes](k8s-cluster/kubernetes-usage.md) | Commands and first workloads |
| [Helm](k8s-cluster/helm.md), [ingress](k8s-cluster/ingress.md) | Cluster services |
| [Monitoring upgrade](k8s-cluster/monitoring-upgrade-92.md) | Moving the monitoring chart to version 92 |
| [MIG](k8s-cluster/nvidia-mig.md) | Splitting a GPU |
| [Network Operator](k8s-cluster/nvidia-network-operator.md), [RoCE](k8s-cluster/roce-perf-k8s.md) | Fast networks in pods |
| [Run:ai and KAI Scheduler](k8s-cluster/runai.md) | GPU queues and fractions |
| [Behind a proxy](deepops/proxy-k8s-cluster.md) | Deploying through an HTTP proxy |

## GPUs and software

| Guide | What it covers |
|---|---|
| [Software modules](slurm-cluster/software-modules.md) | CUDA versions and EasyBuild through Lmod |
| [DCGM](slurm-cluster/dcgm.md) | GPU health and diagnostics |
| [DGX software](deepops/dgx-software-stack.md), [DGX firmware](deepops/dgx-diagnostic-firmware.md) | NVIDIA DGX systems |
| [Apptainer](container/apptainer.md), [Podman](container/podman.md) | Running and building containers without root |
| [Registry login](container/docker-login.md), [registry cache](container/nginx-docker-cache.md) | Pulling images |
| [Shared model cache](model-workflows/shared-cache.md), [serving](model-workflows/vllm-quickstart.md), [fine-tuning readiness](model-workflows/finetune-readiness.md) | Models |

## Storage

| Guide | What it covers |
|---|---|
| [NFS](slurm-cluster/slurm-nfs.md), [NFS with TLS](deepops/nfs-tls.md) | Shared directories |
| [Scratch](slurm-cluster/scratch.md) | Space that is cleaned up |
| [Shared space](slurm-cluster/shared-space.md) | Common data and project folders |
| [Disk quotas](deepops/disk-quota.md) | Limits per person |
| [Local disks](deepops/local-disks.md) | A host's own disks: job scratch on nodes, /tmp on logins |
| [Node tuning](deepops/node-tuning.md) | What each firmware, kernel and NCCL setting does to a GPU node, measured |
| [I/O sharing](slurm-cluster/io-fairness.md) | Keeping one job from slowing storage for all |
| [IBM Storage Scale](slurm-cluster/storage-scale-client.md) | The client on nodes |

## Network and monitoring

| Guide | What it covers |
|---|---|
| [Monitoring](slurm-cluster/slurm-monitor.md) | Prometheus, Grafana, Alertmanager and the reports |
| [Alerts](slurm-cluster/alerts.md) | Every alert, why it fires and what to do |
| [Energy ledger](slurm-cluster/energy-ledger.md) | Each job's energy by day, and each lab's by month |
| [Log search](slurm-cluster/log-search.md) | Every host's log lines searched in Grafana, by administrators only |
| [Record archive](slurm-cluster/record-archive.md) | Metrics, logs and job records kept compressed for good |
| [Status mail](slurm-cluster/status-mail.md) | The cluster's state in one mail a day |
| [Central logs](misc/syslog.md) | rsyslog |
| [Node networking](deepops/netplan.md) | Addresses and links |
| [Firewall](misc/firewall.md), [ports](misc/network-ports.md), [outgoing traffic](slurm-cluster/egress-policy.md) | What may connect to what |

## Work on DeepOps

| Guide | What it covers |
|---|---|
| [Architecture](deepops/architecture.md) | What each directory holds |
| [Testing](deepops/testing.md) | The checks and how to add one |
| [Conformance records](deepops/conformance.md) | What each component's own documentation asks for, and where it is met |
