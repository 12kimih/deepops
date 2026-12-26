"""cluster_tools.mail: which server settings are refused, what a message holds, and how it
is handed to the server; the server is a stand-in."""

import sys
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


if __name__ == "__main__":
    unittest.main()
