# Slurm Monitor

- [Slurm Monitor](#slurm-monitor)
  - [Introduction](#introduction)
  - [Exporters](#exporters)
  - [Grafana](#grafana)
  - [Prometheus](#prometheus)
  - [Alertmanager](#alertmanager)
  - [Slack usage report](#slack-usage-report)

## Introduction

By default DeepOps deploys a monitoring stack alongside Slurm. This can be disabled by setting `slurm_enable_monitoring` to `false`.

DeepOps runs a `dcgm-exporter` container on every GPU node. This container exports various GPU utilization and metadata to a Prometheus database running on the `slurm-metric` nodes. The `slurm-metric` nodes also run a Grafana server that connects to the Prometheus database to visualize the data. Ad-hoc metric queries can be made against the Prometheus server, but monitoring is typically done through the dashboard on Grafana.

## Exporters

Prometheus renders its scrape targets from the component map
(`roles/deploy_defaults/vars/main.yml`; `prometheus_exporters` in `roles/prometheus_paths`
gives each exporter's port): an exporter is scraped exactly where it is present, so one
turned off or moved stops being scraped. Prometheus adds a `host` label (the target
address without its port) so queries and alerts can join exporters:

<!-- BEGIN GENERATED: exporters -->
| Exporter | Runs on | Port |
|---|---|---|
| `node-exporter` | `slurm-cluster`, `server-cluster` | `node_exporter_port` (9100) |
| `ipmi-exporter` | `slurm-cluster`, `server-cluster` | `ipmi_exporter_port` (9290) |
| `dcgm-exporter` | `slurm-node`, `server-cluster` | `dcgm_exporter_port` (9400) |
| slurmctld (Slurm itself) | the controller | `slurm_slurmctld_port` (6817) |
<!-- END GENERATED: exporters -->

Slurm's metrics come from slurmctld itself (`MetricsType=metrics/openmetrics`): Prometheus
scrapes its `/metrics/<set>` endpoints for each set in `prometheus_slurmctld_metrics`
(jobs, nodes, partitions, scheduler). The metric names are Slurm's own; the tests check
every name the Slurm dashboard reads against the pinned release's
(`tests/cluster-tools/slurm-names.json`, from `scripts/deepops/slurm_names.py`).

`ipmi-exporter` reads the BMC in-band (hosts with `/dev/ipmi0`) and provides whole-system power draw
(`ipmi_dcmi_power_consumption_watts`), PSU, fan and temperature sensors. The GPU dashboard
falls back to it when a node has no ACPI power meter (`node_hwmon_power_average_watt`).
It is asked once a minute, with 30 s to answer, as its guide's example has it: a slow BMC takes
10 s and more. Install it on its own with `playbooks/slurm-cluster/prometheus-ipmi-exporter.yml`.

A host's whole wall power is one series for every host, `host:wall_power_watts{host,
source}` (`roles/prometheus/files/rules/power.yml`): the ACPI power meter where the host
has one (`source="hwmon"`), else the BMC's DCMI reading (`source="dcmi"`; a reading of 0,
which some BMCs give for "no reading", is none). Some servers (DGX systems among them)
have no ACPI meter and report wall power only through the BMC: they need the IPMI
exporter. Read power from this series, never from either source alone; the energy
ledger does ([Energy ledger](energy-ledger.md)).

The node and GPU exporter containers look like this (host networking, so PORTS is empty; they listen on `node_exporter_port` and `dcgm_exporter_port`):

```bash
# View the DCGM Exporter container on a GPU node
$ sudo docker ps
CONTAINER ID        IMAGE                              COMMAND                  CREATED             STATUS
PORTS                    NAMES
139fe402640f        quay.io/prometheus/node-exporter   "/bin/node_exporter ..." 56 minutes ago      Up 56 minutes                                docker.node-exporter.service
0da9e3f1a7c8        nvcr.io/nvidia/k8s/dcgm-exporter   "/usr/bin/dcgm-expor..." 56 minutes ago      Up 56 minutes                                docker.dcgm-exporter.service
```

### node-exporter on Rocky Linux

node-exporter runs the same pinned container on every platform, as its README's Docker
form (`--net=host --pid=host`, the host's `/` read-only at `/host`). Two things differ
on Rocky Linux:

- **SELinux stays enforcing.** The container runs with
  `--security-opt label=disable` (`node_exporter_security_options`), Docker's way to
  turn off label confinement for one container, so it reads the host's `/`, `/proc`,
  `/sys` and D-Bus whether or not Docker's own SELinux support (`selinux-enabled` in
  `daemon.json`) is on. Nothing on the host is relabelled: Docker's `:z`/`:Z` on a
  system directory "renders your host machine inoperable". The exporter's
  `node_selinux_*` metrics describe the container's view, not the host's (the collector
  reads the process's own mounts and `/etc/selinux/config`); deepops reads none of them.
- **firewalld filters port 9100.** Docker adds no firewall rule for a host-network
  container, so `node_exporter_port` is filtered like any host process. firewalld is
  Rocky Linux's firewall, and its default zone, `public`, lets in only ssh, cockpit and
  dhcpv6-client: where it runs, Prometheus' scrapes from another host are rejected (the
  target is down, and `ExporterDown` or, with every exporter of the host shut out,
  `HostDown` fires) until the port is opened. Open it to the Prometheus host alone, with
  firewalld's predefined service for it:

  ```bash
  sudo firewall-cmd --permanent --zone=public \
    --add-rich-rule='rule family="ipv4" source address="<prometheus-host-address>" service name="prometheus-node-exporter" accept'
  sudo firewall-cmd --reload
  ```

  Use the zone the host's interface is in (`firewall-cmd --get-active-zones`). The
  role does not open it: inbound filtering is the site's, or `roles/ingress_policy`'s
  where that runs. The other exporters' ports (the table above) need the same.

## Grafana

Grafana files the dashboards by subject, in the same folders on every cluster
(`grafana_dashboard_folders`), each only where a dashboard fills it: a cluster without
Slurm has no Slurm folder. The address names the cluster; no folder or title does. A
title says on its own what the dashboard shows (a starred list or a link shows the title
alone), and each dashboard has a fixed UID, so links survive renames. Its data source is a
variable, so the same dashboard can read another cluster's Prometheus (Grafana's
dashboard best practices):

<!-- BEGIN GENERATED: dashboards -->
| Folder | Dashboard | UID | Shows | Installed by |
|---|---|---|---|---|
| Cluster | Cluster overview | `cluster-overview` | The whole cluster on one screen: hosts, open alerts, GPUs, jobs and disks. | `slurm_metrics` |
| Nodes | GPU node | `gpu-nodes` | One GPU node: GPUs (DCGM), host resources (node-exporter) and system power (BMC). | `grafana` |
| Nodes | Node details | `node-exporter-hosts` | Every host in depth. Upstream "Node Exporter Full" (grafana.com dashboard 1860); panels for collectors or sensors a host lacks stay empty. | `grafana` |
| Slurm | Slurm scheduler | `slurm-scheduler` | Nodes, CPUs, GPUs, jobs and scheduler health of the Slurm cluster (slurmctld's own metrics). | `slurm_metrics` |
| Slurm | GPU allocation | `slurm-gpu-allocation` | Who holds which GPU: Slurm allocation (roles/slurm_metrics) against usable capacity, joined with DCGM utilisation; each job's GPU use, with User and Job to pick your own. | `slurm_metrics` |
| Storage | NFS and disks | `storage-io` | Who drives the NFS exports and the disks behind them, by node, job, login and person. | `grafana` |
| Storage | Storage by person | `storage-person` | One person's space and files against their levels, folders worth cleaning, and their jobs' and logins' I/O and disk time on the shared storage: the figures usage storage and usage io print, over time. | `grafana` |
| Storage | Shared filesystems | `shared-filesystems` | What each job, person, account and node asks of the network and parallel filesystems, by operation, how long the operations take, and who was the largest while the filesystem kept its clients waiting. | `fs_usage` |
<!-- END GENERATED: dashboards -->

The dashboards deepops builds are Python (`scripts/dashboards/`, shared building blocks in
`grafana.py`); `scripts/dashboards/build.py` writes the JSON the roles ship, and the
checks fail when that JSON is stale. Edit the Python, never the JSON. Node details
is the upstream file, kept as is but for its title, the `deepops` tag and the menu below.

A dashboard shows only what the cluster has series of. The two storage dashboards read
the NFS exports, the NFS server's disks and the disk time measured on them. A cluster
that neither serves nor mounts its storage over NFS (`slurm_enable_nfs_server` and
`slurm_enable_nfs_client_nodes` both off, its home on GPFS or Lustre) gets their other
forms (`grafana_dashboard_forms`, the `-local` files). **Disks** keeps the logins' disk I/O
and the slices' I/O waits; **Storage by person** loses the disk time panel. Each form keeps
its UID and file name, so every alert's link still opens it. The user docs list each in
the form the cluster has (`scripts/docs/site_facts.py`).

Every dashboard's header has a Dashboards menu (the dashboards tagged `deepops`, at the
same time range). A job or a node in a table or a legend is a link: a job opens GPU
allocation with only that job chosen, a node its GPU node and Node details pages.
Viewers can use the menus, variables and links; nothing needs edit rights.

Each component installs its dashboards under their folder's directory
(`grafana_dashboards_dir/<folder>/<set>/`) and removes the ones it no longer ships;
Grafana then deletes those, so the files are the only source of truth. Each folder has
one provider and a fixed UID, its key in `grafana_dashboard_folders`. File provisioning
does not repair everything itself (it never moves a dashboard when its folder changes,
renames a folder, or removes a dashboard it stopped managing), so the grafana role
finishes with `grafana_reconcile.py`, which converges those, deletes
`grafana_retired_dashboards`, and removes once empty the folders of earlier versions
(`grafana_retired_dashboard_folders`) and those no dashboard fills; `--check` shows what
it would do.
The Prometheus datasource has the fixed uid `prometheus`.

The search over every host's log lines is apart from all this, in an organisation only the
administrators are in: [Log search](log-search.md).

### Who signs in, and where

Grafana signs people in itself, each as a Viewer of every dashboard:

- **The cluster's accounts, with their own password**, while the site has an LDAP directory
  (`grafana_ldap_enabled`, docs/deepops/accounts.md). Another directory than deepops' own
  is set with `grafana_ldap_host`, `grafana_ldap_search_base`, `grafana_ldap_bind_dn` and
  `grafana_ldap_ca_src` (roles/grafana/defaults/main.yml).
- **The roster's Slack members**, while `grafana_slack_client_id` is set
  (docs/deepops/accounts.md#signing-in-to-grafana-with-slack): the same Grafana user as
  with the password.

Nobody else sees anything: a Viewer can send any query to the data source, so a visitor
who signed in as nobody could read every figure about people. Someone taken off the roster
is removed from Grafana at the next deploy. The administrator is
`grafana_cfg_user` with `grafana_cfg_pass`, enforced on every run even on an existing
database; vault a real one in `config/`.

Grafana listens on loopback. People reach it through the web gateway (`roles/web_gateway`,
`slurm_enable_web_gateway` or `server_enable_web_gateway`): nginx from nginx.org's own
repository on the monitoring host, TLS only, at
`https://<web_gateway_server_name>:<web_gateway_port>/`, which every message of the cluster
links, and its port opened in `ingress_policy_tcp_ports`. `web_gateway_server_name` is a
name or the host's public IP address, and the certificate comes one of two ways
(`web_gateway_tls`):

- `files`: a certificate and its key under the inventory (`web_gateway_tls_cert_src`,
  `web_gateway_tls_key_src`, the key vaulted), such as an organization's wildcard one; a
  renewed one goes in with
  [`vault_certificate.py`](../deepops/managing-cluster-config.md#4-secrets-via-ansible-vault-encrypted-values-grep-able-names);
- `acme`: nginx asks Let's Encrypt for one and renews it by itself (its ACME module). An IP
  address needs no name: Let's Encrypt issues it on its six-day `shortlived` profile, which
  the role asks for. Let's Encrypt checks the host from the internet, on port 80
  (`web_gateway_acme_challenge: http-01`, the default: open 80 in
  `ingress_policy_tcp_ports` and at any firewall in front; the gateway answers nothing else
  there) or on 443 (`tls-alpn-01`, with `web_gateway_port: 443`).

What it adds in front of Grafana:

- the connection's own address, in Grafana's log and in its own: Grafana alone takes the
  address a client writes in a header, so a guesser could have someone else banned;
- at most `web_gateway_login_per_minute` password tries a minute from one address
  (Grafana stops a login name after five wrong ones in five minutes), and a permanent ban
  by fail2ban's `web` jail (`fail2ban_web`) with the settings SSH's jail takes;
- no certificate for a client that asks for another name, and no `/metrics`.

Without the gateway, reach it over SSH: `ssh -L 3000:localhost:3000 <host>`, then
http://localhost:3000/.

![Grafana Home](../img/slurm_monitoring_grafana01.png)

![Grafana Select Dashboards](../img/slurm_monitoring_grafana02.png)

![Grafana Dashboards](../img/slurm_monitoring_grafana03.png)

The GPU node dashboard shows GPU power, temperature, utilisation, memory-copy utilisation, memory and
clocks per GPU and in total, beside the node's load, memory (as `free` splits it), disk,
Ethernet, InfiniBand and NVLink traffic and system power. A gap in a line means no data,
never zero.

Metrics are displayed per-node. To view utilization across nodes click the server selection drop-down in the top left and type or select the desired node names.

![Grafana GPU Dashboard](../img/slurm_monitoring_grafana04.png)

![Grafana GPU Node Selection](../img/slurm_monitoring_grafana05.png)

The Slurm scheduler dashboard provides the following information about running jobs and the Slurm job queue:

- Nodes & Node Status
- Slurm Jobs & Job State
- Slurm Agent Queue Size
- Scheduler Threads & Backfill Depth Mean & Cycles

![Grafana Slurm Dashboard](../img/slurm_monitoring_grafana06.png)

The GPU allocation dashboard comes from `roles/slurm_metrics`: a timer on the monitoring host writes
`slurm_gpu_allocated{node,gpu,gpu_type,user,account,partition,qos,job_id}` (1 per GPU a job
holds) and `slurm_gpu_configured{node,gpu_type}`, and `slurm_gpu_nvml_order{node}` (1 where
Slurm's GPU indexes are NVML's, so each names the GPU DCGM measures) every `slurm_metrics_interval` as a node_exporter text file. The
recording rule `host_device:slurm_gpu_allocated:max` keys them like DCGM series, and
`host_device:slurm_gpu_unheld:info` names the GPUs no job holds on nodes in service. The
alert `GpuBusyWithoutJob` fires when one of those stays busy for 15 minutes (a process
outside Slurm, or one a finished job left behind), and `GpuStuck` (critical) when it is
fully busy with almost no memory in use for 10 minutes: a hung GPU, which needs a reset or
a reboot. Busy is `host_device:dcgm_busy_ratio:max`: the graphics engine's active share
from DCGM's profiling, NVML's utilisation only on a GPU without it, since NVML's can stay at
100% after a job ends with no context left. `SlurmGpuMetricsStale` warns when the file
stops updating, which also pauses both alerts.

`slurm_user_teams{user,teams}` is 1 for each person whose account, or one above it, holds a quota of
GPUs (a team, [accounting.md](accounting.md#teams-and-tiers)), with every team of theirs in one
label. The status messages and an alert that is about a person name the team beside them. A
team is the account that holds the quota, not the smaller groups below it.

Whose process holds such a GPU comes from `roles/host_evidence`
(`host_evidence_gpu_process_bytes{device,user,process,owner}`: nvidia-smi's compute processes
whose cgroup is no job's, by Slurm's device): `GpuBusyWithoutJob` names them in its
evidence, the node ends a person's after a minute and `GpuProcessEnded` tells them by DM
(`user_rule`, below), and `GpuProcessOutsideJob` fires for one that still holds a GPU in no
job after 15 minutes; a system account's
(`owner="system"`: a diagnostic, a display server) are no person's. Where GPUs are
used outside jobs (`cluster_end_gpu_processes` off, `host_evidence_gpu_outside_jobs_allowed`)
none of these alerts fires: each person's processes are listed and none is ended, and
`user_device:outside_gpu_util_ratio:max` keeps each GPU a person uses outside Slurm with its
utilisation and type (`host_evidence_gpu_type{device,gpu_type}`: the Type of the node's
gres.conf line whose File names the card's minor), for the usage reports.

Per-job GPU usage comes from the same join: `job_device:dcgm_gpu_util_ratio:max` and
`job_device:dcgm_fb_used_bytes:max` carry each held GPU's utilisation and memory, and
`job_device:dcgm_sm_util_ratio:max` and `job_device:dcgm_power_watts:max` its SM activity
(the share of cycles an SM has work, which utilisation alone does not tell) and board
power, with the job's labels (`job_id`, `user`, `account`, `partition`, `qos`). The dashboard's "by job" panels
show them, with each job's mean and peak over the selected range. They cover jobs that ran
for at least one allocation interval (`slurm_metrics_interval`), for as long as Prometheus keeps data.
Slurm's own accounting (`sacct` gres/gpuutil, gres/gpumem) records them only with
`AutoDetect=nvml` in gres.conf.

`usage gpu JOB` (the `usage` command of `cluster_tools_commands`) prints one job's figures, running or
finished: Slurm's per step where the job has them, else Prometheus' per GPU, each row
naming its source (`--source slurm|prometheus` asks for one, `--json` for scripts). The
two differ in meaning: Slurm keeps each task's high-water mark, Prometheus the mean and
max over the run. Prometheus' rows add SM activity (how much of the GPU the kernels kept
busy: utilisation only says a kernel ran) and board power, which Slurm does not record. A line under each job gives the share of its allocated CPUs it kept
busy (its CPU time over CPUs times elapsed time, as `seff` computes it; Slurm adds a
step's CPU time when the step ends): a GPU job near 100% there while its GPUs idle is
held back by its CPUs. The job is looked up in every cluster the accounting database holds,
so a job from before a rename (kept under the old name) is found too; each report names
its cluster. It reads Prometheus at the site facts' `prometheus_url`, the first host of
the prometheus component, so every host running it must reach that port.

Grafana allows you to view custom time-slices, set the polling duration, and many other dashboard customizations.

For more information on creating custom dashboards and the available GPU metrics provided by Prometheus refer to the [DCGM Exporter README](https://github.com/NVIDIA/dcgm-exporter) or [Grafana home page](https://grafana.com/).

### Grafana's own key

Grafana encrypts the secrets in its database (data sources' passwords, sign-in tokens) with
a key of the site's, `files/monitoring/grafana-secret-key`, which `playbooks/slurm-cluster/site-secrets.yml`
makes like the others: commit it. A site without one is told at each run that Grafana uses
the key every Grafana ships with.

A new or changed key cannot read what the old one encrypted, so the run that brings it
starts those secrets afresh: it copies the database to `grafana_backup_dir`, takes them out,
writes deepops' data sources again and asks each a question. **Everybody signs in once
more.** Dashboards, people and organisations stay.

What somebody typed into Grafana by hand (a data source, a contact point, a plugin's
password) only they can write again. The run names each and stops before it changes
anything. Write the secrets down, then:

```bash
ansible-playbook -l slurm-cluster playbooks/slurm-cluster/grafana.yml -e '{"grafana_secrets_written_down": true}'
```

and type them in again. To put it off, set `grafana_secret_key_file: ""`.

## Prometheus

In order to make ad-hoc queries Prometheus can be used. Visit Prometheus at http://\<slurm-metric ip\>:\<`prometheus_port`\>/query and enter an expression (the field completes metric names). After constructing a query click the Execute button and inspect the results: as text on the Table tab, drawn on the Graph tab.

![Prometheus Query](../img/slurm_monitoring_prometheus01.png)

For more information on constructing Prometheus queries see the official [Prometheus getting started guide](https://prometheus.io/docs/prometheus/latest/querying/basics/).

Data is kept for `prometheus_retention_time` (default `90d`) or until it reaches
`prometheus_retention_size` (default `48GB`, 48 GiB: Prometheus' units are powers of two), whichever comes first. Config and rule changes
are checked with `promtool` before they are written, then applied with a live reload.

Every user can query Prometheus, and the same query engine evaluates the alert rules, so
one person's queries are bounded: `prometheus_query_timeout` (default `1m`),
`prometheus_query_max_concurrency` (`8`) and `prometheus_query_max_samples`
(`25000000`), Prometheus's `--query.*` flags. For the same reason the labels of the
repository's own collectors carry no command line: `tests/metric-labels` lists every
label they emit with what it carries, and fails on a new one until it is listed. The
one path under a home directory is the disk folders `usage storage` shows
(`disk_folder_*`, `disk_cleanup_candidate_*`), listed there as an exception.

Another site's reports may read this Prometheus from outside, its instant queries alone
(a site of several clusters summing a team's GPU-hours here with its own,
`cluster_tools.site_usage`): `prometheus_readers` lists their addresses (an IP or a CIDR),
and the web gateway then serves `/prometheus/api/v1/query` to those addresses with the
bearer token `prometheus_reader_token`, a site secret `playbooks/slurm-cluster/site-secrets.yml`
makes (`files/monitoring/prometheus-reader-token`; copy its value, vaulted, to the
reading site's config). Any other address, method or token is refused, and the token is
kept in a file only root reads (`/etc/nginx/deepops-web-gateway-reader.conf`).

### The QoS of past jobs

The GPU-hours of a window before the exporter labelled a job's QoS get it from Slurm's
accounting. A site that reads this Prometheus from outside has no such accounting and
shows those hours under no QoS (`-`), until they are written into Prometheus once, as
`slurm_job_qos_start_timestamp_seconds{job_id,user,account,qos}` (its value when that run
of the job started), which the reports read after the exporter's own label. On the
Prometheus host, for the days whose series have none (at least three hours ago):

```bash
uv run scripts/slurm/job_qos_history.py --start <YYYY-MM-DD> --end <YYYY-MM-DD> > /var/tmp/qos.om
mkdir -m 777 /var/tmp/qos-blocks
sudo docker run --rm --network none -v /var/tmp/qos-blocks:/out -v /var/tmp/qos.om:/qos.om:ro \
  --entrypoint promtool <the Prometheus image> \
  tsdb create-blocks-from openmetrics --max-block-duration=1d /qos.om /out
sudo cp -a /var/tmp/qos-blocks/. <the volume deepops_prometheus_metrics>/
```

Prometheus takes the blocks up within a few minutes and merges them with those of the
same days, so they cannot be taken out again: read the text before. The days then show
the QoS in every report drawn from then on.

After a monitoring deploy, `scripts/validation/validate_monitoring.py --json` (from a
checkout on any host that reaches Prometheus; read-only) must report `"ok": true`. It
checks that every target is up, that every rule the repository ships is loaded and every
rule group evaluates, that the Watchdog alert reaches Alertmanager, that every metric the
alert rules and dashboards read has samples in the last minutes, that every GPU joins
Slurm's device numbering, and that no staleness alert (below) fires. A rule not loaded,
or a metric missing while its source reports others, is a rollout gap: deploy that
component's playbook to its hosts.
Some metrics may legitimately be absent, and are listed under `absent_ok` instead
(`ABSENT_OK` in the script):

- metrics that only some hardware or kernels have (fans, PSUs, HBM temperature, IRQ pressure)
- collectors left off on purpose
- series that exist only while in use
- results that appear only after the first run

### Prometheus, Alertmanager and Grafana on Rocky Linux

They run the same pinned containers as on Ubuntu. What differs is the host's:

- **No EPEL.** The containers' units make their named volumes themselves at the first
  start, so nothing needs the Docker SDK for Python, which Rocky Linux builds only in
  EPEL. Alertmanager listens on 127.0.0.1 only, where Prometheus reaches it (one of several, a
  cluster, on every address, over TLS).
- **SELinux stays enforcing.** Docker's own SELinux support (`selinux-enabled` in
  `daemon.json`) is off, as Docker leaves it and `roles/docker` keeps it: the containers
  run unconfined (`spc_t`) and use `/etc/prometheus`, `/etc/grafana`, `/var/lib/grafana`
  and Prometheus's volume as on Ubuntu. Nothing is relabelled. With `selinux-enabled`
  turned on they would run confined and could not use those directories.
- **firewalld filters their ports.** Docker adds no firewall rule for a host-network
  container, and firewalld's default zone lets none of these ports in. Open each to the
  cluster's own networks alone, with firewalld's predefined services for them
  (`prometheus`, 9090/tcp, for the users' tools and `validate_monitoring.py` on other
  hosts; `grafana`, 3000/tcp, where people reach Grafana on its port rather than through
  the web gateway):

  ```bash
  sudo firewall-cmd --permanent --zone=public \
    --add-rich-rule='rule family="ipv4" source address="<cluster-network>/<prefix>" service name="prometheus" accept'
  sudo firewall-cmd --reload
  ```

  Prometheus's scrapes are its own outgoing connections; the exporters' hosts open
  theirs ([node-exporter on Rocky Linux](#node-exporter-on-rocky-linux)).

## Alertmanager

Prometheus evaluates the alert rules in `roles/prometheus/files/rules/`, a file for each area:
targets (a host is down only when none of its exporters answer; one silent exporter is
an exporter alert), host (disk, inodes, memory, clock, failed or unresponsive systemd,
ECC, RAID, NIC errors), GPU (XID, missing GPUs, row remapping, temperature, PCIe replays),
power (PSU, BMC sensors, and chassis intrusion as a warning, since it is a latched event cleared in the BMC), Slurm, the monitoring stack itself and one for each component with
alerts of its own; the [alert reference](alerts.md) lists them all. Add site rules with
`prometheus_extra_rule_files`. Check rule state at http://\<slurm-metric ip\>:9090/alerts.
The alert-rules test files in `tests/monitoring/` (one per evaluation interval) unit-test the rules with `promtool test rules`.

Each program that writes textfile metrics is watched for two things: that its file is there,
and that it is still written. An alert reading a file that is not there says nothing, and
node_exporter serves the last file of a program that stopped for ever. A program has a
`...NeverReported` alert (its systemd unit is on the host, its metrics are not) and one on the
age of its last success, or a line in the table of
`roles/prometheus/files/rules/textfiles.yml`, which `HostTextfileNeverReported` and
`HostTextfileStale` read for every program without alerts of its own. The backups count from
when each destination and the restore test were first configured, a time `slurm-backup` and
`ldap-backup` keep. A role that gains a textfile fails
`tests/monitoring/test_textfile_producers.py` until it is watched one of these ways, or is
named there with why nothing must keep writing it.

### What an alert says

A person who does not know DeepOps understands an alert at a glance: what is wrong and
where, since when, how bad it is, what to do, in that order. Each part has one job:

| Annotation | Says | Written |
|---|---|---|
| `title` | what is wrong, in a few plain words with no host and no figure: the title of a message of several alerts and the alert's line in the pinned list | by hand |
| `summary` | what is wrong and where, one sentence with no full stop: the title of a message of one alert | by hand |
| `description` | how bad: what it means for people, with no command | by hand |
| `action` | what to do, first step first; the only part that names programs, settings and commands ("on the host" is the host the summary names) | by hand |
| `evidence` | the facts of that moment: who, what, how much, since when | by `scripts/deepops/alert_evidence.py`, from the `# evidence:` line above it |
| `dashboard` | the Grafana page that shows the alert's subject, a path under Grafana's root with its variables from the alert's labels | by the same script: the dashboard of the alert's rule file, or the one a `# dashboard:` line names |

The evidence is read from Prometheus when the notice is sent (a query in the annotation's
template), so one message is enough to see the state: the largest users of a full disk,
the job holding a GPU with an XID, a stopped collector's unit state and the host's uptime,
each host's version where they differ. It states facts only and never guesses a cause;
where a query finds nothing it says `no data`, and where the absence is the fact it says so
(`no job`). A time is written as every message writes one, in the host's time zone
(`locale_timezone`, which Prometheus' container shares).

A message in Slack (`roles/alertmanager/files/slack.tmpl`):

```text
Critical: The last Slurm backup from ctl to /backup failed
Since 2026-12-26 22:10 (Dashboard)
Effect: The accounting database and the controller's state have no fresh copy there.
Now: Last run: 12m ago. Last success: 1d 2h ago. Services: slurm-backup@backup.service failed.
To do: Read why with `journalctl -u slurm-backup@backup` on ctl, fix it, then run ...
About this alert
Alertmanager: SlurmBackupFailed
```

The state is a word with its mark: Critical (a red circle), Warning (orange), Notice (blue,
severity info) or Resolved (a check mark). Of several alerts the title says what they share
and how many ("Host down (3)"), and the text names each. The alert's own name, by which it is
silenced and found in the rules, is in the footer.

An alert states its evidence as calls of shared fragments, and the script writes the
annotation under that line (`scripts/check.sh` refuses a stale or hand-written one):

```yaml
        annotations:
          title: "Disk almost full"
          summary: "{{ $labels.mountpoint }} on {{ $labels.host }} is over 90% full"
          description: "Once it is full, everything that writes to it fails."
          action: "Ask the largest users to clean up."
          # evidence: fact('Free: {value:percent}');
          #   disk_users()
          evidence: "..."   # written by scripts/deepops/alert_evidence.py
```

`fact(text)` is a sentence of the alert's own labels and value; `rows(lead, query, row,
by=...)` lists a query's results (`%q` in the query takes the alert's labels named in
`by`); the rest (`stale`, `never`, `units`, `booted`, `disk_users`, `gpu_holder`,
`node_jobs`, `raid_drives`, ...) are those two with one query each, so the same fact reads
the same in every alert. A value takes a format: `{value:bytes}`, `percent`, `duration`,
`time`, `si`, `count`, `.1f`, `yes` (1 is yes, 0 no), `sensor`. A new alert needs a `# evidence:` line or a reason in the
script's `EXEMPT` (`tests/monitoring/test_alert_evidence.py`); every query is checked as
PromQL, and the rule cases in `tests/monitoring/` hold what each renders with and without
data. What Prometheus does not hold (a log line) is not in the evidence: the action
names the command that shows it. The facts no exporter gives are read on each host
every minute by `roles/host_evidence` (`playbooks/slurm-cluster/host-evidence.yml`, on
with the monitoring): the processes on a GPU in no Slurm job
(`host_evidence_gpu_process_bytes{device,user,process,owner}`), the memory each person's
logins and jobs hold without the page cache
(`host_evidence_user_memory_bytes{user,source}`, for `HostMemoryExhausted`), what a
Slurm node holds outside its jobs, read with its jobs' cgroups at one moment
(`host_evidence_memory_outside_jobs_bytes`, for `HostMemoryOutsideJobsHigh`), each
failed unit's result and exit status (`host_evidence_unit_failed_info{name,result,detail}`,
for `HostSystemdUnitFailed`), each unit the host starts at boot that ran and was
stopped (`host_evidence_unit_stopped_info{name}`, for `HostServiceStopped`: a stopped
unit is inactive, not failed, and no exporter says it was meant to run), each nftables
table deepops loaded that the kernel no longer holds
(`host_evidence_nft_table_missing_info{family,table}`, for `HostFirewallTableMissing`),
whether each name server of `/etc/resolv.conf` answers
(`host_evidence_dns_server_up{server}`, for `HostDnsServerSilent`: the next one answers
in its place five seconds later, so nothing fails),
each unit that
ended by itself and was started again by systemd
(`host_evidence_unit_restarted_timestamp_seconds{name}`, for `HostServiceRestarted`),
and what each ext4 journal thread and the NFS server
threads waited on, by their kernel stacks
(`host_evidence_journal_wait_ratio{device,mountpoint,waits_on}`,
`host_evidence_nfsd_blocked{waits_on}`, and who held the journal open,
`host_evidence_journal_holder_ratio{user,process}`, for `NfsClientStalled` and `NfsClientSlow`;
a waiting journal's stack and its holders' also go to the unit's journal, `journalctl -u host-evidence`).
`HostEvidenceStale` and `HostEvidenceNeverReported` warn when it stops.

Slurm's accounting has alerts of its own (`rules/slurm.yml`, group `slurm-accounting`): `SlurmAccountingQueued`
when slurmctld's queue to slurmdbd (`slurm_slurmdbd_queue_size`, on slurmctld's metrics
endpoint) stays above zero for ten minutes, whatever the cause,
`SlurmAccountingDatabaseDown` when the database's unit beside a running slurmdbd is not
active, and `SlurmAccountingUndeclared` when the accounting has a QoS or an account the
site's configuration does not. A removed package's purge once stopped that database for three hours unseen
(`roles/host_baseline` now holds every removal and purge to the units the host keeps
up, `library/unit_guard`, and purges a removed package only where its postrm is proven to
stay within its own, `library/purge_plan`: others stay removed but not purged, reported).

A notice also links where to look and what to do, with the site's addresses (set in the
config, never in the rules): each alert's dashboard under `alertmanager_dashboard_url`
(Grafana's address), over the hour before the alert began until now (until it ended, once
resolved), and the alert's entry in the [alert reference](alerts.md) under
`alertmanager_runbook_url` (where the site reads that page, for example the page of the
deploy's repository on its git host). The reference is generated from the rule files
(`scripts/deepops/alert_reference.py`: each alert's title, summary, description, action, what its
evidence lists and the comment above the rule), so it cannot fall behind them. Either
link is left out while its address is empty.

The `Watchdog` alert proves the whole path works. Point
`alertmanager_heartbeat_url` at an external check (for example a healthchecks.io ping
URL with a 2 minute period and 5 minutes of grace): Alertmanager pings it about every minute,
and the external service alerts when the pings stop, which covers a dead monitoring host.
Or give `alertmanager_heartbeat_api_key`, a Healthchecks project's read-write API key
(Project Settings, API Access), and the deploy makes that check itself, one for a
lone Alertmanager (slug `<cluster name>-<host>`) and one for all of a cluster of them
(`<cluster name>-alertmanager`; the hosts' own checks from before are removed), with that period and grace
(`alertmanager_heartbeat_period`, `alertmanager_heartbeat_grace`); a later deploy sets it
again only where it differs. One key can serve every cluster: the check tells the one
integration of the project named `alertmanager_heartbeat_integration` (the cluster's name
unless set), so add a Slack integration for each cluster's alert channel under that name
(the API makes none; a deploy warns while it is missing, and a new check then tells every
integration, the other clusters' channels too).
Watchdog also stops for 15 minutes after Slack refused a notice (an expired token or
webhook, the bot taken out of the channel; Alertmanager's
`alertmanager_notifications_failed_total{integration="slack"}`): Slack cannot carry the
news of its own failure, as `AlertmanagerNotificationsFailing` goes through the receiver
that fails, so the external check says it. `validate_monitoring.py` names the reasons
Alertmanager counted (`slack_refused`). Without the URL Watchdog still fires but its
receiver sends nothing, and a deploy warns of it, as it does when neither
`alertmanager_slack_api_url` nor `alertmanager_slack_bot` is set (every alert then goes
nowhere).

Alertmanager groups alerts by `alertname` (one message per kind of alert, naming the
hosts it fires on; a firing message lists only what still fires), says any change of a group at once
(a host added or recovered, all resolved), never says again what only still fires
(`alertmanager_repeat_hours`, 60 days, as Alertmanager has no "never"; what is open is
the channel's pinned list, below), and
suppresses every other alert on a host while `HostDown` fires for it (and a symptom
while its cause fires: `NfsClientSlow` and `NfsServerSlow` under `NfsClientStalled`, a filling disk under
`HostDiskFull`, a filling shared filesystem under `SharedFilesystemFull`).

An alert reaches only whoever can act on it, by its `class` label:

| Class | Example | Where it goes |
|---|---|---|
| (none): a fault | `HostDown`, `RaidCacheUnprotected` | Slack, once until it resolves; meanwhile on the pinned list (a known fault awaiting a part: acknowledge it with an expiry, below, which takes it off) |
| `backlog`: work waiting for a run | `ComponentNotDeployed`, `ComponentNeverDeployed`, `ComponentVersionNotPinned`, `HostHandChanges` | Slack when it begins, then at most twice a day with whatever joined or left since (its route's `group_interval`): its members change as commits land and playbooks run, and each change said at once was a notice a commit. One alert a playbook (a component, a kind of hand change), the hosts in its command or its evidence |
| `user`: a person's own state | `DiskQuotaOverWarnLevel`, `SshLoginRefused`, and `DiskQuotaProjectOverWarnLevel` with an owner | nowhere where people are told: the person sees it on the status cards and in `usage`, and gets a DM at a refusal or an enforced hard limit (`cluster_tools.notices`); dashboards keep the alert. Where nobody is told, the same notice is in the administrators' daily record (`slack_dm_log_channel`, below); with neither (`cluster_notices_made` false) the alert takes the administrators' routes |
| `deadline`: a date coming | `TlsCertificateExpiring`, `PeopleFilesDueSoon` | once per stage, 30d info, 14d warning, 7d and 1d critical (`rules/deadlines.yml`, the one place the stages are set); past it, an outage. A deadline that is a task, not an outage (a leaver's files), is one notice a week ahead at its alert's own severity |

An alert about what one person runs carries `user_rule`, the rule of
`cluster_tools.rules` it enforces, beside its `user` label: that person is told by DM
once of what was done (`slurm-usage-report --alerts`, every 5 minutes; one DM per person
per run, under each rule's title; a refusal that lasts, when it starts and again only
after it cleared: `cluster_tools.notices`), and sees it in `usage`. The DM and the alert are
one judgement: the expression and its `for` are written once, in the rule file
(`cluster_tools.person_alerts` reads the firing `ALERTS`). The class still says whether
the administrators see it:

| Alert | `user_rule` | The rule | The person | The administrators |
|---|---|---|---|---|
| `ContainerRemoved` (computing nodes) | `container-outside-slurm` | forbidden: stopped and removed after a minute (`cluster_remove_containers`) | DM, once | the notices' record (class user) |
| `ContainerOutsideSlurm` (computing nodes) | `container-outside-slurm` | forbidden, not removed (report, or the removal failed) | `usage` only | Slack, and the notices' record |
| `EgressTunnelEnded` | `tunnel` | forbidden: ended within the minute (`cluster_end_tunnels`) | DM, once | the notices' record (class user) |
| `EgressTunnelRunning` | `tunnel` | forbidden, not ended (report, or the end failed) | `usage` only | Slack, and the notices' record |
| `EgressTunnelTried` | `tunnel` | forbidden | DM, once | Slack, at the same time |
| `GpuProcessEnded` | `gpu-outside-job` | forbidden: ended after a minute (`cluster_end_gpu_processes`) | DM, once | the notices' record (class user) |
| `GpuProcessOutsideJob` | `gpu-outside-job` | forbidden, not ended (report, or the end failed) | `usage` only | the notices' record; `GpuBusyWithoutJob`, once the card is busy with no job holding it |
| `ProcessOutsideJobEnded` (jobs-only nodes) | `process-outside-job` | forbidden: ended after a minute (`cluster_end_processes_outside_jobs`) | DM, once | the notices' record (class user) |
| `ProcessOutsideJob` (jobs-only nodes) | `process-outside-job` | forbidden, not ended (report, or the end failed) | `usage` only | the notices' record |
| `LoginLeftoverEnded` (login nodes) | `login-leftovers` | forbidden: ended past its kind's time (`login_leftovers_<kind>_mode`, [login leftovers](login-leftovers.md)) | DM, once | the notices' record (class user) |
| `LoginLeftoverProcess` (login nodes) | `login-leftovers` | forbidden, not ended (report, or the end failed) | `usage` only | the notices' record |
| `LoginLoadEnded` (login nodes) | `login-load` | forbidden: ended past its kind's time (`login_load_<kind>_mode`, [login load](login-load.md)) | DM, once | the notices' record (class user) |
| `LoginLoadProcess` (login nodes) | `login-load` | forbidden, not ended (report, or the end failed) | `usage` only | the notices' record |
| `EgressConnectionsUserRejected` | `outbound-connections` | a limit | DM, when it starts and again after it cleared | `EgressConnectionsRejected` |
| `LoginProcessKilled` (login nodes, standalone servers) | `login-limits` | a limit: the kernel killed a login process at the person's memory limit (`cluster_tools_user_slice_limits`) or everyone's together (`cluster_tools_system_reserve`; its slice's `memory.events` `oom_kill`) | DM, once | the notices' record (class user) |
| `GpuJobPerNodeCount` | `gpu-per-node` | a limit: the job is cancelled (`cluster_cancel_gpu_per_node`) | DM, once per job cancelled; `usage` only on report | the notices' record (class user) |
| `JobUnrunnable` | `unrunnable-job` | Slurm's judgement: a job no node can ever run (BadConstraints at priority 0), or one that asks for more CPUs than its partitions let a job without GPUs have (`slurm.over_cpu_limit`), for an hour, and again once asked to judge it anew, is cancelled (`cluster_cancel_unrunnable_jobs`) | `usage` only (`person_alerts.QUIET`); a DM of the cancel where a change of the cluster left the job behind (`person_alerts.LEFT`) | the notices' record (class user) |

A rule forbids a thing or limits an amount; none only tells. What a
forbidden rule names is ended as it is found (`cluster_tools.forbidden`:
the process the rule judged and no other, its start time checked again before each
signal, SIGTERM then SIGKILL; a container is stopped and removed, its volumes kept), and its DM says
what was done; no person is exempt, but the jobs-only rule's own
list (`node_user_policy_jobs_only_users`). Each rule's
setting (`cluster_end_tunnels`, `cluster_end_gpu_processes`,
`cluster_end_processes_outside_jobs`, `cluster_remove_containers`,
`cluster_cancel_gpu_per_node`, `cluster_cancel_unrunnable_jobs`) is `enforce` or `report`; on report, or where an end
failed, the alert of the running thing fires, the notices' record has it once, and the
person gets no DM (a DM only of what was done; `cluster_tools.person_alerts`
`told`) and sees it in `usage`. A limit has a level of its own there (`cluster_tools.person_alerts`, `TEXTS`).

The two rules that cancel a job for its alert (GPUs per node, a job that never runs) hold
back while a reservation of every node, or a `MAINT` one over more than one, is on, and for
an hour after slurmctld started (`usage_report.held_back`); the first run that finds one on
enforce says in the unit's journal what it would cancel and the next one cancels. Slurm
looks at a job it judged never to run no more (priority 0), so a good job judged under a
`slurm.conf` wrong for a moment would wait for good: it is asked to judge the job anew
(`slurm.judge_again`, an update of the job that changes nothing), and the run ten minutes
or more later cancels only what it judged so again. A job submitted before `slurm.conf` or
the submit policy last changed (or requeued since) is one a change left behind: before a
cancel it is offered, ten minutes each, to the partitions the policy sends such a job to and
that take its QoS, a CPU job last to a GPU partition itself where its `.cpu` has too few
(`slurm.elsewhere`), and its person gets a DM of the cancel. A job back in the queue is told nobody
and counted (`slurm_usage_report_jobs_rejudged_total`): more than five within an hour mean a
`slurm.conf` that was wrong for a while, and warn the administrators (`SlurmJobsRejudgedMany`).

Containers on a login node are allowed, and a port a person opens is closed from outside
by the ingress policy: neither is a rule.

What the administrators hear is in the rule files too, and the docs' data read it from there.
Their alert of the same matter names the person's in its `person_alert` annotation, the
one place the two are paired. One that reads the person's alert firing
(`ALERTS{alertname="..."}`) passes that alert on: `rules[].admins_after_seconds` is its
`for`, 0 where the person's alert is not `class: user` (the administrators get it with
the person), and none where nothing passes it on. One with a condition of its own
(`GpuBusyWithoutJob`: a card in use, so a process that only holds memory reaches the
person alone; `EgressConnectionsRejected`: by host, at once) is listed in
`rules[].admins_alerts` with its `for` and its words (`cluster_tools.person_alerts`,
`ADMINS`): what it is about, and what reaches the person alone. Containers outside
jobs are forbidden on a node people reach only through jobs, which its host evidence says
(`host_evidence_jobs_only`). A container's DM states how
many run, as each host counts them (`host_evidence_docker_unmanaged_stale`).

A project past its warn level (`DiskQuotaProjectOverWarnLevel`) is its owners' to act
on: `owners` in `disk_quota_projects` (active people of the roster; a deploy refuses
anyone else), and for the shared data's budget the requesters who hold the larger half
of it, by its ledger (shared-space.md: nobody is written down). The daily disk card
names it; they see the project in `usage storage` and get the disk DM, with their own
entries listed, once it reaches its limit; without owners the alert is the
administrators'. One person's failed `user@UID.service` is their own and alerts no one;
`prometheus_user_managers_failed` (3) people's on one host is the host's
(`HostUserManagersFailed`).

To send alerts to
Slack, create an incoming webhook and set (vaulted) in `config/`:

```yaml
alertmanager_slack_api_url: "https://hooks.slack.com/services/..."
```

An app's incoming webhook posts to the channel chosen when it was created, whatever
channel Alertmanager names: create it on `slack_alert_channel`, the channel the cluster
bot's tidy and the docs take for the alerts.

A known long issue (a node waiting for a part, a fix waiting for a maintenance window)
is acknowledged in the config, not with a silence made by hand nor a longer interval:

```yaml
alertmanager_acknowledged:
  - {alert: HostDown, matchers: {host: <host>}, until: <YYYY-MM-DD>, reason: "<why>"}
```

`playbooks/slurm-cluster/alertmanager.yml` makes each a silence deepops owns
(`cluster_tools.alert_acknowledged`, created by `deepops`, the reason in its comment),
ending at the end of `until` (local time; at most `alertmanager_acknowledged_max_days`
ahead): the alert stops repeating, and comes back on that day if it still fires. A rerun
changes nothing; an entry changed is made again, one taken out expires. What is
acknowledged is listed as `deepops_alert_acknowledged_info` (alert, labels, day, reason);
an entry whose day is over is counted (`AlertAcknowledgementPast`, to take it out). A
silence made by hand (amtool, the web page) is never touched, but counted
(`deepops_alert_silences_by_hand`) and alerted on (`AlertSilencedByHand`): nobody else
sees it or why, and it outlives its reason, so it belongs in `alertmanager_acknowledged`.

Alerts go to the administrators' channel, `slack_channels.admin`, and critical ones
mention the administrators' user group, as every notice they must act on does: set its
ID in `slack_admin_group_id` (`roles/slack_defaults`; the `S...` ID, which the web
client shows, not the `@handle`, which is `slack_admin_group`). Without it they
mention no one.

Every notice's title opens with the cluster's system ID in brackets (`[<cluster>]`), so
the notices of several clusters in one workspace read apart
([multi-cluster.md](../deepops/multi-cluster.md#slack-from-several-clusters)).
Prometheus puts it on every alert it sends as the `cluster` label (`external_labels`,
from `cluster_info.name`, `roles/cluster_info_defaults`); with no name set there is no
label and the title has no prefix. An external label is added only to what leaves
Prometheus (alerts, federation, remote write): queries, recording rules and the
dashboards never see it, so none of them changes.

With `alertmanager_slack_bot: true` alerts go through the cluster's Slack bot
(`slack_bot_token`, invited to the channel) instead of the webhook:
a group's one message is edited as it changes, so a resolved alert turns it green
instead of posting a second message, and every later notice goes into its thread as sent.
The first notice, which the edit replaces and Alertmanager posts nowhere else, is copied
into the thread before Alertmanager's first edit by `alert-notices.service`, which the
role runs beside Alertmanager while `alertmanager_slack_bot` is on
(`cluster_tools.alert_notices`, every minute, well within `group_interval`; the bot
token in a file only root reads), so the thread holds every notice. It needs nothing of
the cluster bot: a cluster whose Slack app only posts alerts keeps every first notice
too. One edited before the service reached it (the service down meanwhile) is said in
its journal (`journalctl -u alert-notices`).

The same service keeps one pinned message in the channel, "Open alerts": every alert that
fires now, the critical first, with its hosts and since when, none acknowledged or
suppressed by another. It is edited in place as alerts come and go, which notifies no one,
so an alert is said once and still found until it is fixed. Where several hosts each run
an Alertmanager, one of them at a time runs the service, as one of the cluster's one-host
services (`roles/failover_lease`), and the next takes the message over.

The token needs `chat:write` (Alertmanager posts and edits; the service keeps the first
notice), `channels:history` and `groups:history` (the channel's notices and threads, public
or private), `users:read` (`bots.info`: which notices are the token's own) and, for a
channel given by `#name`, `channels:read` and `groups:read`; the status reports add
`pins:write`, for the newest of each report (the shape `posts` of `cluster_bot.commands`). The
cluster bot's manifest holds them all, whether or not the bot serves people
([cluster-bot.md](cluster-bot.md#turning-it-on)). For a cluster that runs no cluster bot, the
manifest of exactly those, with no slash command, events or Socket
Mode (nothing listens, so no app-level token):

```bash
cd roles/cluster_bot/files
PYTHONPATH=../../cluster_tools_lib/files python3 -m cluster_bot.commands manifest posts <cluster>-bot
```

Create the app from it (or import it into the existing one), install it, set its bot
token as `slack_bot_token` (vaulted) and invite it to each channel. Use one Slack app per
cluster ([multi-cluster.md](../deepops/multi-cluster.md#slack-from-several-clusters)). A group that
fires again after it resolved starts a new message, so an alert must not resolve on a
missed scrape: every alert but `Watchdog` has `keep_firing_for`, `15m` but where said
below (Prometheus keeps it firing that long after its condition last held;
`tests/monitoring/test_alert_rules.py` fails an alert without it, the value written once
there). On 2026-12-02 an NFS stall
made the node exporters' scrapes time out on every host for a few minutes, and the alerts
on their series resolved and fired again, a new message each. The resolved notice of a
real end comes that much later. An alert whose episodes come hours apart from one lasting
cause holds longer, each named with its hold and why in the same test
(`KEEP_FIRING_EPISODE`): `GpuSlowdown`, `HostMemoryOutsideJobsHigh` and `NfsClientStalled` for `6h`, so a run of episodes is one message
and not a notice at each, and its resolved notice comes six hours
after the last; `NfsClientSlow`, which `NfsClientStalled` suppresses, is quiet that long too. The
node exporters' filesystem collector also leaves the served filesystems out (NFS, SMB, FUSE:
`node_exporter_fs_types_exclude`): statfs on an NFS mount blocks while its server stalls,
which is what timed the scrapes out. It keeps the parallel ones (GPFS, Lustre, BeeGFS,
CephFS), which no server of the cluster's reports. The kinds are one list,
`plugins/module_utils/fstypes.py`, which the exporter's exclusion, the alert rules' fstype
matchers and the GPU node dashboard all read: the host disk alerts (`HostDisk*`,
`HostInodesAlmostExhausted`) judge a host's own disks only, and a shared filesystem fires
once however many hosts mount it (`SharedFilesystem*`, by its type, device and mount
point, from its clients' least free). Each notice lists every alert it
carries, firing ones with when they started and resolved ones with when they fired and
ended (Slack date tokens, in each reader's time zone). The channel is
`slack_alert_channel` (`roles/slack_defaults`), read by all of them: the administrators'
channel by its ID (`slack_channel_ids.admin`: `C...`, in its details in Slack), which a
rename never breaks; a `#name` is looked up by name, and `config_lint.py` and a deploy
warn of one.

The config is checked with `amtool` before it is written. The API answers on the monitoring
host alone (`alertmanager_listen_address`), with the password of
`alertmanager_web_password_file`. Where every host runs its own monitoring
(`monitoring_scope: host`) the Alertmanagers are one cluster: see
[Multiple clusters](../deepops/multi-cluster.md#kinds-of-clusters).

## GPU diagnostics

`roles/gpu_diag_idle` (on with `slurm_enable_gpu_diag_idle` wherever DCGM is) runs NVIDIA's
DCGM diagnostics on every GPU node, from the first controller. Only a node without a job is
diagnosed, and no job is ever stopped or cut short for it. Every five minutes
(`gpu_diag_idle_interval`) it looks at the GPU nodes and diagnoses at most one:

- A node is due `gpu_diag_idle_period_days` (7) after its last diagnosis. An idle one is
  taken as it is.
- A cluster kept busy has no idle node for months. A node that jobs keep busy is therefore
  reserved from the moment the last of its jobs ends by its time limit. Jobs that end before then still start
  on it; longer ones go to other nodes or wait. As jobs end early the reservation is moved
  up, and the node is diagnosed at the first look that finds it empty.
- At most `gpu_diag_idle_reserved_nodes` (1; 0 for none) are reserved at once: first the one
  whose jobs end soonest, each day it has gone without a diagnosis counting as a day
  sooner, so that a node with long jobs gets its turn too.
- A node that has booted since its last diagnosis (an image's first boot, a power cycle), or
  is back after a failed one, is due at once. It is not kept from jobs until then.

A node that is drained, down, rebooting or in another reservation is left alone, and one
already reserved that becomes so is freed. A job without a time limit has no end to reserve
from: its node is never reserved, and `GpuDiagOverdue` names it.

A node is diagnosed so:

1. A MAINT reservation holds it. Slurm refuses to make it, or to move it up, over a job
   that may still run, so a job that has landed in the meantime keeps its node.
2. `dcgm-diag -r 2 -j` runs as a Slurm job holding all of the node's GPUs (sq and
   accounting show them used; root's jobs may take any count, a node with 7 GPUs too).
   It runs `dcgmi diag` once per GPU model, as DCGM runs on GPUs of one model only.
3. A failed test is rerun once in the same reservation. Failed twice, the node is drained
   with the reason `gpu-diag: <tests>`, which neither NHC nor the maintenance resume lifts
   (`gpu_diag_idle_drain_on_failure`); failed then passed, it stays in service as flaky.
   A problem of the tool (the host engine, a timeout, output it cannot read) never drains,
   and the node is tried again after a day.
4. The reservation is deleted.

The reservation lives in Slurm, so a restart of the controller loses nothing: the next look
finds it. If the looks stop, Slurm ends it 15 minutes after it begins (`PURGE_COMP`).

### What it costs

- The diagnosis: NVIDIA gives level 2 under 2.5 minutes for 4 GPUs and under 10.5 for 8, at
  most 1.4 GPU hours a node each time. A diagnosis that hangs is ended at 20 minutes
  (`dcgm_diag_timeout`), 2.7 GPU hours, and a failure's rerun can double either.
- The wait: up to five minutes between a node emptying and the next look (0.7 GPU hours with
  8 GPUs), and, on a node several jobs share, the GPUs whose jobs ended first while no
  waiting job is short enough to fit before the last one ends. At worst that is the longest
  time limit on nearly all of the node's GPUs; short jobs in the queue bring it near nothing.
- Jobs that wait: a job longer than what is left before the reservation cannot start on that
  one node. A job that needs that very node, or every node of its partition, waits for the
  reservation's end. A job of a preempting QoS cannot take that node either when its time
  limit runs into the reservation.

How long a node goes without a diagnosis depends on the number of GPU nodes, the longest time
limit and `gpu_diag_idle_reserved_nodes`: at the very worst the longest limit once for every
node in the line and once more, divided by the nodes reserved at once. A simulation with the
program itself (16 nodes of 8 GPUs that are never idle, jobs that end after 10 to 100 % of a
time limit of one hour to the longest, 11 weeks) gives what to expect:

| Jobs | Longest limit | Reserved at once | Longest time without a diagnosis | GPU hours idle per diagnosis | Of all GPU hours |
|---|---|---|---|---|---|
| whole nodes | 3 days | 1 | 14 days | 2 | 0.1 % |
| whole nodes | 7 days | 1 | 28 days | 2 | 0.1 % |
| 1 to 8 GPUs | 3 days | 1 | 30 days | 14 | 0.3 % |
| 1 to 8 GPUs | 3 days | 2 | 16 days | 12 | 0.6 % |
| 1 to 8 GPUs | 7 days | 1 | 57 days | 24 | 0.3 % |
| 1 to 8 GPUs | 7 days | 4 | 21 days | 16 | 0.7 % |
| 1 to 8 GPUs, all asking for the longest limit | 3 days | 1 | 31 days | 127 | 2.6 % |
| 1 to 8 GPUs, all asking for the longest limit | 7 days | 1 | 64 days | 219 | 2.2 % |

Where `GpuDiagOverdue` names nodes that are only waiting their turn, raise
`gpu_diag_idle_reserved_nodes`; time limits close to what jobs need shorten the line and cost
nothing.

### The monthly update

The nodes' monthly update ([rolling updates](../deepops/update-deepops.md)) empties each node
anyway and diagnoses it too, by steps 2 to 4: a reservation holds the node from before its
reboot, so no job lands on it until its diagnosis is done. A node that fails there is
drained and stops the round, since what the update installed may be the cause
(`rolling_updates_gpu_diagnosis: false` turns it off). Nodes that boot an image
([Warewulf](warewulf.md)) have no such update: the looks alone reach them.

### Using it

```bash
# what the next look would do; changes nothing
sudo gpu-diag-idle run /etc/gpu-diag-idle.json --dry-run
# one node, whenever it was last diagnosed: now if it is idle, else reserved for when its jobs end
sudo gpu-diag-idle run /etc/gpu-diag-idle.json --node gpu01
# the reservation waiting for a node's jobs, and to give it up (with the setting at 0, for good)
scontrol show reservation gpu-diag-gpu01
sudo scontrol delete ReservationName=gpu-diag-gpu01
journalctl -u gpu-diag-idle
```

The results are `gpu_diag_idle_*` textfile metrics, alerted as `GpuDiagFailed` (critical, says
whether the node was drained and how to resume it), `GpuDiagFlaky`, `GpuDiagError`,
`GpuDiagOverdue` (a node not diagnosed for `gpu_diag_idle_overdue_days`, 28) and
`GpuDiagNotRunning`. Each node's last raw output is kept in `/var/lib/gpu-diag-idle/raw/`.

## Node recovery

`roles/node_recovery` (on with `slurm_enable_node_recovery`, off by default;
`node_recovery_mode`: enforce, report or off)
power-cycles a node whose operating system is gone, through its BMC, from the first
controller, every minute. A node is cycled only when every check holds, the cheaper first
(`cluster_tools.node_recovery`):

1. Slurm has had it `NOT_RESPONDING` (sinfo's `*`) for `node_recovery_after_minutes` (as long
   as a boot may take, `os_updates_reboot_boot_seconds`), counted anew from the last
   registration of its slurmd.
2. No plan or person holds it: no maintenance reservation, no reboot Slurm issued or was
   asked for, no power saving state, and no reason but Slurm's own (set by SlurmUser) or
   the tool's. A node a person or a health check drained or downed is never touched.
3. Its last cycle was `node_recovery_cooldown_minutes` (30, or longer where a boot is) ago
   or more.
4. It is silent on every way it is asked: a ping, and a TCP connection to its SSH port,
   slurmd's and node_exporter's. Whatever the node itself sends back is a sign of life, a
   refused or reset connection too, and such a node is never cycled (slurmd down there is a
   person's, `SlurmNodeOutOfService`). Nor is one that could not be asked on some way (no
   route, a name nobody knows, a network that filters).
5. Its BMC says the chassis power is on (`ipmitool chassis power status`). That says
   nothing of the operating system, so every run for five minutes must have found the node
   silent and its power on.
6. It was cycled fewer than `node_recovery_max_cycles` (3) times within
   `node_recovery_window_hours` (24); else it is left DOWN with the reason
   `node-recovery: left for a person: ...` until a person resumes it.
7. No more than `node_recovery_max_nodes` (3) nodes are due at once: more is a switch, a
   power feed or the controller's own network, and none is cycled.

On enforce the node is set DOWN with the reason `node-recovery: power cycle: ...`, then
cycled (`ipmitool -E chassis power cycle`, the password in the environment). Slurm takes it
back when slurmd registers where `slurm_return_to_service` is 2 (deepops' default); with 1
it stays DOWN for a person. The BMCs are each node's `bmc_ipaddr`, `bmc_user_name` and
`bmc_password` (docs/deepops/bmc.md), the same as `playbooks/utilities/power.yml` uses.

The alerts (`rules/node-recovery.yml`): `NodePowerCycled` (each cycle, for an hour),
`NodeRecoveryCapped` and `NodeRecoveryHeld` (critical: a person must look),
`NodeRecoveryWouldCycle` (report's), `NodeRecoveryUnasked`, `NodeRecoveryBmcFailed` and
`NodeRecoveryStale`.
Preview a run with
`sudo node-recovery run /etc/cluster-tools/node-recovery.json --dry-run`; the journal
(`journalctl -u node-recovery`) says each action and why.

## The order of every list

`sq`, `qos`, `usage`, the messages, the alerts' texts, the status mail, the bills, the
dashboards, the generated docs and what a deploy says have each kind of thing in one order,
everything ascending. `cluster_tools.order` holds the one key of each kind:

| Kind | Order |
|---|---|
| Hosts | the site's own list of them (`slurm_hosts_shown`): their numbers; servers that are each a Slurm cluster of their own, as pools |
| Partitions | those without GPUs or whose jobs get none (`cpu_partitions`), then by the GPUs' generation, the oldest first (`slurm_pool_order: gpus`), or by their first node (`nodes`); one that holds another's nodes and more is last; `slurm.conf` lists them so too |
| GPU types | by generation, the oldest first, or by the first node that has one, as the partitions |
| QoS | by priority, the lowest first; those of one priority as `slurm_accounting_file` lists them |
| Accounts, teams | as `slurm_accounting_file` lists them, never the alphabet |
| Jobs | by partition, then by node, QoS, user and job ID, a job on several nodes by the first of them; those that wait, which have no node yet, after them in the same order. What starts next: `sq --start`, or by priority `sq --sort=-prio` |

A name the site does not list comes after those it does. A ranking (people by GPU-hours or
bytes, folders by size) has the largest first, and a list of what happened the newest.

A deploy works the lists out of the settings once and publishes them to the programs (the
site facts and the usage rules' file) and to Prometheus (`deepops_host_order`,
`deepops_gpu_type_order`, `deepops_partition_order`, `deepops_qos_order` and
`deepops_account_order`, whose `place` a dashboard's table and an alert's rows sort by). To
turn an order, change its key there, not a program: `tests/order` walks what each prints for
made-up sites, and refuses a sort of these kinds by any other key.

## Usage bill

With `slurm_usage_report_bill_recipients` set, the usage report mails a bill once per
period (`--bill`, `cluster_tools.usage_bill`), on `slurm_usage_report_bill_start_day` in the
morning (`cluster_morning_time`): the period from that day of the month before to the day
before, midnight to midnight. From Slurm's
accounting (every run of every job, a requeued one for each run) it counts each job's
allocated CPUs and GPUs (gres/gpu) times its elapsed time within the period, by person and
by group: a roster attribute (`slurm_usage_report_bill_group_attribute`, a lab for one) or
each job's Slurm account. A run of the administrators' maintenance is in no person's or
group's figure: one in a reservation with the MAINT flag (the maintenance window's, the
GPU diagnostics') or in a partition only root or `deepops_admin_group` may use
(RootOnly, or AllowGroups of administrators alone). The bill shows its hours on their own
line, so the totals add up (`cluster_tools.accounting.is_maintenance`, the one rule for
every usage count). The rates weigh CPU-hours and GPU-hours into one figure per group:
an amount where `slurm_usage_report_bill_currency` is set, a weighted share where it is not.
The mail's body is the HTML report (in Korean: per person and per group, CPU and GPU, the
combined figure, each group's change since the period before); the same report and a
workbook are attached and kept in `/var/lib/slurm-usage-report/bills/`, with the record of
each period sent (`state.json`). A period with no job in the database is refused, nothing
sent, and the unit fails (`HostSystemdUnitFailed`).

No period is mailed twice by itself (`--force` sends it again). The record says that a
bill is being sent before its mail goes, and that it was sent once the mail server took it. A
run that ends in between (killed, a power cut, a full disk, a mail server that does not
answer) leaves the period as being sent: whether the mail arrived is not known here, so every
run from then on sends nothing for it and fails, and the unit's alert stays. Look in a
recipient's mailbox, then end it with one of

```bash
sudo /usr/local/libexec/slurm-usage-report --bill --settle 20261110_20261209   # it arrived
sudo /usr/local/libexec/slurm-usage-report --bill --force                      # it did not: send it
```

`--force` sends the last period that ended. A mail sent again has the Message-ID of the
first where its figures are the same, so a mailbox can show the two as one.
`sudo /usr/local/libexec/slurm-usage-report --bill --dry-run` writes the files without
mailing. A bill a site made by hand is taken over with `slurm_usage_report_bill_replaces`:
its units and script go once the bill's own timer runs.

## Slack usage report

`playbooks/slurm-cluster/slurm-usage-report.yml` installs a systemd timer on the
monitoring host that reports GPU usage to the status channel every hour
(`slurm_usage_report_schedule`). The status channel is a public record that names people
as text and never mentions anyone; a person is told only by DM. A
record and a DM alike state facts only and end with no line naming a command or a page:
where a person stands is the bot's Home tab and `usage`,
whose rows name each rule by a link to its page in the user docs (`rules.lines`; a DM's
header takes plain text only, so the link is there). Each
day has one message ("Daily GPU usage 2026-12-26"; every status message's title says its
period and its resource, `cluster_tools.cards.status_title`: `Daily storage usage`, `Weekly GPU
usage`, `Monthly GPU usage`; the status and administrators' channels are in English,
`cluster_tools.slack.LANGUAGE`; kept by `cluster_tools.slack.keep`), edited every
hour with the state now: GPUs allocated, average utilisation, the day's GPU-hours so far
by person, the jobs leaving their GPUs idle by owner, drained and down nodes with reasons, pending jobs per user, each person's
running GPUs, and a link to `grafana_root_url`. Each run appends its full record to the
thread once (`cluster_tools.slack.append`), never edited or deleted after, so Slack holds
every hour as it was even if the report's state is lost: a line with the hour, GPUs allocated and used, waiting jobs,
and by name the owners of jobs leaving their GPUs idle, the jobs cancelled for it and the
users of nodes whose I/O was heavy, then that hour's jobs leaving their GPUs idle, nodes
that cannot run jobs, waiting jobs and each person's GPUs. The first run after midnight
edits the last day's message once more into the day's summary (under the same title: peak and
mean GPUs allocated, mean use, the jobs leaving their GPUs idle, the cancellations, the
day's GPU-hours by person); its thread stays as it was.
What a run keeps for the next (whom it told, since when each job is idle) is in
`/var/lib/slurm-usage-report/`, a file for each kind of run. A file that is not there is a fresh
start; one that cannot be read or is damaged is refused: that kind of run does nothing and fails,
naming the file, until it is put back or moved away, since begun afresh it would tell everybody
again and forget the cancels it has not told.
The channel's pins are the newest of each report, one of each and nothing older, the day's
GPU report on top, then the day's storage report, the week's and the month's
(`cards.PINNED_REPORTS`). Every report, after it is posted, sets all of them right from what
the channel holds (`cluster_tools.slack.pin_newest`): a new report takes the pin of the one
before it, a pin that failed or was taken off is set at the next run, within the hour, and a
report this cluster does not run has none. A report is known by its key in Slack's metadata,
and only a pin the bot set is taken off. Slack lists the latest pin first, so the week's
report stands on top from the morning it is posted until the next day's begins.
A message ends with its last part: it has no small print. What it lacks (a server or a host
that did not answer, hours without a record) is a part of its own, "Missing figures", and
the Grafana page is the line "Dashboard", as in an alert's message.
Every GPU status message shows GPU-hours one way: one measure over its
window (`usage_report.collect_hours`, each minute a job held a GPU and whether it sat at
or under the idle threshold: the day message's day so far, the day's summary's day, the
week's seven whole days, Monday to Sunday when it runs on a Monday; where GPUs are used outside jobs, also each minute a person used one
outside Slurm, as the QoS `unmanaged` (`cluster_tools.vocab`), with the jobs' totals and the hours outside Slurm
said apart), one part, "Top users" (`usage_report.hours_part`: the first
`cards.top()` people, a row for each GPU type and a column for each QoS, both in the one order every list has
them in, [below](#the-order-of-every-list)), and one figure, hours under a
label that names the measure (`usage_report.hours_text`; the glossary refuses "GPU시간"
as a unit). A QoS the site no longer has is shown as `earlier`, with the hours its jobs held
(`usage_report.of_site`), and a cluster without a QoS shows no QoS column.
Every status message's top list has the one title "Top users"
(`cards.TOP_TITLE`): the list names people, and the message's own title says what is
measured. Every section's and list's title follows one rule:
"[qualifier] [subject]", naming what the list holds (Top users, Users over the
warning level, Idle GPU jobs, Unavailable nodes, System and other accounts), with no count, unit or
parentheses; how many is what the list shows. They are written once, in `cards.TITLES`,
and `cards.part`, `cards.sub` and `cards.facts` refuse a title that breaks the rule. Every
message's header (a status message, an administrators' log, a DM, the bot's Home tab) is
built in `cluster_tools.cards` (`title`, `status`, `notice`), which refuses such a title
too; a notice the user docs wrote keeps its own title (`cards.announcement`). A header
built anywhere else fails `tests/cluster-tools-lib/test_cards.py`. Every
date, time and period a message shows takes one form, ISO's date and the 24-hour clock
(`cluster_tools.dates`: "2026-12-07", "2026-12-07 14:00", a period "2026-11-30 14:00 ~
2026-12-07 14:00"; a moment shows its clock alone, "14:00", only on the message's own day,
whole days are "2026-12-21 ~ 2026-12-27";
so a cancel at 01:00 told at 23:00 says "2026-12-08 01:00"; a maintenance notice adds the
weekday);
`tests/cluster-tools-lib/test_dates.py` fails on a date formatted anywhere else but
what no message shows, each named there.

A job leaves its GPUs idle (named in Slack by `IDLE_JOB` in `cluster_tools.usage_report`)
when it has run for `slurm_usage_report_idle_hours` and any GPU it holds stayed at or
under `slurm_usage_report_idle_util_threshold` percent the whole time
(DCGM `DCGM_FI_DEV_GPU_UTIL_RATIO`, shown in percent), whatever its other GPUs did.
A GPU with a fault of its own is left out by itself: `host_gpu:fault:bool`
(`roles/prometheus/files/rules/gpu.yml`) is 1 while an alert marked `gpu_fault: "yes"`
fires for it (poor cooling, heat, a slowdown, XIDs of the hardware, failing memory or
bus) and 0 otherwise, and only a GPU at 0 through the whole window is judged. Once the
alert ends the GPU is judged again, with nothing to edit. A new alert on one GPU's
hardware joins by that label. Poor cooling is measured only while a GPU works, so its
verdict is kept until the GPU is measured again, replaced (its UUID) or away an hour.
`cluster_cancel_idle_gpus` (enforce, report or off) cancels any job, batch or
interactive, with a GPU idle for `slurm_usage_report_idle_hours`, in the run that finds
it: no notice comes before it and none is waited for
(`cluster_tools.ladder`, the one rule of every cancel). The owner is told after, one DM
for the run's jobs, and the hour's line names it;
it marks the job's AdminComment first (`vocab.RULE_CANCEL_MARK`, set as root, a Slurm
administrator), so the job's own end notice (`job-notice`) is not sent as well, and
checks the job is still its owner's (an id Slurm reused names another job) and still the
run that was judged: the same start and last resume, computing, holding the GPUs found
idle. It checks again right before the `scancel`; a job requeued, suspended or resized
meanwhile keeps running and is judged anew by the next runs. On report
nothing is cancelled and nobody told: the unit's journal says once per job what would
have been. The day message names them either way. A run makes its cancels
first and then its DMs, its Slack calls bounded (`SLACK_BUDGET`, half the unit's 20
minutes), so a Slack that hangs cannot stop a cancel; each cancel is a line in the
unit's journal on every cluster. Each cancel, the I/O rule's and the alerts' too, is in
the run's state file before its `scancel` and out of it before its DM: a run killed between
the two leaves it to the next, which asks Slurm (its accounting once Slurm forgot the job)
whether the rule's cancel went and tells the owner then, once. Whether a login process was
ended only its own run knows: one killed before it wrote that down leaves a line in the
journal and no DM. Each run writes its last success
(`slurm_usage_report_last_success_timestamp_seconds{run}`, `SlurmUsageReportRunStale`).

Where the cluster tells nobody (`cluster_person_notices` false: `cluster_notify_medium`
none, or no bot token; the published policy page is the notice) no person gets a DM,
and the cancels come as on every cluster. The
channels are switches of their own: with a bot token and `slack_channels.status` the
hourly, daily, weekly and monthly reports are posted all the same, naming people as text, and the
administrators' channel gets what it gets. With neither, only the runs that act
are installed (idle GPUs, the I/O rule, the filesystem rule, the alerts that name a person).

The administrators keep one record of what people are told, the same on every cluster
(`slack_dm_log_channel`, `roles/slack_defaults`; empty keeps none): one message a day,
"Notices to people", that says whom the day's notices were about, how many each and of
which rule, the most first, with every notice whole in its thread. Where people are
told, it is the DM they got; where nobody is, every run makes the same notices at the
same moments (idle GPUs, the shared disk's I/O, a disk past its level, SSH, the alerts
that name a person) and each cancel's, and writes them there marked `not sent`. The
record is never a notice to the person: no cancel waits for it.

Each person keeps a record of their own too (`cluster_tools.actions`), the same on every
cluster: every action a rule's notice is of (a job cancelled, a program ended, new logins
refused, files removed), however its delivery went (a person not linked to Slack, a DM
missed, a cluster that tells nobody), for `cluster_user_actions_days` (7). A notice tried
again is one action while it keeps coming back. Its counts are root's textfile on the
host that sends the notices: `cluster_rule_actions{user,rule}`,
`cluster_rule_action_last_seconds{user,rule}` and `cluster_rule_actions_window_seconds`.
A login prints it under the banner (`cluster_tools_login_actions`): each rule that acted
on the person within the window, how many times and when last, and nothing when none
did; `usage actions` shows the same with the command that says where they stand. People
learn what they keep doing wrong where they work, whether or not a notice reached them.
It is no delivery either: no measure waits for it.

The DM of a job leaving its GPUs idle (`usage_report.idle_text`) says how many jobs were
cancelled; each with
how many of its GPUs were idle and how long by the rule's own clock, which ones, and the
highest utilisation any of them reached in the rule's window; then the
criteria in the settings' figures. The words are the tool's, as every other rule's: a
site sets the thresholds.

The reports go by the calendar, in the host's time zone: a day from its midnight to the next,
a week from Monday to Monday, a month from its first midnight to the next month's. Each comes
some minutes after its period has ended, storage at 00:05, the week on Monday at 00:10, the
month on the 1st at 00:15 (`slurm_usage_report_disk_schedule`, `_weekly_schedule`,
`_monthly_schedule`), and is dated by the period, never by the run: one that comes late or runs
again draws the same message in place.

Every Monday it posts the week that ended ("Weekly GPU
usage", its days in the header, "2026-12-21 ~ 2026-12-27"): the GPU-hours jobs held and how many sat idle (at or under the idle threshold
for the minute), then "Top users" (a row for each GPU type a person held, a column for each
QoS) and "GPU hours by type and QoS" (each GPU type's hours by the jobs' QoS, with the share left
idle and its three largest users) as every GPU status message shows them, as plain
names: it mentions no one and ranks no one by idle hours. The top list names
`cluster_status_top` people (10; the disk report's too). It touches no job; seeing the
numbers is the point. The weekly run is its own timer and
keeps its own state file (`weekly.json` beside the hourly one's); `--weekly` with
`--dry-run` or `--to` previews it.

What calls a person of what those runs found comes in the morning, in a run of its own
(`--morning`, `slurm_usage_report_morning_schedule`, at `cluster_morning_time`, 09:00): the DMs
about files the scratch cleanup will remove ([scratch.md](scratch.md)), and the
administrators' notice of repeated idle use. Someone over both
`slurm_usage_report_repeat_idle_gpu_hours` and `slurm_usage_report_repeat_idle_share` in each
of `slurm_usage_report_repeat_weeks` weeks running is an action in their channel
(`slack_channels.admin`, the group mentioned once a week at most), "Repeated idle GPU use",
with each week's numbers, their jobs now and the steps to take. The run is installed only
where one of the two can come.

On the first of every month it posts the month
before ("Monthly GPU usage 2026-11") the same way, from Prometheus (its retention must
hold the month); `--monthly` keeps no state, and `--dry-run` or `--to` previews it.

A site of several clusters or standalone servers, each with its own Prometheus, reports
them together: `cluster_status_sources` lists each source (`name`, `url`), and for a share
of another site's Prometheus also its `token` (that site's `prometheus_reader_token`,
vaulted), `match` (label matchers of the share, such as a team's accounts) and `qos` (its
QoS names to this site's). The hourly, weekly and monthly GPU messages then carry the
GPU-hours of every source summed (the top list, and the hours by GPU type and QoS), the
same facts of the moment as a cluster's own message over the site's own sources (GPUs
allocated, their average use, idle GPU jobs by the hourly rule, waiting jobs, nodes out,
and the GPUs used outside Slurm where any is; the day's summary keeps an hourly record of
them), and each source's figures in the thread; a share counts its jobs alone; the
daily storage message has a part for each own server: its every filesystem whose mount
point `cluster_status_disk_mounts` (a regex, `/` by default) matches, each device once,
with its disk's kind (SSD or HDD, by the disk's rotational flag) and how full it is, then
the server's largest users with what each holds on every mount (each mount's own first
three are always among them); the thread lists each server's every person. The servers stand as every list has
the site's hosts ([below](#the-order-of-every-list)). Where several hosts share one database
([multi-cluster.md](../deepops/multi-cluster.md)) each runs the report and the one holding
the one-host services posts (`slurm_usage_report_posts_with`), so the messages go on when
it is gone. A source that does not answer is
named in the message and stops no other. The status channel then shows only these site
messages.

Every night it posts the storage status of the day that ended ("Daily
storage usage"), as its last midnight left it, with what changed since the midnight before: one
message a day, kept as `disk-day <date>` (the tidy never deletes one), the newest pinned in
place of the one before, from
the disk quota metrics ([disk-quota.md](../deepops/disk-quota.md); without them it posts
nothing). The card has a part per filesystem of the people's, one where anyone's space
has a level (`disk_report.shown`; a filesystem only counted, such as a login node's own
disk, is the operators', watched by the alerts, and left out of the card and its thread;
while no filesystem has a level, every counted one shows), the hosts in the inventory's
order (the site facts' `hosts`, as in every list of hosts the tools show): its gauge (how
full, what is free, how the use changed in a day), its largest users among the people
and everyone past a warn level or at a hard limit there, worst first, each named as text.
The thread lists each filesystem's people, every one, largest first (the roster's active
logins, `slurm_usage_report_people`), with their day's growth and levels; everyone else
there (root, the services, people who left) in a table of their own; and the projects.
The thread takes as many replies as Slack's limits need: no list is cut. The card
sends no DM: the people at an enforced hard limit (their writes fail) get one from the
5-minute run (`--alerts`, with the other notices of that run) when it starts, and again
only after it cleared (`cluster_tools.notices`); past a warn level or a limit only
announced nobody gets one (no notice ahead of a limit). Nobody is told
how full a filesystem is: its gauge shows it. The card names everyone
past a level every day. Who was told when is kept in `disk-notices.json` beside the
hourly state.
A host whose usage was not reported in the last hour is named, since its figures are
older. `--disk` with `--dry-run` or `--to` previews it. `--disk --day YYYY-MM-DD`
draws that day's report again from what Prometheus held then (its
retention bounds how far back), in place or posted where it is missing
(`sudo /usr/local/libexec/slurm-usage-report --disk --day 2026-01-31`; `--to` previews it).

The role needs the cluster's Slack app bot token (`slack_bot_token` in
roles/slack_defaults) invited to the channel; the app's scopes are those of the manifest
the cluster bot's deploy generates (`cluster_bot/commands.py`, `API_SCOPES`). Slurm
users map to Slack members through the people roster (`slack_members`, each person's
`slack`), and anyone it lacks by email at `slack_email_domain` when that is set; nothing
to set here. Preview a report without notifying anyone, either
printed or posted to one person's DM (or any channel; only a channel where the cluster tells
nobody):

```bash
sudo /usr/local/libexec/slurm-usage-report --dry-run
sudo /usr/local/libexec/slurm-usage-report --to U0123ABCD
```
