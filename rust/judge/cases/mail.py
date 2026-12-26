"""mail: what a mail looks like on the wire, and how it is handed to a server."""

import base64
import random

from cases.rich import lines
from judge import Case
from mail_stub import MailServer

BOUNDARIES = ((r"={15}\d{19}==", "BOUNDARY", "the boundary of a mail's parts is random"),)
TLS_WORDS = ((r'(?<="no": ").*(?=")', "TLS", "OpenSSL's words and rustls' differ"),)
WORDS = (
    "클러스터",
    "상태",
    "보고서",
    "usage",
    "bill",
    "2026-12-26",
    "GPU",
    "v1.2",
    "a,b",
    "(x)",
    "[lab]",
    "긴단어가아주길게이어지는제목의한부분",
    "é",
    "🙂",
    "x" * 30,
    "y" * 80,
    "가" * 40,
    "_",
    "=",
    "?",
    "100%",
)
ADDRESSES = ("a@example.org", "b.c+d@mail.example.org", "연구실 <lab@example.org>", "Lab Admin <admin@example.org>", '"Lab, Admin" <admin@example.org>', '"연구, 실 Lab." <x@example.org>', "<y@example.org>", "연구실 관리자 team <t@example.org>",
             "아주 긴 이름의 연구실 관리자 여러 사람이 함께 쓰는 주소 이름입니다 정말 긴 이름 <long@example.org>")  # fmt: skip
LINES = (
    "",
    "안녕하세요",
    "plain line",
    "x" * 78,
    "x" * 79,
    "한" * 26,
    "한" * 27,
    "z" * 200,
    "tab\tand = sign",
    "trailing ",
    " " * 80,
    ".dot",
    "..",
    "a=b" * 40,
    "<td style='color: #333'>한글 셀</td>" * 5,
    "-" * 76 + " ",
    "-" * 77 + " x",
    "=" * 90,
)
FILE = [
    "report.xlsx",
    "application",
    "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    base64.b64encode(bytes(range(256)) * 3).decode(),
]


def build(
    subject="Status",
    sender="a@example.org",
    recipients=("b@example.org",),
    text="Hello.\n",
    page="",
    files=(),
    message_id="",
):
    return ["mail_build", subject, sender, list(recipients), text, page, list(files), message_id]


def written():
    calls = [
        build(),
        build(text=""),
        build(page="<p>x</p>"),
        build(message_id="<usage-bill.20261210_20270109.0123456789abcdef@example.org>"),
        build(page="<p>x</p>", files=[FILE], message_id=f"<x@{'a-long-name.' * 7}example.org>"),
        build(files=[FILE]),
        build(page="<p>x</p>", files=[FILE, ["빈.txt", "text", "plain", ""]]),
    ]
    calls += [
        build(subject=s)
        for s in (
            "",
            "x\ny",
            "x\r",
            "한\n글",
            " lead",
            "trail ",
            "한 trail ",
            "a  b",
            "가\t나",
            "x" * 69,
            "x" * 70,
            "x" * 71,
            "a " * 60,
            "가 " * 60,
            "(a) 가",
            "a.b 가 c.d",
        )
    ]
    calls += [
        build(text=text)
        for text in (
            *LINES,
            *(line + "\n" for line in LINES),
            "a\r\nb\rc\n",
            "\n\n",
            "a\x0bb\x0cc\n",
            "short\n" * 12 + "z" * 100,
            "한글\n" * 12 + "z" * 100,
        )
    ]
    calls += (
        [build(recipients=[a]) for a in ADDRESSES]
        + [build(sender=a) for a in ADDRESSES]
        + [
            build(recipients=["연구실 <lab@example.org>", f"{'n' * n} <b@example.org>", "c@example.org"])
            for n in range(1, 90)
        ]
        + [
            build(recipients=[f"{'word ' * n}<b@example.org>", *more])
            for n in range(1, 40, 3)
            for more in ((), ("c@example.org",))
        ]
        + [build(recipients=[f"user{i}@example.org" for i in range(n)]) for n in (0, 2, 3, 4, 40)]
    )
    names = (
        "A.pdf",
        "가.xlsx",
        'q"uote\\.txt',
        "a b.txt",
        "n" * 40 + ".txt",
        "n" * 60 + ".txt",
        "n" * 150,
        "가" * 6,
        "가" * 7,
        "가" * 30,
        "사용 내역 2026-11 (연구실).xlsx",
    )
    calls += [build(files=[[name, "application", "pdf", "YWJj"]]) for name in names]
    # What follows a line break would be a header, or a command to the server, of its own.
    broken = (
        "a@b.c\nBcc: x@y.z",
        "a@b.c\r\nRCPT TO:<x@y.z>",
        "a@b.c\rx",
        "Kim\nLee <a@b.c>",
        "\na@b.c",
        "연구\n실 <a@b.c>",
    )
    calls += [build(sender=a) for a in broken] + [build(recipients=["c@d.e", a]) for a in broken]
    calls += [build(recipients=["a@b.c\n", "c@d.e"])]
    names = ("a\nb.csv", "a.csv\n", "a.csv\r", "\na.csv", "a\x0bb", "a\x1cb", "가\n나", "가\n", "a\x85b")
    return calls + [build(files=[[name, "text", "csv", "YWJj"]]) for name in names]


def made_up(seed):
    r = random.Random(seed)
    for _ in range(80):
        subject = r.choice((" ", " ", "  ")).join(r.choice(WORDS) for _ in range(r.randint(1, 14)))
        text = "\n".join(r.choice(LINES) for _ in range(r.randint(0, 14)))
        page = r.choice(("", "\n".join(r.choice(LINES) for _ in range(r.randint(1, 14)))))
        yield build(
            subject,
            r.choice(ADDRESSES),
            [r.choice(ADDRESSES) for _ in range(r.randint(1, 7))],
            text,
            page,
            [FILE] if r.random() < 0.2 else [],
        )


def cases():
    def case(name, calls, server=None, masks=(), **more):
        env = {} if server is None else server.env
        return Case(
            name=name,
            program="mail",
            driver="ct-notify",
            stdin=lines(calls),
            server=server,
            env=env,
            masks=(*BOUNDARIES, *masks),
            **more,
        )

    found = [case("written down", written())] + [case(f"made up {seed}", made_up(seed)) for seed in range(20)]
    good = {"host": "h", "port": 25, "security": "starttls", "user": "u", "password": "p"}
    settings = [None, [], {}, {**good, "host": ""}, {**good, "port": "25"}, {**good, "port": None}, {**good, "security": "tls"}, {**good, "security": None}, {**good, "password": ""}, {**good, "user": "", "password": ""}, {**good, "security": "none"},
                {**good, "security": "none", "user": ""}, good, {k: v for k, v in good.items() if k != "user"}]  # fmt: skip
    found.append(
        case(
            "settings",
            [["mail_check", s, "/etc/x.json: bill"] for s in settings]
            + [["mail_sender", {"sender": s, "smtp": good}] for s in ("", "a@b")],
        )
    )

    def send(name, server, masks=(), mail=None, **smtp):
        found.append(
            case(
                name,
                [
                    [
                        "mail_send",
                        server.smtp(**smtp),
                        *(mail or build(text="hi\n.dot\n", recipients=("z@example.org", *ADDRESSES[:3])))[1:],
                    ]
                ],
                server,
                masks,
            )
        )

    for security in ("starttls", "ssl", "none"):
        send(f"sent, {security}", MailServer(security))
        send(
            f"a long mail, {security}",
            MailServer(security),
            mail=build("상태", page="<p>" + "한글 " * 5000 + "</p>", files=[FILE]),
        )
    refusals = {
        "a greeting refused": {"": [b"554 no"]}, "no greeting": {"": [None]}, "a greeting in lines": {"": [b"220-one\r\n220 two"]}, "a greeting of nothing": {"": [b"hello"]}, "ehlo unknown": {"ehlo": [b"502 what"]}, "ehlo and helo refused": {"ehlo": [b"502 what"], "helo": [b"501 no"]},
        "the sender refused": {"mail": [b"550 5.7.1 'not' yours"]}, "the sender refused, closing": {"mail": [b"421 later"]}, "one recipient refused": {"rcpt": [b"250 ok", b"550 no such user", b"251 forwarded"]},
        "two refused, one unreadable": {"rcpt": [b"550 z \xff\xc3", b"250 ok", b"551-moved\r\n551 away"]}, "all refused": {"rcpt": [b"550 no \"such' user \xc3\xa9"]},
        "a recipient refused, closing": {"rcpt": [b"250 ok", b"421 busy"]}, "data refused": {"data": [b"451 later"]}, "the mail refused": {".": [b"552-too\r\n552 big"]}, "the mail refused, closing": {".": [b"421 bye"]}, "gone at the mail": {".": [None]}, "gone at a recipient": {"rcpt": [None]},
        "an end refused": {"quit": [b"500 what"]}, "no end": {"quit": [None]}, "an end that closes": {"quit": [b"421 bye"]}, "an answer of a long line": {"mail": [b"250 " + b"x" * 9000]},
        "a long line over the mail": {".": [b"250 " + b"x" * 9000]}, "nothing said of the mail": {".": [b"what"]}, "nothing said of the sender": {"mail": [b"what"]}, "gone at ehlo": {"ehlo": [None]}, "gone at the data": {"data": [None]},
        "an answer within the bound": {"ehlo": [b"250-more\r\n" * 6550 + b"250 end"]}, "an answer without an end": {"ehlo": [b"250-more\r\n" * 7000 + b"250 end"]}, "a refusal without an end": {"mail": [b"550-no\r\n" * 9000 + b"550 no"]},
    }  # fmt: skip
    for name, says in refusals.items():
        send(name, MailServer("none", says=says))
    logins = {
        "refused": {"auth PLAIN": [b"535 5.7.8 bad"], "login": [b"535 bad too"]}, "refused by one way": {"auth PLAIN": [b"504 not this"]}, "already in": {"auth PLAIN": [b"503 already"]}, "asked on": {"auth PLAIN": [b"334 "]},
    }  # fmt: skip
    for name, says in logins.items():
        send(f"a login {name}", MailServer(says=says))
    for has in (
        (),
        ("AUTH LOGIN",),
        ("AUTH=LOGIN PLAIN",),
        ("AUTH XOAUTH2",),
        ("auth plain", "8BITMIME", "SMTPUTF8"),
        ("AUTH LOGIN", "AUTH PLAIN"),
    ):
        send(f"a server with {has}", MailServer(has=has))
    send("no STARTTLS", MailServer("none"), security="starttls")
    send("STARTTLS refused", MailServer(says={"starttls": [b"454 not now"]}))
    send("a certificate of another name", MailServer("ssl"), masks=TLS_WORDS, host="127.0.0.1")
    for security in ("starttls", "ssl"):
        send(
            f"a certificate whose time is over, {security}",
            MailServer(security, certificate="old"),
            masks=TLS_WORDS,
        )
    send("nobody there", MailServer("none"), port=9)
    send("no such host", MailServer("none"), host="no-such-host.invalid")
    return found


BREAKS = [
    ("mail", "if len(groups) < 2:", "if len(groups) < 99:"),
    ("mail", "str(group)", "str(value)"),
    ("mail", "refused = server.send_message(msg)", "server.send_message(msg)"),
    ("mail", "        raise Unknown(silent) from silent", "        raise silent"),
    ("mail", "if refused is None and silent is None:", "if True:"),
    ("mail", 'getattr(error, "smtp_code", 0) >= 0', "True"),
    ("mail", 'msg["Message-ID"] = message_id', "pass"),
    ("mail", "in sorted(refused.items())", "in refused.items()"),
    ("mail", 'msg.set_content(text)', 'msg.set_content(text.strip())'),
    ("mail", 'if page:', "if page and not attachments:"),
    ("mail", "filename=name)", "filename=name.lower())"),
    ("mail", 'subtype="html"', 'subtype="htm"'),
    ("mail", 'if smtp["security"] == "starttls":', 'if smtp["security"] != "ssl":'),
    ("mail", 'if smtp["user"]:', "if False:"),
    ("mail", 'return cfg["sender"] or cfg["smtp"].get("user", "")', 'return cfg["smtp"].get("user", "") or cfg["sender"]'),
    ("mail", 'if smtp.get("user") and not smtp.get("password"):', "if False:"),
    ("mail", 'if smtp.get("user") and smtp["security"] == "none":', "if False:"),
    ("mail", 'not isinstance(smtp.get("port"), int)', 'not smtp.get("port")'),
    ("mail", "context = ssl.create_default_context()", "context = ssl._create_unverified_context()"),
    ("mail", "self.left < 0", "False"),
    ("mail", "ANSWER = 65536", "ANSWER = 65000"),
]  # fmt: skip
