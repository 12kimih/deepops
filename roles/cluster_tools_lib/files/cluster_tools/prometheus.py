"""prometheus: the one client for Prometheus' HTTP API.

    api = Prometheus("http://metrics:9090")
    api.query('up{job="node"}')            -> the result list of an instant query
    api.query(expr, at=1795200000)         -> the same, evaluated at that Unix time
    api.get("/api/v1/targets", state="active") -> any other read, parsed
    Prometheus(url, token=...)              -> each request with that bearer token (another
                                               cluster's Prometheus behind its web gateway)

Every failure (unreachable, timeout, an answer that is not a successful JSON reply) is
an Error with one line on why; Error is a RuntimeError, so callers that already catch
RuntimeError or OSError keep working. Each call is bounded by TIMEOUT seconds. The
text format node_exporter's textfile collector reads is cluster_tools.prom. Python 3.9
or newer, standard library only.
"""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from .exits import NoAnswer
from .render import printable

TIMEOUT = 30


class Error(NoAnswer, RuntimeError):
    """Prometheus gave no usable answer; str() says why in one line."""


class Prometheus:
    def __init__(self, url, timeout=TIMEOUT, token=""):
        self.url, self.timeout = url.rstrip("/"), timeout
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def get(self, path, **params):
        """The reply to GET PATH?PARAMS: parsed JSON when it is JSON, else the text
        (/-/ready answers in plain text)."""
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        try:
            request = urllib.request.Request(self.url + path + query, headers=self.headers)  # noqa: S310
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:  # noqa: S310
                body = resp.read()
        except urllib.error.HTTPError as e:  # a refused query says why in its body
            with e:  # the error is the response: closed once read
                try:
                    why = json.loads(e.read()).get("error") or e.reason
                except (ValueError, AttributeError, OSError):
                    why = e.reason
            raise Error(f"{self.url}{path}: HTTP {e.code}: {why}") from None
        except (OSError, http.client.HTTPException) as e:  # an answer cut short too
            raise Error(f"{self.url}: {getattr(e, 'reason', None) or e or type(e).__name__}") from None
        if not body.strip().startswith(b"{"):
            return body.decode(errors="replace")
        try:
            return json.loads(body)
        except ValueError as e:
            raise Error(f"{self.url}{path}: unreadable JSON: {e}") from None

    def query(self, expr, at=None):
        """The result list of the instant query EXPR, now or AT (Unix time), every label
        made safe to print (render.printable): a label is what a host or a person named (a
        process's name, a folder), shown in terminals and messages."""
        params = {"query": expr} if at is None else {"query": expr, "time": at}
        reply = self.get("/api/v1/query", **params)
        if not isinstance(reply, dict) or reply.get("status") != "success":
            why = reply.get("error") if isinstance(reply, dict) else reply[:200]
            raise Error(f"Prometheus query failed: {expr}: {why}")
        return printable(reply["data"]["result"])
