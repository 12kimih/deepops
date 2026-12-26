"""A Prometheus of the judge's own: canned answers to instant queries, for as many made-up
clusters as the cases need, each under a path of its own on one local port."""

import http.server
import json
import threading
import time
import urllib.parse

_answers = {}
_server = None


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path, _, query = self.path.partition("?")
        name = path.strip("/").split("/")[0]
        answer = _answers.get(name, {})
        asked, at = (urllib.parse.parse_qs(query).get(name, [""])[0] for name in ("query", "time"))
        time.sleep(answer.get("delay", 0))
        status, body = answer.get("status", 200), answer.get("body")
        if body is None:
            result = answer["series"].get((asked, at), answer["series"].get(asked, []))
            body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": result}})
        data = body.encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data) + answer.get("short", 0)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:  # the program did not wait for it
            pass

    def log_message(self, *args):
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # All the cases ask at once: a connection past the queue is tried again a second or more
    # later, and a program with a short time gives up.
    request_queue_size = 1024


def url(name, **answer):
    """The address of a Prometheus called NAME that gives ANSWER: series ({query: result list},
    of a query as of a time alone {(query, time): result list}), or body and status as they are; delay seconds first; short bytes fewer than it says."""
    global _server
    if _server is None:
        _server = _Server(("127.0.0.1", 0), _Handler)
        threading.Thread(target=_server.serve_forever, daemon=True).start()
    _answers[name] = answer
    return f"http://127.0.0.1:{_server.server_address[1]}/{name}"


def sample(value, **labels):
    """One sample of an instant query's result."""
    return {"metric": labels, "value": [1795200000, value]}
