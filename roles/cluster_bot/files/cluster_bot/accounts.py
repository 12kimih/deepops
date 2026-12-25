"""Account requests as features of the request engine: join and leave become pull
requests on the site configuration, which an administrator merges and deploys.

    JoinFeature(repo, people, settings)    LeaveFeature(repo, people, settings)

`people` is the roster module (plugins/filter/people.py: check, roster_add,
roster_leave): the same editors an administrator's people.py uses, so the bot never
edits the roster its own way. `settings`: base (branch), roster and accounting (paths
in the repository), reserved (the system accounts' and cluster groups' IDs). The roster stays the only source of
accounts: the bot proposes, a person reviews, the deploy applies.
"""

import datetime
import re
import secrets
import time

from ruamel.yaml import YAML

from . import sshkeys
from .requests import Failed, Feature, Refused
from .github import Error as GitHubError


def load(text):
    """A YAML document (ruamel, pure Python: the bot's venv has no compiled YAML)."""
    return YAML(typ="safe", pure=True).load(text)


def leaving_deadlines(leaving):
    """People leaving ({login: {ends, login_expires}}, people_leaving of the roster as
    deployed) as cluster_bot.reminders deadlines: the end of each last day, local time."""
    out = {}
    for login, dates in leaving.items():
        after = datetime.date.fromisoformat(dates["ends"]) + datetime.timedelta(days=1)
        out[login] = (int(time.mktime(after.timetuple())), login, {"user": login, **dates})
    return out


def leaving_events(leaving, kind):
    """People leaving (as leaving_deadlines) as cluster_bot.reminders events of KIND:
    "hold", their new jobs held from the day after their last (roles/submit_holds), or
    "login", their login stopped (login_expires). Each at local midnight of its day."""
    out = {}
    for login, dates in leaving.items():
        if kind == "hold":
            day = datetime.date.fromisoformat(dates["ends"]) + datetime.timedelta(days=1)
        else:
            day = datetime.date.fromisoformat(dates["login_expires"])
        out[f"{login} {kind} {day}"] = (int(time.mktime(day.timetuple())), login, {"user": login, **dates})
    return out


class RosterFeature(Feature):
    """A feature that proposes roster edits: reads the roster at the base branch and opens
    a pull request with the edited file (Join, Leave, projects)."""

    def __init__(self, repo, people, settings):
        self.repo, self.people, self.s = repo, people, settings

    def _read(self, path):
        try:
            return self.repo.read(path, self.s["base"])
        except GitHubError as e:
            raise Failed(str(e)) from None

    def _document(self):
        text, _ = self._read(self.s["roster"])
        return load(text)

    def _accounts(self):
        """The accounts the site declares (slurm_accounting_file), {} when it declares none."""
        if not self.s.get("accounting"):
            return {}
        return (load(self._read(self.s["accounting"])[0]) or {}).get("accounts") or {}

    def _roster(self):
        return self._document()["people"]

    def _propose(self, branch, text, sha, title, body):
        try:
            return self.repo.propose(self.s["base"], branch, {self.s["roster"]: (text, sha)}, title, body)
        except GitHubError as e:
            raise Failed(str(e)) from None


def branch(kind, login):
    """The pull request's branch for LOGIN: KIND/LOGIN-TOKEN, what a Git ref may not hold
    (a dot: a.., a trailing ., x.lock; git-check-ref-format(1)) made "-"; the token makes
    each proposal's branch its own, so a branch an earlier one left never refuses it."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", login)
    return f"{kind}/{safe}-{secrets.token_hex(3)}"


class JoinFeature(RosterFeature):
    """req: user (the requested login), name, account, key (a public key line), slack."""

    # The last list read_teams() made: the join form opens on it, within the 3 seconds
    # Slack gives a command's trigger_id (views.open), never after a GitHub read.
    _teams = None

    def read_teams(self):
        """Read the accounts a new person may pick from GitHub now (cluster_bot.app reads
        them on a round of their own): those without children, but the
        excluded, as the accounting file lists them (the order every list has)."""
        accounts = self._accounts()
        parents = {(a or {}).get("parent") for a in accounts.values()}
        self._teams = [n for n in accounts if n not in parents and n not in set(self.s.get("exclude", []))]
        return self._teams

    def teams(self):
        """The accounts a new person may pick, as last read; read now when none was yet."""
        return self._teams if self._teams is not None else self.read_teams()

    def decide(self, req):
        why = self.people.logins.problem(req["user"])  # the roster's one rule (plugins/filter/logins.py)
        if why:
            raise Refused(f"사용할 수 없는 아이디입니다: {why}")
        try:
            sshkeys.parse(req["key"])
        except sshkeys.Invalid as e:
            raise Refused(str(e)) from None
        taken = {self.people.logins.fold(str(n)): n for n in self._roster()}
        if self.people.logins.fold(req["user"]) in taken:  # Ab and ab: one user to Slurm and LDAP
            raise Refused(f"이미 사용 중인 아이디입니다: {taken[self.people.logins.fold(req['user'])]}")
        accounts = self._accounts()
        if req["account"] not in accounts:
            raise Refused(f"없는 팀입니다: {req['account']}")
        return "admin", ""

    def apply(self, req):
        text, sha = self._read(self.s["roster"])
        accounts = self._accounts()
        try:
            added = self.people.roster_add(text, req["user"], req["account"], req.get("name"), req.get("slack"),
                                           self.s["reserved"], accounts)  # fmt: skip
        except self.people.EditError as e:
            raise Refused(str(e)) from None
        new, uid = added.text, added.uid
        key = sshkeys.parse(req["key"])
        body = (f"Account request from Slack ({req.get('slack', '')}), approved in the admin channel.\n\n"
                f"- login: {req['user']} (uid {uid})\n- account: {req['account']}\n"
                f"- SSH key: {key.kind} {key.fingerprint}\n\n"
                "Merge, then run `scripts/deepops/deploy.py`.")  # fmt: skip
        url = self._propose(branch("join", req["user"]), new, sha, f"people: add {req['user']}", body)
        return f"계정 신청 PR: {url}", {
            "url": url,
            "uid": uid,
        }

    def describe(self, req):
        return f"새 계정 {req['user']} ({req['account']})"

    def describe_en(self, req):
        return f"new account {req['user']} ({req['account']})"


class LeaveFeature(RosterFeature):
    """req: user (the login that leaves), ends (their last day, YYYY-MM-DD), asked_by.
    The PR sets `ends`: the account stays for the grace period, then login stops."""

    def decide(self, req):
        person = self._roster().get(req["user"])
        if person is None:
            raise Refused(f"명부에 없는 아이디입니다: {req['user']}")
        if (person or {}).get("status") == "left":
            raise Refused(f"이미 정리된 계정입니다: {req['user']}")
        return "admin", ""

    def apply(self, req):
        text, sha = self._read(self.s["roster"])
        try:
            new = self.people.roster_leave(text, req["user"], req["ends"])
        except self.people.EditError as e:
            raise Refused(str(e)) from None
        body = (f"Leave request from Slack (asked by {req.get('asked_by', req['user'])}): last day {req['ends']}.\n\n"
                "Merge, then run `scripts/deepops/deploy.py`.")  # fmt: skip
        url = self._propose(branch("leave", req["user"]), new, sha, f"people: {req['user']} leaves", body)
        return f"계정 정리 PR: {url}", {"url": url}

    def describe(self, req):
        return f"계정 정리 {req['user']} (종료일 {req['ends']})"

    def describe_en(self, req):
        return f"account {req['user']} leaves (last day {req['ends']})"
