"""No metric label carries a command line or a path under a home directory.

Every series the collectors of this repository write is readable by every user:
Prometheus and node_exporter answer anyone on the cluster networks, and users' tools read
them by design. A label value is where a collector puts text it read on a host, so each
label name a writer emits (scripts/deepops/metric_labels.py) is listed here with what it
carries. A name that can hold a path, a program or free text is reviewed per writer:
why its value is no command line and no path under a home directory. A new label, a
reviewed name in another writer, or a labels argument the scanner cannot read fails
until it is listed; an entry nothing emits any more fails too.
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("metric_labels", ROOT / "scripts/deepops/metric_labels.py")
labels = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(labels)

CT = "roles/cluster_tools_lib/files/cluster_tools/"

# Names that can hold a path, a program, a command or free text: never plain, always
# reviewed per writer.
FREE = {
    "args", "argv", "cgroup", "cmd", "cmdline", "comm", "command", "comment", "cwd", "destination", "detail",
    "dir", "directory", "exe", "file", "filename", "folder", "item", "matchers", "mount", "mountpoint", "name",
    "path", "playbook", "process", "program", "reason", "source",
}  # fmt: skip

# Label names that carry an identifier, a number or a word of a fixed set.
PLAIN = {
    "protocol": "how a disk is spoken to: ATA, NVMe or SCSI",
    "serial": "a disk's serial number, which names the one to replace",
    "client": "a host the log server files lines of: its connection's name, or its address",
    "traced": "yes or no",
    "account": "a Slurm account",
    "teams": "the Slurm accounts whose GPU quota a person counts against",
    "address": "an IP address (a listener, a neighbour)",
    "alertname": "an alert rule's name",
    "allowed": "true or false",
    "app": "a Slack app's file name its role declares (cluster_bot, grafana_sign_in)",
    "channel_role": "a Slack channel's role in the configuration",
    "class": "a fixed class word",
    "client_host": "an inventory host that is an NFS client, or its address",
    "clock": "whether a clock is trusted",
    "component": "a component name from the component map",
    "mark": "a fingerprint of a program's code as it was judged, hex (rust/tools/judged.py)",
    "digest": "a fingerprint of a system's installed packages, hex (os-updates-metrics --digest)",
    "configured_write": "a RAID write policy word",
    "controller": "a RAID controller index",
    "created_by": "the login that created an Alertmanager silence",
    "device": "a block or GPU device name (sda, nvidia0)",
    "event": "a hardware event of the host's BMC (its sensor and what it reported)",
    "dg": "a RAID disk group number",
    "direction": "read or write",
    "drained": "a node state word",
    "drive": "a RAID drive slot",
    "ends": "a date",
    "exposed": "true or false",
    "step": "a step of the user-path suite (scripts/validation/validate_user_paths.py)",
    "fstype": "a filesystem type of the configuration's fixed set (nfs, nfs4, gpfs, lustre)",
    "filesystem": "a configured filesystem's mount point (/home): the filesystem, never a path in it",
    "firmware": "a firmware version",
    "for_host": "an inventory host",
    "peer": "another inventory host the same service runs on",
    "gpu": "a GPU index",
    "gpu_type": "a GPU type of the Slurm configuration",
    "held": "whether a quota is held",
    "id": "an Alertmanager silence id",
    "image": "a node image's name in Warewulf",
    "io": "a RAID I/O policy word",
    "job_id": "a Slurm job id",
    "kind": "a fixed kind word",
    "login": "a login name",
    "media": "a drive media type",
    "mode": "a fixed mode word",
    "model": "a hardware model",
    "node": "a node name",
    "operation": "a RAID operation word",
    "owner": "a login or project owning a quota; person or system for whose a process is",
    "package": "a Debian package name",
    "part": "a fixed part word",
    "op": "a VFS operation word of a fixed set (read, write, open, getattr, readdir, ...)",
    "partition": "a Slurm partition",
    "per": "a fixed unit word",
    "phase": "a maintenance phase word",
    "platform": "a platform of deepops' table (roles/platforms: ubuntu24.04)",
    "pinned": "the first 12 hex digits of a pinned SHA-256",
    "place": "a Slack place word",
    "port": "a port number",
    "problem": "a fixed problem word",
    "project": "a project (shared space) name",
    "project_id": "a quota project id",
    "proto": "tcp or udp",
    "qos": "a Slurm QoS",
    "published": "the first 12 hex digits of a published file's SHA-256",
    "read": "a RAID read policy word",
    "result": "a fixed result word",
    "rhost": "the remote address of a login",
    "round": "a fixed cluster bot round name",
    "run": "a fixed usage report run name (hourly, weekly, disk, io, ssh, alerts)",
    "scope": "a Slack API scope, or the kind of a cgroup's source (job, login, system, other)",
    "scratch_host": "an inventory host",
    "sender": "a fixed sender word",
    "service": "a PAM service name",
    "setting": "a power setting name",
    "slice": "a top-level systemd slice (system.slice, user.slice)",
    "slot": "a drive slot number",
    "state": "a fixed state word",
    "status": "a fixed status word",
    "store": "a container store name of the configuration",
    "tests": "a DCGM diagnostic level",
    "tty": "a terminal name (pts/N)",
    "type": "a RAID type word",
    "until": "a date",
    "target": "an inventory host (whose BMC answers, or that the cluster bot asks)",
    "user": "a login name",
    "repo": "a package repository's name in the site's mirror (package_mirror_repos)",
    "rule": "the id of a rule of cluster_tools.rules (tunnel, gpu-outside-job, process-outside-job)",
    "vd": "a RAID virtual drive number",
    "version": "a package or component version",
    "waits_on": "a fixed word for the kernel function waited on",
    "window": "a maintenance window name",
    "work": "a fixed work word",
    "write": "a RAID write policy word",
    "what": "a fixed word or a few: cpu or memory, or what people cannot use when a step of the user-path suite fails",
    "policy": "current or earlier: which submit policy sized the job",
}

# (writer, label): why the value is no command line and no path under a home directory.
REVIEWED = {
    (
        "roles/cluster_tools_lib/files/side.py",
        "by",
    ): "who holds a program back on the Python: person, config or failure",
    ("roles/cluster_tools_lib/files/side.py", "kept"): "yes or no",
    ("roles/cluster_tools_lib/files/side.py", "program"): "a program of the cluster_tools package",
    ("roles/cluster_tools_lib/files/side.py", "name"): "the systemd unit of such a program",
    ("roles/cluster_tools_lib/files/side.py", "side"): "python or rust",
    (
        "roles/cluster_tools_lib/files/side.py",
        "verdict",
    ): "a fixed word: whose fault a failure is (waits, rust, both)",
    ("rust/tools/shadow_watch.py", "program"): "a program of the cluster_tools package",
    ("rust/tools/shadow_watch.py", "verdict"): "a fixed word: what a shadow said (same, moved, differs)",
    ("roles/shared_data_watch/files/shared-data-watch.py", "entry"): (
        "a shared data entry, kind/name: a directory under the shared root, escaped as the format asks"
    ),
    (CT + "energy_ledger.py", "figure"): "a fixed word: one of the ledger's figures",
    (CT + "energy_ledger.py", "lab"): "a lab as the roster names it, or a Slurm account",
    (CT + "host_evidence.py", "family"): "an nftables table's family in a ruleset deepops wrote (inet, arp)",
    (CT + "host_evidence.py", "server"): "a name server's address, as /etc/resolv.conf names it",
    (CT + "host_evidence.py", "table"): "an nftables table's name in a ruleset deepops wrote",
    ("roles/cluster_bot/files/cluster_bot/unanswered.py", "name"): (
        "what Slack names a request the bot did not answer as asked: the app's slash command, an action, form "
        "or shortcut ID of the bot's own messages, an event type; never text a person typed, cut to 64 characters"
    ),
    (
        CT + "metrics.py",
        "name",
    ): "a QoS, account or cluster of Slurm's accounting, as an administrator named it",
    (CT + "pin_watch.py", "name"): (
        "a pinned download's declaration name, refused unless lowercase letters, digits and underscores "
        "(pin_watch.NAME)"
    ),
    ("roles/break_glass/templates/break-glass-session.j2", "how"): (
        "how a last-resort session was let in: sshd's method, the login whose sudo opened it, or the comment of "
        "an administrator's key in the site config; quotes, backslashes and line breaks removed"
    ),
    (CT + "alert_acknowledged.py", "matchers"): "the label matchers of an acknowledgement in the site config",
    (CT + "alert_acknowledged.py", "reason"): "the reason an administrator wrote in the site config",
    (CT + "alert_acknowledged.py", "comment"): "the comment of a silence administrators set in Alertmanager",
    (CT + "container_gc.py", "reason"): "a fixed reason word (unused, full)",
    (CT + "metrics.py", "reason"): (
        "why a node is down or drained, as an administrator or a health check wrote it in Slurm; "
        "sinfo shows every user the same"
    ),
    (CT + "egress_metrics.py", "process"): (
        "a socket owner's comm (/proc/PID/comm, 15 bytes, the program name without arguments) or a "
        "tunnel program name of the configuration; never argv, which the collector reads only to match"
    ),
    (CT + "forbidden.py", "process"): (
        "what its producer ended, as that producer names it: a comm, a tunnel program name of the "
        "configuration or a container's name; never argv"
    ),
    (CT + "egress_metrics.py", "reason"): "a fixed word of the egress rule that counted the packet",
    (CT + "host_drift.py", "item"): (
        "a host's hand change for administrators: a path under /etc, a unit, a package, or (hand_apt) "
        '"DATE TIME LOGIN: COMMAND" of an apt run no tool pattern matches; apt writes the same line '
        "to /var/log/apt/history.log, which the host already lets every user read (0644), and only "
        "administrators run apt"
    ),
    (CT + "host_evidence.py", "detail"): "a unit's result word and exit code or signal",
    (
        CT + "host_evidence.py",
        "mountpoint",
    ): "where the block device of a journal thread (jbd2) is mounted: a local disk root mounted",
    (CT + "host_evidence.py", "name"): "a failed system unit's name (system manager units only)",
    (
        CT + "host_evidence.py",
        "process",
    ): "a GPU process's comm outside jobs (the program name, 15 bytes, no arguments)",
    (CT + "host_evidence.py", "source"): "login or job",
    (
        CT + "login_leftovers.py",
        "process",
    ): "a login node process's comm (the program name, 15 bytes, no arguments)",
    (
        CT + "login_load.py",
        "process",
    ): "a login node process's comm (the program name, 15 bytes, no arguments)",
    (CT + "io_fairness.py", "mount"): "a mount of the io_fairness configuration",
    (CT + "fs_usage.py", "cgroup"): (
        "a Slurm job's cgroup key, a system service's unit name, or a cgroup of the tree's first levels "
        "outside user.slice; empty for a person's logins (no session or user path)"
    ),
    (CT + "fs_usage.py", "mountpoint"): "a watched filesystem's mount point, from the host's mountinfo",
    (CT + "io_usage.py", "cgroup"): "a Slurm job's cgroup path under the Slurm slice (job id, no user path)",
    (CT + "io_usage.py", "filesystem"): "a Storage Scale filesystem's device name, as mmpmon names it",
    (CT + "io_usage.py", "mountpoint"): "a measured mount of the configuration",
    (CT + "ldap_backup.py", "destination"): "a backup destination directory of the configuration",
    (CT + "ldap_replication.py", "peer"): "a directory server's name, of the configuration",
    (CT + "nfsd_usage.py", "mountpoint"): "a measured mount of the configuration",
    (CT + "slurm_backup.py", "destination"): "a backup destination directory of the configuration",
    (
        CT + "tmpfiles_age.py",
        "path",
    ): "the directory of an age rule in deepops' own /etc/tmpfiles.d/deepops-*.conf",
    ("roles/nfs/tasks/server.yml", "path"): "an NFS export of the configuration",
    ("roles/nfs/tasks/server.yml", "mountpoint"): "the filesystem an NFS export lives on",
    (
        "roles/nfs_client/files/nfs-client-retry",
        "mountpoint",
    ): "an NFS mount point of /etc/fstab, from the configuration",
    ("roles/node_user_policy/tasks/main.yml", "name"): "user@UID.service of a lingering user",
    ("roles/os_updates/files/os-updates-metrics", "source"): "a package archive (suite) name",
    ("roles/os_updates/files/os-updates-metrics", "vendor"): "who built a package, as it says",
    ("roles/people/tasks/purge_metric.yml", "path"): (
        "the home or scratch directory of a person whose purge is due, from a configured template "
        "with {login}: the directory itself, no path in it, and the login is a label beside it"
    ),
    ("roles/prometheus/tasks/present.yml", "mountpoint"): "an NFS mount point of the configuration",
    ("roles/warewulf/files/warewulf-image-metrics", "source"): "a component's source digest",
    (
        "roles/warewulf/files/warewulf-image-metrics",
        "security",
    ): "yes or no: whether an update fixes a security hole",
    ("scripts/deepops/component_expected.py", "playbook"): "a playbook of this repository",
    ("scripts/deepops/component_expected.py", "reason"): "a fixed reason word",
    ("roles/cluster_bot/files/cluster_bot/rounds.py", "reason"): "one of the bot's fixed reasons a host "
    "keeps it out (cluster_bot.remote, those with a fix), any other failure as one phrase",
    ("scripts/deepops/component_expected.py", "source"): "a component's source digest",
}

# (writer, label) that carry a path under a home directory: kept until the owner decides
# (the folder detail of `usage storage`, the disk report and the storage dashboard).
PENDING = {
    (CT + "cleanup.py", "path"): (
        "disk_folder_* and disk_cleanup_candidate_*: each person's largest and long-unused folders "
        "on a measured filesystem (/home/LOGIN/DIR), shown to that person by `usage storage`, the "
        "weekly disk report and the storage dashboard"
    ),
}

# (writer, labels argument the scanner cannot read): the label names it carries, read by hand.
BY_HAND = {
    (CT + "neighbour_metrics.py", "labels"): {
        "interface",
        "address",
        "mac",
        "declared_mac",
        "network_interface",
    },
    (CT + "rolling_updates.py", "state['failed']"): {"node", "reason"},
    # A source's labels (fs_usage.LABELS less mountpoint and fstype).
    (CT + "fs_usage.py", "{k: source.get(k, '') for k in LABELS[:6]}"): {
        "scope",
        "cgroup",
        "job_id",
        "user",
        "account",
        "partition",
    },
    # What a producer ended (forbidden.ended_series), as its producer names it.
    (CT + "forbidden.py", "labels"): {"user", "process", "device", "kind"},
    # The two of slurm_job_submit_policy's tables of GPU counts a node.
    ("roles/prometheus/tasks/present.yml", "{{- label }}"): {"partition", "qos"},
    # PROMISED's labels, each a setting of the site config.
    ("scripts/deepops/component_expected.py", "{k: render(v, values) for k, v in labels.items()}"): {
        "window"
    },
}
# Plain names only BY_HAND writers emit.
PLAIN_BY_HAND = {
    "interface": "a network interface name",
    "mac": "a MAC address",
    "declared_mac": "a MAC address of the inventory",
    "network_interface": "a network interface name",
}
REVIEWED_BY_HAND = {
    (CT + "rolling_updates.py", "reason"): "a fixed word for why a node's update failed",
}


def problems(scan, plain=None, reviewed=None, pending=None, by_hand=None):
    """What SCAN ({writer: (names, unresolved)}) emits that the lists do not say, and the
    entries nothing emits."""
    plain = {**PLAIN, **PLAIN_BY_HAND} if plain is None else plain
    reviewed = {**REVIEWED, **REVIEWED_BY_HAND} if reviewed is None else reviewed
    pending = PENDING if pending is None else pending
    by_hand = BY_HAND if by_hand is None else by_hand
    out, seen, used_by_hand = [], set(), set()
    for writer, (names, unresolved) in sorted(scan.items()):
        names = set(names)
        for argument in sorted(unresolved):
            if (writer, argument) in by_hand:
                used_by_hand.add((writer, argument))
                names |= by_hand[(writer, argument)]
            else:
                out.append(f"{writer}: labels {argument!r} not read; list what it carries in BY_HAND")
        for name in sorted(names):
            if (writer, name) in reviewed or (writer, name) in pending:
                seen.add((writer, name))
            elif name in FREE:
                out.append(
                    f"{writer}: label {name!r} can hold a path or a command line; review it in REVIEWED"
                )
            elif name not in plain:
                out.append(
                    f"{writer}: label {name!r} is not listed; say what it carries in PLAIN or REVIEWED"
                )
    out += [
        f"{w}: {n!r} is listed but not emitted"
        for w, n in sorted(set(reviewed) | set(pending))
        if (w, n) not in seen
    ]
    out += [f"{w}: BY_HAND {a!r} is no unread argument" for w, a in sorted(set(by_hand) - used_by_hand)]
    return out


def scan_text(name, text):
    return {name: labels.labels_of(name, text)}


def fixture(scan, reviewed=None, by_hand=None):
    """problems() of a fixture SCAN against the plain names and only the entries given."""
    return problems(scan, reviewed=reviewed or {}, pending={}, by_hand=by_hand or {})


class Repository(unittest.TestCase):
    def test_every_label_is_listed_and_none_carries_a_command_line(self):
        scan = labels.scan()
        self.assertGreater(len(scan), 30, "the writers were found")
        self.assertEqual(problems(scan), [])

    def test_the_lists_agree(self):
        self.assertFalse(FREE & set(PLAIN) | FREE & set(PLAIN_BY_HAND), "a free-text name is never plain")
        self.assertFalse(set(REVIEWED) & set(PENDING))
        for entry in (*REVIEWED, *PENDING, *REVIEWED_BY_HAND):
            self.assertTrue((ROOT / entry[0]).is_file(), entry)

    def test_the_scan_holds_still(self):
        self.assertEqual(labels.scan(), labels.scan())


class Scanner(unittest.TestCase):
    """The three cases on fixtures: a listed label passes, an unlisted or free-text one is
    refused, and what cannot be read is refused until listed by hand."""

    def test_a_listed_writer_passes(self):
        text = 'from .prom import key\n\ndef f(u):\n    return {key("x_total", user=u): 1}\n'
        self.assertEqual(fixture(scan_text("w.py", text)), [])

    def test_a_writer_importing_prom_on_a_later_line_is_one(self):
        # 2026-12-17: an import reflowed onto two lines hid host_evidence's every label.
        for text in ("from . import (a, b,\n               prom, c)\n", "from . import a, prom\n"):
            self.assertTrue(labels.PROM_IMPORT.search(text), text)
        self.assertFalse(labels.PROM_IMPORT.search("from . import (a,\n  b)\nx = prom\n"))

    def test_a_command_line_label_is_refused(self):
        text = (
            "from .prom import series\n\n"
            "def f(argv, u):\n"
            '    labels = {"user": u, "cmdline": " ".join(argv)}\n'
            '    return series("x", labels, 1)\n'
        )
        self.assertEqual(
            fixture(scan_text("w.py", text)),
            ["w.py: label 'cmdline' can hold a path or a command line; review it in REVIEWED"],
        )
        self.assertEqual(fixture(scan_text("w.py", text), reviewed={("w.py", "cmdline"): "x"}), [])

    def test_an_unlisted_label_is_refused(self):
        text = '#!/bin/sh\nprintf \'# TYPE x gauge\\nx{colour="%s"} 1\\n\' "$c"\n'
        self.assertEqual(
            fixture(scan_text("w.sh", text)),
            ["w.sh: label 'colour' is not listed; say what it carries in PLAIN or REVIEWED"],
        )

    def test_what_cannot_be_read_is_refused(self):
        text = "from . import prom\n\ndef f(rows):\n    return [prom.series('x', r, 1) for r in rows]\n"
        self.assertEqual(
            fixture(scan_text("w.py", text)), ["w.py: labels 'r' not read; list what it carries in BY_HAND"]
        )
        self.assertEqual(fixture(scan_text("w.py", text), by_hand={("w.py", "r"): {"user"}}), [])

    def test_a_stale_entry_is_refused(self):
        self.assertEqual(
            problems({}, reviewed={("w.py", "path"): "x"}, pending={}, by_hand={}),
            ["w.py: 'path' is listed but not emitted"],
        )

    def test_the_forms_writers_use(self):
        cases = {
            # prom.key keywords, **labels from a dict in the function, a local function's dict
            'from . import prom\ndef lab(e):\n    return {"a": e}\ndef f(e):\n    extra = {"b": 1}\n'
            '    extra["c"] = 2\n    return prom.key("x", **lab(e), **extra, d=3)\n': {"a", "b", "c", "d"},
            # a ("name", tuple(sorted(labels.items()))) key and a (labels, value) row
            'from . import prom\ndef f(n):\n    labels = {"name": n}\n'
            '    return {("x", tuple(sorted(labels.items()))): 1, "rows": [({"e": 1}, 2)]}\n': {"name", "e"},
            # a wrapper passing **labels on, called with keywords
            "from .prom import key\ndef series(name, prefix='p_', **labels):\n    return key(prefix + name, **labels)\n"
            "def f(p):\n    return series('x', destination=p)\n": {"destination"},
            # the text format in an f-string and in a Jinja template
            'def f(m):\n    return f\'# TYPE x gauge\\nx{{mountpoint="{m}",kind="k"}} 1\'\n': {
                "mountpoint",
                "kind",
            },
            # the metric's name filled in too (nfsd_usage, warewulf-image-metrics)
            'def f(metric, h, v):\n    return f\'# TYPE {metric} gauge\\n{metric}{{client_host="{h}",user="u"}} {v}\'\n': {
                "client_host",
                "user",
            },
        }
        for text, expected in cases.items():
            with self.subTest(expected=sorted(expected)):
                self.assertEqual(labels.labels_of("w.py", text), (expected, set()))
        jinja = '# TYPE x gauge\n{% for r in rs %}\nx{path="{{ r.path }}",mountpoint="{{ r.m | trim }}"} 1\n{% endfor %}\n'
        self.assertEqual(labels.labels_of("t.yml", jinja), ({"path", "mountpoint"}, set()))
        # a label whose own name the template fills in is not read, and said
        filled = '# TYPE x gauge\nx{ {{- label }}="{{ name }}"} 1\n'
        self.assertEqual(labels.labels_of("t.yml", filled), (set(), {"{{- label }}"}))

    def test_a_reader_is_not_a_writer(self):
        """disk_report's own series(prom, query, labels) reads Prometheus: no labels."""
        text = (
            "from .prom import key as k\ndef series(prom, query, labels, at=None):\n    return {}\n"
            "def f(p):\n    return series(p, 'q', ('a',), at=1), k('x', b=1)\n"
        )
        self.assertEqual(labels.labels_of("w.py", text), ({"b"}, set()))


if __name__ == "__main__":
    unittest.main()
