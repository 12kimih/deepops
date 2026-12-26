"""cluster_tools.status_mail: the verdict from the alerts alone, what each section shows, a
Prometheus that does not answer, and what is sent. Prometheus is a stand-in."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import status_mail as sm  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from cluster_tools.prometheus import Error  # noqa: E402

NOW = 1_797_379_200
SMTP = {
    "host": "smtp.example.org",
    "port": 587,
    "security": "starttls",
    "user": "bot@example.org",
    "password": "p",
}


def config(**kw):
    return {"prometheus": "http://localhost:1", "dir": "/nonexistent", "sender": "", "recipients": ["ops@example.org"],
            "smtp": SMTP, "slurm_nodes": ["n1"], "mounts": ["/"], **kw}  # fmt: skip


def alert(name, severity, summary, state="firing"):
    return {
        "state": state,
        "activeAt": "2026-12-12T00:00:00.5Z",
        "labels": {"alertname": name, "severity": severity},
        "annotations": {"summary": summary},
    }


class Api:
    """Answers by the first key of SERIES the query starts with; a query with none is empty."""

    def __init__(self, alerts=(), series=None, broken=()):
        self.alerts, self.series, self.broken = list(alerts), series or {}, broken

    def get(self, path, **_):
        if "alerts" in self.broken:
            raise Error("no answer")
        return {"data": {"alerts": self.alerts}}

    def query(self, expr, at=None):
        if any(expr.startswith(b) for b in self.broken):
            raise Error("no answer")
        for start, rows in self.series.items():
            if expr.startswith(start):
                return [{"metric": labels, "value": [NOW, str(v)]} for labels, v in rows]
        return []


TIB = 1024**4
SHARED = {"device": "gpfs1", "mountpoint": "/data"}
SERIES = {
    "mount:shared_size_bytes:max": [
        (SHARED, 100 * TIB),
        ({**SHARED, "mountpoint": "/data/bound"}, 100 * TIB),
    ],
    "mount:shared_avail_bytes:min": [(SHARED, 25 * TIB), ({**SHARED, "mountpoint": "/data/bound"}, 25 * TIB)],
    'max by (host) (up{module="node-exporter"})': [
        ({"host": "hub"}, 1),
        ({"host": "n1"}, 1),
        ({"host": "gone"}, 0),
    ],
    "node_boot_time_seconds": [({"host": "hub"}, NOW - 2 * 86400)],
    "host:gpus_expected:max": [({"host": "n1"}, 8)],
    "count by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)": [({"host": "n1"}, 7)],
    "count by (state)": [({"state": "idle"}, 3)],
}


class Model(unittest.TestCase):
    def collect(self, **kw):
        return sm.collect(config(), Api(**kw), NOW)

    def test_the_verdict_is_the_worst_alert_that_fires(self):
        self.assertEqual(self.collect()["level"], "ok")
        model = self.collect(alerts=[
            alert("DiskFilling", "warning", "b"), alert("DiskFilling", "warning", "a"),
            alert("NodeDown", "critical", "n1 is down"), alert("Soon", "critical", "x", state="pending"),
            alert("JobIdle", "info", "a person's own"),
        ])  # fmt: skip
        since = f"({sm.dates.minute(1_797_033_600)}부터)"
        self.assertEqual(model["level"], "critical")
        self.assertEqual(
            model["alerts"],
            [
                ("critical", "NodeDown", f"n1 is down {since}"),
                ("warning", "DiskFilling", f"a {since}\nb {since}"),
            ],
        )

    def test_what_a_person_did_is_never_told(self):
        """A person's own state is a warning too (a refused login, a process a rule ended),
        with their name in it, and the mail may go to a vendor."""
        own = alert("SshLoginRefused", "warning", "New SSH logins of alice on login1 are refused for now")
        own["labels"]["class"] = "user"
        beat = alert("Watchdog", "none", "Heartbeat of the alerting pipeline; not a problem")
        model = self.collect(alerts=[own, beat])
        self.assertEqual((model["level"], model["alerts"]), ("ok", []))

    def test_many_alerts_of_one_name_are_one_row_that_says_how_many_more(self):
        rows = self.collect(alerts=[alert("A", "warning", f"s{i}") for i in range(sm.EXAMPLES + 3)])["alerts"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][2].endswith("외 3건"))

    def test_sections(self):
        found = {title: rows for title, _, rows in self.collect(series=SERIES)["sections"]}
        self.assertEqual(
            found["스토리지"], [("/data", "100.0 TiB", "75.0 TiB", "25.0 TiB", "75.0%", sm.NONE)]
        )
        self.assertEqual(found["Slurm 노드"], [("idle", 3)])
        self.assertEqual([(r[0], r[1], r[4]) for r in found["관리 서버와 로그인 노드"]],
                         [("gone", "응답 없음", sm.NONE), ("hub", "응답", "2.0일")])  # fmt: skip
        self.assertEqual(found["GPU 노드"][0][:2], ("n1", "7 / 8"))

    def test_what_prometheus_cannot_say_is_named_and_the_rest_stands(self):
        model = self.collect(series=SERIES, broken=("mount:shared_size_bytes",))
        self.assertEqual((model["level"], len(model["broken"])), ("critical", 1))
        self.assertIn("스토리지", model["broken"][0])
        self.assertEqual(dict((t, r) for t, _, r in model["sections"])["Slurm 노드"], [("idle", 3)])


class Running(unittest.TestCase):
    def run_it(self, api, **kw):
        sent = []
        with tempfile.TemporaryDirectory() as d:
            sm.run(
                config(dir=d),
                api=api,
                now=NOW,
                sender=lambda s, m: sent.append((s, m)),
                log=lambda *_: None,
                **kw,
            )
            page = Path(d, "latest.html")
            self.assertEqual(os.stat(page).st_mode & 0o777, 0o600)
            return sent, page.read_text()

    def test_a_dry_run_writes_the_page_and_sends_nothing(self):
        sent, page = self.run_it(Api(alerts=[alert("<b>", "warning", "<i>x</i>")]), dry_run=True)
        self.assertEqual(sent, [])
        self.assertIn("&lt;i&gt;x&lt;/i&gt;", page)

    def test_it_is_sent_though_prometheus_does_not_answer(self):
        everything = ("alerts", "")
        sent, _ = self.run_it(Api(broken=everything))
        ((smtp, msg),) = sent
        self.assertEqual((smtp, msg["To"], msg["From"]), (SMTP, "ops@example.org", "bot@example.org"))
        self.assertIn("위험", msg["Subject"])

    def test_a_config_that_could_not_send_is_refused(self):
        for wrong in (dict(recipients=[]), dict(smtp={**SMTP, "host": ""}), dict(smtp={**SMTP, "user": ""})):
            with self.subTest(wrong), tempfile.TemporaryDirectory() as d, self.assertRaises(ConfigError):
                path = Path(d, "c.json")
                path.write_text(json.dumps(config(**wrong)))
                sm.load_config(str(path))


if __name__ == "__main__":
    unittest.main()
