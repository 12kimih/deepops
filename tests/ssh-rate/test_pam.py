"""roles/ssh_rate under a real sshd and PAM, in a throwaway container (unprivileged, bound
to 127.0.0.1, removed after): the profile as pam-auth-update writes it, the gate and
cluster_tools.ssh_rate, on each Ubuntu deepops deploys to. Opt in with
DEEPOPS_CONTAINER_TESTS=1 (it needs Docker and downloads Ubuntu's openssh-server); the decision itself is tests/cluster-tools-lib/
test_ssh_rate.py.

Proven here, as before the first deploy (2026-11-28): below the level a login goes in,
past it one is refused; a key login sees "Connection closed", a password login the
message; an exempt account and another PAM service (su) are never refused; the channels
of a ControlMaster connection count once; a broken config, a hung decision and a
missing interpreter or a missing gate let the login in; a retrying client's block grows to its cap; warn
mode refuses no one."""

import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import ansible_yaml  # noqa: E402
import bounds  # noqa: E402
import containers  # noqa: E402
import host_guard  # noqa: E402
import package_release  # noqa: E402
import platform_images  # noqa: E402
from ansible_yaml import role_variables  # noqa: E402
from cluster_tools import site, ssh_rate  # noqa: E402

NAME = "deepops-ssh-rate-test"
PORT = 22922
# What this suite sets of the role's configuration: a level a few logins reach, short blocks.
SET = {"mode": "refuse", "refuse_sessions": 4, "block_minutes": 1, "block_max_minutes": 3, "exempt_users": ["boss"],
       "textfile": "/run/ssh-rate.prom", "docs_url": "https://docs.example.invalid/start/connect/"}  # fmt: skip
PACKAGES = {"Debian": ["openssh-server", "python3"]}
DOCKERFILE = """RUN for u in kim:2001 boss:2002 lee:2003; do useradd -m -u ${u#*:} -s /bin/bash ${u%:*}; done \\
    && echo 'kim:pw-kim-1' | chpasswd && mkdir -p /run/sshd /etc/cluster-tools /usr/local/libexec
COPY lib /opt/lib
COPY ssh-rate ssh-rate-gate /usr/local/libexec/
COPY ssh-rate.json cluster.json /etc/cluster-tools/
COPY deepops-ssh-rate /usr/share/pam-configs/
COPY id.pub /keys/id.pub
RUN chmod 0755 /usr/local/libexec/ssh-rate /usr/local/libexec/ssh-rate-gate \\
    && for u in kim boss lee; do install -d -o $u -m 700 /home/$u/.ssh; \\
       install -o $u -m 600 /keys/id.pub /home/$u/.ssh/authorized_keys; done \\
    && pam-auth-update --force --enable deepops-ssh-rate \\
    && printf 'PasswordAuthentication yes\\nUsePAM yes\\n' > /etc/ssh/sshd_config.d/test.conf \\
    && { ! /usr/sbin/sshd -T | grep -q '^persourcepenalties' || echo 'PerSourcePenalties no' >> /etc/ssh/sshd_config.d/test.conf; }
CMD ["/bin/sh", "-c", "mkdir -p /run/sshd && exec /usr/sbin/sshd -D -e"]
"""


def config():
    """The configuration roles/ssh_rate writes, with SET over it. A copy of its own fell behind
    the role: the decision could not run by it, and every login went in (2026-12-28)."""
    v = {**role_variables("ssh_rate"), "cluster_info": {}}
    return {
        name: SET[name] if name in SET else ansible_yaml.render(value, v)
        for name, value in v["_ssh_rate_cfg"].items()
    }


def files():
    """{a file of /etc/cluster-tools: its text}, all the decision reads there."""
    return {"ssh-rate.json": json.dumps(config()), "cluster.json": json.dumps({"service_uids": []})}


def render(template, values):
    text = (ROOT / "roles/ssh_rate/templates" / template).read_text()
    for name, value in values.items():
        text = text.replace("{{ " + name + " }}", value)
    return text.replace("{{ ansible_managed | comment }}", "# test")


def context(ctx, platform):
    """Write into CTX what the image of PLATFORM is built from."""
    package_release.into(ctx / "lib")
    (ctx / "ssh-rate").write_text('#!/usr/bin/python3 -I\nimport sys\nsys.path.insert(0, "/opt/lib")\n'
                                  "from cluster_tools.ssh_rate import main\nsys.exit(main())\n")  # fmt: skip
    paths = {"_ssh_rate_command": "/usr/local/libexec/ssh-rate", "_ssh_rate_config": "/etc/cluster-tools/ssh-rate.json",
             "_ssh_rate_gate": "/usr/local/libexec/ssh-rate-gate"}  # fmt: skip
    (ctx / "ssh-rate-gate").write_text(render("ssh-rate-gate.j2", paths))
    (ctx / "deepops-ssh-rate").write_text(render("pam-profile.j2", paths))
    for name, text in files().items():
        (ctx / name).write_text(text)
    (ctx / "Dockerfile").write_text(platform_images.dockerfile(platform, PACKAGES) + DOCKERFILE)


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class Pam:
    """The tests, run on each Ubuntu (PLATFORM, a key of deepops_platforms) below."""

    PLATFORM = ""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="ssh-rate-")
        ctx = Path(cls.dir)
        context(ctx, cls.PLATFORM)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(ctx / "id")], check=True)
        containers.docker("build", "-q", "-t", NAME, str(ctx), check=True, capture_output=True)
        containers.docker("run", "-d", "--rm", "--name", NAME, "-p", f"127.0.0.1:{PORT}:22", NAME,
                       check=True, capture_output=True)  # fmt: skip
        # A short control path: a socket path is at most 104 bytes.
        cls.control = tempfile.mktemp(prefix="srcm-", dir="/tmp")  # noqa: S306 - ssh makes the socket itself

    @classmethod
    def tearDownClass(cls):
        containers.docker("stop", NAME, capture_output=True)
        containers.docker("rmi", "-f", NAME, capture_output=True)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def ssh(self, user, *extra, command="true"):
        argv = [host_guard.real("ssh"), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-i", f"{self.dir}/id", "-p", str(PORT), *extra,
                f"{user}@127.0.0.1", command]  # fmt: skip
        if not any(e.startswith("ControlPath=") for e in extra):  # a new connection each time
            argv[1:1] = ["-o", "ControlMaster=no", "-o", "ControlPath=none"]
        return subprocess.run(argv, capture_output=True, text=True, timeout=bounds.CHILD)

    def inside(self, script):
        return containers.docker("exec", NAME, "sh", "-c", script, capture_output=True, text=True)

    def state(self, user):
        return json.loads(self.inside(f"cat /run/deepops/ssh-rate/{user}").stdout or "{}")

    def reset(self, *users, block=False):
        for user in users:
            data = {"blocked_until": 9999999999, "block_start": 9999999000} if block else {}
            self.inside(f"echo '{json.dumps(data)}' > /run/deepops/ssh-rate/{user}")

    def test_1_past_the_level_a_new_login_is_refused_and_what_each_login_sees(self):
        self.inside("mkdir -p /run/deepops/ssh-rate")
        self.reset("kim")
        self.assertEqual([self.ssh("kim").returncode for _ in range(4)], [0, 0, 0, 0])
        refused = self.ssh("kim")
        self.assertEqual(refused.returncode, 255)
        self.assertNotIn("새 SSH 접속", refused.stderr, "a key login sees no PAM message")
        if shutil.which("sshpass"):
            password = subprocess.run(
                ["sshpass", "-p", "pw-kim-1", host_guard.real("ssh"), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                 "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password", "-p", str(PORT),
                 "kim@127.0.0.1", "true"], capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
            self.assertIn(ssh_rate.REFUSED, password.stderr, "a password login sees the message")

    def test_2_exempt_accounts_and_other_services_are_never_refused(self):
        self.reset("kim", block=True)
        self.assertEqual({self.ssh("boss").returncode for _ in range(8)}, {0})
        self.assertEqual(self.inside("for i in 1 2 3 4 5 6; do su kim -c true || exit 1; done").returncode, 0)

    def test_3_controlmaster_channels_count_once(self):
        self.reset("lee")
        master = self.ssh("lee", "-o", "ControlMaster=yes", "-o", f"ControlPath={self.control}",
                          "-o", "ControlPersist=60", "-fN", command="")  # fmt: skip
        self.assertEqual(master.returncode, 0, master.stderr)
        try:
            for _ in range(8):
                self.assertEqual(
                    self.ssh("lee", "-o", "ControlMaster=no", "-o", f"ControlPath={self.control}").returncode,
                    0,
                )
            self.assertEqual(len(self.state("lee")["sessions"]), 1)
        finally:
            self.ssh("lee", "-o", f"ControlPath={self.control}", "-O", "exit", command="")

    def test_4_a_broken_decision_lets_the_login_in(self):
        self.reset("kim", block=True)
        self.assertEqual(self.ssh("kim").returncode, 255, "blocked")
        for broken, restore in (
            ("cp /etc/cluster-tools/ssh-rate.json /tmp/c && echo '{bad' > /etc/cluster-tools/ssh-rate.json",
             "cp /tmp/c /etc/cluster-tools/ssh-rate.json"),
            ("cp /usr/local/libexec/ssh-rate /tmp/h && printf '#!/bin/sh\\nsleep 30\\n' > /usr/local/libexec/ssh-rate",
             "cp /tmp/h /usr/local/libexec/ssh-rate"),
            ("p=$(readlink -f /usr/bin/python3) && echo $p > /tmp/py.path && mv $p /tmp/py", "mv /tmp/py $(cat /tmp/py.path)"),
        ):  # fmt: skip
            with self.subTest(broken=broken):
                self.inside(broken)
                try:
                    self.assertEqual(self.ssh("kim").returncode, 0)
                finally:
                    self.inside(restore)
        self.assertEqual(self.ssh("kim").returncode, 255, "restored: blocked again")

    def test_4b_a_missing_gate_lets_the_login_in(self):
        """The PAM line runs the gate only when it is there: a gate removed by hand, a half
        run or a rename never refuses anyone (2026-11-20's lockout class)."""
        self.reset("kim", block=True)
        self.inside("mv /usr/local/libexec/ssh-rate-gate /tmp/gate")
        try:
            self.assertEqual(self.ssh("kim").returncode, 0)
            self.inside(
                "cp /tmp/gate /usr/local/libexec/ssh-rate-gate && chmod 0644 /usr/local/libexec/ssh-rate-gate"
            )
            self.assertEqual(self.ssh("kim").returncode, 0, "there but not executable")
        finally:
            self.inside(
                "mv /tmp/gate /usr/local/libexec/ssh-rate-gate && chmod 0755 /usr/local/libexec/ssh-rate-gate"
            )
        self.assertEqual(self.ssh("kim").returncode, 255, "back: blocked again")

    def test_5_a_retrying_client_is_kept_out_up_to_the_cap(self):
        self.reset("kim")
        for _ in range(4):
            self.ssh("kim")
        self.ssh("kim")
        first = self.state("kim")
        for _ in range(12):
            self.ssh("kim")
        later = self.state("kim")
        self.assertEqual(round(first["blocked_until"] - first["block_start"]), 60)
        self.assertEqual(
            round(later["blocked_until"] - later["block_start"]), 180, "extended to block_max_minutes"
        )

    def test_6_warn_mode_refuses_no_one(self):
        self.reset("kim", block=True)
        self.inside('sed -i \'s/"mode": "refuse"/"mode": "warn"/\' /etc/cluster-tools/ssh-rate.json')
        try:
            self.assertEqual({self.ssh("kim").returncode for _ in range(6)}, {0})
        finally:
            self.inside('sed -i \'s/"mode": "warn"/"mode": "refuse"/\' /etc/cluster-tools/ssh-rate.json')


platform_images.each(globals(), Pam, "Debian")


class Files(unittest.TestCase):
    """Run everywhere, unlike the suite above: a login let in for a file the decision lacks looks
    like one let in by the rule."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = Path(tmp.name)
        context(self.ctx, "ubuntu-26.04")

    def test_the_decision_refuses_by_the_files_the_suite_gives_it(self):
        cfg = {**ssh_rate.load_config(str(self.ctx / "ssh-rate.json")), "state_dir": str(self.ctx / "state")}
        kim = pwd.struct_passwd(("kim", "x", 2001, 2001, "", "/home/kim", "/bin/bash"))
        with mock.patch.object(site, "PATH", str(self.ctx / "cluster.json")), \
                mock.patch.object(ssh_rate.pwd, "getpwnam", return_value=kim):  # fmt: skip
            answers = [
                ssh_rate.account(cfg, "kim", 1000 + i) or ssh_rate.session(cfg, "kim", 1000 + i)
                for i in range(5)
            ]
        self.assertEqual(answers, [0, 0, 0, 0, ssh_rate.REFUSE])

    def test_the_program_starts_from_the_package_the_suite_gives_it(self):
        text = (self.ctx / "ssh-rate").read_text().replace("/opt/lib", str(self.ctx / "lib"))
        env = {**os.environ, "PAM_SERVICE": "su"}
        done = subprocess.run([sys.executable, "-I", "-", str(self.ctx / "ssh-rate.json"), "account"], input=text,
                              env=env, capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
        self.assertEqual((done.returncode, done.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
