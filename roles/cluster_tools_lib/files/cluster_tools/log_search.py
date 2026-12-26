"""log_search: how much waits in rsyslog's queue to the log search, for Prometheus.

    log-search-queue TEXTFILE QUEUE MAX_BYTES

VictoriaLogs (roles/log_search) is fed through a queue of its own, which spills to disk
while VictoriaLogs is away: rsyslog's files QUEUE.00000001, QUEUE.00000002... (QUEUE a
path) in its work directory, MAX_BYTES at most together. Past that rsyslog drops each new
line from the search (never from the files) and says so nowhere. This writes, through
write_atomic:

    log_search_queue_bytes       what the queue holds on disk
    log_search_queue_max_bytes   MAX_BYTES

Python 3.9 or newer, standard library only.
"""

import glob
import os
import sys

from .cli import run_main
from .exits import CANNOT_RUN
from .files import matching, write_atomic
from .prom import key, render


def queued(queue):
    """The bytes of QUEUE's files; one rsyslog has just worked off is gone, and counts
    none. Its .qi file, the queue's own state, is no line. A work directory that cannot be
    read is an OSError, never a queue that holds nothing."""
    total = 0
    for path in matching(glob.escape(queue) + ".[0-9]*"):
        try:
            total += os.stat(path).st_size
        except FileNotFoundError:
            pass
    return total


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3 or not argv[2].isdecimal() or int(argv[2]) == 0:
        print("usage: log-search-queue TEXTFILE QUEUE MAX_BYTES", file=sys.stderr)
        return CANNOT_RUN

    def body():
        values = {
            key("log_search_queue_bytes"): queued(argv[1]),
            key("log_search_queue_max_bytes"): int(argv[2]),
        }
        write_atomic(argv[0], render(values))

    return run_main("log-search-queue", body)


if __name__ == "__main__":
    sys.exit(main())
