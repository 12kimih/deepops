"""ldap_backup on both directory servers, their programs stand-ins that keep their data in files:
a backup, a restore test, and sets of every shape. How the sets are kept is judged in
slurm_backup's cases, whose code it is."""

import gzip
import json

from cases.slurm_backup import BOTH, MASKS, a_set
from judge import Case, held_by_another

SUFFIX = "dc=example,dc=internal"
CONFIG_DUMP, TREE_DUMP = "slapd-0.ldif.gz", "slapd-1.ldif.gz"
DIRSRV = ("dirsrv-config.ldif.gz", "dirsrv-data.ldif.gz")
TREE = f"dn: {SUFFIX}\nobjectClass: organization\n\ndn: ou=people,{SUFFIX}\nou: people\n\ndn: uid=alice,ou=people,{SUFFIX}\nuid: alice\n\ndn:: dWlkPeq5gA==\ncn: 이름\n"
CONF = "dn: cn=config\nolcArgsFile: /x\n\ndn: olcDatabase={1}mdb,cn=config\nolcDbDirectory: /var/lib/ldap\nolcSuffix: x\n"
CONF_389 = f"dn: cn=userroot,cn=ldbm database,cn=plugins,cn=config\nnsslapd-suffix: {SUFFIX}\n"
# What was loaded is given back; `back` in its place is a restore that went wrong.
SLAPCAT = """if [ "$1" = -n ]; then cat "live.$2"; else cat back 2>/dev/null || cat loaded.1; fi\n"""
SLAPADD = """for file; do :; done; n=0; case "$*" in *"-n 1"*) n=1 ;; esac; cat "$file" >"loaded.$n"; /usr/bin/ls "${file%/*}" >"with.$n"\n"""
DSCONF = 'cat live.1 >"$5"; echo exported\n'


def config(**over):
    return {"weekly_day": 7, "textfile_dir": "{dir}/prom", "textfile": "ldap-backup.prom", "work_dir": "{dir}/work", "metrics_file": "{dir}/work/ldap-backup.prom", "step_timeout": 20,
            "suffix": SUFFIX, "destinations": [{"path": "{dir}/primary", "daily": 2}], **over}  # fmt: skip


def packed(text):
    return gzip.compress(text if isinstance(text, bytes) else text.encode(), mtime=0)


def cases():
    out = []
    on389 = {"server": "389ds", "instance": "deepops"}

    def add(name, action="backup", cfg=None, files=None, **kw):
        cfg = config() if cfg is None else cfg
        made = {"config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "live.0": CONF, "live.1": TREE, "fstab": "", "dse.ldif": CONF_389, "ldif/x": "",
                "replies/slapcat": SLAPCAT, "replies/slapadd": SLAPADD, "replies/dsconf": DSCONF, "replies/runuser": 'echo "$2" >>ran-as; shift 3; exec "$@"\n', **(files or {})}  # fmt: skip
        host = ("?path\t/etc/fstab\t{dir}/fstab", "?path\t/etc/dirsrv/slapd-deepops/dse.ldif\t{dir}/dse.ldif",
                "?path\t/var/lib/dirsrv/slapd-deepops/ldif/deepops-offhost.ldif\t{dir}/ldif/export")  # fmt: skip
        args = (action, "config.json") if isinstance(action, str) else action
        out.append(Case(name, "ldap_backup", args, files={k: v for k, v in made.items() if v is not None}, **{"fakes": "operations", "host": host, "masks": MASKS, **kw}))  # fmt: skip

    add("a backup")
    add(
        "a backup of another account's destination",
        cfg=config(destinations=[{"path": "{dir}/primary", "owner": "backup"}, {"path": "{dir}/b"}]),
    )
    add("beside the controller's sets", files={"primary/slurm/daily/2026-12-26/x": "", "primary/daily/2026-12-20/" + CONFIG_DUMP: "", "primary/daily/2026-12-20/" + TREE_DUMP: "", "primary/daily/2026-12-19/slurm_acct_db.sql.gz": ""})  # fmt: skip
    add("another run has the lock for good", "restore-test", **held_by_another("work/lock", 1000))
    add("a dump that fails", files={"replies/slapcat.2": "echo part; echo no >&2; exit 5\n"})
    add("a dump that hangs", cfg=config(step_timeout=1), files={"replies/slapcat.1": "exec sleep 9\n"})
    add("no programs at all", fakes="", abrupt="bash says which program is not there")
    add("389: a backup", cfg=config(**on389))
    add("389: an export left from before", cfg=config(**on389), files={"ldif/export": "old"})
    add(
        "389: an export that fails",
        cfg=config(**on389),
        files={"replies/dsconf": 'echo half >"$5"; echo no >&2; exit 1\n'},
    )
    add("389: an export that is not there", cfg=config(**on389), files={"replies/dsconf": ":\n"})
    add(
        "389: an export that hangs",
        cfg=config(step_timeout=1, **on389),
        files={"replies/dsconf": 'echo half >"$5"; exec sleep 9\n'},
    )
    add("389: no configuration", cfg=config(**on389), files={"dse.ldif": None})
    add("389: a directory it may not write", cfg=config(**on389), files={"ldif/x": None, "ldif": lambda p: (p.mkdir(), (p / "export").write_text("x"), p.chmod(0o500))})  # fmt: skip

    def restore(
        name, conf=CONF, tree=TREE, files=None, cfg=None, names=(CONFIG_DUMP, TREE_DUMP), raw=None, **kw
    ):
        held = raw or {names[0]: packed(conf), names[1]: packed(tree)}
        held = {f"primary/ldap/daily/2026-12-25/{n}": data for n, data in a_set(held).items()}
        add(f"restore: {name}", "restore-test", cfg, {**held, **(files or {})}, **kw)

    restore("a good set")
    restore("no database directory", conf="dn: cn=config\n")
    restore("two database directories", conf=CONF + "\ndn: x\nolcDbDirectory: /other\n")
    restore("a directory in other words", conf=CONF.replace("olcDbDirectory:", "olcdbdirectory:"))
    restore("a directory on the first line and the last", conf="olcDbDirectory: /a")
    restore("ends of lines of another kind", conf=CONF.replace("\n", "\r\n"), tree=TREE.replace("\n", "\r\n"))
    restore("bytes of no text", conf=CONF.encode() + b"x: \xff\n", tree=TREE.encode() + b"x: \xff\n")
    restore("entries lost", files={"back": TREE.split("\ndn:: ")[0]})
    restore("nobody restored", files={"back": TREE.replace("uid=alice", "cn=alice")})
    restore("nothing restored", files={"back": ""})
    restore("nobody in the dump", tree=f"dn: {SUFFIX}\n")
    for name, line in {"a person below a person": f"dn: uid=a,uid=b,ou=people,{SUFFIX}", "a person of another suffix": f"dn: uid=a,ou=people,{SUFFIX},x", "capitals": f"dn: UID=a,ou=people,{SUFFIX}", "no name": f"dn: uid=,ou=people,{SUFFIX}", "two blanks": f"dn:  uid=a,ou=people,{SUFFIX}"}.items():  # fmt: skip
        restore(name, tree=f"dn: {SUFFIX}\n\n{line}\n")
    restore(
        "a suffix with signs in it", cfg=config(suffix="dc=a.b+(c"), tree="dn: uid=x,ou=people,dc=a.b+(c\n"
    )
    restore(
        "a suffix that only looks alike", cfg=config(suffix="dc=a.b"), tree="dn: uid=x,ou=people,dc=axb\n"
    )
    restore("the configuration refused", files={"replies/slapadd.1": "echo 'slapadd: line 3' >&2; exit 1\n"})
    restore("the tree refused", files={"replies/slapadd.2": "exit 1\n"})
    restore("a reading that fails", files={"replies/slapcat": "exit 2\n"})
    good = {CONFIG_DUMP: packed(CONF), TREE_DUMP: packed(TREE)}
    restore("a dump that is no gzip", raw={**good, TREE_DUMP: b"pl'\\x00"})
    restore("a dump of one byte", raw={**good, TREE_DUMP: b"\x1f"})
    restore("a dump of no bytes", raw={**good, TREE_DUMP: b""})
    restore("a dump cut short", raw={**good, TREE_DUMP: packed(TREE)[:-12]})
    hole = packed(TREE)
    restore("a dump damaged inside", raw={**good, TREE_DUMP: hole[:12] + b"\xff" * 30 + hole[42:]})
    restore("a dump cut in its header", raw={**good, CONFIG_DUMP: packed(CONF)[:6]})
    restore("a dump in two parts", raw={**good, TREE_DUMP: packed(TREE[:50]) + packed(TREE[50:])})
    restore("a dump that is missing", raw={CONFIG_DUMP: packed(CONF)})
    restore("389: a good set", conf=CONF_389, names=DIRSRV, cfg=config(**on389))
    restore(
        "389: letters of another case",
        conf=CONF_389.upper(),
        tree=TREE.replace("dn: dc", "DN: DC"),
        names=DIRSRV,
        cfg=config(**on389),
    )
    restore("389: nothing in it", conf="", tree="", names=DIRSRV, cfg=config(**on389))
    restore("389: OpenLDAP's set", cfg=config(**on389))
    restore("no database client", fakes="")
    add(
        "publish",
        "publish",
        files={
            "work/ldap-backup.prom": 'ldap_backup_last_status{destination="/old"} 0\nslurm_backup_last_status{destination="/old"} 1\n'
        },
    )
    for server in ({}, on389):
        add(f"backup, then the test, then both again {len(server)}", ("backup", "config.json"), cfg=config(**server), env={"ACTIONS": "backup restore-test backup restore-test"}, through=("bash", "-c", BOTH, "x"))  # fmt: skip

    for args in (
        (),
        ("backup",),
        ("nope", "config.json"),
        ("backup", "config.json", "x"),
        ("restore-test", "none.json"),
    ):
        add(f"words: {' '.join(args) or 'none'}", args)
    for key in config():
        add(f"config: no {key}", "publish", cfg={k: v for k, v in config().items() if k != key})
        add(f"config: an empty {key}", "publish", cfg=config(**{key: type(config()[key])()}))
    for name, over in {
        "another server": {"server": "ad"}, "no server's name": {"server": ""}, "no instance": {"server": "389ds"}, "a path for an instance": {**on389, "instance": "a/b"}, "a line after the instance": {**on389, "instance": "a\n"},
        "an instance for nothing": {"instance": "a/b"}, "a server of no text": {"server": 3}, "a day too many": {"weekly_day": 8}, "a wrong destination": {"destinations": [{"path": "rel", "daily": 0}]}, "a key nobody reads": {"database": "x"},
    }.items():  # fmt: skip
        add(f"config: {name}", "publish", cfg=config(**over))
    add(
        "config: a destination that is a text",
        "publish",
        cfg=config(destinations=["/x"]),
        uncaught="ldap-backup",
    )
    return out


BREAKS = [
    ("ldap_backup", 'PRODUCER = "ldap"', 'PRODUCER = "slurm"'),
    ("ldap_backup", 'PREFIX = "ldap_backup_"', 'PREFIX = "slurm_backup_"'),
    ("ldap_backup", "if len(DB_DIRECTORY.findall(conf)) != 1:", "if not DB_DIRECTORY.findall(conf):"),
    ("ldap_backup", "f\"olcDbDirectory: {scratch / 'db'}\"", 'f"olcDbDirectory: /var/lib/ldap"'),
    ("ldap_backup", 'rb"^dn::? "', 'rb"^dn: "'),
    ("ldap_backup", "[^,\\n]+,ou=people,", "[^\\n]+,ou=people,"),
    ("ldap_backup", "re.escape(suffix.encode())", "suffix.encode()"),
    ("ldap_backup", "if entries(back) != entries(data):", "if entries(back) > entries(data):"),
    ("ldap_backup", 'if not has_people(back, cfg["suffix"]):', 'if not has_people(data, cfg["suffix"]):'),
    ("ldap_backup", 'conf, re.M | re.I):', "conf, re.M):"),
    ("ldap_backup", "    finally:\n        export.unlink(missing_ok=True)\n", "    finally:\n        pass\n"),
    ("ldap_backup", '"slapadd", "-q", "-n", "1"', '"slapadd", "-n", "1"'),
    ("slurm_backup", "    EOFError,\n", ""),
    ("slurm_backup", "    zlib.error,\n", ""),
    ("ldap_backup", "exc:\n                if files is not None:\n", "exc:\n                if True:\n"),
]  # fmt: skip
