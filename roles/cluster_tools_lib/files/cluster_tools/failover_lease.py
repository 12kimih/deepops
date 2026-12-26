"""Which failover host runs the cluster's one-host services now (the primary): a lease
in the database every failover host keeps a copy of (roles/galera), so the hosts agree
through the database's own quorum and no other service.

    failover-lease run CONFIG     the host's daemon (roles/failover_lease)
    failover-lease end CONFIG     the services ended here and said so (after a daemon that
                                  was killed: its unit's ExecStopPost)
    failover-lease status CONFIG  who holds the lease, and for how long yet

Each host records that it is alive (hosts: its place in the failover order, when last
seen) and holds the lease while no host before it in the order is alive: the first live
host holds it, one that returns takes it back from those after it, and a host the
database's quorum leaves out cannot write, so it cannot renew. Every time is the
database's (NOW(3)), so the hosts' clocks do not matter.

Holding the lease starts the systemd target the one-host services are part of; losing it,
or not renewing it in time, stops the target before the lease runs out: a host that
renewed last at T stops at T + what was left of the lease - MARGIN intervals (its own
monotonic clock), and the next host takes it only after it ran out in the database. Nothing
may hold the daemon up past that moment: a statement and the start of the target get no more
time than is left until then, and the services' own start is not waited for. Stopping the
daemon stops them and gives the lease up.

That the lease is another's does not say that the services are gone: they take their time to
stop. So the host that starts them writes that down first (running), and takes it away once it
saw every one of them ended. The next holder waits for that, and for no longer than END_SECONDS
past the lease: within those the services of a host that was cut off have ended, by SIGKILL
where they did not end by themselves (end), so no two hosts run them at once. A host that lost
its power says nothing either, so its services start elsewhere that much later.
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
RUNNING = "running"
# Intervals a holder stops its services before its lease runs out: stopping them takes time.
MARGIN = 2
# How long the services get to end: by themselves, and then killed (seconds). STEP_SECONDS is for
# each of systemd's own answers on the way.
STOP_SECONDS, KILLED_SECONDS, STEP_SECONDS = 30, 10, 5
# After the end of a lease the services of the host that held it are gone, however it lost it:
# all of end(), begun up to a second and an interval after the moment it was due (step, run),
# which MARGIN covers.
END_SECONDS = 60
# How often the metrics are written while nothing changes (seconds).
PUBLISH_EVERY = 60
SCHEMA = (
    f"CREATE TABLE IF NOT EXISTS {HOSTS} (name VARCHAR(255) PRIMARY KEY, place INT NOT NULL,"
    " seen DATETIME(3) NOT NULL) ENGINE=InnoDB",
    f"CREATE TABLE IF NOT EXISTS {LEASE} (id TINYINT PRIMARY KEY, holder VARCHAR(255) NOT NULL,"
    " until DATETIME(3) NOT NULL) ENGINE=InnoDB",
    f"INSERT IGNORE INTO {LEASE} VALUES (1, '', NOW(3))",
    # The host whose services may be running, and until when at the longest.
    f"CREATE TABLE IF NOT EXISTS {RUNNING} (id TINYINT PRIMARY KEY, host VARCHAR(255) NOT NULL,"
    " until DATETIME(3) NOT NULL) ENGINE=InnoDB",
    f"INSERT IGNORE INTO {RUNNING} VALUES (1, '', NOW(3))",
)


def step_sql(host, place, ttl):
    """One round's statements: HOST (at PLACE in the order) is alive; gives the lease up
    while a host before it is alive, else renews or takes it when it ran out; writes down,
    while it holds it, that its services may be running, once no other host's are; then
    HELD. Each statement commits on its own; a
    take two hosts race for commits on one of them (Galera certifies the row)."""
    me = mariadb.hexed(host)
    before = f"EXISTS (SELECT 1 FROM {HOSTS} WHERE place < {int(place)} AND seen > NOW(3) - INTERVAL {int(ttl)} SECOND)"
    return "; ".join(
        (
            f"REPLACE INTO {HOSTS} VALUES ({me}, {int(place)}, NOW(3))",
            f"UPDATE {LEASE} SET holder = '', until = NOW(3) WHERE id = 1 AND holder = {me} AND {before}",
            f"UPDATE {LEASE} SET holder = {me}, until = NOW(3) + INTERVAL {int(ttl)} SECOND"
            f" WHERE id = 1 AND (holder = {me} OR until <= NOW(3)) AND NOT {before}",
            f"UPDATE {RUNNING} SET host = {me}, until = NOW(3) + INTERVAL {int(ttl) + END_SECONDS} SECOND"
            f" WHERE id = 1 AND (host IN ('', {me}) OR until <= NOW(3))"
            f" AND EXISTS (SELECT 1 FROM {LEASE} WHERE id = 1 AND holder = {me} AND until > NOW(3))",
            HELD,
        )
    )


def ended_sql(host):
    """The statement that HOST's services are gone."""
    return f"UPDATE {RUNNING} SET host = '', until = NOW(3) WHERE id = 1 AND host = {mariadb.hexed(host)}"


# The holder (hex), the milliseconds its lease has left, and the host whose services may be
# running (hex).
HELD = (
    f"SELECT HEX(holder), GREATEST(TIMESTAMPDIFF(MICROSECOND, NOW(3), {LEASE}.until), 0) DIV 1000, HEX(host)"
    f" FROM {LEASE} JOIN {RUNNING} USING (id) WHERE id = 1"
)


def read(rows):
    """(holder, seconds left, the host whose services may be running) from HELD's row, the
    last of ROWS."""
    holder, left, running = rows[-1]
    return bytes.fromhex(holder).decode(), int(left) / 1000, bytes.fromhex(running).decode()


def say(why):
    print(f"failover-lease: {why}", file=sys.stderr, flush=True)


class Lease:
    """One host's view: whether it may run the services now. SQL(statement, seconds) runs
    it and returns its rows (mariadb.run of the lease's database), or fails once SECONDS
    have passed; CLOCK is monotonic."""

    def __init__(self, cfg, sql, clock=time.monotonic):
        self.cfg, self.sql, self.clock = cfg, sql, clock
        self.deadline = 0.0  # this host runs the services until then (CLOCK)
        self.held = False  # whether the database named a holder, this host or another, last round
        self.silent = False  # whether the database gave no answer last round
        self.waits_for = ""  # the host whose services must end before this one's start

    def step(self):
        """One round: True while this host holds the lease with time to stop before it
        runs out. A database that does not answer keeps what was held until then, and is
        waited for no longer (a second at least). A lease this host holds while another's
        services may still be running is kept, and nothing is started."""
        cfg = self.cfg
        asked = self.clock()
        patience = min(max(self.deadline - asked, 1), mariadb.TIMEOUT) if self.holding() else mariadb.TIMEOUT
        try:
            holder, left, running = read(self.sql(step_sql(cfg["host"], cfg["place"], cfg["ttl"]), patience))
        except (mariadb.Error, ValueError, IndexError) as e:
            self.held = False
            if not self.silent:
                say(f"the database gives no answer: {e}")
            self.silent = True
            return self.holding()
        if self.silent:
            say("the database answers again")
        self.silent = False
        self.held = bool(holder) and left > 0
        margin = MARGIN * cfg["interval"]
        mine = holder == cfg["host"]
        waits = mine and running != cfg["host"]
        if waits and running not in ("", self.waits_for):
            say(f"holds the lease, and waits until the services of {running} have ended")
        self.waits_for = running if waits else ""
        self.deadline = asked + left - margin if mine and not waits and left > margin else 0.0
        return self.holding()

    def holding(self):
        return self.clock() < self.deadline

    def ended(self):
        """Told to the other hosts: the services here are gone. Unsaid, they wait END_SECONDS."""
        try:
            self.sql(ended_sql(self.cfg["host"]), STEP_SECONDS)
        except mariadb.Error as e:
            say(f"the other hosts were not told that the services ended here: {e}")

    def give_up(self):
        me = mariadb.hexed(self.cfg["host"])
        self.deadline = 0.0
        self.sql(
            f"UPDATE {LEASE} SET holder = '', until = NOW(3) WHERE id = 1 AND holder = {me}", mariadb.TIMEOUT
        )


def begin(target, seconds):
    """Ask for the start of TARGET, within SECONDS: what is left of the lease, for a start that
    systemd takes up after it ran beside the services of the next holder. It is only asked
    for, since the lease is renewed meanwhile, however long the services take; a stop
    replaces a start still going on."""
    proc.run(["systemctl", "--no-block", "start", target], timeout=max(seconds, 1))


def end(target):
    """Stop TARGET and what is part of it, and return once all of it is gone, within
    STOP_SECONDS + KILLED_SECONDS and a few STEP_SECONDS; else it raises. Each unit is named:
    systemctl waits for the units it is given alone, and a target is gone at once, its
    services still stopping behind it (systemd 252, 2026-12-26: 0.02 s for a service that took
    6). What does not end by itself is killed."""
    show = ["systemctl", "show", "--property=ConsistsOf", "--value", target]
    units = proc.run(show, timeout=STEP_SECONDS, capture_output=True, text=True).stdout.split()
    try:
        proc.run(["systemctl", "stop", target, *units], timeout=STOP_SECONDS)
    except proc.TimeoutExpired:
        say(f"{target}: not stopped in {STOP_SECONDS} s: killed")
        # One of them that is gone already has nothing to kill, which is no failure.
        proc.run(["systemctl", "kill", "--signal=SIGKILL", *units], timeout=STEP_SECONDS, check=False)
        proc.run(["systemctl", "stop", target, *units], timeout=KILLED_SECONDS)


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
        say(f"{path}: {e}")


def run(cfg, sql, start=begin, stop=end, sleep=time.sleep, rounds=None, now=time.time):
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
                if holding:
                    start(cfg["target"], lease.deadline - lease.clock())
                else:
                    stop(cfg["target"])
                    lease.ended()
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
            stop(cfg["target"])
            lease.ended()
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
    parser.add_argument("action", choices=("run", "end", "status"))
    parser.add_argument("config")
    args = parser.parse_args(argv)
    cfg = load(args.config)

    def sql(statement, seconds=mariadb.TIMEOUT):
        return mariadb.run(cfg["database"], cfg["socket"], statement, seconds)

    if args.action == "end":
        end(cfg["target"])
        Lease(cfg, sql).ended()
        return OK
    if args.action == "run":
        # A daemon that was killed left the services running, on a lease that runs out;
        # and a database that does not answer ends this one at its first statement.
        end(cfg["target"])
        for statement in SCHEMA:
            sql(statement)
        run(cfg, sql)
        return OK
    try:
        holder, left, _ = read(sql(HELD))
    except mariadb.Error as e:
        print(e, file=sys.stderr)
        return UNKNOWN
    print(f"{holder}, {left:.0f} s left" if holder and left else "nobody")
    return OK


if __name__ == "__main__":
    sys.exit(main())
