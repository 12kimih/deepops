"""A throwaway slapd for tests, started as the test's own user and stopped after.

    with throwaway_slapd.Slapd("dc=example,dc=internal") as server:
        server.ldapi       # ldapi:// URL of its socket (SASL EXTERNAL: server.operator)
        server.ldap        # ldap://127.0.0.1:<port>/ (StartTLS with server.ca)
        server.configure(entries)   # roles/ldap_server's tasks, over server.ldapi

Its configuration is the package's own first one (/usr/share/slapd/slapd.init.ldif, what
slapd's postinst loads), with the paths moved into a temporary directory and the test's
user where it names root's local socket identity, so a role's cn=config entries apply
to it as on a host. It listens on its socket and on 127.0.0.1 only.

slapd runs as a copy of the packaged binary: the AppArmor profile Ubuntu ships for
/usr/sbin/slapd lets it write its database and socket under /var/lib/ldap and
/run/slapd only, which a test's own user cannot write; the copy runs with that user's
rights and no more. Needs slapd, ldap-utils, openssl, and python3-ldap for the system
Python (roles/ldap_server's module runs there, as on a host).
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import bounds

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

SLAPD = Path("/usr/sbin/slapd")
INIT = Path("/usr/share/slapd/slapd.init.ldif")
SYSTEM_PYTHON = "/usr/bin/python3"
ROOT_IDENTITY = "gidNumber=0+uidNumber=0,cn=peercred,cn=external,cn=auth"


def missing():
    """Why a throwaway slapd cannot start here, or ""."""
    for tool in ("ldapwhoami", "ldappasswd", "ldapmodify", "openssl"):
        if not shutil.which(tool):
            return f"{tool} is not installed"
    if not (SLAPD.is_file() and INIT.is_file()):
        return "slapd is not installed"
    probe = subprocess.run([SYSTEM_PYTHON, "-c", "import ldap"], capture_output=True, timeout=bounds.CHILD)
    if probe.returncode != 0:
        return "python3-ldap is not installed"
    return ""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Slapd:
    def __init__(self, suffix):
        self.suffix = suffix
        self.operator = f"gidNumber={os.getgid()}+uidNumber={os.getuid()},cn=peercred,cn=external,cn=auth"

    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="slapd-"))
        try:
            self._start()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        proc = getattr(self, "proc", None)
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=bounds.CHILD)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if getattr(self, "log", None):
            self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, *argv, check=True, input=None):
        return subprocess.run(argv, capture_output=True, text=True, check=check, input=input,
                              timeout=bounds.CHILD)  # fmt: skip

    def _tls(self):
        d = self.dir / "tls"
        d.mkdir()
        self.ca, key, csr, self.cert, self.key = (
            d / n for n in ("ca.crt", "ca.key", "s.csr", "s.crt", "s.key")
        )
        ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]
        self.run("openssl", "req", "-x509", *ec, "-keyout", str(key), "-out", str(self.ca), "-days", "1",
                 "-subj", "/CN=test CA")  # fmt: skip
        self.run("openssl", "req", "-new", *ec, "-keyout", str(self.key), "-out", str(csr),
                 "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1")  # fmt: skip
        self.run("openssl", "x509", "-req", "-in", str(csr), "-CA", str(self.ca), "-CAkey", str(key),
                 "-out", str(self.cert), "-days", "1", "-copy_extensions", "copyall")  # fmt: skip

    def _start(self):
        for sub in ("conf", "db", "run"):
            (self.dir / sub).mkdir()
        self.binary = self.dir / "slapd"
        shutil.copy2(SLAPD, self.binary)
        self._tls()
        init = (
            INIT.read_text()
            .replace("@SUFFIX@", self.suffix)
            .replace("/var/run/slapd", str(self.dir / "run"))
            .replace("/var/lib/ldap", str(self.dir / "db"))
            .replace(ROOT_IDENTITY, self.operator)
        )
        # The install sets an administrator password the role then removes (olcRootPW: []).
        init = "\n".join(line for line in init.splitlines() if not line.startswith("olcRootPW:")) + "\n"
        conf = str(self.dir / "conf")
        self.run(str(self.binary), "-T", "add", "-n0", "-F", conf, input=init)
        top = self.suffix.split(",")[0].split("=")[1]
        base = f"dn: {self.suffix}\nobjectClass: dcObject\nobjectClass: organization\no: Test\ndc: {top}\n"
        self.run(str(self.binary), "-T", "add", "-n1", "-F", conf, input=base)
        sock = str(self.dir / "run" / "ldapi")
        self.ldapi = "ldapi://" + urllib.parse.quote(sock, safe="")
        self.port = free_port()
        self.ldap = f"ldap://127.0.0.1:{self.port}/"
        self.log = open(self.dir / "slapd.log", "w")
        # "-d ... even with a zero argument, slapd will not fork" (slapd(8)).
        self.proc = subprocess.Popen([str(self.binary), "-F", conf, "-h", f"{self.ldapi} {self.ldap}", "-d", "0"],
                                     stdout=self.log, stderr=subprocess.STDOUT)  # fmt: skip
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("slapd stopped: " + (self.dir / "slapd.log").read_text())
            if self.run("ldapwhoami", "-Q", "-Y", "EXTERNAL", "-H", self.ldapi, check=False).returncode == 0:
                return
            time.sleep(0.2)
        raise RuntimeError("slapd did not answer on its socket")

    def play(self, tasks, variables, check=True):
        """Run TASKS (YAML text: tasks of a localhost play, with roles/ldap_server's
        defaults and vars loaded and its ldap_tree module talking to this server) with
        VARIABLES as extra vars; the completed process."""
        play = self.dir / "play.yml"
        play.write_text(
            "- hosts: localhost\n  gather_facts: false\n"
            "  vars_files:\n"
            f"    - {ROOT}/roles/ldap_server/defaults/main.yml\n"
            f"    - {ROOT}/roles/ldap_server/vars/main.yml\n"
            f"  module_defaults:\n    ldap_tree:\n      uri: {json.dumps(self.ldapi)}\n"
            "  tasks:\n" + tasks
        )
        extra = self.dir / "vars.json"
        extra.write_text(json.dumps({
            "ansible_python_interpreter": SYSTEM_PYTHON,
            "ldap_suffix": self.suffix,
            "ldap_server_root": self.operator,
            # The role's slapd, reached at this server's socket (ldap_server_kind is
            # otherwise the host's family's).
            "ldap_server_kind": "openldap",
            "ldap_server_uri": self.ldapi,
            "ldap_ca_file": str(self.ca),
            "ldap_server_tls_dir": str(self.cert.parent),
            # The only server, unless the test names another (roles/directory_defaults).
            "ldap_server_hosts": ["localhost"],
            "ldap_server_host": "localhost",
            **variables,
        }))  # fmt: skip
        # The role names the server's files server.crt and server.key.
        for src, name in ((self.cert, "server.crt"), (self.key, "server.key")):
            target = self.cert.parent / name
            if not target.exists():
                target.symlink_to(src)
        argv = [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
                str(play), "-e", f"@{extra}"]  # fmt: skip
        env = unrecorded.env(
            ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_LIBRARY=str(ROOT / "roles/ldap_server/library")
        )
        done = subprocess.run(
            argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT
        )
        if check and done.returncode != 0:
            raise AssertionError(done.stdout + done.stderr)
        return done
