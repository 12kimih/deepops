#!/usr/bin/env python3
"""Apply the account requests an administrator approved in Slack: the provisioning machine's
side of cluster_bot.account_queue. scripts/deepops/people.py requests runs it for an
administrator (operator() below); nothing here needs a person, so a timer may run round().

It asks the bot's host for what waits, checks each request itself, and runs the commands an
administrator would type (scripts/deepops/people.py --apply, people-purge.yml). The bot's
host is trusted with nothing: a request is applied only when

  - it is exactly the form the bot shows (cluster_bot.account_form), its digest the one the
    approval was given to;
  - whoever approved it holds the admin role in the site's roster, and is not the person the
    request is about;
  - fewer than `per_day` requests were applied in the last day. More wait and are said.

A request that removes files locks the account at once and keeps the files `hold_days`;
until then it can be stopped in Slack: the files stay, and the account stays locked until an
administrator gives it back. The bot's host is asked once more right before they go
("removing", which it refuses for a request stopped meanwhile).

What was done is read from the site config's own history, whoever did it and wherever: each
roster edit's commit names its request (TRAILER: the key and the digest). The hold counts
from that commit, a request is one of the day by it, and one the history does not name
removes nothing, whatever the bot's host says of it.

The rule is the site's cluster_account_requests (roles/deploy_defaults): host, members,
hold_days, per_day. What the commands print may hold a first password: it is never passed
on, but kept for its reader alone in the file a failure names.
"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in ("roles/cluster_tools_lib/files", "roles/cluster_bot/files"):
    sys.path.insert(0, str(ROOT / path))

import deploy  # noqa: E402
import plugin_modules  # noqa: E402
import roster_apply  # noqa: E402
import settings  # noqa: E402
import sync  # noqa: E402
import yaml  # noqa: E402
from cluster_bot import account_form  # noqa: E402

people = plugin_modules.load("plugins/filter/people.py")
PURGE = "playbooks/utilities/people-purge.yml"
TRAILER = "Account-Request"
RULE = ("host", "members", "hold_days", "per_day")
DAY = 86400


class Refused(Exception):
    """This request is not applied; str() says why, for the administrators."""


class Failed(Exception):
    """A step did not finish; the same request may be tried again by an administrator."""


class Unanswered(Exception):
    """The bot's host did not take a request."""


def named(key, digest):
    """What a commit's TRAILER says of the request KEY: half the digest fits its line."""
    return f"{key} {digest[:32]}"


def through_ansible(config, host, password, call=subprocess.run):
    """The way to the bot's service: request words -> its answer's text, by the operator's own
    way in to HOST (`cluster-bot accounts`, roles/cluster_bot). Ansible reads a template in
    any argument, so words holding one are refused."""

    def ask(words):
        if any(m in w for w in words for m in ("{{", "{%", "{#")):
            raise Unanswered("a request may hold no template")
        env = dict(settings.CLEAN_ENV, ANSIBLE_LOAD_CALLBACK_PLUGINS="1", ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
                   ANSIBLE_INVENTORY=str(Path(config).resolve() / "inventory"))  # fmt: skip
        argv = [str(Path(sys.executable).with_name("ansible")), host, "-b", "-m", "ansible.builtin.command",
                "-a", json.dumps({"argv": ["/usr/local/sbin/cluster-bot", "accounts", *words]})]  # fmt: skip
        if password:
            argv[1:1] = ["--become-password-file", "-"]
        done = call(
            argv, cwd=ROOT, input=f"{password}\n" if password else "", capture_output=True, text=True, env=env
        )
        try:
            got = json.loads(done.stdout)["plays"][0]["tasks"][0]["hosts"][host]
        except (ValueError, KeyError, IndexError):
            got = {}
        if got.get("rc") != 0:
            said = (got.get("stderr") or got.get("msg") or done.stderr or "").strip().splitlines()
            raise Unanswered(said[-1] if said else f"exit {done.returncode}")
        return got["stdout"]

    return ask


class Applier:
    """RULE (cluster_account_requests) for the site config CONFIG, its bot reached by ASK."""

    def __init__(self, rule, config, ask, password="", run=subprocess.run, now=time.time, say=print,
                 may=lambda form, step: True):  # fmt: skip
        self.rule, self.config, self._ask, self.password = rule, Path(config), ask, password
        self.run, self.now, self.say, self.may = run, now, say, may

    # --- the bot's host ---------------------------------------------------------------

    def ask(self, *words):
        try:
            return json.loads(self._ask(list(words)))
        except ValueError:
            raise Unanswered("its answer is no JSON") from None

    def report(self, key, step, detail=""):
        detail = detail.replace("{", "(").replace("}", ")")  # never a template (through_ansible)
        return self.ask("report", key, step, *([detail] if detail else []))

    # --- the site config, as its origin has it ------------------------------------------

    def origin(self, *args):
        ref = roster_apply.upstream(self.config)[1]
        return roster_apply.git(self.config, *[a.replace("{ref}", ref) for a in args]).stdout

    def roster(self):
        return yaml.safe_load(self.origin("show", "{ref}:people.yml"))["people"]

    def done_before(self):
        """{what a trailer says: when its first commit was made} in the config's history."""
        out = self.origin("log", "{ref}", "-E", f"--grep=^{TRAILER}: ",
                          f"--format=%ct%x09%(trailers:key={TRAILER},valueonly,separator=%x2C)")  # fmt: skip
        found = {}
        for line in out.splitlines():
            when, _, names = line.partition("\t")
            for name in names.split(","):
                found[name] = min(int(when), found.get(name, int(when)))
        return found

    # --- the checks -------------------------------------------------------------------

    def checked(self, record, before):
        """RECORD's form, or Refused: nothing the bot's host says is taken unread."""
        try:
            form = account_form.read(record.get("form"))
        except account_form.Invalid as e:
            raise Refused(f"not a request's form: {e}") from None
        if account_form.digest(form) != record.get("digest"):
            raise Refused("the form is not the one that was approved")
        roster, login, by = self.roster(), form["login"], record.get("approved_by")
        admins, known = people.people_with_role(roster, "admin"), self.name(record) in before
        if by not in admins:
            raise Refused(f"approved by {by!r}, who holds no admin role in the roster")
        if by == login:
            raise Refused(f"approved by the person it is about ({by})")
        if form["kind"] == "join":
            if self.rule["members"] and form.get("member") not in self.rule["members"]:
                raise Refused(f"no kind of member: {form.get('member')!r}")
            if login in roster and not known:
                raise Refused(f"{login} is in the roster already")
        elif login not in roster:
            raise Refused(f"{login} is not in the roster")
        elif form["kind"] == "remove" and login in admins:
            raise Refused(f"{login} holds the admin role: take it back first (people.py role)")
        if record["state"] in ("held", "removing") and not known:
            raise Refused("the config's history holds no such request")
        return form

    @staticmethod
    def name(record):
        return named(record["key"], record["digest"])

    # --- the steps --------------------------------------------------------------------

    def _command(self, step, *argv):
        """Run ARGV in the checkout, its output kept in a file of the operator's own that a
        failure names, and unsaid otherwise."""
        done = self.run([sys.executable, *argv], cwd=ROOT, input=f"{self.password}\n", text=True,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)  # fmt: skip
        if done.returncode != 0:
            handle, path = tempfile.mkstemp(prefix="account-request-", suffix=".log")  # 0600
            with os.fdopen(handle, "w") as f:
                f.write(done.stdout or "")
            self.say(f"{step} failed: {path}")
            raise Failed(step)

    def people(self, record, *words):
        self._command(f"people.py {words[0]}", "scripts/deepops/people.py", *words, "--apply",
                      f"--request={self.name(record)}")  # fmt: skip

    def join(self, record, form, known):
        kind = self.rule["members"].get(form.get("member")) or {}
        account = form.get("account") or kind.get("account")
        key = f"--key={form['key']}"
        if known:  # an earlier run got as far as the roster
            self._command("people.py apply", "scripts/deepops/people.py", "apply", form["login"], key)
            return
        words = [f"--name={form['name']}", key]
        words += [f"--slack={form['slack']}"] if form.get("slack") else []
        words += [f"--account={account}"] if account else []
        words += [f"--hosts={','.join(kind['hosts'])}"] if kind.get("hosts") else []
        self.people(record, "add", form["login"], *words)

    def remove(self, record, form):
        self.people(record, "purge", form["login"])
        play = str(Path(sys.executable).with_name("ansible-playbook"))
        self._command("people-purge.yml", play, PURGE, *(["--become-password-file", "-"] if self.password else []),
                      "-e", json.dumps({"people_purge_only": form["login"], "people_purge_confirm": form["login"]}))  # fmt: skip

    def until(self, record):
        """When the files of RECORD's person may go: the hold, from the commit that locked them."""
        return self.done_before()[self.name(record)] + self.rule["hold_days"] * DAY

    def one(self, record):
        """Carry RECORD as far as it can go now."""
        key, step = record["key"], record["state"]
        try:
            before = self.done_before()
            form, known = self.checked(record, before), self.name(record) in before
            if step in ("held", "removing"):
                if step == "held" and self.now() < self.until(record):
                    return
                if not self.may(form, "removing"):
                    return
                self.report(key, "removing")
                self.remove(record, form)
                self.report(key, "done")
                return
            today = sum(when > self.now() - DAY for when in before.values())
            if not known and today >= self.rule["per_day"]:
                self.say(f"{key} waits: {today} requests were applied within a day")
                return
            if not self.may(form, "applying"):
                return
            self.report(key, "applying")
            if form["kind"] == "join":
                self.join(record, form, known)
            elif form["kind"] == "leave":
                self.people(record, "leave", form["login"], f"--on={form['ends']}")
            else:
                self.people(record, "leave", form["login"])
                self.report(key, "held", datetime.date.fromtimestamp(self.until(record)).isoformat())
                return
            self.report(key, "done")
        except (Refused, Failed, roster_apply.Stopped) as why:
            self.say(f"{key}: {why}")
            self.report(key, "failed", str(why))

    def waiting(self):
        if why := sync.fetch(self.config):
            raise Unanswered(f"the config could not be fetched: {why}")
        return self.ask("waiting")["requests"]

    def round(self):
        """Every request that waits, the oldest first; 1 when the bot's host did not answer."""
        try:
            for record in self.waiting():
                self.one(record)
        except Unanswered as e:
            self.say(f"the bot's host did not answer: {e}")
            return 1
        return 0


def described(form):
    """FORM in one line, for the operator; the key by its fingerprint."""
    rest = {k: v for k, v in form.items() if k not in ("kind", "login", "key")}
    if "key" in form:
        rest["key"] = account_form.sshkeys.parse(form["key"]).fingerprint
    return f"{form['kind']} {form['login']}" + "".join(f", {k} {v}" for k, v in rest.items())


def operator(rule, config, apply=False, say=print, asks=input):
    """What `people.py requests` does: list what waits, or with APPLY apply each the operator
    says yes to."""
    if not rule:
        say("this site takes no account requests (cluster_account_requests)")
        return 1
    if missing := [k for k in RULE if k not in rule]:
        raise SystemExit(f"cluster_account_requests lacks {', '.join(missing)}")
    if "{" in rule["host"]:  # read as written, by no Ansible
        raise SystemExit("cluster_account_requests: host is a host's own name, no template")
    password = deploy.become_password("BECOME password (empty: sudo asks none): ")
    ask = through_ansible(config, rule["host"], password)
    if apply:

        def yes(form, step):
            return asks(f"{described(form)} - {step}: apply it now? [y/N] ").strip().lower() == "y"

        return Applier(rule, config, ask, password, say=say, may=yes).round()
    try:
        waiting = Applier(rule, config, ask, password, say=say).waiting()
    except Unanswered as e:
        say(f"the bot's host did not answer: {e}")
        return 1
    for record in waiting:
        try:
            line = described(account_form.read(record.get("form")))
        except account_form.Invalid as e:
            line = f"not a request's form: {e}"
        say(f"{record['key']}  {record['state']:<9} {line}  (approved by {record.get('approved_by')})")
    say("Apply them: people.py requests --apply" if waiting else "nothing waits")
    return 0
