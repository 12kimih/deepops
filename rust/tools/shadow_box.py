"""A box in which a program sees the live host and can change nothing of it.

    shadow_box.py SPEC.json      runs the program of SPEC in the box; called by shadow.py

What holds the program (rust/SHADOW.md says what each layer is for, and what is left if one of
them failed):

  account    it runs as an account number nobody has, with two capabilities, both to read:
             any file (CAP_DAC_READ_SEARCH) and what /proc says of any process
             (CAP_SYS_PTRACE). The bounding set holds no other, so nothing it starts gets one
  processes  a PID namespace of its own: the numbers of the host's processes, which it reads in
             the host's /proc, name nothing it could signal
  files      every mount read-only and without devices, in a mount namespace of its own; what
             it writes is a copy, of the directories SPEC names; and Landlock refuses every
             write outside those copies by the file itself, whatever path leads to it
             (/proc/1/root is the live host's)
  calls      seccomp refuses every socket (so no daemon, no network, no message), ptrace and its
             kin, mounts, namespaces, modules, quotas, clocks and the rings that pass a filter by
  commands   each that it runs is a stand-in, which asks shadow.py for the answer

A layer that cannot be had is no shadow: the box ends with 125 and says which. Linux 5.13 or
newer, x86_64. Python 3.9 or newer, standard library only.
"""

import ctypes
import json
import os
import platform
import resource
import signal
import struct
import sys

FAILED = 125
libc = ctypes.CDLL(None, use_errno=True)
NEWNS, NEWIPC, NEWPID = 0x20000, 0x8000000, 0x20000000
BIND, REC, PRIVATE = 0x1000, 0x4000, 0x40000
MS_NOSUID, MS_NODEV = 2, 4
RDONLY, NOSUID, NODEV, NOEXEC = 1, 2, 4, 8  # mount_setattr(2)
HERE, RECURSIVE = -100, 0x8000
MOUNT_SETATTR, LANDLOCK_CREATE, LANDLOCK_ADD, LANDLOCK_RESTRICT = 442, 444, 445, 446
PR_SET_PDEATHSIG, PR_CAPBSET_DROP, PR_SET_NO_NEW_PRIVS, PR_CAP_AMBIENT, PR_SET_SECCOMP = 1, 24, 38, 47, 22
READ_SEARCH, PTRACE = 2, 19
KEPT = (READ_SEARCH, PTRACE)
DEVICES = ("null", "zero", "full", "random", "urandom")

# Landlock's rights that change a file: write, remove a directory or a file, make each kind of
# entry (ABI 1), link and rename across directories (2), truncate (3).
WRITES = {1: sum(1 << bit for bit in (1, 4, 5, 6, 7, 8, 9, 10, 11, 12)), 2: 1 << 13, 3: 1 << 14}

# x86_64's numbers of the calls that are refused, by what they could do.
REFUSED = {
    "socket": 41, "socketpair": 53, "io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427,
    "ptrace": 101, "process_vm_readv": 310, "process_vm_writev": 311, "pidfd_getfd": 438, "kcmp": 312,
    "process_madvise": 440, "process_mrelease": 448, "move_pages": 279, "migrate_pages": 256,
    "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161, "open_tree": 428, "move_mount": 429, "fsopen": 430,
    "fsconfig": 431, "fsmount": 432, "fspick": 433, "mount_setattr": 442, "open_by_handle_at": 304,
    "unshare": 272, "setns": 308, "clone3": 435, "bpf": 321, "perf_event_open": 298, "userfaultfd": 323,
    "init_module": 175, "finit_module": 313, "delete_module": 176, "kexec_load": 246, "kexec_file_load": 320,
    "reboot": 169, "swapon": 167, "swapoff": 168, "acct": 163, "quotactl": 179, "quotactl_fd": 443,
    "settimeofday": 164, "clock_settime": 227, "clock_adjtime": 305, "adjtimex": 159, "sethostname": 170,
    "setdomainname": 171, "iopl": 172, "ioperm": 173, "syslog": 103, "keyctl": 250, "add_key": 248, "request_key": 249,
    "mknod": 133, "mknodat": 259, "ioprio_set": 251, "vhangup": 153, "personality": 135,
}  # fmt: skip
CLONE, EPERM, ENOSYS = 56, 1, 38
NAMESPACES = 0x7E020080  # every CLONE_NEW* flag


def called(result, what):
    if result < 0:
        number = ctypes.get_errno()
        raise OSError(number, f"{what}: {os.strerror(number)}")
    return result


def mount(source, target, flags, kind=None, options=None):
    words = [word and os.fsencode(word) for word in (source, target, kind, options)]
    result = libc.mount(words[0], words[1], words[2], ctypes.c_ulong(flags), words[3])
    called(result, f"mount on {target}")


def attributes(path, put, clear=0, recursive=False):
    given = struct.pack("QQQQ", put, clear, 0, 0)
    flags = RECURSIVE if recursive else 0
    called(
        libc.syscall(MOUNT_SETATTR, HERE, os.fsencode(path), flags, given, len(given)),
        f"mount_setattr {path}",
    )


def files(spec):
    """The mounts: the host's, read-only and without devices; over them the copies the program
    may write, the files it is given in place of the host's, and the stand-ins."""
    mount("none", "/", REC | PRIVATE)
    attributes("/", RDONLY | NODEV | NOSUID, recursive=True)
    for name in DEVICES:
        mount(f"/dev/{name}", f"/dev/{name}", BIND)
        attributes(f"/dev/{name}", RDONLY, NODEV)
    for path, copy in spec["writable"].items():
        mount(copy, path, BIND)
        attributes(path, NODEV | NOSUID, RDONLY)
    for path, instead in spec["instead"].items():
        mount(instead, path, BIND)
        # Ubuntu mounts /run without exec, where the stand-ins lie.
        attributes(path, RDONLY | NODEV | NOSUID, NOEXEC)


def landlock(writable):
    """Refuses each write to a file that is not below one of WRITABLE, by the file and not by
    the path; for good, for this process and all it starts."""
    abi = called(libc.syscall(LANDLOCK_CREATE, None, 0, 1), "this kernel has no Landlock")
    rights = sum(bits for since, bits in WRITES.items() if since <= abi)
    handled = struct.pack("Q", rights)
    ruleset = called(libc.syscall(LANDLOCK_CREATE, handled, len(handled), 0), "landlock_create_ruleset")
    for path in [*writable, "/dev/null"]:
        place = os.open(path, os.O_PATH | os.O_CLOEXEC)
        allowed = rights if os.path.isdir(path) else rights & (1 << 1 | 1 << 14)
        rule = struct.pack("=Qi", allowed, place)
        called(libc.syscall(LANDLOCK_ADD, ruleset, 1, rule, 0), f"landlock_add_rule {path}")
        os.close(place)
    called(libc.syscall(LANDLOCK_RESTRICT, ruleset, 0), "landlock_restrict_self")
    os.close(ruleset)


def seccomp():
    """Refuses the calls of REFUSED, and a clone with a namespace of its own."""
    load, jump_equal, jump_least, jump_set, give = 0x20, 0x15, 0x35, 0x45, 0x06
    allow, kill = 0x7FFF0000, 0x80000000

    def refuse(number):
        return 0x00050000 | number

    lines = [
        (load, 0, 0, 4), (jump_equal, 1, 0, 0xC000003E), (give, 0, 0, kill),  # another architecture's numbers
        (load, 0, 0, 0), (jump_least, 0, 1, 0x40000000), (give, 0, 0, refuse(EPERM)),  # and x32's
    ]  # fmt: skip
    for name, number in REFUSED.items():
        # A C library that meets no clone3 uses clone, whose flags can be read.
        lines += [(jump_equal, 0, 1, number), (give, 0, 0, refuse(ENOSYS if name == "clone3" else EPERM))]
    lines += [
        (jump_equal, 0, 3, CLONE),
        (load, 0, 0, 16),
        (jump_set, 0, 1, NAMESPACES),
        (give, 0, 0, refuse(EPERM)),
    ]
    lines += [(give, 0, 0, allow)]
    program = b"".join(struct.pack("HBBI", *line) for line in lines)
    kept = ctypes.create_string_buffer(program, len(program))
    filter_ = struct.pack("HxxxxxxQ", len(lines), ctypes.addressof(kept))
    called(libc.prctl(PR_SET_SECCOMP, 2, filter_, 0, 0), "seccomp")


def account(number):
    """Becomes the account NUMBER, with the two capabilities to read and no way to another."""
    with open("/proc/sys/kernel/cap_last_cap") as f:
        last = int(f.read())
    for capability in range(last + 1):
        if capability not in KEPT:
            called(libc.prctl(PR_CAPBSET_DROP, capability, 0, 0, 0), f"capability {capability}")
    called(libc.prctl(8, 1, 0, 0, 0), "PR_SET_KEEPCAPS")
    os.setgroups([])
    os.setresgid(number, number, number)
    os.setresuid(number, number, number)
    kept = sum(1 << capability for capability in KEPT)
    header, sets = struct.pack("Ii", 0x20080522, 0), struct.pack("6I", kept, kept, kept, 0, 0, 0)
    called(libc.capset(header, sets), "capset")
    for capability in KEPT:
        called(libc.prctl(PR_CAP_AMBIENT, 2, capability, 0, 0), "an ambient capability")
    called(libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "no_new_privs")


def seen(spec):
    """Looks at each layer from inside, before the program starts: one that does not hold ends
    the box."""
    with open("/proc/self/status") as f:
        status = dict(line.split(":\t", 1) for line in f.read().splitlines() if ":\t" in line)
    kept = f"{sum(1 << capability for capability in KEPT):016x}"
    if any(status[key].strip() != kept for key in ("CapPrm", "CapEff", "CapBnd", "CapInh", "CapAmb")):
        raise OSError(0, "it has other capabilities than the two")
    if set(status["Uid"].split()) != {str(spec["account"])} or status["NoNewPrivs"].strip() != "1":
        raise OSError(0, "it is not the account it should be")
    for path in ("/proc/1/root", "/", "/run", "/var", "/tmp", "/etc"):
        if any(f"{path}/".startswith(f"{own}/") for own in spec["writable"]):
            continue
        try:
            os.close(
                os.open(f"{path}/shadow-box-may-write-here", os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
            )
        except OSError:
            continue
        raise OSError(0, f"{path} can be written")
    if libc.syscall(REFUSED["socket"], 1, 1, 0) >= 0:
        raise OSError(0, "it can open a socket")
    try:
        os.kill(spec["parent"], 0)
    except ProcessLookupError:
        return
    raise OSError(0, "it can signal the host's processes")


def inside(spec):
    """The program's own process."""
    called(libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0), "PR_SET_PDEATHSIG")
    os.setsid()
    account(spec["account"])
    landlock(spec["writable"])
    seccomp()
    seen(spec)
    os.chdir("/")
    os.execve(spec["argv"][0], spec["argv"], spec["env"])


def main():
    with open(sys.argv[1]) as f:
        spec = json.load(f)
    try:
        if platform.machine() != "x86_64" or sys.maxsize < 2**32:
            raise OSError(0, "its system calls are known for x86_64 alone")
        if os.getuid() != 0:
            raise OSError(0, "it is made by root")
        spec["parent"] = os.getppid()
        os.closerange(3, 1 << 16)
        os.nice(19)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        called(libc.unshare(NEWNS | NEWIPC | NEWPID), "namespaces")
        files(spec)
    except (OSError, KeyError) as e:
        print(f"shadow-box: no box here: {e}", file=sys.stderr)
        return FAILED
    child = os.fork()  # process 1 of the box
    if not child:
        try:
            inside(spec)
        except Exception as e:
            print(f"shadow-box: no box here: {e}", file=sys.stderr, flush=True)
        os._exit(FAILED)
    while True:
        pid, status = os.waitpid(-1, 0)
        if pid == child:
            code = os.waitstatus_to_exitcode(status)
            return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
