"""A changed kernel settings file is put back as its package shipped it, also where the
repository holds only a newer build of that package (roles/host_baseline
tasks/sysctl_distribution.yml): a repository keeps few versions, and on the RHEL family the
run then stopped at dnf's own error. The digest the package manager recorded says which
version's file is the one."""

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
from ansible_yaml import role_vars  # noqa: E402

# Repositories that hold the builds of $HELD, "VERSION=CONTENT" words, as each family's tools
# answer; a package file is its content alone.
TOOLS = {
    "RedHat": {
        "dnf": """for word; do last=$word; done
case "$*" in
  *repoquery*) for h in $HELD; do echo "procps-${h%%=*}.x86_64"; done ;;
  *) v=${last#procps-}; v=${v%.x86_64}
     for h in $HELD; do [ "${h%%=*}" = "$v" ] && echo "${h#*=}" > "$last.rpm" && exit 0; done
     echo "No package $last available." >&2; exit 1 ;;
esac""",
        "rpm2archive": "mkdir -p t/etc; cat > t/etc/sysctl.conf; tar -C t -cz ./etc/sysctl.conf",
    },
    "Debian": {
        "apt-cache": 'for h in $HELD; do echo "procps | ${h%%=*} | http://a noble/main amd64 Packages"; done',
        "apt-get": """for word; do last=$word; done
for h in $HELD; do [ "procps=${h%%=*}" = "$last" ] && echo "${h#*=}" > procps.deb && exit 0; done
exit 100""",
        "dpkg-deb": 'mkdir -p t/etc; cat "$2" > t/etc/sysctl.conf; tar -C t -c ./etc/sysctl.conf',
    },
}
DIGEST = {"RedHat": hashlib.sha256, "Debian": hashlib.md5}
VERSION = {"RedHat": "procps-{}.x86_64", "Debian": "{}"}


class Shipped(unittest.TestCase):
    def fetch(self, family, held, installed="1", content="old"):
        """(rc, what was put in ./shipped, stderr) for a host with INSTALLED, whose file held CONTENT."""
        with tempfile.TemporaryDirectory() as tmp:
            tools, work = Path(tmp, "bin"), Path(tmp, "work")
            tools.mkdir()
            work.mkdir()
            for name, body in TOOLS[family].items():
                (tools / name).write_text(f"#!/bin/sh\n{body}\n")
                (tools / name).chmod(0o755)
            digest = DIGEST[family](f"{content}\n".encode()).hexdigest()
            script = "set -euo pipefail; " + role_vars("host_baseline")["_host_baseline_sysctl_fetch"][family]
            done = subprocess.run(
                ["bash", "-c", script, "sh", "procps", "/etc/sysctl.conf", VERSION[family].format(installed), digest],
                cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=bounds.CHILD,
                env={"PATH": f"{tools}:{host_guard.path('/usr/bin:/bin')}", "HELD": held},
            )  # fmt: skip
            shipped = work / "shipped"
            return done.returncode, shipped.read_text() if shipped.exists() else "", done.stderr

    def test_the_installed_build_where_it_is_still_there(self):
        for family in TOOLS:
            self.assertEqual(self.fetch(family, "1=old 2=new")[:2], (0, "old\n"), family)

    def test_another_build_that_ships_the_same_file(self):
        for family in TOOLS:
            self.assertEqual(self.fetch(family, "2=new 3=old")[:2], (0, "old\n"), family)

    def test_none_that_does_says_what_to_do(self):
        for family in TOOLS:
            rc, _shipped, said = self.fetch(family, "2=new")
            self.assertEqual(rc, 1, family)
            self.assertIn("ships /etc/sysctl.conf as", said)
            self.assertIn("upgrade procps first", said)


if __name__ == "__main__":
    unittest.main()
