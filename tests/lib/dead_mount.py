"""A filesystem that has stopped answering, for a test of what must not wait for it.

    result = dead_mount.run(call[, taken, seconds])
                                       CALL(directory, fds) -> a JSON value, in a process of its
                                       own; HUNG where it was not back within SECONDS

A file server that is gone and a person's own FUSE program that sleeps look alike to who
stats a file there: the call never returns. This mounts such a FUSE filesystem in user and
mount namespaces of its own (nothing of the host's is touched, no privilege is needed). It
answers until CALL's process holds a directory and a file of it open (FDS) and stands in a
directory there; from then on it answers nothing. With taken=True it still takes each question,
as a program that sleeps on it: who asked then ends at no signal, not even SIGKILL. When the run ends its device is closed, which
frees whoever still waits (fuse(4)): no process stays behind.
"""

import contextlib
import ctypes
import json
import os
import select
import signal
import socket
import struct
import subprocess
import tempfile
import time
import unittest

import bounds

HUNG = "hung"
SECONDS = 4
NEWNS, NEWUSER = 0x20000, 0x10000000
REC, PRIVATE = 0x4000, 0x40000
LOOKUP, FORGET, GETATTR, OPEN, INIT, OPENDIR, INTERRUPT, FORGETS = 1, 2, 3, 14, 26, 27, 36, 42
NAMES = ["/"]  # each name asked for, its node its place: "file" is a file, any other a directory

libc = ctypes.CDLL(None, use_errno=True)


def _called(result):
    if result:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))


def own_namespaces():
    """This process in user and mount namespaces of its own, root in them."""
    uid, gid = os.getuid(), os.getgid()
    _called(libc.unshare(NEWUSER | NEWNS))
    for name, text in (("setgroups", "deny"), ("uid_map", f"0 {uid} 1"), ("gid_map", f"0 {gid} 1")):
        with open(f"/proc/self/{name}", "w") as f:
            f.write(text)
    _called(libc.mount(b"none", b"/", None, ctypes.c_ulong(REC | PRIVATE), None))


def mount(path, kind=b"fuse"):
    """The device of a FUSE filesystem mounted at PATH, whose requests nobody answers yet."""
    device = os.open("/dev/fuse", os.O_RDWR | os.O_CLOEXEC)
    options = f"fd={device},rootmode=40000,user_id=0,group_id=0,allow_other".encode()
    _called(libc.mount(b"dead", os.fsencode(path), kind, ctypes.c_ulong(0), options))
    return device


def answer(device):
    """Answers the next request: no attribute is kept, so every stat asks again."""
    asked = os.read(device, 1 << 17)
    _, opcode, unique, node = struct.unpack_from("<IIQQ", asked)
    if opcode in (FORGET, INTERRUPT, FORGETS):
        return

    def attributes(number):
        mode = 0o100644 if NAMES[number - 1] == b"file" else 0o40755
        return struct.pack("<6Q10I", number, *[0] * 5, *[0] * 3, mode, 1, 0, 0, 0, 4096, 0)

    error, body = 0, b""
    if opcode == INIT:
        body = struct.pack("<4IHHIIHHI28x", 7, 31, 0, 0, 1, 1, 4096, 1, 1, 0, 0)
    elif opcode == GETATTR:
        body = struct.pack("<QII", 0, 0, 0) + attributes(node)
    elif opcode == LOOKUP:
        name = asked[40:].rstrip(b"\0")
        if name not in NAMES:
            NAMES.append(name)
        number = NAMES.index(name) + 1
        body = struct.pack("<4QII", number, 0, 0, 0, 0, 0) + attributes(number)
    elif opcode in (OPEN, OPENDIR):
        body = struct.pack("<QII", 1, 0, 0)
    else:
        error = -38  # ENOSYS
    os.write(device, struct.pack("<IiQ", 16 + len(body), error, unique) + body)


def _numbers(pid):
    """The numbers of the FUSE connections in the mount table of the process PID."""
    try:
        with open(f"/proc/{pid}/mountinfo") as f:
            return {line.split()[2].partition(":")[2] for line in f if " - fuse " in line}
    except OSError:  # it is gone, or of a namespace this one may not look into
        return set()


def keep(handed, life):
    """Serves the filesystems whose devices come by the socket HANDED: takes every question and
    answers none, until HANDED or the pipe LIFE is closed at its other end, however that came.
    LIFE says the pid of the one that mounts them first.

    To be a process of its own, that never looks into such a filesystem, and the only one that
    has the devices: the kernel frees who waits there when the last one with the device is gone,
    and who waits there does not go, by no signal. A thread that waited in the process that also
    served it stayed for good, and Slurm took the node out of service (2026-12-27)."""
    pid, devices, both = None, [], True
    while both:
        for ready in select.select([life, handed, *devices], [], [])[0]:
            if ready == life:
                told = os.read(life, 32)
                pid, both = (int(told), both) if told else (pid, False)
            elif ready == handed:
                fds = socket.recv_fds(handed, 1, 1)[1]
                if not fds:
                    both = False
                    continue
                answer(fds[0])
                devices += fds
                handed.send(b".")
            else:
                try:
                    os.read(ready, 1 << 17)
                except OSError:  # unmounted
                    devices.remove(ready)
                    os.close(ready)
    # By its number while the device is held, so that the number is no other's yet: the way that
    # needs nobody to let go of anything. Then by the device.
    for number in _numbers(pid) if devices and pid else ():
        with contextlib.suppress(OSError), open(f"/sys/fs/fuse/connections/{number}/abort", "w") as f:
            f.write("1")
    for device in devices:
        os.close(device)


def hand_over(path, handed):
    """Mounts a filesystem at PATH that keep(), at the other end of HANDED, serves from then on:
    this process has the device no more when it returns."""
    device = mount(path)
    socket.send_fds(handed, [b"."], [device])
    os.close(device)
    if not handed.recv(1):
        raise OSError("nobody serves the filesystem")


def _asks(call, directory, said, device):
    """CALL's process: opens, stands there, says so and calls."""
    os.close(device)  # or the device would never be closed while this one waits
    # Its first close asks too, is told that there is no such question, and none asks again:
    # what this process starts can close what it inherited.
    os.close(os.open(f"{directory}/file", os.O_RDONLY))
    fds = [
        os.open(f"{directory}/below", os.O_RDONLY | os.O_DIRECTORY),
        os.open(f"{directory}/file", os.O_RDONLY),
    ]
    os.chdir(f"{directory}/home")
    os.write(said, b"open\n")
    time.sleep(0.2)  # the last answers are given, and none after them
    try:
        result = {"ok": call(directory, fds)}
    except BaseException as e:
        result = {"raised": repr(e)}
    os.write(said, json.dumps(result).encode() + b"\n")


def _serves(call, directory, said, taken, seconds):
    """The filesystem's process, which has CALL's below it; what it said goes to SAID."""
    own_namespaces()
    device = mount(directory)
    theirs, ours = os.pipe()
    child = os.fork()
    if not child:
        os.close(theirs)
        _asks(call, directory, ours, device)
        os._exit(0)
    os.close(ours)
    told, until = b"", time.monotonic() + seconds
    while told.count(b"\n") < 2 and time.monotonic() < until:
        alive = b"\n" not in told
        for ready in select.select([theirs, *([device] if alive or taken else [])], [], [], 0.1)[0]:
            if ready == device and alive:
                answer(device)
            elif ready == device:
                os.read(device, 1 << 17)
            else:
                more = os.read(theirs, 1 << 16)
                if not more:
                    until = 0
                told += more
    os.close(device)
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)
    os.write(said, told)


def in_a_vm():
    """Whether this kernel is a virtual machine's, asked from a container in one too, and of
    systemd's own command whatever the caller's PATH holds."""
    asked = ["/usr/bin/systemd-detect-virt", "--vm", "--quiet"]
    try:
        return subprocess.run(asked, timeout=bounds.CHILD).returncode == 0
    except OSError:
        return False


def only_in_a_vm():
    """The gate of every test that has such a filesystem made: skipped elsewhere, and counted
    (scripts/deepops/guest_tests.py)."""
    if not in_a_vm():
        raise unittest.SkipTest("a filesystem that answers nothing, only in a virtual machine")


def run(call, taken=False, seconds=SECONDS):
    """What CALL(directory, fds) returns while the filesystem at DIRECTORY answers nothing;
    HUNG where it does not return. Only in a virtual machine: a process that waits here ends
    at no signal, so a run that is killed can leave one in the kernel (D), and a compute node
    whose job does not end is taken out of service (2026-12-27: one for two hours). Skips the
    test elsewhere, and where the host allows no such mount."""
    only_in_a_vm()
    with tempfile.TemporaryDirectory() as top:
        theirs, ours = os.pipe()
        child = os.fork()
        if not child:
            try:
                _serves(call, top, ours, taken, seconds)
            except OSError as e:
                os.write(ours, json.dumps({"refused": str(e)}).encode())
            finally:
                os._exit(0)
        os.close(ours)
        with open(theirs, "rb") as f:
            told = f.read().decode()
        os.waitpid(child, 0)
    if told.startswith('{"refused"'):
        raise unittest.SkipTest(f"no namespaces or no FUSE here: {json.loads(told)['refused']}")
    said = told.split("\n")
    if said[0] != "open":
        raise AssertionError(f"the filesystem never came up: {told!r}")
    if not said[1]:
        return HUNG
    result = json.loads(said[1])
    if "raised" in result:
        raise AssertionError(result["raised"])
    return result["ok"]
