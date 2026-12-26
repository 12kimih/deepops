"""roles/miniforge, the base installation's .condarc: the installer's own keys, conda-forge
as the channel, under the site's. With no setting of the site the role removed the file,
and conda then had no channel to install from (NoChannelsConfiguredError, 2026-12-26)."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

SHIPPED = load("roles/miniforge/vars/main.yml")["_miniforge_condarc_shipped"]
(BLOCK,) = [t for t in load("roles/miniforge/tasks/present.yml") if t["name"] == "Install the release"]
(WRITE,) = [
    t
    for t in load("roles/miniforge/tasks/present.yml")
    if t["name"] == "Write the base installation's conda settings"
]


def written(site):
    given = {"_miniforge_condarc_shipped": SHIPPED, "miniforge_condarc": site}
    content = next(v["content"] for v in WRITE.values() if isinstance(v, dict) and "content" in v)
    return yaml.safe_load(render(content, given))


class Condarc(unittest.TestCase):
    def test_a_site_that_sets_nothing_has_the_installers_channel(self):
        self.assertEqual(written(role_defaults("miniforge")["miniforge_condarc"]), SHIPPED)
        self.assertEqual(SHIPPED["channels"], ["conda-forge"])

    def test_the_sites_keys_go_over_the_installers(self):
        found = written({"channels": ["conda-forge", "bioconda"], "channel_priority": "strict"})
        self.assertEqual(found["channels"], ["conda-forge", "bioconda"])
        self.assertEqual(found["channel_priority"], "strict")
        self.assertEqual(found["mirrored_channels"], SHIPPED["mirrored_channels"])

    def test_nothing_removes_the_file(self):
        text = (ROOT / "roles/miniforge/tasks/present.yml").read_text()
        self.assertEqual(text.count("/.condarc"), 2, "read after the install, and written")
        self.assertIn("Check the role keeps what the installer sets", [t["name"] for t in BLOCK["block"]])


if __name__ == "__main__":
    unittest.main()
