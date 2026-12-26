"""A mail server of the judge's own (SMTP), for what sends mail.

It listens at a port of loopback as "localhost", for which the certificate of slack_stub.tls()
stands too. asked() is every line it was sent and the mail as it came, but for what cannot be
equal: the name a client greets with, and the random boundaries of a mail's parts, each written as
the number it came at."""

import re
import threading

from slack_stub import listening, settled, tls

BOUNDARY = re.compile(rb"={15}\d{19}==")


class MailServer:
    """SAYS {command, "" for the greeting and "." for the mail: [replies in turn, the last for good]},
    each [bytes, or None to hang up], over what a server that takes everything says; HAS the
    lines of its answer to ehlo after the first, before and after TLS."""

    def __init__(
        self, security="starttls", has=("SIZE 1000", "AUTH PLAIN LOGIN"), says=None, certificate="signed"
    ):
        self.security, self.has, self.says = security, has, says or {}
        self.listener = listening()
        self.port = self.listener.getsockname()[1]
        self.tls, trusted = tls(certificate)
        self.env = {"SSL_CERT_FILE": trusted}
        self.serving = False

    def smtp(self, **more):
        login = (
            {"user": "", "password": ""} if self.security == "none" else {"user": "kim", "password": "p\\w"}
        )
        return {"host": "localhost", "port": self.port, "security": self.security, **login, **more}

    def begin(self, directory):
        self.log, self.counts, self.boundaries = [], {}, {}
        if not self.serving:
            self.serving = True
            threading.Thread(target=self.serve, daemon=True).start()

    def asked(self):
        settled(self.port)
        return [BOUNDARY.sub(self.numbered, line) for line in self.log]

    def numbered(self, match):
        return b"(boundary %d)" % self.boundaries.setdefault(match.group(0), len(self.boundaries) + 1)

    def serve(self):
        while True:
            connection, _ = self.listener.accept()
            try:
                connection.settimeout(60)
                if self.security == "ssl":
                    connection = self.tls.wrap_socket(connection, server_side=True)
                self.talk(connection)
            except (OSError, ValueError):  # the program went away
                pass
            finally:
                connection.close()

    def answer(self, name, usual):
        said = self.says.get(name, [usual])
        nth = self.counts[name] = self.counts.get(name, 0) + 1
        reply = said[min(nth, len(said)) - 1]
        if reply is None:
            raise ValueError("hung up")
        return reply

    def talk(self, connection):
        connection.sendall(self.answer("", b"220 localhost ready") + b"\r\n")
        file, private, step = connection.makefile("rb"), self.security == "ssl", 0
        while line := file.readline():
            command = line.split()[0].decode("latin-1").lower() if line.split() else ""
            self.log.append(re.sub(rb"^(ehlo|helo) \S+", rb"\1 (name)", line))
            if step:  # a login goes on
                step -= 1
                reply = self.answer("login", b"235 ok") if not step else b"334 UGFzc3dvcmQ6"
            elif command == "ehlo":
                has = [*self.has, *(["STARTTLS"] if self.security == "starttls" and not private else [])]
                lines = ["localhost", *has]
                usual = "\r\n".join(
                    f"250{'-' if i < len(lines) - 1 else ' '}{x}" for i, x in enumerate(lines)
                )
                reply = self.answer("ehlo", usual.encode())
            elif command == "auth":
                way = line.split()[1]
                reply = self.answer(
                    "auth " + way.decode(), b"334 UGFzc3dvcmQ6" if way == b"LOGIN" else b"235 ok"
                )
                step = int(reply.startswith(b"334"))
            elif command == "data":
                reply = self.answer("data", b"354 go on")
                if reply.startswith(b"354"):
                    connection.sendall(reply + b"\r\n")
                    mail = b""
                    while not mail.endswith(b"\r\n.\r\n"):
                        more = file.readline()
                        if not more:
                            raise ValueError("half a mail")
                        mail += more
                    self.log.append(mail)
                    reply = self.answer(".", b"250 taken")
            else:
                usual = {"starttls": b"220 go on", "quit": b"221 bye"}.get(command, b"250 ok")
                reply = self.answer(command, usual)
            connection.sendall(reply + b"\r\n")
            if command == "starttls" and reply.startswith(b"220"):
                connection = self.tls.wrap_socket(connection, server_side=True)
                file, private = connection.makefile("rb"), True
            if command == "quit":
                return
