# Several clusters from one deepops

deepops holds no cluster's facts. Each cluster is a configuration and a docs site of its
own; the same deepops deploys every one of them.

| Repository | Holds | Visibility |
|------------|-------|------------|
| deepops | the code: roles, playbooks, tools, the docs site toolkit | public |
| `<cluster>-config` | the inventory, group_vars, host_vars, people, schedule, vaulted secrets, the sensitive-pattern list | private |
| `<cluster>-docs` | the user docs' pages and `data/site.json` ([docs-site.md](docs-site.md)) | public |

## One name for each cluster's own things

`<cluster>` is the cluster's system ID, `cluster_info.name` (`roles/cluster_info_defaults`):
`<org>-cluster`. What a cluster has of its own outside it is the ID and what it is, so
everything of one cluster reads as its own, sorts together, and a new cluster's names are
known before it exists:

| What | Name |
|------|------|
| config repository | `<cluster>-config` |
| user docs repository, and its address | `<cluster>-docs` |
| Slack app and its bot | `<cluster>-bot` (`cluster_bot_app_name`) |
| Slack app people sign in to the portal with | `<cluster>-login` |

People see one name, `cluster_info.title`: `<Org> cluster` (`Lab cluster`; the `<Org>`
as the organization writes itself, lower-cased in the ID). Everything shown to people is
made from it, never typed again (`cluster_tools.site.names`), and `config_lint.py
cluster-names` refuses a name or title off the scheme:

| Where | Name |
|------|------|
| `sq`'s header, the login banner (English) | `<Org> cluster` |
| Korean text: the user docs, Slack | `<Org> 클러스터` |
| the user docs' title (`site_name`, their front page; `docs-site` checks both) | `<Org> 클러스터 사용 가이드` |
| the administrators' docs in the config repository | `<Org> 클러스터 관리자 가이드` |

A Slack channel is named by its topic, then `<org>`: channels are found by their prefix,
and a workspace keeps the topics of every cluster together
([Slack's channel prefixes](https://slack.com/help/articles/360033618294)):

| What | Name |
|------|------|
| administrators' alerts | `#infra-alerts-<org>` (`slack_channels.admin`) |
| status reports | `#infra-status-<org>` (`slack_channels.status`) |

The ID is also Prometheus' `cluster` label and the deploy locks' name: changing it on a
running cluster would cut its metrics and silences in two. GitHub
forwards a renamed repository's git and web addresses until another takes the old name,
but never its Pages address: keep a small site of redirects under the old one.

A cluster without public user docs needs no docs repository: what people are told there
comes from the hosts (the login banner, the Slack channels).

### One README layout

Every repository of the family, deepops, each `<cluster>-config` and each `<cluster>-docs`,
has a `README.md` in English and a `README.ko.md` that says the same, in one layout, so a
reader who knows one knows where to look in the others:

| Section | Korean | Holds |
|------|------|------|
| (the title, the language switch, what the repository is) | | |
| what is the repository's own (what it deploys, the cluster) | | |
| `What is here` | `저장소 내용` | a table of each path and what it holds |
| `Repositories` | `관련 저장소` | a table of the family's repositories, their contents and visibility |
| what is the repository's own (setup, preview, writing) | | |
| `Documentation` | `문서` | a table of the guides to read on, and for whom |
| `Contributing`, `License` | `기여`, `라이선스` | deepops only |

`scripts/docs/readmes.py` holds every README to it (`LAYOUT`), with the two languages to
each other; `scripts/check.sh` runs it on deepops and on the site config (`--site`). A docs
repository's README is written whole from its site (`scripts/docs/site/readme.py`, whose
tests hold it to the layout), and `docs_site.py check` fails while it differs; it names the
configuration repository by what it is, never by name, the one being private.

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
work there. The hosts of `server-metric` run Prometheus, Alertmanager and Grafana: one of
them watches every server, or with `monitoring_scope: host` each watches only itself,
with its own Grafana address, so one server's outage hides no other's. Their Alertmanagers
are one cluster (`alertmanager_hosts`; gossip and API over TLS from the servers' own CA):
every Prometheus sends to all of them and they share what was sent and silenced, so an
alert is posted once, whichever server posts it, and
is still posted while any of them is up. The heartbeat is one check for them all. Every server's Grafana still shows
them all: a Thanos sidecar beside each Prometheus serves its series to the others, and a
Thanos Query on each server reads every sidecar for its Grafana (`roles/thanos`, gRPC
over mutual TLS from the servers' own CA; each series carries its server in the
`prometheus` label, which alerts leave out). A server that does not answer is missing from
the panels until it does, and `ThanosViewIncomplete` names the Grafana that lacks it. One
Slack app signs people in to every Grafana (its manifest lists each one's redirect URL). They trust one another by address, not by network
(`cluster_networks` holds each server's address as a `/32`), as they often stand on
networks shared with others, and what the published rules say of jobs is off there.

## Several Slurm clusters in one inventory

Hosts that each run their own Slurm, under one roster and one accounting, are one
inventory with a `slurm_cluster_name` per cluster (host_vars, or a group's vars): Slurm's
[multi-cluster operation](https://slurm.schedmd.com/multi_cluster.html). Each cluster has
its own `slurmctld` and `slurm.conf`, listing its own controllers and nodes; all share one
`slurmdbd` (the next section says on which host) and one MUNGE key,
so `sacct -M`, `squeue -M` and `sbatch -M` reach every cluster from any of them, and `sq -a`
shows them all, the same from any of them: the clusters a controller serves
(`cluster_tools.slurm.served`) as every list has their servers (the site facts'
`clusters`), each with the same parts and columns, its GPUs' live figures read from the
Prometheus that watches it (`monitoring_host`: each server's own with `monitoring_scope`
host). A server
that is a whole cluster is in `slurm-master`, `slurm-node` and `slurm-login` at once.

Every list, table and message has the hosts in one order (`slurm_hosts_shown`,
`cluster_tools.order`): as the inventory's `[all]` lists them, and servers that are each a
cluster by their GPUs' generation first, the oldest at the top (`slurm_pool_order`). The
`[failover]` group says who takes over, and nothing of a list.

With three controllers or more in the `[failover]` group (`config.example/inventory`), each
of them holds the accounting database, one MariaDB Galera cluster (`roles/galera`): every
write is certified on all of them before it commits, so any can take over with nothing lost,
and the database stays up while a majority does. `slurmdbd` is one of the one-host services
below: it runs on the holder of their lease, so every one of these hosts can take it over,
in the failover order (Slurm's own `DbdBackupHost` allows one backup). Every Slurm host
reaches it through its own nginx on loopback (`AccountingStorageHost=localhost`,
`slurm_slurmdbd_proxy_port`), which asks the hosts in that order; meanwhile `slurmctld`
keeps its records and sends them once one answers. The first time, the host that holds the
database starts the cluster and the others copy it. Each host backs up its own copy
(`roles/slurm_backup`). With fewer, the first holds the database alone.

The site's status messages (`cluster_status_sources`) are posted by the host that holds it,
and the directory runs on every failover host ([accounts.md](accounts.md#more-than-one-server)).
The cluster's one-host services join one systemd target (`failover_target`), which
runs on one of these hosts at a time: the one holding a lease kept in that database
(`roles/failover_lease`, `cluster_tools.failover_lease`). Each host records every few seconds that it
is alive, and the first live host in the failover order holds the lease; one that returns
takes it back from those after it. A host that cannot write to the database (it lost the
quorum, or its server stopped) cannot renew the lease, and stops the target before the lease
runs out; only then does the next host take it. It starts the services once the host before
has written that they ended there. When that host says nothing, the next one waits after the
lease ran out for as long as the slowest of them may take to stop (its unit's
`TimeoutStopSec`, systemd's 90 seconds where it names none) and half a minute: by then what
did not end by itself was killed. So they never run on two hosts, and after a host lost its
power they start on the next within about two and a half minutes. A service that must be
taken over sooner says so with a shorter `TimeoutStopSec`.
`/usr/local/libexec/failover-lease status /etc/deepops/failover-lease.json` says who holds it. With one host the target
simply runs there.

After every host of the database stopped at once, the deploy starts it again from the last
to leave when they stopped in order; after a crash the hosts take up their last view as
they return (`pc.recovery`). When one of them never returns, the deploy refuses and says
how to choose the host to start from (MariaDB's
[Resetting the Quorum](https://mariadb.com/docs/galera-cluster/high-availability/resetting-the-quorum-cluster-bootstrap)).

What a cluster has once runs on its primary controller, the first of its `slurm-master`
hosts (the group `slurm-primary`, `playbooks/slurm-cluster/slurm-primary.yml`): its package
build into the repository its nodes share, its accounting cluster and associations, its
validation, and the components whose rule says `first: cluster` (node recovery, rolling
updates, the software tree). `first: lone` names each host that is a whole cluster by itself
(the [log search](../slurm-cluster/log-search.md) without a log server). The QoS and accounts are the database's, one declaration for
all (`slurm_accounting_file`); an upgrade stops every controller and the shared slurmdbd
together. The energy ledger needs each cluster's own Prometheus (`monitoring_scope: host`):
its readings carry no cluster.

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

## Slack from several clusters

Clusters may share one Slack workspace, each posting its administrators' alerts and its
status reports into channels of its own (`slack_channels`, `roles/slack_defaults`),
through an app of its own.

- **An app with a bot token, never an incoming webhook.** A webhook can only post: the
  message it made can be neither edited nor deleted, its channel is fixed when it is
  created, and its URL is a secret each channel needs another of. With the bot token
  (`chat.postMessage`, `chat.update`, `chat.delete`) one alert stays one message, edited
  as it changes and turned green when it ends; a report is redrawn in place; a wrong post
  is taken back; and one token with named scopes serves every channel. Socket Mode, an
  outbound connection, brings the buttons and commands with no port open.
  `alertmanager_slack_api_url` stays for a workspace that allows no app.

- **Name each cluster.** `cluster_info.name` (`roles/cluster_info_defaults`, the system
  ID the deploy locks also take) is the `cluster` label Prometheus puts on every alert it
  sends, for silences, routes and dashboards. Each cluster's alerts go to its own
  channel, which Slack names wherever it shows a notice, so the titles do not repeat it;
  clusters that share one channel set `alertmanager_slack_title_cluster: true`, and each
  title opens with the name (`[<cluster>] :red_circle: Critical: ...`).
- **Give every channel its ID** (`slack_channel_ids`: `C...`, in the channel's details in
  Slack), by the keys of `slack_channels`: everything that posts takes the ID
  (`slack_channel_targets`), which a rename never breaks; a `#name` is looked up, and
  every post to it fails the day the channel is renamed. `config_lint.py` warns of a
  channel without one. `slack_channels` keeps the names: the user docs print them to
  people, and refuse an ID there.
- **Whom the cluster tells is not where it reports.** `cluster_notify_medium: none` sends no
  person a DM; the alerts and the status reports go to their channels all the same,
  wherever a bot token is set, and so does the administrators' daily record of people's
  notices (`slack_dm_log_channel`): one thread a day, the same look and words on every
  cluster, each notice marked `not sent` where no one is told. Every person's own record
  of what the rules did to them is kept on every cluster alike, whatever the medium, and
  a login prints it (`usage actions`, docs/slurm-cluster/slurm-monitor.md).
- **One Slack app per cluster.** What tells a message as the cluster's own is the app's
  bot (`cluster_tools.slack.is_own`), and the records and keys it keeps (the first
  notices' `alert-first <ts>`, the day logs', the tidy's) name no cluster: two clusters
  sharing an app would read, copy and tidy each other's messages. A cluster that runs no
  cluster bot and only posts, alerts and reports, takes an app with those scopes alone
  (`python3 -m cluster_bot.commands manifest posts <cluster>-bot`,
  [slurm-monitor.md](../slurm-cluster/slurm-monitor.md#alertmanager)); its first notices
  are kept by `alert-notices.service` beside Alertmanager, not by the bot. Name each
  app `<cluster>-bot` (`cluster_bot_app_name`), the same whatever it does, so
  its posts show whose they are and a post-only app keeps its name when it takes the
  bot's scopes.
- **Every cluster's channels alike.** Each cluster's bot keeps its own channels in one form:
  purpose, topic, canvas and bookmarks from one set of guides
  ([docs-site.md](docs-site.md#the-slack-channels-guides)), the pinned open alerts and bans,
  the canvas of every ban, each alert's first notice and its thread, the status messages, and
  the administrators' group mentioned on a critical alert. A cluster that tells nobody has
  the same from the bot without its side for people
  ([cluster-bot.md](../slurm-cluster/cluster-bot.md#two-sides)).
- **An app holds the tokens it uses, named by their use.** The app's name already says
  whose a token is, so a token's says what it is for, the same in every app:

  | App | Socket Mode | App-level token (xapp-) | Bot token (xoxb-) |
  |-----|-------------|-------------------------|-------------------|
  | `<cluster>-bot` that takes requests (`slurm_enable_cluster_bot`, `cluster_bot_serves` people or admins) | on | one, `socket-mode` (`connections:write`) | one |
  | `<cluster>-bot` that only keeps the channels (`cluster_bot_serves` nobody) or only posts | off | none | one |
  | `<cluster>-login` | off | none | none: a client ID and secret |

  Slack makes a "Default ... App Token" of its own for some apps; one no setting holds is
  a key nobody would miss, so revoke it. Slack renames no token: make the new one, vault
  it (`slack_app_token`), deploy, see the bot answer, then revoke the old. Both work
  meanwhile. Leave token rotation off: a rotated token expires in 12 hours and each
  refresh makes another, which a vaulted setting cannot follow, and Slack never turns it
  off again ([using token rotation](https://docs.slack.dev/authentication/using-token-rotation)).
- **A webhook posts to its own channel.** With `alertmanager_slack_api_url` the
  incoming webhook's channel, chosen when it was created, is where the alerts land,
  whatever Alertmanager names: create it on `slack_alert_channel`.
- **A heartbeat per cluster.** A lone Alertmanager, or the cluster of them, has its own
  external check: it stops when no monitoring host is left or Slack refuses the notices. With one Healthchecks API key
  (`alertmanager_heartbeat_api_key`) every cluster's deploy makes its own check, named
  by the cluster (and the host of a lone Alertmanager), telling the project's integration named after its
  cluster (`alertmanager_heartbeat_integration`); `alertmanager_heartbeat_url` gives one by hand instead.
