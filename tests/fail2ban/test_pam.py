"""roles/fail2ban under a real sshd, PAM and fail2ban, in a throwaway container
(unprivileged, bound to 127.0.0.1, removed after): the role's PAM profile as
pam-auth-update writes it, its mark, its jail drop-in, and fail2ban's own package at the
role's pin, reading sshd's log through rsyslog, on each Ubuntu deepops deploys to. Opt in with DEEPOPS_CONTAINER_TESTS=1 (it
needs Docker and downloads Ubuntu's packages and fail2ban's).

Proven here: logins refused by PAM's account stage after the right password (pam_nologin
here; the SSH rate gate and pam_slurm_adopt refuse there too) are logged "Failed
password" and count nothing; wrong passwords from the same address still ban it. The
pieces alone are tests/fail2ban/test_authenticated.py."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
import containers  # noqa: E402
import host_guard  # noqa: E402
import pinned_files  # noqa: E402
import platform_images  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

ROLE = ROOT / "roles/fail2ban"
NAME = "deepops-fail2ban-pam-test"
PORT = 22923
PASSWORD = "pw-kim-1"
MAXRETRY = 5
DOCKERFILE = """COPY fail2ban.deb /tmp/fail2ban.deb
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \\
    openssh-server rsyslog /tmp/fail2ban.deb >/dev/null && rm -rf /var/lib/apt/lists/* /tmp/fail2ban.deb
RUN useradd -m -u 2001 -s /bin/bash kim && echo 'kim:{password}' | chpasswd && mkdir -p /usr/local/libexec
COPY fail2ban-authenticated /usr/local/libexec/
COPY deepops-fail2ban /usr/share/pam-configs/
COPY deepops.local zz-test.local /etc/fail2ban/jail.d/
RUN chmod 0755 /usr/local/libexec/fail2ban-authenticated \\
    && pam-auth-update --force --enable deepops-fail2ban \\
    && printf 'PasswordAuthentication yes\\nUsePAM yes\\n' > /etc/ssh/sshd_config.d/test.conf \\
    && { ! /usr/sbin/sshd -T | grep -q '^persourcepenalties' || echo 'PerSourcePenalties no' >> /etc/ssh/sshd_config.d/test.conf; } \\
    && touch /var/log/auth.log && chown syslog:adm /var/log/auth.log
CMD ["sh", "-c", "mkdir -p /run/sshd && rsyslogd && fail2ban-client start >/dev/null && exec /usr/sbin/sshd -D"]
""".replace("{password}", PASSWORD)
# /run is made as the container starts: what a build left there is not in it with every builder.
# The container has no journal, nor the right to change its firewall: sshd's log is
# rsyslog's file, and a ban is fail2ban's record alone (the dummy action).
# The engine's port forwarding may show a client by the container's own address, which
# fail2ban ignores unless told.
TEST_LOCAL = """[DEFAULT]
ignoreself = false
banaction = dummy
banaction_all = dummy
[sshd]
backend = auto
logpath = /var/log/auth.log
"""


def fetch_package(dest):
    """fail2ban's own package at the role's pin."""
    variables = {**role_variables("fail2ban")}
    url, checksum = (render(variables[f"fail2ban_deb_{part}"], variables) for part in ("url", "checksum"))
    pinned_files.pinned(url, checksum, dest)


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class Pam:
    """The tests, run on each Ubuntu (PLATFORM, a key of deepops_platforms) below."""

    PLATFORM = ""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="fail2ban-pam-")
        cls.addClassCleanup(shutil.rmtree, cls.dir, ignore_errors=True)
        ctx = Path(cls.dir)
        fetch_package(ctx / "fail2ban.deb")
        variables = {**role_variables("network_defaults"), **role_variables("fail2ban"), "ansible_managed": "test",
                     "deepops_pam_configs_dir": "/usr/share/pam-configs", "fail2ban_ignoreip": ["198.51.100.0/24"],
                     "fail2ban_settings": {"bantime": -1, "findtime": "1h", "maxretry": MAXRETRY},
                     "fail2ban_web_log": "", "fail2ban_blocklist_file": ""}  # fmt: skip
        for template, name in (("fail2ban-authenticated.j2", "fail2ban-authenticated"),
                               ("pam-profile.j2", "deepops-fail2ban"), ("deepops.local.j2", "deepops.local")):  # fmt: skip
            (ctx / name).write_text(render((ROLE / "templates" / template).read_text(), variables))
        (ctx / "zz-test.local").write_text(TEST_LOCAL)
        (ctx / "Dockerfile").write_text(
            f"FROM {platform_images.PLATFORMS[cls.PLATFORM]['image']}\n{DOCKERFILE}"
        )
        askpass = ctx / "askpass"
        askpass.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_PASSWORD"\n')
        askpass.chmod(0o700)
        containers.docker("build", "-q", "-t", NAME, str(ctx), check=True, capture_output=True)
        cls.addClassCleanup(containers.docker, "rmi", "-f", NAME, capture_output=True)
        cls.addClassCleanup(containers.docker, "rm", "-f", NAME, capture_output=True)
        containers.docker("run", "-d", "--name", NAME, "-p", f"127.0.0.1:{PORT}:22", NAME,
                          check=True, capture_output=True)  # fmt: skip
        deadline = time.monotonic() + bounds.CHILD
        while (up := cls.inside("fail2ban-client ping && test -S /run/fail2ban/fail2ban.sock")).returncode:
            if time.monotonic() > deadline or "is not running" in up.stderr:
                said = containers.docker("logs", NAME, capture_output=True, text=True)
                raise AssertionError(
                    f"fail2ban did not start: {up.stdout}{up.stderr}\n{said.stdout}{said.stderr}"
                )
            time.sleep(1)

    @classmethod
    def inside(cls, script):
        return containers.docker("exec", NAME, "sh", "-c", script, capture_output=True, text=True)

    def login(self, password):
        env = {**os.environ, "SSH_ASKPASS": f"{self.dir}/askpass", "SSH_ASKPASS_REQUIRE": "force",
               "TEST_PASSWORD": password}  # fmt: skip
        argv = [host_guard.real("ssh"), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ControlMaster=no", "-o", "ControlPath=none",
                "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password",
                "-o", "NumberOfPasswordPrompts=1", "-p", str(PORT), "kim@127.0.0.1", "true"]  # fmt: skip
        return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=bounds.CHILD).returncode  # fmt: skip

    def status(self):
        """(total failed, banned addresses) of the sshd jail."""
        out = self.inside("fail2ban-client status sshd").stdout
        failed = int(re.search(r"Total failed:\s*(\d+)", out).group(1))
        banned = re.search(r"Banned IP list:\s*(.*)", out).group(1).split()
        return failed, banned

    def log_count(self, pattern):
        return int(self.inside(f"grep -c -- '{pattern}' /var/log/auth.log").stdout.strip() or 0)

    def settle(self, done):
        """The jail's status once DONE holds for it, fail2ban reading the log by polling."""
        deadline = time.monotonic() + 30
        while True:
            state = self.status()
            if done(state) or time.monotonic() > deadline:
                return state
            time.sleep(1)

    def test_1_refused_after_the_right_password_counts_nothing(self):
        self.inside("touch /etc/nologin")
        try:
            self.assertEqual([self.login(PASSWORD) for _ in range(MAXRETRY + 1)], [255] * (MAXRETRY + 1))
        finally:
            self.inside("rm -f /etc/nologin")
        # The path under test: each logged as a wrong password, then as the account's refusal.
        self.assertEqual(self.log_count("Failed password for kim"), MAXRETRY + 1)
        self.assertEqual(self.log_count("by PAM account configuration"), MAXRETRY + 1)
        # One wrong password after them: once fail2ban counts it, it has read every line
        # before it, and counted none of those.
        self.assertEqual(self.login("wrong"), 255)
        self.assertEqual(self.settle(lambda state: state[0] > 0), (1, []))
        self.assertEqual(self.inside("ls -A /run/deepops/fail2ban-authenticated").stdout.split(), [],
                         "each mark used up by its refusal")  # fmt: skip

    def test_2_wrong_passwords_still_ban(self):
        self.assertEqual([self.login("wrong") for _ in range(MAXRETRY - 1)], [255] * (MAXRETRY - 1))
        failed, banned = self.settle(lambda state: len(state[1]) > 0)
        self.assertEqual(failed, MAXRETRY)
        self.assertEqual(len(banned), 1, "the address the wrong passwords came from")


platform_images.each(globals(), Pam, "Debian")


if __name__ == "__main__":
    unittest.main()
