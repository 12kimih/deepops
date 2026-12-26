"""scripts/maas_deploy.sh against a stand-in MAAS: a tag MAAS did not take ends the run, where
it said "Tags applied." over an API that refused every one."""

import json
import os
import subprocess
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class Maas:
    """The machines n1 and n2 and MAAS' tags: {tag: {system id}}. REFUSE: a tag it takes
    nothing for."""

    def __init__(self, test, refuse=""):
        self.tags, maas = {"kube_node": {"id-n1"}, "own": {"id-n1"}}, self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, code, data):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                if url.path.endswith("/tags/"):
                    return self.answer(200, [{"name": t} for t in maas.tags])
                name = urllib.parse.parse_qs(url.query)["hostname"][0]
                return self.answer(200, [{"system_id": f"id-{name}"}])

            def do_POST(self):
                form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                name = urllib.parse.urlsplit(self.path).path.rstrip("/").rpartition("/")[2]
                if name == "tags":
                    if form["name"][0] in maas.tags:
                        return self.answer(400, "exists")
                    maas.tags[form["name"][0]] = set()
                elif name == refuse:
                    return self.answer(503, "busy")
                elif name not in maas.tags:
                    return self.answer(404, "no such tag")
                else:
                    maas.tags[name] |= set(form.get("add", ()))
                    maas.tags[name] -= set(form.get("remove", ()))
                return self.answer(200, {})

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)

    def run(self, *argv):
        env = {
            "PATH": os.environ["PATH"],
            "MAAS_API_URL": f"http://127.0.0.1:{self.server.server_port}/MAAS/api/2.0",
            "MAAS_API_KEY": "a:b:c",
            "MAAS_MACHINES": "n1 n2",
        }
        script = ROOT / "scripts/maas_deploy.sh"
        return subprocess.run(
            ["bash", script, *argv], env=env, capture_output=True, text=True, errors="replace"
        )


class Tags(unittest.TestCase):
    def test_a_profile_replaces_the_test_tags_and_leaves_the_others(self):
        maas = Maas(self)
        done = maas.run("--profile", "slurm", "--tags-only")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Tags applied.", done.stdout)
        self.assertEqual(
            maas.tags,
            {"kube_node": set(), "own": {"id-n1"}, "slurm-master": {"id-n1"}, "slurm-node": {"id-n2"}},
        )

    def test_a_tag_maas_refuses_ends_the_run(self):
        for refused in ("slurm-node", "kube_node"):  # one it adds, one it clears
            done = Maas(self, refused).run("--profile", "slurm", "--tags-only")
            with self.subTest(refused):
                self.assertNotEqual(done.returncode, 0)
                self.assertNotIn("Tags applied.", done.stdout)
                self.assertIn("503", done.stderr)


if __name__ == "__main__":
    unittest.main()
