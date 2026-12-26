"""actions: what the cluster's rules did to each person lately, kept for that person.

    ledger = Ledger(path, textfile, days)
    ledger.add(login, [(rule, key), ...], now)   the actions one notice is of (Slack.dm)
    ledger.publish(now)                          the window's counts again, for Prometheus

A rule that acts on a person (a job cancelled, a program ended, new logins refused,
files removed) tells them in a notice (cluster_tools.notices). A notice is a message
they may miss or never get: not linked to Slack, Slack away, a cluster that tells no
one and keeps the administrators' record alone. The ledger keeps every action a notice
is of, however its delivery went, for the person to see where they work: `usage
actions`, and the lines a login prints of it (roles/cluster_tools). It is their own
record, never a delivery: no measure waits on it (a removal waits for a notice that
reached its person, cluster_tools.notices).

An action is a rule (cluster_tools.rules RULES, by id) and the key of the notice, the
one thing it is about. A notice tried again (nobody got it yet) is the same action
while its key comes back within notices.CLEARED seconds of the last try, the time after
which notices count a state cleared; the same key later is a new action (a state that
cleared and came back). An action is kept `days` days from its first time.

The textfile holds, for each person and rule with an action in the window:
    cluster_rule_actions{user, rule}               how many
    cluster_rule_action_last_seconds{user, rule}   when the last one was first recorded
    cluster_rule_actions_window_seconds            the window: `days` in seconds
rewritten at each add and each publish (every run of the producer), so the counts
follow the window without a new action and a textfile directory emptied by a boot fills
again. The ledger is root's alone (mode 0600): the counts are all it shows. A ledger that
cannot be read, and a ledger or textfile that cannot be written, are the caller's to say,
never a notice not sent.
Python 3.9 or newer, standard library only.
"""

import json
import os

from . import files, notices, prom

SCHEMA = 1
COUNT = "cluster_rule_actions"
LAST = "cluster_rule_action_last_seconds"
WINDOW = "cluster_rule_actions_window_seconds"


class Ledger:
    def __init__(self, path, textfile, days):
        self.path, self.textfile, self.window = path, textfile, int(days) * 86400

    def add(self, login, events, now):
        """The actions of one notice to LOGIN: EVENTS, (rule, key) each, at NOW."""
        with self._held():
            people = self._load()
            mine = people.setdefault(login, [])
            for rule, key in events:
                key = str(key)
                same = [a for a in mine if a["rule"] == rule and a["key"] == key
                        and a["last"] >= now - notices.CLEARED]  # fmt: skip
                if same:
                    same[-1]["last"] = int(now)
                else:
                    mine.append({"rule": rule, "key": key, "t": int(now), "last": int(now)})
            self._save(people, now)

    def publish(self, now):
        """The ledger without what left the window, and its counts written again."""
        with self._held():
            self._save(self._load(), now)

    def _held(self):
        """The ledger to this process alone (files.alone), in a directory open to nobody else:
        made here, for the lock, the first file in it, makes one with the default mode."""
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), mode=0o700, exist_ok=True)
        return files.alone(self.path, "actions", files.COUNT_WAIT)

    def _load(self):
        """{login: [action]}; none for a missing ledger, one that is damaged (set aside:
        files.read_state) and a damaged entry. One that cannot be read raises, unwritten."""
        data = files.read_state(self.path, "actions", holding=True)
        if data is None:
            return {}
        people = data.get("people")
        if not isinstance(people, dict):
            files.damaged(self.path, "actions", "people is not an object", "starting afresh", True)
            return {}
        keys = {"rule", "key", "t", "last"}
        return {
            login: [a for a in got if isinstance(a, dict) and keys <= set(a)]
            for login, got in people.items()
            if isinstance(got, list)
        }

    def _save(self, people, now):
        since = now - self.window
        people = {login: kept for login, got in sorted(people.items())
                  if (kept := [a for a in got if a["t"] >= since])}  # fmt: skip
        files.write_atomic(self.path, json.dumps({"schema": SCHEMA, "people": people}), mode=0o600)
        files.write_textfile(self.textfile, textfile(people, self.window))


def textfile(people, window):
    """The counts of PEOPLE ({login: [action]}) for node_exporter."""
    values = {}
    for login, got in people.items():
        for a in got:
            count, last = (
                prom.key(COUNT, user=login, rule=a["rule"]),
                prom.key(LAST, user=login, rule=a["rule"]),
            )
            values[count] = values.get(count, 0) + 1
            values[last] = max(values.get(last, 0), a["t"])
    return f"{WINDOW} {window}\n" + prom.render(values)


def ledger_of(cfg):
    """The ledger CFG names (actions_file, actions_textfile, actions_days), or None."""
    if not cfg.get("actions_file") or not cfg.get("actions_textfile"):
        return None
    return Ledger(cfg["actions_file"], cfg["actions_textfile"], cfg.get("actions_days", 7))
