"""A stand-in for VictoriaLogs, as far as roles/log_search's feed and its check speak to it:
the Elasticsearch bulk API and one LogsQL query, each with the password. It holds a line to
what the real one does: every field a string, _stream naming the line's own fields.

    fake_victorialogs.py PORT PASSWORD     (in a molecule scenario, as a program)
    with Server(password) as logs: logs.url, logs.lines, logs.refused     (in a test)

Python 3.9 or newer, standard library only."""

import base64
import json
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BULK = "/insert/elasticsearch/_bulk"


def checked(line):
    """The document LINE, or ValueError as VictoriaLogs refuses it."""
    doc = json.loads(line.decode(errors="replace"))  # it takes bytes that are no UTF-8
    stream = dict(re.findall(r'(\w+)="([^"]*)"', doc["_stream"]))
    if not stream or any(doc.get(name) != value for name, value in stream.items()):
        raise ValueError(f"_stream does not name the line's fields: {line!r}")
    if not all(isinstance(value, str) for value in doc.values()):
        raise ValueError(f"a field is no string: {line!r}")
    return doc


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, status, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_one(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        want = "Basic " + base64.b64encode(f"deepops:{self.server.password}".encode()).decode()
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            return self.answer(200, b"OK")
        if self.headers.get("Authorization") != want:
            self.server.refused += 1
            return self.answer(401, b"\n")  # as the real one: rsyslog takes no body for a success
        if path == BULK:
            try:
                # A command and a document in turn; rsyslog puts an empty line between two pairs.
                docs = [checked(line) for line in [line for line in body.splitlines() if line][1::2]]
            except (ValueError, KeyError) as e:
                self.server.refused += 1
                return self.answer(400, str(e).encode())
            self.server.lines += docs
            return self.answer(
                200, {"took": 1, "errors": False, "items": [{"create": {"status": 201}} for _ in docs]}
            )
        if path == "/select/logsql/query":
            phrase = re.search(r'"(.+?)"', urllib.parse.parse_qs(body.decode())["query"][0]).group(1)
            found = [doc for doc in self.server.lines if phrase in doc["_msg"]]
            return self.answer(200, "".join(json.dumps(doc) + "\n" for doc in found).encode())
        if path.rstrip("/") == "/insert/elasticsearch":
            return self.answer(200, {"version": {"number": "8.9.0"}})
        return self.answer(400, b"unsupported path")

    do_GET = do_POST = handle_one


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, password, port=0):
        self.password, self.lines, self.refused = password, [], 0
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()


if __name__ == "__main__":
    Server(sys.argv[2], int(sys.argv[1])).serve_forever()
