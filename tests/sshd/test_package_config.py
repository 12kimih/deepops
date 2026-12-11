"""The RHEL family's sshd configuration files put back as the package ships them
(roles/sshd/tasks/package_config.yml): rpm -V's report read for the %config files whose
content changed or that are gone (plugins/filter/rpm.py), and those files read from the
installed version's own package (roles/sshd/files/package-config), here with stand-ins
for rpm, dnf and rpm2archive on PATH."""

import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import in_tree  # noqa: E402

rpm = in_tree.load("plugins/filter/rpm.py")
SCRIPT = ROOT / "roles/sshd/files/package-config"
_loader = importlib.machinery.SourceFileLoader("package_config", str(SCRIPT))
_spec = importlib.util.spec_from_loader("package_config", _loader)
package_config = importlib.util.module_from_spec(_spec)
_loader.exec_module(package_config)

# rpm -V --nomtime openssh-server on a host whose files were edited, removed, or only
# had their mode changed (Rocky Linux 9's layout).
VERIFY = [
    "S.5......  c /etc/ssh/sshd_config",
    "..5......  c /etc/ssh/sshd_config.d/50-redhat.conf",
    ".M.......  c /etc/ssh/sshd_config.d/40-redhat-crypto-policies.conf",
    "missing    c /etc/sysconfig/sshd",
    "missing    c /etc/ssh/sshd_config.d/45-gone.conf",
    "S.5......    /usr/sbin/sshd",
    "......G..  c /etc/pam.d/sshd",
    # As rpm -V prints a file it could not read (not run as root).
    "missing   c /etc/ssh/sshd_config.d/44-unread.conf (Permission denied)",
]


class Verify(unittest.TestCase):
    def test_content_changed_or_gone_config_files_under_the_prefix(self):
        self.assertEqual(
            rpm.rpm_config_changed(VERIFY, "/etc/ssh/sshd_config"),
            [
                "/etc/ssh/sshd_config",
                "/etc/ssh/sshd_config.d/50-redhat.conf",
                "/etc/ssh/sshd_config.d/45-gone.conf",
                "/etc/ssh/sshd_config.d/44-unread.conf",
            ],
        )

    def test_a_mode_owner_or_binary_change_is_not_one_and_nothing_is_nothing(self):
        self.assertEqual(rpm.rpm_config_changed(VERIFY, "/etc/pam.d/"), [])
        self.assertEqual(rpm.rpm_config_changed(VERIFY, "/usr/"), [], "not a %config file")
        self.assertEqual(rpm.rpm_config_changed([], "/"), [])
        self.assertEqual(rpm.rpm_config_changed(None), [])
        self.assertEqual(rpm.rpm_config_changed(["package openssh-server is not installed"]), [])


def tar_bytes(files, prefix="./"):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for path, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(prefix + path.lstrip("/"))
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        info = tarfile.TarInfo("./etc/ssh/sshd_config.d")
        info.type = tarfile.DIRTYPE
        archive.addfile(info)
    return out.getvalue()


SHIPPED = {
    "/etc/ssh/sshd_config": "Include /etc/ssh/sshd_config.d/*.conf\nAuthorizedKeysFile .ssh/authorized_keys\n",
    "/etc/ssh/sshd_config.d/50-redhat.conf": "UsePAM yes\nPrintMotd no\n",
    "/usr/sbin/sshd": "binary",
}


class Archive(unittest.TestCase):
    def test_only_the_paths_asked_for(self):
        wanted = ["/etc/ssh/sshd_config.d/50-redhat.conf"]
        got = package_config.files_from_archive(io.BytesIO(tar_bytes(SHIPPED)), wanted)
        self.assertEqual(got, {wanted[0]: SHIPPED[wanted[0]]})

    def test_members_without_the_leading_dot(self):
        got = package_config.files_from_archive(
            io.BytesIO(tar_bytes(SHIPPED, prefix="")), ["/etc/ssh/sshd_config"]
        )
        self.assertEqual(got, {"/etc/ssh/sshd_config": SHIPPED["/etc/ssh/sshd_config"]})


class Fetch(unittest.TestCase):
    """The script as Ansible runs it, with rpm, dnf and rpm2archive standing in: the
    installed version is fetched once, its directory removed, a failure named."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        (self.dir / "payload").write_bytes(tar_bytes(SHIPPED))
        self.log = self.dir / "log"
        self.tool("rpm", f"""\
            echo "rpm $*" >> {self.log}
            echo openssh-server-9.9p1-17.el9.x86_64
            """)  # fmt: skip
        # dnf reinstall --downloadonly --downloaddir DIR NEVRA: the package file in DIR.
        self.tool("dnf", f"""\
            echo "dnf $*" >> {self.log}
            [ -e {self.dir}/no-repo ] && {{ echo "Error: No package available." >&2; exit 1; }}
            while [ "$1" != --downloaddir ]; do shift; done
            echo "$2" > {self.dir}/downloaddir
            cp {self.dir}/payload "$2/openssh-server-9.9p1-17.el9.x86_64.rpm"
            """)  # fmt: skip
        self.tool("rpm2archive", 'test "$1" = - && exec cat')

    def tearDown(self):
        self._tmp.cleanup()

    def tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + textwrap.dedent(body))
        path.chmod(0o755)

    def run_script(self, *paths):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}
        return subprocess.run([sys.executable, str(SCRIPT), "openssh-server", *paths], env=env,
                              capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def test_the_files_of_the_installed_version_and_nothing_left(self):
        done = self.run_script("/etc/ssh/sshd_config", "/etc/ssh/sshd_config.d/50-redhat.conf")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(
            json.loads(done.stdout),
            {k: v for k, v in SHIPPED.items() if k.startswith("/etc/")},
        )
        log = self.log.read_text()
        self.assertIn("reinstall --downloadonly --downloaddir", log)
        self.assertIn("openssh-server-9.9p1-17.el9.x86_64", log.splitlines()[-1], "the installed version")
        self.assertFalse(Path((self.dir / "downloaddir").read_text().strip()).exists(), "its directory goes")

    def test_a_version_no_repository_has_and_a_path_not_shipped_are_named(self):
        done = self.run_script("/etc/ssh/not-shipped.conf")
        self.assertEqual(done.returncode, 1)
        self.assertIn("ships no /etc/ssh/not-shipped.conf", done.stdout)
        (self.dir / "no-repo").touch()
        done = self.run_script("/etc/ssh/sshd_config")
        self.assertEqual(done.returncode, 1)
        self.assertIn("could not fetch openssh-server-9.9p1-17.el9.x86_64", done.stdout)
        self.assertIn("No package available", done.stdout)

    def test_usage(self):
        self.assertEqual(package_config.main(["openssh-server"]), 2)


if __name__ == "__main__":
    unittest.main()
