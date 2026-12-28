"""Approved account requests between the bot, which has them approved, and the provisioning
machine, which applies them. The bot holds no credential of the site's config or of a host:
the provisioning machine asks for what waits and says what became of it, through the
restricted way in every client of the bot's host has (cluster_tools.bot_serve).

    queue = Queue(path)
    queue.put(key, form, asked_by, approved_by, about)
                                                    the bot, once an administrator approved;
                                                    about: the person's Slack member ID
    queue.place(key, channel, ts)                   the bot: the message it was approved in
    queue.stop(key, who)                            the bot: not to be applied after all
    queue.untold() / queue.told(key, state)         the bot: what to say in the channel

    serve(queue, request)   the provisioning machine's two requests:
        waiting                          -> {"requests": [record, ...]}, oldest first
        report KEY STATE [DETAIL]        -> the record after it

A request's way (STEPS): approved -> applying -> done | failed. One that removes files is
held in between, until the day the provisioning machine sets: approved -> applying -> held
-> removing -> done | failed. The provisioning machine may refuse one at any step
(failed, with why). It may be stopped while approved or held, never once files
are being removed: "removing" is refused after a stop and a stop after "removing", both
under the document's one lock, so of the two only one happens.

    python -m cluster_bot.account_queue CONFIG [REQUEST WORD ...]
                                an administrator's `cluster-bot accounts`; without words the
                                request is SSH_ORIGINAL_COMMAND's (bot_serve)

A step reported twice is the same step (a report whose answer was lost is sent again); one
out of order is refused. Finished requests stay KEEP_DAYS, for the channel and the record.
"""

import json
import os
import re
import shlex
import sys
import time

from cluster_tools import bot_serve, config, state
from cluster_tools.exits import NoAnswer

from . import account_form

# {state: the states that may follow it}.
STEPS = {
    "approved": ("applying", "failed", "stopped"),
    "applying": ("held", "done", "failed"),
    "held": ("removing", "failed", "stopped"),
    "removing": ("done", "failed"),
    "done": (), "failed": (), "stopped": (),
}  # fmt: skip
REPORTED = ("applying", "held", "removing", "done", "failed")  # what the applier may say
HEARD = "heard"  # beside the requests: when the provisioning machine last asked
KEY = re.compile(r"[0-9a-f]{8}")
KEEP_DAYS = 90
DETAIL_LONGEST = 1000
ARITY = {"waiting": (0,), "report": (2, 3)}


class Refused(Exception):
    """A step this request cannot take; str() says why."""


class Queue:
    def __init__(self, path, now=time.time):
        self.path, self.now = path, now

    def _requests(self, doc):
        return doc.setdefault("requests", {})

    def all(self):
        return dict(state.read(self.path, {}).get("requests") or {})

    def heard(self):
        """When the provisioning machine last asked (epoch seconds), None when never."""
        return state.read(self.path, {}).get(HEARD)

    def put(self, key, form, asked_by, approved_by, about=""):
        """Keep the approved FORM as KEY. Its digest is taken here, of what was approved."""
        if not KEY.fullmatch(key):
            raise Refused(f"no key of a request: {key!r}")
        form, now = account_form.read(form), int(self.now())
        record = {"key": key, "form": form, "digest": account_form.digest(form), "asked_by": asked_by,
                  "approved_by": approved_by, "about": about, "approved": now, "state": "approved", "at": now,
                  "detail": "", "told": "approved"}  # fmt: skip
        with state.locked(self.path, {}) as doc:
            requests = self._requests(doc)
            if key in requests:
                raise Refused(f"{key} is kept already")
            old = now - KEEP_DAYS * 86400
            for gone in [k for k, r in requests.items() if not STEPS[r["state"]] and r["at"] < old]:
                del requests[gone]
            requests[key] = record
        return record

    def place(self, key, channel, ts):
        with state.locked(self.path, {}) as doc:
            self._requests(doc)[key]["place"] = {"channel": channel, "ts": ts}

    def _become(self, key, to, detail=""):
        with state.locked(self.path, {}) as doc:
            record = self._requests(doc).get(key)
            if record is None:
                raise Refused(f"no request {key}")
            if record["state"] == to:
                return dict(record)
            if to not in STEPS[record["state"]]:
                raise Refused(f"{key} is {record['state']}: it cannot become {to}")
            record.update(state=to, at=int(self.now()), detail=detail)
            return dict(record)

    def stop(self, key, who):
        return self._become(key, "stopped", who)

    def report(self, key, to, detail=""):
        if to not in REPORTED:
            raise Refused(f"not a step to report: {to}")
        if len(detail) > DETAIL_LONGEST:
            detail = detail[: DETAIL_LONGEST - 3] + "..."
        return self._become(key, to, detail)

    def waiting(self):
        """The requests the provisioning machine still has to do something about, the oldest
        approval first; asking is the sign that it is there."""
        with state.locked(self.path, {}) as doc:
            doc[HEARD] = int(self.now())
            open_ = [dict(r) for r in self._requests(doc).values() if STEPS[r["state"]]]
        return sorted(open_, key=lambda r: (r["approved"], r["key"]))

    def untold(self):
        """The requests whose state the channel has not been told yet."""
        return [r for r in self.all().values() if r["told"] != r["state"]]

    def told(self, key, said):
        """The channel was told that KEY is SAID (its state may have moved on since)."""
        with state.locked(self.path, {}) as doc:
            if key in self._requests(doc):
                doc["requests"][key]["told"] = said


def serve(queue, original):
    """The answer to one request of the provisioning machine, as JSON text. bot_serve.Error
    for a request it may not make, Refused for a step out of order."""
    words = bot_serve.request(original, ARITY)
    if words[0] == "waiting":
        return json.dumps({"requests": queue.waiting()}, ensure_ascii=False)
    return json.dumps(queue.report(*words[1:]), ensure_ascii=False)


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    if not args:
        print("usage: account_queue CONFIG [waiting | report KEY STATE [DETAIL]]", file=sys.stderr)
        return 2
    try:
        cfg = config.read(args[0])
        path = (cfg.get("accounts") or {}).get("queue")
        if not isinstance(path, str) or not path:
            raise config.ConfigError(f"{args[0]}: accounts.queue is missing: no account requests here")
        state.configure(cfg.get("state"))
        print(serve(Queue(path), shlex.join(args[1:]) or os.environ.get("SSH_ORIGINAL_COMMAND")))
    except (Refused, bot_serve.Error, config.ConfigError, NoAnswer) as e:
        print(f"account-requests: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
