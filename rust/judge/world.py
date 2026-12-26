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
                {path: text}, written there while proc/PID stays}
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
    udp         {"127.0.0.1:53": [answer, ...]}: a server's answers in turn, the last from then
                on: "echo" (what was asked), "" (silence) or bytes in hexadecimal

What a process was sent and what was asked of a socket is left in the run's directory
(signals/PID, asked/NAME). Where the host refuses the namespaces the run says REFUSED, and
the case fails. Python 3.9 or newer, standard library only.
"""

import ctypes
import fcntl
import itertools
import json
import os
import pwd
import re
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time

REFUSED = "judge: no host of its own for this run: "
THROUGH = (sys.executable, "-I", "-B", os.path.abspath(__file__), "{dir}/world.json")
PROC = "proc"
NEWNS, NEWUSER, NEWPID, NEWNET, NEWTIME = 0x20000, 0x10000000, 0x20000000, 0x40000000, 0x80
BIND, REC, PRIVATE = 0x1000, 0x4000, 0x40000
MOUNT_SETATTR, HERE, RECURSIVE, READ_ONLY = 442, -100, 0x8000, 1  # mount_setattr(2)
DEATH_SIGNAL = 1  # PR_SET_PDEATHSIG
GET_FLAGS, SET_FLAGS, UP = 0x8913, 0x8914, 1  # of an interface
# What the host's own programs are started with: nothing of the case's.
SYSTEM = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
# Before the script of a case's program, which has the host's own tools.
STAND_IN = f"""#!/bin/bash
printf '%s\\0' "${{0##*/}}" "$@" >>"$JUDGE_CALLS"
printf '\\n' >>"$JUDGE_CALLS"
PATH={SYSTEM["PATH"]}
"""

libc = ctypes.CDLL(None, use_errno=True)


def files(spec, **more):
    """The files of a case whose host is SPEC, with MORE ({name: content}) beside it."""
    return {"world.json": json.dumps(spec), **more}


def called(result):
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return result


def mount(source, target, flags):
    called(libc.mount(os.fsencode(source), os.fsencode(target), None, ctypes.c_ulong(flags), None))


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
    with open(argv[0]) as f:
        spec = json.load(f)
    try:
        {"one": map_one, "range": map_range}[spec.get("ids", "one")]()
        called(libc.unshare(NEWNS | NEWPID | NEWNET | NEWTIME))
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
        try:
            os._exit(World(argv[0], spec).run(argv[1:]))
        except Exception as e:
            print(f"{REFUSED}{e!r}", file=sys.stderr, flush=True)
            os._exit(2)
    os.write(said, b".")
    status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    return status if status >= 0 else 128 - status


class World:
    """Process 1 of the run's own host."""

    def __init__(self, path, spec):
        self.spec, self.top = spec, os.path.dirname(os.path.abspath(path))
        self.place = os.path.dirname(self.top)
        self.lock = threading.Lock()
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
        processes = self.start_processes()
        stand_ins = os.path.join(self.place, "bin")
        os.mkdir(stand_ins)
        for name, script in self.spec.get("programs", {}).items():
            put(os.path.join(stand_ins, name), STAND_IN + script)
            os.chmod(os.path.join(stand_ins, name), 0o755)
        self.network()
        self.mount()
        self.serve()
        env = {**os.environ, "PATH": f"{stand_ins}:{os.environ['PATH']}"}
        program = os.posix_spawnp(argv[0], argv, env)
        while True:
            pid, status = os.waitpid(-1, 0)
            if pid == program:
                self.sort_asked()
                code = os.waitstatus_to_exitcode(status)
                return code if code >= 0 else 128 - code
            if pid in processes:
                self.ended(pid, status, processes[pid])

    def sort_asked(self):
        """What was asked, by the thing it was asked of: several are asked at a time."""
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
            subprocess.run(["ip", "addr", "add", address, "dev", "lo"], check=True, env=SYSTEM)

    def mount(self):
        """The host's mounts read-only but for the run's own place, then the case's
        directories over them, /proc last: until then it is needed."""
        mount("none", "/", REC | PRIVATE)
        mount(self.place, self.place, BIND)
        read_only("/", True)
        read_only(self.place, False)
        os.chdir(self.top)  # the same directory by its new mount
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

    def note(self, pid, line):
        with open(self.at(f"signals/{pid}"), "a") as f:
            f.write(line + "\n")

    def start_processes(self):
        """The real processes, by pid, each ready for a signal."""
        found = {}
        if self.spec.get("processes"):
            os.makedirs(self.at("signals"), exist_ok=True)
        for one in self.spec.get("processes", ()):
            ready, said = os.pipe()
            pid = os.fork()
            if not pid:
                self.stand_in(one.get("term", "die"), said)
            os.close(said)
            os.read(ready, 1)
            os.close(ready)
            found[pid] = one
        return found

    def stand_in(self, term, ready):
        pid = os.getpid()

        def told(number, _):
            self.note(pid, signal.Signals(number).name)
            if term == "exit" and number == signal.SIGTERM:
                os._exit(0)

        if term != "die":
            signal.signal(signal.SIGTERM, told)
        signal.signal(signal.SIGCHLD, told)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in range(3):
            os.dup2(null, fd)
        os.write(ready, b".")
        os.close(ready)
        while True:
            signal.pause()

    def ended(self, pid, status, one):
        number = status & 0x7F
        self.note(pid, f"ended by {signal.Signals(number).name}" if number else "exited")
        then, own = one.get("end", "gone"), self.at(f"{PROC}/{pid}")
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
        if self.spec.get("sockets") or self.spec.get("udp"):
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
        put in the place, so nobody can open one that is read already. Where the place went in
        between (its process ended), this reader is the last."""
        following = os.path.join(self.place, "pipe-" + path.replace("/", "-"))
        for text in itertools.chain(texts, itertools.repeat(texts[-1])):
            fd = os.open(path, os.O_WRONLY)  # once somebody reads
            os.mkfifo(following)
            try:
                os.rename(following, path)
            except FileNotFoundError:
                return
            finally:
                os.write(fd, text.encode())
                os.close(fd)

    def answer(self, listening, answers, log):
        kept = []
        while True:
            conn, _ = listening.accept()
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
                f.write(f"{line} {host.lower()}\n")
            one = next((a for a in answers if line.startswith(a["asked"])), {"status": 404})
            for path in one.get("remove", ()):
                os.rename(self.at(path), os.path.join(self.place, "gone-" + path.replace("/", "-")))
            if one.get("hang"):
                kept.append(conn)
                continue
            body = one.get("body", "")
            body = (body if isinstance(body, str) else json.dumps(body)).encode()
            told = (
                f"HTTP/1.1 {one.get('status', 200)} Told\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            try:
                conn.sendall(one["raw"].encode("latin-1") if "raw" in one else told)
            except OSError:  # it did not wait for the answer
                pass
            conn.close()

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
