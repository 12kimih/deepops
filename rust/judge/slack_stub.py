"""A Slack and an Alertmanager of the judge's own, for the programs that talk to either.

    world = World(messages=[message("hi")], faults=[Fault("chat.update", 1, status=500)])
    Case(..., server=world, env=world.env)

A program asks https://slack.com/api/ and nothing else, so its address stays as it is: the
world listens at a port of loopback as its HTTPS proxy ($https_proxy), and answers for
slack.com itself with a certificate made at the start, which $SSL_CERT_FILE has the program
trust. Whatever else it asks for by proxy is refused, so nothing it does leaves the host. The
same port speaks plain HTTP as an Alertmanager (world.url), and so does slack.com below any
path with /api/v2/, for one behind HTTPS (SECURE, with ca() to trust).

A world is begun afresh for each run and holds what Slack holds: channels, their messages with
metadata, replies, edits and pins, each stored as Slack stores it (tests/lib/fake_slack.py), and
it refuses what Slack refuses. FAULTS say which call goes wrong and how. asked() is every request
since: when it came, its address, what signs it and its body as sent, but for the mark of a post,
which is random (slack.SENT_KEY): each is written as the number it came at, so that a mark sent
twice still shows.
"""

import atexit
import copy
import dataclasses
import fcntl
import itertools
import json
import os
import re
import resource
import socket
import ssl
import subprocess
import tempfile
import threading
import urllib.parse
from pathlib import Path

from fake_slack import TOMBSTONE, stored, stored_attachments

HERE = Path(__file__).resolve().parent
NOW = 1798240000
ABOVE = 1024  # select()'s FD_SETSIZE
BOT, APP, USER = "B1", "A1", "UBOT"
MARK = re.compile(rb"(?<=sent%22%3A\+%22)[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}(?=%22)")
SECURE = "https://slack.com/alertmanager"
REASONS = {200: "OK", 302: "Found", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           429: "Too Many Requests", 500: "Internal Server Error", 502: "Bad Gateway",
           503: "Service Unavailable"}  # fmt: skip
_made = {}


@dataclasses.dataclass
class Fault:
    """What goes wrong with call AT (from 1; 0: every one) of METHOD (a Web API method, or an
    Alertmanager's path after /api/). ERROR: Slack refuses with it. STATUS, HEADERS and BODY: that answer.
    HOW "cut": the answer ends before its length; "gone": the connection closes with none;
    "reset": it is reset; "silent": no answer comes. DONE: the call took effect all the same."""

    method: str
    at: int = 1
    error: str = ""
    status: int = 200
    headers: dict = dataclasses.field(default_factory=dict)
    body: object = None
    how: str = ""
    done: bool = False


class Refused(Exception):
    pass


def tls(kind="signed"):
    """(the context of slack.com and localhost, the file of the CA that signed for them), made
    once: "signed", or "old", whose time is over. A certificate that is its own issuer is no
    case: OpenSSL takes one the host trusts, rustls does not (rust/PORTING.md, Known differences)."""
    if not _made:
        holder = tempfile.TemporaryDirectory(prefix="judge-tls-")
        atexit.register(holder.cleanup)
        _made["holder"], top = holder, Path(holder.name)
        subprocess.run(
            ["cc", "-shared", "-fPIC", "-o", "clock.so", str(HERE / "clock.c"), "-ldl"], cwd=top, check=True
        )
        key = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
        (top / "names").write_text(
            "subjectAltName=DNS:slack.com,DNS:localhost\nbasicConstraints=critical,CA:FALSE\n"
        )

        # Each is made some days before the time the programs see, whatever today is.
        def openssl(*command, ago):
            env = {**os.environ, "LD_PRELOAD": str(top / "clock.so"), "JUDGE_NOW": str(NOW - ago * 86400)}
            subprocess.run(["openssl", *command], cwd=top, env=env, check=True, capture_output=True)

        openssl("req", "-x509", *key, "-keyout", "ca.key", "-out", "ca.pem", "-days", "9999", "-subj", "/CN=judge",
                "-addext", "keyUsage=critical,keyCertSign", ago=90)  # fmt: skip
        for name, days, ago in (("signed", "9999", 1), ("old", "30", 60)):
            openssl(
                "req",
                "-new",
                *key,
                "-keyout",
                f"{name}.key",
                "-out",
                "asked.csr",
                "-subj",
                "/CN=slack.com",
                ago=ago,
            )
            openssl("x509", "-req", "-in", "asked.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-set_serial", "2",
                    "-days", days, "-extfile", "names", "-out", f"{name}.pem", ago=ago)  # fmt: skip
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(top / f"{name}.pem", top / f"{name}.key")
            _made[name] = context, str(top / "ca.pem")
    return _made[kind]


def listening():
    """A socket that listens at a port of loopback, its number above those select() takes: there
    is one for each of hundreds of cases, and the judge waits for its programs with select()."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < ABOVE * 4:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(ABOVE * 4, hard), hard))
    with socket.create_server(("127.0.0.1", 0)) as own:
        return socket.socket(fileno=fcntl.fcntl(own.fileno(), fcntl.F_DUPFD_CLOEXEC, ABOVE))


def settled(port):
    """Waits until the server at PORT is done with whoever came before: it takes one connection
    at a time, in order, and a program may be gone before the server has read its last words."""
    with socket.create_connection(("127.0.0.1", port), timeout=60) as last:
        last.shutdown(socket.SHUT_WR)
        while last.recv(65536):
            pass


def ca():
    """The file of the CA that signs for slack.com."""
    return tls()[1]


def message(
    text="", ago=600, channel="CADMIN", bot=BOT, metadata=None, thread=None, blocks=(), attachments=(), **more
):
    """A message Slack holds since AGO seconds before the run; one with THREAD, the AGO of
    another, is its reply."""
    ts = f"{NOW - ago}.000100"
    return {"type": "message", "ts": ts, "channel": channel, "text": text, "blocks": stored(list(blocks), ts),
            "bot_id": bot, "thread_ts": f"{NOW - thread}.000100" if thread is not None else ts,
            **({"user": USER, "app_id": APP} if bot == BOT else {}), **({"metadata": metadata} if metadata else {}),
            **({"attachments": stored_attachments(list(attachments))} if attachments else {}), **more}  # fmt: skip


class World:
    """What the programs of one case talk to."""

    def __init__(self, messages=(), faults=(), channels=("admin", "status", "alerts"), users=None, page=0, pins=(),
                 scopes="chat:write,pins:write", manifests=None, managed=(), silences=(), groups=(), alerts=(),
                 auth="", silent=False, later=(), certificate="signed"):  # fmt: skip
        self.given = {"messages": list(messages), "pins": set(pins), "manifests": dict(manifests or {}),
                      "managed": set(managed), "silences": list(silences)}  # fmt: skip
        self.faults, self.channels, self.users, self.page = list(faults), channels, users or {}, page
        self.scopes, self.groups, self.alerts, self.auth = scopes, groups, alerts, auth
        self.later = later  # [(seconds from the start, a message's ts, what is new of it then)]
        self.silent = silent  # nothing at all may be asked, whoever asks
        self.listener = listening()
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.tls, trusted = tls(certificate)
        self.env = {"https_proxy": self.url, "SSL_CERT_FILE": trusted}
        self.serving, self.runs = False, itertools.count(1)

    def begin(self, directory):
        self.clock = directory / "now"
        self.__dict__.update(copy.deepcopy(self.given))
        self.log, self.counts, self.marks, self.n = [], {}, {}, 0
        if not self.serving:
            self.serving = True
            threading.Thread(target=self.serve, daemon=True).start()

    def asked(self):
        settled(self.listener.getsockname()[1])
        if self.silent and self.log:
            # Equal to no other run, so that two programs which both ask still differ.
            return [f"run {next(self.runs)}: a request left where none may".encode(), *self.log]
        return list(self.log)

    # --- The wire ---

    def serve(self):
        while True:
            connection, _ = self.listener.accept()
            try:
                connection.settimeout(60)
                self.answer(connection)
            except (OSError, ValueError):  # the program went away
                pass
            finally:
                connection.close()

    def answer(self, connection):
        method, target, headers, body = self.request(connection)
        host = self.url
        if method == "CONNECT":
            if target != "slack.com:443":
                self.log.append(f"CONNECT {target}: refused".encode())
                connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            connection = self.tls.wrap_socket(connection, server_side=True)
            method, target, headers, body = self.request(connection)
            host = "https://slack.com"
        try:
            self.reply(connection, host, method, target, headers, body)
        finally:
            connection.close()

    @staticmethod
    def request(connection):
        data = b""
        while b"\r\n\r\n" not in data:
            more = connection.recv(65536)
            if not more:
                raise ValueError("no request")
            data += more
        head, body = data.split(b"\r\n\r\n", 1)
        first, *lines = head.decode("latin-1").split("\r\n")
        headers = {k.lower(): v.strip() for k, v in (line.split(":", 1) for line in lines)}
        while len(body) < int(headers.get("content-length", 0)):
            more = connection.recv(65536)
            if not more:
                raise ValueError("half a request")
            body += more
        return *first.split(" ")[:2], headers, body

    def now(self):
        try:
            return int(self.clock.read_text())
        except (OSError, ValueError):
            return NOW

    def reply(self, connection, host, method, target, headers, body):
        shown = MARK.sub(
            lambda m: b"(mark %d)" % self.marks.setdefault(m.group(0), len(self.marks) + 1), body
        )
        signed = [f"{k}: {headers[k]}" for k in ("authorization", "content-type") if k in headers]
        said = [f"{method} {host}{target} at {self.now() - NOW}", *signed, ""]
        self.log.append("\n".join(said).encode() + shown)
        slack = "/api/v2/" not in target
        name = target.split("?")[0].rsplit("/api/", 1)[-1]
        self.counts[name] = nth = self.counts.get(name, 0) + 1
        fault = next((f for f in self.faults if f.method == name and f.at in (0, nth)), None)
        status, extra, answer = 200, {}, None
        if fault is None or fault.done:
            status, extra, answer = (
                self.slack(name, body) if slack else self.alertmanager(method, target, headers, body)
            )
        if fault is not None and not (fault.done and not fault.how and fault.status == 200):
            status, extra, answer = fault.status, fault.headers, fault.body
            if fault.error:
                answer = {"ok": False, "error": fault.error}
            if fault.how == "silent":
                connection.settimeout(None)
                connection.recv(1)
                return
            if fault.how == "reset":
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
                return
            if fault.how == "gone":
                return
        data = answer if isinstance(answer, bytes) else b"" if answer is None else json.dumps(answer).encode()
        length = len(data) + (50 if fault is not None and fault.how == "cut" else 0)
        lines = [f"HTTP/1.1 {status} {REASONS[status]}", f"Content-Length: {length}", "Connection: close",
                 *(f"{k}: {v}" for k, v in extra.items())]  # fmt: skip
        connection.sendall("\r\n".join([*lines, "", ""]).encode() + data)

    # --- Slack ---

    def slack(self, method, body):
        for seconds, ts, new in self.later:
            for m in self.messages:
                if m["ts"] == ts and self.now() >= NOW + seconds:
                    m.update(copy.deepcopy(new))
        p = dict(urllib.parse.parse_qsl(body.decode(), keep_blank_values=True, strict_parsing=bool(body)))
        extra = {} if self.scopes is None else {"x-oauth-scopes": self.scopes}
        try:
            return 200, extra, {"ok": True, **self.done(method, p)}
        except Refused as e:
            return 200, extra, {"ok": False, "error": str(e)}

    def cid(self, channel):
        if not channel.startswith("#"):
            return channel
        if channel[1:] not in self.channels:
            raise Refused("channel_not_found")
        return "C" + channel[1:].upper()

    def at(self, channel, ts):
        found = next((m for m in self.messages if m["ts"] == ts and m["channel"] == channel), None)
        if found is None:
            raise Refused("message_not_found")
        return found

    def paged(self, key, items, p):
        size = min(self.page or 200, int(p.get("limit", 100)))
        start = int(p.get("cursor", 0))
        more = str(start + size) if start + size < len(items) else ""
        return {key: items[start : start + size], "response_metadata": {"next_cursor": more}}

    def shown(self, m, p):
        found = {k: v for k, v in m.items() if k != "metadata" or p.get("include_all_metadata") == "true"}
        count = sum(1 for r in self.messages if r["thread_ts"] == m["ts"] and r["ts"] != m["ts"])
        return {**found, **({"reply_count": count} if count else {}),
                **({"pinned_to": [m["channel"]]} if m["ts"] in self.pins else {})}  # fmt: skip

    def done(self, method, p):
        own = {"chat.delete": "cant_delete_message", "chat.update": "cant_update_message"}
        if method == "auth.test":
            return {"user_id": USER, "bot_id": BOT}
        if method == "bots.info":
            return {"bot": {"id": BOT, "app_id": APP}}
        if method == "users.lookupByEmail":
            if p["email"] not in self.users:
                raise Refused("users_not_found")
            return {"user": {"id": self.users[p["email"]]}}
        if method == "conversations.open":
            return {"channel": {"id": "D" + p["users"]}}
        if method == "conversations.list":
            return self.paged("channels", [{"id": "C" + c.upper(), "name": c} for c in self.channels], p)
        if method == "conversations.history":
            return self.paged("messages", self.history(p), p)
        if method == "conversations.replies":
            thread = [m for m in self.messages if m["channel"] == p["channel"] and m["thread_ts"] == p["ts"]]
            if not thread:
                raise Refused("thread_not_found")
            if thread[0]["ts"] != p["ts"]:
                thread = [{**TOMBSTONE, "ts": p["ts"], "thread_ts": p["ts"]}, *thread]
            if "latest" in p:
                thread = thread[:1] + [m for m in thread[1:] if float(m["ts"]) <= float(p["latest"])][-1:]
            return self.paged(
                "messages", [self.shown(m, p) for m in thread], {**p, "limit": 200} if "latest" in p else p
            )
        if method == "chat.getPermalink":
            self.at(p["channel"], p["message_ts"])
            return {
                "permalink": f"https://x.slack.example/archives/{p['channel']}/p{p['message_ts'].replace('.', '')}"
            }
        if method == "chat.postMessage":
            return self.post(p)
        if method in own:
            m = self.at(p["channel"], p["ts"])
            if m.get("bot_id") != BOT:
                raise Refused(own[method])
            if method == "chat.delete":
                self.messages.remove(m)
                return {"ts": p["ts"]}
            self.n += 1
            m.update(
                self.content(p),
                text=p.get("text", ""),
                edited={"user": USER, "ts": f"{self.now()}.{self.n:06d}"},
            )
            return {"ts": p["ts"], "channel": p["channel"]}
        if method in ("pins.add", "pins.remove"):
            self.at(p["channel"], p["timestamp"])
            if (p["timestamp"] in self.pins) == (method == "pins.add"):
                raise Refused("already_pinned" if method == "pins.add" else "no_pin")
            self.pins ^= {p["timestamp"]}
            return {}
        if method.startswith("apps."):
            return self.app(method, p)
        raise Refused("unknown_method")

    def history(self, p):
        """The channel's messages, newest first, a deleted one whose replies stand among them."""
        here = [m for m in self.messages if m["channel"] == p["channel"]]
        if p["channel"] not in {"C" + c.upper() for c in self.channels}:
            raise Refused("channel_not_found")
        stand = {m["ts"] for m in here}
        gone = sorted({m["thread_ts"] for m in here} - stand)
        # A reply also sent to the channel stands there too, in its thread all the same.
        found = [m for m in here if m["thread_ts"] == m["ts"] or m.get("subtype") == "thread_broadcast"]
        found += [{**TOMBSTONE, "ts": ts, "thread_ts": ts, "channel": p["channel"]} for ts in gone]
        since, until = float(p.get("oldest", 0)), float(p.get("latest", "inf"))
        found = [m for m in found if since <= float(m["ts"]) <= until]
        return [self.shown(m, p) for m in sorted(found, key=lambda m: -float(m["ts"]))]

    def content(self, p):
        blocks = json.loads(p.get("blocks", "[]"))
        if len(blocks) > 50:
            raise Refused("msg_blocks_too_long")
        if len(p.get("text", "")) > 40000:
            raise Refused("msg_too_long")
        ids = [b["block_id"] for b in blocks if "block_id" in b]
        if len(ids) != len(set(ids)):
            raise Refused("invalid_blocks")
        found = {"blocks": stored(blocks, self.n)} if "blocks" in p else {}
        if "attachments" in p:
            found["attachments"] = stored_attachments(json.loads(p["attachments"]))
        if "metadata" in p:
            found["metadata"] = json.loads(p["metadata"])
        return found

    def post(self, p):
        channel = self.cid(p["channel"])
        if not p.get("text") and not p.get("blocks"):
            raise Refused("no_text")
        content = self.content(p)
        self.n += 1
        ts = f"{self.now()}.{self.n:06d}"
        self.messages.append({"type": "message", "ts": ts, "channel": channel, "text": p.get("text", ""), "bot_id": BOT,
                              "app_id": APP, "user": USER, "thread_ts": p.get("thread_ts", ts), **content})  # fmt: skip
        return {"channel": channel, "ts": ts}

    def app(self, method, p):
        app = p["app_id"]
        if app not in self.manifests:
            raise Refused("invalid_app_id")
        if method == "apps.connectManager":
            self.managed.add(app)
            return {}
        if app not in self.managed:
            raise Refused("app_not_owned_by_manager_app")
        if method == "apps.manifest.update":
            self.manifests[app] = json.loads(p["manifest"])
            return {"app_id": app, "permissions_updated": True}
        return {"manifest": self.manifests[app]}

    # --- Alertmanager ---

    def alertmanager(self, method, target, headers, body):
        if self.auth and headers.get("authorization") != self.auth:
            return 401, {}, b"Unauthorized\n"
        path = target.split("?")[0].replace("/alertmanager", "", 1)
        if (method, path) == ("GET", "/api/v2/silences"):
            return 200, {}, self.silences
        if (method, path) == ("POST", "/api/v2/silences"):
            self.n += 1
            self.silences.append({**json.loads(body), "id": f"id{self.n}", "status": {"state": "active"}})
            return 200, {}, {"silenceID": f"id{self.n}"}
        if method == "DELETE" and path.startswith("/api/v2/silence/"):
            for s in self.silences:
                if s["id"] == path.rsplit("/", 1)[1]:
                    s["status"] = {"state": "expired"}
                    return 200, {}, None
            return 404, {}, b"silence not found"
        if (method, path) == ("GET", "/api/v2/alerts/groups"):
            return 200, {}, self.groups
        if (method, path) == ("GET", "/api/v2/alerts"):
            return 200, {}, self.alerts
        return 404, {}, b""
