"""unix_http: HTTP over a unix socket, the local API of a daemon that listens on one
(dockerd's Engine API, tailscaled's LocalAPI).

    call(path, method, url, timeout, host="localhost")
                                (status, body) of the answer, OSError when there is none

PATH may be any path to the socket, a long one too: it is opened (O_PATH) and the
socket reached through the descriptor's /proc/self/fd name, so a socket in another
process's mount namespace (/proc/PID/root/...) is reached however long that path is
(a unix socket address holds 107 bytes, unix(7)).

Python 3.9 or newer, standard library only.
"""

import http.client
import os
import socket
import threading

# The largest answer taken, in bytes: the list of a daemon's every container is some MiB.
MOST = 64 << 20


class _Connection(http.client.HTTPConnection):
    def __init__(self, path, host, timeout):
        super().__init__(host, timeout=timeout)
        self._path = path

    def connect(self):
        fd = os.open(self._path, os.O_PATH | os.O_CLOEXEC)
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.settimeout(self.timeout)
                sock.connect(f"/proc/self/fd/{fd}")
            except OSError:
                sock.close()
                raise
        finally:
            os.close(fd)
        self.sock = sock


def call(path, method, url, timeout, host="localhost"):
    """(status, body) of the daemon's answer at socket PATH to METHOD URL, the request's
    Host header HOST; OSError when there is none whole within TIMEOUT seconds and MOST
    bytes. The socket may be a program's that a person runs: one that sent a byte now and
    then kept each read within its own time and the caller for as long as it liked, so the
    time is the whole call's (a socket's own timeout is each read's)."""
    conn, late = _Connection(path, host, timeout), threading.Event()
    timer = None
    try:
        conn.connect()
        sock = conn.sock  # http.client drops its own once an answer says to close
        sock.settimeout(None)  # the timer's alone, or either ends a silent call in its own words

        def end():
            late.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)  # a read that waits ends too
            except OSError:  # closed meanwhile
                pass

        timer = threading.Timer(timeout, end)
        timer.daemon = True
        timer.start()
        conn.request(method, url)
        response = conn.getresponse()
        status, body = response.status, response.read(MOST + 1)
        missing = 0 if len(body) > MOST else response.length  # a read of a size says nothing of it
        response.close()
        if missing:
            raise http.client.IncompleteRead(body, missing)
    except http.client.HTTPException as e:  # an answer that is no HTTP: as a failed read
        if not late.is_set():
            raise OSError(f"{path}: {e!r}") from e
    except OSError:
        if not late.is_set():
            raise
    finally:
        if timer:
            timer.cancel()
        conn.close()
    if late.is_set():  # an answer cut off by the end of its time may look whole
        raise TimeoutError(f"{path}: no whole answer within {timeout:g} s")
    if len(body) > MOST:
        raise OSError(f"{path}: an answer of more than {MOST >> 20} MiB")
    return status, body
