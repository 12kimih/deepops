"""Which failover host runs the cluster's one-host services now (the primary): a lease
in the database every failover host keeps a copy of (roles/galera), so the hosts agree
through the database's own quorum and no other service.

    failover-lease run CONFIG     the host's daemon (roles/failover_lease)
    failover-lease status CONFIG  who holds the lease, and for how long yet

Each host records that it is alive (hosts: its place in the failover order, when last
seen) and holds the lease while no host before it in the order is alive: the first live
host holds it, one that returns takes it back from those after it, and a host the
database's quorum leaves out cannot write, so it cannot renew. Every time is the
database's (NOW(3)), so the hosts' clocks do not matter.

Holding the lease starts the systemd target the one-host services are part of; losing it,
or not renewing it in time, stops the target before the lease runs out: a host that
renewed last at T stops at T + what was left of the lease - MARGIN intervals (its own
monotonic clock), and the next host takes it only after it ran out in the database, so no
two hosts run the services at once. Nothing may hold the daemon up past that moment: a
statement gets no more time than is left until then, and the start of the target is not
waited for. Stopping the daemon gives the lease up and stops them.
"""

import argparse
import json
import signal
import sys
import time

from . import files, mariadb, proc
from .exits import OK, UNKNOWN

HOSTS = "hosts"
LEASE = "lease"
# Intervals a holder stops its services before its lease runs out: stopping them takes time.
MARGIN = 2
# How often the metrics are written while nothing changes (seconds).
PUBLISH_EVERY = 60
SCHEMA = (
    f"CREATE TABLE IF NOT EXISTS {HOSTS} (name VARCHAR(255) PRIMARY KEY, place INT NOT NULL,"
    " seen DATETIME(3) NOT NULL) ENGINE=InnoDB",
    f"CREATE TABLE IF NOT EXISTS {LEASE} (id TINYINT PRIMARY KEY, holder VARCHAR(255) NOT NULL,"
    " until DATETIME(3) NOT NULL) ENGINE=InnoDB",
    f"INSERT IGNORE INTO {LEASE} VALUES (1, '', NOW(3))",
)


def step_sql(host, place, ttl):
    """One round's statements: HOST (at PLACE in the order) is alive; gives the lease up
    while a host before it is alive, else renews or takes it when it ran out; then the
    holder and the milliseconds the lease has left. Each statement commits on its own; a
    take two hosts race for commits on one of them (Galera certifies the row)."""
    me = mariadb.hexed(host)
    before = f"EXISTS (SELECT 1 FROM {HOSTS} WHERE place < {int(place)} AND seen > NOW(3) - INTERVAL {int(ttl)} SECOND)"
    return "; ".join(
        (
            f"REPLACE INTO {HOSTS} VALUES ({me}, {int(place)}, NOW(3))",
            f"UPDATE {LEASE} SET holder = '', until = NOW(3) WHERE id = 1 AND holder = {me} AND {before}",
            f"UPDATE {LEASE} SET holder = {me}, until = NOW(3) + INTERVAL {int(ttl)} SECOND"
            f" WHERE id = 1 AND (holder = {me} OR until <= NOW(3)) AND NOT {before}",
            HELD,
        )
    )


# The holder (hex) and the milliseconds its lease has left.
HELD = f"SELECT HEX(holder), GREATEST(TIMESTAMPDIFF(MICROSECOND, NOW(3), until), 0) DIV 1000 FROM {LEASE} WHERE id = 1"


def read(rows):
    """(holder, seconds left) from HELD's row, the last of ROWS."""
    holder, left = rows[-1]
    return bytes.fromhex(holder).decode(), int(left) / 1000


class Lease:
    """One host's view: whether it may run the services now. SQL(statement, seconds) runs
    it and returns its rows (mariadb.run of the lease's database), or fails once SECONDS
    have passed; CLOCK is monotonic."""

    def __init__(self, cfg, sql, clock=time.monotonic):
        self.cfg, self.sql, self.clock = cfg, sql, clock
        self.deadline = 0.0  # this host runs the services until then (CLOCK)
        self.held = False  # whether the database named a holder, this host or another, last round

    def step(self):
        """One round: True while this host holds the lease with time to stop before it
        runs out. A database that does not answer keeps what was held until then, and is
        waited for no longer (a second at least)."""
        cfg = self.cfg
        asked = self.clock()
        patience = min(max(self.deadline - asked, 1), mariadb.TIMEOUT) if self.holding() else mariadb.TIMEOUT
        try:
            holder, left = read(self.sql(step_sql(cfg["host"], cfg["place"], cfg["ttl"]), patience))
        except (mariadb.Error, ValueError, IndexError):
            self.held = False
            return self.holding()
        self.held = bool(holder) and left > 0
        margin = MARGIN * cfg["interval"]
        self.deadline = asked + left - margin if holder == cfg["host"] and left > margin else 0.0
        return self.holding()

    def holding(self):
        return self.clock() < self.deadline

    def give_up(self):
        me = mariadb.hexed(self.cfg["host"])
        self.deadline = 0.0
        self.sql(
            f"UPDATE {LEASE} SET holder = '', until = NOW(3) WHERE id = 1 AND holder = {me}", mariadb.TIMEOUT
        )


def systemctl(verb, target):
    """VERB (start or stop) TARGET. A stop is waited for: the lease is given up only once
    the services are gone. A start is only asked for, since the lease is renewed
    meanwhile, however long the services take; a stop replaces a start still going on."""
    wait = [] if verb == "stop" else ["--no-block"]
    proc.run(["systemctl", *wait, verb, target], timeout=600)


def publish(cfg, holding, seen):
    """deepops_failover_primary 1 on the host that runs the one-host services, 0 on the
    others, and when this host last saw one hold the lease (SEEN, 0: never), for node_exporter's
    textfile collector: the alerts on what those services do hold off on a host that is not
    the primary, so where none is they are all quiet, and this says it (FailoverLeaseStale).
    A file that cannot be written is said and never ends the services."""
    path = cfg.get("textfile")
    if not path:
        return
    try:
        files.write_textfile(
            path,
            "# HELP deepops_failover_primary Whether this host runs the cluster's one-host services.\n"
            "# TYPE deepops_failover_primary gauge\n"
            f"deepops_failover_primary {int(holding)}\n"
            "# HELP deepops_failover_lease_last_success_timestamp_seconds When this host last saw a host hold"
            " the lease on the one-host services.\n"
            "# TYPE deepops_failover_lease_last_success_timestamp_seconds gauge\n"
            f"deepops_failover_lease_last_success_timestamp_seconds {int(seen)}\n",
        )
    except OSError as e:
        print(f"failover-lease: {path}: {e}", file=sys.stderr)


def run(cfg, sql, apply=systemctl, sleep=time.sleep, rounds=None, now=time.time):
    """The daemon: a round each interval; the target follows the lease. ROUNDS: how many
    (None: until stopped)."""
    lease, running = Lease(cfg, sql), None
    seen = said = 0
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    try:
        while not stopping and rounds != 0:
            holding = lease.step()
            seen = now() if lease.held else seen
            if holding != running:
                running = running or holding  # a start that fails is stopped below
                apply("start" if holding else "stop", cfg["target"])
                running, said = holding, 0
            if now() - said >= PUBLISH_EVERY:
                publish(cfg, holding, seen)
                said = now()
            if rounds is not None:
                rounds -= 1
            sleep(cfg["interval"])
    finally:
        if running:
            with_lease = lease.holding()
            lease.deadline = 0.0
            apply("stop", cfg["target"])
            publish(cfg, False, seen)
            if with_lease:
                try:
                    lease.give_up()
                except mariadb.Error:
                    pass  # it runs out by itself


def load(path):
    with open(path) as f:
        cfg = json.load(f)
    for key in ("host", "place", "ttl", "interval", "target", "database", "socket"):
        if key not in cfg:
            raise SystemExit(f"{path}: no {key}")
    for key in ("place", "ttl", "interval"):
        cfg[key] = int(cfg[key])
    if cfg["ttl"] < (MARGIN + 2) * cfg["interval"]:
        raise SystemExit(f"{path}: ttl must be {MARGIN + 2} intervals or more")
    return cfg


def main(argv=None):
    parser = argparse.ArgumentParser(prog="failover-lease", description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("run", "status"))
    parser.add_argument("config")
    args = parser.parse_args(argv)
    cfg = load(args.config)

    def sql(statement, seconds=mariadb.TIMEOUT):
        return mariadb.run(cfg["database"], cfg["socket"], statement, seconds)

    if args.action == "run":
        # A daemon that was killed left the services running, on a lease that runs out;
        # and a database that does not answer ends this one at its first statement.
        systemctl("stop", cfg["target"])
        for statement in SCHEMA:
            sql(statement)
        run(cfg, sql)
        return OK
    try:
        holder, left = read(sql(HELD))
    except mariadb.Error as e:
        print(e, file=sys.stderr)
        return UNKNOWN
    print(f"{holder}, {left:.0f} s left" if holder and left else "nobody")
    return OK


if __name__ == "__main__":
    sys.exit(main())
