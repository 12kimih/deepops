"""cluster_bot.app under the real Slack Bolt: the requests Slack sends, dispatched by the
Bolt release the role pins (its venv, where a deploy made it; skipped elsewhere), with
no Slack to ask (auth.test answered here, the response_url a local server).

test_handlers.py drives the handlers through a stand-in; this proves what only Bolt
decides: which listener a request reaches, and that a request no listener takes reaches
the app's error handler. 2026-12-15: the command became the cluster's name, Slack's copy
of the app still sent /cluster, and Bolt took it for no listener: two days of slash
commands went unanswered, each a journal line only."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

VARIABLES = {**role_variables("deepops_paths"), **role_variables("cluster_bot")}
VENV_PYTHON = Path(render(VARIABLES["_cluster_bot_venv"], VARIABLES)) / "bin/python"

# Run in the bot's venv: every request, the status Bolt answers, what the person was
# answered, and the counts.
RUNNER = r"""
import http.server, json, sys, threading, time, types
root, lib, metrics, prefs = sys.argv[1:5]
sys.path[:0] = [root, lib]
from slack_sdk.web import SlackResponse, WebClient

def auth_test(self, **kwargs):
    return SlackResponse(client=self, http_verb="POST", api_url="auth.test", req_args={}, status_code=200, headers={},
                         data={"ok": True, "user_id": "UBOT", "bot_id": "BBOT", "team_id": "T1", "url": "https://t.example/"})
WebClient.auth_test = auth_test

answers = []
class Answers(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        answers.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))).get("text", ""))
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *args):
        pass
server = http.server.HTTPServer(("127.0.0.1", 0), Answers)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}/answer"

from slack_bolt.request import BoltRequest
from cluster_bot import app as bot

class DMs:
    def dm(self, *args, **kwargs): pass
    def post(self, *args, **kwargs): pass
    def permit(self, *args): pass
cfg = {"bot_token": "xoxb-test", "command": "/example-cluster", "members": {"UALICE": "alice"}, "admins": [],
       "channels": {"help": "#help", "admin": "#admin"}, "admin_mention": "", "prefs_file": prefs,
       "help_channel": "#help", "requests": {"metrics": metrics}}
app = bot.build(cfg, types.SimpleNamespace(features={}), dms=DMs())

def command(name):
    return {"command": name, "text": "help", "user_id": "UALICE", "channel_id": "D1", "team_id": "T1",
            "api_app_id": "A1", "trigger_id": "t", "response_url": url}
requests = {
    "own command": command("/example-cluster"),
    "old command": command("/cluster"),
    "old form": {"type": "view_submission", "team": {"id": "T1"}, "user": {"id": "UALICE"}, "api_app_id": "A1",
                 "view": {"id": "V1", "type": "modal", "callback_id": "old.submit", "state": {"values": {}}}},
    "old button": {"type": "block_actions", "team": {"id": "T1"}, "user": {"id": "UALICE"}, "api_app_id": "A1",
                   "actions": [{"action_id": "gone.button", "block_id": "b", "type": "button"}]},
    "event": {"type": "event_callback", "team_id": "T1", "api_app_id": "A1",
              "event": {"type": "reaction_added", "user": "UALICE"}},
}
status = {}
for name, body in requests.items():
    status[name] = app.dispatch(BoltRequest(body=body, mode="socket_mode")).status
    # Bolt runs a listener on a thread of its own once acknowledged.
    time.sleep(0.5)
# The administrators' own bot: anybody else is answered before any listener runs.
alone = bot.build({**cfg, "serves": "admins", "members": {"UBOSS": "boss"}, "admins": ["UBOSS"]},
                  types.SimpleNamespace(features={}), dms=DMs())
for who in ("UALICE", "UBOSS"):
    status[f"alone {who}"] = alone.dispatch(
        BoltRequest(body={**command("/example-cluster"), "user_id": who}, mode="socket_mode")).status
    time.sleep(0.5)
deadline = time.monotonic() + 10
while len(answers) < 4 and time.monotonic() < deadline:
    time.sleep(0.1)
print(json.dumps({"status": status, "answers": answers}))
"""


@unittest.skipUnless(VENV_PYTHON.is_file(), "no cluster bot venv on this host")
class Bolt(unittest.TestCase):
    def test_every_request_slack_sends_is_answered_or_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            metrics = os.path.join(tmp, "requests.prom")
            out = subprocess.run(
                [str(VENV_PYTHON), "-I", "-c", RUNNER, str(ROOT / "roles/cluster_bot/files"),
                 str(ROOT / "roles/cluster_tools_lib/files"), metrics, os.path.join(tmp, "prefs.json")],
                capture_output=True, text=True, timeout=bounds.CHILD, check=False,
            )  # fmt: skip
            self.assertEqual(out.returncode, 0, out.stderr)
            seen = json.loads(out.stdout.splitlines()[-1])
            counts = Path(metrics).read_text() if os.path.exists(metrics) else ""
        self.assertEqual(seen["status"]["own command"], 200)
        self.assertEqual(seen["status"]["old command"], 200, "answered under the name Slack still has")
        self.assertEqual(len(seen["answers"]), 4, "each command's answer reached the person")
        self.assertIn("관리자만", seen["answers"].pop(2), "nobody but an administrator")
        self.assertTrue(
            all("/example-cluster" in a for a in seen["answers"]), "the help gives the bot's name"
        )
        self.assertEqual((seen["status"]["alone UALICE"], seen["status"]["alone UBOSS"]), (200, 200))
        self.assertEqual(seen["status"]["old button"], 200, "every action acknowledged")
        for name in ("old form", "event"):
            self.assertEqual(seen["status"][name], 404, f"{name}: Bolt's answer for no listener")
        for series in (
            'kind="command",name="/cluster",problem="renamed"} 1',
            'kind="view",name="old.submit",problem="unhandled"} 1',
            'kind="action",name="gone.button",problem="unhandled"} 1',
            'kind="event",name="reaction_added",problem="unhandled"} 1',
        ):
            self.assertIn("cluster_bot_requests_unanswered_total{" + series, counts)
        self.assertNotIn('name="/example-cluster"', counts, "the bot's own name is nothing to count")


if __name__ == "__main__":
    unittest.main()
