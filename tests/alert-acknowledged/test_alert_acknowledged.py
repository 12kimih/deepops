"""cluster_tools.alert_acknowledged: alerts acknowledged in the config are Alertmanager
silences deepops owns; reruns converge; a changed entry is made again; one no longer
listed expires; silences made by hand are never touched, only counted; an entry whose day
is over does nothing. 2026-12-03: an alert waiting for a part on order (a RAID CacheVault)
would repeat daily, and the only way to quiet it was a silence made by hand."""

import base64
import datetime
import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import alert_acknowledged as aa  # noqa: E402
from cluster_tools import config, prom  # noqa: E402

TODAY = datetime.date.today()
SOON = (TODAY + datetime.timedelta(days=7)).isoformat()
LATER = (TODAY + datetime.timedelta(days=14)).isoformat()
GONE = (TODAY - datetime.timedelta(days=2)).isoformat()
ENTRY = {
    "alert": "RaidCacheUnprotected",
    "matchers": {"host": "host1"},
    "until": SOON,
    "reason": "part on order",
}


class FakeAM:
    """Alertmanager's silences, as its v2 API keeps them."""

    def __init__(self, silences=()):
        self.store = [dict(s) for s in silences]
        self.calls = []

    def __call__(self, url, auth=None, ca=None):
        self.auth = auth
        return self

    def silences(self):
        return [dict(s) for s in self.store]

    def create(self, body):
        self.calls.append(("create", body["comment"]))
        self.store.append({**body, "id": f"id{len(self.store)}", "status": {"state": "active"}})

    def expire(self, sid):
        self.calls.append(("expire", sid))
        for s in self.store:
            if s["id"] == sid:
                s["status"] = {"state": "expired"}


def cfg_file(d, entries, textfile=None, max_days=60):
    path = Path(d) / "c.json"
    path.write_text(json.dumps({"alertmanager_url": "http://am", "acknowledged": entries, "max_days": max_days,
                                "textfile": str(textfile or Path(d) / "out.prom")}))  # fmt: skip
    return str(path)


def run(path, am, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = aa.main(["alert-acknowledged", path, *args], api=am)
    return status, out.getvalue(), err.getvalue()


def hand(state="active"):
    return {"id": "byhand", "createdBy": "someone", "comment": "quiet", "status": {"state": state},
            "endsAt": "2030-01-01T00:00:00.000Z", "matchers": [{"name": "alertname", "value": "X"}]}  # fmt: skip


class Apply(unittest.TestCase):
    def test_created_once_then_converged(self):
        am = FakeAM()
        with tempfile.TemporaryDirectory() as d:
            path = cfg_file(d, [ENTRY])
            status, out, _ = run(path, am, "apply")
            self.assertEqual(status, 0)
            self.assertIn("acknowledge RaidCacheUnprotected (host=host1)", out)
            self.assertEqual([c[0] for c in am.calls], ["create"])
            silence = am.store[0]
            self.assertEqual(silence["createdBy"], "deepops")
            self.assertEqual(
                {(m["name"], m["value"]) for m in silence["matchers"]},
                {("alertname", "RaidCacheUnprotected"), ("host", "host1")},
            )
            self.assertEqual(aa.unix(silence["endsAt"]), aa.day_end(datetime.date.fromisoformat(SOON)))
            self.assertEqual(run(path, am, "apply")[1], "", "converged: nothing to do")
            self.assertEqual(len(am.calls), 1)

    def test_alertmanager_fractions_read_back_the_same(self):
        ends = aa.day_end(datetime.date.fromisoformat(SOON))
        stored = aa.rfc3339(ends).replace("Z", ".000Z")
        self.assertEqual(aa.unix(stored), ends)

    def test_a_changed_entry_is_made_again(self):
        am = FakeAM()
        with tempfile.TemporaryDirectory() as d:
            run(cfg_file(d, [ENTRY]), am, "apply")
            _, out, _ = run(cfg_file(d, [{**ENTRY, "until": LATER}]), am, "apply")
            self.assertEqual([c[0] for c in am.calls], ["create", "expire", "create"])
            self.assertTrue(out.startswith("expire"), "the old one goes first")
            self.assertEqual(len(aa.holding(am.store)), 1)

    def test_a_dropped_entry_expires_and_a_silence_by_hand_stays(self):
        am = FakeAM([hand()])
        with tempfile.TemporaryDirectory() as d:
            run(cfg_file(d, [ENTRY]), am, "apply")
            run(cfg_file(d, []), am, "apply")
            states = {s["id"]: s["status"]["state"] for s in am.store}
            self.assertEqual(states["byhand"], "active", "never touched")
            self.assertEqual(sorted(states.values()), ["active", "expired"])

    def test_check_shows_the_steps_and_changes_nothing(self):
        am = FakeAM()
        with tempfile.TemporaryDirectory() as d:
            _, out, _ = run(cfg_file(d, [ENTRY]), am, "apply", "--check")
            self.assertIn("acknowledge", out)
            self.assertEqual(am.calls, [])

    def test_a_past_day_does_nothing_and_is_named(self):
        am = FakeAM()
        with tempfile.TemporaryDirectory() as d:
            status, out, err = run(cfg_file(d, [{**ENTRY, "until": GONE}]), am, "apply")
            self.assertEqual((status, out, am.calls), (0, "", []))
            self.assertIn("take it out of alertmanager_acknowledged", err)


class Metrics(unittest.TestCase):
    def test_in_effect_past_and_by_hand(self):
        am = FakeAM([hand(), hand("expired") | {"id": "old"}])
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out.prom"
            other = {**ENTRY, "alert": "Other", "until": GONE}
            self.assertEqual(run(cfg_file(d, [ENTRY, other], out), am, "metrics")[0], 0)
            values = prom.parse(out.read_text())
        info = [k for k in values if k[0] == "deepops_alert_acknowledged_info"]
        self.assertEqual(len(info), 1)
        self.assertEqual(dict(info[0][1])["matchers"], "host=host1")
        self.assertEqual(dict(info[0][1])["reason"], "part on order")
        self.assertEqual(float(values[prom.key("deepops_alert_acknowledged_past")]), 1)
        self.assertEqual(float(values[prom.key("deepops_alert_silences_by_hand")]), 1, "only the active one")
        # Each is named, for the alerts' evidence (roles/prometheus rules monitoring.yml).
        past = [dict(k[1]) for k in values if k[0] == "deepops_alert_acknowledged_past_info"]
        self.assertEqual(
            [(p["alertname"], p["matchers"], p["until"]) for p in past], [("Other", "host=host1", GONE)]
        )
        by_hand = [dict(k[1]) for k in values if k[0] == "deepops_alert_silence_by_hand_info"]
        self.assertEqual(len(by_hand), 1, "only the active one")
        self.assertEqual(set(by_hand[0]), {"id", "matchers", "created_by", "until", "comment"})


class Config(unittest.TestCase):
    def refused(self, entries, **kw):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(config.ConfigError) as e:
                aa.load_config(cfg_file(d, entries, **kw))
        return str(e.exception)

    def test_each_entry_needs_an_alert_a_day_and_a_reason(self):
        self.assertIn("alert", self.refused([{k: v for k, v in ENTRY.items() if k != "alert"}]))
        self.assertIn("reason", self.refused([{**ENTRY, "reason": " "}]))
        self.assertIn("not a day", self.refused([{**ENTRY, "until": "next week"}]))
        self.assertIn("not a day", self.refused([{k: v for k, v in ENTRY.items() if k != "until"}]))
        self.assertIn("not a key", self.refused([{**ENTRY, "regex": True}]))
        self.assertIn("alertname is alert", self.refused([{**ENTRY, "matchers": {"alertname": "X"}}]))

    def test_no_further_ahead_than_max_days(self):
        far = (TODAY + datetime.timedelta(days=61)).isoformat()
        self.assertIn("more than 60 days", self.refused([{**ENTRY, "until": far}]))

    def test_the_same_alert_and_labels_once(self):
        self.assertIn("listed twice", self.refused([ENTRY, {**ENTRY, "reason": "again"}]))

    def test_a_valid_config_loads(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(aa.load_config(cfg_file(d, [ENTRY]))["acknowledged"], [ENTRY])


class Usage(unittest.TestCase):
    def test_wrong_arguments(self):
        for args in ([], ["c.json"], ["c.json", "metrics", "--check"], ["c.json", "nope"]):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(aa.main(["alert-acknowledged", *args], api=FakeAM()), 2, args)


class DayEnd(unittest.TestCase):
    def test_the_end_of_the_day_is_the_next_local_midnight(self):
        day = datetime.date(2026, 12, 10)
        self.assertEqual(time.localtime(aa.day_end(day))[:6], (2026, 12, 11, 0, 0, 0))


class Auth(unittest.TestCase):
    """Alertmanager behind basic authentication (roles/alertmanager): the credential comes
    from a root-only file the config names, never from the config itself."""

    def test_the_file_is_read_and_handed_to_the_client(self):
        with tempfile.TemporaryDirectory() as d:
            secret = Path(d, "auth")
            secret.write_text("prometheus:s3cret\n")
            path = cfg_file(d, [])
            cfg = json.loads(Path(path).read_text())
            Path(path).write_text(json.dumps({**cfg, "auth_file": str(secret)}))
            am = FakeAM()
            status, _, err = run(path, am, "metrics")
            self.assertEqual(status, 0, err)
            self.assertEqual(am.auth, "prometheus:s3cret")

    def test_a_file_without_user_and_password_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            secret = Path(d, "auth")
            secret.write_text("s3cret\n")
            with self.assertRaises(aa.Error):
                aa.read_auth(str(secret))
        self.assertIsNone(aa.read_auth(None))

    def test_the_client_sends_it_as_basic_authentication(self):
        import http.server
        import threading

        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                body = b"[]"
                self.send_response(200 if seen[-1] else 401)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(aa.Alertmanager(url, auth="prometheus:s3cret").silences(), [])
            self.assertEqual(seen[-1], "Basic " + base64.b64encode(b"prometheus:s3cret").decode())
            with self.assertRaises(aa.Error):
                aa.Alertmanager(url).silences()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
