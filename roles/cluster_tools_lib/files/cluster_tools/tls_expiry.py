"""tls_expiry: the expiry of every certificate a role declared, as node_exporter metrics.

    tls-expiry DECLARED_DIR TEXTFILE [KEPT]

DECLARED_DIR holds one file per certificate, <service>.json with {"cert": "/path"},
written by roles/tls_expiry for the role that installs that certificate. The path may be
a pattern (glob) where a program names its file itself (nginx's ACME module:
<name>-<hash>.crt): the newest file that matches is the one in use. For each one
the textfile gets <service>_tls_cert_not_after_seconds, the earliest notAfter of the
PEM certificates in the file (Unix time; a chain's intermediate can lapse before its
leaf), <service>_tls_cert_not_before_seconds, that same certificate's notBefore (how long
it lives: one of six days is no deadline a week ahead), and <service>_tls_cert_readable, 1
or 0. An unreadable file, or one with no certificate in it, publishes no expiry: a made-up
one would read as expired. The deadline rules (roles/prometheus rules/deadlines.yml,
tls.yml) read the three names.

Only the CERTIFICATE blocks of a file are decoded, and the validity is read from the
DER itself (RFC 5280 section 4.1), so no program or library beyond Python's own is
needed. The whole textfile is written each run (and KEPT, its copy that roles/
textfile_keep restores at boot): a declaration that went takes its series with it.
Exit 1 when a declaration is malformed, so the deploy that wrote it fails; a missing or
unreadable certificate is a metric, not a failure. Python 3.9 or newer, standard
library only.
"""

import base64
import binascii
import datetime as dt
import glob
import json
import re
import sys
from pathlib import Path

from .files import listed, matching, write_textfile
from .prom import key, render

SERVICE = re.compile(r"[a-z_][a-z0-9_]*")
PEM = re.compile(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", re.S)
UTC_TIME, GENERALIZED_TIME = 0x17, 0x18


def _item(der, pos, end):
    """The DER element at POS of the one that ends at END: (tag, content start, content
    end)."""
    if pos + 2 > end:
        raise ValueError("truncated DER")
    tag, length, pos = der[pos], der[pos + 1], pos + 2
    if length & 0x80:
        n = length & 0x7F
        if not 1 <= n <= 4 or pos + n > end:
            raise ValueError("unsupported DER length")
        length, pos = int.from_bytes(der[pos : pos + n], "big"), pos + n
    if pos + length > end:
        raise ValueError("truncated DER")
    return tag, pos, pos + length


def _time(tag, text):
    """An RFC 5280 Time as Unix seconds: UTCTime YYMMDDHHMMSSZ (YY below 50 is 20YY) or
    GeneralizedTime YYYYMMDDHHMMSSZ."""
    text = text.decode("ascii")
    if tag == UTC_TIME:
        year = int(text[:2])
        text = f"{2000 + year if year < 50 else 1900 + year}{text[2:]}"
    elif tag != GENERALIZED_TIME:
        raise ValueError(f"not a time (tag {tag:#x})")
    when = dt.datetime.strptime(text, "%Y%m%d%H%M%SZ").replace(tzinfo=dt.timezone.utc)
    return int(when.timestamp())


def validity(der):
    """A DER certificate's (notAfter, notBefore), Unix seconds: Certificate, tbsCertificate,
    then past the optional [0] version, serialNumber, signature and issuer to validity."""
    tag, start, whole = _item(der, 0, len(der))
    if tag != 0x30:
        raise ValueError("not a certificate")
    tag, pos, signed = _item(der, start, whole)
    if tag != 0x30:
        raise ValueError("not a certificate")
    tag, _, end = _item(der, pos, signed)
    if tag == 0xA0:  # version
        tag, _, end = _item(der, end, signed)
    for _field in ("signature", "issuer"):  # past serialNumber, then these
        tag, _, end = _item(der, end, signed)
    tag, times, times_end = _item(der, end, signed)
    if tag != 0x30:
        raise ValueError("no validity")
    before_tag, before, before_end = _item(der, times, times_end)
    after_tag, after, after_end = _item(der, before_end, times_end)
    return _time(after_tag, der[after:after_end]), _time(before_tag, der[before:before_end])


def earliest(pem):
    """(notAfter, notBefore) of the certificate in PEM text (bytes) that ends first;
    ValueError when it holds none or one is damaged."""
    blocks = PEM.findall(pem)
    if not blocks:
        raise ValueError("no certificate")
    try:
        return min(validity(base64.b64decode(b"".join(block.split()), validate=True)) for block in blocks)
    except binascii.Error as e:
        raise ValueError(f"not base64: {e}") from None


def declarations(directory):
    """{service: certificate path} from DIRECTORY, and the problems with what is there."""
    out, problems = {}, []
    for path in map(Path, listed(directory, ".json")):
        service = path.stem
        try:
            cert = json.loads(path.read_text()).get("cert")
        except (OSError, ValueError, AttributeError) as e:
            problems.append(f"{path}: {e}")
            continue
        if not SERVICE.fullmatch(service):
            problems.append(f"{path}: {service!r} is not a metric name part")
        elif not isinstance(cert, str) or not cert.startswith("/"):
            problems.append(f"{path}: cert must be an absolute path")
        else:
            out[service] = cert
    return out, problems


def current(cert):
    """The file CERT names: itself, or of a pattern the newest that matches it."""
    if not glob.has_magic(cert):
        return Path(cert)
    found = [Path(p) for p in matching(cert)]
    if not found:
        raise FileNotFoundError(f"no file matches {cert}")
    return max(found, key=lambda p: (p.stat().st_mtime, str(p)))


def collect(declared):
    """{prom key: value} for {service: certificate path}, and why any could not be read."""
    values, unread = {}, []
    for service, cert in sorted(declared.items()):
        try:
            after, before = earliest(current(cert).read_bytes())
            values[key(f"{service}_tls_cert_not_after_seconds")] = after
            values[key(f"{service}_tls_cert_not_before_seconds")] = before
            readable = 1
        except (OSError, ValueError) as e:
            unread.append(f"{service}: {cert}: {e}")
            readable = 0
        values[key(f"{service}_tls_cert_readable")] = readable
    return values, unread


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    declared, problems = declarations(argv[0])
    values, unread = collect(declared)
    write_textfile(argv[1], render(values), argv[2] if len(argv) == 3 else "")
    for line in problems + unread:
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
