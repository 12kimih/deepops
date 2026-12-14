"""cluster_tools.ldap_backup: its checks, and a restore with OpenLDAP's own slapadd and
slapcat where they are installed (a configuration made from Ubuntu's initial cn=config,
a tree of two people), kept off any live database; on 389 Directory Server, a set read
back without loading it."""

import contextlib
import gzip
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import config  # noqa: E402
from cluster_tools import ldap_backup as lb  # noqa: E402

SUFFIX = "dc=example,dc=internal"
INIT = Path("/usr/share/slapd/slapd.init.ldif")
TREE = f"""dn: {SUFFIX}
objectClass: dcObject
objectClass: organization
o: Example
dc: example

dn: ou=people,{SUFFIX}
objectClass: organizationalUnit
ou: people

dn: uid=alice,ou=people,{SUFFIX}
objectClass: account
uid: alice

dn: uid=bob,ou=people,{SUFFIX}
objectClass: account
uid: bob
"""


def cfg(**over):
    return {"weekly_day": 7, "textfile_dir": "/run/t", "textfile": "ldap-backup.prom", "work_dir": "/var/lib/x",
            "metrics_file": "/var/lib/k/ldap-backup.prom", "step_timeout": 60, "suffix": SUFFIX,
            "destinations": [{"path": "/backup"}], **over}  # fmt: skip


class Config(unittest.TestCase):
    def load(self, value):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(value, f)
            f.flush()
            return lb.load_config(f.name)

    def test_a_good_config(self):
        self.assertEqual(self.load(cfg())["suffix"], SUFFIX)

    def test_what_it_refuses(self):
        for bad in (cfg(destinations=[]), cfg(destinations=[{"path": "rel"}]), cfg(weekly_day=0),
                    cfg(destinations=[{"path": "/b", "daily": 0}]), cfg(suffix="")):  # fmt: skip
            with self.assertRaises(config.ConfigError):
                self.load(bad)


class DirsrvConfig(Config):
    def test_a_389_config_names_its_instance(self):
        got = self.load(cfg(server="389ds", instance="deepops"))
        self.assertEqual(
            (got["server"], got["instance"], lb.dumps(got)), ("389ds", "deepops", lb.DIRSRV_DUMPS)
        )
        self.assertEqual((self.load(cfg())["server"], lb.dumps(self.load(cfg()))), ("openldap", lb.DUMPS))
        for bad in (cfg(server="389ds"), cfg(server="389ds", instance="a/b"), cfg(server="ad")):
            with self.assertRaises(config.ConfigError):
                self.load(bad)


class DirsrvReadBack(unittest.TestCase):
    CONF = f"dn: cn=userroot,cn=ldbm database,cn=plugins,cn=config\nnsslapd-suffix: {SUFFIX}\n".encode()

    def problems(self, conf, data):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for name, body in zip(lb.DIRSRV_DUMPS, (conf, data)):
                (d / name).write_bytes(gzip.compress(body))
            scratch = d / "server"
            scratch.mkdir()
            got = lb.restore(cfg(server="389ds", instance="deepops"), d, scratch, 60)
            self.assertEqual(list(scratch.iterdir()), [], "nothing is loaded")
            return got

    def test_a_good_set(self):
        self.assertEqual(self.problems(self.CONF, TREE.encode()), [])

    def test_what_a_set_must_hold(self):
        self.assertEqual(
            self.problems(b"dn: cn=config\n", TREE.split("\ndn: uid=alice")[0].encode()),
            [
                f"{lb.DIRSRV_DUMPS[0]}: no backend serves {SUFFIX}",
                f"{lb.DIRSRV_DUMPS[1]}: no one under ou=people",
            ],
        )
        self.assertIn(f"{lb.DIRSRV_DUMPS[1]}: no top entry {SUFFIX}",
                      self.problems(self.CONF, TREE.split("\n\n", 1)[1].encode()))  # fmt: skip


class Entries(unittest.TestCase):
    def test_counts_entries_plain_and_base64(self):
        self.assertEqual(lb.entries(TREE.encode() + b"\ndn:: Y249w6k=\ncn: x\n"), 5)


class Restore(unittest.TestCase):
    def test_a_dump_without_one_database_directory_is_not_restored(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "set").mkdir()
            (d / "set" / lb.DUMPS[0]).write_bytes(gzip.compress(b"dn: cn=config\n"))
            (d / "set" / lb.DUMPS[1]).write_bytes(gzip.compress(TREE.encode()))
            problems = lb.restore(cfg(), d / "set", d, 60)
        self.assertIn("olcDbDirectory", problems[0])

    @unittest.skipUnless(INIT.exists() and shutil.which("slapadd", path="/usr/sbin") and shutil.which("slapcat", path="/usr/sbin"),
                         "needs OpenLDAP's slapd package")  # fmt: skip
    def test_a_set_restores_into_the_scratch_directory_only(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            live = d / "live"
            (live / "slapd.d").mkdir(parents=True)
            (live / "db").mkdir()
            init = INIT.read_text().replace("@SUFFIX@", SUFFIX).replace("/var/lib/ldap", str(live / "db"))
            init = "\n".join(line for line in init.splitlines() if not line.startswith("olcRootPW:")) + "\n"
            (live / "init.ldif").write_text(init)
            run = dict(check=True, capture_output=True)
            subprocess.run(
                ["/usr/sbin/slapadd", "-n0", "-F", str(live / "slapd.d"), "-l", str(live / "init.ldif")],
                **run,
            )
            conf = subprocess.run(["/usr/sbin/slapcat", "-n0", "-F", str(live / "slapd.d")], **run).stdout
            (d / "set").mkdir()
            (d / "set" / lb.DUMPS[0]).write_bytes(gzip.compress(conf))
            (d / "set" / lb.DUMPS[1]).write_bytes(gzip.compress(TREE.encode()))
            (d / "server").mkdir()
            path = "/usr/sbin:/usr/bin:/bin"
            with unittest.mock.patch.dict("os.environ", {"PATH": path}):
                self.assertEqual(lb.restore(cfg(), d / "set", d / "server", 60), [])
            self.assertEqual(
                sorted(p.name for p in (live / "db").iterdir()), [], "the live database stays empty"
            )
            self.assertTrue((d / "server" / "db" / "data.mdb").exists())

            (d / "server2").mkdir()
            (d / "set" / lb.DUMPS[1]).write_bytes(
                gzip.compress(TREE.split("\ndn: ou=people")[0].encode() + b"\n")
            )
            with unittest.mock.patch.dict("os.environ", {"PATH": path}):
                problems = lb.restore(cfg(), d / "set", d / "server2", 60)
            self.assertEqual(problems, ["no one under ou=people in the restored tree"])


class Main(unittest.TestCase):
    def test_usage(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lb.main(["nope", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
