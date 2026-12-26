"""tls_expiry: certificates made here byte by byte, whole, damaged and hostile."""

import base64
import json
import os
import random

from devices import BROKEN
from judge import NOW, Case


def der(tag, content):
    size = len(content)
    if size < 0x80:
        return bytes((tag, size)) + content
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes((tag, 0x80 | len(length))) + length + content


def certificate(
    not_after=b"271226000000Z",
    tag=0x17,
    version=True,
    issuer=b"CN=x",
    more=b"key" * 30,
    before=(0x17, b"250101000000Z"),
):
    validity = der(0x30, der(*before) + der(tag, not_after))
    fields = [
        der(0x02, b"\x01\x02"),
        der(0x30, b"\x06\x03\x2a\x03\x04"),
        der(0x30, issuer),
        validity,
        der(0x30, b""),
        der(0x30, more),
    ]
    return der(
        0x30,
        der(0x30, (der(0xA0, b"\x02\x01\x02") if version else b"") + b"".join(fields))
        + der(0x30, b"")
        + der(0x03, b"\0sig"),
    )


def pem(data, name="CERTIFICATE", width=64):
    text = base64.b64encode(data).decode()
    lines = [text[i : i + width] for i in range(0, len(text), width)] if width else [text]
    return "\n".join([f"-----BEGIN {name}-----", *lines, f"-----END {name}-----", ""])


def cases():
    out = []

    def add(name, declared=None, files=None, args=("declared", "tls.prom"), **kw):
        given = {
            f"declared/{n}.json": v if isinstance(v, (str, bytes)) else json.dumps(v)
            for n, v in (declared or {}).items()
        }
        out.append(Case(name, "tls_expiry", args, {}, {**given, **(files or {})}, fakes="", **kw))

    def one(name, content, **kw):
        """A certificate file of this CONTENT, declared by its whole path."""

        def prepare(top):
            (top / "declared").mkdir()
            (top / "declared/web.json").write_text(json.dumps({"cert": f"{top}/web.crt"}))
            if content is not None:
                (top / "web.crt").write_bytes(content if isinstance(content, bytes) else content.encode())

        add(name, prepare=prepare, **kw)

    good = pem(certificate())
    add("a directory of declarations that is none", files={"declared": "x"}, uncaught="tls-expiry")
    for args in (
        (),
        ("declared",),
        ("declared", "tls.prom", "kept/tls.prom"),
        ("declared", "tls.prom", "a", "b"),
        ("declared", "tls.prom", ""),
        ("-h",),
        ("none", "tls.prom"),
        ("declared/", "a/b/tls.prom"),
        ("./declared", "tls.prom"),
        ("declared//.", "tls.prom"),
    ):
        add(f"arguments {args}", {"gone": {"cert": "/nonexistent/x.crt"}, "bad": {"cert": "x"}}, args=args)
    for name, content in {
        "good": good, "gone": None, "empty": "", "text before and after": f"subject=x\n{good}more\n", "a key beside it": pem(b"key" * 40, "EC PRIVATE KEY") + good, "a key alone": pem(b"key" * 40, "PRIVATE KEY"), "two": pem(certificate(b"281226000000Z")) + good,
        "two, the later first": good + pem(certificate(b"261227000000Z")), "one line": pem(certificate(), width=0), "odd ends": good.replace("\n", "\r\n"), "spaces in it": good.replace("\n", " \t\n"), "one good and one damaged": good + pem(certificate()[:40]), "a cut end": good[:-20],
        "no base64": "-----BEGIN CERTIFICATE-----\n!!!!\n-----END CERTIFICATE-----", "base64 of a wrong length": "-----BEGIN CERTIFICATE-----\nMIIBC\n-----END CERTIFICATE-----", "one character too many": "-----BEGIN CERTIFICATE-----\nMIIBCDEFA\n-----END CERTIFICATE-----",
        "padding inside": "-----BEGIN CERTIFICATE-----\nMI==BC==\n-----END CERTIFICATE-----", "padding missing": "-----BEGIN CERTIFICATE-----\nMII\n-----END CERTIFICATE-----", "too much padding": "-----BEGIN CERTIFICATE-----\nMIIB====\n-----END CERTIFICATE-----", "padding alone": "-----BEGIN CERTIFICATE-----\n====\n-----END CERTIFICATE-----", "bits past the end": "-----BEGIN CERTIFICATE-----\nMJ==\n-----END CERTIFICATE-----",
        "nothing in it": "-----BEGIN CERTIFICATE----------END CERTIFICATE-----", "a space in it": "-----BEGIN CERTIFICATE----- -----END CERTIFICATE-----", "no UTF-8 around it": b"\xff\xfe" + good.encode(), "no UTF-8 in it": good.encode().replace(b"\n", b"\n\xff", 1), "other letters in it": good.replace("\n", "\n가", 1),
    }.items():  # fmt: skip
        one(f"a file: {name}", content)
    for name, data in {
        "no version": certificate(version=False), "a long issuer": certificate(issuer=b"CN=" + b"x" * 300), "a very long issuer": certificate(issuer=b"x" * 70000), "cut": certificate()[:-1], "of nothing": b"", "one byte": b"\x30", "not a sequence": der(0x31, b"xx"),
        "a sequence of another": der(0x30, der(0x02, b"\1")), "an endless length": b"\x30\x80" + certificate()[2:], "a length of five": b"\x30\x85\0\0\0\0\1x", "a length past it": b"\x30\x82\xff\xff" + b"x" * 9, "a length cut": b"\x30\x82\x01", "a validity that is none": der(0x30, der(0x30, der(2, b"1") + der(0x30, b"") * 2 + der(2, b"1"))),
        "fields that end early": der(0x30, der(0x30, der(2, b"1") + der(0x30, b""))), "a validity of nothing": der(0x30, der(0x30, der(2, b"1") + der(0x30, b"") * 3)), "a validity cut before its second time": der(0x30, der(0x30, der(2, b"1") + der(0x30, b"") * 2 + der(0x30, der(0x17, b"250101000000Z")) + der(0x17, b"261226000000Z"))), "a field longer than what it is in": der(0x30, der(0x30, der(2, b"1") + b"\x30\x7f") + b"x" * 200), "a validity of one time": der(0x30, der(0x30, der(2, b"1") + der(0x30, b"") * 2 + der(0x30, der(0x17, b"250101000000Z")))),
    }.items():  # fmt: skip
        one(f"a certificate {name}", pem(data))
    times = [
        (0x17, t)
        for t in (
            b"491231235959Z",
            b"500101000000Z",
            b"000229000000Z",
            b"990228235959Z",
            b"261301000000Z",
            b"260230000000Z",
            b"261226240000Z",
            b"261226236000Z",
            b"261226235960Z",
            b"261226235961Z",
            b"261226235962Z",
            b"2612260000Z",
            b"261226000000+0900",
            b"261226000000",
            b"xx1226000000Z",
            b"",
            b"1",
            b"-11226000000Z",
            b"26 226000000Z",
            b"261226 00000Z",
            b" 61226000000Z",
            b"261226000000Zx",
            b"261226000000Z\n",
            b"26122600000Z",
            b"2612260000000Z",
            b"\xff61226000000Z",
            b"+61226000000Z",
            b"1_1226000000Z",
            b"2612 6000000Z",
            b"261200000000Z",
            b"260100000000Z",
        )
    ]
    times += [
        (0x18, t)
        for t in (
            b"20500101000000Z",
            b"99991231235959Z",
            b"00010101000000Z",
            b"00000101000000Z",
            b"20260101000000.5Z",
            b"2026010100Z",
            b"19000101000000Z",
            b"20240229120000Z",
            b"20230229120000Z",
            b"202601010000Z",
            b"20260101z",
            b"20261301000000Z",
            b"2026111111111Z",
            b"20261111111Z",
            b"202611111111Z",
        )
    ]
    times += [(0x04, b"261226000000Z"), (0x16, b"x"), (0xFF, b"20260101000000Z")]
    for tag, text in times:
        one(f"a time {tag:#x} {text!r}", pem(certificate(text, tag)))
    for tag, text in (*times[:6], *times[10:24], *times[31:36], *times[-3:]):
        one(f"a first time {tag:#x} {text!r}", pem(certificate(before=(tag, text))))
    one("both times damaged", pem(certificate(b"xx1226000000Z", before=(0x04, b""))))
    later = [pem(certificate(before=(0x17, text))) for text in (b"260601000000Z", b"260101000000Z")]
    one("two that end together", "".join(later))
    one("two that end together, the other way round", "".join(reversed(later)))
    broken = {f"b{n}": text for n, text in enumerate(BROKEN.values())}
    add("broken declarations", broken)
    add(
        "declarations of other kinds",
        {
            f"k{n}": v
            for n, v in enumerate(
                (
                    {},
                    {"cert": None},
                    {"cert": 1},
                    {"cert": ""},
                    {"cert": "a/b"},
                    {"cert": ["/x"]},
                    {"cert": "/none/가"},
                    "3",
                    "true",
                    '"x"',
                    "1.5",
                    "null",
                    "[]",
                )
            )
        },
    )
    add(
        "names",
        {
            n: {"cert": "/none"}
            for n in ("ok", "_x", "a1_b", "1a", "Web", "a-b", "가", "a b", "a.b", "", "a\n", "it's")
        },
    )
    add(
        "a declaration that is a directory",
        files={"declared/dir.json/x": "", "declared/other.txt": "{", "declared/ok.json": '{"cert": "/none"}'},
    )
    add("no declaration", files={"declared/x.txt": ""})
    for args in (
        ("declared", "/proc/tls.prom"),
        ("declared", "declared/x.txt/tls.prom"),
        ("declared", "tls.prom", "/proc/kept.prom"),
    ):
        add(f"an unwritable textfile {args}", files={"declared/x.txt": ""}, args=args, uncaught="tls-expiry")

    def closed(top):
        (top / "declared/web.json").write_text(json.dumps({"cert": f"{top}/web.crt"}))
        (top / "web.crt").chmod(0)
        (top / "declared/shut.json").chmod(0)
        (top / "declared/lost.json").symlink_to("nowhere")

    add("files nobody may read", {"shut": "{}"}, {"web.crt": good}, prepare=closed)
    add(
        "a directory nobody may read",
        {"web": "{}"},
        prepare=lambda top: (top / "declared").chmod(0),
        uncaught="tls-expiry",
    )
    add("a pattern in a directory nobody may read", {"web": json.dumps({"cert": "{dir}/sub/*.crt"})}, {"sub/web.crt": good}, prepare=lambda top: ((top / "declared/web.json").write_text(json.dumps({"cert": f"{top}/sub/*.crt"})), (top / "sub").chmod(0)))  # fmt: skip
    patterns = {
        "a pattern": "web-*.crt", "a pattern of one character": "web-?.crt", "a pattern of a set": "web-[b-z].crt", "a pattern of none": "other-*.crt", "a pattern of directories": "*/web-a.crt", "a pattern of a hidden one": ".web*", "a pattern that is no set": "web-[a.crt", "a pattern in Korean": "인증*",
        "a pattern of a directory": "sub*", "a pattern below a file": "web-a.crt/*", "a pattern in the middle": "s*/deep/*.crt",
    }  # fmt: skip
    for name, pattern in patterns.items():

        def prepare(top, pattern=pattern):
            files = {
                "web-a.crt": (b"300101000000Z", 5),
                "web-b.crt": (b"310101000000Z", 20),
                "web-c.crt": (b"320101000000Z", 20),
                ".web-d.crt": (b"330101000000Z", 1),
                "sub/web-a.crt": (b"340101000000Z", 9),
                "sub/deep/x.crt": (b"350101000000Z", 9),
                "인증서.crt": (b"360101000000Z", 9),
            }
            for file, (time, age) in files.items():
                (top / file).parent.mkdir(parents=True, exist_ok=True)
                (top / file).write_text(pem(certificate(time)))
                os.utime(top / file, (NOW, NOW - age))
            (top / "web-lost.crt").symlink_to("nowhere") if "lost" in pattern else None
            (top / "declared").mkdir()
            (top / "declared/web.json").write_text(json.dumps({"cert": f"{top}/{pattern}"}))

        add(name, prepare=prepare)
    for seed in range(60):
        r = random.Random(seed)
        data = bytearray(
            certificate(
                f"{r.randint(0, 99):02}{r.randint(1, 12):02}{r.randint(1, 28):02}{r.randint(0, 23):02}{r.randint(0, 59):02}{r.randint(0, 59):02}Z".encode()
            )
        )
        for _ in range(r.choice((0, 0, 1, 2))):
            data[r.randrange(40)] = r.randrange(256)
        one(f"made up {seed}", pem(bytes(data)))
    return out


BREAKS = [
    ("tls_expiry", "2000 + year if year < 50 else 1900 + year", "2000 + year"),
    ("tls_expiry", "return min(validity", "return max(validity"),
    ("tls_expiry", "if tag == 0xA0:  # version", "if True:"),
    ("tls_expiry", "validate=True", "validate=False"),
    ("tls_expiry", "if not 1 <= n <= 4 or pos + n > end:", "if not 1 <= n <= 2 or pos + n > end:"),
    ("tls_expiry", "if pos + length > end:", "if pos + length > end + 9:"),
    ("tls_expiry", "key=lambda p: (p.stat().st_mtime, str(p))", "key=lambda p: str(p)"),
    ("tls_expiry", 'or not cert.startswith("/")', ""),
    ("tls_expiry", "return 1 if problems else 0", "return 1 if problems or unread else 0"),
    ("tls_expiry", "_tls_cert_not_before_seconds\")] = before", "_tls_cert_not_before_seconds\")] = after"),
    ("tls_expiry", "_time(before_tag,", "_time(0x17,"),
    ("tls_expiry", 'key(f"{service}_tls_cert_readable")', 'key(f"{service}_tls_cert_read")'),
    ("tls_expiry", 'argv[2] if len(argv) == 3 else ""', '""'),
    ("tls_expiry", '"%Y%m%d%H%M%SZ"', '"%Y%m%d%H%M%S%z"'),
    ("tls_expiry", 'r"[a-z_][a-z0-9_]*"', 'r"[a-z][a-z0-9_]*"'),
    ("tls_expiry", "_item(der, before_end, times_end)", "_item(der, before_end, len(der))"),
    ("tls_expiry", "if tag != 0x30:\n        raise ValueError(\"no validity\")", "if False:\n        raise ValueError(\"no validity\")"),
]  # fmt: skip
