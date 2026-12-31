"""shadow_mirror: a password changed on the account source is the directory's at once.

    directory-shadow-mirror CONFIG.json

While people's passwords come from the directory server's own /etc/shadow
(ldap_server_password_source: shadow), this alone copies each hash into the directory: a
deploy runs it, and a path unit whenever the file changes, so whoever asks the directory
(Grafana, the hosts that read it) takes the new password at once. Each login of the config
(the people whose password is the source's) that the file and the directory both hold gets
the file's hash, none where it is locked there; the others (one whose local copy was
retired, playbooks/utilities/retire-local-accounts.yml) keep what the directory has.

The directory takes any password root writes for a new one its owner has to change at the
next login (its policy's must-change). These are the people's own, so that mark goes right
after each: reset_mark names the attribute it is.

Hashes go to ldapmodify on its standard input and are never printed or an argument.
Runs as root on the directory server (ldapi, SASL EXTERNAL). Python 3.9 or newer,
standard library only.
"""

import base64
import sys
from pathlib import Path

from . import config, proc

CONFIG_KEYS = {"uri": str, "suffix": str, "logins": list}
CONFIG_OPTIONAL = {"reset_mark": str}
SHADOW = Path("/etc/shadow")
TIMEOUT = 60  # seconds for one LDAP command over the local socket


def ldap_password(hash_):
    """The userPassword of a shadow(5) password field: its crypt(3) hash as {CRYPT}, None
    for one no bind can verify (locked !, disabled *, empty)."""
    return f"{{CRYPT}}{hash_}" if isinstance(hash_, str) and hash_.startswith("$") else None


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    problems = [f"{name} is not set" for name in ("uri", "suffix") if not cfg[name]]
    problems += [f"not a login: {n!r}" for n in cfg["logins"]
                 if not isinstance(n, str) or not n or set(n) & set(" ,=+\"\\<>;#\n:")]  # fmt: skip
    if problems:
        raise config.ConfigError(f"{path}: {'; '.join(problems)}")
    return cfg


def shadow_passwords(text):
    """{login: userPassword or None} of shadow(5)'s TEXT."""
    rows = (line.split(":") for line in text.splitlines() if ":" in line)
    return {row[0]: ldap_password(row[1]) for row in rows}


def directory_passwords(ldif):
    """{login: [userPassword, ...]} of the people in LDIF (unwrapped, uid and userPassword)."""
    out, login, values = {}, None, []
    for line in [*ldif.splitlines(), ""]:
        name, _, value = line.partition(":")
        if value.startswith(":"):
            value = base64.b64decode(value[1:]).decode(errors="replace")
        if not line:
            if login:
                out[login] = values
            login, values = None, []
        elif name.lower() == "uid":
            login = value.strip()
        elif name.lower() == "userpassword":
            values.append(value.strip())
    return out


def changes(logins, source, have):
    """[(login, its userPassword or None)] of LOGINS whose password in the directory (HAVE)
    is not the SOURCE's; one either of them lacks is left as it is."""
    return [
        (login, source[login])
        for login in sorted(logins)
        if login in source and login in have and have[login] != ([source[login]] if source[login] else [])
    ]


def ldif(todo, suffix, mark=""):
    """The ldapmodify input of TODO (changes()); a replace with no value removes it. MARK is
    the attribute that asks for a new password (reset_mark; "" for none)."""
    out = []
    for login, password in todo:
        out += [f"dn: uid={login},ou=people,{suffix}", "changetype: modify", "replace: userPassword"]
        if password:
            out.append(f"userPassword:: {base64.b64encode(password.encode()).decode()}")
        out += ["-", ""]
        if password and mark:  # a change of its own: the server sets it with the password's
            out += [f"dn: uid={login},ou=people,{suffix}", "changetype: modify", f"replace: {mark}", "-", ""]
    return "\n".join(out)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[0])
    except config.ConfigError as e:
        print(f"directory-shadow-mirror: {e}", file=sys.stderr)
        return 2
    common = ["-Q", "-Y", "EXTERNAL", "-H", cfg["uri"]]
    asked = "ldapsearch"  # what failed, where the error itself does not say (a program not there)
    try:
        found = proc.run(
            [asked, "-LLL", "-o", "ldif-wrap=no", *common, "-s", "one",
             "-b", f"ou=people,{cfg['suffix']}", "(uid=*)", "uid", "userPassword"],
            timeout=TIMEOUT, capture_output=True, text=True,
        ).stdout  # fmt: skip
        asked = SHADOW
        todo = changes(cfg["logins"], shadow_passwords(SHADOW.read_text()), directory_passwords(found))
        if todo:
            asked = "ldapmodify"
            proc.run([asked, *common], timeout=TIMEOUT, capture_output=True, text=True,
                     input=ldif(todo, cfg["suffix"], cfg.get("reset_mark", "")))  # fmt: skip
    except (proc.CalledProcessError, proc.TimeoutExpired, OSError) as e:
        # Its command line holds no hash; its input and output might.
        why = f"exit {e.returncode}" if isinstance(e, proc.CalledProcessError) else type(e).__name__
        print(f"directory-shadow-mirror: {asked}: {why}", file=sys.stderr)
        return 1
    for login, password in todo:
        print(f"{login}: {'the password set' if password else 'no password'} in the directory")
    return 0


if __name__ == "__main__":
    sys.exit(main())
