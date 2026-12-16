"""One side of test_fair_share.py: serve, or download/upload HOST FLOWS SECONDS NAME, then
print the mode, NAME and the Mbit/s moved."""

import socket
import sys
import time
import threading

mode, host, flows, secs = sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
if mode == "serve":
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", 5000))
    s.listen(64)

    def h(c):
        k = c.recv(1)
        b = b"x" * 65536
        try:
            while True:
                if k == b"d":
                    c.sendall(b)
                elif not c.recv(65536):
                    break
        except OSError:
            pass

    while True:
        threading.Thread(target=h, args=(s.accept()[0],), daemon=True).start()
n = [0] * flows
end = time.time() + secs


def g(i, k):
    c = socket.create_connection((host, 5000))
    c.sendall(k)
    c.settimeout(2)
    b = b"x" * 65536
    while time.time() < end:
        try:
            n[i] += len(c.recv(65536)) if k == b"d" else c.send(b)
        except OSError:
            pass


t = [threading.Thread(target=g, args=(i, mode[0].encode())) for i in range(flows)]
[x.start() for x in t]
[x.join() for x in t]
print(mode, sys.argv[5], sum(n) * 8 / secs / 1e6, flush=True)
