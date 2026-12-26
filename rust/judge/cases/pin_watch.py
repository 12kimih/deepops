"""pin_watch: declarations of every kind, and a server that publishes, moves and fails."""

import atexit
import hashlib
import http.server
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from devices import BROKEN
from judge import NOW, Case

SCRIPT = b"#!/bin/sh\necho rules\n"
LARGE = bytes(range(256)) * 20000
_holder = tempfile.TemporaryDirectory(prefix="judge-pins-")
atexit.register(_holder.cleanup)
TOP = Path(_holder.name)


class Published(http.server.BaseHTTPRequestHandler):
    """What the server publishes, by its path."""

    protocol_version = "HTTP/1.1"

    def do_GET(self):
        name = self.path.partition("?")[0].strip("/")
        status, body = {
            "script": (200, SCRIPT),
            "large": (200, LARGE),
            "empty": (200, b""),
            "gone": (404, b"no such page"),
            "broken": (500, b""),
            "forbidden": (403, b"x" * 99),
        }.get(name, (200, SCRIPT))
        if name == "slow":
            time.sleep(1)
        if name == "agent":
            body = self.headers.get("User-Agent", "").encode()
        self.send_response(status) if name != "moved" else self.send_response(302)
        if name == "moved":
            self.send_header("Location", "/script")
            body = b""
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def served():
    """The address of a server, and the file of the certificate that signed its own."""
    issuer, own = TOP / "issuer.pem", TOP / "own.pem"
    make = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650"]
    # An issuer and what it signed: rustls takes no certificate for both, as OpenSSL does.
    for name, more in (
        ("issuer", ["-subj", "/CN=judge"]),
        ("own", ["-subj", "/CN=localhost", "-CA", str(issuer), "-CAkey", str(TOP / "issuer.key"), "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-addext", "basicConstraints=critical,CA:FALSE"]),
    ):  # fmt: skip
        files = ["-keyout", str(TOP / f"{name}.key"), "-out", str(TOP / f"{name}.pem")]
        subprocess.run([*make, *files, *more], check=True, capture_output=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Published)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(own, TOP / "own.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"https://localhost:{server.server_address[1]}", issuer


def cases():
    if not shutil.which("openssl"):
        raise RuntimeError("the cases of pin_watch need openssl for a server's certificate")
    base, issuer = served()
    out = []

    def sha(data):
        return hashlib.sha256(data).hexdigest()

    def add(name, declared=None, files=None, args=("declared", "pins.prom"), env=None, **kw):
        given = {
            f"declared/{n}.json": v if isinstance(v, (str, bytes)) else json.dumps(v)
            for n, v in (declared or {}).items()
        }
        # The certificate was made just now, which is later than the judge's clock says.
        env = {
            "SSL_CERT_FILE": "{dir}/issuer.pem",
            "https_proxy": None,
            "JUDGE_NOW": str(NOW + 10 * 86400),
            **(env or {}),
        }
        out.append(
            Case(
                name, "pin_watch", args, env, {"issuer.pem": issuer, **given, **(files or {})}, fakes="", **kw
            )
        )

    good = {"url": f"{base}/script", "sha256": sha(SCRIPT)}
    for args in (
        (),
        ("declared",),
        ("declared", "pins.prom", "kept/pins.prom"),
        ("declared", "pins.prom", "a", "b"),
        ("-h",),
        ("none", "pins.prom"),
        ("declared/", "a/b/pins.prom"),
    ):
        add(f"arguments {args}", {"rules": good, "bad": {}}, args=args)
    add("current", {"rules": good})
    add("moved past the pin", {"rules": {**good, "sha256": sha(b"older")}})
    for name in (
        "large",
        "empty",
        "gone",
        "broken",
        "forbidden",
        "moved",
        "slow",
        "script?x=1&y=%20",
        "agent",
    ):
        body = {"large": LARGE, "empty": b"", "agent": b"deepops-pin-watch"}.get(name, SCRIPT)
        add(f"published: {name}", {"rules": {"url": f"{base}/{name}", "sha256": sha(body)}})
    add(
        "several, in order",
        {
            "b": good,
            "a": {"url": f"{base}/gone", "sha256": sha(b"")},
            "c_2": {"url": f"{base}/large", "sha256": sha(SCRIPT)},
            "_d": good,
        },
    )
    add(
        "two that do not answer and two that are wrong",
        {
            "b": {**good, "url": f"{base}/gone"},
            "a": {**good, "url": f"{base}/broken"},
            "z": {},
            "c": {**good, "sha256": "x"},
        },
    )
    add("nobody there", {"rules": {**good, "url": "https://127.0.0.1:9/x"}, "other": good})
    add("no such host", {"rules": {**good, "url": "https://no-such-host.invalid/x"}})
    words = (
        (
            r"(https://localhost:\d+/script: )[^\n]*",
            r"\1(why the certificate is refused)",
            "OpenSSL's words and rustls' (PORTING.md, Known differences)",
        ),
    )
    add("a certificate nobody trusts", {"rules": good}, env={"SSL_CERT_FILE": "/dev/null"}, masks=words)
    add(
        "a certificate that has run out",
        {"rules": good},
        env={"JUDGE_NOW": str(NOW + 20 * 365 * 86400)},
        masks=words,
    )
    odd = ("http://x/", "", "ftp://x", "HTTPS://x/", "https:/x", None, 3, ["https://x"])
    add("addresses refused", {f"u{n}": {**good, "url": url} for n, url in enumerate(odd)})
    hashes = (
        "",
        "x",
        sha(SCRIPT).upper(),
        sha(SCRIPT)[:-1],
        sha(SCRIPT) + "0",
        None,
        5,
        sha(SCRIPT) + " ",
        "٣" * 64,
        sha(SCRIPT) + "\n",
        sha(SCRIPT) + "\n\n",
    )
    add("digests refused", {f"h{n}": {**good, "sha256": text} for n, text in enumerate(hashes)})
    add(
        "names",
        {
            n: good
            for n in ("ok", "_x", "a1_b", "1a", "Web", "a-b", "가", "a b", "a.b", "", "a\n", "it's", 'q"')
        },
    )
    add("broken declarations", {f"b{n}": text for n, text in enumerate(BROKEN.values())})
    add(
        "declarations of other kinds",
        {
            f"k{n}": v
            for n, v in enumerate(
                (
                    {},
                    "3",
                    "true",
                    '"x"',
                    "1.5",
                    "null",
                    "[]",
                    {"url": good["url"]},
                    {"sha256": good["sha256"]},
                )
            )
        },
    )
    add(
        "a declaration that is a directory",
        {"ok": good},
        {"declared/dir.json/x": "", "declared/other.txt": "{"},
    )
    add("a directory of declarations that is none", files={"declared": "x"}, uncaught="pin-watch")
    add("no declaration", files={"declared/x.txt": ""})
    for args in (("declared", "/proc/pins.prom"), ("declared", "pins.prom", "/proc/kept.prom")):
        add(f"an unwritable textfile {args}", {"ok": good}, args=args, uncaught="pin-watch")
    return out


BREAKS = [
    ('pin_watch', 'SHA256.fullmatch(sha)', 'SHA256.match(sha)'),
    ('pin_watch', 'NAME.fullmatch(path.stem)', 'NAME.match(path.stem)'),
    ("pin_watch", "SHORT = 12", "SHORT = 13"),
    ("pin_watch", 'not url.startswith("https://")', 'not url.startswith("http")'),
    ("pin_watch", "int(published == entry[\"sha256\"])", "int(published != entry[\"sha256\"])"),
    ("pin_watch", 'headers={"User-Agent": "deepops-pin-watch"}', "headers={}"),
    ("pin_watch", 'f"HTTP {e.code} {e.reason}"', 'f"HTTP {e.code}"'),
    ("pin_watch", 'values[key("pinned_download_readable", name=name)] = 0\n            continue', "continue"),
    ("pin_watch", "return 1 if problems else 0", "return 1 if problems or unread else 0"),
    ("pin_watch", "for line in problems + unread:", "for line in unread + problems:"),
    ("pin_watch", 'r"[0-9a-f]{64}"', 'r"[0-9a-fA-F]{64}"'),
    ("pin_watch", 'r"[a-z_][a-z0-9_]*"', 'r"[a-z_][a-z0-9_-]*"'),
    ("pin_watch", "for name, entry in sorted(declared.items()):", "for name, entry in sorted(declared.items(), reverse=True):"),
]  # fmt: skip
