"""roles/docker-login with Docker's own command, run by Ansible on localhost against a stand-in
that keeps logins as docker does: one is made once, again for a changed password, and undone
for a registry no longer listed. No password is in a command line or in what Ansible prints."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import in_tree  # noqa: E402
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

kept = in_tree.load("plugins/filter/docker.py").docker_login_kept
# The role's own files, not the role: its platform gate says nothing of its logic. Nor is the
# test root, whom its files belong to.
PLAY = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
         "vars_files": [f"{ROOT}/roles/docker-login/{d}/main.yml" for d in ("defaults", "vars")],
         "tasks": yaml.safe_load((ROOT / "roles/docker-login/tasks/main.yml").read_text())}]  # fmt: skip
for task in PLAY[0]["tasks"]:
    for args in (v for v in task.values() if isinstance(v, dict)):
        args.pop("owner", None), args.pop("group", None)
# docker --config DIR login --username U --password-stdin REG | docker --config DIR logout REG
DOCKER = """#!/usr/bin/env python3
import base64, json, os, sys
directory, verb = sys.argv[2], sys.argv[3]
registry = "https://index.docker.io/v1/" if sys.argv[-1] == "docker.io" else sys.argv[-1]
with open(directory + "/calls", "a") as f:
    f.write(" ".join(sys.argv[3:]) + "\\n")
path = directory + "/config.json"
data = json.load(open(path)) if os.path.exists(path) else {"auths": {}}
if verb == "login":
    entry = f"{sys.argv[5]}:{sys.stdin.read().strip()}".encode()
    data["auths"][registry] = {} if "credsStore" in data else {"auth": base64.b64encode(entry).decode()}
else:
    data["auths"].pop(registry, None)
json.dump(data, open(path, "w"))
"""


def login(registry, password="s3cret-word", username="u"):
    return {"registry": registry, "username": username, "password": password}


class Role(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("docker-login")
        self.addCleanup(local_scratch.remove, self.base)
        (self.base / "play.yml").write_text(yaml.safe_dump(PLAY))
        (self.base / "bin").mkdir()
        (self.base / "bin/docker").write_text(DOCKER)
        (self.base / "bin/docker").chmod(0o755)

    def play(self, *registries, state="present", check=False):
        """(changed tasks, docker's calls) of one run."""
        (self.base / "calls").unlink(missing_ok=True)
        given = {"docker_login_registries": list(registries), "docker_login_state": state,
                 "docker_login_record": str(self.base / "record.json"), "_docker_login_dir": str(self.base)}  # fmt: skip
        env = unrecorded.env(
            ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json", ANSIBLE_LOCALHOST_WARNING="false"
        )
        env["PATH"] = f"{self.base / 'bin'}:{env.get('PATH', os.environ['PATH'])}"
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(self.base / "play.yml"),
             "-vvv", "-e", json.dumps(given)] + (["--check"] if check else []),
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        out = done.stdout[done.stdout.index("{") :]
        self.assertEqual(done.returncode, 0, out[-3000:] + done.stderr[-1000:])
        calls = (self.base / "calls").read_text() if (self.base / "calls").exists() else ""
        self.assertNotIn("s3cret-word", calls)
        tasks = json.loads(out)["plays"][0]["tasks"]
        changed = [t["task"]["name"] for t in tasks if t["hosts"]["localhost"].get("changed")]
        return [name for name in changed if name.startswith("Log ")], calls.splitlines()

    def auths(self):
        return json.loads((self.base / "config.json").read_text())["auths"]

    def test_a_login_is_made_once_again_when_it_changes_and_undone_when_it_goes(self):
        hub, ngc = login("docker.io"), login("nvcr.io", username="$oauthtoken")
        self.assertEqual(self.play(hub, ngc, check=True), (["Log into the listed registries"], []))
        self.assertEqual(len(self.play(hub, ngc)[1]), 2)
        self.assertEqual(set(self.auths()), {"https://index.docker.io/v1/", "nvcr.io"})
        self.assertEqual(self.play(hub, ngc), ([], []), "the same again is no change")
        self.assertEqual(
            self.play(hub, login("nvcr.io", "another", "$oauthtoken"))[1],
            ["login --username $oauthtoken --password-stdin nvcr.io"],
        )
        self.assertEqual(self.play(hub), (["Log out of the registries no longer listed"], ["logout nvcr.io"]))
        self.assertEqual(self.play(hub), ([], []))
        self.assertEqual(self.play(hub, state="absent")[1], ["logout docker.io"])
        self.assertEqual(self.auths(), {})

    def test_with_a_credential_store_the_first_login_alone_is_a_change(self):
        (self.base / "config.json").write_text(json.dumps({"auths": {}, "credsStore": "pass"}))
        self.assertEqual(self.play(login("nvcr.io"))[0], ["Log into the listed registries"])
        changed, calls = self.play(login("nvcr.io"))
        self.assertEqual((changed, len(calls)), ([], 1), "what is stored cannot be compared: logged in again")


class Kept(unittest.TestCase):
    def test_a_registry_is_found_by_whichever_name_docker_kept_it_under(self):
        auths = {
            "https://index.docker.io/v1/": {"auth": "h"},
            "https://nvcr.io/v2": {"auth": "n"},
            "r:5000": {},
        }
        for registry, entry in (
            ("docker.io", "h"),
            ("", "h"),
            ("https://index.docker.io/v1/", "h"),
            ("nvcr.io", "n"),
        ):
            self.assertEqual(kept(auths, registry), {"auth": entry}, registry)
        self.assertEqual(kept(auths, "r:5000"), {})
        self.assertIsNone(kept(auths, "r"))
        self.assertIsNone(kept(None, "nvcr.io"))


if __name__ == "__main__":
    unittest.main()
