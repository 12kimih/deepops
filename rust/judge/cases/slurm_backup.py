"""slurm_backup with a database, a mount table and destinations of each case: one backup, one
restore test, and weeks of both in a row, with days on which something fails. The archives are
compared by what they hold, tar's headers included, and one case takes them apart again."""

import gzip
import io
import json
import os
import random
import socket
import tarfile
import zlib

import world
from judge import HOLDS, NOW, SLEEPS_ALONE, Case, held_by_another

DAY = 86400
MASKS = (
    HOLDS,
    (r"(backup|restore)-[a-z0-9_]{8}\b", r"\1-XXXXXXXX", "the made-up part of a temporary directory's name"),
    (r"(last_size_bytes\{[^\n]*\}) \d+", r"\1 SIZE", "two libraries deflate to other sizes; one case adds the files up"),
    (r"timed out after \d[\d.]* seconds", "timed out after its seconds", "the Python says what was left when it began to wait"),
    (r"(?m)^(bash: line 1:|    ) +\d+ ", r"\1 PID ", "bash names the process that was killed"),
    (r"Error -3 while decompressing data: [a-z -]+|corrupt deflate stream|CRC check failed 0x[0-9a-f]+ != 0x[0-9a-f]+|corrupt gzip stream does not have a matching checksum", "DAMAGED", "two libraries' words for the same damage"),
)  # fmt: skip
DB, STATE, KEY, DIRS, SUMS = (
    "slurm_acct_db.sql.gz",
    "statesave.tar.gz",
    "munge.key",
    "dirs.tar.gz",
    "SHA256SUMS",
)


def config(**over):
    return {"database": "acct", "state_dir": "{dir}/slurmctld", "munge_key": "{dir}/munge.key", "weekly_day": 7, "textfile_dir": "{dir}/prom", "textfile": "slurm-backup.prom",
            "work_dir": "{dir}/work", "metrics_file": "{dir}/work/slurm-backup.prom", "step_timeout": 20,
            "destinations": [{"path": "{dir}/primary", "munge_key": True, "daily": 2, "weekly": 1}, {"path": "{dir}/secondary"}], **over}  # fmt: skip


def without(cfg, *keys):
    return {k: v for k, v in cfg.items() if k not in keys}


# The database: what a table has live and in the scratch copy is in tables/DATABASE/TABLE.
MARIADB = r"""case "$*" in
*wsrep_on\'*) echo "${WSREP_ON:-}" ;;
*"LIKE 'wsrep%'"*) cat "wsrep.$count" 2>/dev/null || cat wsrep ;;
*information_schema*) said=${!#}; name=${said#*table_schema = \'}; cat "tables/${name%%\'*}/list" ;;
*"SELECT COUNT"*) said=${!#}; name=${said#*\`}; cat "tables/$4/${name%\`*}" ;;
*"CREATE DATABASE"* | *"DROP DATABASE"*) ;;
*) cat >loaded ;;
esac
"""
DUMP = "echo 'CREATE TABLE t (i int);'; echo '-- 끝'\n"
# Two or more actions of the program one after another, the words before the action being its own.
BOTH = 'own=("${@:1:$#-2}"); for action in $ACTIONS; do echo "== $action"; "${own[@]}" "$action" "${!#}"; echo "status $?"; done'
DAYS = 'own=("${@:1:$#-2}"); for day in days/*; do action=backup; . "$day"; echo "== ${day##*/} $action"; "${own[@]}" "$action" "${!#}"; echo "status $?"; done'
# Python's own tarfile takes the archives apart; what comes out is the state directory again.
APART = """import os, sys, tarfile
for name, source in (("statesave", "slurmctld"), ("dirs", "ledger")):
    with tarfile.open(f"primary/slurm/daily/2026-12-26/{name}.tar.gz") as tar:
        tar.extractall(f"apart/{name}", filter="fully_trusted")
        members = {os.fsencode(m.name): m for m in tar.getmembers()}
    def entries(top):
        for here, dirs, files in os.walk(os.fsencode(top)):
            yield here
            yield from (os.path.join(here, f) for f in files)
            yield from (os.path.join(here, d) for d in dirs if os.path.islink(os.path.join(here, d)))
    for path in sorted(entries(source)):
        out = os.path.join(b"apart", name.encode(), path)
        a = os.lstat(path)
        if os.path.stat.S_ISSOCK(a.st_mode): continue
        m = members[path]
        b = os.lstat(out)
        same = a.st_mode == b.st_mode and abs(a.st_mtime - m.mtime) == 0 and (a.st_uid, a.st_gid) == (m.uid, m.gid)
        if os.path.islink(path): same = same and os.readlink(path) == os.readlink(out)
        elif os.path.isfile(path): same = same and open(path, "rb").read() == open(out, "rb").read() and a.st_nlink == b.st_nlink
        print("same" if same else "DIFFERENT", path)
"""


def state_tree(path):
    """A state directory with every kind of entry and name there may be."""
    path.mkdir()
    for size in (0, 1, 511, 512, 513, 10240, 70000):
        (path / f"size{size}").write_bytes(bytes(i * 7 % 256 for i in range(size)))
    (path / "hash.3").mkdir(mode=0o700)
    (path / "hash.3" / "job.90013").mkdir()
    (path / "hash.3" / "job.90013" / "script").write_text("#!/bin/sh\n")
    (path / "hash.10").mkdir()
    (path / "empty").mkdir(mode=0o755)
    for name in (
        "한글 이름",
        "a b",
        "-n",
        "n" * 99,
        "n" * 100,
        "n" * 101,
        "가" * 60,
        "quote'\"\\",
        "new\nline",
    ):
        (path / name).write_text(name)
    os.close(os.open(os.fsencode(path) + b"/raw\xff\xfename", os.O_CREAT | os.O_WRONLY, 0o640))
    deep = path / ("d" * 90) / ("e" * 90)
    deep.mkdir(parents=True)
    (deep / "deep").write_text("x")
    for name, target in (
        ("link", "size1"),
        ("dirlink", "hash.3"),
        ("dangling", "nowhere/" + "l" * 120),
        ("한글link", "한글 이름"),
    ):
        (path / name).symlink_to(target)
    os.symlink(b"raw\xfftarget", os.fsencode(path) + b"/rawlink")
    for name in ("hard1", "hard2"):
        os.link(path / "size513", path / name)
    os.link(path / "한글 이름", path / "hash.10" / "hard")
    os.mkfifo(path / "fifo", 0o600)
    (path / "modes").write_text("x")
    (path / "modes").chmod(0o4751)
    where = os.open(path, os.O_RDONLY)  # a socket's path is short
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(f"/proc/self/fd/{where}/sock")
    os.close(where)


def ledger(path):
    (path / "days").mkdir(parents=True)
    (path / "days" / "2026-11-20.json").write_text("{}")
    os.link(path / "days" / "2026-11-20.json", path / "same.json")


def packed(*members, mode="w:gz", data=b"abc"):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:
        for name in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def holed(whole):
    """WHOLE, a gzip file, with the first hole that its unpacking stumbles over: most only give
    other bytes, which its checksum tells."""
    for at in range(20, len(whole) - 70, 16):
        holed = whole[:at] + b"\xff" * 64 + whole[at + 64 :]
        try:
            gzip.decompress(holed)
        except zlib.error:
            return holed
        except OSError:
            continue
    raise ValueError("no hole hurts it")


def a_set(files, sums=None):
    """The files of a set and their checksums (SUMS: the lines instead)."""
    import hashlib

    lines = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items())
    return {**files, SUMS: lines if sums is None else sums}


GOOD = {DB: gzip.compress(b"CREATE TABLE t (i int);\n", mtime=0), STATE: packed("slurmctld/a")}


GONE = "no answer within 20 s"  # what a program says of a file server that is gone


def cases():
    out = []

    def add(
        name, action="backup", cfg=None, files=None, dump=DUMP, live=None, scratch=None, paths=None, **kw
    ):
        cfg = config() if cfg is None else cfg
        made = {"config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "slurmctld/job_state": "jobs", "slurmctld/hash.1/job.7/script": "x", "munge.key": b"\x00k\xff" * 11,
                "fstab": "UUID=1 / ext4\nUUID=2 none swap\n", "replies/mariadb": MARIADB, "replies/mariadb-dump": dump, "replies/runuser": 'echo "$2" >>ran-as; shift 3; exec "$@"\n', "wsrep": ""}  # fmt: skip
        for database, tables in (("acct", {"t": 3, "job_table": 12} if live is None else live), ("slurm_backup_restore_test", {"t": 3, "job_table": 11} if scratch is None else scratch)):  # fmt: skip
            made[f"tables/{database}/list"] = "".join(
                f"{t}\t{'NULL' if n is None else 5}\n" for t, n in tables.items()
            )
            made.update({f"tables/{database}/{t}": f"{n}\n" for t, n in tables.items() if n is not None})
        made.update(files or {})
        made = {k: v for k, v in made.items() if v is not None}
        paths = {"/etc/fstab": "fstab"} if paths is None else paths
        args = (action, "config.json") if isinstance(action, str) else action
        out.append(
            Case(
                name,
                "slurm_backup",
                args,
                files=made,
                **{
                    "fakes": "operations",
                    "host": [f"?path\t{path}\t{{dir}}/{name}" for path, name in paths.items()] or None,
                    "masks": MASKS,
                    **kw,
                },
            )
        )

    # One backup.
    add("a backup")
    add("a backup of a controller without the database", cfg=config(database=""))
    add("a backup without a key", cfg=config(munge_key=""))
    add("a backup of a key that is not there", files={"munge.key": None})
    add(
        "a backup without the settings that may be left out",
        cfg=config(destinations=[{"path": "{dir}/primary"}]),
    )
    for day in range(1, 8):
        add(f"a backup with the week's on day {day}", cfg=config(weekly_day=day))
    for clock in (NOW - 9 * 3600, NOW - 8 * 3600 + 800, 1772290800, 1709132400, 1798729200):
        add(f"a backup at {clock}", env={"JUDGE_NOW": str(clock)})
    add("a backup in New York", env={"TZ": "America/New_York"})
    whole = {
        "slurmctld/job_state": None,
        "slurmctld/hash.1/job.7/script": None,
        "slurmctld": state_tree,
        "ledger": ledger,
    }
    dirs = {
        "cfg": config(dirs=["{dir}/ledger", "{dir}/none", "{dir}/slurmctld/hash.3/", "{dir}/munge.key"]),
        "files": whole,
    }
    add("every kind of entry", **dirs)
    touch = "/usr/bin/touch -h -d @1798240000.123456789 slurmctld/link; /usr/bin/touch -d @1.5 slurmctld/size1; /usr/bin/touch -d @-3.25 slurmctld/size0; /usr/bin/touch -d @8589934592 slurmctld/size511; /usr/bin/touch -d @1799999999.999999999 slurmctld/hash.3; "  # fmt: skip
    add(
        "times of a part of a second, before 1970 and far ahead",
        through=("bash", "-c", touch + 'exec "$@"', "x"),
        **dirs,
    )
    add("taken apart again by Python", through=("bash", "-c", touch.replace("; /usr/bin/touch -d @8589934592 slurmctld/size511", "") + '"$@"; s=$?; LD_PRELOAD= /usr/bin/python3 -I apart.py; exit $s', "x"), cfg=dirs["cfg"], files={**whole, "apart.py": APART})  # fmt: skip
    add(
        "a state directory that is a link",
        files={
            "slurmctld/job_state": None,
            "slurmctld/hash.1/job.7/script": None,
            "real/a": "x",
            "slurmctld": lambda p: p.symlink_to("real"),
        },
    )
    # slurmctld replaces a state file, or its account puts a link there, right before it is opened.
    for name, act in {"a longer one": "mv {dir}/longer", "a shorter one": "mv {dir}/shorter", "a link": "mv {dir}/planted", "nothing": "rm"}.items():  # fmt: skip
        add(f"a state file that becomes {name}", files={"longer": "x" * 5000, "shorter": "y", "planted": lambda p: p.symlink_to("longer")},
            host=[f"at\topen\tjob_state\t1\trun\t{act} {{dir}}/slurmctld/job_state"])  # fmt: skip
    # Seen, and then not opened for the walk: the C library's one or the other way to do so.
    add("a directory of the state that cannot be listed", host=["?at\topen\thash.1\t2\terrno\t5", "?at\tlist\thash.1\t1\terrno\t5"])  # fmt: skip
    left = {"work/backup-old/slurm_acct_db.sql.gz": "a dump", "work/restore-x1/deep/er/file": "x", "work/backup-file": "stays", "work/other/x": "stays",
            "work/backup-link": lambda p: p.symlink_to("other")}  # fmt: skip
    add("a backup after runs that were killed", files=left)
    add("a restore test after runs that were killed", "restore-test", files={**left, **{f"primary/slurm/daily/2026-12-25/{n}": data for n, data in a_set(GOOD).items()}})  # fmt: skip
    add("no state directory", files={"slurmctld/job_state": None, "slurmctld/hash.1/job.7/script": None})
    add("a state file it may not read", files={"slurmctld/shut": lambda p: (p.write_text("x"), p.chmod(0))})
    add(
        "a directory of the state it may not read",
        files={"slurmctld/shut": lambda p: (p.mkdir(), (p / "x").write_text("x"), p.chmod(0))},
    )

    # What fails, and what goes on.
    add(
        "a disk that fills up",
        files={"slurmctld/much": random.Random(1).randbytes(90000)},
        through=("bash", "-c", "trap '' XFSZ; ulimit -f 40; exec \"$@\"", "x"),
    )
    add("a dump that fails", dump="echo partial; echo 'mariadb-dump: Got error: 2002' >&2; exit 3\n")
    add("a dump that is killed", dump="kill -KILL $$\n")
    add("a dump that never ends", cfg=config(step_timeout=1), dump="exec sleep 9\n")
    add("no dump program", files={"replies/mariadb-dump": "exit 127\n"})
    add("no database client", files={"replies/mariadb": "echo 'ERROR 2002' >&2; exit 1\n"})
    add("no programs at all", fakes="")
    ready = "wsrep_cluster_status\tPrimary\nwsrep_ready\tON\n"
    late = "wsrep_cluster_status\tnon-Primary\nwsrep_ready\tOFF\nno tab\n"
    add("a server in step", files={"wsrep": ready}, env={"WSREP_ON": "wsrep_on\tON"})
    add("a server that says nothing of it", env={"WSREP_ON": "wsrep_on\tON"})
    add("a server that catches up", files={"wsrep": ready, "wsrep.2": late}, env={"WSREP_ON": "wsrep_on\tON"})
    add("a lone server not ready", files={"wsrep": late}, env={"WSREP_ON": "wsrep_on\tOFF"})
    for tool, number in (("rm", 1), ("mkdir", 1), ("mv", 1), ("rm", 2), ("sh", 3)):
        add(f"the first destination's {tool} {number} fails", files={f"replies/{tool}.{number}": f"echo '{tool}: Permission denied' >&2; exit 1\n"})  # fmt: skip
    add("a destination that hangs", cfg=config(step_timeout=1), files={"replies/mkdir.1": "exec sleep 9\n"})
    add("a destination that is a file", files={"primary": "x"})
    add("both destinations fail", files={"primary": "x", "secondary": "x"})
    add("a program killed on the way", files={"replies/mv.1": "kill -KILL $$\n"})
    add("a work directory that cannot be", files={"work": "x"}, uncaught="slurm-backup")
    add("metrics that cannot be written", files={"prom": "x"}, uncaught="slurm-backup")
    turn = '/usr/bin/mkdir work; (exec 9>work/lock; /usr/bin/flock 9; : >held; sleep 0.8; : >released) & while [ ! -e held ]; do sleep 0.02; done; exec "$@"'
    add(
        "another run has the lock for a while",
        files={"replies/mariadb-dump": "[ -e released ] && echo after >turn || echo before >turn\n" + DUMP},
        through=("bash", "-c", turn, "x"),
    )
    add("another run has the lock for good", **held_by_another("work/lock", 1000))
    late_for_ever = {
        "files": {"wsrep": late, "now": str(NOW)},
        "env": {"WSREP_ON": "wsrep_on\tON", **SLEEPS_ALONE},
    }
    add("a server cut off for good", **late_for_ever)

    # What Ctrl-C leaves: nothing half done here, and no figures of the run.
    ctrl_c, cut = (
        "kill -INT $PPID; exec sleep 5\n",
        (*MASKS, (r"(?s)Traceback .*\nKeyboardInterrupt\n", "", "where Ctrl-C found the Python")),
    )
    for tool in ("mariadb.1", "mkdir.1", "mv.1", "rm.4"):
        add(f"Ctrl-C at {tool}", files={f"replies/{tool}": ctrl_c}, masks=cut, abrupt="Ctrl-C ends it")
        add(
            f"stopped at {tool}",
            files={f"replies/{tool}": "kill -TERM $PPID; exec sleep 5\n"},
            abrupt="SIGTERM ends it",
        )
    set_there = {f"primary/slurm/daily/2026-12-25/{n}": data for n, data in a_set(GOOD).items()}
    for tool in ("ls.1", "mariadb.1", "mariadb.3", "mariadb.5", "mariadb.9"):
        add(
            f"Ctrl-C at {tool} of a restore test",
            "restore-test",
            files={**set_there, f"replies/{tool}": ctrl_c},
            masks=cut,
            abrupt="Ctrl-C ends it",
        )

    # Another account's destination, and what is on it already.
    owned = config(destinations=[{"path": "{dir}/primary", "owner": "backup", "daily": 1}, {"path": "{dir}/secondary/", "owner": ""}, {"path": "{dir}//third/./x", "owner": "root"}, {"path": "{dir}/fourth", "owner": None}])  # fmt: skip
    add("destinations of several accounts", cfg=owned)
    old = {f"primary/slurm/daily/{d}/x": "" for d in ("2026-12-01", "2026-12-24", "2026-12-25", "2027-01-01", "notes", ".2026-12-20.partial", ".2026-12-26.partial", "2026-12-26", "2026-12-26x", "a b")}  # fmt: skip
    add("sets of other days", files=old)
    add(
        "a week's set of today",
        files={
            "primary/slurm/weekly/2026-12-20/x": "",
            "secondary/slurm/weekly/2026-12-19/x": "",
            "secondary/slurm/weekly/.2026-12-19.partial/x": "",
        },
    )
    add("a week's set of the days to come", files={"primary/slurm/weekly/2027-01-03/x": ""})
    earlier = {"primary/daily/2026-12-19/" + DB: "a", "primary/daily/2026-12-19/" + SUMS: "b", "primary/daily/2026-12-18/slapd-0.ldif.gz": "c", "primary/daily/2026-12-17/" + SUMS: "only", "primary/daily/.2026-12-16.partial/" + STATE: "d",
               "primary/weekly/2026-12-13/" + KEY: "e", "primary/weekly/2026-12-13/" + DIRS: "f", "primary/daily/2026-12-15/" + DB: "g", "primary/daily/2026-12-15/mine": "h", "primary/daily/notes/" + DB: "i", "primary/slurm/daily/2026-12-19/x": "j"}  # fmt: skip
    add(
        "sets from before the folders",
        files=earlier,
        cfg=config(destinations=[{"path": "{dir}/primary", "owner": "backup"}]),
    )
    del earlier["primary/slurm/daily/2026-12-19/x"]
    add(
        "sets from before the folders, none in the way",
        files=earlier,
        cfg=config(destinations=[{"path": "{dir}/primary"}]),
    )

    # The mounts.
    table = "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
    here = "2 1 0:9 / {dir}/primary rw - nfs srv:/b rw\n"
    fstab = "# srv:/x {dir}/secondary nfs\nUUID=1 / ext4\n\nsrv:/b {dir}/primary nfs rw 0 0\n UUID=9\n"
    both = {"/etc/fstab": "fstab", "/proc/self/mountinfo": "mountinfo"}
    escape = {"replies/systemd-escape": "echo primary.mount\n"}
    add("a destination that is mounted", files={"fstab": fstab, "mountinfo": table + here}, paths=both)
    add("a destination that gets mounted", files={"fstab": fstab, "mountinfo": table, "after": table + here, "replies/systemctl": "echo started; cat after >mountinfo\n", **escape}, paths=both)  # fmt: skip
    add("a destination that does not get mounted", files={"fstab": fstab, "mountinfo": table, "replies/systemctl": ":\n", **escape}, paths=both)  # fmt: skip
    add("a destination whose mount fails", files={"fstab": fstab, "mountinfo": table, "replies/systemctl": "echo 'Job failed.' >&2; exit 1\n", **escape}, paths=both)  # fmt: skip
    add("a destination whose mount hangs", cfg=config(step_timeout=1), files={"fstab": fstab, "mountinfo": table, "replies/systemctl": "exec sleep 9\n", **escape}, paths=both)  # fmt: skip
    add("mounts one in another", files={"fstab": "a {dir} x\nb {dir}/prim x\nc {dir}/primary/ x\nd {dir}/secondary\\040x y\n", "mountinfo": table + here + here.replace("primary", "").replace("/ rw", " rw"), "replies/systemctl": ":\n", "replies/systemd-escape": 'echo "$4" | cat\n'}, paths=both)  # fmt: skip
    add("no fstab", files={"fstab": None})

    # A source on a share, by way of links on it: the kernel follows them, the mount table does not.
    served = {"/etc/fstab": "fstab", "/proc/self/mountinfo": "mountinfo"}
    share = {"mountinfo": table + "2 1 0:9 / {dir}/share rw - nfs srv:/b rw\n", "share/state-1/job_state": "jobs", "share/current": lambda path: path.symlink_to("state-1"),
             "spool": lambda path: path.symlink_to("share/current")}  # fmt: skip
    for name in ("share/current", "share/state-1", "spool"):
        add(f"a state directory on a share: {name}", cfg=config(state_dir=f"{{dir}}/{name}"), files=share, paths=served)  # fmt: skip
        add(f"a state directory on a share that says no: {name}", cfg=config(state_dir=f"{{dir}}/{name}"), files={**share, "replies/stat": "exit 1\n"}, paths=served)  # fmt: skip
    for name, answer in {"answers": ":", "says no": "exit 1"}.items():
        add(f"a key on a share that {name}", cfg=config(munge_key="{dir}/share/state-1/job_state"), files={**share, "replies/stat": f"{answer}\n"}, paths=served)  # fmt: skip
    add("directories on a share", cfg=config(dirs=["{dir}/share/current", "{dir}/share/none"]), files=share, paths=served)  # fmt: skip

    # A file server that is gone: whoever looks at anything below /share waits for as long as the run
    # lasts.
    gone = {"root": True, "cwd": "{dir}", "dead": ["/share"], "tree": [["/way", "link", {"to": "/share"}]]}
    asks = {"replies/stat": 'exec /usr/bin/stat "$@"\n'}
    other = {"path": "{dir}/secondary"}
    for name, (action, cfg, fstab) in {
        "the state directory": ("backup", {"state_dir": "/share/state"}, ""), "the state directory itself": ("backup", {"state_dir": "/share"}, ""), "the state directory, by a link": ("backup", {"state_dir": "/way/state"}, ""),
        "a directory": ("backup", {"dirs": ["{dir}/slurmctld", "/share/x"]}, ""), "the key": ("backup", {"munge_key": "/share/munge.key"}, ""),
        "the first destination": ("backup", {"destinations": [{"path": "/share/b"}, other]}, "srv:/b /share nfs rw 0 0\n"), "the last destination, in no fstab": ("backup", {"destinations": [other, {"path": "/share/b"}]}, ""),
        "the destination of a restore test": ("restore-test", {"destinations": [{"path": "/share/b"}, other]}, "srv:/b /share nfs rw 0 0\n"),
    }.items():  # fmt: skip
        add(f"the server is gone of {name}", action, config(**cfg), world.files(gone, **asks, fstab=fstab), through=world.THROUGH, env={"JUDGE_PACE": "10"}, says=GONE)  # fmt: skip

    # The restore test.
    def restore(name, files=None, extra=None, sets="primary/slurm/daily/2026-12-25", cfg=None, **kw):
        files = {f"{sets}/{n}": data for n, data in (a_set(GOOD) if files is None else files).items()}
        add(f"restore: {name}", "restore-test", cfg, {**files, **(extra or {})}, **kw)

    restore("a good set")
    restore(
        "a good set of another account",
        cfg=config(destinations=[{"path": "{dir}/primary", "owner": "backup"}]),
    )
    restore("the newest of several", extra={"primary/slurm/daily/2026-12-24/x": "", "primary/slurm/daily/.2026-12-26.partial/x": "", "primary/slurm/daily/zzz/x": ""})  # fmt: skip
    restore(
        "a scratch database of another name",
        cfg=config(restore_database="other"),
        extra={"tables/other/list": "t\t1\n", "tables/other/t": "1\n"},
    )
    restore("no database here", a_set({STATE: GOOD[STATE]}), cfg=config(database=""))
    restore("a set from before the folders", sets="primary/daily/2026-12-25")
    restore("nothing to test", {}, extra={"primary/slurm/daily/notes/x": ""})
    restore("no destination there", {})
    restore("no list of checksums", GOOD, abrupt="the program asks cat for a file that is not there")
    restore("a file not listed", a_set(GOOD, sums="0  " + STATE + "\n"))
    restore("another checksum", {**a_set(GOOD), DB: b"changed"})
    restore(
        "a file that is gone",
        {k: v for k, v in a_set(GOOD).items() if k != DB},
        abrupt="the program asks cat for a file that is not there",
    )
    # Damaged before it was summed: the checksums say nothing.
    big = packed("slurmctld/a", data=random.Random(3).randbytes(60000))
    words = b" ".join(random.Random(5).choices([b"job", b"node", b"reservation", b"partition"], k=9000))
    squeezed = packed("slurmctld/a", data=words)
    for name, data in {"cut in half": big[: len(big) // 2], "cut in its trailer": big[:-4], "cut in its header": big[:6], "that cannot be unpacked": holed(squeezed), "with a hole nothing was squeezed at": big[:30000] + b"\xff" * 64 + big[30064:], "with another checksum": squeezed[:-7] + bytes([squeezed[-7] ^ 1]) + squeezed[-6:], "of nothing": b"", "of a cut tar in a whole gzip": gzip.compress(gzip.decompress(big)[:30000], mtime=0)}.items():  # fmt: skip
        restore(f"a state archive {name}", a_set({**GOOD, STATE: data}))
        restore(f"the other directories' archive {name}", a_set({**GOOD, DIRS: data}))
    restore("names no program wrote", a_set({**GOOD, "evil": b"x"}))
    good = a_set(GOOD)[SUMS]
    restore("a path for a name", a_set(GOOD, sums=good + "0  ../../etc/passwd\n0 it's\n"))
    restore("lines of another shape", a_set(GOOD, sums=good + "\n   \nword\n" + "w" * 100 + "\n한글'\n"))
    restore("a name listed twice", a_set(GOOD, sums="0  " + DB + "\n" + good))
    restore("blanks in the list", a_set(GOOD, sums=good.replace("  ", " \t ").replace("\n", "\r\n")))
    restore("every file there may be", a_set({**GOOD, KEY: b"k", DIRS: packed("d/x")}))
    for name, state in {
        "empty": packed(), "of no archive": gzip.compress(b"x" * 700, mtime=0), "of nothing squeezed": gzip.compress(b"", mtime=0), "that is no gzip": b"not at all", "of no bytes": b"", "not compressed": packed("a", mode="w"),
        "with a wrong member": gzip.compress(gzip.decompress(packed("a", "b")).replace(b"b\0", b"c\0", 1), mtime=0), "with long names": packed("n" * 150, "가" * 50), "of zeros": gzip.compress(bytes(1024), mtime=0),
        "with less than a header": gzip.compress(b"abc", mtime=0), "that ends in a member": gzip.compress(gzip.decompress(packed("a"))[:515], mtime=0),
    }.items():  # fmt: skip
        restore(f"a state archive {name}", a_set({**GOOD, STATE: state}))
    restore("a dump that is no gzip", a_set({**GOOD, DB: b"plain"}))
    restore(
        "a dump the database refuses",
        files=None,
        extra={"replies/mariadb.2": "cat >/dev/null; echo 'ERROR 1064' >&2; exit 1\n"},
    )
    restore("a database that refuses the scratch copy", extra={"replies/mariadb.1": "echo no >&2; exit 1\n"})
    restore("a scratch copy that stays", extra={"replies/mariadb": MARIADB.replace('*"CREATE DATABASE"* | *"DROP DATABASE"*) ;;', '*"CREATE DATABASE"*) ;;\n*"DROP DATABASE"*) exit 1 ;;')})  # fmt: skip
    for name, live, scratch in (
        ("a table missing", {"t": 3, "u": 1}, {"t": 3}), ("more rows than live", {"t": 3}, {"t": 4}), ("an empty table", {"t": 3, "e": 0}, {"t": 0, "e": 0}), ("no rows known", {"t": None}, {"t": None}), ("no tables", {}, {}),
        ("a table of another alone", {"t": 1}, {"t": 1, "more": 9}), ("a count that is no number", {"t": "many"}, {"t": 1}), ("a count of nothing", {"t": ""}, {"t": " 4 "}), ("odd names", {"표": 2, "a'b": 1}, {"표": 1}),
        ("all of it at once", {"a": 5, "b": 5, "c": 5}, {"b": 6, "c": 0}),
    ):  # fmt: skip
        restore(f"compared: {name}", live=live, scratch=scratch)
    restore("compared: a row of one column", extra={"tables/acct/list": "t\n"})
    restore("compared: a row of three", extra={"tables/acct/list": "t\t1\t2\n"})
    restore("metrics that cannot be written", extra={"prom": "x"}, uncaught="slurm-backup")

    # The metrics.
    kept = 'slurm_backup_last_status{destination="{dir}/primary"} 1\nslurm_backup_last_status{destination="/old"} 0\nslurm_backup_destination_configured_timestamp_seconds{destination="{dir}/secondary"} 5\nldap_backup_last_status{destination="/old"} 1\nslurm_backup_restore_test_status{} 1\nnonsense\n'  # fmt: skip
    add("publish", "publish")
    add("publish with what was kept", "publish", files={"work/slurm-backup.prom": kept})
    add("a backup with what was kept", files={"work/slurm-backup.prom": kept})
    add(
        "publish, a file with an odd name",
        "publish",
        cfg=config(destinations=[{"path": '{dir}/a"b\\c'}, {"path": "{dir}/한글"}]),
    )
    add(
        "backup, then the test, then publish",
        ("backup", "config.json"),
        env={"ACTIONS": "backup restore-test publish backup"},
        through=("bash", "-c", BOTH, "x"),
    )

    adds_up = """"$@"; s=$?; for d in primary secondary; do
all=$(cat "$d"/slurm/daily/2026-12-26/*.gz "$d"/slurm/daily/2026-12-26/munge.key 2>/dev/null | /usr/bin/wc -c)
/usr/bin/grep -q "last_size_bytes.*/$d\\"} $all\\$" prom/slurm-backup.prom && echo "$d adds up"; done; exit $s"""
    add("the size a set has", through=("bash", "-c", adds_up, "x"))

    # The words and the config.
    for args in (
        (),
        ("backup",),
        ("check", "config.json"),
        ("backup", "config.json", "x"),
        ("--help",),
        ("backup", "none.json"),
    ):
        add(f"words: {' '.join(args) or 'none'}", args, paths={})
    for key in config():
        add(f"config: no {key}", "publish", cfg=without(config(), key), paths={})
        add(f"config: an empty {key}", "publish", cfg=config(**{key: type(config()[key])()}), paths={})
    odd = {
        "weekly_day": 8, "step_timeout": -1, "dirs": ["relative"], "restore_database": 5, "x": 1, "destinations": [{"path": "a", "daily": 0, "weekly": True}, {"path": "a", "daily": "3"}, {}, {"path": None, "weekly": 1.5}],
    }  # fmt: skip
    for key, value in odd.items():
        add(f"config: {key} {json.dumps(value)[:20]}", "publish", cfg=config(**{key: value}), paths={})
    for value in (["/a/x", "/b/x"], ["/a/x", "/b/x/"], ["/a", 5], ["/a/..", "/b/.."], ["/", "/a"]):
        add(f"config: dirs {value}", "publish", cfg=config(dirs=value), paths={})
    add(
        "config: everything wrong at once",
        "publish",
        cfg={**{k: type(v)() for k, v in config().items()}, "dirs": ["x"]},
        paths={},
    )
    add("config: no JSON", "publish", cfg="{", paths={})
    for wrong in ("/x", 5, None, ["/x"], True, 1.5):
        add(
            f"config: a destination that is {wrong!r}",
            "publish",
            cfg=config(destinations=[wrong]),
            paths={},
            uncaught="slurm-backup",
        )
    for seed in range(24):
        weeks(add, seed)
    return out


def weeks(add, seed):
    """Some twenty days of backups and restore tests, with a day missed or a step failing now and then."""
    r = random.Random(seed)
    now, days = NOW - r.randint(0, 40) * DAY, {}
    for i in range(18):
        now += DAY * r.choice((1, 1, 1, 1, 1, 2, 5, 8)) + r.randint(-3600, 3600)
        action = "restore-test" if r.random() < 0.25 else "backup"
        lines = [
            f"echo {now} >now",
            f"action={action}",
            "/usr/bin/rm -f replies/*.count replies/*.[0-9]*",
            f"echo state{i} >slurmctld/job_state; /usr/bin/touch -d @{now - 60} slurmctld/job_state",
        ]
        if r.random() < 0.3:
            lines.append(
                f"echo 'echo no >&2; exit 1' >replies/{r.choice(('rm', 'mv', 'mkdir', 'sh', 'ls', 'mariadb'))}.{r.randint(1, 9)}"
            )
        if r.random() < 0.1:
            lines.append("/usr/bin/rm -rf prom")
        days[f"days/{i:02}"] = "\n".join(lines) + "\n"
    places = [
        {
            "path": "{dir}/primary",
            "daily": r.randint(1, 4),
            "weekly": r.randint(1, 2),
            "munge_key": r.random() < 0.5,
        },
        {"path": "{dir}/secondary", "daily": r.randint(1, 3), "owner": "backup"},
    ]
    add(f"weeks, {seed}", cfg=config(weekly_day=r.randint(1, 7), destinations=places), files={"now": str(now), **days}, env={"JUDGE_NOW": "{dir}/now"},
        through=("bash", "-c", DAYS, "x"))  # fmt: skip


BREAKS = [
    ("slurm_backup", "dated[: max(len(dated) - keep, 0)]", "dated[: max(len(dated) - keep - 1, 0)]"),
    ("slurm_backup", " + sorted(n for n in names if PARTIAL.match(n))", ""),
    ("slurm_backup", "isinstance(n, bool) or n < 1", "n < 1"),
    ("slurm_backup", "str(root.name / path.relative_to(real))", "str(path.relative_to(real))"),
    ("slurm_backup", "os.fwalk(real, onerror=unread)", "os.fwalk(real)"),
    ("slurm_backup", "os.fwalk(real, onerror=unread)", "os.fwalk(root, onerror=unread)"),
    ("slurm_backup", "os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK", "os.O_RDONLY | os.O_NONBLOCK"),
    ("slurm_backup", "os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=there)", "os.O_PATH | os.O_NOFOLLOW, dir_fd=there)"),
    ("slurm_backup", "if left.name.startswith(WORKSPACES) and", "if False and"),
    ("slurm_backup", "left.is_dir() and not left.is_symlink()", "left.is_dir()"),
    ("slurm_backup", 'WORKSPACES = ("backup-", "restore-")', 'WORKSPACES = ("backup-",)'),
    ("slurm_backup", "    with proc.unwound():\n", "    if True:\n"),
    ("slurm_backup", "    with contextlib.suppress(FileNotFoundError):\n        table = ", "    if True:\n        table = "),
    ("slurm_backup", "    EOFError,\n", ""),
    ("slurm_backup", "    zlib.error,\n", ""),
    ("slurm_backup", "        while f.read(1 << 20):\n            pass\n", "        pass\n"),
    ("slurm_backup", "for name in (STATE_FILE, DIRS_FILE):", "for name in (STATE_FILE,):"),
    ("slurm_backup", "sorted(dirnames + filenames)", "sorted(filenames)"),
    ("slurm_backup", "READY_WAIT, READY_EVERY = 1200, 10", "READY_WAIT, READY_EVERY = 600, 10"),
    ("slurm_backup", "(now.isoweekday() - weekday) % 7", "(now.isoweekday() - weekday + 1) % 7"),
    ("slurm_backup", "day == since or (max(", "(max("),
    ("slurm_backup", "default=since) < since)", "default=since) <= since)"),
    ("slurm_backup", 'if f != MUNGE_FILE or dest.get("munge_key")', "if True"),
    ("slurm_backup", "umask 077", "umask 022"),
    ("slurm_backup", "if inside and inside <= set(allowed):", "if inside <= set(allowed):"),
    ("slurm_backup", "if DATE.match(name) and name not in there:", "if DATE.match(name):"),
    ("slurm_backup", 'if owner not in (None, "", "root"):', 'if owner != "root":'),
    ("slurm_backup", "if point is None or (mount_of(point, mountinfo) or [None])[0] == point:", "if point is None:"),
    ("slurm_backup", 'raise RuntimeError(f"{point} is not mounted")', "pass"),
    # What a share is asked, and where a source leads.
    ("slurm_backup", "real = os.path.realpath(root)", "real = str(root)"),
    ("slurm_backup", '*(cfg.get("dirs") or []), *filter', "*filter"),
    ("slurm_backup", '[cfg.get("munge_key")]))\n', "[]))\n"),
    ("slurm_backup", "        shares.require(path)\n        return\n", "        return\n"),
    ("slurm_backup", "    NoAnswer,\n", ""),
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ("slurm_backup", "return max(above, key=len, default=None)", "return min(above, key=len, default=None)"),
    ("slurm_backup", "files = None\n", "files = []\n"),
    ("slurm_backup", "failed = True", "pass"),
    ("slurm_backup", "if sha256(into / name) != digest:", "if False:"),
    ("slurm_backup", "if name not in allowed]", "if False]"),
    ("slurm_backup", "for name in required if name not in listed]", "for name in () if name not in listed]"),
    ("slurm_backup", "elif restored[table] > n:", "elif restored[table] >= n:"),
    ("slurm_backup", "elif n and not restored[table]:", "elif False:"),
    ("slurm_backup", "    finally:\n        mysql(", "    finally:\n        print("),
    ("slurm_backup", "if not stale(k, paths, prefix)", "if True"),
    ("slurm_backup", 'with alone(lock, "backup", LOCK_WAIT, lock_path=lock):', "if True:"),
    ("slurm_backup", "LOCK_WAIT = 330 * 60", "LOCK_WAIT = 33 * 60"),
    ("slurm_backup", "    except StillHeld as e:\n", "    except StillHeld as e:\n        raise\n"),
]  # fmt: skip
