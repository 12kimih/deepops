"""cluster-shared-data: what the bot asks of it, the downloads from a web of the case's own over
HTTPS, the adoption of what a person has, the checks and the metrics."""

import atexit
import hashlib
import io
import json
import struct
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

import world
from judge import NOW, Case

PASSWD = """root:x:0:0:root:/root:/bin/bash
shared:x:900:901::/:/usr/sbin/nologin
alice:x:1001:2001::/home/alice:/bin/bash
bob:x:1002:2002::/home/bob:/bin/bash
"""
LEDGER = "/var/lib/shared-data/ledger.json"
CONFIG = {
    "root": "/shared", "kinds": ["datasets", "models"], "writer": "shared", "budget": 10 << 20, "warn_fraction": 0.9, "ledger": LEDGER, "hosts": [],
    "command": "/usr/local/sbin/cluster-shared-data", "config": "/etc/c.json", "project": "shared-data", "usage_metrics": True, "textfile": "/run/prom/shared-data.prom", "textfile_kept": "/var/lib/shared-data/kept.prom",
}  # fmt: skip
FAR = 4100000000  # later than any time a file of the run has
HOSTS = """127.0.0.1 localhost
93.184.215.14 data.example cdn.data.example data.example.evil.example evildata.example
93.184.215.15 other.example
10.1.2.3 intra.example
93.184.215.14 dual.example
::1 dual.example
2606:4700::1111 six.example
100.64.0.1 cgn.example
192.0.0.9 pcp.example
224.0.0.1 multicast.example
"""
MIB = 1 << 20
# What two libraries word otherwise (rust/PORTING.md, Known differences).
WORDS = {
    "another name's certificate": (
        (
            r"(?<=<urlopen error )(\[SSL: CERTIFICATE_VERIFY_FAILED\]|invalid peer certificate)[^\n]*?>(?=\\*\"|\n|$)",
            "TLS>",
            "two libraries' words",
        ),
    ),
    "no HTTP": (
        (r"hello(\r\n|\\+r\\+n)|<urlopen error protocol: [^>]*>", "no HTTP", "two libraries' words"),
    ),
}


def place(path, kind="dir", uid=900, gid=901, **more):
    return [path, kind, {"uid": uid, "gid": gid, **more}]


BASE = [
    place("/shared", uid=0, gid=0),
    place("/shared/datasets"),
    place("/shared/models"),
    place("/var/lib/shared-data"),
]


def entry(name, kind="datasets", **more):
    return {
        f"{kind}/{name}": {
            "kind": kind,
            "name": name,
            "requester": "alice",
            "asked": NOW - 1000,
            "state": "done",
            **more,
        }
    }


def ledger(*entries, **more):
    whole = {k: v for e in entries for k, v in e.items()}
    return place(LEDGER, "file", text=json.dumps({**whole, **more}, indent=1))


def measured(at=NOW - 60, **kinds):
    return place(
        LEDGER + ".measured",
        "file",
        text=json.dumps({"at": at, "kinds": kinds or {"datasets": 1000, "models": 0}}),
    )


def fetching(name, **more):
    return entry(
        name,
        **{"state": "fetching", "url": "https://data.example/x", "sha256": "-", "max_bytes": 1000, **more},
    )


class Web:
    """An authority of the run's own and a server's certificate by it, made once."""

    def __init__(self):
        holder = tempfile.TemporaryDirectory(prefix="judge-web-")
        atexit.register(holder.cleanup)
        top = Path(holder.name)

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=top, check=True, capture_output=True)

        curve = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
        names = ",".join(
            f"DNS:{n}" for n in ("data.example", "cdn.data.example", "six.example", "other.example")
        )
        (top / "leaf").write_text(
            f"subjectAltName={names}\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n"
        )
        openssl(
            "req",
            "-x509",
            *curve,
            "-keyout",
            "ca.key",
            "-out",
            "ca.pem",
            "-days",
            "3000",
            "-subj",
            "/CN=judge",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
        )
        openssl("req", *curve, "-keyout", "key.pem", "-out", "leaf.csr", "-subj", "/CN=data.example")
        openssl(
            "x509",
            "-req",
            "-in",
            "leaf.csr",
            "-CA",
            "ca.pem",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-out",
            "cert.pem",
            "-days",
            "3000",
            "-extfile",
            "leaf",
        )
        self.files = {name: (top / name).read_text() for name in ("ca.pem", "cert.pem", "key.pem")}
        self.now = int(time.time()) + 3600  # within the certificates' time


BODY = "the content\n" * 100
SUM = hashlib.sha256(BODY.encode()).hexdigest()
STATE = """case "$*" in *gone*) echo inactive;; *failed*) echo failed;; *silent*) exit 1;; *odd*) echo reloading;; *) echo active;; esac"""
PROGRAMS = {"systemd-run": "", "systemctl": STATE}


# {name: (the request, the tree, what of the config is otherwise, spec beside it)}
SERVED = {
    "nothing asked": (None, [], {}, {}), "an empty request": ("", [], {}, {}), "another operation": ("touch datasets x", [], {}, {}), "too many words": ("list now", [], {}, {}), "too few": ("fetch datasets x", [], {}, {}),
    "a quote left open": ("remove datasets 'x", [], {}, {}),
    "list, nothing there": ("list", [], {}, {}),
    "list": ("list", [ledger(entry("a", ended=FAR + 5, bytes=10, uses=[1], url="https://x/한글"), entry("b", "models", ended=5), entry("c", ended=5), entry("w", state="failed", error="x")), measured(),
                      place("/shared/models/b/f", "file", atime=FAR, mtime=5), place("/shared/datasets/c", "file", atime=5, mtime=FAR + 1), place("/shared/datasets/a/d/f", "file")], {}, {}),
    "list, nothing measured": ("list", [ledger(entry("a", ended=FAR)), place("/shared/datasets/a/f", "file", text="x" * 9000), place("/shared/datasets/other", "file"), place("/shared/models/l", "link", to="/etc")], {}, {}),
    "list, what came since": ("list", [ledger(entry("a", ended=FAR, bytes=7), entry("b", ended=NOW - 9000, bytes=100), entry("c", "models", ended=FAR, bytes=5), entry("d", "gone-kind", state="failed", ended=FAR, bytes=9)), measured(), place("/shared/datasets/b/f", "file", atime=FAR)], {}, {}),
    "list, a figure that is broken": ("list", [ledger(), place(LEDGER + ".measured", "file", text="{")], {}, {}),
    "list, of a kind that is gone": ("list", [ledger(entry("d", "gone-kind", ended=FAR))], {}, {}),
    "list, off": ("list", [ledger(entry("a", ended=FAR))], {"cleanup": "off"}, {}), "list, on report": ("list", [ledger(entry("a", ended=FAR))], {"cleanup": "report"}, {}),
    "list, not writable": ("list", [["/var/lib/shared-data/ledger.json.used", "dir", {}]], {}, {}),
    "list, downloads lost": ("list", [ledger(fetching("gone-1"), fetching("running"), fetching("failed-1"), fetching("silent"), fetching("odd"), fetching("gone-new", asked=NOW - 5), fetching("gone-2")), measured(),
                                      place("/shared/datasets/.gone-1.partial/d/f", "file"), place("/shared/datasets/.running.partial/f", "file"), place("/shared/datasets/.gone-2.partial", "link", to="/etc")], {}, {}),
    "fetch": (f"fetch datasets imagenet https://data.example/set.tar {'a' * 64} 1000 alice", [measured()], {}, {}),
    "fetch, without a checksum, in a slice": ("fetch models m.1_x-y https://data.example:8443/a?b=c - 5000 a.b", [measured()], {"slice": "system-deepops.slice"}, {}),
    "fetch, a port that is none": ("fetch datasets x https://data.example:x/ - 1 alice", [measured()], {}, {}), "fetch, a port past the last": ("fetch datasets x https://data.example:65536/ - 1 alice", [measured()], {}, {}),
    "fetch, first of all": ("fetch datasets x https://data.example/ - 1 alice", [], {}, {}),
    "fetch, there already": ("fetch datasets x https://data.example/ - 1 alice", [ledger(entry("x")), measured()], {}, {}),
    "fetch, a directory there": ("fetch datasets x https://data.example/ - 1 alice", [place("/shared/datasets/x"), measured()], {}, {}), "fetch, a broken link there": ("fetch datasets x https://data.example/ - 1 alice", [place("/shared/datasets/x", "link", to="nowhere"), measured()], {}, {}),
    "fetch, one that failed": ("fetch datasets x https://data.example/ - 1 bob", [ledger(entry("x", state="failed", error="e", ended=5)), measured()], {}, {}),
    "fetch, one being adopted": ("fetch datasets x https://data.example/ - 1 bob", [place("/shared/datasets/.x.adopting/f", "file"), measured()], {}, {}), "fetch, a link in that name": ("fetch datasets x https://data.example/ - 1 bob", [place("/shared/datasets/.x.adopting", "link", to="nowhere"), measured()], {}, {}),
    "fetch, one whose unit is gone": ("fetch datasets gone-x https://data.example/ - 1 bob", [ledger(fetching("gone-x")), measured()], {}, {}),
    "fetch, past the budget": (f"fetch datasets x https://data.example/ - {10 << 20} alice", [ledger(fetching("running", max_bytes=77)), measured()], {}, {}),
    "fetch, past the budget by a byte": (f"fetch datasets x https://data.example/ - {(10 << 20) - 1000 - 77 + 1} alice", [ledger(fetching("running", max_bytes=77)), measured()], {}, {}),
    "fetch, up to the budget": (f"fetch datasets x https://data.example/ - {(10 << 20) - 1000 - 77} alice", [ledger(fetching("running", max_bytes=77)), measured()], {}, {}),
    "fetch, measured too long ago": ("fetch datasets x https://data.example/ - 1 alice", [measured(at=NOW - 86401)], {}, {}), "fetch, measured a day ago": ("fetch datasets x https://data.example/ - 1 alice", [measured(at=NOW - 86400)], {}, {}),
    "fetch, systemd fails": ("fetch datasets x https://data.example/ - 1 alice", [measured()], {}, {"programs": {"systemctl": STATE, "systemd-run": "echo no >&2; exit 4"}}),
    "fetch, systemd killed": ("fetch datasets x https://data.example/ - 1 alice", [measured()], {}, {"programs": {"systemctl": STATE, "systemd-run": "kill -9 $$"}}), "fetch, no systemd": ("fetch datasets x https://data.example/ - 1 alice", [measured()], {}, {"programs": {}}),
    "remove": ("remove datasets x", [ledger(entry("x"), entry("y")), place("/shared/datasets/x/d/f", "file"), place("/shared/datasets/x/l", "link", to="/etc"), place("/shared/datasets/x/p", "fifo"), place("/var/lib/shared-data/datasets-x.manifest.json", "file"),
                                     place("/var/lib/shared-data/datasets-x.manifest.json.found", "file"), place("/shared/datasets/xy", "file")], {}, {}),
    "remove, a link": ("remove datasets x", [ledger(entry("x")), place("/shared/datasets/x", "link", to="/etc")], {}, {}), "remove, a file": ("remove datasets x", [ledger(entry("x")), place("/shared/datasets/x", "file")], {}, {}),
    "remove, nothing there": ("remove datasets x", [ledger(entry("y"))], {}, {}), "remove, on report": ("remove datasets x", [ledger(entry("x")), place("/shared/datasets/x", "file")], {"cleanup": "report"}, {}), "remove, off": ("remove datasets x", [place("/shared/datasets/x", "file")], {"cleanup": "off"}, {}),
    "remove, a path": ("remove datasets ../../etc", [], {}, {}), "remove, a kind that is none": ("remove etc x", [], {}, {}), "remove, a mount in it": ("remove datasets x", [ledger(entry("x")), place("/shared/datasets/x/m", "mount"), place("/shared/datasets/x/m/f", "file")], {}, {}),
}  # fmt: skip
for number, words in enumerate((
    "datasets ../etc https://data.example/ - 1 alice", "datasets .hidden https://data.example/ - 1 alice", "secrets x https://data.example/ - 1 alice", "datasets '' https://data.example/ - 1 alice", "datasets X https://data.example/ - 1 alice", f"datasets {'x' * 65} https://data.example/ - 1 alice", f"datasets {'x' * 64} https://data.example/ - 1 alice",
    "datasets x http://data.example/ - 1 alice", "datasets x HTTPS://DATA.example/ - 1 alice", "datasets x file:///etc/shadow - 1 alice", "datasets x https://u:p@data.example/ - 1 alice", "datasets x https://u@data.example/ - 1 alice", "datasets x https://@data.example/ - 1 alice", "datasets x https:/data.example - 1 alice",
    "datasets x https://intra.example/ - 1 alice", "datasets x https://dual.example/ - 1 alice", "datasets x https://cgn.example/ - 1 alice", "datasets x https://pcp.example/ - 1 alice", "datasets x https://multicast.example/ - 1 alice", "datasets x https://six.example/ - 1 alice", "datasets x https://nowhere.example/ - 1 alice",
    "datasets x https://127.0.0.1/ - 1 alice", "datasets x https://8.8.8.8/ - 1 alice", "datasets x https://[::1]/ - 1 alice", "datasets x 'https://[2606:4700::1111]/' - 1 alice", "datasets x 'https://[::ffff:10.0.0.1]/' - 1 alice", "datasets x 'https://[::1/' - 1 alice", "datasets x https://169.254.169.254/latest - 1 alice", "datasets x https://0x7f.1/ - 1 alice", "datasets x https://2130706433/ - 1 alice",
    "datasets x '' - 1 alice", "datasets x https:// - 1 alice", "datasets x data.example - 1 alice", "datasets x 'https://data.example\t/a' - 1 alice", "datasets x ' https://data.example/' - 1 alice", "datasets x https://data.example:0/ - 1 alice", "datasets x https://data.example:/ - 1 alice",
    "datasets x https://data.example/ abc 1 alice", f"datasets x https://data.example/ {'A' * 64} 1 alice", "datasets x https://data.example/ - 0 alice", "datasets x https://data.example/ - -5 alice", "datasets x https://data.example/ - 1.5 alice", "datasets x https://data.example/ - 1_000 alice", "datasets x https://data.example/ - '' alice",
    "datasets x https://data.example/ - 1 1234", "datasets x https://data.example/ - 1 .ab", "datasets x https://data.example/ - 1 '한글'",
)):  # fmt: skip
    SERVED[f"fetch, wording {number}"] = ("fetch " + words, [measured()], {}, {})
for number, (host, hosts) in enumerate(
    (
        ("cdn.data.example", ["data.example"]),
        ("data.example", ["data.example"]),
        ("data.example.evil.example", ["data.example"]),
        ("evildata.example", ["data.example"]),
        ("other.example", ["data.example", "x"]),
    )
):
    SERVED[f"fetch, of the sources named {number}"] = (
        f"fetch datasets x https://{host}/ - 1 alice",
        [measured()],
        {"hosts": hosts},
        {},
    )

# {name: (what of the entry is otherwise, the answers, the tree, what of the config is otherwise)}
OK = [{"asked": "GET /", "body": BODY}]
DOWNLOADED = {
    "whole": ({}, OK, [], {}), "with its checksum": ({"sha256": SUM}, OK, [], {}), "of another checksum": ({"sha256": "b" * 64}, OK, [], {}), "as large as asked": ({"max_bytes": len(BODY)}, OK, [], {}), "too large": ({"max_bytes": len(BODY) - 1}, OK, [], {}),
    "an empty file": ({}, [{"asked": "GET /", "body": ""}], [], {}), "an odd name": ({"url": "https://data.example/a/%ED%95%9C%20%2e%2F..x%ff%?q=1#f"}, OK, [], {}), "a hidden name": ({"url": "https://data.example/...x"}, OK, [], {}), "no name": ({"url": "https://data.example"}, OK, [], {}),
    "a name of dots": ({"url": "https://data.example/a/.."}, OK, [], {}), "a long name": ({"url": "https://data.example/" + "n" * 300}, OK, [], {}), "over version 6": ({"url": "https://six.example/x"}, OK, [], {}),
    "a space in the address": ({"url": "https://data.example/a b"}, OK, [], {}), "Korean in the address": ({"url": "https://data.example/한글/a"}, OK, [], {}), "one odd character": ({"url": "https://data.example/x?é"}, OK, [], {}),
    "not found": ({}, [], [], {}), "a server's fault": ({}, [{"asked": "GET /", "status": 503, "body": "x"}], [], {}), "a partial answer": ({}, [{"asked": "GET /", "status": 206, "body": "x"}], [], {}), "no content": ({}, [{"asked": "GET /", "raw": "HTTP/1.1 204 No Content\r\n\r\n"}], [], {}),
    "cut short": ({}, [{"asked": "GET /", "raw": "HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\nonly this"}], [], {}), "without its size": ({}, [{"asked": "GET /", "raw": "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nall of it"}], [], {}),
    "in chunks": ({}, [{"asked": "GET /", "raw": "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n6;x=y\r\n world\r\n0\r\n\r\n"}], [], {}),
    "led elsewhere": ({"url": "https://data.example/start"}, [{"asked": "GET /start", "status": 302, "location": "https://cdn.data.example/files/real.tar?x=1"}, {"asked": "GET /files/real.tar", "host": "cdn.data.example", "body": BODY}], [], {}),
    "led by a path": ({"url": "https://data.example/a/b/start"}, [{"asked": "GET /a/b/start", "status": 301, "location": "../c d.bin"}, {"asked": "GET /a/c%20d.bin", "body": BODY}], [], {}),
    "led by a root path": ({"url": "https://data.example/a"}, [{"asked": "GET /a", "status": 307, "location": "/z"}, {"asked": "GET /z", "body": BODY}], [], {}), "led by its host alone": ({"url": "https://data.example/a"}, [{"asked": "GET /a", "status": 303, "location": "https://other.example"}, {"asked": "GET /", "host": "other.example", "body": BODY}], [], {}),
    "led to a private host": ({}, [{"asked": "GET /", "status": 302, "location": "https://intra.example/x"}], [], {}), "led to plain http": ({}, [{"asked": "GET /", "status": 302, "location": "http://data.example/x"}], [], {}), "led to a file": ({}, [{"asked": "GET /", "status": 302, "location": "file:///etc/shadow"}], [], {}),
    "led out of the sources": ({}, [{"asked": "GET /", "status": 302, "location": "https://other.example/x"}], [], {"hosts": ["data.example"]}), "led nowhere": ({}, [{"asked": "GET /", "status": 302}], [], {}), "led with 308": ({}, [{"asked": "GET /", "status": 308, "location": "/y"}], [], {}),
    "led round": ({}, [{"asked": "GET /", "status": 302, "location": "/x"}], [], {}), "led on and on": ({"url": "https://data.example/0"}, [{"asked": f"GET /{'0' * n}", "status": 302, "location": "/" + "0" * (n - 1)} for n in range(14, 0, -1)][::1], [], {}),
    "another name's certificate": ({"url": "https://pcp.example/"}, OK, [], {}), "nobody listens": ({"url": "https://data.example:444/"}, OK, [], {}), "a private host by now": ({"url": "https://intra.example/"}, OK, [], {}), "a host that is gone": ({"url": "https://gone.example/"}, OK, [], {}),
    "it closes at once": ({}, [{"asked": "GET /", "raw": ""}], [], {}), "no HTTP": ({}, [{"asked": "GET /", "raw": "hello\r\n\r\n"}], [], {}),
    "a try left something": ({}, OK, [place("/shared/datasets/.set.partial/old/f", "file"), place("/shared/datasets/.set.partial")], {}), "a link left there": ({}, OK, [place("/shared/datasets/.set.partial", "link", to="/etc")], {}),
    "its place is taken": ({}, OK, [place("/shared/datasets/set/f", "file"), place("/shared/datasets/set")], {}), "an empty directory in its place": ({}, OK, [place("/shared/datasets/set")], {}), "not waiting": ({"state": "done"}, OK, [], {}),
}  # fmt: skip


def sha1(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def git(data):
    return {"size": len(data), "oid": sha1(data), "lfs": False}


def lfs(data):
    pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(data).hexdigest()}\nsize {len(data)}\n".encode()
    return {"size": len(data), "oid": sha1(pointer), "lfs": True}


def s3(data, part=0):
    if not part:
        return {"size": len(data), "etag": hashlib.md5(data).hexdigest()}
    parts = [hashlib.md5(data[i : i + part]).digest() for i in range(0, len(data), part)]
    return {"size": len(data), "etag": f"{hashlib.md5(b''.join(parts)).hexdigest()}-{len(parts)}"}


def manifest(files, **more):
    return place(
        "/home/admin.json",
        "file",
        uid=0,
        gid=0,
        text=json.dumps({"url": "https://hub/x", "revision": "r1", "files": files, **more}),
    )


def mine(path, data=b"", uid=1001, **more):
    return ["/home/alice/" + path, "file", {"uid": uid, "gid": 2001, "hex": data.hex(), **more}]


ONE, TWO, WEIGHTS = b"one\n", b"two two\n", b"w" * 5000
TREE = [
    mine("set/a.txt", ONE, mode=0o600),
    mine("set/d/b.txt", TWO, mode=0o777),
    mine("set/d/w.bin", WEIGHTS),
    mine("set/cache/tmp", b"x"),
    ["/home/alice/set", "dir", {"uid": 1001, "gid": 2001, "mode": 0o700}],
    ["/home/alice/set/d", "dir", {"uid": 1001, "gid": 2001, "mode": 0o755}],
]
FILES = {"a.txt": git(ONE), "d/b.txt": {}, "d/w.bin": lfs(WEIGHTS)}
ACL = (
    struct.pack("<I", 2)
    + b"".join(
        struct.pack("<HHI", *e)
        for e in (
            (1, 6, 0xFFFFFFFF),
            (2, 6, 1001),
            (4, 4, 0xFFFFFFFF),
            (16, 7, 0xFFFFFFFF),
            (32, 4, 0xFFFFFFFF),
        )
    )
).hex()
SWAP = (
    "rm /home/alice/set/a.txt; printf 'ONE\\n' > /home/alice/set/a.txt; chown 1001:2001 /home/alice/set/a.txt"
)
# {name: (tree, the manifest's entry of the tree, further words, what host.c does)}
ADOPTED = {
    "whole": (TREE, manifest(FILES), (), ()), "with an ACL and times": ([*TREE, mine("set/acl", ONE, mtime=1000, xattrs={"system.posix_acl_access": ACL})], manifest({"acl": {}}), (), ()),
    "a file missing": (TREE, manifest({**FILES, "gone": {}, "d/gone/x": {}, "a.txt/x": {}}), (), ()), "a part": (TREE, manifest({**FILES, "gone": {}, "d/gone/x": {}, "a.txt/x": {}}), ("--part",), ()), "a part of a part": (TREE, manifest(FILES, of=9), ("--part",), ()), "all of a part": (TREE, manifest(FILES, of=3), (), ()),
    "none of it": (TREE, manifest({"gone": {}}), ("--part",), ()), "another size": (TREE, manifest({**FILES, "a.txt": {"size": 5}}), (), ()), "another size, a part": (TREE, manifest({**FILES, "a.txt": {"size": 5}}), ("--part",), ()), "a size of null": (TREE, manifest({"a.txt": {"size": None}}), (), ()),
    "another's file": ([*TREE, mine("set/x", b"x", 1002)], manifest({"x": {}}), (), ()), "two names": ([*TREE, ["/home/alice/other", "hard", {"to": "/home/alice/set/a.txt"}]], manifest(FILES), (), ()), "a link": ([*TREE, ["/home/alice/set/l", "link", {"to": "a.txt", "uid": 1001}]], manifest({"l": {}}), (), ()),
    "a pipe": ([*TREE, ["/home/alice/set/p", "fifo", {"uid": 1001}]], manifest({"p": {}}), (), ()), "a directory": (TREE, manifest({"d": {}}), (), ()), "through a link inside": ([*TREE, ["/home/alice/set/e", "link", {"to": "d", "uid": 1001}]], manifest({"e/b.txt": {}}), (), ()),
    "through a link above": ([*TREE, ["/home/alice/way", "link", {"to": "set", "uid": 1001}]], manifest(FILES), ("SOURCE=/home/alice/way",), ()), "from a relative path": (TREE, manifest(FILES), ("SOURCE=home/alice/set",), ()), "from nowhere": (TREE, manifest(FILES), ("SOURCE=/home/alice/none",), ()), "from a file": (TREE, manifest(FILES), ("SOURCE=/home/alice/set/a.txt",), ()),
    "from another filesystem": ([["/home/alice", "mount", {}], *TREE], manifest(FILES), (), ()), "many wrong": (TREE, manifest({f"n{i}": {} for i in range(9)}), (), ()), "a run cut short": ([*TREE[1:], place("/shared/datasets/.set.adopting/a.txt", "file", hex=ONE.hex()), place("/shared/datasets/.set.adopting", mode=0o2755)], manifest(FILES), (), ()),
    "cut short after a rename": ([*TREE[1:], place("/shared/datasets/.set.adopting/a.txt", "file", uid=1001, gid=2001, mode=0o600, hex=ONE.hex(), xattrs={"system.posix_acl_access": ACL}), place("/shared/datasets/.set.adopting", mode=0o2755)], manifest(FILES), (), ()),
    "cut short before a link, something there since": ([mine("set/a.txt", b"a new one"), *TREE[1:], place("/shared/datasets/.set.adopting/a.txt", "file", hex=ONE.hex()), place("/shared/datasets/.set.adopting/d/b.txt", "file", hex=TWO.hex()), place("/shared/datasets/.set.adopting/d"), place("/shared/datasets/.set.adopting", mode=0o2755)], manifest(FILES), (), ()),
    "cut short, its folder gone since": ([*TREE[:1], place("/shared/datasets/.set.adopting/d/b.txt", "file", hex=TWO.hex()), place("/shared/datasets/.set.adopting/d/w.bin", "file", hex=WEIGHTS.hex())], manifest(FILES), (), ()),
    "a run cut short, another's": ([*TREE[1:], place("/shared/datasets/.set.adopting/a.txt", "file", uid=1002, hex=ONE.hex())], manifest(FILES), (), ()), "there already": ([*TREE, ledger(entry("set"))], manifest(FILES), (), ()), "after a failed download": ([*TREE, ledger(entry("set", state="failed"))], manifest(FILES), (), ()),
    "past the budget": ([*TREE, ledger(fetching("running", max_bytes=(10 << 20) - 5000))], manifest(FILES), (), ()), "a requester that is a number": (TREE, manifest(FILES), ("REQUESTER=1234",), ()), "a requester without an account": (TREE, manifest(FILES), ("REQUESTER=zed",), ()), "names nobody expects": ([mine("set/한글 x", ONE), mine("set/-rf", ONE), mine("set/a\nb", ONE)], manifest({"한글 x": {}, "-rf": {}, "a\nb": git(ONE)}), (), ()),
    "a file changes hands at its rename": (TREE, manifest(FILES), (), ("at rename a.txt 1 run " + SWAP,)), "a file goes before it is opened": (TREE, manifest(FILES), (), ("at open a.txt 1 run rm /home/alice/set/a.txt",)), "a file becomes a link before it is opened": (TREE, manifest(FILES), (), ("at open a.txt 1 run rm /home/alice/set/a.txt; ln -s /etc/passwd /home/alice/set/a.txt",)),
    "a file grows before it is opened": (TREE, manifest(FILES), (), ("at open a.txt 1 run echo more >> /home/alice/set/a.txt",)), "somebody takes its old name": (TREE, manifest(FILES), (), ("at link a.txt 1 run echo mine > /home/alice/set/a.txt",)), "the last rename fails": (TREE, manifest(FILES), (), ("at rename set 1 errno 5",)),
    "another's file comes for the link": ([*TREE, ["/home/bob.txt", "file", {"uid": 1002, "text": "bob"}]], manifest(FILES), (), ("at open a.txt 2 run mv -f /home/bob.txt /home/alice/set/a.txt",)), "another link comes for the link": ([*TREE, ["/home/bob.l", "link", {"uid": 1002, "to": "/x"}]], manifest(FILES), (), ("at open a.txt 2 run mv -f /home/bob.l /home/alice/set/a.txt",)),
    "a file of root's comes for the link": ([*TREE, ["/home/roots.txt", "file", {"uid": 0, "text": "root"}]], manifest(FILES), (), ("at open a.txt 2 run mv -f /home/roots.txt /home/alice/set/a.txt",)),
    "another's link to the same place comes for the link": ([*TREE, ["/home/bob.l", "link", {"uid": 1002, "to": "/shared/datasets/set/a.txt"}]], manifest(FILES), (), ("at open a.txt 2 run mv -f /home/bob.l /home/alice/set/a.txt",)),
    "the link goes": (TREE, manifest(FILES), (), ("at open a.txt 2 run rm /home/alice/set/a.txt",)), "a link of root's elsewhere comes for the link": ([*TREE, ["/home/roots.l", "link", {"uid": 0, "to": "/x"}]], manifest(FILES), (), ("at open a.txt 2 run mv -f /home/roots.l /home/alice/set/a.txt",)),
    "cut short, another's file comes for the link": ([*TREE[1:], place("/shared/datasets/.set.adopting/a.txt", "file", hex=ONE.hex()), place("/shared/datasets/.set.adopting", mode=0o2755), ["/home/bob.txt", "file", {"uid": 1002, "text": "bob"}]], manifest(FILES), (), ("at open a.txt 2 run mv -f /home/bob.txt /home/alice/set/a.txt",)),
    "cut short while a directory was made": ([*TREE, place("/shared/datasets/.set.adopting", uid=0, gid=0, mode=0o700)], manifest(FILES), (), ()), "locks anybody may open": ([*TREE, place("/var/lib/shared-data/ledger.json.lock", "file", uid=0, gid=0, mode=0o644, text=""), place("/var/lib/shared-data/ledger.json.list.lock", "file", uid=0, gid=0, mode=0o644, text="")], manifest(FILES), (), ()),
    "no room for the link": (TREE, manifest(FILES), (), ("at link w.bin 1 errno 28",)), "systemd fails": (TREE, manifest(FILES), ("SYSTEMD",), ()),
}  # fmt: skip
for number, text in enumerate((
    "", "[]", "{}", "null", "5", '"x"', "true", '{"files": {}}', '{"files": {"a": {}}}', '{"files": {"a": {}}, "url": "u"}', '{"files": {}, "url": "u", "revision": "r"}', '{"files": [], "url": "u", "revision": "r"}', '{"files": {"a": {}}, "url": 5}', '{"files": {"a": {}}, "url": "u", "revision": 5}', '{"files": ["a"], "url": "u", "revision": "r"}',
    *(json.dumps({"url": "u", "revision": "r", "files": {name: {}}}) for name in ("../x", "/x", "a//b", "a/", "", ".", "a/./b", "a\0b")),
    *(json.dumps({"url": "u", "revision": "r", "files": {"a.txt": want}}) for want in ([], None, {"size": -1}, {"size": True}, {"size": 1.0}, {"size": 4, "x": 1}, {"oid": "a" * 40, "lfs": False}, {"size": 4, "oid": "A" * 40, "lfs": False}, {"size": 4, "oid": "a" * 40}, {"size": 4, "oid": "a" * 40, "lfs": 1}, {"size": 4, "etag": "a" * 32 + "-0"}, {"size": 4, "etag": "a" * 32 + "-1", "oid": "a" * 40}, {"etag": "a" * 32})),
    json.dumps({"url": "u", "revision": "r", "files": {"a.txt": {}}, "of": 0}), json.dumps({"url": "u", "revision": "r", "files": {"a.txt": {}}, "of": "3"}), json.dumps({"url": "u", "revision": "r", "files": {"a.txt": {}}, "of": 1, "more": 1}),
)):  # fmt: skip
    ADOPTED[f"manifest {number}"] = (TREE, place("/home/admin.json", "file", uid=0, gid=0, text=text), (), ())


def archive(*members, comment=b"", kind=zipfile.ZIP_DEFLATED, edit=None):
    """The bytes of a zip archive, EDIT ((old, new)) replaced in it."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", kind) as z:
        for name, data in members:
            info = zipfile.ZipInfo(name, (2026, 1, 2, 3, 4, 6))
            info.compress_type, info.external_attr = kind, 0o644 << 16
            z.writestr(info, data)
        z.comment = comment
    data = out.getvalue()
    return data.replace(*edit) if edit else data


TEXT = b"".join(b"line %d\n" % i for i in range(3000))
STORED = zipfile.ZIP_STORED
CENTRAL, LOCAL = b"PK\1\2", b"PK\3\4"


def flagged(data, bit):
    """DATA with a flag bit set in every header."""
    out = bytearray(data)
    for magic, at in ((LOCAL, 6), (CENTRAL, 8)):
        start = out.find(magic)
        while start >= 0:
            out[start + at] |= bit & 0xFF
            start = out.find(magic, start + 4)
    return bytes(out)


def with_method(data, method):
    out = bytearray(data)
    out[out.find(CENTRAL) + 10] = method
    return bytes(out)


def with_field(data, at, value, form="<I"):
    """DATA with a field of its first central record another value."""
    out = bytearray(data)
    struct.pack_into(form, out, out.find(CENTRAL) + at, value)
    return bytes(out)


TWO_FILES = archive(("a.txt", TEXT), ("d/b.txt", b"b" * 100))
ZIPS = {
    "good": TWO_FILES, "stored": archive(("a", TEXT), ("empty", b""), ("d/", b""), kind=STORED), "with a comment": archive(("a", TEXT), comment=b"PK said a person"), "empty": archive(), "behind something": b"#!/bin/sh\n" * 9 + TWO_FILES,
    "a member changed": archive(("a", TEXT), ("b", b"x"), kind=STORED, edit=(b"line 7\n", b"line 8\n")), "seven of eight changed": archive(*((f"m{i}", b"same" + bytes([48 + i])) for i in range(8)), kind=STORED, edit=(b"same", b"SAME")), "cut short": TWO_FILES[:-60], "its middle cut out": TWO_FILES[:200] + TWO_FILES[400:],
    "deflate broken": TWO_FILES[:60] + b"\xff" * 40 + TWO_FILES[100:], "a member encrypted": flagged(TWO_FILES, 1), "patched data": flagged(TWO_FILES, 0x20), "strong encryption": flagged(TWO_FILES, 0x40), "a method nobody knows": with_method(TWO_FILES, 77), "a header gone": TWO_FILES.replace(LOCAL, b"PK\3\5", 1), "the directory gone": TWO_FILES.replace(CENTRAL, b"PK\1\3", 1),
    "another name in the header": TWO_FILES.replace(b"a.txt", b"c.txt", 1), "a newer version": with_field(TWO_FILES, 6, 99, "<B"), "a size too large": with_field(TWO_FILES, 24, 10**6), "a size too small": with_field(TWO_FILES, 24, 10), "packed longer than it is": with_field(TWO_FILES, 20, 10**6), "a place past the end": with_field(TWO_FILES, 42, 10**6), "wide sizes missing": with_field(TWO_FILES, 24, 0xFFFFFFFF),
    "two in one place": with_field(archive(("a", b"a"), ("b", b"b"), kind=STORED), 42, 32), "names that are no text": archive(("é.obj", b"v"), ("b", b"b"), kind=STORED).replace("é".encode(), b"\xff\xfe"), "a header's name that is no text": archive(("é.obj", b"v"), ("b", b"b"), kind=STORED).replace("é".encode(), b"\xff\xfe", 1),
    "a name cut in a character": archive(("éa", b"v"), kind=STORED).replace("éa".encode(), b"a\xc3\xc3"), "names of old": archive(("xxx", b"x")).replace(b"xxx", b"\x81\xff\x00"), "Korean names": archive(("한글.txt", b"x"), ("한글2", b"y"), kind=STORED, edit=(b"x", b"z")), "a tail alone": b"PK\5\6" + b"\0" * 18, "a tail that lies": b"x" * 30 + b"PK\5\6" + b"\0" * 8 + b"\xff\0\0\0\xff\0\0\0\0\0", "no archive": b"PK, said a person", "a tail cut": b"x" * 40 + b"PK\5\6ab",
}  # fmt: skip
MANY = bytes(range(256)) * 45000  # 11 MiB
VERIFIED = {
    "all well": ({"a.txt": (ONE, git(ONE)), "d/w": (WEIGHTS, lfs(WEIGHTS)), "s": (TWO, s3(TWO)), "n": (ONE, {"size": 4}), "e": (b"", git(b""))}, {}), "each differs": ({"a.txt": (b"ONE\n", git(ONE)), "d/w": (b"v" * 5000, lfs(WEIGHTS)), "s": (b"TWO two\n", s3(TWO)), "b\nad 한글": (b"x", git(b"y")), "f": (b"x", git(b"y")), "g": (b"x", git(b"y"))}, {}),
    "one is gone": ({"a.txt": (ONE, git(ONE)), "gone": (None, {}), "a.txt/x": (None, {}), "d": (None, {}), "d/x": (ONE, {})}, {}), "a run cut short": ({"a.txt": (b"now other", git(ONE)), "b": (TWO, git(TWO)), "c": (TWO, {})}, {"a.txt": git(ONE)["oid"], "b": "0" * 40, "c": "sha256:said"}), "a record that is none": ({"b": (TWO, git(TWO))}, "["),
    "parts of 5 MiB": ({"big": (MANY, s3(MANY, 5 * MIB))}, {}), "parts of 8 MiB": ({"big": (MANY, s3(MANY, 8 * MIB))}, {}), "parts of another size": ({"big": (MANY, {**s3(MANY, 8 * MIB), "etag": "0" * 32 + "-2"})}, {}), "parts nothing gives": ({"big": (ONE, {"size": 4, "etag": "0" * 32 + "-7"})}, {}), "one part": ({"x": (ONE, s3(ONE, 8 * MIB))}, {}),
    **{f"zip, {name}": ({"x.zip": (data, {})}, {}) for name, data in ZIPS.items()},
}  # fmt: skip


def watching(*beats, opens=(), body=None):
    """A Prometheus that knows when each host's watch last reported and what was opened."""

    def said(rows):
        return {"status": "success", "data": {"resultType": "vector", "result": rows}}

    beat = [{"metric": {"host": h}, "value": [NOW, str(at)]} for h, at in beats]
    opened = [{"metric": {"entry": e} if e else {}, "value": [NOW, str(at)]} for e, at in opens]
    return {
        "127.0.0.1:9090": {
            "answers": [
                {
                    "asked": "GET /api/v1/query?query=shared_data_watch_last_success",
                    "body": said(beat) if body is None else body,
                },
                {"asked": "GET /api/v1/query?query=max", "body": said(opened)},
            ]
        }
    }


WATCH = {"prometheus": "http://127.0.0.1:9090", "hosts": ["login1", "gpu1"]}
HELD = [
    ledger(entry("a", ended=5), entry("b", requester="bob", ended=6), entry("c", requester="carol", ended=7), entry("d", requester="", ended=8), entry("m", "models", ended=9, verified={"files": 3, "bad": ["x: y"], "unproved": 0, "at": 5}), entry("n", "models", ended=10, asked=3), entry("o", "models", state="failed")),
    *(place(f"/shared/{part}/f", "file", text="x" * size) for part, size in (("datasets/a", 9000), ("datasets/b", 40000), ("datasets/c", 50000), ("datasets/d", 1), ("models/m", 5000), ("models/n", 1), ("models/hub", 5), ("datasets/by-hand", 5), ("datasets/한글 \"x\"\\", 1))), place("/shared/datasets/\udcff", "file"),
    place("/var/lib/shared-data/models-n.manifest.json", "file"), place("/shared/datasets/a/l", "link", to="/etc"), place("/shared/datasets/b/m", "mount"), place("/shared/datasets/b/m/f", "file", text="x" * 100000),
]  # fmt: skip
USED = place(
    LEDGER + ".used",
    "file",
    text=json.dumps(
        {
            "at": 5,
            "used": {
                "datasets/a": 1795000000,
                "datasets/b": 1795000000.7,
                "datasets/c": "x",
                "models/o": 5,
                "nowhere": 5,
            },
        }
    ),
)
# {name: (tree, what of the config is otherwise, spec beside it, what host.c does)}
MEASURED = {
    "nothing there": ([], {}, {}, ()), "whose is whose": ([*HELD, USED], {"people": ["alice", "bob"], "declared": ["models/hub"], "stale_days": 180}, {}, ()), "without a roster": (HELD, {"people": [], "stale_days": 0.5}, {}, ()), "no figures of the usage": (HELD, {"usage_metrics": False, "textfile_kept": ""}, {}, ()),
    "the budget's levels": ([], {"budget": 1234567, "warn_fraction": 0.333}, {}, ()), "a root on a mount of its own": ([place("/shared", "mount"), place("/shared/datasets/a", "file")], {}, {}, ()), "a kind that is no directory": ([place("/shared/other", "file")], {"kinds": ["other", "nowhere", "datasets"]}, {}, ()),
    "last uses in a list": ([*HELD, place(LEDGER + ".used", "file", text='{"used": [1]}')], {}, {}, ()), "a last use that is none": ([*HELD, place(LEDGER + ".used", "file", text='{"at": 5}')], {}, {}, ()), "last uses cut short": ([*HELD, place(LEDGER + ".used", "file", text='{"used": {"da')], {}, {}, ()), "nowhere to write": ([["/run/prom/shared-data.prom", "dir", {}]], {}, {}, ()),
    "the watch is heard": (HELD, {"watch": WATCH}, {"web": watching(("login1", NOW - 5), ("gpu1", NOW - 600), ("gpu1", NOW - 700))}, ()), "the watch is late": (HELD, {"watch": WATCH}, {"web": watching(("login1", NOW - 5), ("gpu1", NOW - 601))}, ()),
    "noatime": ([place("/etc/mounts", "file", text="22 1 8:1 / / rw,noatime - ext4 /dev/a rw\n")], {}, {}, ("path /proc/self/mountinfo /etc/mounts",)),
}  # fmt: skip
LISTED = {
    "heard": (watching(("login1", NOW), ("gpu1", NOW), opens=[("datasets/a", FAR + 7), ("datasets/gone", 5), ("", 9), ("models/b", 7)]), {}), "late": (watching(("login1", NOW), opens=[("datasets/a", FAR + 7)]), {}), "none heard": (watching(), {}),
    "broken": (watching(body="{"), {}), "a refusal": (watching(body={"status": "error", "error": "it's down"}), {}), "nobody there": ({}, {}), "no hosts": ({}, {"watch": {"prometheus": "", "hosts": []}}),
}  # fmt: skip
WRONG = {
    "no root": {"root": None}, "root is relative": {"root": "x"}, "a kind that is a path": {"kinds": ["a/b"]}, "a kind in capitals": {"kinds": ["Data"]}, "budget of 0": {"budget": 0}, "budget in quotes": {"budget": "5"}, "budget with a fraction": {"budget": 5.5}, "warn of 0": {"warn_fraction": 0}, "warn past 1": {"warn_fraction": 1.01}, "warn is true": {"warn_fraction": True},
    "a mode nobody knows": {"cleanup": "on"}, "a mode as a flag": {"cleanup": True}, "watch without hosts": {"watch": {"prometheus": "x"}}, "watch without an address": {"watch": {"prometheus": "", "hosts": ["a"]}}, "watch of an empty host": {"watch": {"prometheus": "x", "hosts": [""]}}, "watch with more": {"watch": {"prometheus": "x", "hosts": [], "y": 1}}, "an empty watch": {"watch": {}},
    "retired keys": {"owners": ["a"], "bot_service": 5}, "an unknown key": {"zz": 1}, "stale in quotes": {"stale_days": "5"},
}  # fmt: skip
DRIVEN = {
    "public_address_each": [
        *(".".join(map(str, a)) for a in ((0, 0, 0, 0), (1, 1, 1, 1), (9, 255, 255, 255), (10, 0, 0, 0), (11, 0, 0, 0), (100, 63, 255, 255), (100, 64, 0, 0), (100, 127, 255, 255), (100, 128, 0, 0), (126, 9, 9, 9), (127, 0, 0, 1), (128, 0, 0, 1), (169, 253, 1, 1), (169, 254, 1, 1), (169, 255, 1, 1), (172, 15, 255, 255), (172, 16, 0, 0), (172, 31, 255, 255), (172, 32, 0, 0),
            (192, 0, 0, 0), (192, 0, 0, 8), (192, 0, 0, 9), (192, 0, 0, 10), (192, 0, 0, 11), (192, 0, 0, 170), (192, 0, 1, 0), (192, 0, 2, 0), (192, 0, 3, 0), (192, 167, 0, 0), (192, 168, 0, 0), (192, 169, 0, 0), (198, 17, 0, 0), (198, 18, 0, 0), (198, 19, 255, 255), (198, 20, 0, 0), (198, 51, 100, 7), (198, 51, 101, 7), (203, 0, 113, 0), (203, 0, 114, 0), (224, 0, 0, 1), (239, 1, 1, 1), (240, 0, 0, 0), (255, 255, 255, 255))),
        "::", "::1", "::2", "::ffff:8.8.8.8", "::ffff:10.0.0.1", "::ffff:100.64.0.1", "::8.8.8.8", "64:ff9b::1", "64:ff9b:1::1", "64:ff9b:2::1", "100::1", "100:0:0:1::1", "2000::1", "2001::1", "2001:1::1", "2001:1::2", "2001:1::3", "2001:2::1", "2001:3::1", "2001:4:112::1", "2001:4:113::1", "2001:20::1", "2001:2f::1", "2001:30::1", "2001:40::1", "2001:1ff::1", "2001:200::1", "2001:db8::1", "2001:db9::1",
        "2002::1", "2003::1", "2606:4700::1111", "3ffe::1", "3fff::1", "3fff:fff::1", "3fff:1000::1", "fbff::1", "fc00::1", "fdff::1", "fe00::1", "fe80::1", "febf::1", "fec0::1", "ff02::1", "ffff::1", "ff0e::1", "64:ff9b::a01:203", "64:ff9b::5db8:d70e", "64:ff9b::1:5db8:d70e", "2002:a01:203::1", "2002:5db8:d70e::9", "::ffff:224.0.0.1",
    ],
    "part_sizes_each": [[n, c] for n in (0, 1, 5 * MIB, 5 * MIB + 1, 11 * MIB, 100 * MIB - 1, 1 << 30, (1 << 30) + 7, 5 << 40) for c in (1, 2, 3, 7, 20, 100, 9873, 99999)],
    "file_name_each": ["https://h/a", "https://h/", "https://h", "", "a/b", "https://h/a%2Fb", "https://h/%", "https://h/%4", "https://h/%zz%41", "https://h/%E2%82", "https://h/%e2%82%ac", "https://h/...", "https://h/.a.b", "https://h/a?b/c#d/e", "https://h/a;b=c", "https://h/" + "é" * 150, "//h/x y", "x:y/z", "https://h/a\tb\n"],
}  # fmt: skip


LOOKED = {}  # {when a name leads elsewhere: (what it leads to in turn, the address)}


def host(lines):
    """The lines of host.c's settings, its words apart by a tab; None where nothing is made up."""
    whole = ("?chown real", *lines) if lines else ()
    return ["\t".join(line.split(" ", 5 if " run " in line else -1)) for line in whole] or None


def cases():
    web, out = Web(), []
    tools = {"PATH": "/usr/sbin:/usr/bin"}

    def add(name, args, tree, changes=None, spec=None, lines=(), env=None, files=None, masks=(), **more):
        whole = {
            "ids": "range",
            "root": True,
            "etc": {"passwd": PASSWD, "hosts": HOSTS},
            "programs": PROGRAMS,
            "tree": [*BASE, *tree],
            **(spec or {}),
        }
        config = {k: v for k, v in {**CONFIG, **(changes or {})}.items() if v is not None}
        files = world.files(whole, **{"c.json": json.dumps(config), **(files or {})})
        out.append(Case(name, "shared_data", ("{dir}/c.json", *args), files=files, fakes="", through=world.THROUGH, masks=masks, host=host(lines), env={**(tools if lines else {}), **(env or {})}, **more))  # fmt: skip

    for name, values in DRIVEN.items():
        out.append(Case(name, "shared_data", (name, json.dumps(values)), fakes="", driver="ct-storage"))
    for name, args in {"no words": (), "one word": ("c",), "an unknown operation": ("c", "x"), "adopt with too few": ("c", "adopt", "a", "b", "c", "d"), "part for a download": ("c", "download", "a", "b", "--part"), "serve with a word": ("c", "serve", "x"), "part alone": ("c", "adopt", "--part"), "no config": ("{dir}/none", "metrics")}.items():  # fmt: skip
        out.append(Case(name, "shared_data", args, fakes=""))
    for name, changes in WRONG.items():
        add(f"config: {name}", ("serve",), [], changes, env={"SSH_ORIGINAL_COMMAND": "touch"})
    for name, args in {
        "a listing": ("serve",),
        "the metrics": ("metrics",),
        "a check": ("verify", "datasets", "set"),
    }.items():
        add(f"{name}, the data's file server gone", args, [], None, {"dead": ["/shared"]}, env={**tools, "SSH_ORIGINAL_COMMAND": "list", "JUDGE_PACE": "10"})  # fmt: skip
    add("a share that is gone in the data", ("metrics",), [place("/shared/datasets/set/x", "file", text="x" * 9000)], None, {"dead": ["/shared/datasets/set/m"]}, env=tools)  # fmt: skip
    another = "22 1 259:2 / / rw - ext4 /dev/a rw\n90 22 0:51 / /shared rw - nfs4 server:/shared rw\n"
    for name, script in {"answers": "", "knows the mount no more": "exit 1"}.items():
        add(f"the data's file server {name}", ("metrics",), [["/etc/mounts", "file", {"text": another}]], None, {"programs": {**PROGRAMS, "stat": script}}, ["path /proc/self/mountinfo /etc/mounts"])  # fmt: skip
    for name, (asked, tree, changes, spec) in SERVED.items():
        add(
            name,
            ("serve",),
            tree,
            changes,
            spec,
            env={} if asked is None else {"SSH_ORIGINAL_COMMAND": asked},
        )
    for name, (servers, changes) in LISTED.items():
        tree = [ledger(entry("a", ended=FAR), entry("b", "models", ended=FAR)), measured()]
        add(
            f"list, the watch: {name}",
            ("serve",),
            tree,
            {"watch": WATCH, **changes},
            {"web": servers},
            env={"SSH_ORIGINAL_COMMAND": "list"},
        )
    secure = {"JUDGE_NOW": str(web.now), "SSL_CERT_FILE": "{dir}/ca.pem"}
    # A name that leads elsewhere later: looked up when a download is judged, and once more where
    # it is connected to; a redirect's address likewise.
    public, private = ["93.184.215.14"], ["10.1.2.3"]
    for name, answers in {"at the first look": [private, public], "at the second look": [public, private], "once it was judged": [public, public, private], "in part": [public, [*public, *private]], "at a redirect": [public, public, private, public], "where a redirect is asked": [public, public, public, private], "after all is judged": [*[public] * 4, private]}.items():  # fmt: skip
        redirect = len(answers) > 3
        LOOKED[name] = (answers, "https://data.example/start" if redirect else "https://data.example/x")
    for name, (changes, answers, tree, config) in DOWNLOADED.items():
        servers = {
            address: {"cert": "cert.pem", "key": "key.pem", "answers": answers}
            for address in (
                "93.184.215.14:443",
                "93.184.215.15:443",
                "192.0.0.9:443",
                "[2606:4700::1111]:443",
            )
        }
        spec = {
            "addresses": ["93.184.215.14/32", "93.184.215.15/32", "192.0.0.9/32", "2606:4700::1111/128"],
            "web": servers,
        }
        waiting = ledger(
            entry(
                "set",
                **{
                    "state": "fetching",
                    "url": "https://data.example/files/set.tar",
                    "sha256": "-",
                    "max_bytes": 100000,
                    **changes,
                },
            )
        )
        masks = WORDS.get(name, ())
        add(
            f"download: {name}",
            ("download", "datasets", "set"),
            [waiting, *tree],
            config,
            spec,
            env=secure,
            files=web.files,
            masks=masks,
        )
    for name, (said, url) in LOOKED.items():
        led = [
            {"asked": "GET /start", "status": 302, "location": "https://data.example/x"},
            {"asked": "GET /x", "body": BODY},
        ]
        server = {"cert": "cert.pem", "key": "key.pem", "answers": led}
        spec = {"addresses": ["93.184.215.14/32", "10.1.2.3/32"], "web": {"93.184.215.14:443": server, "10.1.2.3:443": server}, "names": {"data.example": said},
                "etc": {"passwd": PASSWD, "nsswitch.conf": "passwd: files\nhosts: dns\n", "resolv.conf": "nameserver 127.0.0.1\n"}}  # fmt: skip
        waiting = ledger(fetching("set", url=url, max_bytes=100000))
        add(
            f"download: another address {name}",
            ("download", "datasets", "set"),
            [waiting],
            None,
            spec,
            env=secure,
            files=web.files,
        )
    for name, (tree, published, words, lines) in ADOPTED.items():
        source = next((w[7:] for w in words if w.startswith("SOURCE=")), "/home/alice/set")
        requester = next((w[10:] for w in words if w.startswith("REQUESTER=")), "alice")
        spec = {"programs": {"systemctl": STATE, "systemd-run": "exit 1"}} if "SYSTEMD" in words else {}
        add(
            f"adopt: {name}",
            (
                "adopt",
                "datasets",
                "set",
                source,
                "/home/admin.json",
                requester,
                *(w for w in words if w == "--part"),
            ),
            [published, *tree, *([] if any(e[0] == LEDGER + ".measured" for e in tree) else [measured()])],
            None,
            spec,
            lines,
        )
    for name, (files, found) in VERIFIED.items():
        tree = [
            place(f"/shared/datasets/set/{path}", "file", hex=data.hex())
            for path, (data, _) in files.items()
            if data is not None
        ]
        kept = "/var/lib/shared-data/datasets-set.manifest.json"
        tree += [
            ledger(entry("set")),
            place(
                kept,
                "file",
                text=json.dumps(
                    {"url": "u", "revision": "r", "files": {path: want for path, (_, want) in files.items()}}
                ),
            ),
        ]
        if found:
            tree.append(
                place(kept + ".found", "file", text=found if isinstance(found, str) else json.dumps(found))
            )
        add(f"verify: {name}", ("verify", "datasets", "set"), tree)
    add("verify: no manifest", ("verify", "datasets", "set"), [ledger(entry("set"))])
    add(
        "verify: not in the ledger",
        ("verify", "models", "x"),
        [
            place(
                "/var/lib/shared-data/models-x.manifest.json",
                "file",
                text=json.dumps({"url": "u", "revision": "r", "files": {"a": {}}}),
            ),
            place("/shared/models/x/a", "file"),
        ],
    )
    for name, (tree, changes, spec, lines) in MEASURED.items():
        add(f"metrics: {name}", ("metrics",), tree, changes, spec, lines)
    for name, tree in {"no ledger directory": [["/var/lib/shared-data", "mount", {"inodes": 1}]], "a ledger that is a directory": [["/var/lib/shared-data/ledger.json", "dir", {}]]}.items():  # fmt: skip
        add(f"list, {name}", ("serve",), tree, env={"SSH_ORIGINAL_COMMAND": "list"})
    return out


BREAKS = [
    ("path_placement", "if child.wait(max(end - time.monotonic(), 0.01)):", "if False:"),
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ("shared_data", 'parts.scheme != "https" or not host or parts.username or parts.password', 'parts.scheme != "https" or not host'),
    ("shared_data", 'host == h or host.endswith("." + h)', "host.endswith(h)"),
    ("shared_data", "if not found or not all(map(public_address, found)):", "if not found or not any(map(public_address, found)):"),
    ("shared_data", "if used + coming + limit > cfg[\"budget\"]:", "if used + limit > cfg[\"budget\"]:"),
    ("shared_data", '(entry and entry.get("state") != "failed") or os.path.lexists(where):\n            raise Error(f"{kind}/{name} exists already")\n        if os.path.lexists(adopting', '(entry and entry.get("state") != "failed"):\n            raise Error(f"{kind}/{name} exists already")\n        if os.path.lexists(adopting'),
    ("shared_data", "if os.path.lexists(adopting_of(cfg, kind, name)):", "if os.path.isdir(adopting_of(cfg, kind, name)):"),
    ("shared_data", 'return os.path.join(cfg["root"], kind, f".{name}.adopting")', 'return partial_of(cfg, kind, name)'),
    ("shared_data", 'return rc == 0 and out.strip() in ("inactive", "failed")', 'return out.strip() in ("inactive", "failed", "")'),
    ("shared_data", 'e.get("ended", 0) >= at', 'e.get("ended", 0) > 0'),
    ("shared_data", 'held = "person" if people is None or owner in people else "left"', 'held = "person"'),
    ("shared_data", "ANSWERING = 0.5", "ANSWERING = 0.9"),
    ("shared_data", "now - heard.get(h, 0.0) > WATCH_FRESH", "now - heard.get(h, now) > WATCH_FRESH"),
    ("shared_data", 'max(last_used(cfg, entry), opens.get(name, 0))', "last_used(cfg, entry)"),
    ("shared_data", "_Pinned(host, addresses[0], **", "_Pinned(host, host, **"),
    ("shared_data", '        public_url(newurl, self.hosts, self.resolve)\n', ""),
    ("shared_data", 'if size > entry["max_bytes"]:', 'if size >= entry["max_bytes"]:'),
    ("shared_data", "if whole is not None and size != int(whole):", "if False:"),
    ("shared_data", 'if entry["sha256"] != "-" and digest.hexdigest() != entry["sha256"]:', "if False:"),
    ("shared_data", 'return base[:200] or "download"', "return base[:200]"),
    ("shared_data", '    enforcement.require(cfg.get("cleanup", enforcement.ENFORCE), f"remove {kind}/{name}")\n', ""),
    ("shared_data", "        if os.path.islink(where):\n            os.unlink(where)\n        elif", "        if"),
    ("shared_data_adopt", 'return f"has {st.st_nlink} names (hard links)"', 'return ""'),
    ("shared_data_adopt", 'return f"belongs to UID {st.st_uid}"', 'return ""'),
    ("shared_data_adopt", "_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC", "_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC"),
    ("shared_data_adopt", "if not rename_seen(name, name, st, src_dir_fd=up, dst_dir_fd=to):", "if os.rename(name, name, src_dir_fd=up, dst_dir_fd=to):"),
    ("shared_data_adopt", "        os.removexattr(fd, _ACL)\n", "        pass\n"),
    ("files", "            give(fd, uid, gid)\n", "            pass\n"),
    ("files", "if stat.S_ISLNK(st.st_mode) and st.st_uid", "if st.st_uid"),
    ("files", "and st.st_uid == os.geteuid() and os.readlink", "and os.readlink"),
    ("files", " and os.readlink(\"\", dir_fd=fd) == to:", ":"),
    ("files", "if me in (0, st.st_uid) and stat.S_IMODE(st.st_mode) != 0o600:", "if False:"),
    ("files", "if me == 0 and st.st_uid != owner.st_uid:", "if False:"),
    ("shared_data_adopt", "made_directory(name, *self.make, 0o2755, dir_fd=above)", "made_directory(name, *self.make, 0o755, dir_fd=above)"),
    ("shared_data_adopt", "if self.make and os.fstat(fd).st_uid != self.make[0]:", "if False:"),
    ("shared_data_adopt", "part and err in (errno.ENOENT, errno.ENOTDIR)", "part and err in (errno.ENOENT,)"),
    ("shared_data_adopt", "ok = st and stat.S_ISREG(st.st_mode) and st.st_uid in owners", "ok = st and stat.S_ISREG(st.st_mode)"),
    ("shared_data_adopt", "st.st_uid in owners", "st.st_uid == owners[0]"),
    ("shared_data_adopt", "        made_link(link, name, *owner, dir_fd=up)\n", "        pass\n"),
    ("shared_data_adopt", "PART_SIZES_TRIED = 64", "PART_SIZES_TRIED = 1"),
    ("shared_data_adopt", "except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeDecodeError):", "except (zipfile.BadZipFile, EOFError, UnicodeDecodeError):"),
    ("shared_data_adopt", "except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeDecodeError):", "except (zipfile.BadZipFile, zlib.error, EOFError):"),
    ("shared_data_adopt", 'f" and {len(bad) - FAULTS_NAMED} more" if len(bad) > FAULTS_NAMED else ""', '""'),
    ("shared_data_adopt", "return found == want_found if want_found else bool(found) and found.startswith(\"sha256:\")", "return found == want_found if want_found else bool(found)"),
]  # fmt: skip
