"""activate.py PLAN PROGRAM ARGUMENTS...: starts a program as systemd starts a service by its
socket (sd_listen_fds(3)), and asks it what PLAN says; a Case.through.

The socket is the file `sock`, its descriptor 3 in the program. PLAN is a JSON list of clients,
each with "at" (seconds after the start; with "after", seconds after the client before it in PLAN
was done: on a busy host two that come a moment apart are taken up together), "say" (what it sends) and what else it does: "wait"
seconds before it sends, "hold" to send nothing and stay so long, "leave" to close without
reading, "deaf" to stay so many seconds without reading, "trickle" to send a byte every half
second for so long. What a client was answered is in the file answers/N, N its place in PLAN; of
one that holds, is deaf or trickles, whether the program had let go of it by then."""

import json
import os
import socket
import sys
import threading
import time

LISTEN_FD = 3


def left(number, s):
    """Writes down whether the program has let go of a client that kept it waiting."""
    s.settimeout(0.2)
    try:
        while s.recv(65536):
            pass
        found = "let go"
    except socket.timeout:
        found = "still held"
    except ConnectionError:
        found = "let go"
    with open(f"answers/{number}", "w") as f:
        f.write(found)


def ask(number, client, done):
    if client.get("after"):
        done[number - 1].wait()
    try:
        talk(number, client)
    finally:
        done[number].set()


def talk(number, client):
    time.sleep(client["at"])
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect("sock")
        time.sleep(client.get("wait", 0))
        if "hold" in client:
            time.sleep(client["hold"])
            left(number, s)
            return
        if "trickle" in client:
            until = time.monotonic() + client["trickle"]
            try:
                while time.monotonic() < until:
                    s.send(b"n")
                    time.sleep(0.5)
            except OSError:  # it was let go
                pass
            left(number, s)
            return
        s.sendall(client["say"].encode("latin-1"))
        if client.get("leave"):
            return
        if "deaf" in client:
            time.sleep(client["deaf"])
            left(number, s)
            return
        if client.get("end"):
            s.shutdown(socket.SHUT_WR)
        answer = b"".join(iter(lambda: s.recv(65536), b""))
    with open(f"answers/{number}", "wb") as f:
        f.write(answer)


def main():
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind("sock")
    listener.listen(64)
    with open(sys.argv[1]) as f:
        plan = json.load(f)
    os.mkdir("answers")
    if os.fork() == 0:
        listener.close()
        done = [threading.Event() for _ in plan]
        asking = [threading.Thread(target=ask, args=(*each, done)) for each in enumerate(plan)]
        for thread in asking:
            thread.start()
        for thread in asking:
            thread.join()
        os._exit(0)
    if listener.fileno() != LISTEN_FD:
        os.dup2(listener.fileno(), LISTEN_FD)
    os.set_inheritable(LISTEN_FD, True)
    env = {**os.environ, "LISTEN_FDS": "1", "LISTEN_PID": str(os.getpid())}
    os.execvpe(sys.argv[2], sys.argv[2:], env)


if __name__ == "__main__":
    main()
