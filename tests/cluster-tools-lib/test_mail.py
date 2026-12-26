"""cluster_tools.mail: which server settings are refused, what a message holds, and how it
is handed to the server; the server is a stand-in."""

import contextlib
import smtplib
import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import mail  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402

SMTP = {"host": "smtp.example.org", "port": 587, "security": "starttls", "user": "u", "password": "p"}


class Server:
    said = []

    def __init__(self, host, port, **kw):
        self.said.append(("connect", host, port, "context" in kw))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def starttls(self, context):
        self.said.append(("starttls",))

    def login(self, user, password):
        self.said.append(("login", user, password))

    def ehlo_or_helo_if_needed(self):
        pass

    def send_message(self, msg):
        self.said.append(("send", msg["To"]))
        return {"b@example.org": (550, b"no")}


class Mail(unittest.TestCase):
    def test_settings_that_cannot_send_are_refused(self):
        mail.check(SMTP, "x")
        mail.check({**SMTP, "security": "none", "user": "", "password": ""}, "x")
        for wrong in (
            {"host": ""},
            {"port": "587"},
            {"security": "tls"},
            {"password": ""},
            {"security": "none"},
        ):
            with self.subTest(wrong), self.assertRaises(ConfigError):
                mail.check({**SMTP, **wrong}, "x")

    def test_the_sender_is_the_login_without_one(self):
        self.assertEqual(mail.sender({"sender": "", "smtp": SMTP}), "u")
        self.assertEqual(mail.sender({"sender": "a@example.org", "smtp": SMTP}), "a@example.org")

    def test_a_message_holds_text_page_and_attachments(self):
        msg = mail.build("s", "a@example.org", ["b@example.org", "c@example.org"], "t", "<p>h</p>",
                         [("f.bin", "application", "octet-stream", b"x")])  # fmt: skip
        self.assertEqual(msg["To"], "b@example.org, c@example.org")
        kinds = [p.get_content_type() for p in msg.walk() if not p.is_multipart()]
        self.assertEqual(kinds, ["text/plain", "text/html", "application/octet-stream"])

    def test_every_recipient_is_read_back_whatever_its_name_and_however_long_the_list(self):
        """As the mail leaves: smtplib writes it with its own line ends. A name in Hangul and one
        whose comma ends a line, at every length around it."""
        import email
        from email import policy

        for length in range(1, 70):
            people = [("김 철수", "a@example.org"), ("n" * length, "b@example.org"),
                      ("Lee, Ann", "c@example.org"), ("", "d@example.org"), ("박" * 10, "e@example.org")]  # fmt: skip
            to = [f'"{name}" <{address}>' if name else address for name, address in people]
            msg = mail.build("s", "보낸이 <x@example.org>", to, "t")
            for ends in ("\n", "\r\n"):
                raw = msg.as_bytes(policy=msg.policy.clone(linesep=ends))
                with self.subTest(length=length, ends=ends):
                    read = email.message_from_bytes(raw, policy=policy.default)
                    self.assertEqual([(a.display_name, a.addr_spec) for a in read["To"].addresses], people)
                    self.assertEqual(read["From"].addresses[0].display_name, "보낸이")
                    head = raw.split(2 * ends.encode())[0].split(ends.encode())
                    self.assertLessEqual(max(map(len, head)), 79, "a line's 78 and its comma")
                    self.assertEqual([line for line in head if not line.strip()], [])

    def test_the_login_goes_only_after_the_encryption(self):
        msg = mail.build("s", "a@example.org", ["b@example.org"], "t")
        for security, steps in (
            ("starttls", ["connect", "starttls", "login", "send"]),
            ("ssl", ["connect", "login", "send"]),
        ):
            with self.subTest(security):
                Server.said = []
                refused = mail.send({**SMTP, "security": security}, msg, Server)
                self.assertEqual(list(refused), ["b@example.org"])
                self.assertEqual([s[0] for s in Server.said], steps)
                self.assertEqual(Server.said[0][3], security == "ssl")

    def said_by(self, **answers):
        """What send() does with a server that gives ANSWERS (b"" hangs up) to these commands."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        usual = {"greeting": b"220 here", "ehlo": b"250 here", "mail": b"250 ok", "rcpt": b"250 ok",
                 "data": b"354 go on", "end": b"250 taken", "quit": b"221 bye"}  # fmt: skip

        def serve():
            conn, _ = listener.accept()
            with conn, conn.makefile("rb") as lines:
                asked = "greeting"
                while True:
                    answer = {**usual, **answers}.get(asked, b"250 ok")
                    if not answer:
                        return
                    conn.sendall(answer + b"\r\n")
                    if asked == "quit":
                        return
                    if asked == "data":
                        while lines.readline() not in (b".\r\n", b""):
                            pass
                        asked = "end"
                    else:
                        asked = lines.readline()[:4].decode().lower() or "quit"

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        smtp = {"host": "127.0.0.1", "port": listener.getsockname()[1], "security": "none", "user": ""}
        return mail.send(smtp, mail.build("s", "a@example.org", ["b@example.org"], "t"))

    def test_a_server_silent_over_the_message_may_have_taken_it(self):
        for answer in (b"", b"what is this", b"250 " + b"x" * 9000):
            with (
                self.subTest(answer[:9]),
                self.assertRaisesRegex(mail.Unknown, "did not say whether it took"),
            ):
                self.said_by(end=answer)

    def test_a_mail_that_did_not_go_is_told_from_one_that_may_have(self):
        for answers, error in (
            ({"greeting": b""}, smtplib.SMTPServerDisconnected),
            ({"greeting": b"554 no"}, smtplib.SMTPConnectError),
            ({"mail": b"550 no"}, smtplib.SMTPSenderRefused),
            ({"rcpt": b"550 no"}, smtplib.SMTPRecipientsRefused),
            ({"end": b"554 no", "quit": b""}, smtplib.SMTPDataError),
        ):
            with self.subTest(answers), self.assertRaises(error):
                self.said_by(**answers)

    def test_a_goodbye_that_fails_says_nothing_of_the_mail_it_took(self):
        """The server had the mail, and the bill would have gone again."""
        for goodbye in (b"", b"421 closing", b"500 what"):
            with self.subTest(goodbye):
                self.assertEqual(self.said_by(quit=goodbye), {})

    def test_a_message_has_the_id_it_is_given(self):
        name = "<usage-bill.20261110_20261209.0123456789abcdef@" + "department." * 6 + "example.org>"
        for given in ("", name):
            msg = mail.build("s", "a@example.org", ["b@example.org"], "t", message_id=given)
            head = msg.as_bytes().split(b"\n\n")[0]
            self.assertEqual(b"Message-ID: " + name.encode() in head.splitlines(), bool(given))

    def test_an_answer_without_an_end_is_a_server_that_failed(self):
        """A server that says "250-" for ever filled the memory: smtplib bounds a line alone."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        sent = [0]

        def serve():
            conn, _ = listener.accept()
            with conn, contextlib.suppress(OSError):
                conn.sendall(b"220 here\r\n")
                conn.recv(1024)
                while sent[0] < 200 * mail.ANSWER:  # an end after all, for a client without one
                    sent[0] += conn.send(b"250-more\r\n" * 100)
                conn.sendall(b"250 end\r\n")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        smtp = {"host": "127.0.0.1", "port": listener.getsockname()[1], "security": "none", "user": ""}
        msg = mail.build("s", "a@example.org", ["b@example.org"], "t")
        with self.assertRaisesRegex(smtplib.SMTPServerDisconnected, f"longer than {mail.ANSWER} bytes"):
            mail.send(smtp, msg)
        thread.join(20)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
