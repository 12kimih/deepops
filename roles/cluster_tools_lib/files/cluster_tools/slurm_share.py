"""slurm_share: the Slurm reads everyone on a host would make alike, made once for all
of them, so people watching `sq` together cost slurmctld what one does.

    slurm-share --max-age SECONDS [--idle SECONDS]     started by its socket (systemd)

cluster_tools.slurm.load sends the reads that are the same whoever asks (slurm.SHARED)
to the unix socket slurm.SHARE_SOCKET when the host has it. Each is answered from the
last read of its kind while that read is under --max-age seconds old, else Slurm is
read again: one read of a kind at a time, however many ask. A failed read is answered
as failed for as long, so a slurmctld in trouble is not asked again by every watcher.
It runs as an account systemd makes for it alone (DynamicUser), so no person writes
what the others read, and leaves after --idle seconds without a request: the socket
starts it again at the next.

Where Slurm shows each person their own (PrivateData naming nodes, partitions or jobs,
read again every CONFIG_AGE seconds) the reads differ by who asks: it answers "private"
and each tool reads Slurm itself.

A request is a kind and a newline; the reply is "ok" and a newline and Slurm's JSON,
"private", or "error " and why.

Python 3.9 or newer, standard library only.
"""

import argparse
import os
import re
import socket
import socketserver
import sys
import threading
import time

from . import slurm
from .exits import CANNOT_RUN, OK

# The PrivateData flags that hide from a person what the shared reads hold (slurm.conf(5)).
PRIVATE_FLAGS = {"jobs", "nodes", "partitions"}
CONFIG_AGE = 300
CLIENT_SECONDS = 5
LISTEN_FD = 3  # the first socket systemd passes (sd_listen_fds(3))


def private_flags(config):
    """The PrivateData flags of CONFIG, `scontrol show config`'s text, as a set."""
    m = re.search(r"^PrivateData[ \t]*=[ \t]*(.*)$", config, re.M)
    flags = {f.strip().lower() for f in (m.group(1) if m else "").split(",")}
    return flags - {"", "none"}


class Share:
    """The last reply of each kind, read again once it is too old."""

    def __init__(self, max_age, read=slurm.run, clock=time.monotonic):
        self.max_age, self.read, self.clock = max_age, read, clock
        self.locks = {kind: threading.Lock() for kind in (*slurm.SHARED, "config")}
        self.last = {}  # kind -> (when, how long it holds, the value)

    def _fresh(self, kind, make):
        with self.locks[kind]:
            hit = self.last.get(kind)
            if hit and self.clock() - hit[0] < hit[1]:
                return hit[2]
            value, holds = make()
            self.last[kind] = (self.clock(), holds, value)
            return value

    def _config(self):
        try:
            return private_flags(self.read("scontrol", "show", "config")), CONFIG_AGE
        except slurm.Error as e:
            return f"error {e}\n".encode(), self.max_age

    def _query(self, kind):
        try:
            return b"ok\n" + self.read(*slurm.QUERIES[kind][0]).encode(), self.max_age
        except slurm.Error as e:
            return f"error {e}\n".encode(), self.max_age

    def answer(self, kind):
        """The reply to a request for KIND."""
        if kind not in slurm.SHARED:
            return f"error {kind!r} is not a shared read\n".encode()
        flags = self._fresh("config", self._config)
        if isinstance(flags, bytes):
            return flags
        if flags & PRIVATE_FLAGS:
            return b"private\n"
        return self._fresh(kind, lambda: self._query(kind))


class _Handler(socketserver.StreamRequestHandler):
    # A client has so many seconds for its whole request, and as many to take the reply
    # (socket.sendall counts them for all of it): the server waits for every request it
    # began before it leaves (serve), so one stopped client (Ctrl-Z) kept everybody of the
    # host without an answer.
    timeout = CLIENT_SECONDS

    def asked(self):
        """The request's line. Its seconds are for all of it: counted anew for each read, a
        client that sent a byte every few seconds held the server for minutes."""
        until, sent = time.monotonic() + self.timeout, b""
        while len(sent) < 64 and b"\n" not in sent:
            left = until - time.monotonic()
            if left <= 0:
                raise socket.timeout
            self.connection.settimeout(left)
            more = self.connection.recv(4096)
            if not more:
                break
            sent += more
        self.connection.settimeout(self.timeout)
        return sent.partition(b"\n")[0][:64].decode("ascii", "replace").strip()

    def handle(self):
        try:
            self.wfile.write(self.server.share.answer(self.asked()))
        except OSError:  # its time is over (TimeoutError), or it is gone
            pass


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    timed_out = False

    def handle_timeout(self):
        self.timed_out = True


def serve(sock, share, idle):
    """Answer on SOCK, already listening, until IDLE seconds pass without a request; the
    requests being answered then are finished first."""
    server = _Server(None, _Handler, bind_and_activate=False)
    server.socket.close()
    server.socket, server.share, server.timeout = sock, share, idle
    while not server.timed_out:
        server.handle_request()
    server.server_close()  # waits for the requests' threads (block_on_close)


def main(argv=None):
    p = argparse.ArgumentParser(prog="slurm-share", description=__doc__.split("\n\n")[0])
    p.add_argument("--max-age", type=float, required=True, help="seconds a read is reused")
    p.add_argument("--idle", type=float, default=60, help="seconds without a request before it leaves")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    if os.environ.get("LISTEN_FDS") != "1" or os.environ.get("LISTEN_PID") != str(os.getpid()):
        print("slurm-share: start it through its socket (systemd passes it one)", file=sys.stderr)
        return CANNOT_RUN
    serve(socket.socket(fileno=LISTEN_FD), Share(args.max_age), args.idle)
    return OK
