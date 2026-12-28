"""The request engine every feature of the bot goes through.

    engine = Engine({"unban": UnbanFeature(...), ...}, pending_path)
    engine.submit(req)          -> Outcome(done | held | refused, text, data, req, key)
    engine.approve(key, admin)  -> Outcome      engine.deny(key, admin, why) -> Outcome
    engine.note(key, **info)    keeps where a held request's messages are

A request is a dict with "kind" (the feature) and "user"; the feature decides it
(auto; admin; or ("people", [login, ...]): any one of them, a project's owners say, or
an administrator; with the reason), applies it, and describes it in one line. A held
request is kept in a JSON file (atomic, 0600), so an approval survives a restart.
A feature adds only its policy and its action; the flow is the same for all.
"""

import secrets
import time
import traceback
from dataclasses import dataclass, field

from cluster_tools import state


class Refused(Exception):
    """A request nobody may make (someone else's allocation, a bad key); str() says why."""


class Failed(Exception):
    """The system the request acts on refused or could not be reached: str() says why in
    one short line; FIX, when known, what an administrator does about it. Both in English:
    they are for the administrators (Refused, said to the person asking, is Korean)."""

    def __init__(self, reason, fix=""):
        super().__init__(reason)
        self.fix = fix


@dataclass
class Outcome:
    status: str  # done, held, refused
    text: str
    data: dict = field(default_factory=dict)
    request: dict = field(default_factory=dict)
    key: str = ""


class Feature:
    """What a feature provides. decide -> ("auto" | "admin" | ("people", [login]), why);
    apply -> (text, data); an approved request has who approved it (approved_by) and the key
    it was held by (held)."""

    def decide(self, req):
        raise NotImplementedError

    def apply(self, req):
        raise NotImplementedError

    def describe(self, req):
        raise NotImplementedError

    def objection(self, req, admin):
        """Why ADMIN may not be the one to approve REQ, for them; "" when they may."""
        return ""


class Engine:
    def __init__(self, features, pending_path):
        self.features, self.pending_path = features, pending_path

    def _pending(self):
        return state.read(self.pending_path, {})

    def describe(self, req):
        return self.features[req["kind"]].describe(req)

    def describe_en(self, req):
        return self.features[req["kind"]].describe_en(req)

    def _apply(self, req):
        """The outcome of applying REQ. Anything apply raises is a failure of the request,
        said as Failed is (a GitHub answer of another shape, a date it cannot read): the
        request was taken from the held ones, so its asker and its approver are told
        rather than left with a held message whose buttons answer "decided already"."""
        try:
            text, data = self.features[req["kind"]].apply(req)
        except (Failed, Refused) as e:
            return Outcome("refused", f"처리 실패: {e}", {"error": str(e)}, request=req)
        except Exception as e:  # noqa: BLE001 - see above; the traceback goes to the journal
            traceback.print_exc()
            why = str(e) or type(e).__name__
            return Outcome("refused", f"처리 실패: {why}", {"error": why}, request=req)
        return Outcome("done", text, data, req)

    def submit(self, req):
        feature = self.features.get(req.get("kind"))
        if feature is None:
            return Outcome("refused", f"알 수 없는 요청: {req.get('kind')}", request=req)
        try:
            verdict, why = feature.decide(req)
        except Refused as e:
            return Outcome("refused", f"요청 불가: {e}", request=req)
        except Failed as e:
            return Outcome("refused", f"처리 시스템 연결 실패: {e}", request=req)
        if verdict == "auto":
            return self._apply(req)
        # Who approves: the administrators, or any of some people (an administrator may too).
        approvers = list(verdict[1]) if isinstance(verdict, tuple) and verdict[0] == "people" else []
        key = secrets.token_hex(4)
        with state.locked(self.pending_path, {}) as pending:
            # The same request asked again while held is that one: no second approval post.
            if any(all(p.get(k) == v for k, v in req.items()) for p in pending.values()):
                return Outcome("refused", "같은 요청이 이미 승인 대기 중", request=req)
            pending[key] = {**req, "why": why, "asked": int(time.time()), "approvers": approvers}
        whom = ", ".join(approvers) + (" 중 한 명" if len(approvers) > 1 else "") if approvers else "관리자"
        extra = f" ({why})" if why else ""
        return Outcome("held", f"승인 대기 ({whom}): {feature.describe(req)}{extra}", request=req, key=key)

    def approvers(self, key):
        """Who may approve the held request KEY besides an administrator: logins, [] for
        administrators only (or no such request)."""
        return list((self._pending().get(key) or {}).get("approvers") or [])

    def note(self, key, **info):
        with state.locked(self.pending_path, {}) as pending:
            if key in pending:
                pending[key].update(info)

    def withdraw(self, key):
        """Take the held request KEY back, unasked: nobody who could approve it was told
        (cluster_bot.app), so it would stand held for good and refuse the same request
        asked again."""
        return self._take(key)

    def _take(self, key):
        """The held request KEY, taken out under the lock: of two approvals at once, one
        gets it, the other finds it gone."""
        with state.locked(self.pending_path, {}) as pending:
            return pending.pop(key, None)

    def approve(self, key, admin):
        asked = self._pending().get(key)
        if asked and (why := self.features[asked["kind"]].objection(asked, admin)):
            return Outcome("refused", why, {"objection": why})  # it stays held
        req = self._take(key)
        if req is None:
            return Outcome("refused", "이미 처리된 요청")
        out = self._apply({**req, "held": key, "approved_by": admin})
        out.text += f" (승인: {admin})"
        return out

    def deny(self, key, admin, why=""):
        req = self._take(key)
        if req is None:
            return Outcome("refused", "이미 처리된 요청")
        return Outcome(
            "refused",
            f"거절: {self.describe(req)} ({admin}{', ' + why if why else ''})",
            request=req,
        )
