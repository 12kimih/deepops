"""Statements to the host's MariaDB server, through its mariadb client as the process's
own account (unix_socket): no password anywhere. Text a statement carries goes in as hex
(hexed), so no text of it is ever SQL.

    run(database, socket, statement)   -> its rows, each a list of its columns' text
    hexed(text)                        -> UNHEX('...'), TEXT as a literal
"""

from . import proc

TIMEOUT = 30


class Error(Exception):
    """The server did not answer, or refused the statement."""


def run(database, socket, statement, timeout=TIMEOUT):
    argv = ["mariadb", "--batch", "--skip-column-names", f"--socket={socket}", database, "-e", statement]
    try:
        out = proc.run(argv, timeout=timeout, capture_output=True, text=True).stdout
    except (proc.CalledProcessError, proc.TimeoutExpired, OSError) as e:
        raise Error(f"database {database}: {(getattr(e, 'stderr', '') or str(e)).strip()}") from None
    return [line.split("\t") for line in out.splitlines()]


def hexed(text):
    return f"UNHEX('{text.encode().hex()}')"
