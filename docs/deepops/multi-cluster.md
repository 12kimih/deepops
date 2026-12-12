# Several clusters from one deepops

deepops holds no cluster's facts. Each cluster is a configuration and a docs site of its
own; the same deepops deploys every one of them.

| Repository | Holds | Visibility |
|------------|-------|------------|
| deepops | the code: roles, playbooks, tools, the docs site toolkit | public |
| `<cluster>-cluster-config` | the inventory, group_vars, host_vars, people, schedule, vaulted secrets, the sensitive-pattern list | private |
| `<cluster>-cluster-docs` | the user docs' pages and `data/site.json` ([docs-site.md](docs-site.md)) | public |

A cluster without public user docs needs no docs repository: what people are told there
comes from the hosts (the login banner, the Slack channels).

## Kinds of clusters

A host's groups in the inventory say what it is; the component map
([component-state.md](component-state.md)) then decides what it gets, from the same roles
and component playbooks for every kind.

| Kind | Groups | Deploy | Switches |
|------|--------|--------|----------|
| Slurm | `slurm-master`, `slurm-node`, ... | `playbooks/slurm-cluster.yml` | `slurm_enable_*`, `slurm_install_*` |
| Kubernetes | `kube_control_plane`, `kube_node`, ... | `playbooks/k8s-cluster.yml` | `kube_enable_*` |
| Standalone servers | `server-cluster`, `server-metric` | `playbooks/server-cluster.yml` | `server_enable_*` |

Standalone servers are hosts kept alike that run no scheduler: people log in to each and
work there. One of them, the host of `server-metric`, runs Prometheus, Alertmanager,
Grafana and the cluster's Slack app. They trust one another by address, not by network
(`cluster_networks` holds each server's address as a `/32`), as they often stand on
networks shared with others, and what the published rules say of jobs is off there.

## One checkout per cluster

A cluster is deployed from a deepops checkout whose `config/` is that cluster's config
repository ([managing-cluster-config.md](managing-cluster-config.md)). An operator of two
clusters keeps two checkouts; a tool run outside a checkout reads `DEEPOPS_CONFIG_DIR`.
Everything that differs between clusters is a setting; a difference no setting expresses
is a change to deepops that adds one, with its default keeping every other cluster as it is.

## Moving a cluster provisioned by hand onto deepops

A cluster another tool set up (often OpenHPC with Warewulf: EL hosts, stateless node
images, Slurm from OpenHPC packages) moves onto deepops the same way as one it built,
with nothing of it forked into deepops:

1. **Back up everything first, and prove the backup restores.** The accounting
   database (a logical dump and a physical copy), `StateSaveLocation`, the whole of
   `/etc`, the job completion log, the provisioning server's database and images, and
   a read-only export of what Slurm shows any user (`sacct`, `sacctmgr`, `sshare`)
   to compare with afterwards (`scripts/deepops/slurm_snapshot.py export`: any user,
   month by month, failing when a job or an entity is missing). From then on
   `roles/slurm_backup` runs every day. Check the cluster's own purge and archive
   settings first: a slurmdbd that purges without archiving loses records every day the
   move waits.
2. **Keep the accounting cluster's name** (`slurm_cluster_name`, the old `ClusterName`
   in lower case): the associations, usage and job history live under it.
3. **Slurm moves onto deepops' SchedMD build** (`.deb` or `.rpm` per platform) through
   the upgrade playbook, inside SchedMD's compatibility window
   (`slurm_upgrade_max_majors`; from 24.11 a release takes the three before it), one
   step at a time when the installed release is older than that. After each step
   `slurm_snapshot.py compare` proves every association, QoS and job is still there
   ([slurm-upgrade.md](../slurm-cluster/slurm-upgrade.md#proving-nothing-was-lost)).
4. **Accounts keep their numbers.** Draft the roster from the old account source
   (`people.py import`, from `getent passwd` and `getent group`): each person's UID
   and own group's `gid` exactly as they are, the groups they share as
   `directory_groups`, and what neither can say (shared primary groups, the OS's
   groups, homes elsewhere) listed at its end. A site
   whose groups are numbered apart from its users needs every `gid`: without it the
   group would take the UID, often another person's group. Local accounts and the
   directory both refuse to renumber an existing account or group
   ([accounts.md](accounts.md#a-persons-own-group)). Homes keep the modes their people
   chose with `people_home_mode_hold: false`; `people_home_mode` then makes new homes
   only.
5. **Accounts move into the directory** ([accounts.md](accounts.md)): with
   `ldap_server_password_source: shadow` people keep their passwords.
6. **Nodes boot images deepops builds.** The provisioning server (`roles/warewulf`) is
   one more role on the head node; a node image is built from the same roles as a
   stateful host, kept by digest, and a node goes back to the previous image by
   booting it. A canary node or two boot the new image while the old provisioning
   server still answers for the rest; the validators, not the playbook's exit, say
   when the rest follow.
7. **The platform decides what can run** ([platforms.md](platforms.md)): a role runs
   on a platform only once ported there. Vendor software outside deepops (a parallel
   filesystem client, for one) may hold a cluster to an older platform: its support
   matrix, not deepops, sets that.

`slurm_snapshot.py config` drafts the accounting file, the roster (with `--group`, each
person's own group as `people.py import` drafts it) and the Slurm settings from the
export, and lists what deepops has no setting for. Whatever the old setup did by hand (timers, scripts, cron jobs) maps to a role and
its settings, or becomes a setting deepops lacks, added with a default that keeps every
other cluster as it is. The site's own plan and its findings live in its config
repository, never here.

## Slack alerts from several clusters

Clusters may share one Slack workspace, each posting its administrators' alerts into a
channel of its own (`slack_alert_channel`, `roles/slack_defaults`).

- **Name each cluster.** `cluster_info.name` (`roles/cluster_info_defaults`, the system
  ID the deploy locks also take) is the `cluster` label Prometheus puts on every alert it
  sends, for silences, routes and dashboards. Each cluster's alerts go to its own
  channel, which Slack names wherever it shows a notice, so the titles do not repeat it;
  clusters that share one channel set `alertmanager_slack_title_cluster: true`, and each
  title opens with the name (`[<cluster>] :red_circle: Critical: ...`).
- **Give each alert channel by its ID** (`C...`, in the channel's details in Slack):
  Alertmanager, the first notices' keeper (`alert-notices.service`) and the cluster
  bot's tidy all take an ID, which a rename never breaks; a `#name` is looked up and
  stops working the day the channel is renamed. `config_lint.py` and a deploy warn of a
  name there. `slack_channels` keeps the names: the user docs print them to people, and
  refuse an ID there.
- **One Slack app per cluster.** What tells a message as the cluster's own is the app's
  bot (`cluster_tools.slack.is_own`), and the records and keys it keeps (the first
  notices' `alert-first <ts>`, the day logs', the tidy's) name no cluster: two clusters
  sharing an app would read, copy and tidy each other's messages. A cluster that runs no
  cluster bot and only posts alerts takes an app with the alert scopes alone
  (`python3 -m cluster_bot.commands manifest --alerts-only <cluster>-bot`,
  [slurm-monitor.md](../slurm-cluster/slurm-monitor.md#alertmanager)); its first notices
  are kept by `alert-notices.service` beside Alertmanager, not by the bot. Name each
  app `<cluster_info.name>-bot` (`cluster_bot_app_name`), the same whatever it does, so
  its posts show whose they are and an alert-only app keeps its name when it takes the
  bot's scopes.
- **A webhook posts to its own channel.** With `alertmanager_slack_api_url` the
  incoming webhook's channel, chosen when it was created, is where the alerts land,
  whatever Alertmanager names: create it on `slack_alert_channel`.
- **A heartbeat per cluster.** Each cluster's `alertmanager_heartbeat_url` is its own
  external check: it stops when that cluster's monitoring host is down or Slack refuses
  its notices.
