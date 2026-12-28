#!/usr/bin/env python3
"""A host of its own for one run of the judge: `world.py SPEC.json PROGRAM ARGUMENTS`.

    Case(..., through=world.THROUGH, files=world.files({...}))

The program runs in user, mount, pid, time and network namespaces made for it. It is root
there and nothing outside: it signals only processes of the run, it can write nowhere but in the
run's directory and what the case mounts from it (every other mount is read-only: a judged
program that removes at a fixed path would remove ours), and all of it ends with the run, also
when the judge is killed. SPEC, in the run's directory, says what
the host is; it is taken away before the program starts. Its keys, all optional:

    ids         "one" (default): root alone, everything of the run its; "range": root and the
                subordinate IDs this account has (newuidmap), for real owners
    uptime      seconds since the boot when the run starts (both clocks that go by it)
    mounts      {"/etc": "etc"}: directories of the run put over the host's. Over /proc, /proc/self
                still is the process's own, unless the case has a proc/self
    links       {path: target}, dirs: [path], modes: {path: number} in the run's directory
    programs    {name: a bash script}, first on PATH, each call written down as the judge's
                other stand-ins write theirs
    processes   real processes, pid 2 and up in this order, each {"term": what it does at
                SIGTERM: "die" (default), "ignore", "exit"; "end": what then becomes of its
                proc/PID in the run's directory: "gone" (default), "stay", "zombie", or
                {path: text}, written there while proc/PID stays; "uid"; "uids": [real, effective,
                saved], where they differ}
    dead        [path]: a filesystem at each, as the program sees it, that takes every question
                and answers none (tests/lib/dead_mount.py): who opens anything there waits in
                the kernel for as long as the run lasts
    locked      [path]: SQLite databases another program is writing for as long as the run
    series      {path: [text, ...]}: a file that says something else at each reading, the
                last text from then on
    sockets     {path: [{"asked": the start of "METHOD URL", "status", "body", "raw", "hang",
                "remove": [path]}]}: HTTP over a unix socket, the first that fits
    visitors    {"after": a path, once it is there; "every": seconds, "times": how often one comes,
                "comm", "argv", "parent": a pid, "depth": how many processes deep under it}:
                processes only proc/PID tells of, each until shortly before the next ("{n}" in
                argv: which one)
    addresses   ["10.0.0.5/24"] of the run's one interface beside 127.0.0.1; no route leaves it
    beside      true: the run shares the judge's own loopback, for a program that also talks to a
                stand-in that listens there (cluster.Cluster); no addresses then
    udp         {"127.0.0.1:53": [answer, ...]}: a server's answers in turn, the last from then
                on: "echo" (what was asked), "" (silence) or bytes in hexadecimal

    root        true: the run has a root filesystem of its own in memory, not the host's with
                parts over it: /usr, the sources and the program read-only, everything else
                made for the case, so a program that changes owners, moves or removes
                anything anywhere finds nothing of the host. The keys below go with it; what
                is there afterwards is left in the run's directory (left), a line an entry
    cwd         where the program starts, "/" by default
    etc         {name: text} of its /etc, over ETC (null: none)
    tree        [[path, kind, {...}]] made in this order: dir, file (text, hex or size), link
                (to), hard (to), fifo, socket, mount (a filesystem of its own in memory; size,
                inodes); each with uid, gid (the uid), mode, mtime, atime, xattrs {name: hex}
    web         {"192.0.2.1:443": {"cert": file, "key": file, "answers": as in sockets, each with
                "host", the name asked for, and "location"}}: HTTPS, or HTTP without the files
    names       {host: [[address, ...], ...]}: a name server on 127.0.0.1:53 whose answers for a
                host change with each time it is asked, the last from then on
                With a root, a process may have a uid, a cwd, files it holds open ("opens") or locked ("locks"; "records", as lckpwdf(3) does) and
                directories of its own over the shared ones ("private": {"/tmp": path}), which "more"
                processes see with it

What a process was sent and what was asked of a socket is left in the run's directory
(signals/PID, asked/NAME). Where the host refuses the namespaces the run says REFUSED, and
the case fails. Python 3.9 or newer, standard library only.
"""

import ctypes
import fcntl
import hashlib
import http
import itertools
import json
import os
import pwd
import re
import shutil
import signal
import socket
import sqlite3
import ssl
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

REFUSED = "judge: no host of its own for this run: "
THROUGH = (sys.executable, "-I", "-B", os.path.abspath(__file__), "{dir}/world.json")
PROC = "proc"
PRELOAD = "WORLD_PRELOAD"  # keeps the program's preloads while the host is made
NEWNS, NEWUSER, NEWPID, NEWNET, NEWTIME = 0x20000, 0x10000000, 0x20000000, 0x40000000, 0x80
BIND, REC, PRIVATE = 0x1000, 0x4000, 0x40000
MOUNT_SETATTR, HERE, RECURSIVE, READ_ONLY = 442, -100, 0x8000, 1  # mount_setattr(2)
DEATH_SIGNAL = 1  # PR_SET_PDEATHSIG
GET_FLAGS, SET_FLAGS, UP = 0x8913, 0x8914, 1  # of an interface
# What the host's own programs are started with: nothing of the case's.
SYSTEM = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
# Before the script of a case's program, which has the host's own tools after the judge's.
STAND_IN = f"""#!/bin/bash
printf '%s\\0' "${{0##*/}}" "$@" >>"$JUDGE_CALLS"
printf '\\n' >>"$JUDGE_CALLS"
PATH="$PATH:{SYSTEM["PATH"]}"
"""

DETACH, PIVOT_ROOT = 0x2, 155
SOURCES = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The least an own root needs in /etc: accounts, and where they and the hosts are looked up.
ETC = {
    "passwd": "root:x:0:0:root:/root:/bin/bash\nnobody:x:65534:65534::/:/usr/sbin/nologin\n",
    "group": "root:x:0:\nnobody:x:65534:\n",
    "nsswitch.conf": "passwd: files\ngroup: files\nhosts: files\n",
    "login.defs": "UID_MIN 1000\nUID_MAX 60000\n",
    "hosts": "127.0.0.1 localhost\n",
}
LOADER = ("ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives")  # of the host's /etc
REASONS = {status.value: status.phrase for status in http.HTTPStatus}
KINDS = {
    stat.S_IFDIR: "dir",
    stat.S_IFREG: "file",
    stat.S_IFLNK: "link",
    stat.S_IFIFO: "fifo",
    stat.S_IFSOCK: "socket",
}
SET_BY_CASE = 1_700_000_000  # an older time was set by the case or carried by a move
SHOWN_WHOLE = 4000  # bytes

libc = ctypes.CDLL(None, use_errno=True)


def files(spec, **more):
    """The files of a case whose host is SPEC, with MORE ({name: content}) beside it."""
    return {"world.json": json.dumps(spec), **more}


def called(result):
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return result


def mount(source, target, flags, kind=None, options=None):
    texts = [text and text.encode() for text in (kind, options)]
    called(libc.mount(os.fsencode(source), os.fsencode(target), texts[0], ctypes.c_ulong(flags), texts[1]))


def make(path, kind, more):
    """One entry of a case's tree."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if kind in ("dir", "mount"):
        os.makedirs(path, exist_ok=True)
    if kind == "mount":
        given = [
            f"{option}={more[key]}"
            for option, key in (("size", "size"), ("nr_inodes", "inodes"))
            if key in more
        ]
        mount("tmpfs", path, 0, "tmpfs", ",".join(["mode=755", *given]))
    elif kind == "file":
        data = (
            bytes.fromhex(more["hex"])
            if "hex" in more
            else more.get("text", "").encode("utf-8", "surrogateescape")
        )
        with open(path, "wb") as f:
            f.write(data)
            f.truncate(more.get("size", len(data)))
    elif kind == "link":
        os.symlink(more["to"], path)
    elif kind == "hard":
        os.link(more["to"], path, follow_symlinks=False)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "socket":
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(path)
    elif kind != "dir":
        raise ValueError(f"no kind of entry: {kind}")
    if "uid" in more:
        os.chown(path, more["uid"], more.get("gid", more["uid"]), follow_symlinks=False)
    if "mode" in more:
        os.chmod(path, more["mode"])
    for name, value in more.get("xattrs", {}).items():
        os.setxattr(path, name, bytes.fromhex(value), follow_symlinks=False)
    if "mtime" in more or "atime" in more:
        last = more.get("mtime", more.get("atime"))
        os.utime(path, (more.get("atime", last), last), follow_symlinks=False)


def refuse_to_hide(needed, path):
    """ValueError where a mount on PATH would cover one of the directories NEEDED: the program was
    not found then, and that went for a difference, or for two runs alike."""
    for one in needed:
        if f"{one}/".startswith(f"{path.rstrip('/')}/"):
            raise ValueError(f"a mount on {path} would hide {one}: judge from a checkout elsewhere")


def entry(path, names):
    """What an entry is, on one line; NAMES keeps the first name of each file of several."""
    st = os.lstat(path)
    kind = KINDS.get(stat.S_IFMT(st.st_mode), "device")
    said = [ascii(path), kind, f"{stat.S_IMODE(st.st_mode):04o}", f"{st.st_uid}:{st.st_gid}"]
    if st.st_nlink > 1 and kind != "dir":
        said.append(f"{st.st_nlink} names, first {ascii(names.setdefault((st.st_dev, st.st_ino), path))}")
    if st.st_mtime < SET_BY_CASE:
        said.append(f"mtime {st.st_mtime_ns}")
    if kind == "link":
        return " ".join([*said, "->", ascii(os.readlink(path))])
    said += [f"{name}={os.getxattr(path, name).hex()}" for name in sorted(os.listxattr(path))]
    if kind == "file":
        with open(path, "rb") as f:
            data = f.read()
        said.append(
            repr(data)
            if len(data) <= SHOWN_WHOLE
            else f"{len(data)} bytes {hashlib.sha256(data).hexdigest()}"
        )
    return " ".join(said)


def read_only(path, on):
    """Makes the mount of PATH read-only with every one below it, or that one writable."""
    attributes = struct.pack("QQQQ", READ_ONLY if on else 0, 0 if on else READ_ONLY, 0, 0)
    called(libc.syscall(MOUNT_SETATTR, HERE, os.fsencode(path), RECURSIVE if on else 0, attributes,
                        len(attributes)))  # fmt: skip


def put(path, text):
    with open(path, "w") as f:
        f.write(text)


def map_one():
    """Root inside is this account; there is nobody else."""
    uid, gid = os.getuid(), os.getgid()
    called(libc.unshare(NEWUSER))
    put("/proc/self/setgroups", "deny")
    put("/proc/self/uid_map", f"0 {uid} 1")
    put("/proc/self/gid_map", f"0 {gid} 1")


def map_range():
    """Root inside is this account, the IDs from 1 the subordinate ones it has. The maps are
    written from outside, by the host's own setuid programs."""
    me, ready = os.getpid(), os.pipe()
    name = pwd.getpwuid(os.getuid()).pw_name
    ids = {
        "newuidmap": (["getsubids", name], os.getuid()),
        "newgidmap": (["getsubids", "-g", name], os.getgid()),
    }
    helper = os.fork()
    if not helper:
        os.close(ready[1])
        os.read(ready[0], 1)
        for program, (ask, own) in ids.items():
            first, count = (
                subprocess.run(ask, capture_output=True, text=True, errors="replace", check=True, env=SYSTEM)
                .stdout.split("\n")[0]
                .split()[-2:]
            )
            subprocess.run([program, str(me), "0", str(own), "1", "1", first, count], check=True, env=SYSTEM)
        os._exit(0)
    os.close(ready[0])
    called(libc.unshare(NEWUSER))
    os.write(ready[1], b".")
    os.close(ready[1])
    if os.waitpid(helper, 0)[1]:
        raise OSError("no range of subordinate IDs")
    os.setresgid(0, 0, 0)
    os.setresuid(0, 0, 0)


def set_clocks(uptime):
    """The clocks since the boot, for the processes started from here on."""
    lines = []
    for name, clock in (("monotonic", time.CLOCK_MONOTONIC), ("boottime", time.CLOCK_BOOTTIME)):
        seconds, nanos = divmod(int(uptime * 1e9) - time.clock_gettime_ns(clock), 10**9)
        lines.append(f"{name} {seconds} {nanos}\n")
    put("/proc/self/timens_offsets", "".join(lines))


def outside(argv):
    """Makes the namespaces and the run in them; the run's end becomes this process's."""
    if "LD_PRELOAD" in os.environ:  # the program's, whose steps are counted: none of ours
        env = {k: v for k, v in os.environ.items() if k != "JUDGE_PID"}
        env[PRELOAD] = env.pop("LD_PRELOAD")
        os.execve(sys.executable, [sys.executable, "-I", "-B", os.path.abspath(__file__), *argv], env)
    with open(argv[0]) as f:
        spec = json.load(f)
    if spec.get("dead") and not dead_mounts().in_a_vm():
        print(f"{REFUSED}a filesystem that answers nothing, outside a virtual machine", file=sys.stderr)
        return 2
    called(libc.prctl(DEATH_SIGNAL, signal.SIGKILL, 0, 0, 0))  # with the judge, however that ends
    keeper, life, handed = kept_outside() if spec.get("dead") else (None, None, None)
    try:
        {"one": map_one, "range": map_range}[spec.get("ids", "one")]()
        called(libc.unshare(NEWNS | NEWPID | NEWTIME | (0 if spec.get("beside") else NEWNET)))
        if "uptime" in spec:
            set_clocks(spec["uptime"])
    except (OSError, StopIteration, subprocess.CalledProcessError) as e:
        print(f"{REFUSED}{e!r}", file=sys.stderr)
        return 2
    ready, said = os.pipe()
    child = os.fork()
    if not child:
        called(libc.prctl(DEATH_SIGNAL, signal.SIGKILL, 0, 0, 0))
        os.close(said)
        if not os.read(ready, 1):  # the parent went before this one was tied to it
            os._exit(2)
        os.close(ready)
        if keeper:
            os.close(life)  # the guard's end alone: a world that hangs closes nothing
        try:
            os._exit(World(argv[0], spec, handed).run(argv[1:]))
        except Exception as e:
            print(f"{REFUSED}{e!r}", file=sys.stderr, flush=True)
            os._exit(2)
    if keeper:
        handed.close()
        os.write(life, str(child).encode())
    os.write(said, b".")
    status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    if keeper:
        os.close(life)
        os.waitpid(keeper, 0)
    return status if status >= 0 else 128 - status


def dead_mounts():
    """The tests' own module of filesystems that answer nothing."""
    if os.path.join(SOURCES, "tests/lib") not in sys.path:
        sys.path.append(os.path.join(SOURCES, "tests/lib"))
    import dead_mount

    return dead_mount


def kept_outside():
    """The process that serves the run's dead filesystems, outside its namespaces: (its pid, the
    end of a pipe that ends it when nobody has it open, the socket that takes the devices)."""
    theirs, life = os.pipe()
    given, handed = socket.socketpair()
    pid = os.fork()
    if not pid:
        os.close(life)
        handed.close()
        null = os.open(os.devnull, os.O_RDWR)
        for fd in range(3):  # who reads the run's output waits for its last holder
            os.dup2(null, fd)
        try:
            dead_mounts().keep(given, theirs)
        finally:
            os._exit(0)
    os.close(theirs)
    given.close()
    return pid, life, handed


class World:
    """Process 1 of the run's own host."""

    def __init__(self, path, spec, keeper=None):
        self.spec, self.top = spec, os.path.dirname(os.path.abspath(path))
        self.keeper = keeper  # whom the dead filesystems are handed to; open as long as this lives
        self.place = os.path.dirname(self.top)
        self.lock = threading.Lock()
        self.greeting = 0  # connections whose TLS handshake is under way
        self.writers = []
        os.unlink(path)

    def at(self, path):
        return os.path.join(self.top, path)

    def run(self, argv):
        os.umask(0o022)
        for path in self.spec.get("dirs", ()):
            os.makedirs(self.at(path), exist_ok=True)
        for path, target in self.spec.get("links", {}).items():
            os.makedirs(os.path.dirname(self.at(path)), exist_ok=True)
            os.symlink(target, self.at(path))
        for path, mode in self.spec.get("modes", {}).items():
            os.chmod(self.at(path), mode)
        if self.spec.get("root"):  # the processes hold what is in the tree
            argv = self.new_root(argv)
        processes = self.processes = self.start_processes()
        stand_ins = os.path.join(self.place, "bin")
        os.mkdir(stand_ins)
        for name, script in self.spec.get("programs", {}).items():
            put(os.path.join(stand_ins, name), STAND_IN + script)
            os.chmod(os.path.join(stand_ins, name), 0o755)
        if not self.spec.get("beside"):
            self.network()
        self.mount()
        self.serve()
        env = {**os.environ, "PATH": f"{stand_ins}:{os.environ['PATH']}"}
        env["LD_PRELOAD"] = env.pop(PRELOAD, "")
        if "cwd" in self.spec:
            os.chdir(self.spec["cwd"])
        program = os.posix_spawnp(argv[0], argv, env)
        os.chdir(self.top)
        while True:
            pid, status = os.waitpid(-1, 0)
            if pid == program:
                self.settle(processes)
                self.sort_asked()
                if self.spec.get("root"):
                    put(self.at("left"), self.left())
                code = os.waitstatus_to_exitcode(status)
                return code if code >= 0 else 128 - code
            if pid in processes:
                self.ended(pid, status, processes[pid])

    def settle(self, processes):
        """What the program ended goes, too, where the program was gone first: a process takes its
        signal when the kernel next runs it, and the host was left with one that had been ended.
        A tenth of a second in which none goes is the end of it."""
        until = time.monotonic() + 0.1
        while processes and time.monotonic() < until:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid in processes:
                self.ended(pid, status, processes[pid])
                until = time.monotonic() + 0.1
            elif not pid:
                time.sleep(0.01)

    def sort_asked(self):
        """What was asked, by the thing it was asked of: several are asked at a time. A program
        that trusts no certificate is gone before the server has heard so."""
        until = time.monotonic() + 5
        while self.greeting and time.monotonic() < until:
            time.sleep(0.01)
        with self.lock:
            for name in os.listdir(self.at("asked")) if os.path.isdir(self.at("asked")) else ():
                with open(self.at(f"asked/{name}")) as f:
                    lines = f.readlines()
                lines.sort(key=lambda line: "".join(re.findall("[0-9a-f]{64}", line)))
                put(self.at(f"asked/{name}"), "".join(lines))

    def network(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            asked = struct.pack("16sH14x", b"lo", 0)
            flags = struct.unpack("16sH14x", fcntl.ioctl(s, GET_FLAGS, asked))[1]
            fcntl.ioctl(s, SET_FLAGS, struct.pack("16sH14x", b"lo", flags | UP))
        for address in self.spec.get("addresses", ()):
            # An address of IPv6 cannot be bound while it is looked for elsewhere.
            now = ["nodad"] if ":" in address else []
            subprocess.run(["ip", "addr", "add", address, "dev", "lo", *now], check=True, env=SYSTEM)

    def mount(self):
        """The host's mounts read-only but for the run's own place (its own root has them so
        already), then the case's directories over them, /proc last: until then it is needed."""
        if not self.spec.get("root"):
            mount("none", "/", REC | PRIVATE)
            mount(self.place, self.place, BIND)
            read_only("/", True)
            read_only(self.place, False)
            os.chdir(self.top)  # the same directory by its new mount
            self.see_only_ours_is_writable({self.place})
        mounts = dict(self.spec.get("mounts", {}))
        ours = mounts.pop("/proc", None)
        for target, source in mounts.items():
            mount(self.at(source), target, BIND)
        if ours:
            real = os.path.join(self.place, "proc-real")
            os.mkdir(real)
            mount("/proc", real, BIND | REC)
            if not os.path.lexists(self.at(f"{ours}/self")):
                os.symlink(os.path.join(real, "self"), self.at(f"{ours}/self"))
            mount(self.at(ours), "/proc", BIND)
        if self.spec.get("dead"):
            for path in self.spec["dead"]:
                os.makedirs(path, exist_ok=True)
                dead_mounts().hand_over(path, self.keeper)

    def new_root(self, argv):
        """The run's own root, entered for good: the host's is let go of. The words that start
        the program there, which stands in the run's place and is no directory of the root: both
        programs of a case find the same one."""
        mount("none", "/", REC | PRIVATE)
        top = os.path.join(self.place, "root")
        os.mkdir(top)
        mount("tmpfs", top, 0, "tmpfs", "mode=755")
        for name in ("proc", "dev", "run", "root", "home", "var", "etc"):
            os.mkdir(f"{top}/{name}")
        for name in ("tmp", "var/tmp"):
            os.mkdir(f"{top}/{name}")
            os.chmod(f"{top}/{name}", 0o1777)
        program = os.path.dirname(os.path.realpath(shutil.which(argv[0]) or argv[0]))
        above = os.path.dirname(self.place)  # the preloads, the stand-ins, a broken copy of the package
        tools = [os.path.realpath(p) for p in os.environ["PATH"].split(":") if os.path.isdir(p)]
        self.kept = ["/usr", SOURCES]
        for path in (os.path.realpath(SOURCES), above, *tools):
            if not any(f"{path}/".startswith(f"{up}/") for up in self.kept):
                self.kept.append(path)
        self.ways = set()  # the directories that only lead to what is mounted
        for path in [*self.kept, self.place]:
            steps = path.split("/")[1:]
            self.ways |= {"/" + "/".join(steps[:n]) for n in range(1, len(steps) + 1)}
        self.ways = {way for way in self.ways if not os.path.lexists(top + way)}
        for path in self.kept:
            os.makedirs(top + path, exist_ok=True)
            mount(path, top + path, BIND)  # and not what is mounted below it: this root is
            read_only(top + path, True)
        mount(self.place, top + self.place, BIND)
        if not program.startswith("/usr/"):
            beside = os.path.join(self.place, "program")
            os.mkdir(beside)
            mount(program, top + beside, BIND)
            read_only(top + beside, True)
            argv = [os.path.join(beside, os.path.basename(argv[0])), *argv[1:]]
        for name in ("bin", "sbin", "lib", "lib64"):
            if os.path.islink(f"/{name}"):
                os.symlink(os.readlink(f"/{name}"), f"{top}/{name}")
        for name in ("null", "zero", "full", "urandom", *(("fuse",) if self.spec.get("dead") else ())):
            put(f"{top}/dev/{name}", "")
            mount(f"/dev/{name}", f"{top}/dev/{name}", BIND)
        os.symlink("/proc/self/fd", f"{top}/dev/fd")
        for name in LOADER:
            if os.path.isdir(f"/etc/{name}"):
                shutil.copytree(f"/etc/{name}", f"{top}/etc/{name}", symlinks=True)
            elif os.path.exists(f"/etc/{name}"):
                shutil.copy(f"/etc/{name}", f"{top}/etc/{name}")
        for name, text in {**ETC, **self.spec.get("etc", {})}.items():
            if text is not None:
                put(f"{top}/etc/{name}", text)
        mount("proc", f"{top}/proc", 0, "proc")
        os.chdir(top)
        called(libc.syscall(PIVOT_ROOT, b".", b"."))  # the old root on the new one, then off it
        called(libc.umount2(b".", DETACH))
        os.chdir("/")
        self.see_only_ours_is_writable({"/", "/proc", self.place})
        os.umask(0)  # a mode of the tree is the case's own
        for path, kind, *more in self.spec.get("tree", ()):
            if kind == "mount":
                refuse_to_hide([*self.kept, self.place], path)
            make(path, kind, more[0] if more else {})
        os.umask(0o022)
        return argv

    def see_only_ours_is_writable(self, ours):
        """Refuses the run, before anything of the case is mounted or started, where a
        filesystem other than OURS could be written: it would be the host's."""
        with open("/proc/self/mountinfo") as f:
            for line in f:
                point, options = line.split()[4:6]
                if "ro" not in options.split(",") and point not in ours and not point.startswith("/dev/"):
                    raise OSError(f"{point} of the host's could be written")

    def left(self):
        """Every entry of the run's own root, in the order of the names."""
        names, lines, todo = {}, [], ["/"]
        etc = (f"/etc/{name}" for name in LOADER)
        apart = {*self.kept, self.place, "/proc", "/dev", *etc, *self.spec.get("dead", ())}
        while todo:
            path = todo.pop()
            if path not in self.ways:
                lines.append(entry(path, names))
            if stat.S_ISDIR(os.lstat(path).st_mode):
                below = sorted((os.path.join(path, name) for name in os.listdir(path)), reverse=True)
                todo += [each for each in below if each not in apart]
        for pid, one in self.processes.items():
            for place, theirs in one.get("private", {}).items():
                seen = os.path.exists(theirs) and os.path.samefile(f"/proc/{pid}/root{place}", theirs)
                lines.append(f"process {pid} sees {'its own' if seen else 'the shared'} {place}")
        return "\n".join(lines) + "\n"

    def note(self, pid, line):
        with open(self.at(f"signals/{pid}"), "a") as f:
            f.write(line + "\n")

    def start_processes(self):
        """The real processes, by pid, each ready for a signal."""
        found = {}
        if self.spec.get("processes"):
            os.makedirs(self.at("signals"), exist_ok=True)
            os.chmod(self.at("signals"), 0o1777)  # each writes its own, whoever it is
        for one in self.spec.get("processes", ()):
            ready, said = os.pipe()
            pid = os.fork()
            if not pid:
                kept = [os.open(path, os.O_RDONLY) for path in (*one.get("opens", ()), *one.get("locks", ()))]
                for fd in kept[len(one.get("opens", ())) :]:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                for path in one.get("records", ()):  # a record lock, which the process keeps
                    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
                    os.set_inheritable(fd, True)
                    fcntl.lockf(fd, fcntl.LOCK_EX)
                if "private" in one:  # as pam_namespace gives a login its own directories
                    called(libc.unshare(NEWNS))
                    for place, theirs in one["private"].items():
                        mount(theirs, place, BIND)
                    for _ in range(one.get("more", 0)):  # of the same login
                        if not os.fork():
                            break
                os.chdir(one.get("cwd", "/"))
                if "uid" in one:
                    os.setgroups([])
                    os.setresgid(*[one.get("gid", one["uid"])] * 3)
                    os.setresuid(*one.get("uids", [one["uid"]] * 3))
                if self.spec.get("root"):
                    if one.get("term") == "ignore":
                        signal.signal(signal.SIGTERM, signal.SIG_IGN)
                    for fd in kept:
                        os.set_inheritable(fd, True)
                    # A process made here, not on the host: /proc shows its files to root. The
                    # end of the pipe, at the exec, says that it stands.
                    os.execv("/usr/bin/sleep", ["sleep", "infinity"])
                self.stand_in(one.get("term", "die"), said, kept)
            os.close(said)
            os.read(ready, 1)
            os.close(ready)
            found[pid] = one
        return found

    def stand_in(self, term, ready, kept):
        pid = os.getpid()

        def told(number, _):
            self.note(pid, signal.Signals(number).name)
            if term == "exit" and number == signal.SIGTERM:
                os._exit(0)

        if term != "die":
            signal.signal(signal.SIGTERM, told)
        signal.signal(signal.SIGCHLD, told)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in set(range(3)) - set(kept):
            os.dup2(null, fd)
        os.write(ready, b".")
        os.close(ready)
        while True:
            signal.pause()

    def ended(self, pid, status, one):
        number = status & 0x7F
        self.note(pid, f"ended by {signal.Signals(number).name}" if number else "exited")
        then, own = one.get("end", "stay" if self.spec.get("root") else "gone"), self.at(f"{PROC}/{pid}")
        if then == "gone":  # at once, as a process goes
            os.rename(own, os.path.join(self.place, f"gone-{pid}"))
        elif then == "zombie":
            with open(f"{own}/stat") as f:
                before, _, after = f.read().rpartition(")")
            self.replace(f"{own}/stat", f"{before}) Z{after[2:]}")
        elif isinstance(then, dict):
            for path, text in then.items():
                self.replace(os.path.join(own, path), text)

    def replace(self, path, text):
        beside = os.path.join(self.place, "new")
        put(beside, text)
        os.rename(beside, path)

    def serve(self):
        """The databases held, the files that change, the visitors, the sockets and the servers,
        each by a thread of its own."""
        for path in self.spec.get("locked", ()):
            writer = sqlite3.connect(self.at(path), isolation_level=None)
            writer.execute("BEGIN EXCLUSIVE")
            self.writers.append(writer)
        for path, texts in self.spec.get("series", {}).items():
            path = self.at(path)
            if os.path.lexists(path):
                os.unlink(path)
            os.mkfifo(path)
            threading.Thread(target=self.tell, args=(path, texts), daemon=True).start()
        if self.spec.get("visitors"):
            threading.Thread(target=self.visit, kwargs=self.spec["visitors"], daemon=True).start()
        if self.spec.get("sockets") or self.spec.get("udp") or self.spec.get("web"):
            os.makedirs(self.at("asked"), exist_ok=True)
        for path, answers in self.spec.get("sockets", {}).items():
            os.makedirs(os.path.dirname(self.at(path)), exist_ok=True)
            listening = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            os.chdir(os.path.dirname(self.at(path)))  # an address holds 107 bytes of path
            listening.bind(os.path.basename(path))
            os.chdir(self.top)
            listening.listen(16)
            log = self.at("asked/" + os.path.basename(path))
            threading.Thread(target=self.answer, args=(listening, answers, log), daemon=True).start()
        for address, one in self.spec.get("web", {}).items():
            host, _, port = address.rpartition(":")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER) if "cert" in one else None
            if context:
                context.load_cert_chain(self.at(one["cert"]), self.at(one["key"]))
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            listening = socket.create_server((host.strip("[]"), int(port)), family=family, backlog=16)
            log = self.at("asked/web-" + address)
            threading.Thread(
                target=self.answer, args=(listening, one["answers"], log, True, context), daemon=True
            ).start()
        if self.spec.get("names"):
            server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            server.bind(("127.0.0.1", 53))
            threading.Thread(target=self.resolve, args=(server,), daemon=True).start()
        for address, answers in self.spec.get("udp", {}).items():
            host, _, port = address.rpartition(":")
            server = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
            server.bind((host, int(port)))
            log = self.at("asked/udp-" + address)
            threading.Thread(target=self.datagrams, args=(server, answers, log), daemon=True).start()

    def visit(self, after, every, times, comm, argv, parent, depth):
        """Processes that come and go below PARENT, as a loop's do."""
        while not os.path.exists(self.at(after)):
            time.sleep(0.02)
        time.sleep(1.2)  # a program on a busy host is slow to begin its watch
        for n in range(times):
            began, above, came = time.monotonic(), parent, []
            for level in range(depth):
                pid = 5000 + n * depth + level
                last = level == depth - 1
                name, words = (comm, [a.replace("{n}", str(n)) for a in argv]) if last else ("sh", ["sh"])
                beside = os.path.join(self.place, f"visitor-{pid}")
                os.mkdir(beside)
                put(
                    f"{beside}/stat",
                    f"{pid} ({name}) S {above} {pid} {pid} 0 -1 {'0 ' * 9}20 0 1 0 {pid} 0 0\n",
                )
                put(f"{beside}/cmdline", "".join(word + "\0" for word in words))
                os.rename(beside, self.at(f"{PROC}/{pid}"))
                came.append(pid)
                above = pid
            time.sleep(every - 0.1)
            for pid in came:
                os.rename(self.at(f"{PROC}/{pid}"), os.path.join(self.place, f"gone-{pid}"))
            time.sleep(max(0.0, began + every - time.monotonic()))

    def tell(self, path, texts):
        """Each reader gets a pipe of its own: while one waits for its text, the next pipe is
        put in the place, so nobody can open one that is read already. Each is opened by a second
        name of ours, not by the place: that goes with its process, and a reader that had come to
        the pipe just before then waited for ever."""
        named = path.replace("/", "-")
        following, own = (os.path.join(self.place, f"{kind}-{named}") for kind in ("pipe", "told"))
        try:
            os.link(path, own)
        except FileNotFoundError:  # its process ended before anybody read
            return
        for text in itertools.chain(texts, itertools.repeat(texts[-1])):
            fd = os.open(own, os.O_WRONLY)  # once somebody reads
            os.unlink(own)
            os.mkfifo(following)
            os.link(following, own)
            try:
                os.rename(following, path)
            except FileNotFoundError:
                return
            finally:
                os.write(fd, text.encode())
                os.close(fd)

    def answer(self, listening, answers, log, web=False, context=None):
        kept = []
        while True:
            conn, _ = listening.accept()
            if context:
                with self.lock:
                    self.greeting += 1
                try:
                    conn = context.wrap_socket(conn, server_side=True)
                except OSError:  # it does not trust the certificate
                    conn = None
                with self.lock:
                    self.greeting -= 1
                    if not conn:
                        with open(log, "a") as f:
                            f.write("no TLS\n")
                if not conn:
                    continue
            asked = b""
            while b"\r\n\r\n" not in asked:
                more = conn.recv(65536)
                if not more:
                    break
                asked += more
            head = asked.decode(errors="replace").split("\r\n")
            line = head[0].rpartition(" ")[0]
            host = next((h for h in head[1:] if h.lower().startswith("host:")), "")
            with self.lock, open(log, "a") as f:
                f.write(f"{urllib.parse.unquote_plus(line) if web else line} {host.lower()}\n")
            named = host.partition(":")[2].strip()
            fits = (a for a in answers if line.startswith(a["asked"]) and a.get("host", named) == named)
            one = next(fits, {"status": 404})
            for path in one.get("remove", ()):
                os.rename(self.at(path), os.path.join(self.place, "gone-" + path.replace("/", "-")))
            if one.get("hang"):
                kept.append(conn)
                continue
            body = one.get("body", "")
            body = (body if isinstance(body, str) else json.dumps(body)).encode()
            to = f"Location: {one['location']}\r\n" if "location" in one else ""
            head = f"HTTP/1.1 {one.get('status', 200)} {REASONS.get(one.get('status', 200), 'Told')}\r\n{to}Content-Length: {len(body)}\r\n\r\n"
            told = head.encode() + body
            try:
                conn.sendall(one["raw"].encode("latin-1") if "raw" in one else told)
            except OSError:  # it did not wait for the answer
                pass
            conn.close()

    def resolve(self, server):
        """A name server: of what is asked it reads the name and the kind (RFC 1035 4.1)."""
        asked_of = {}
        while True:
            asked, sender = server.recvfrom(4096)
            at, labels = 12, []
            while asked[at]:
                labels.append(asked[at + 1 : at + 1 + asked[at]].decode())
                at += asked[at] + 1
            host, (kind,) = ".".join(labels), struct.unpack_from(">H", asked, at + 1)
            turns = self.spec["names"].get(host, [])
            told = []
            if kind == 1 and turns:
                number = asked_of[host] = asked_of.get(host, 0) + 1
                told = turns[min(number, len(turns)) - 1]
            head = asked[:2] + struct.pack(">HHHHH", 0x8180 if turns else 0x8183, 1, len(told), 0, 0)
            answers = (b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 0, 4) + socket.inet_aton(a) for a in told)
            server.sendto(head + asked[12 : at + 5] + b"".join(answers), sender)

    def datagrams(self, server, answers, log):
        number = 0
        while True:
            asked, sender = server.recvfrom(65536)
            with self.lock, open(log, "a") as f:
                f.write(asked.hex() + "\n")
            one = answers[min(number, len(answers) - 1)]
            number += 1
            if one:
                server.sendto(asked if one == "echo" else bytes.fromhex(one), sender)


if __name__ == "__main__":
    sys.exit(outside(sys.argv[1:]))
