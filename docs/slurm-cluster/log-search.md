# Log search

Every host's log lines in one search, for the administrators: who signed in where, what
ran as whom, what a node said before it went away.

- [How it works](#how-it-works)
- [Turning it on](#turning-it-on)
- [Searching](#searching)
- [Who can read the lines](#who-can-read-the-lines)
- [What is kept, and for how long](#what-is-kept-and-for-how-long)
- [When something is away](#when-something-is-away)
- [Sizing](#sizing)
- [Turning it off](#turning-it-off)

## How it works

The log server (`roles/rsyslog_server`, [Syslog](../misc/syslog.md)) files each host's
lines under `/var/log/deepops-hosts`. With `slurm_enable_log_search` on, its rsyslog also
hands each line, and its own, to VictoriaLogs on the same host (`roles/log_search`), and
the Grafana there searches them. The files stay the record. The index can be thrown away:
it starts again empty and misses nothing the files lack.

| Part | Where |
|---|---|
| VictoriaLogs | `docker.victoria-logs.service`, `127.0.0.1:<log_search_port>`, its index in `log_search_data_dir` |
| The feed | `/etc/rsyslog.d/00-deepops-log-search.conf` on the log server (root's, it holds the password), with a queue of its own in rsyslog's work directory |
| The search | Grafana's organisation `Logs` (`grafana_logs_org`): the dashboard **Log search**, and Explore |

rsyslog sends over VictoriaLogs' Elasticsearch bulk API (`omelasticsearch`, the package
`rsyslog-elasticsearch` of every platform), not as syslog over TCP: VictoriaLogs confirms
each batch, so one cut off by a restart is sent again, and it asks for a password. rsyslog's
general HTTP output (`omhttp`) is packaged for neither Ubuntu nor Rocky Linux.

### Hosts that are each a cluster by itself

Where every Slurm host is a cluster of its own (its own `slurm_cluster_name`,
[Multiple clusters](../deepops/multi-cluster.md)) and `slurm_enable_rsyslog_server` is off,
each host searches its own lines: its rsyslog hands them to its own VictoriaLogs, which its
own Grafana searches. No line leaves the host, nothing listens for others, and the files are
the host's `/var/log` as before. With a log server on, the search is on that host alone.

## Turning it on

It needs a Grafana on the host it runs on (in `slurm-metric`), and there the log server
(`slurm_enable_rsyslog_server`, on `slurm-master`'s first host) or a host that is a cluster
by itself (above). In the site's `group_vars`:

```yaml
slurm_enable_log_search: true
```

Then:

```bash
ansible-playbook playbooks/slurm-cluster/site-secrets.yml     # makes files/monitoring/log-search-password: commit it
ansible-playbook playbooks/generic/rsyslog-server.yml         # the listener hands its lines over
ansible-playbook playbooks/slurm-cluster/log-search.yml       # VictoriaLogs and the feed; proves a line is found
ansible-playbook playbooks/slurm-cluster/grafana.yml          # the organisation, its members, data source and dashboard
ansible-playbook playbooks/slurm-cluster/prometheus.yml       # its counts and alerts
```

`slurm-cluster.yml` runs them all, as does `scripts/deepops/deploy.py`. The first run
restarts Grafana twice: its organisation has a number only once it is made, and the
sign-in's configuration names it.

Administrators sign in again once. They are the roster's (`people.yml`, role `admin`),
kept so at each `grafana.yml` run (`--tags people` for the roster alone).

## Searching

In Grafana, switch to the organisation **Logs** (the organisation's name at the top left, or
your profile), then open **Log search** or **Explore**. The search is
[LogsQL](https://docs.victoriametrics.com/victorialogs/logsql/):

| Search | Finds |
|---|---|
| `error` | the word, in any line |
| `"Out of memory"` | the phrase |
| `{host="node01"} "Killed process"` | on one host (`{...}` is the quickest filter) |
| `{app_name="sshd"} "Accepted" alice` | alice's sign-ins |
| `{app_name="sudo"} COMMAND -root` | what ran through sudo, without the word root |
| `level:in(err,crit,alert,emerg)` | errors and worse |
| `error \| top 10 (host)` | the hosts with the most |

Each line has `host` (the machine it came from, as in the files' tree, never the name the
line claims), `app_name`, `proc_id`, `level` and `facility`. `claimed_host` and `tag` are
there only where the line named another host or a tag that is no plain program name.

From a shell on the log server, as root:

```bash
curl -s -u "deepops:$(cat /etc/victoria-logs/password)" \
  http://127.0.0.1:9428/select/logsql/query -d 'query=_time:1h {app_name="sshd"} "Accepted"' -d limit=20
```

## Who can read the lines

Administrators only, by every road:

- **Grafana.** In open-source Grafana any Viewer can send any query to every data source of
  their organisation ([permissions on a data source are Grafana Enterprise's](https://grafana.com/docs/grafana/latest/administration/data-source-management/)),
  so the lines are in an organisation of their own whose members are the administrators.
  Everyone else gets 401, 403 or 404 from Explore, the API, the data source's proxy, the
  live stream and the dashboard. Each `grafana.yml` run removes any other member, and
  restarts Grafana then, which else lets them on for a minute.
- **Links.** Snapshots and shared dashboards, which open for whoever has the address, are
  off in the whole Grafana while the search is on.
- **The port.** Any account of a host reaches its loopback, so VictoriaLogs asks for the
  password there too. Only its `/metrics` (counts, never a line) opens without.
- **The disk.** The index belongs to an account nothing else runs as (`victoria-logs`,
  mode 0700), the password's files to root, and the per-host files' tree to root's and
  `adm`'s eyes alone.

`tests/grafana-sign-in/test_logs.py` tries each of these against a running Grafana.

## What is kept, and for how long

`log_search_retention_days`, by default as long as the files
(`rsyslog_log_retention_days`, 90), within `log_search_max_disk`: past that VictoriaLogs
drops its oldest day first, and keeps the last two whatever they take.
`log_search_min_free_disk` stays free on the disk: with less, VictoriaLogs takes in
nothing until there is room, and that time's lines are in the files alone.

## When something is away

| What happens | The files | The search |
|---|---|---|
| VictoriaLogs stops, restarts or hangs | written as ever | lines wait in rsyslog's queue (`log_search_queue_max_disk`, on disk) and arrive when it is back |
| rsyslog restarts meanwhile | written as ever | the queue is kept, but for the 17 lines it was trying to send |
| rsyslogd is killed meanwhile | written as ever | up to `log_search_queue_size` / 10 lines still in memory are lost |
| The queue is full | written as ever | new lines stay out (`LogSearchLinesDropped`) |
| VictoriaLogs refuses (its disk is full, or another password was set by hand) | written as ever | that time's lines stay out, in part or all (`LogSearchNotIngesting`) |
| VictoriaLogs is killed, or the host loses power | written as ever | the last seconds are lost (it writes to disk every 5) |
| A batch is sent twice | once | a line may be found twice |

The alerts are `LogSearchNotIngesting`, `LogSearchLinesDropped` and
`LogSearchDiskNearLimit` ([Alerts](alerts.md)); VictoriaLogs down is `ExporterDown`.

## Sizing

Measured with 10 million syslog lines of the usual kinds (sshd, sudo, systemd, Slurm, cron,
the kernel; 130 bytes each in the files) from 60 hosts, on 12 CPUs:

| | |
|---|---|
| Taken in | 62,000 lines a second, none missing, none twice; what came faster waited in the queue (0.7 GiB) |
| The index | 219 MiB, 23 bytes a line (the same lines' files: 1.3 GiB) |
| Memory | 262 MiB at most |
| A search through all of them | 0.1 to 0.3 seconds |

A cluster that logs 30 million lines a day fills some 60 GiB in 90 days, within the
default `log_search_max_disk` of 96 GiB; real lines vary more and may take twice as much.
The first install stops on a disk with less free than `log_search_max_disk` and
`log_search_min_free_disk` together, and says how much there is: lower
`log_search_max_disk` for it.
`log_search_memory` bounds VictoriaLogs' caches (4 GiB), of which a search may use half.

## Turning it off

`slurm_enable_log_search: false`, then `log-search.yml`, `grafana.yml` and
`prometheus.yml`: the container, the feed, its queue, the data source and the dashboard go.
The index stays (`log_search_data_dir`), as does the organisation with what people made in
it; delete them by hand.
