"""roles/netapp-trident: the role's own tasks on localhost. The run waits until the operator
says Trident is installed, as Helm waits for the operator alone, and fails where it never
does. A backend, given to a tridentctl that keeps its backends in a file, is created or
updated on every run, the one after a failure included, and reported as a change only when
it was one; its file is JSON whatever the password holds."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
import yaml  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402

TASKS = "roles/netapp-trident/tasks/main.yml"
NAMES = [
    "Copy backend config file(s) to control node",
    "List the backends Trident has",
    "Create or update the Trident backends",
]
# get backend -o name: the names it has; create backend -f FILE: keeps it, or fails while
# the file "down" stands beside it.
TRIDENTCTL = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).parent
have = here / "have.json"
backends = json.loads(have.read_text()) if have.exists() else {}
if "get" in sys.argv:
    print("\\n".join(backends))
elif (here / "down").exists():
    sys.exit("no answer")
else:
    asked = json.loads(pathlib.Path(sys.argv[-1]).read_text())
    backends[asked["backendName"]] = asked
    have.write_text(json.dumps(backends))
"""


class Backends(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "trident-installer"
        self.home.mkdir()
        program = self.home / "tridentctl"
        program.write_text(TRIDENTCTL)
        program.chmod(0o755)
        self.backend = {**role_defaults("netapp-trident")["backends_to_create"][0], "password": 'a"b\\c'}

    def run_role(self, **over):
        code, out = role_tasks.run(
            TASKS,
            NAMES,
            {
                "deepops_dir": str(self.home.parent),
                "trident_namespace": "trident",
                "create_backends": True,
                "trident_hide_backend_details": False,
                "backends_to_create": [{**self.backend, **over}],
            },
            replace={"src: backend.j2": f"src: {ROOT}/roles/netapp-trident/templates/backend.j2"},
        )
        return code, out

    def have(self):
        return json.loads((self.home / "have.json").read_text())[self.backend["backendName"]]

    def test_created_once_then_unchanged(self):
        code, out = self.run_role()
        self.assertEqual(code, 0, out)
        self.assertIn("changed=2", out)
        self.assertEqual(self.have()["password"], 'a"b\\c')
        code, out = self.run_role()
        self.assertEqual(code, 0, out)
        self.assertIn("changed=0", out)

    def test_a_changed_backend_is_updated(self):
        self.run_role()
        code, out = self.run_role(limitVolumeSize="50Gi")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.have()["limitVolumeSize"], "50Gi")

    def test_an_update_that_failed_is_made_by_the_next_run(self):
        self.run_role()
        (self.home / "down").touch()
        self.assertNotEqual(self.run_role(limitVolumeSize="50Gi")[0], 0)
        (self.home / "down").unlink()
        self.assertEqual(self.run_role(limitVolumeSize="50Gi")[0], 0)
        self.assertEqual(self.have()["limitVolumeSize"], "50Gi")


class Installed(unittest.TestCase):
    """kubectl stands in as a script that ends as `kubectl wait` does."""

    def wait(self, status):
        with tempfile.TemporaryDirectory() as tmp:
            kubectl = Path(tmp) / "kubectl"
            kubectl.write_text(f'#!/bin/sh\necho "$@" > {tmp}/asked\nexit {status}\n')
            kubectl.chmod(0o755)
            code, out = role_tasks.run(
                TASKS,
                ["Wait until the operator has installed Trident"],
                {"kubectl_bin": str(kubectl), "helm_timeout": "20m"},
            )
            return code, out, (Path(tmp) / "asked").read_text()

    def test_the_run_goes_on_once_trident_is_installed(self):
        code, out, asked = self.wait(0)
        self.assertEqual(code, 0, out)
        self.assertIn("changed=0", out)
        self.assertIn("--for=jsonpath={.status.status}=Installed", asked)
        self.assertIn("--timeout=20m", asked)

    def test_a_trident_that_never_installs_fails_the_run(self):
        self.assertNotEqual(self.wait(1)[0], 0)

    def test_it_comes_before_what_needs_trident(self):
        names = [t["name"] for t in yaml.safe_load((ROOT / TASKS).read_text())]
        self.assertLess(names.index("Wait until the operator has installed Trident"), names.index(NAMES[1]))


if __name__ == "__main__":
    unittest.main()
