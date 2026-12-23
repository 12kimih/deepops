"""The exporter toolkit's web configuration (--web.config.file): basic authentication for
Prometheus, Alertmanager and the exporters.

    {"prometheus": password} | exporter_web_config   -> the file's YAML text
    {} | exporter_web_config(tls={"cert_file": .., "key_file": ..})   ... served over TLS

"Passwords are hashed with bcrypt" (the toolkit's web-configuration.md). Each hash's
salt is drawn from the password and the user name (HMAC-SHA256), so the same password
renders the same file and a run changes nothing; the password itself is a random site
secret (roles/site_secrets), so a salt that repeats with it gives nothing away. Cost 10:
"a cost of 10 will take about ~70ms", once per process, the toolkit caching the result.
bcrypt itself, not passlib: passlib 1.7.4's self-test failed on bcrypt 5 (1.9.3 mended its
bcrypt detection), and the filter needs nothing of passlib's beyond bcrypt.
"""

import base64
import hashlib
import hmac

import yaml

COST = 10
_STD = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_BCRYPT = b"./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _salt(user, password):
    raw = hmac.new(str(password).encode(), str(user).encode(), hashlib.sha256).digest()[:16]
    encoded = base64.b64encode(raw).rstrip(b"=").translate(bytes.maketrans(_STD, _BCRYPT))
    return b"$2b$%02d$" % COST + encoded


def bcrypt_hash(password, user):
    import bcrypt

    secret = str(password).encode()
    if not secret or len(secret) > 72:
        raise ValueError("a basic auth password must be 1 to 72 bytes (bcrypt)")
    return bcrypt.hashpw(secret, _salt(user, password)).decode()


def exporter_web_config(users, tls=None):
    # Plain strings: Ansible hands its own string types, which YAML cannot represent.
    out = {}
    if users:
        out["basic_auth_users"] = {str(u): bcrypt_hash(p, u) for u, p in sorted(users.items())}
    if tls:
        out["tls_server_config"] = {str(k): str(v) for k, v in tls.items()}
    return yaml.safe_dump(out)


class FilterModule:
    def filters(self):
        return {"exporter_web_config": exporter_web_config}
