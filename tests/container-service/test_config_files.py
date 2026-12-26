"""roles/container_service config_files: a role's configuration is read only when the
program is told its path and the path is mounted from the role's directory.

The registry role mounted its file at /etc/docker/registry (registry 2's path) while
registry:3 starts with `/etc/distribution/config.yml` (its image's CMD), so the
container ran on the image's example file: no proxy, deletes on, the debug server on
every address. The registry role is the first to declare config_files."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

spec = importlib.util.spec_from_file_location("container_config", ROOT / "plugins/filter/container_config.py")
container_config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(container_config)
unread = container_config.container_config_unread

REGISTRY = ROOT / "roles/standalone-container-registry"
PUSHED = REGISTRY / "files/pushed-content.py"


def service(**over):
    base = {
        "unit": "docker.x.service",
        "mounts": [
            {"src": "/opt/x", "dst": "/etc/x", "readonly": True},
            {"src": "/opt/x/data", "dst": "/data"},
        ],
        "args": ["--config.file=/etc/x/x.yml"],
        "config_files": ["/etc/x/x.yml"],
    }
    return {**base, **over}


def inspect(args, mounts):
    return {"Args": args, "Mounts": [{"Source": s, "Destination": d} for s, d in mounts]}


class Request(unittest.TestCase):
    def test_a_file_passed_and_mounted_is_read(self):
        self.assertEqual(unread(service()), [])
        self.assertEqual(unread(service(args=["/etc/x/x.yml"])), [])

    def test_a_file_named_as_a_url_is_read(self):
        asked = service(args=["-httpAuth.password=file:///etc/x/password"], config_files=["/etc/x/password"])
        self.assertEqual(unread(asked), [])
        asked["args"] = ["-httpAuth.password=file:///etc/x/password.old"]
        self.assertEqual(len(unread(asked)), 1)

    def test_the_log_search_reads_its_password(self):
        # Its role's own arguments and file (the first deploy was refused, 2026-12-26).
        v = role_variables("log_search")
        asked = service(
            args=render("{{ _log_search_args }}", v),
            config_files=[render("{{ _log_search_password_file }}", v)],
        )
        asked["mounts"] = [
            {"src": render("{{ log_search_config_dir }}", v), "dst": render("{{ log_search_config_dir }}", v)}
        ]
        self.assertEqual(unread(asked), [])

    def test_a_file_not_in_the_arguments_is_the_images_default_at_best(self):
        problems = unread(service(args=[]))
        self.assertEqual(len(problems), 1)
        self.assertIn("not in the container's arguments", problems[0])

    def test_a_file_under_no_mount_is_the_images_own(self):
        """The registry's case: the file named, its directory mounted elsewhere."""
        problems = unread(
            service(args=["/etc/distribution/config.yml"], config_files=["/etc/distribution/config.yml"])
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("under none of the mounts", problems[0])

    def test_a_relative_path_is_refused(self):
        self.assertIn("not an absolute path", unread(service(config_files=["x.yml"]))[0])

    def test_no_config_files_asks_nothing(self):
        self.assertEqual(unread({"mounts": [], "args": []}), [])


class Running(unittest.TestCase):
    def test_the_running_container_as_requested(self):
        live = inspect(["--config.file=/etc/x/x.yml"], [("/opt/x", "/etc/x"), ("/opt/x/data", "/data")])
        self.assertEqual(unread(service(), live), [])

    def test_a_container_started_from_an_older_unit(self):
        """The unit file is right but the container still runs the old arguments and
        mount (no restart since): the running one decides."""
        live = inspect(["/etc/distribution/config.yml"], [("/opt/x", "/etc/docker/registry")])
        problems = unread(service(), live)
        self.assertEqual(len(problems), 2)
        self.assertIn("not in the container's arguments", problems[0])
        self.assertIn("comes from the image", problems[1])

    def test_a_mount_from_another_source(self):
        live = inspect(["--config.file=/etc/x/x.yml"], [("/srv/other", "/etc/x")])
        self.assertIn("comes from /srv/other", unread(service(), live)[0])


class Registry(unittest.TestCase):
    def variables(self, **over):
        return {**role_variables("standalone-container-registry"), "deepops_dir": "/opt/deepops", **over}

    def run_request(self):
        tasks = yaml.safe_load((REGISTRY / "tasks/present.yml").read_text())
        (run,) = [t for t in tasks if t.get("name") == "Run the registry"]
        return run["vars"]["container_service"]

    def test_the_registry_reads_the_file_the_role_writes(self):
        request = render(self.run_request(), self.variables())
        self.assertEqual(unread(request), [])
        self.assertEqual(request["config_files"], ["/etc/distribution/config.yml"])
        self.assertIn(
            {"src": "/opt/deepops/registry", "dst": "/etc/distribution", "readonly": True}, request["mounts"]
        )

    def config(self, **over):
        text = render(
            (REGISTRY / "templates/config.yml").read_text(), self.variables(ansible_managed="managed", **over)
        )
        return yaml.safe_load(text)

    def test_the_cache_proxies_expires_and_keeps_debug_local(self):
        cfg = self.config(standalone_container_registry_cache_enable=True)
        self.assertEqual(cfg["proxy"]["remoteurl"], "https://registry-1.docker.io")
        self.assertEqual(cfg["proxy"]["ttl"], "168h")
        self.assertEqual(cfg["storage"]["delete"], {"enabled": True})
        self.assertEqual(cfg["http"]["debug"]["addr"], "127.0.0.1:5001")
        # 2026-12-24: killed without a shutdown, the cache lost the last seconds of its
        # expiry list, and the next run took what it had fetched for a push. Under the 10 s
        # docker stop waits.
        self.assertRegex(cfg["http"]["draintimeout"], r"^[1-9]s$")
        self.assertNotIn("username", cfg["proxy"])

    def test_a_registry_that_takes_pushes_never_deletes(self):
        cfg = self.config(standalone_container_registry_cache_enable=False)
        self.assertNotIn("proxy", cfg)
        self.assertNotIn("delete", cfg["storage"])

    def test_credentials_are_quoted(self):
        cfg = self.config(
            standalone_container_registry_cache_enable=True,
            standalone_container_registry_cache_username="u",
            standalone_container_registry_cache_password='p: #"x',
        )
        self.assertEqual(cfg["proxy"]["password"], 'p: #"x')


def pushed(root):
    out = subprocess.run(
        [sys.executable, "-I", str(PUSHED), str(root)], capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)


class Pushed(unittest.TestCase):
    def store(self, root, repo, digest, link=True):
        revision = (
            Path(root) / "docker/registry/v2/repositories" / repo / "_manifests/revisions/sha256" / digest
        )
        revision.mkdir(parents=True)
        if link:
            (revision / "link").write_text(f"sha256:{digest}")

    def test_an_expired_manifest_leaves_a_directory_and_was_not_pushed(self):
        # 2026-12-24: a cache nobody pulled through for a week was stopped as pushed to.
        with tempfile.TemporaryDirectory() as d:
            self.store(d, "library/ubuntu", "aaa", link=False)
            (Path(d) / "scheduler-state.json").write_text("{}")
            self.assertEqual(pushed(d), [])

    def test_an_absent_store_holds_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(pushed(Path(d) / "absent"), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads every directory")
    def test_a_store_that_cannot_be_read_is_not_one_without_pushed_content(self):
        with tempfile.TemporaryDirectory() as d:
            self.store(d, "library/evil", "ccc")
            shut = Path(d) / "docker/registry/v2/repositories/library"
            shut.chmod(0)
            try:
                with self.assertRaises(subprocess.CalledProcessError) as failed:
                    pushed(d)
            finally:
                shut.chmod(0o755)
            self.assertIn("Permission denied", failed.exception.stderr)

    def test_what_the_cache_scheduled_is_its_own_and_the_rest_was_pushed(self):
        with tempfile.TemporaryDirectory() as d:
            self.store(d, "library/ubuntu", "aaa")
            self.store(d, "library/evil", "ccc")
            self.store(d, "team/app", "ddd")
            (Path(d) / "scheduler-state.json").write_text(
                json.dumps(
                    {"library/ubuntu@sha256:aaa": {"Key": "library/ubuntu@sha256:aaa", "EntryType": 1}}
                )
            )
            self.assertEqual(pushed(d), ["library/evil@sha256:ccc", "team/app@sha256:ddd"])

    def test_without_a_scheduler_state_every_manifest_was_pushed(self):
        with tempfile.TemporaryDirectory() as d:
            self.store(d, "library/evil", "ccc")
            self.assertEqual(pushed(d), ["library/evil@sha256:ccc"])


if __name__ == "__main__":
    unittest.main()
