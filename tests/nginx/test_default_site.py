#!/usr/bin/env python3
"""roles/nginx: nginx.org's default site stays closed over an upgrade of the package. Its
rpm has conf.d/default.conf as %config(noreplace): deleted, the upgrade from 1.30.8 to
1.30.9 put it back, the welcome page on port 80 with it; changed, it was left alone (rpm in
a scratch root, 2026-12-28)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

VALUES = {**role_variables("nginx"), "ansible_facts": {"os_family": "RedHat"}}


class DefaultSite(unittest.TestCase):
    def test_the_package_s_file_is_emptied_and_never_removed(self):
        tasks = load("roles/nginx/tasks/main.yml")
        site = render("{{ nginx_default_site }}", VALUES)
        self.assertEqual(site, "/etc/nginx/conf.d/default.conf")
        [write] = [t["copy"] for t in tasks
                   if render(str((t.get("copy") or {}).get("dest", "")), {**VALUES, "item": ""}) == site]  # fmt: skip
        said = [line for line in write["content"].splitlines() if line and not line.startswith("#")]
        self.assertEqual(said, [], "it serves nothing")
        gone = [render(str(t["file"]["path"]), VALUES) for t in tasks
                if (t.get("file") or {}).get("state") == "absent"]  # fmt: skip
        self.assertNotIn(site, gone)


if __name__ == "__main__":
    unittest.main()
