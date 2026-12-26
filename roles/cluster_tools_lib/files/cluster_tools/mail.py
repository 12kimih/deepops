"""mail: the one way these tools send email.

    check(smtp, where)        -> ConfigError when SMTP is no usable mail server setting
    sender(cfg)               -> the From line: CFG's sender, or its smtp's user
    build(...)                -> an EmailMessage: text, its HTML, and any attachments
    send(smtp, msg)           -> hand MSG to the server; raises what smtplib raises, and
                                 returns the recipients it refused while it took the mail
                                 for the others: whoever sends raises Refused(them) once
                                 it has noted what went out; Unknown when the server fell
                                 silent over the message, which it may have taken. Any
                                 other error is a mail that did not go

SMTP is {host, port, security, user, password}, the deploy's cluster_mail_smtp_*
(roles/deploy_defaults): security starttls, ssl or none, and a user that is empty for a
server that asks for no login. A password never goes over a connection that is not
encrypted. Python 3.9 or newer, standard library only.
"""

import smtplib
import ssl
from email.message import EmailMessage
from email.policy import EmailPolicy

from .config import ConfigError

TIMEOUT = 60
# The bytes of one answer of the server, all its lines: the longest a server gives (its
# features, at EHLO) are a few hundred. smtplib bounds a line and not how many follow it.
ANSWER = 65536
SECURITY = ("starttls", "ssl", "none")


class Refused(OSError):
    """The mail server took a mail, but not for these recipients (what send returned)."""

    def __init__(self, refused):
        said = (
            f"{who} ({code} {text.decode(errors='replace')})" for who, (code, text) in sorted(refused.items())
        )
        super().__init__(f"the mail server refused {', '.join(said)}; the others have the mail")


class Unknown(OSError):
    """The mail server had the message, or part of it, and did not say whether it took it."""

    def __init__(self, why):
        super().__init__(
            f"the mail server did not say whether it took the mail ({type(why).__name__}: {why})"
        )


class _EachAddress(EmailPolicy):
    """The standard policy, but a header of several addresses is written with each on a line of
    its own. Python before 3.11.9 folds such a list as one text (CVE-2025-1795): beside a name
    that is not ASCII, a comma that ends a line became an encoded word, which parts no
    addresses, so two recipients read as one."""

    def fold_binary(self, name, value):
        fold = super().fold_binary
        groups = getattr(value, "groups", ())  # each address is one, of itself alone
        if len(groups) < 2:
            return fold(name, value)
        each = [fold(name, self.header_factory(name, str(group))) for group in groups]
        end = self.linesep.encode()
        addresses = (one[len(name) + 1 :].strip() for one in each)
        return name.encode() + b": " + (b"," + end + b" ").join(addresses) + end


def check(smtp, where):
    if not isinstance(smtp, dict) or not smtp.get("host") or not isinstance(smtp.get("port"), int):
        raise ConfigError(f"{where}: smtp needs host and port")
    if smtp.get("security") not in SECURITY:
        raise ConfigError(f"{where}: smtp.security is one of {', '.join(SECURITY)}")
    if smtp.get("user") and not smtp.get("password"):
        raise ConfigError(f"{where}: smtp.user is set without smtp.password")
    if smtp.get("user") and smtp["security"] == "none":
        raise ConfigError(f"{where}: a login needs smtp.security starttls or ssl")


def sender(cfg):
    """The From line of a mail CFG asks for: its sender, or the server's login."""
    return cfg["sender"] or cfg["smtp"].get("user", "")


def build(subject, sender, recipients, text, page="", attachments=(), message_id=""):
    """The message; ATTACHMENTS: (file name, maintype, subtype, bytes) each. MESSAGE_ID, with
    its <>, for one that may go out twice: the same for both. Without, the server gives one."""
    msg = EmailMessage(policy=_EachAddress())
    msg["Subject"], msg["From"], msg["To"] = subject, sender, ", ".join(recipients)
    if message_id:
        msg["Message-ID"] = message_id
    msg.set_content(text)
    if page:
        msg.add_alternative(page, subtype="html")
    for name, maintype, subtype, data in attachments:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg


class _Lines:
    """The server's lines (FILE, as smtplib reads them), ANSWER bytes of them an answer."""

    def __init__(self, file):
        self.file, self.left = file, ANSWER

    def readline(self, size):
        line = self.file.readline(size)
        self.left -= len(line)
        if self.left < 0:
            raise OSError(f"its answer is longer than {ANSWER} bytes")
        return line

    def close(self):
        self.file.close()


class _Bounded:
    """smtplib's client, but a server that never ends its answer ("250-" for ever) is one that
    failed (SMTPServerDisconnected), not one that is read until the memory is full."""

    def getreply(self):
        if self.file is None:
            self.file = _Lines(self.sock.makefile("rb"))
        self.file.left = ANSWER
        return super().getreply()


class _Smtp(_Bounded, smtplib.SMTP):
    pass


class _SmtpSsl(_Bounded, smtplib.SMTP_SSL):
    pass


def _said_no(error):
    """Whether ERROR of smtplib's send_message is the server's own no: not one it cut short, nor
    an answer that says nothing (one without a code, a line without an end)."""
    no = (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError,
          smtplib.SMTPNotSupportedError)  # fmt: skip
    return isinstance(error, no) and getattr(error, "smtp_code", 0) >= 0


def send(smtp, msg, smtp_class=None):
    context = ssl.create_default_context()
    if smtp["security"] == "ssl":
        server = (smtp_class or _SmtpSsl)(smtp["host"], smtp["port"], timeout=TIMEOUT, context=context)
    else:
        server = (smtp_class or _Smtp)(smtp["host"], smtp["port"], timeout=TIMEOUT)
    refused = silent = None
    try:
        with server:
            if smtp["security"] == "starttls":
                server.starttls(context=context)
            if smtp["user"]:
                server.login(smtp["user"], smtp["password"])
            server.ehlo_or_helo_if_needed()  # as send_message would: until here no mail went
            try:
                refused = server.send_message(msg)
            except OSError as e:
                if _said_no(e):
                    raise
                silent = e
    except OSError:
        # The goodbye that fails after the message says nothing of the message.
        if refused is None and silent is None:
            raise
    if silent is not None:
        raise Unknown(silent) from silent
    return refused
