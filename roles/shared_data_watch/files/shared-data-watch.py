#!/usr/bin/python3 -I
"""shared-data-watch: when each entry of the shared data was last opened on this host.
Installed by deepops (roles/shared_data_watch).

    shared-data-watch CONFIG.json          (root, a service on every host that mounts it)
    shared-data-watch CONFIG.json check    the configuration alone, read and refused

An entry is <root>/<kind>/<name>. A read an NFS client serves from its cache never
reaches the server's access time (nfs(5)), so every host that mounts the data watches the
opens its own processes make, and the cleanup takes the newest over all hosts
(cluster_tools.shared_data).

fanotify, reporting by file handle (fanotify_init(2): FAN_REPORT_DFID_NAME, FAN_REPORT_FID):
an inode mark on every directory of the data, with FAN_EVENT_ON_CHILD, reports each open
of a file in it as its directory's handle and the file's name. No file is opened to say
so (no NFS request of its own), and a mark is on the inode, so an open through any mount
of it (a container's bind mount) is reported too. NFS gives no filesystem ID, which a
filesystem or mount mark reporting handles needs; an inode mark takes it (Linux 6.8).
Marks are not recursive and a directory made on another host makes no event here, so the
tree is read again every rescan_seconds and new directories are marked.

What the watch cannot vouch for counts as opened now, so nothing is ever judged unused
early: every entry at a start after a stop it did not record, after a stop in this same
boot, or while a person's process already runs (they could have opened anything meanwhile);
every entry when the event queue overflowed; an entry with a directory it could not mark,
at every rescan. The state survives restarts in STATE; the textfile says it to Prometheus:

  shared_data_watch_last_open_timestamp_seconds{entry="kind/name"}
  shared_data_watch_last_success_timestamp_seconds      each save
  shared_data_watch_marks                            directories marked
  shared_data_watch_unmarked_info{entry}             1 for each entry with a directory unmarked
  shared_data_watch_overflows_total                  queue overflows since the start

Python 3.9 or newer, standard library only: no cluster_tools import, so a release of that
package never restarts it (a restart counts every entry as opened).
"""

import ctypes
import json
import os
import select
import signal
import struct
import sys
import time

FAN_CLOEXEC = 0x1
FAN_NONBLOCK = 0x2
FAN_UNLIMITED_MARKS = 0x20
FAN_REPORT_FID = 0x200
FAN_REPORT_DIR_FID = 0x400
FAN_REPORT_NAME = 0x800
FAN_MARK_ADD = 0x1
FAN_OPEN = 0x20
FAN_OPEN_EXEC = 0x1000
FAN_Q_OVERFLOW = 0x4000
FAN_EVENT_ON_CHILD = 0x08000000
INIT_FLAGS = (
    FAN_CLOEXEC | FAN_NONBLOCK | FAN_UNLIMITED_MARKS | FAN_REPORT_FID | FAN_REPORT_DIR_FID | FAN_REPORT_NAME
)
MARK_MASK = FAN_OPEN | FAN_OPEN_EXEC | FAN_EVENT_ON_CHILD
INFO_DFID_NAME = 2
AT_FDCWD = -100
AT_HANDLE_FID = 0x200  # the handle fanotify reports (name_to_handle_at(2))
META = struct.Struct("=IBBHQii")  # event_len, vers, reserved, metadata_len, mask, fd, pid
INFO = struct.Struct("=BBH")  # info_type, pad, len
HANDLE = struct.Struct("=Ii")  # handle_bytes, handle_type
FSID_BYTES = 8
METADATA_VERSION = 3
READ_BYTES = 1 << 20
BOOT_ID = "/proc/sys/kernel/random/boot_id"
KEYS = {"root", "kinds", "state", "textfile", "rescan_seconds", "save_seconds", "person_uids", "service_uids"}


class ConfigError(Exception):
    pass


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    missing, extra = KEYS - set(cfg), set(cfg) - KEYS
    if missing or extra:
        raise ConfigError(f"{path}: missing {sorted(missing)}, unknown {sorted(extra)}")
    if not os.path.isabs(cfg["root"]) or not cfg["kinds"] or any("/" in k for k in cfg["kinds"]):
        raise ConfigError(f"{path}: root an absolute path, kinds plain names")
    for key in ("rescan_seconds", "save_seconds"):
        if not isinstance(cfg[key], int) or cfg[key] < 1:
            raise ConfigError(f"{path}: {key} a positive number of seconds")
    ranges = cfg["person_uids"]
    if not all(len(r) == 2 and all(isinstance(u, int) for u in r) and r[0] <= r[1] for r in ranges):
        raise ConfigError(f"{path}: person_uids a list of [first, last] numbers")
    if not all(isinstance(u, int) for u in cfg["service_uids"]):
        raise ConfigError(f"{path}: service_uids numbers")
    return cfg


class FileHandle(ctypes.Structure):
    _fields_ = [
        ("handle_bytes", ctypes.c_uint),
        ("handle_type", ctypes.c_int),
        ("f_handle", ctypes.c_ubyte * 128),
    ]


class Kernel:
    """The system calls, one place: the tests give a fake."""

    def __init__(self):
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.fanotify_mark.argtypes = [
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint64,
            ctypes.c_int,
            ctypes.c_char_p,
        ]
        self.fd = None

    def _error(self, what):
        err = ctypes.get_errno()
        return OSError(err, f"{what}: {os.strerror(err)}")

    def init(self):
        fd = self.libc.fanotify_init(INIT_FLAGS, os.O_RDONLY | os.O_CLOEXEC)
        if fd < 0:
            raise self._error("fanotify_init")
        self.fd = fd
        return fd

    def mark(self, path):
        if self.libc.fanotify_mark(self.fd, FAN_MARK_ADD, MARK_MASK, AT_FDCWD, os.fsencode(path)) != 0:
            raise self._error(f"fanotify_mark {path}")

    def handle(self, path):
        h, mount_id = FileHandle(), ctypes.c_int()
        h.handle_bytes = len(h.f_handle)
        if self.libc.name_to_handle_at(
            AT_FDCWD, os.fsencode(path), ctypes.byref(h), ctypes.byref(mount_id), AT_HANDLE_FID
        ):
            raise self._error(f"name_to_handle_at {path}")
        return (h.handle_type, bytes(h.f_handle[: h.handle_bytes]))

    def read(self):
        try:
            return os.read(self.fd, READ_BYTES)
        except BlockingIOError:
            return b""


def events(buf):
    """(mask, [(directory handle, name)]) of each event in BUF, as read from the group."""
    off = 0
    while off + META.size <= len(buf):
        length, version, _, meta_len, mask, fd, _ = META.unpack_from(buf, off)
        if length < META.size or off + length > len(buf) or version != METADATA_VERSION:
            raise ValueError(f"fanotify event at {off}: length {length}, version {version}")
        if fd >= 0:  # a group reporting handles gives none; closed if one ever came
            os.close(fd)
        named, i = [], off + meta_len
        while i + INFO.size <= off + length:
            kind, _, info_len = INFO.unpack_from(buf, i)
            if info_len < INFO.size:
                raise ValueError(f"fanotify info record at {i}: length {info_len}")
            if kind == INFO_DFID_NAME:
                start = i + INFO.size + FSID_BYTES
                size, htype = HANDLE.unpack_from(buf, start)
                start += HANDLE.size
                name = buf[start + size : i + info_len].split(b"\0", 1)[0]
                named.append(((htype, bytes(buf[start : start + size])), os.fsdecode(name)))
            i += info_len
        yield mask, named
        off += length


def person_running(uids, service_uids, proc="/proc"):
    """Whether a person's process runs: its owner in UIDS ranges, no service account."""
    services = set(service_uids)
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        try:
            uid = os.stat(os.path.join(proc, pid)).st_uid
        except OSError:
            continue
        if uid not in services and any(first <= uid <= last for first, last in uids):
            return True
    return False


def boot_id(path=BOOT_ID):
    with open(path, encoding="ascii") as f:
        return f.read().strip()


class Watch:
    def __init__(self, cfg, kernel, now=time.time, boot=boot_id, persons=None):
        self.cfg, self.kernel, self.now = cfg, kernel, now
        self.boot = boot()
        self.persons = persons or (lambda: person_running(cfg["person_uids"], cfg["service_uids"]))
        self.dirs = {}  # directory handle -> (kind, entry name or None for the kind's own)
        self.marked = set()
        self.last = {}
        self.unmarked = set()
        self.overflows = 0

    def entries(self):
        out = set()
        for kind in self.cfg["kinds"]:
            try:
                names = os.listdir(os.path.join(self.cfg["root"], kind))
            except FileNotFoundError:
                continue
            out.update(f"{kind}/{n}" for n in names)
        return out

    def _mark(self, path, owner):
        handle = self.kernel.handle(path)
        if handle not in self.marked:
            self.kernel.mark(path)
            self.marked.add(handle)
        self.dirs[handle] = owner

    def scan(self):
        """Mark every directory of the data not marked yet, and map each to its entry.
        An entry with a directory that could not be marked or read is opened now."""
        unmarked, root = set(), self.cfg["root"]
        self.dirs = {}
        for kind in self.cfg["kinds"]:
            top = os.path.join(root, kind)
            try:
                self._mark(top, (kind, None))
            except FileNotFoundError:
                continue
            except OSError:
                unmarked.update(e for e in self.entries() if e.startswith(kind + "/"))
                continue
            for name in os.listdir(top):
                entry, path = f"{kind}/{name}", os.path.join(top, name)
                try:
                    if not os.path.isdir(path) or os.path.islink(path):
                        continue
                    stack = [path]
                    while stack:
                        here = stack.pop()
                        self._mark(here, (kind, name))
                        with os.scandir(here) as it:
                            for e in it:
                                if e.is_dir(
                                    follow_symlinks=False
                                ):  # the type readdir gives: no request per name
                                    stack.append(e.path)
                except OSError:
                    unmarked.add(entry)
        self.marked &= set(self.dirs)  # a directory gone takes its mark with it
        self.unmarked = unmarked
        self.opened(unmarked)
        present = self.entries()
        self.last = {e: t for e, t in self.last.items() if e in present}

    def opened(self, entries, when=None):
        when = int(self.now() if when is None else when)
        for e in entries:
            if self.last.get(e, 0) < when:
                self.last[e] = when

    def take(self, buf):
        """Record the opens BUF reports."""
        for mask, named in events(buf):
            if mask & FAN_Q_OVERFLOW:
                self.overflows += 1
                self.opened(self.entries())
                continue
            for handle, name in named:
                owner = self.dirs.get(handle)
                if owner is None:
                    continue
                kind, entry = owner
                if entry is None:
                    entry = name
                self.opened([f"{kind}/{entry}"])

    def start(self, state):
        """Begin from the saved STATE (None: none). True when it vouches for the time it
        was stopped: stopped cleanly in an earlier boot and no person's process runs yet."""
        state = state or {}
        self.last = {k: int(v) for k, v in (state.get("last") or {}).items()}
        certain = (
            bool(state.get("stopped"))
            and state.get("boot_id") not in (None, self.boot)
            and not self.persons()
        )
        self.scan()
        if not certain:
            self.opened(self.entries())
        return certain

    def state(self, stopped=None):
        return {"boot_id": self.boot, "stopped": stopped, "last": dict(sorted(self.last.items()))}

    def metrics(self):
        def esc(s):
            return s.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')

        lines = [
            "# HELP shared_data_watch_last_open_timestamp_seconds When a process on this host last opened a file of the entry.",
            "# TYPE shared_data_watch_last_open_timestamp_seconds gauge",
        ]
        lines += [
            f'shared_data_watch_last_open_timestamp_seconds{{entry="{esc(e)}"}} {t}'
            for e, t in sorted(self.last.items())
        ]
        lines.append("# TYPE shared_data_watch_unmarked_info gauge")
        lines += [f'shared_data_watch_unmarked_info{{entry="{esc(e)}"}} 1' for e in sorted(self.unmarked)]
        for name, kind, value in (
            ("shared_data_watch_last_success_timestamp_seconds", "gauge", int(self.now())),
            ("shared_data_watch_marks", "gauge", len(self.marked)),
            ("shared_data_watch_overflows_total", "counter", self.overflows),
        ):
            lines += [f"# TYPE {name} {kind}", f"{name} {value}"]
        return "\n".join(lines) + "\n"


def write(path, text, sync=False):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        if sync:
            f.flush()
            os.fsync(f.fileno())
    os.replace(tmp, path)


def read_state(path):
    """The saved state, or None: none yet, or a damaged one, set aside. One that cannot be read
    ends the program, which systemd starts again: saved over, each entry's last open was gone."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as e:
        aside = f"{path}.bad.{int(time.time())}"
        os.replace(path, aside)
        print(
            f"{path}: not JSON ({e}); set aside as {aside}, every entry counts as opened now", file=sys.stderr
        )
        return None


def save(cfg, watch, stopped=None):
    write(cfg["state"], json.dumps(watch.state(stopped)) + "\n", sync=True)
    write(cfg["textfile"], watch.metrics())


def run(cfg):
    kernel = Kernel()
    kernel.init()
    watch = Watch(cfg, kernel)
    certain = watch.start(read_state(cfg["state"]))
    save(cfg, watch)
    print(f"watching {len(watch.marked)} directories of {cfg['root']}"
          f"{'' if certain else '; every entry counts as opened now'}", flush=True)  # fmt: skip
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    # A handler that returns leaves poll waiting on (PEP 475): the signal's byte here ends it.
    woken, wake = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.set_wakeup_fd(wake)
    poller = select.poll()
    poller.register(kernel.fd, select.POLLIN)
    poller.register(woken, select.POLLIN)
    next_save = time.monotonic() + cfg["save_seconds"]
    next_scan = time.monotonic() + cfg["rescan_seconds"]
    while not stop:
        wait = max(0.0, min(next_save, next_scan) - time.monotonic())
        if poller.poll(wait * 1000):
            while buf := kernel.read():
                watch.take(buf)
        if time.monotonic() >= next_scan:
            watch.scan()
            next_scan = time.monotonic() + cfg["rescan_seconds"]
        if time.monotonic() >= next_save:
            save(cfg, watch)
            next_save = time.monotonic() + cfg["save_seconds"]
    while buf := kernel.read():
        watch.take(buf)
    save(cfg, watch, stopped=int(time.time()))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (1, 2) or argv[1:] not in ([], ["check"]):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[0])
    except (OSError, ValueError, ConfigError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0 if argv[1:] == ["check"] else run(cfg)


if __name__ == "__main__":
    sys.exit(main())
