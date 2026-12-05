"""A real removal and purge, judged first: tiny packages built here, installed into a dpkg
root of the test's own (dpkg --root, no root needed), removed, then planned by
library/purge_plan and purged as tasks/purge.yml purges.

Each package's postrm does one thing a purge must never do to what a package that stays
has: stop its unit (by name and by an alias of it), kill its processes, delete its data,
delete its user. Each is left removed but not purged, with the reason, and a harmless
package is purged. Commands that would reach the host (systemctl, pkill, deluser, the
init system helpers) are fakes that only log; the dpkg run of a script the plan held shows
what it would have done. An installed package whose removal would restart another one's
unit is refused, one stopping its own unit is not.
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from sandbox_path import sandbox_path  # noqa: E402

plan_module = in_tree.load("roles/host_baseline/library/purge_plan.py")

TOOLS = [
    "sh",
    "dpkg",
    "dpkg-deb",
    "dpkg-query",
    "dpkg-split",
    "diff",
    "tar",
    "rm",
    "rmdir",
    "cat",
    "mkdir",
    "touch",
]
# What each package's postrm does at its purge, and what the plan must say of it.
BAD = {
    "stopper": ("systemctl stop keeper.service", "acts on keeper.service, which keeper ships"),
    "aliaser": ("invoke-rc.d keeper-alias stop", "acts on keeper-alias.service, which keeper ships"),
    "killer": ("pkill -u keeper keeperd", "is not known to stay within its own"),
    "wiper": ('rm -rf "$DPKG_ROOT/var/lib/keeper"', "touches /var/lib/keeper, which is not named after it"),
    "unuser": ("deluser --system keeper", "user keeper is not named after it"),
}
HARMLESS = """
rm -rf "$DPKG_ROOT/var/lib/tidy"
deb-systemd-helper purge 'tidy.service' >/dev/null || true
update-rc.d tidy remove >/dev/null
rmdir --ignore-fail-on-non-empty "$DPKG_ROOT/etc/tidy" 2>/dev/null || true
echo purged
"""
# What the fake systemctl answers: keeper.service runs, under an alias too.
FAKE_SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >> "$CALLS"
[ "$1" = --no-pager ] && shift
[ "$1" = show ] || exit 0
for u in "$@"; do
  case "$u" in
    keeper.service|keeper-alias.service)
      printf 'Id=keeper.service\nNames=keeper.service keeper-alias.service\nLoadState=loaded\nActiveState=active\nFragmentPath=/usr/lib/systemd/system/keeper.service\nSourcePath=\n\n' ;;
    selfstop.service)
      printf 'Id=selfstop.service\nNames=selfstop.service\nLoadState=loaded\nActiveState=active\nFragmentPath=/usr/lib/systemd/system/selfstop.service\nSourcePath=\n\n' ;;
    --*|show) ;;
    *) printf 'Id=%s\nNames=%s\nLoadState=not-found\nActiveState=inactive\nFragmentPath=\nSourcePath=\n\n' "$u" "$u" ;;
  esac
done
"""


class FakeModule:
    def __init__(self, **params):
        self.params, self.check_mode = params, False

    def fail_json(self, **result):
        raise AssertionError(result["msg"])


@unittest.skipUnless(shutil.which("dpkg") and shutil.which("dpkg-deb"), "needs dpkg")
class RealPurge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.root = self.d / "root"
        for sub in ("var/lib/dpkg/info", "var/lib/dpkg/updates", "var/lib/dpkg/triggers", "var/lib/keeper"):
            (self.root / sub).mkdir(parents=True)
        (self.root / "var/lib/dpkg/status").write_text("")
        (self.root / "var/lib/keeper/data").write_text("the staying package's data\n")
        fakes = self.d / "fakes"
        fakes.mkdir()
        self.calls = self.d / "calls"
        self.calls.write_text("")
        self.fake(fakes / "systemctl", FAKE_SYSTEMCTL)
        for name in (
            "pkill",
            "deluser",
            "invoke-rc.d",
            "update-rc.d",
            "deb-systemd-helper",
            "deb-systemd-invoke",
        ):
            self.fake(fakes / name, f'#!/bin/sh\necho "{name} $*" >> "$CALLS"\n')
        saved = {k: os.environ.get(k) for k in ("PATH", "CALLS")}
        os.environ.update(PATH=sandbox_path(fakes, TOOLS), CALLS=str(self.calls))
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])  # fmt: skip

    @staticmethod
    def fake(path, body):
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def build(self, name, postrm="", prerm="", files=None, conffiles=()):
        tree = self.d / "build" / name
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "DEBIAN" / "control").write_text(
            f"Package: {name}\nVersion: 1.0\nArchitecture: all\nMaintainer: test <test@example.invalid>\n"
            f"Description: a test package\n"
        )
        for path, text in (files or {}).items():
            (tree / path.lstrip("/")).parent.mkdir(parents=True, exist_ok=True)
            (tree / path.lstrip("/")).write_text(text)
        if conffiles:
            (tree / "DEBIAN" / "conffiles").write_text("".join(f"{c}\n" for c in conffiles))
        for kind, body in (("postrm", postrm), ("prerm", prerm)):
            if body:
                script = tree / "DEBIAN" / kind
                script.write_text(
                    f'#!/bin/sh\nset -e\nif [ "$1" = {"purge" if kind == "postrm" else "remove"} ]; then\n{body}\nfi\n'
                )
                script.chmod(0o755)
        deb = self.d / f"{name}.deb"
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "-b", str(tree), str(deb)], check=True, capture_output=True
        )
        return deb

    def dpkg(self, *args):
        return subprocess.run(
            ["dpkg", f"--root={self.root}", "--force-not-root", "--force-script-chrootless", "--force-bad-path",
             "--log=/dev/null", *args],
            capture_output=True, text=True, check=False,
        )  # fmt: skip

    def state(self, name):
        out = subprocess.run(["dpkg-query", f"--admindir={self.root}/var/lib/dpkg", "-W", "-f", "${db:Status-Abbrev}",
                              name], capture_output=True, text=True, check=False).stdout  # fmt: skip
        return out.strip() or "not installed"

    def plan(self, names=None):
        m = FakeModule(names=names, reviewed=[], root=str(self.root), admindir=None)
        removed, installed = plan_module.packages(m)
        chosen = removed if names is None else [n for n in removed + list(installed) if n in names]
        return plan_module.judged(m, chosen, [n for n in chosen if n in installed], installed, [])

    def test_each_bad_purge_is_left_and_said_and_the_harmless_one_purged(self):
        debs = [self.build("keeper", files={"/usr/lib/systemd/system/keeper.service": "[Service]\n"})]
        debs += [self.build(name, postrm=body, conffiles=[f"/etc/{name}.conf"], files={f"/etc/{name}.conf": "x\n"})
                 for name, (body, _why) in BAD.items()]  # fmt: skip
        debs.append(self.build("tidy", postrm=HARMLESS, conffiles=["/etc/tidy/tidy.conf"],
                               files={"/etc/tidy/tidy.conf": "x\n", "/var/lib/tidy/state": "x\n"}))  # fmt: skip
        done = self.dpkg("-i", *map(str, debs))
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        removed = [*BAD, "tidy"]
        self.assertEqual(self.dpkg("-r", *removed).returncode, 0)
        self.assertEqual({n: self.state(n) for n in removed}, {n: "rc" for n in removed})

        got = self.plan()
        self.assertEqual(got["purge"], ["tidy"])
        self.assertEqual(sorted(got["held"]), sorted(BAD))
        for name, (_body, why) in BAD.items():
            with self.subTest(package=name):
                self.assertTrue(any(why in reason for reason in got["held"][name]), got["held"][name])

        # tasks/purge.yml purges exactly what the plan proved.
        self.calls.write_text("")
        result = self.dpkg("--purge", *got["purge"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state("tidy"), "not installed")
        self.assertFalse((self.root / "var/lib/tidy").exists())
        self.assertEqual({n: self.state(n) for n in BAD}, {n: "rc" for n in BAD}, "left removed, not purged")
        self.assertTrue((self.root / "var/lib/keeper/data").exists())
        said = self.calls.read_text()
        self.assertNotIn("stop keeper", said)
        self.assertNotIn("pkill", said)
        self.assertNotIn("deluser", said)

        # What the plan held back, purged anyway: the scripts do reach the staying package.
        self.assertEqual(self.dpkg("--purge", "stopper", "wiper").returncode, 0)
        self.assertIn("systemctl stop keeper.service", self.calls.read_text())
        self.assertFalse((self.root / "var/lib/keeper").exists())

    def test_a_removal_acting_on_what_stays_is_refused_and_one_on_its_own_is_not(self):
        debs = [
            self.build("keeper", files={"/usr/lib/systemd/system/keeper.service": "[Service]\n"}),
            self.build("restarter", prerm="systemctl try-restart keeper.service"),
            self.build(
                "selfstop",
                prerm="deb-systemd-invoke stop selfstop.service",
                files={"/usr/lib/systemd/system/selfstop.service": "[Service]\n"},
            ),  # fmt: skip
        ]
        done = self.dpkg("-i", *map(str, debs))
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        got = self.plan(["restarter", "selfstop"])
        self.assertEqual(list(got["refused"]), ["restarter"])
        self.assertIn("acts on keeper.service, which keeper ships", got["refused"]["restarter"][0])
        self.assertEqual(got["purge"], ["selfstop"])


if __name__ == "__main__":
    unittest.main()
