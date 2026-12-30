#!/usr/bin/env python3
"""Put a renewed certificate and its key into the site configs, the key vaulted.

The issuer's files go in as they come: the certificates in any order, the root among
them or not. This finds the one the key belongs to, puts its issuers behind it in order
without the root (clients have their own), and holds the pair to what a server needs: it is
valid today, ends later than the one it replaces, and the chain has no gap. Nothing is
written unless every place takes it, and no key is ever shown.

Usage (from the deepops directory):
  uv run scripts/deepops/vault_certificate.py issued.pem issued.key \
    --into config/files/tls/fullchain.pem config/files/tls/privkey.pem \
    --into ../other-cluster/config/files/tls/fullchain.pem ../other-cluster/config/files/tls/privkey.pem
--into names a place's chain and its key; the key is vaulted with the password of the
config it is in (the nearest directory above it holding .vault-pass). A key with a
passphrase: --passphrase FILE, the file it came in. Then commit each config and deploy
what installs the certificate (web_gateway_tls_cert_src: playbooks/slurm-cluster/web-gateway.yml).
"""

import datetime
import sys
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import vault_set  # noqa: E402


def public(key):
    return key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )  # fmt: skip


def issued_by(cert, issuer):
    try:
        cert.verify_directly_issued_by(issuer)
    except (ValueError, TypeError, InvalidSignature):
        return False
    return True


def chain(certs, key):
    """The certificate of CERTS that KEY belongs to, then its issuers, without the root;
    exits where there is none, or an issuer is missing."""
    own = [c for c in certs if public(c.public_key()) == public(key.public_key())]
    if not own:
        sys.exit("the key belongs to none of the certificates; nothing written")
    found = own[:1]
    while not issued_by(found[-1], found[-1]):
        more = [c for c in certs if c not in found and issued_by(found[-1], c)]
        if not more:
            break
        found.append(more[0])
    if len(found) > 1 and issued_by(found[-1], found[-1]):
        found.pop()
    if len(found) == 1 and not issued_by(own[0], own[0]) and not any(issued_by(own[0], c) for c in certs):
        sys.exit(f"no certificate of its issuer, {own[0].issuer.rfc4514_string()}; nothing written")
    return found


def read_key(path, passphrase=None):
    try:
        return serialization.load_pem_private_key(path.read_bytes(), passphrase)
    except (ValueError, TypeError) as e:  # neither names the key
        sys.exit(f"{path}: not a key that opens ({type(e).__name__}); nothing written")


def held(leaf, now):
    if not leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc:
        sys.exit(
            f"valid from {leaf.not_valid_before_utc:%F} to {leaf.not_valid_after_utc:%F}, not today; nothing written"
        )
    return leaf


def newer(leaf, path):
    """LEAF, unless the chain at PATH ends as late; exits then."""
    if path.exists():
        old = x509.load_pem_x509_certificates(path.read_bytes())[0]
        if old.not_valid_after_utc >= leaf.not_valid_after_utc:
            sys.exit(f"{path} ends {old.not_valid_after_utc:%F}, no earlier than this one; nothing written")
    return leaf


def main(argv, now=None):
    parser = cli.parser(__doc__)
    parser.add_argument("certificates", type=Path, help="PEM, the issuers' too")
    parser.add_argument("key", type=Path, help="PEM")
    parser.add_argument("--passphrase", type=Path, metavar="FILE", help="the key's passphrase")
    parser.add_argument(
        "--into", type=Path, nargs=2, action="append", required=True, metavar=("CHAIN", "KEY"),
        help="where a config keeps the two; may be given again",
    )  # fmt: skip
    args = parser.parse_args(argv)
    passphrase = args.passphrase.read_bytes().strip() if args.passphrase else None
    key = read_key(args.key, passphrase)
    certs = chain(x509.load_pem_x509_certificates(args.certificates.read_bytes()), key)
    leaf = held(certs[0], now or datetime.datetime.now(datetime.UTC))
    pem = b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certs)
    plain = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    # Every place is checked, and its key vaulted, before any is written: all or none.
    places = [
        (newer(leaf, c) and c, k, vault_set.vault(plain, vault_set.vault_pass(k))) for c, k in args.into
    ]
    for chain_path, key_path, vaulted in places:
        for path, content in ((chain_path, pem), (key_path, vaulted)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        print(f"{chain_path}, {key_path}: written, the key vaulted")
    print(
        f"{leaf.subject.rfc4514_string()}, until {leaf.not_valid_after_utc:%F %R} UTC, {len(certs)} in the chain"
    )


if __name__ == "__main__":
    main(sys.argv[1:])
