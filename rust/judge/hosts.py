"""A made-up host for the cases of the programs that look at one (judge/world.py makes it):
its /proc, /etc, /sys, /run and /var, its accounts and its processes.

    h = Host()
    pid = h.real(uid=2001, comm="python", age=600)      a process that can be ended
    h.process(900, uid=0, comm="sshd")                  one only /proc tells of
    Case("a name", "host_evidence", ("/etc/he.json",), **h.case())

Python 3.9 or newer, standard library only.
"""

import json
import os

import world

UPTIME = 500000.25  # seconds since the boot when a run starts
TICKS = 100  # of a clock a second, sysconf(SC_CLK_TCK) wherever this runs
ACCOUNTS = """root:x:0:0:root:/root:/bin/bash
daemon:x:2:2:daemon:/sbin:/sbin/nologin
sshd:x:74:74::/usr/share/empty.sshd:/sbin/nologin
slurm:x:22078:22078::/home/slurm:/sbin/nologin
user1:x:2001:2001::/home/user1:/bin/bash
user2:x:2002:2002::/home/user2/:/bin/bash
user3:x:2003:2003::/run/homes/user3:/bin/bash
admin1:x:2004:2004::/home/admin1:/bin/bash
nobody:x:65534:65534::/:/sbin/nologin
"""
JOB = "0::/system.slice/slurmstepd.scope/job_7/step_0/user/task_0"
WAITING = "0::/system.slice/slurmstepd.scope/system"
SERVICE = "0::/system.slice/nvidia-dcgm.service"


def login(uid, session="3"):
    return f"0::/user.slice/user-{uid}.slice/session-{session}.scope"


def manager(uid, unit="init.scope"):
    return f"0::/user.slice/user-{uid}.slice/user@{uid}.service/{unit}"


def mountinfo(mounts):
    """A /proc/PID/mountinfo of {mount ID: ("MAJ:MIN", mount point)}."""
    told = {" ": "\\040", "\t": "\\011", "\\": "\\134"}
    return "".join(f"{n} 1 {device} / {''.join(told.get(c, c) for c in point)} rw,relatime shared:1 - xfs /dev/x rw\n"
                   for n, (device, point) in mounts.items())  # fmt: skip


# What a process of a made-up host sees mounted; a longer path has the higher number.
MOUNTS = {20: ("8:1", "/"), 21: ("0:5", "/dev"), 22: ("0:21", "/proc"), 23: ("8:16", "/run/disk")}


MACHINE = "36cc1f142ec5483cbb12cd1e37bc511c"


def said(text):
    """The shell lines that print TEXT, lines of it."""
    return f"cat <<'E'\n{text}E" if text else ":"


def journal(h, *ends, kept=True, listed=None, down=None, says=""):
    """H with a journal that has a boot for each of ENDS, oldest first: (when it began, Unix time;
    whether it ended in a shutdown), "b0" and on by name. LISTED, DOWN: the shell lines
    journalctl is instead, asked for the boots or for the shutdowns. KEPT: it is on disk. SAYS: what
    it says on stderr each time, as of a file it leaves out."""
    h.put("etc/machine-id", f"{MACHINE}\n")
    if kept:
        h.spec["dirs"].append(f"var/log/journal/{MACHINE}")
    boots = [
        {"index": n + 1 - len(ends), "boot_id": f"b{n}", "first_entry": round(began * 1e6), "last_entry": 0}
        for n, (began, _) in enumerate(ends)
    ]
    ended = [
        {"_BOOT_ID": f"b{n}", "MESSAGE": "Reached target shutdown.target."}
        for n, (_, clean) in enumerate(ends)
        if clean
    ]
    listed = said(json.dumps(boots) + "\n") if listed is None else listed
    down = said("".join(json.dumps(one) + "\n" for one in ended)) if down is None else down
    errors = f"{{ {said(says)}\n}} >&2\n" if says else ""
    h.program("journalctl", errors + f'case "$*" in\n*--list-boots*)\n{listed}\n;;\n*)\n{down}\n;; esac\n')
    return h


class Host:
    def __init__(self, uptime=UPTIME):
        self.uptime = uptime
        self.spec = {
            "uptime": uptime,
            "mounts": {"/etc": "etc", "/proc": "proc", "/sys": "sys", "/run": "run", "/var": "var"},
            "dirs": ["proc/net", "sys/fs/cgroup", "run/prom", "var/lib", "var/log"],
            "links": {}, "modes": {}, "processes": [], "programs": {}, "series": {}, "sockets": {}, "udp": {}, "dead": [],
        }  # fmt: skip
        self.files = {
            "etc/passwd": ACCOUNTS,
            "etc/group": "root:x:0:\n",
            "etc/nsswitch.conf": "passwd: files\ngroup: files\nhosts: files\n",
            "etc/login.defs": "UID_MIN 1000\nUID_MAX 60000\n",
            "proc/uptime": f"{uptime} 1.00\n",
        }

    def put(self, path, content):
        """CONTENT in the file PATH: a text, bytes, a function that makes it or a value written as
        JSON."""
        as_it_is = isinstance(content, (str, bytes)) or callable(content)
        self.files[path] = content if as_it_is else json.dumps(content)

    def link(self, path, target):
        self.spec["links"][path] = target

    def program(self, name, script):
        self.spec["programs"][name] = script

    def real(self, term="die", end="gone", **what):
        """A real process, told of in /proc as WHAT says (process()); its pid."""
        self.spec["processes"].append({"term": term, "end": end})
        pid = len(self.spec["processes"]) + 1
        self.process(pid, **what)
        return pid

    def process(self, pid, uid=2001, comm="python", cgroup=None, state="S", ppid=1, tty=0, session=None, cpu=0,
                age=6000.0, start=None, exe=None, argv=None, cwd=None, fds=(), io=None, ids=None, task=None,
                mounts=MOUNTS):  # fmt: skip
        """The files /proc/PID has; the key ("pid:start") a rule knows it by. TASK: {tid:
        (state, stack)} of its threads. FDS: where each descriptor leads, (path, "file") for
        one that is no directory; each on the mount of MOUNTS its path is under."""
        d = f"proc/{pid}"
        start = int((self.uptime - age) * TICKS) if start is None else start
        rest = [state, ppid, pid, pid if session is None else session, tty, -1, 0, 0, 0, 0, 0, int(cpu * TICKS), 0, 0,
                0, 20, 0, 1, 0, start, 0, 0]  # fmt: skip
        raw = comm if isinstance(comm, bytes) else comm.encode()
        self.put(f"{d}/stat", b"%d (%s) " % (pid, raw) + " ".join(map(str, rest)).encode() + b"\n")
        self.put(f"{d}/comm", raw + b"\n")
        said = "\t".join(map(str, ids or [uid] * 4))
        shown = raw.replace(b"\\", b"\\\\").replace(b"\n", b"\\n")  # as the kernel has it in status alone
        self.put(f"{d}/status", b"Name:\t%s\nUmask:\t0022\nState:\t%s (x)\n" % (shown, state.encode())
                 + f"Pid:\t{pid}\nPPid:\t{ppid}\nUid:\t{said}\nGid:\t{said}\n".encode())  # fmt: skip
        self.put(f"{d}/cgroup", (login(uid) if cgroup is None else cgroup) + "\n")
        words = [comm if isinstance(comm, str) else "x"] if argv is None else argv
        self.put(f"{d}/cmdline", "".join(w + "\0" for w in words))
        if exe:
            self.link(f"{d}/exe", exe)
        if cwd:
            self.link(f"{d}/cwd", cwd)
        self.spec["dirs"].append(f"{d}/fd")
        for number, target in enumerate(fds):
            target, kind = (target, "directory") if isinstance(target, str) else target
            self.link(f"{d}/fd/{number}", target)
            above = [
                m for m, (_, point) in mounts.items() if f"{target}/".startswith(f"{point.rstrip('/')}/")
            ]
            flags = os.O_DIRECTORY if kind == "directory" else os.O_APPEND
            self.put(
                f"{d}/fdinfo/{number}",
                f"pos:\t0\nflags:\t0{flags:o}\nmnt_id:\t{max(above, default=9)}\nino:\t1\n",
            )
        if cwd or fds:
            self.put(f"{d}/mountinfo", mountinfo(mounts))
        if io is not None:
            self.put(f"{d}/io", f"rchar: 1\nwchar: 1\nread_bytes: {io}\nwrite_bytes: 0\n")
        for tid, (how, stack) in (task or {}).items():
            self.put(f"{d}/task/{tid}/stat", f"{tid} (a (b) c) {how} 1 0 0 0 -1 0 0 0\n")
            self.put(f"{d}/task/{tid}/stack", stack)
            self.put(f"{d}/task/{tid}/status", f"Name:\tx\nUid:\t{said}\n")
        return f"{pid}:{start}"

    def key(self, pid, age=6000.0):
        return f"{pid}:{int((self.uptime - age) * TICKS)}"

    def thread(self, pid, comm, stack, state="S"):
        """A kernel thread with its stack."""
        self.put(f"proc/{pid}/comm", comm + "\n")
        self.put(f"proc/{pid}/stat", f"{pid} ({comm}) {state} 2 0 0 0 -1 2129984 0 0\n")
        self.put(f"proc/{pid}/stack", stack)

    def dead(self, path):
        """A filesystem at PATH, as the program sees it, that takes questions and never answers."""
        self.spec["dirs"].append(path.lstrip("/"))
        self.spec["dead"].append(path)

    def share(self, *paths):
        """The mount table of the program, with another host's filesystem at each of PATHS: a
        directory here, so that a look at what is in it is seen by its answer."""
        self.spec["dirs"] += [path.lstrip("/") for path in paths]
        rows = [f"{90 + n} 21 0:{90 + n} / {path} rw - nfs4 server:/x rw\n" for n, path in enumerate(paths)]
        self.put("proc/self/mountinfo", mountinfo(MOUNTS) + "".join(rows))

    def changes(self, path, *texts):
        """The file PATH says each of TEXTS in turn, one a reading."""
        self.files.pop(path, None)
        self.spec["series"][path] = list(texts)

    def case(self, **more):
        spec = {k: v for k, v in self.spec.items() if v}
        env = {"JUDGE_UPTIME": str(self.uptime), **more.pop("env", {})}
        files = world.files(spec, **self.files)
        return {"files": files, "through": world.THROUGH, "fakes": "", "env": env, **more}
