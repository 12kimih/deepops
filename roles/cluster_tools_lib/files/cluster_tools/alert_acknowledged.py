"""alert_acknowledged: alerts acknowledged in the site's config, as Alertmanager silences.

    alert-acknowledged CONFIG.json apply [--check]   the steps, done (--check: only shown)
    alert-acknowledged CONFIG.json metrics           what is acknowledged, as metrics

A known issue that waits for a fix (a part on order, a maintenance window) still fires
every day. It is acknowledged in the config (alertmanager_acknowledged, roles/
alertmanager) with the alert, the labels it applies to, the day it lasts to and why;
never by a silence made by hand, which nobody else can see or review and which outlives
its reason. apply makes Alertmanager hold exactly those: a silence for each, created by
"deepops", ending at the end of its day (local time), with the reason in its comment. A
silence deepops made that is no longer listed, or whose labels, day or reason changed, is
expired (and a changed one made again). Silences made by anyone else are never touched:
metrics counts them, and an alert names them (they belong in the config). Once its day
has passed an entry does nothing, the alert comes back if it still fires, and metrics
counts it so the config is cleaned up.

CONFIG holds alertmanager_url, acknowledged (a list of {alert, matchers ({label:
value}, optional), until ("YYYY-MM-DD"), reason}), max_days (how far ahead an until may
be), textfile (where metrics writes) and, where Alertmanager asks for basic
authentication, auth_file: a file only root reads, holding USER:PASSWORD (never in the
config, which everyone may read); "" for none; ca_file: the CA an https alertmanager_url
is checked with, "" for the system's. "-" reads the config from standard input (a
preview's, before the file is written). metrics writes:

  deepops_alert_acknowledged_info{alertname,matchers,until,reason}  1 per entry in effect
  deepops_alert_acknowledged_past                  entries whose day has passed
  deepops_alert_acknowledged_past_info{alertname,matchers,until}  1 per such entry
  deepops_alert_silences_by_hand                   active silences not made by deepops
  deepops_alert_silence_by_hand_info{id,matchers,created_by,until,comment}  1 per such silence
  deepops_alert_acknowledged_last_success_timestamp_seconds

Python 3.9 or newer, standard library only.
"""

import base64
import datetime
import http.client
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

from . import config, prom
from .cli import run_main
from .exits import CANNOT_RUN, OK, NoAnswer
from .files import write_atomic

USAGE = "usage: alert-acknowledged CONFIG.json apply [--check] | CONFIG.json metrics"
CONFIG_KEYS = {"alertmanager_url": str, "acknowledged": list, "max_days": int, "textfile": str}
CONFIG_OPTIONAL = {"auth_file": str, "ca_file": str}
ENTRY_KEYS = {"alert", "matchers", "until", "reason"}
CREATOR = "deepops"
TIMEOUT = 30
DAY = 86400
# The states of a silence that still holds or will (Alertmanager's own words).
HOLDING = ("active", "pending")


class Error(NoAnswer, RuntimeError):
    """Alertmanager gave no usable answer; str() says why in one line."""


def parse_day(value, where):
    try:
        return datetime.date.fromisoformat(str(value).strip())
    except ValueError:
        raise config.ConfigError(f"{where}: until {value!r} is not a day (YYYY-MM-DD)") from None


def load_config(path, today=None):
    """The config roles/alertmanager writes, every entry checked: an alert, string labels,
    a day no further than max_days ahead, a reason."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    today = today or datetime.date.today()
    seen = set()
    for i, entry in enumerate(cfg["acknowledged"]):
        where = f"{path}: acknowledged[{i}]"
        if not isinstance(entry, dict):
            raise config.ConfigError(f"{where}: not a mapping")
        unknown = sorted(set(entry) - ENTRY_KEYS)
        if unknown:
            raise config.ConfigError(f"{where}: {', '.join(unknown)}: not a key of an entry")
        if not isinstance(entry.get("alert"), str) or not entry["alert"].strip():
            raise config.ConfigError(f"{where}: alert (the alert's name) is missing")
        matchers = entry.get("matchers") or {}
        if not isinstance(matchers, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and k != "alertname" for k, v in matchers.items()
        ):
            raise config.ConfigError(f"{where}: matchers is a mapping of label to text (alertname is alert)")
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            raise config.ConfigError(f"{where}: reason (why it waits) is missing")
        until = parse_day(entry.get("until"), where)
        if until > today + datetime.timedelta(days=cfg["max_days"]):
            raise config.ConfigError(
                f"{where}: until {until} is more than {cfg['max_days']} days ahead: acknowledge "
                "for as long as the reason lasts, and again if it lasts longer"
            )
        key = identity(entry)
        if key in seen:
            raise config.ConfigError(f"{where}: {entry['alert']} with these labels is listed twice")
        seen.add(key)
    return cfg


def identity(entry):
    """The alert and labels an entry applies to, as a sorted tuple."""
    return tuple(sorted({"alertname": entry["alert"], **(entry.get("matchers") or {})}.items()))


def day_end(day):
    """Unix time of the end of DAY (a date), local time: the next day's midnight."""
    nxt = day + datetime.timedelta(days=1)
    return int(time.mktime((nxt.year, nxt.month, nxt.day, 0, 0, 0, 0, 0, -1)))


def rfc3339(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def unix(text):
    """Unix time of an RFC 3339 time as Alertmanager writes it (Z, maybe fractions)."""
    text = str(text).replace("Z", "+00:00")
    head, _, tail = text.partition(".")
    if tail:  # fractions of any length: Python before 3.11 takes only 3 or 6 digits
        offset = tail[next((i for i, c in enumerate(tail) if c in "+-"), len(tail)) :]
        text = head + offset
    return int(datetime.datetime.fromisoformat(text).timestamp())


def comment(entry):
    return f"{entry['reason'].strip()} (alertmanager_acknowledged, until {entry['until']})"


def wanted(cfg, now):
    """[(entry, silence body)] of the entries in effect at NOW: their day not yet over."""
    out = []
    for entry in cfg["acknowledged"]:
        ends = day_end(parse_day(entry["until"], "acknowledged"))
        if ends <= now:
            continue
        body = {
            "matchers": [
                {"name": k, "value": v, "isRegex": False, "isEqual": True} for k, v in identity(entry)
            ],
            "endsAt": rfc3339(ends),
            "createdBy": CREATOR,
            "comment": comment(entry),
        }
        out.append((entry, body))
    return out


def past(cfg, now):
    """The entries whose day is over."""
    return [e for e in cfg["acknowledged"] if day_end(parse_day(e["until"], "acknowledged")) <= now]


def shape(silence):
    """What decides whether a silence is the one wanted: labels, end, comment."""
    matchers = tuple(
        sorted(
            (m.get("name"), m.get("value"), bool(m.get("isRegex")), m.get("isEqual", True))
            for m in silence.get("matchers") or []
        )
    )
    return matchers, unix(silence["endsAt"]), silence.get("comment", "")


def holding(silences):
    return [s for s in silences if (s.get("status") or {}).get("state") in HOLDING]


def plan(cfg, silences, now):
    """[(text, ("expire", id) | ("create", body))]: the steps that make Alertmanager hold
    exactly the acknowledged silences; [] when it does."""
    ours = [s for s in holding(silences) if s.get("createdBy") == CREATOR]
    steps, kept = [], set()
    for entry, body in wanted(cfg, now):
        want = shape(body)
        match = next((s for s in ours if s["id"] not in kept and shape(s) == want), None)
        if match:
            kept.add(match["id"])
        else:
            steps.append(
                (f"acknowledge {label(entry)} until {entry['until']}: {entry['reason']}", ("create", body))
            )
    for s in ours:
        if s["id"] not in kept:
            names = ", ".join(f"{m.get('name')}={m.get('value')}" for m in s.get("matchers") or [])
            steps.insert(
                0,
                (
                    f"expire the acknowledgement {names} ({s['id']}): no longer listed as it is",
                    ("expire", s["id"]),
                ),
            )
    return steps


def label(entry):
    labels = entry.get("matchers") or {}
    return entry["alert"] + (
        " (" + ", ".join(f"{k}={v}" for k, v in sorted(labels.items())) + ")" if labels else ""
    )


class Alertmanager:
    """Alertmanager's v2 API, each call bounded by TIMEOUT seconds."""

    def __init__(self, url, timeout=TIMEOUT, auth=None, ca=None):
        self.url, self.timeout = url.rstrip("/"), timeout
        try:
            self.tls = ssl.create_default_context(cafile=ca) if ca else None
        except (OSError, ssl.SSLError) as e:
            raise Error(f"{ca}: no CA to check {self.url} with: {e}") from None
        self.auth = "Basic " + base64.b64encode(auth.encode()).decode() if auth else None

    def _call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.auth:
            req.add_header("Authorization", self.auth)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.tls) as resp:  # noqa: S310
                text = resp.read()
        except urllib.error.HTTPError as e:
            with e:
                why = e.read().decode(errors="replace").strip()[:200] or e.reason
            raise Error(f"{self.url}{path}: HTTP {e.code}: {why}") from None
        except (OSError, http.client.HTTPException) as e:
            raise Error(f"{self.url}: {getattr(e, 'reason', None) or e or type(e).__name__}") from None
        try:
            return json.loads(text) if text.strip() else None
        except ValueError as e:
            raise Error(f"{self.url}{path}: unreadable JSON: {e}") from None

    def silences(self):
        reply = self._call("GET", "/api/v2/silences")
        if not isinstance(reply, list):
            raise Error(f"{self.url}/api/v2/silences: not a list of silences")
        return reply

    def groups(self):
        """The groups of alerts firing now, but for those acknowledged (a silence) or
        explained by another (an inhibition): each its labels, receiver and alerts."""
        path = "/api/v2/alerts/groups?active=true&silenced=false&inhibited=false"
        reply = self._call("GET", path)
        if not isinstance(reply, list):
            raise Error(f"{self.url}{path}: not a list of groups")
        return reply

    def names(self):
        """The names of every alert it holds, the acknowledged and the explained too."""
        reply = self._call("GET", "/api/v2/alerts")
        if not isinstance(reply, list):
            raise Error(f"{self.url}/api/v2/alerts: not a list of alerts")
        return {(a.get("labels") or {}).get("alertname") for a in reply}

    def create(self, body):
        self._call("POST", "/api/v2/silences", {**body, "startsAt": rfc3339(int(time.time()))})

    def expire(self, sid):
        self._call("DELETE", f"/api/v2/silence/{sid}")


def entry_labels(entry):
    """An entry's labels in the metrics: the alert, its matchers and its day."""
    return {
        "alertname": entry["alert"],
        "matchers": ", ".join(f"{k}={v}" for k, v in identity(entry) if k != "alertname"),
        "until": str(entry["until"]),
    }


def metrics(cfg, silences, now):
    values = {}
    for entry, _ in wanted(cfg, now):
        values[
            prom.key("deepops_alert_acknowledged_info", **entry_labels(entry), reason=entry["reason"].strip())
        ] = 1
    values[prom.key("deepops_alert_acknowledged_past")] = len(past(cfg, now))
    for entry in past(cfg, now):
        values[prom.key("deepops_alert_acknowledged_past_info", **entry_labels(entry))] = 1
    by_hand = [s for s in holding(silences) if s.get("createdBy") != CREATOR]
    values[prom.key("deepops_alert_silences_by_hand")] = len(by_hand)
    for s in by_hand:
        values[
            prom.key(
                "deepops_alert_silence_by_hand_info",
                id=str(s.get("id", "")),
                matchers=", ".join(
                    sorted(f"{m.get('name')}={m.get('value')}" for m in s.get("matchers") or [])
                ),
                created_by=str(s.get("createdBy", "")),
                until=str(s.get("endsAt", "")),
                comment=str(s.get("comment", "")).strip(),
            )
        ] = 1
    values[prom.key("deepops_alert_acknowledged_last_success_timestamp_seconds")] = int(now)
    return prom.render(values)


def read_auth(path):
    """USER:PASSWORD from PATH (the first line), None without one."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            auth = f.readline().strip()
    except OSError as e:
        raise Error(f"{path}: {e.strerror}") from None
    if ":" not in auth:
        raise Error(f"{path}: not USER:PASSWORD")
    return auth


def main(argv=None, api=Alertmanager):
    args = (sys.argv if argv is None else argv)[1:]
    check = args[2:] == ["--check"]
    if not (len(args) == 2 or (check and len(args) == 3)) or args[1] not in ("apply", "metrics"):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN
    if check and args[1] != "apply":
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(args[0])
        am = api(cfg["alertmanager_url"], auth=read_auth(cfg.get("auth_file")), ca=cfg.get("ca_file"))
        now = time.time()
        silences = am.silences()
        if args[1] == "metrics":
            write_atomic(cfg["textfile"], metrics(cfg, silences, now))
            return OK
        for text, (action, what) in plan(cfg, silences, now):
            print(text)
            if not check:
                am.expire(what) if action == "expire" else am.create(what)
        for entry in past(cfg, now):
            print(f"alert-acknowledged: {label(entry)}: its day {entry['until']} is over; take it out of "
                  "alertmanager_acknowledged", file=sys.stderr)  # fmt: skip
        return OK

    return run_main("alert-acknowledged", body)


if __name__ == "__main__":
    sys.exit(main())
