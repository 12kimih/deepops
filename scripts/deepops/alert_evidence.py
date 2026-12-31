#!/usr/bin/env python3
"""Write each alert's `evidence` annotation from the line above it.

An alert says what is wrong and where (title, summary), what that means for people
(description) and what to do (action); its evidence is the facts of that moment, read
from Prometheus when the alert is sent: who, what, how much, since when. It never guesses a cause: where the data names none it gives the numbers,
and where a query finds nothing it says "no data". Each alert states its evidence in a
comment, as calls of the fragments below, and this script writes the annotation under it:

      annotations:
        title: ...
        summary: ...
        description: ...
        action: ...
        # evidence: fact("{value:percent} free"); disk_users()
        evidence: "..."        <- written here, never by hand

Under it the script also writes `dashboard`, the Grafana page that shows the alert's
subject (a path under Grafana's root, its variables filled from the alert's labels;
roles/alertmanager puts the site's address before it and the alert's time after): the
dashboard of the alert's rule file (DASHBOARDS below), or the one a `# dashboard:` line
above the `# evidence:` line names (`# dashboard: storage()`, `# dashboard: none()`).

A long line continues on comment lines indented further ("#   more()"). The template
idioms (a list with its separator, the empty case, the number formats) are written once,
here, so every alert reads the same and none can print a template error for an empty
result. tests/monitoring/test_alert_evidence.py holds every alert to an evidence (or a
reason in EXEMPT) and every query to PromQL that parses.

In a text, {label} is a label and {value} the value, optionally {value:FORMAT}:
bytes, percent, duration (seconds), time (Unix), si, count (no decimals), .1f, yes (1 is
yes, 0 no), sensor (a BMC sensor's state in a word).
In fact() they are the alert's own; in rows() each result's.

In a query, %q is filled with the alert's label named in `by`, in order (quoted), %s
the same unquoted (inside a regex), and %.0f the alert's own value ("value" in `by`: a
time to ask about, `@ %.0f`).

Usage: alert_evidence.py [--check]   (--check reports a stale file and exits 1)
"""

import ast
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import repo_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RULES = "roles/prometheus/files/rules"
MACRO = re.compile(r"^(\s*)# evidence: (.*)$")
# What an empty result reads as, unless the absence is itself the fact (none=).
NO_DATA = "no data"
# Alerts with no evidence, and why (the test reads this).
EXEMPT = {"Watchdog": "always firing: the heartbeat says nothing about a moment"}

DASHBOARD_MACRO = re.compile(r"^(\s*)# dashboard: (.*)$")
# Each rule file's dashboard (a call of a dashboard fragment below), None where no
# dashboard shows what its alerts are about. A file with alerts must be named here.
DASHBOARDS = {
    "backup.yml": None,
    "break-glass.yml": "hosts()",
    "cluster-bot.yml": None,
    "cluster-tools.yml": None,
    "container-storage.yml": "hosts()",
    "disk-quota.yml": "person()",
    "egress-policy.yml": "hosts()",
    "failover-lease.yml": None,
    "fs-usage.yml": "filesystems()",
    "gpu.yml": "gpus()",
    "host-drift.yml": None,
    "host-evidence.yml": "hosts()",
    "host.yml": "hosts()",
    "ingress-policy.yml": "hosts()",
    "io-usage.yml": "storage()",
    "ldap-server.yml": None,
    "list-order.yml": None,
    "log-search.yml": None,  # its dashboard is in the logs' organisation, whose number the site's Grafana gave it
    "maintenance-window.yml": None,
    "monitoring.yml": None,
    "node-recovery.yml": "hosts()",
    "node-user-policy.yml": "hosts()",
    "os-updates.yml": None,
    "package-mirror.yml": None,
    "people.yml": "person('login')",
    "power-policy.yml": "hosts()",
    "power.yml": "hosts()",
    "disk-metrics.yml": "storage()",
    "raid-metrics.yml": "storage()",
    "rolling-updates.yml": "hosts('node')",
    "scratch-space.yml": "storage()",
    "shared-space.yml": "storage()",
    "slack-apps.yml": None,
    "slurm.yml": "allocation()",
    "ssh-rate.yml": "hosts()",
    "submit-holds.yml": "scheduler()",
    "targets.yml": "hosts()",
    "textfiles.yml": "hosts()",
    "tls.yml": None,
    "user-path-check.yml": "hosts()",
    "pin-watch.yml": None,
}

FORMATS = {
    None: "{{{{ {x} }}}}",
    "bytes": "{{{{ {x} | humanize1024 }}}}B",
    "percent": "{{{{ {x} | humanizePercentage }}}}",
    "duration": "{{{{ {x} | humanizeDuration }}}}",
    # The host's own time, as every message writes one (cluster_tools.dates.minute); its
    # container has the host's zone (roles/prometheus).
    "time": '{{{{ (toTime {x}).Local.Format "2006-01-02 15:04" }}}}',
    "si": "{{{{ {x} | humanize }}}}",
    "count": '{{{{ printf "%.0f" {x} }}}}',
    ".1f": '{{{{ printf "%.1f" {x} }}}}',
    "yes": "{{{{ if eq {x} 1.0 }}}}yes{{{{ else }}}}no{{{{ end }}}}",
    # An ipmi_*_state: ipmi_exporter's 0, 1 and 2.
    "sensor": "{{{{ if eq {x} 0.0 }}}}ok{{{{ else if eq {x} 1.0 }}}}warning{{{{ else }}}}critical{{{{ end }}}}",
}
# A person's teams after their name, said only where they have one (metrics.py): an alert that
# names a person tells the administrators whose share of the GPUs it is about.
TEAMS = (
    "{{{{ range printf `max by (teams) (slurm_user_teams{{user=%q}})` {x} | query }}}}"
    " ({{{{ .Labels.teams }}}}){{{{ end }}}}"
)
THEIR_TEAMS = (
    "{{ range printf `max by (teams) (slurm_user_teams{user=%q})` $labels.user | query }}"
    " Team: {{ .Labels.teams }}.{{ end }}"
)
FIELD = re.compile(r"\{(\w+)(?::([\w.]+))?\}")


class MacroError(ValueError):
    pass


def _text(text, value, label):
    """TEXT with its {fields} as Go template actions: {value[:format]} of VALUE (a
    template expression), any other {name} through LABEL(name)."""
    if "{{" in text or "`" in text:
        raise MacroError(f"a text holds no template action and no backquote: {text!r}")

    def field(m):
        name, fmt = m.group(1), m.group(2)
        if name != "value":
            if fmt:
                raise MacroError(f"only {{value}} takes a format: {m.group(0)}")
            said = "{{ " + label(name) + " }}"
            return said + TEAMS.format(x=label(name)) if name == "user" else said
        if fmt not in FORMATS:
            raise MacroError(f"unknown format {fmt!r}; one of {sorted(f for f in FORMATS if f)}")
        return FORMATS[fmt].format(x=value)

    return FIELD.sub(field, text)


def fact(text):
    """TEXT, of the alert's own labels and value, as a sentence."""
    return _text(text, "$value", lambda name: f"$labels.{name}") + "."


# The labels that name one of the kinds every list has in the site's own order
# (cluster_tools.order): a query's rows get the place of each (deepops:LABEL_place:info, rules
# list-order.yml) as the label LABEL_place, which they are sorted by; a name the site does not
# list comes last. Prometheus sorts by a label's text alone.
PLACED = ("host", "node", "peer", "partition", "gpu_type", "qos", "account")
# What a row names a job with: these come before its ID, as every list has jobs
# (cluster_tools.order.job).
JOBS_BY = ("partition", "host", "node", "qos", "user")


def _place(label):
    return f"{label}_place"


def placed(query, label):
    """QUERY with the place of its LABEL."""
    info = f"deepops:{_place(label)}:info"
    return (f"({query}) * on ({label}) group_left ({_place(label)}) {info} or "
            f'label_replace(({query}) unless on ({label}) {info}, "{_place(label)}", "~", "", "")')  # fmt: skip


def _sorted(items, keys):
    """The template expression of ITEMS sorted by the labels KEYS, the first the most
    significant: sortByLabel is stable, so the last sort is the first key. One of PLACED
    goes by its place, then (those the site does not list) by its name."""
    for key in reversed(keys):
        for label in (key, _place(key)) if key in PLACED else (key,):
            items = f'sortByLabel "{label}" {items if items == "." else f"({items})"}'
    return items


def _keys(row):
    """The labels ROW names, in its order, a job's ID after what a job goes by."""
    keys = list(dict.fromkeys(name for name, _ in FIELD.findall(row) if name != "value"))
    if "job_id" in keys:
        first = [k for k in JOBS_BY if k in keys]
        keys = first + ["job_id"] + [k for k in keys if k not in (*first, "job_id")]
    return keys


def rows(lead, query, row, by=(), ordered=False, none=NO_DATA, first=()):
    """LEAD: one ROW per result of QUERY, comma-separated, or NONE where it finds nothing.
    The results come in the order of ROW's labels, the first the most significant, a host, a
    partition or another of PLACED by its place in the site's order, a job where it runs, after
    the labels FIRST that no ROW says (a
    query's own order is none: two evaluations may differ), or in the query's where it is
    ORDERED (sort_desc, topk(1, ...))."""
    if "`" in query:
        raise MacroError(f"a query holds no backquote: {query!r}")
    by = (by,) if isinstance(by, str) else tuple(by)
    places = len(re.findall(r"%(?:[qs]|\.0f)", query.replace("%%", "")))
    if places != len(by):
        raise MacroError(f"{places} placeholders for {len(by)} labels in by: {query!r}")
    keys = [] if ordered else list(dict.fromkeys((*first, *_keys(row))))
    for key in keys:
        if key in PLACED:
            query, by = placed(query, key), by * 2
    source = f"query `{query}`"
    if by:
        source = (
            f"printf `{query}` "
            + " ".join("$value" if name == "value" else f"$labels.{name}" for name in by)
            + " | query"
        )
    items = _sorted(".", keys)
    each = _text(row, "$s.Value", lambda name: f"$s.Labels.{name}")
    return (
        f"{lead}: {{{{ with {source} }}}}{{{{ range $i, $s := {items} }}}}{{{{ if $i }}}}, {{{{ end }}}}"
        f"{each}{{{{ end }}}}{{{{ else }}}}{none}{{{{ end }}}}."
    )


def items_on(lead, selector, item, on, by=(), limit=15, cut=160):
    """LEAD: each value of label ITEM among the series of SELECTOR (a metric with its
    matchers), in order, with the values of label ON each has ("ITEM on A, B"); at most
    LIMIT, each cut to CUT characters, and the rest counted, never left out unsaid: one
    alert across the hosts that names every item and where it is."""
    if "`" in selector or not selector.endswith("}"):
        raise MacroError(f"a selector ends in its matchers and holds no backquote: {selector!r}")
    by = (by,) if isinstance(by, str) else tuple(by)
    places = len(re.findall(r"%[qs]", selector.replace("%%", "")))
    if places != len(by):
        raise MacroError(f"{places} placeholders for {len(by)} labels in by: {selector!r}")
    labels = " ".join(f"$labels.{name}" for name in by)
    items = f"printf `count by ({item}) ({selector})` {labels} | query"
    asked, given = f"count by ({on}) ({selector[:-1]}, {item}=%q}})", f"{labels} $s.Labels.{item}"
    if on in PLACED:
        asked, given = placed(asked, on), f"{given} {given}"
    where = f"printf `{asked}` {given} | query"
    rest = f"printf `count(count by ({item}) ({selector})) - {int(limit)} > 0` {labels} | query"
    return (
        f'{lead}: {{{{ with {items} }}}}{{{{ range $i, $s := sortByLabel "{item}" . }}}}{{{{ if lt $i {int(limit)} }}}}'
        f"{{{{ if $i }}}}; {{{{ end }}}}"
        f'{{{{ reReplaceAll "^(.{{{int(cut)}}}).+$" "${{1}} (cut)" $s.Labels.{item} }}}} on '
        f"{{{{ range $j, $w := {_sorted(where, (on,))} }}}}{{{{ if $j }}}}, {{{{ end }}}}{{{{ $w.Labels.{on} }}}}{{{{ end }}}}"
        f"{{{{ end }}}}{{{{ end }}}}{{{{ else }}}}{NO_DATA}{{{{ end }}}}."
        f'{{{{ with {rest} }}}} And {{{{ printf "%.0f" (. | first | value) }}}} more.{{{{ end }}}}'
    )


def units(pattern, host="host"):
    """The state of the host's systemd services whose name matches PATTERN (a regex
    without the .service); HOST=None looks on every host."""
    if host is None:
        return rows("Services", f'node_systemd_unit_state{{name=~"({pattern})[.]service"}} == 1',
                    "{name} on {host} {state}")  # fmt: skip
    return rows("Services", f'node_systemd_unit_state{{host=%q, name=~"({pattern})[.]service"}} == 1',
                "{name} {state}", by=host)  # fmt: skip


def booted(host="host"):
    """How long the host has been up: a boot empties what a collector had written."""
    return rows("Host up for", "time() - node_boot_time_seconds{host=%q}", "{value:duration}", by=host)


def stale(unit, timestamp=None):
    """A collector that stopped: when it last succeeded (the alert's value is its age,
    unless TIMESTAMP names the series), its units and the host's uptime."""
    last = fact("Last success {value:duration} ago")
    if timestamp:
        last = rows("Last success", f"time() - {timestamp}{{host=%q}}", "{value:duration} ago", by="host")
    return " ".join((last, units(unit), booted()))


def never(unit):
    """A collector that never reported: its units and the host's uptime."""
    return " ".join((units(unit), booted()))


def slurm_node(host="host"):
    """The node's state in Slurm."""
    return rows("Slurm state", "slurm_node_state{node=%q} == 1", "{state}", by=host)


def node_jobs(host="host"):
    """The jobs holding the node's GPUs, by their QoS as every list has a node's jobs."""
    return rows("Jobs holding its GPUs", "count by (user, job_id, qos) (max by (gpu, user, job_id, qos) (slurm_gpu_allocated{node=%q}))",
                "{user} job {job_id} ({value} GPUs)", by=host, none="none", first=("qos",))  # fmt: skip


def gpu_holder():
    """The job holding the GPU an alert of DCGM's names (its gpu label is NVML's index;
    Slurm's device joins through host_gpu:dcgm_slurm_device:info)."""
    return rows("Held by", "host_device:slurm_gpu_allocated:max{host=%q} and on (host, device) "
                "host_gpu:dcgm_slurm_device:info{host=%q, gpu=%q}", "{user} job {job_id}",
                by=("host", "host", "gpu"), none="no job")  # fmt: skip


def gpu_last_holder():
    """The last job that held the GPU an alert names by Slurm's device, within 6 hours."""
    return rows("Last held by", "topk(1, max_over_time(timestamp("
                "host_device:slurm_gpu_allocated:max{host=%q, device=%q})[6h:1m]))",
                "{user} job {job_id} until {value:time}", by=("host", "device"), none="no job in 6h", ordered=True)  # fmt: skip


def gpu_state():
    """What the GPU an alert names by Slurm's device does now."""
    return " ".join((
        rows("Memory in use", "host_device:dcgm_fb_used_bytes:max{host=%q, device=%q}", "{value:bytes}",
             by=("host", "device")),
        rows("Power", "host_device:dcgm_power_watts:max{host=%q, device=%q}", "{value:count} W",
             by=("host", "device")),
    ))  # fmt: skip


def gpu_outside():
    """The processes on the GPU an alert names by Slurm's device that are in no job
    (roles/host_evidence): whose, which command, how much GPU memory."""
    return rows("Processes in no job", "host_evidence_gpu_process_bytes{host=%q, device=%q}",
                "{user} {process} {value:bytes}", by=("host", "device"), none="none")  # fmt: skip


def memory_users(host="host"):
    """Who holds the host's memory: the three largest, each person's logins and jobs
    together (roles/host_evidence: what the kernel cannot drop)."""
    return rows("Most memory held", "sort_desc(topk(3, sum by (user) (host_evidence_user_memory_bytes{host=%q})))",
                "{user} {value:bytes}", by=host, ordered=True)  # fmt: skip


def unit_result():
    """Why the unit an alert names failed, as systemd says it (roles/host_evidence)."""
    return rows("Result", "host_evidence_unit_failed_info{host=%q, name=%q}", "{detail}", by=("host", "name"))


def gpu_temperatures():
    """Every GPU's temperature on the node: one hot card or all of them."""
    return rows("GPU temperatures on the node", "max by (gpu) (DCGM_FI_DEV_GPU_TEMP_CELSIUS{host=%q})",
                "{gpu}: {value} °C", by="host")  # fmt: skip


def disk_free(filesystem="mountpoint"):
    return rows("Bytes free", "node_filesystem_avail_bytes{host=%q, mountpoint=%q}", "{value:bytes}",
                by=("host", filesystem))  # fmt: skip


def disk_growth(filesystem="mountpoint"):
    return rows("Used more in the last hour", "-delta(node_filesystem_avail_bytes{host=%q, mountpoint=%q}[1h])",
                "{value:bytes}", by=("host", filesystem))  # fmt: skip


def disk_users(filesystem="mountpoint"):
    """The largest users of a filesystem whose users are counted (roles/disk_quota)."""
    return rows("Largest users", "sort_desc(topk(5, disk_quota_used_bytes{host=%q, filesystem=%q}))",
                "{user} {value:bytes}", by=("host", filesystem), ordered=True)  # fmt: skip


def inode_users(filesystem="mountpoint"):
    return rows("Most files", "sort_desc(topk(5, disk_quota_used_inodes{host=%q, filesystem=%q}))",
                "{user} {value:si}", by=("host", filesystem), ordered=True)  # fmt: skip


# A shared filesystem's, once across its hosts (rules host.yml shared-filesystems): by its
# device and mount point, no host.
SHARED = ("device", "mountpoint")


def shared_free():
    return rows("Bytes free", "mount:shared_avail_bytes:min{device=%q, mountpoint=%q}", "{value:bytes}",
                by=SHARED)  # fmt: skip


def shared_growth():
    return rows("Used more in the last hour", "-delta(mount:shared_avail_bytes:min{device=%q, mountpoint=%q}[1h])",
                "{value:bytes}", by=SHARED)  # fmt: skip


def shared_inodes():
    return rows(
        "Inodes left", "mount:shared_files_free:min{device=%q, mountpoint=%q}", "{value:si}", by=SHARED
    )


def shared_hosts():
    return rows("Hosts mounting it", "mount:shared_hosts:count{device=%q, mountpoint=%q}", "{value:count}",
                by=SHARED)  # fmt: skip


def shared_users():
    """The largest users of a shared filesystem whose users are counted (roles/disk_quota),
    each by their largest count on any host."""
    return rows("Largest users", "sort_desc(topk(5, max by (user) (disk_quota_used_bytes{filesystem=%q})))",
                "{user} {value:bytes}", by="mountpoint", ordered=True)  # fmt: skip


def shared_inode_users():
    return rows("Most files", "sort_desc(topk(5, max by (user) (disk_quota_used_inodes{filesystem=%q})))",
                "{user} {value:si}", by="mountpoint", ordered=True)  # fmt: skip


def siblings(alert, row, by="host"):
    """The same alert's other instances for the same BY label: one item or many."""
    return rows("Also there now", f'ALERTS{{alertname="{alert}", {by}=%q}}', row, by=by)


def spread(alert, by="host"):
    """How many of the same alert each BY label has: one host's or everyone's."""
    return rows(f"Every {by} with it", f'count by ({by}) (ALERTS{{alertname="{alert}"}})',
                f"{{{by}}} {{value}}")  # fmt: skip


def raid_drives():
    """The controller's virtual drives and every drive that is not online."""
    return " ".join((
        rows("Virtual drives", "raid_vd_info{host=%q, controller=%q}",
             "{vd} {device} {type} {state}, set {configured_write}, writes {write}",
             by=("host", "controller")),
        rows("Drives not online", 'raid_pd_info{host=%q, controller=%q, state!~"Onln|UGood|GHS|DHS|JBOD"}',
             "{slot} {state} ({model})", by=("host", "controller"), none="none"),
        rows("Rebuilding", "raid_pd_rebuilding{host=%q, controller=%q} == 1", "{slot}",
             by=("host", "controller"), none="none"),
    ))  # fmt: skip


def disk_health():
    """What the alert's disk says of itself, and how much it has been given to write."""
    disk = "{host=%q, device=%q}"
    by = ("host", "device")
    return " ".join((
        rows("Its own verdict", f"disk_health_passed{disk} == 0", "failing", by=by, none="sound"),
        rows("Rated life used", f"disk_health_wear_ratio{disk}", "{value:percent}", by=by, none="not reported"),
        rows("Reserve left", f"disk_health_spare_ratio{disk}", "{value:percent}", by=by, none="not reported"),
        rows("Read errors", f"disk_health_media_errors{disk}", "{value}", by=by, none="not reported"),
        rows("Bad sectors", f"disk_health_bad_sectors{disk} > 0", "{state} {value}", by=by, none="none"),
        rows("Written", f"disk_health_written_bytes{disk}", "{value:bytes}", by=by, none="not reported"),
    ))  # fmt: skip


def bmc_sensors():
    """The BMC sensors of the host that are not ok."""
    return rows("Sensors not ok", "host_sensor:bmc_state{host=%q} > 0", "{name}", by="host", none="none")


def io_load():
    """Who loads the disk behind the alert's mount: the three largest shares of its disk
    time (user_mount:disk_share:ratio5m, rules io-usage.yml) with each person's bytes a
    second and largest jobs or their login, whether any is at the I/O rule's share, how
    busy the disk is and the server's dirty page cache. The one evidence with a list
    inside a list (a person's jobs), so it is written out here."""
    return (
        '{{ $m := $labels.mountpoint -}} {{ with printf "sort_desc(topk(3, user_mount:disk_share:ratio5m{mountpoint=%q}))" $m | query -}} Largest shares of the disk time behind {{ $m }} over 5 minutes: {{- range $i, $e := . }}{{ if $i }};{{ end }} {{ $u := $e.Labels.user }}{{ $u }} {{ $e.Value | humanizePercentage }} '
        '{{- range printf "user_direction:io_bytes:rate5m{user=%q}" $u | query | sortByLabel "direction" }}, {{ .Labels.direction }} {{ .Value | humanize1024 }}B/s{{ end }} '
        '{{- range printf "sort_desc(topk(3, sum by (job_id, host) (job_mount:disk_seconds:rate5m{mountpoint=%q, user=%q})))" $m $u | query }}, job {{ .Labels.job_id }} on {{ .Labels.host }}{{ end }} '
        '{{- range printf "user_source_mount:disk_seconds:rate5m{mountpoint=%q, user=%q, source=\\"login\\"} > 0" $m $u | query }}, login{{ end }} '
        '{{- end }}. {{- if printf "user_mount:disk_share:ratio5m{mountpoint=%q} >= scalar(max(deepops_io_heavy_share))" $m | query }}{{ else }} None is at the I/O rule\'s share{{ range query "max(deepops_io_heavy_share)" }} ({{ .Value | humanizePercentage }}){{ end }}.{{ end }} '
        '{{- else -}} No share of the disk time behind {{ $m }} is recorded. {{- end }} '
        '{{- range printf "mount:disk_busy:ratio5m{mountpoint=%q}" $m | query }} Its disk is {{ .Value | humanizePercentage }} busy.{{ end }} '
        '{{- range printf "mount:server_dirty_bytes:max{mountpoint=%q}" $m | query }} Its server holds {{ .Value | humanize1024 }}B of dirty page cache.{{ end }}'
    )  # fmt: skip


def io_services():
    """The host's own work on the disk behind the alert's mount: the three system services
    with the most I/Os there (roles/io_usage), which no person's share holds."""
    disk = "* on (host, device) group_left (mountpoint) host_device:io_model_mount:info{mountpoint=%q}"
    ios = (f"rate(io_usage_service_read_ios_total[5m]) {disk} "
           f"+ on (host, service, device) rate(io_usage_service_written_ios_total[5m]) {disk}")  # fmt: skip
    return rows("System services on it", f"sort_desc(topk(3, sum by (service) ({ios}) >= 1))",
                "{service} {value:count} I/Os a second", by=("mountpoint", "mountpoint"), none="none", ordered=True)  # fmt: skip


def journal_wait():
    """What the server of the alert's mount waited on in the 10 minutes before the alert
    fires (the alert's mean and wait outlast the event that caused it), the largest of each
    (roles/host_evidence): its filesystem's journal thread, behind which every write
    waits, the tasks asleep inside an open transaction while it waited for one, and its NFS server threads in uninterruptible sleep. The collector looks a
    few times a minute, so a short wait may be missed: none found is said as that."""
    return " ".join((
        rows("Its server's journal waited on", "max by (waits_on) (max_over_time(host_evidence_journal_wait_ratio{mountpoint=%q}[10m])) > 0",
             "{waits_on} in {value:percent} of the looks", by="mountpoint", none="nothing found"),
        rows("Held open by",
             "sort_desc(topk(3, max by (user, process) (max_over_time(host_evidence_journal_holder_ratio[10m]) * on (host) group_left () "
             "max by (host) (host_device:io_model_mount:info{mountpoint=%q}))))",
             "{user} {process} in {value:percent} of the looks", by="mountpoint", none="none found", ordered=True),
        rows("NFS server threads blocked",
             "sum by (waits_on) (max_over_time(host_evidence_nfsd_blocked[10m]) * on (host) group_left () "
             "max by (host) (host_device:io_model_mount:info{mountpoint=%q})) > 0",
             "{value:count} on {waits_on}", by="mountpoint", none="none found"),
    ))  # fmt: skip


def pending_updates():
    return rows("Pending packages", "os_updates_pending_packages{host=%q}", "{kind} {value}",
                by="host")  # fmt: skip


FRAGMENTS = {f.__name__: f for f in (
    fact, rows, items_on, units, booted, stale, never, slurm_node, node_jobs, gpu_holder, gpu_last_holder,
    gpu_state, gpu_outside, memory_users, unit_result, gpu_temperatures, disk_free, disk_growth, disk_users, inode_users, siblings, spread,
    shared_free, shared_growth, shared_inodes, shared_hosts, shared_users, shared_inode_users,
    disk_health, raid_drives, bmc_sensors, pending_updates, io_load, io_services, journal_wait,
)}  # fmt: skip


def _dashboard(uid, **variables):
    """The path of dashboard UID under Grafana's root, each of its VARIABLES
    ({variable: the alert's label}) set where the alert has that label. It ends in `?`
    or `&`, for the time range the notice adds."""
    return f"d/{uid}?" + "".join(
        f"{{{{ with $labels.{label} }}}}var-{name}={{{{ . | urlquery }}}}&{{{{ end }}}}"
        for name, label in variables.items()
    )


def hosts(host="host"):
    """Node details, on the alert's host."""
    return _dashboard("node-exporter-hosts", nodename=host)


def gpus(host="host"):
    """GPU node, on the alert's host."""
    return _dashboard("gpu-nodes", hostname=host)


def storage():
    """Storage I/O: NFS and disks, or Disks on a cluster without NFS (grafana_dashboard_forms)."""
    return _dashboard("storage-io")


def filesystems():
    """Shared filesystems."""
    return _dashboard("shared-filesystems")


def person(user="user"):
    """Storage by person, on the alert's user."""
    return _dashboard("storage-person", user=user)


def allocation(user="user"):
    """GPU allocation, on the alert's user where it has one."""
    return _dashboard("slurm-gpu-allocation", user=user)


def scheduler():
    """Slurm scheduler."""
    return _dashboard("slurm-scheduler")


def none():
    """No dashboard for this alert."""
    return None


DASHBOARD_FRAGMENTS = {
    f.__name__: f for f in (hosts, gpus, storage, filesystems, person, allocation, scheduler, none)
}


def _literal(node):
    try:
        return ast.literal_eval(node)
    except ValueError:
        raise MacroError("arguments are literals (strings, tuples of strings)") from None


def _calls(macro, fragments):
    """The results of MACRO's calls of FRAGMENTS, separated by `;`."""
    try:
        body = ast.parse(macro.strip()).body
    except SyntaxError as e:
        raise MacroError(f"not a list of calls: {e.msg}") from None
    parts = []
    for stmt in body:
        call = getattr(stmt, "value", None)
        if (
            not isinstance(stmt, ast.Expr)
            or not isinstance(call, ast.Call)
            or not isinstance(call.func, ast.Name)
        ):
            raise MacroError("each part is a call of a fragment")
        if call.func.id not in fragments:
            raise MacroError(f"unknown fragment {call.func.id}(); one of {sorted(fragments)}")
        try:
            parts.append(
                fragments[call.func.id](
                    *[_literal(a) for a in call.args], **{k.arg: _literal(k.value) for k in call.keywords}
                )
            )
        except TypeError as e:
            raise MacroError(str(e)) from None
    if not parts:
        raise MacroError("no fragment")
    return parts


def expand(macro):
    """The evidence template of MACRO, its fragment calls separated by `;`."""
    return " ".join(_calls(macro, FRAGMENTS))


def dashboard(macro):
    """The dashboard path template of MACRO (one call of a dashboard fragment), None
    for none() and for no macro."""
    if macro is None:
        return None
    parts = _calls(macro, DASHBOARD_FRAGMENTS)
    if len(parts) != 1:
        raise MacroError("a dashboard is one call")
    return parts[0]


# A string constant of a template: raw (backquotes) or quoted.
_STRING = r'(?:`([^`]*)`|"((?:[^"\\]|\\.)*)")'
# A query of a template: the string `query` takes, or the format a printf pipes to it.
_QUERY = re.compile(rf"query {_STRING}|printf {_STRING}[^{{}}]*\| query")


def queries(template):
    """Every PromQL query of TEMPLATE, its placeholders filled with a sample value."""
    out = []
    for groups in _QUERY.findall(template):
        raw, quoted = groups[0] or groups[2], groups[1] or groups[3]
        q = raw or json.loads(f'"{quoted}"')
        out.append(q.replace("%%", "%").replace("%q", '"x"').replace("%s", "x").replace("%.0f", "0"))
    return out


def render(text, name="rules"):
    """TEXT (a rule file, NAME its path) with every evidence annotation written from its
    macro, and under it the alert's dashboard: the one a `# dashboard:` line above the
    macro names, else its file's (DASHBOARDS)."""
    lines, out, i = text.split("\n"), [], 0
    file, own = Path(name).name, None  # own: the alert's `# dashboard:` macro, when it has one
    names = False  # whether what is written above the evidence names a person
    while i < len(lines):
        if re.match(r"^\s*- (alert|record):", lines[i]):
            own, names = None, False
        names = names or "$labels.user" in lines[i]
        d = DASHBOARD_MACRO.match(lines[i])
        if d:
            own = (d.group(2),)
        m = MACRO.match(lines[i])
        if not m:
            if re.match(r"^\s*(evidence|dashboard):", lines[i]):
                raise MacroError(
                    f"{name}:{i + 1}: an annotation written by hand; it comes from the `# evidence:` line"
                )
            out.append(lines[i])
            i += 1
            continue
        indent, macro, start = m.group(1), [m.group(2)], i
        out.append(lines[i])
        i += 1
        more = re.compile(rf"^{re.escape(indent)}#\s{{3,}}(\S.*)$")
        while i < len(lines) and more.match(lines[i]):
            macro.append(more.match(lines[i]).group(1))
            out.append(lines[i])
            i += 1
        try:
            template = expand(" ".join(macro))
            if not own and file not in DASHBOARDS:
                raise MacroError(f"no dashboard is set for {file} (DASHBOARDS)")
            link = dashboard(own[0] if own else DASHBOARDS[file])
        except MacroError as e:
            raise MacroError(f"{name}:{start + 1}: {e}") from None
        if names and TEAMS.format(x="$labels.user") not in template:
            template += THEIR_TEAMS
        out.append(f"{indent}evidence: {json.dumps(template)}")
        if link:
            out.append(f"{indent}dashboard: {json.dumps(link)}")
        while i < len(lines) and re.match(rf"^{re.escape(indent)}(evidence|dashboard):", lines[i]):
            i += 1
    return "\n".join(out)


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument(
        "--check", action="store_true", help="report a stale file and exit 1, writing nothing"
    )
    check = parser.parse_args(argv).check
    stale_files = []
    for path in repo_files.tracked(f"{RULES}/*.yml"):
        text = path.read_text()
        try:
            new = render(text, f"{RULES}/{path.name}")
        except MacroError as e:
            print(e, file=sys.stderr)
            return 1
        if new != text:
            stale_files.append(f"{RULES}/{path.name}")
            if not check:
                path.write_text(new)
    if check and stale_files:
        print("evidence annotations are not what their `# evidence:` lines say; run "
              "scripts/deepops/alert_evidence.py:\n  " + "\n  ".join(stale_files), file=sys.stderr)  # fmt: skip
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
