"""Account requests as features of the request engine: a new account, someone's last day, an
account removed with its files. An administrator approves each; approved, it waits in
cluster_bot.account_queue until the provisioning machine applies it (scripts/deepops/people.py
requests). The bot edits no roster and holds no credential of the site's.

    features(settings, queue, logins)      {"join": ..., "leave": ..., "remove": ...}
    tell(queue, dms, channel)              one round: say each new state of what was approved

`settings` is the config's `accounts` (roles/cluster_bot): members ({kind: {label, account}}),
teams (the accounts a new person may pick), logins and admins (the roster's, as deployed),
linked ({Slack member ID: login}), hold_days, command (what an administrator applies them
with). `logins` is the roster's login rule (plugins/filter/logins.py).

What is refused here is refused early, for the person asking: the roster may have moved
since the deploy, so the provisioning machine judges each request again by the newest one.
"""

import datetime
import sys
import time

from cluster_tools.slack import NotDelivered  # the cluster's library (PYTHONPATH)

from . import account_form, accounts_blocks
from .requests import Feature, Refused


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


class AccountFeature(Feature):
    """What the three share: the form the request becomes, and the queue it goes to.
    req: user (the login), asked_by (a login or a Slack member ID), slack (who it is about,
    "" when unknown)."""

    def __init__(self, settings, queue, logins):
        self.s, self.queue, self.logins = settings, queue, logins

    def form(self, req):
        raise NotImplementedError

    def judge(self, req, form):
        """Refused for a request the roster as deployed already rules out."""
        if form["login"] not in self.s["logins"]:
            raise Refused(f"명부에 없는 아이디입니다: {form['login']}")

    def _form(self, req):
        try:
            return self.form(req)
        except account_form.Invalid as e:
            raise Refused(str(e)) from None

    def decide(self, req):
        self.judge(req, self._form(req))
        return "admin", ""

    def objection(self, req, admin):
        """Whoever applies it goes by the roster: only its administrators' word counts there,
        and nobody's on their own account."""
        if admin not in self.s["admins"]:
            return f"{admin} holds no admin role in the roster: another administrator has to approve it."
        if admin == req["user"]:
            return "It is about your own account: another administrator has to approve it."
        return ""

    def apply(self, req):
        self.queue.put(
            req["held"], self._form(req), req.get("asked_by", ""), req["approved_by"], req.get("slack", "")
        )
        return self.approved(req), {"queued": req["held"], "next": f"Apply it with `{self.s['command']}`."}

    def approved(self, req):
        raise NotImplementedError


class JoinFeature(AccountFeature):
    """req, besides: name, key (a public key line), member and account where the site has
    kinds of members and teams."""

    def form(self, req):
        return account_form.make("join", login=req["user"], name=req.get("name"), member=req.get("member"),
                                 account=req.get("account"), key=req.get("key"), slack=req.get("slack"))  # fmt: skip

    def judge(self, req, form):
        why = self.logins.problem(form["login"])
        if why:
            raise Refused(f"사용할 수 없는 아이디입니다: {why}")
        taken = {self.logins.fold(str(n)): n for n in self.s["logins"]}
        if self.logins.fold(form["login"]) in taken:  # Ab and ab: one user to Slurm and LDAP
            raise Refused(f"이미 사용 중인 아이디입니다: {taken[self.logins.fold(form['login'])]}")
        if form.get("slack") in self.s["linked"]:
            raise Refused(f"이미 계정이 있는 Slack 사용자입니다: {self.s['linked'][form['slack']]}")
        if self.s["members"] and form.get("member") not in self.s["members"]:
            raise Refused(f"없는 구성원 종류입니다: {form.get('member', '')}")
        if form.get("account") and form["account"] not in self.s["teams"]:
            raise Refused(f"없는 팀입니다: {form['account']}")

    def approved(self, req):
        return f"새 계정 {req['user']} 생성 대기 중 (생성 후 DM으로 안내)"

    def _of(self, req):
        return ", ".join(v for v in (req.get("member"), req.get("account")) if v)

    def describe(self, req):
        return f"새 계정 {req['user']}" + (f" ({self._of(req)})" if self._of(req) else "")

    def describe_en(self, req):
        return f"new account {req['user']}" + (f" ({self._of(req)})" if self._of(req) else "")


class LeaveFeature(AccountFeature):
    """req, besides: ends (the last day, YYYY-MM-DD). The account stays for the grace period
    after it, then login stops; the files stay as long as the site keeps them."""

    def form(self, req):
        return account_form.make("leave", login=req["user"], ends=req.get("ends"))

    def approved(self, req):
        return f"계정 {req['user']} 종료일 {req['ends']}"

    def describe(self, req):
        return f"계정 정리 {req['user']} (종료일 {req['ends']})"

    def describe_en(self, req):
        return f"account {req['user']} leaves (last day {req['ends']})"


class RemoveFeature(AccountFeature):
    """The account locked now, and every file of it gone hold_days later."""

    def form(self, req):
        return account_form.make("remove", login=req["user"])

    def judge(self, req, form):
        super().judge(req, form)
        if form["login"] in self.s["admins"]:
            raise Refused(f"관리자 계정은 신청으로 삭제할 수 없습니다: {form['login']}")

    def approved(self, req):
        return f"계정 {req['user']} 삭제 대기 중 (계정이 잠기고 {self.s['hold_days']}일 뒤 모든 파일 삭제)"

    def describe(self, req):
        return f"계정과 모든 파일 삭제 {req['user']}"

    def describe_en(self, req):
        return (
            f"account {req['user']} removed with all its files, {self.s['hold_days']} days after it is locked"
        )


def features(settings, queue, logins):
    kinds = {"join": JoinFeature, "leave": LeaveFeature, "remove": RemoveFeature}
    return {kind: made(settings, queue, logins) for kind, made in kinds.items()}


def tell(queue, dms, channel):
    """Say each state the administrators have not been told, in the thread of the request's
    own message (CHANNEL itself when that is not known), and the person whose files go when
    they do. The failures, one line each: what was not said is said by the next round."""
    failures = []
    for record in queue.untold():
        place, now = record.get("place") or {}, record["state"]
        text, blocks = accounts_blocks.state_line(record)
        try:
            dms.post(place.get("channel", channel), text, blocks, thread_ts=place.get("ts"),
                     cls=None if place else "answer", key=f"account {record['key']} {now}")  # fmt: skip
            words = accounts_blocks.files_go(record)
            if words and record.get("about"):
                try:
                    dms.dm(record["about"], words, kind="account", login=record["form"]["login"])
                except NotDelivered as e:  # they left the workspace: nobody to tell
                    print(f"cluster-bot: account {record['key']}: {e}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 - the others are still said
            failures.append(f"{record['key']} {now}: {e}")
            continue
        queue.told(record["key"], now)
    return failures
