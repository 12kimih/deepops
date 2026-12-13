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
    """(status, body) of the daemon's answer at socket PATH to METHOD URL, within TIMEOUT
    seconds, the request's Host header HOST; OSError when there is none."""
    conn = _Connection(path, host, timeout)
    try:
        conn.request(method, url)
        response = conn.getresponse()
        return response.status, response.read()
    except http.client.HTTPException as e:  # an answer that is no HTTP: as a failed read
        raise OSError(f"{path}: {e!r}") from e
    finally:
        conn.close()
