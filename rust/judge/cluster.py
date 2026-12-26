"""One host with everything the reports talk to: a Slack (slack_stub.World), a Prometheus of canned
answers at the same port, and a Slurm whose jobs change (fakes/cluster).

    here = Cluster(series={query or (query, time): [sample]}, messages=[...], faults=[...])
    Case(..., server=here, env=here.env, fakes="cluster")

What Prometheus was asked is told with the rest, in an order of its own: a query that both
programs get wrong alike, each to be told nothing, would agree otherwise. So is what the
program's state held at each message it sent: a run killed there leaves that to the next."""

import json
import urllib.parse
from pathlib import Path

from judge import NOW
from slack_stub import REASONS, World


class Cluster(World):
    def __init__(self, series=None, sites=None, broken=None, **kw):
        """SITES: {name: series} of further Prometheuses, each below its name. BROKEN: {name:
        (status, body)} of one that answers so; the cluster's own is "" in both. A query of SERIES
        may be answered so too."""
        super().__init__(**kw)
        self.series, self.broken = {"": series or {}, **(sites or {})}, broken or {}
        self.env["JUDGE_NOW"] = "{dir}/now"

    def begin(self, directory):
        super().begin(directory)
        self.queries, self.state = [], Path(directory, "state")

    def prometheus(self, name=""):
        return f"{self.url}/prometheus{'/' + name if name else ''}"

    def reply(self, connection, host, method, target, headers, body):
        path, _, query = target.partition("?")
        if path.endswith("/chat.postMessage"):
            for kept in sorted(self.state.glob("*.json")):
                self.queries.append(f"{kept.name} at a message: {kept.read_text()}".encode())
        if not path.startswith("/prometheus"):
            return super().reply(connection, host, method, target, headers, body)
        name = path.removeprefix("/prometheus").split("/api/")[0].strip("/")
        asked = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        at = float(asked["time"]) if "time" in asked else None
        signed = headers.get("authorization", "")
        self.queries.append(f"{name} {asked.get('query')} at {at and at - NOW} {signed}".encode())
        status, text = self.broken.get(name, (200, None))
        held = self.series.get(name, {})
        found = held.get((asked["query"], at), held.get(asked["query"], []))
        if text is None and isinstance(found, tuple):
            status, text = found
        if text is None:
            text = json.dumps({"status": "success", "data": {"resultType": "vector", "result": found}})
        data = text.encode()
        head = f"HTTP/1.1 {status} {REASONS.get(status, 'Unprocessable Content')}\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n"
        connection.sendall(head.encode() + data)

    def asked(self):
        told = super().asked()
        return [*sorted(self.queries), *told]
