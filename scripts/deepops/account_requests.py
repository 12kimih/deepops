#!/usr/bin/env python3
"""Apply the account requests an administrator approved in Slack: the provisioning machine's
side of cluster_bot.account_queue, run by a timer as an account of its own.

    account_requests.py SETTINGS        one round: every request that waits

It asks the bot's host for what waits, checks each request itself, and runs the commands an
administrator would type (scripts/deepops/people.py --apply, people-purge.yml). The bot's
host is trusted with nothing: a request is applied only when

  - it is exactly the form the bot shows (cluster_bot.account_form), its digest the one the
    approval was given to;
  - whoever approved it holds the admin role in this machine's own roster, and is not the
    person the request is about;
  - fewer than `per_day` requests were taken in the last day. More wait and are said.

A request that removes files locks the account at once and keeps the files `hold_days`;
until then it can be stopped in Slack: the files stay, and the account stays locked until an
administrator gives it back. The bot's host is asked once more right before they
go ("removing", which it refuses for a request stopped meanwhile), and the day is this
machine's own record, not what the bot's host says.

SETTINGS is JSON: ask (the command that puts one request to the bot's host: argv, the
request appended as one word), config (the site config's checkout), state (this program's
own record), members ({kind: {hosts, account}}, what each kind of member is given),
hold_days, per_day.

What people.py prints is never passed on: a first password is in it. A failure is reported
by its step, and the whole of it is in the deploy's own records on this machine.
"""

import datetime
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in ("roles/cluster_tools_lib/files", "roles/cluster_bot/files"):
    sys.path.insert(0, str(ROOT / path))

import cli  # noqa: E402
import plugin_modules  # noqa: E402
import yaml  # noqa: E402
from cluster_bot import account_form  # noqa: E402
from cluster_tools import state  # noqa: E402

people = plugin_modules.load("plugins/filter/people.py")
PURGE = "playbooks/utilities/people-purge.yml"
DAY = 86400


class Refused(Exception):
    """This request is not applied; str() says why, for the administrators."""


class Failed(Exception):
    """A step did not finish; the same request may be tried again by an administrator."""


class Unanswered(Exception):
    """The bot's host did not take a request."""


class Applier:
    def __init__(self, settings, run=subprocess.run, now=time.time, say=print):
        self.s, self.run, self.now, self.say = settings, run, now, say

    # --- the bot's host ---------------------------------------------------------------

    def ask(self, *words):
        done = self.run([*self.s["ask"], shlex.join(words)], capture_output=True, text=True,
                        stdin=subprocess.DEVNULL)  # fmt: skip
        if done.returncode != 0:
            raise Unanswered(((done.stderr or "").strip().splitlines() or [f"exit {done.returncode}"])[-1])
        try:
            return json.loads(done.stdout)
        except ValueError:
            raise Unanswered("its answer is no JSON") from None

    def report(self, key, step, detail=""):
        return self.ask("report", key, step, *([detail] if detail else []))

    # --- the checks -------------------------------------------------------------------

    def roster(self):
        return yaml.safe_load((Path(self.s["config"]) / "people.yml").read_text())["people"]

    def checked(self, record):
        """RECORD's form, or Refused: nothing the bot's host says is taken unread."""
        try:
            form = account_form.read(record.get("form"))
        except account_form.Invalid as e:
            raise Refused(f"not a request's form: {e}") from None
        if account_form.digest(form) != record.get("digest"):
            raise Refused("the form is not the one that was approved")
        roster, login, by = self.roster(), form["login"], record.get("approved_by")
        admins = people.people_with_role(roster, "admin")
        if by not in admins:
            raise Refused(f"approved by {by!r}, who holds no admin role in the roster")
        if by == login:
            raise Refused(f"approved by the person it is about ({by})")
        if form["kind"] == "join":
            if self.s["members"] and form.get("member") not in self.s["members"]:
                raise Refused(f"no kind of member: {form.get('member')!r}")
            if login in roster and record.get("state") == "approved":
                raise Refused(f"{login} is in the roster already")
        elif login not in roster:
            raise Refused(f"{login} is not in the roster")
        elif form["kind"] == "remove" and login in admins:
            raise Refused(f"{login} holds the admin role: take it back first (people.py role)")
        return form

    def _taken(self, key):
        """Count KEY among the last day's requests, once: whether it may go on."""
        now = int(self.now())
        with state.locked(self.s["state"], {}, who="account-requests") as doc:
            taken = doc.setdefault("taken", {})
            for old in [k for k, at in taken.items() if at <= now - DAY]:
                del taken[old]
            if key in taken:
                return True
            if len(taken) >= self.s["per_day"]:
                return False
            taken[key] = now
            return True

    # --- the steps --------------------------------------------------------------------

    def _command(self, step, *argv):
        """Run ARGV in the checkout; its output stays unsaid (a first password is in it)."""
        done = self.run([sys.executable, *argv], cwd=ROOT, input="", capture_output=True, text=True)
        if done.returncode != 0:
            raise Failed(step)
        return done.stdout

    def people(self, *words):
        return self._command(f"people.py {words[0]}", "scripts/deepops/people.py", *words, "--apply")

    def join(self, form):
        kind = self.s["members"].get(form.get("member")) or {}
        account = form.get("account") or kind.get("account")
        key = f"--key={form['key']}"
        words = [f"--name={form['name']}", key]
        words += [f"--slack={form['slack']}"] if form.get("slack") else []
        words += [f"--account={account}"] if account else []
        words += [f"--hosts={','.join(kind['hosts'])}"] if kind.get("hosts") else []
        if form["login"] in self.roster():  # an earlier round got as far as the roster
            self._command("people.py apply", "scripts/deepops/people.py", "apply", form["login"], key)
        else:
            self.people("add", form["login"], *words)

    def lock(self, key, form):
        """Lock the account now; the day its files go, from this machine's own record."""
        self.people("leave", form["login"])
        with state.locked(self.s["state"], {}, who="account-requests") as doc:
            held = doc.setdefault("held", {})
            held.setdefault(key, {"digest": account_form.digest(form),
                                  "until": int(self.now()) + self.s["hold_days"] * DAY})  # fmt: skip
            return held[key]["until"]

    def remove(self, form):
        self.people("purge", form["login"])
        play = str(Path(sys.executable).parent / "ansible-playbook")
        self._command("people-purge.yml", play, PURGE, "-e", f"people_purge_only={form['login']}",
                      "-e", f"people_purge_confirm={form['login']}")  # fmt: skip

    def one(self, record):
        """Carry RECORD as far as it can go now."""
        key, step = record["key"], record["state"]
        try:
            form = self.checked(record)
            if step in ("held", "removing"):
                held = (state.read(self.s["state"], {}).get("held") or {}).get(key)
                if held is None or held["digest"] != record["digest"]:
                    raise Refused("this machine holds no such request")
                if step == "held" and self.now() < held["until"]:
                    return
                self.report(key, "removing")
                self.remove(form)
                with state.locked(self.s["state"], {}, who="account-requests") as doc:
                    doc["held"].pop(key, None)
                self.report(key, "done")
                return
            if not self._taken(key):
                self.say(f"{key} waits: {self.s['per_day']} requests were taken within a day")
                return
            self.report(key, "applying")
            if form["kind"] == "join":
                self.join(form)
            elif form["kind"] == "leave":
                self.people("leave", form["login"], f"--on={form['ends']}")
            else:
                until = self.lock(key, form)
                self.report(key, "held", datetime.date.fromtimestamp(until).isoformat())
                return
            self.report(key, "done")
        except (Refused, Failed) as why:
            self.say(f"{key}: {why}")
            self.report(key, "failed", str(why))

    def round(self):
        """Every request that waits, the oldest first; 1 when the bot's host did not answer."""
        try:
            for record in self.ask("waiting")["requests"]:
                self.one(record)
        except Unanswered as e:
            self.say(f"the bot's host did not answer: {e}")
            return 1
        return 0


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("settings", type=Path)
    args = parser.parse_args(argv)
    return Applier(json.loads(args.settings.read_text())).round()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
