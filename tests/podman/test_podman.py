"""roles/podman: its settings in place before the package, which starts root's podman at
once, and root's store read without podman when podman refuses it (no cluster needed)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/podman"
HELD = ROLE / "files/root-store-held.py"


def held(root):
    out = subprocess.run(
        [sys.executable, "-I", str(HELD), str(root)], capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)


class Order(unittest.TestCase):
    def test_the_settings_go_in_before_the_package(self):
        """2026-11-29: the install started the package's auto-update timer, root's podman
        made its database under the package's storage driver (""), and the storage.conf
        written next ("overlay") made every later root podman refuse to start."""
        names = [t.get("name", "") for t in yaml.safe_load((ROLE / "tasks/present.yml").read_text())]
        install = names.index("Install rootless Podman")
        for setting in (
            "Keep rootless image storage on local disk",
            "Run podman without a systemd user instance",
        ):
            self.assertLess(names.index(setting), install, setting)
        self.assertLess(
            install, names.index("Repair root's podman database made under the package's defaults")
        )

    def test_the_packages_version_beside_the_setting_goes(self):
        """rpm lays its storage.conf beside the one written before it, which the drift check of
        every new Rocky Linux host named as a hand change (2026-12-26)."""
        tasks = yaml.safe_load((ROLE / "tasks/present.yml").read_text())
        names = [t["name"] for t in tasks]
        install, remove = (names.index(n) for n in ("Install rootless Podman",
                                                    "Remove the package's storage.conf laid beside the role's (RHEL family)"))  # fmt: skip
        self.assertLess(install, remove)
        self.assertEqual(
            tasks[remove]["ansible.builtin.file"],
            {"path": "/etc/containers/storage.conf.rpmnew", "state": "absent"},
        )

    def test_the_store_paths_are_one_setting(self):
        template = (ROLE / "templates/storage.conf.j2").read_text()
        self.assertIn('graphroot = "{{ _podman_graphroot }}"', template)
        self.assertIn("_podman_graphroot", (ROLE / "tasks/root-store.yml").read_text())

    def test_roots_store_is_named_only_where_a_user_never_gets_it(self):
        """Podman 6 (Rocky Linux 10) takes storage.conf's graphroot for a rootless user
        too, over rootless_storage_path: with root's there no user could run podman
        (2026-12-26). An older podman refuses a file without it ("runroot must be set")."""
        env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, autoescape=False)
        template = env.from_string((ROLE / "templates/storage.conf.j2").read_text())
        names = {"ansible_managed": "x", "_podman_runroot": "/r", "_podman_graphroot": "/g"}
        for rootful, wanted in (
            (True, ["driver", "runroot", "graphroot", "rootless_storage_path"]),
            (False, ["driver", "rootless_storage_path"]),
        ):
            text = template.render(podman_storage_root="/s", _podman_storage_conf_rootful=rootful, **names)
            keys = [k.split("=")[0].strip() for k in text.splitlines() if "=" in k and k[0] != "#"]
            self.assertEqual(keys, wanted)


class Held(unittest.TestCase):
    def test_an_empty_or_absent_store_holds_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(held(Path(d) / "absent"), [])
            (Path(d) / "overlay-images").mkdir()
            (Path(d) / "overlay-images/images.json").write_text("[]")
            self.assertEqual(held(d), [])

    def test_images_containers_and_volumes_are_named(self):
        with tempfile.TemporaryDirectory() as d:
            for sub, name in (("overlay-images", "images.json"), ("overlay-containers", "containers.json")):
                (Path(d) / sub).mkdir()
                (Path(d) / sub / name).write_text(json.dumps([{"id": f"{sub[8:]}1"}]))
            (Path(d) / "volumes/data").mkdir(parents=True)
            self.assertEqual(held(d), ["image images1", "container containers1", "volume data"])


if __name__ == "__main__":
    unittest.main()
