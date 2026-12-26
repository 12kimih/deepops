"""ldap_replication: whether this directory server holds what each other one does.

    ldap-replication CONFIG.json

With more than one directory server each takes changes and reads the others' (roles/
ldap_server, multi-provider syncrepl), and nothing shows when one stops: its people log
in with the passwords of that moment. A timer runs this on each server. It reads the
place each server says it is at (contextCSN, one stamp for every server that ever wrote)
here and from each peer over StartTLS as the replicator, and writes for node_exporter

    ldap_replication_in_step{peer}   1 when the two hold the same changes, 0 when not or
                                     when the peer does not answer
    ldap_replication_peer_answers{peer}   1 when the peer answered, 0 when not
    ldap_replication_last_success_timestamp_seconds   when this last ran whole

The peers are asked at once: in turn, each that is off held up the news of the others.
A change on its way makes one run differ, so the alert waits. Changes nothing. Runs as
root (ldapi, SASL EXTERNAL). Python 3.9 or newer, standard library only.
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, proc
from .files import write_textfile
from .prom import key, render

CONFIG_KEYS = {
    "uri": str, "suffix": str, "peers": list, "bind_dn": str, "password_file": str, "ca_file": str, "textfile": str
}  # fmt: skip
TIMEOUT = 20  # seconds for one server's answer


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS)
    problems = [f"{name} is not set" for name in CONFIG_KEYS if not cfg[name]]
    if problems:
        raise config.ConfigError(f"{path}: {'; '.join(problems)}")
    return cfg


def places(text):
    """The contextCSN values of an ldapsearch answer, as a set."""
    return {
        line.split(":", 1)[1].strip() for line in text.splitlines() if line.lower().startswith("contextcsn:")
    }


def asked(cfg, peer=None):
    """(the place of this server, or of PEER, None without an answer; why there is none)."""
    argv = ["ldapsearch", "-LLL", "-o", "ldif-wrap=no", "-s", "base", "-b", cfg["suffix"]]
    if peer is None:
        argv += ["-Q", "-Y", "EXTERNAL", "-H", cfg["uri"]]
    else:
        argv += ["-x", "-ZZ", "-o", f"tls_cacert={cfg['ca_file']}", "-o", f"nettimeout={TIMEOUT}",
                 "-D", cfg["bind_dn"], "-y", cfg["password_file"], "-H", f"ldap://{peer}"]  # fmt: skip
    rc, out, err = proc.outcome([*argv, "contextCSN"], timeout=TIMEOUT)
    return (None, err or rc) if rc else (places(out), "")


def say(server, why):
    if why:
        print(f"ldap-replication: {server}: {why}", file=sys.stderr)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[0])
    except config.ConfigError as e:
        print(f"ldap-replication: {e}", file=sys.stderr)
        return 2
    mine, why = asked(cfg)
    say("this server", why)
    if mine is None:
        return 1  # slapd's own unit says it is down; the stale time says the rest
    values = {}
    with ThreadPoolExecutor(len(cfg["peers"])) as pool:
        answers = list(pool.map(lambda peer: asked(cfg, peer), cfg["peers"]))
    for peer, (theirs, why) in zip(cfg["peers"], answers):
        say(peer, why)
        values[key("ldap_replication_in_step", peer=peer)] = int(bool(mine) and theirs == mine)
        values[key("ldap_replication_peer_answers", peer=peer)] = int(theirs is not None)
    values[key("ldap_replication_last_success_timestamp_seconds")] = int(time.time())
    write_textfile(cfg["textfile"], render(values))
    return 0


if __name__ == "__main__":
    sys.exit(main())
