"""A Prometheus of the judge's own that answers range queries: what the energy ledger reads
of a day, minute by minute, for as many made-up clusters as the cases need, each under a path
of its own on one local port."""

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
        answer = _answers.get(path.strip("/").split("/")[0], {})
        asked = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        status, body = answer.get("status", 200), answer.get("body")
        rest = path.strip("/").partition("/")[2]
        if rest in answer.get("paths", {}):
            body = json.dumps(answer["paths"][rest])
        elif rest == "api/v1/query" and body is None:
            body = instant(answer, asked)
        if body is None:
            body = json.dumps(
                {
                    "status": "success",
                    "data": {"resultType": "matrix", "result": result(answer["series"], asked)},
                }
            )
        data = body.encode()
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:  # the program did not wait for it
            pass

    def log_message(self, *args):
        pass


def instant(answer, asked):
    """The vector of a query: INSTANT {expression: [(labels, value)]}; an expression whose value
    is a text is refused with it, one nobody named is told on the standard error of the judge."""
    found = answer.get("instant", {}).get(asked["query"], [])
    if isinstance(found, str):
        return json.dumps({"status": "error", "error": found})
    vector = [{"metric": labels, "value": [1798240000, str(value)]} for labels, value in found]
    return json.dumps({"status": "success", "data": {"resultType": "vector", "result": vector}})


def result(series, asked):
    """The matrix of a query: SERIES {expression: [(labels, value of a Unix time)]}, a value
    None where there is no sample."""
    first, last, step = (int(float(asked[k])) for k in ("start", "end", "step"))
    out = []
    for labels, value in series.get(asked["query"], ()):
        values = [[t, str(value(t))] for t in range(first, last + 1, step) if value(t) is not None]
        if values:
            out.append({"metric": labels, "values": values})
    return out


def url(name, **answer):
    """The address of a Prometheus called NAME that gives ANSWER: series of range queries, instant
    ones, paths {path: what it holds}, or body and status as they are."""
    global _server
    if _server is None:
        _server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        _server.daemon_threads = True
        threading.Thread(target=_server.serve_forever, daemon=True).start()
    _answers[name] = answer
    return f"http://127.0.0.1:{_server.server_address[1]}/{name}"


def at(text):
    """The Unix time of a local "2026-12-25 13:00"."""
    return int(time.mktime(time.strptime(text, "%Y-%m-%d %H:%M")))
