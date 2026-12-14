"""Shared data requests as a feature of the request engine (cluster_bot.requests), and
the shared data's round: whose download ended, and the cleanup.

    feature = DataFeature(Remote(home server, ..., SERVICE), kinds, root)
    watch(feature, seen, now, stale_days, grace_days, say)   one round: its failures

The round runs in a timer of its own (cluster_bot.rounds, cluster-bot-shared-data.service),
never inside the Socket Mode bot: it removes whether or not Slack answers.

Someone asks (/cluster data: what, its public https URL, its size, why); an administrator
approves (the space is one budget for everyone); the home server's service
(cluster_tools.shared_data, roles/shared_space) checks it again and downloads it as the
shared account into <root>/<kind>/<name>. req: user, category (datasets, models,
containers), name, url, size (bytes), sha256 ("" none), purpose.

Cleanup, the cluster's one rule for unused files (cluster_user_stale_days and
cluster_user_grace_days, as on /scratch): an entry nobody used for stale_days (its
files' access or modification time, the service's listing "used") gets a notice, a DM
to its requester; used again before grace_days pass, the notice is over, else it is
removed and the requester and the administrators are told. Nothing is lost for good:
its source and checksum are known, so asking for it again brings the same file back. A
removal that fails is told to the administrators once per reason, never every round.

The service's listing says the cleanup's mode (cluster_tools.enforcement, the service's
setting shared_space_data_cleanup) and whether the clock it reads is recorded there
(cluster_tools.cleanup clock_known). On report the requester is told nothing (owner
2026-12-14: a DM only of what is done): grace_days after the entry was first due it is
told to the administrators once as one the cleanup would have removed ("would_remove"),
never removed (the service refuses too), and on enforce the entry gets a notice of a
removal first. On
off, or while the clock is unknown, no notice goes and nothing is removed, and every
notice before is over: a cleanup that was paused and turns back on tells first, never
removes on a notice from before the pause.
"""

import re
import sys

from cluster_tools import enforcement
from cluster_tools.notices import OFF, attempt
from cluster_tools.render import size

from .requests import Failed, Feature, Refused

# The home server's service for the bot (roles/shared_space offers it by this name).
SERVICE = "shared-data"
DAY = 86400
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_UNITS = {"": 1, "B": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
# A download may come out a little larger than the size asked for (it is a guess).
SLACK = 1.1
_UNSET = object()


def size_of(text):
    """'120G', '1.5T', '800M' (powers of 1024) as bytes, or None."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?)(?:I?B)?\s*", (text or "").upper())
    return int(float(m.group(1)) * _UNITS[m.group(2)]) if m else None


def check(req, kinds):
    """{field: why} for a request's mistakes (the form shows them), {} when well formed."""
    errors = {}
    if req.get("category") not in kinds:
        errors["category"] = "종류를 고르세요"
    if not NAME.fullmatch(req.get("name") or ""):
        errors["name"] = "영문 소문자, 숫자, . _ - 로 64자까지 (첫 글자는 영문 소문자나 숫자)"
    if not (req.get("url") or "").startswith("https://"):
        errors["url"] = "공개된 https 주소만 받습니다"
    if not req.get("size"):
        errors["size"] = "크기를 120G, 1.5T처럼 적어 주세요"
    sha = req.get("sha256") or ""
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        errors["sha256"] = "sha256 값(16진수 64자)을 적거나 비워 두세요"
    return errors


class DataFeature(Feature):
    def __init__(self, run, kinds, root):
        self.run, self.kinds, self.root = run, list(kinds), root

    def path(self, req):
        return f"{self.root}/{req['category']}/{req['name']}"

    def decide(self, req):
        errors = check(req, self.kinds)
        if errors:
            raise Refused("; ".join(errors.values()))
        now = self.run("list")
        entry = now["entries"].get(f"{req['category']}/{req['name']}")
        if entry and entry.get("state") != "failed":
            raise Refused(f"{self.path(req)}은(는) 이미 있습니다 (요청: {entry.get('requester')})")
        coming = sum(e.get("max_bytes", 0) for e in now["entries"].values() if e.get("state") == "fetching")
        free = now["budget"] - now["used"] - coming
        if int(req["size"] * SLACK) > free:
            raise Refused(
                f"공유 데이터 예산이 모자랍니다 (남은 공간 {size(max(free, 0))}, 요청 {size(req['size'])})"
            )
        return (
            "admin",
            f"예산 {size(now['budget'])} 중 {size(now['used'])} 사용",
        )

    def apply(self, req):
        self.run("fetch", req["category"], req["name"], req["url"], req.get("sha256") or "-",
                 int(req["size"] * SLACK), req["user"])  # fmt: skip
        return (f"내려받기 시작: {self.path(req)}. 완료 시 DM 알림.",
                {"path": self.path(req)})  # fmt: skip

    def describe(self, req):
        return (f"공유 데이터 {req['category']}/{req['name']} ({size(req['size'])}, {req['url']}): "
                f"{req.get('purpose') or '목적 없음'}")  # fmt: skip

    def describe_en(self, req):
        return (f"shared data {req['category']}/{req['name']} ({size(req['size'])}, {req['url']}): "
                f"{req.get('purpose') or 'no purpose given'}")  # fmt: skip


def last_use(entry):
    """When the entry was last used: the service's reading of its files ("used"), else
    its arrival."""
    return entry.get("used") or entry.get("ended") or entry.get("asked") or 0


def _telling(say, event, key, entry, **more):
    """SAY(EVENT, ...), any failure raised as a RuntimeError: a notice that failed in any
    way (a message that cannot be built, not only Slack refusing it) is a notice tried
    and missed (cluster_tools.notices.attempt), never the end of the round's removals."""
    try:
        say(event, key, entry, **more)
    except (RuntimeError, OSError):
        raise
    except Exception as e:  # noqa: BLE001 - any failure of a message is that message's
        raise RuntimeError(f"{type(e).__name__}: {e}") from e


def watch(feature, seen, now, stale_days, grace_days, say, log=None, tells=True, requires_notice=True):
    """One round: SAY(event, key, entry, **more) for each download that ended since the
    last round ("done", "failed"), each entry newly due for a notice ("notice", with
    removal: when it goes; on enforce alone), each removed after its notice
    ("removed", with untold: that notice reached no one), each that would have been on report ("would_remove", once),
    each kept past its grace for want of a delivered notice ("kept_untold", once) and each
    removal that failed for a reason not told yet ("failed_removal", with error). SEEN
    ({told, notices, delivered, missed, untold, reported, would, failed}, the caller keeps
    it) is updated; the first round only learns what ended already. Failed when the
    service cannot be read: nothing changes. A SAY that raises is said (LOG) and its mark
    taken back, so the next round tells that one again; it never stops the round nor
    repeats what was told. With REQUIRES_NOTICE (cluster_removal_requires_notice, owner
    2026-12-14) a removal waits for a notice that reached its requester, its grace counted
    from the delivery (cluster_tools.notices.attempt delivered): one nobody got is tried
    again each round, the entry stays, and past its grace the administrators hear so once;
    where the cluster tells nobody (TELLS false) none is sent, so nothing goes. Without it
    a notice is tried once, when its entry is first due (none where TELLS is false: OFF),
    and the removal comes grace_days later whatever it came to, said to the
    administrators as untold when it reached no one. A removal
    is done whatever its telling comes to (the next round cannot remove it again). A
    notice of a removal stands only while every round since judged on enforce: a round
    on report, off or with the clock unknown ends it, so a removal always follows a
    notice that said it (the date an entry on report was first due likewise only while
    the rounds judge on report). The round's failures: a line for each removal due that
    failed."""
    log = log or (lambda line: print(f"cluster-bot: shared data: {line}", file=sys.stderr))

    def told_ok(event, key, entry, **more):
        try:
            say(event, key, entry, **more)
        except Exception as e:  # noqa: BLE001 - one message failing never stops the round
            log(f"{event} {key} not told: {e}")
            return False
        return True

    def mark(kept, key, value, event, entry, **more):
        """KEPT[KEY] = VALUE once EVENT is told, else as it was."""
        before = kept.get(key, _UNSET)
        kept[key] = value
        if not told_ok(event, key, entry, **more):
            if before is _UNSET:
                kept.pop(key)
            else:
                kept[key] = before

    listing = feature.run("list")
    entries = listing["entries"]
    # An older service says neither: it removed, and read its clock unchecked.
    mode = listing.get("cleanup", enforcement.ENFORCE)
    enforced = enforcement.acts(mode)
    judged = listing.get("clock_known", True) and mode != enforcement.OFF
    first = "told" not in seen
    told, notices = seen.setdefault("told", {}), seen.setdefault("notices", {})
    # When each entry on report was first due (nobody told), and those told to the
    # administrators as would-be removals.
    reported, would = seen.setdefault("reported", {}), seen.setdefault("would", {})
    failed, missed = seen.setdefault("failed", {}), seen.setdefault("missed", {})
    # When each notice of a removal first reached its requester; a record from before
    # 2026-12-14 has none, and a notice of it not missed had reached them.
    if "delivered" not in seen:
        seen["delivered"] = {k: t for k, t in notices.items() if k not in missed}
    delivered, untold = seen["delivered"], seen.setdefault("untold", {})
    marks = (notices, delivered, untold, reported, would, failed, missed)
    problems = []
    for key, entry in sorted(entries.items()):
        state = entry.get("state")
        if state in ("done", "failed") and told.get(key) != entry.get("ended"):
            if first:
                told[key] = entry.get("ended")
            else:
                mark(told, key, entry.get("ended"), state, entry)
        if state != "done":
            continue
        if not judged:  # paused: every mark is over (its date, and any use the clock missed)
            for kept in marks:
                kept.pop(key, None)
            continue
        # The other mode's marks are over: a notice of a removal stands only while every
        # round since judged on enforce, a notice on report only while every one on report.
        over = (reported, would) if enforced else (notices, delivered, untold, failed)
        if [kept.pop(key) for kept in over if key in kept]:
            missed.pop(key, None)
        if now - last_use(entry) < stale_days * DAY:
            for kept in marks:
                kept.pop(key, None)  # used again: the notice is over
        elif not enforced:
            reported.setdefault(key, now)  # nobody is told on report
            if now - reported[key] >= grace_days * DAY and key not in would:
                mark(would, key, now, "would_remove", entry)
        elif key not in notices or (requires_notice and key not in delivered):
            removal = now + grace_days * DAY  # from its delivery: this round's, if it is
            error = attempt([(notices, key, missed)], now,
                            lambda: _telling(say, "notice", key, entry, removal=removal),
                            token=tells)  # fmt: skip
            if error is None:
                delivered[key] = now
                continue
            if getattr(error, "code", None) != OFF:
                log(f"notice {key} not delivered: {error}")
            if requires_notice and now - notices[key] >= grace_days * DAY and key not in untold:
                mark(untold, key, now, "kept_untold", entry)
        elif now - delivered.get(key, notices[key]) >= grace_days * DAY:
            try:
                feature.run("remove", entry["kind"], entry["name"])
            except Failed as e:
                problems.append(f"{key} not removed: {e}")
                if failed.get(key) != str(e):  # told once per reason, the next rounds retry
                    mark(failed, key, str(e), "failed_removal", entry, error=str(e))
                continue
            for kept in (notices, delivered, untold, failed):
                kept.pop(key, None)
            told_ok("removed", key, entry, untold=missed.pop(key, None) is not None)
    for kept in (told, *marks):
        for gone in set(kept) - set(entries):
            kept.pop(gone)
    return problems
