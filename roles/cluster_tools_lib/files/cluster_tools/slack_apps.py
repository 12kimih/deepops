"""slack_apps: each of the cluster's Slack apps kept as the manifest the deploy writes for it.

    slack-apps CONFIG [--check] [--strict] [--pending NAME]

CONFIG (roles/slack_apps) names the token file of the site's manager app (a user token
with app_configurations:read and :write, of a person who owns the apps), the bot token's
file ("" for none), the directory of the apps and the textfile. An app is a file there,
<name>.json, written by the role that writes its manifest (roles/slack_defaults,
tasks/app_manifest.yml):

    {"label": "cluster bot", "id": "A0123ABCD", "from_bot": false, "manifest": {...}}

id "" with from_bot true finds the app from the bot token (auth.test, then bots.info,
which needs users:read). For each app the run reads Slack's copy (apps.manifest.export)
and, where it differs from the manifest (drift()), replaces it (apps.manifest.update)
and says what changed; an app the manager does not manage yet is connected to it first
(apps.connectManager). New scopes take effect only once the app is reinstalled, which
the run says when the scopes were among what differed (Slack's own permissions_updated
says true for an update that changed no scope, 2026-12-16). The daily timer and each
deploy of an app's role run it, so an app edited by hand in Slack, or one a deploy did
not reach, comes back within a day (a renamed command went unanswered for two days,
2026-12-15).

    --check         read Slack and change nothing, connect nothing, write no metrics: what
                    would change (an app not managed yet shows its whole manifest)
    --pending NAME  read the app NAME's file from standard input: a preview's, not written
    --strict        exit non-zero when Slack refused an app (the deploy); without it that is
                    a metric (the timer, whose next try would be refused too)

The textfile (and its kept copy, roles/textfile_keep), written whole each run:

    slack_app_kept{app}                     1 Slack's copy is the manifest now, else 0
    slack_app_problem{app, problem}         1 why it could not be kept: Slack's error
                                            code, no_answer, or no_app_id
    slack_app_drift_settings{app}           the settings that differed before the run
    slack_apps_last_success_timestamp_seconds

Exit status (cluster_tools.exits): 0 ok; 2 a config or an app's file it cannot use, or
(--strict) Slack refused; 3 Slack did not answer. No token is printed.
Python 3.9 or newer, standard library only.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from . import config, slack
from .cli import run_main
from .exits import CANNOT_RUN, OK, UNKNOWN
from .files import listed, write_textfile
from .prom import key, render

CONFIG_KEYS = {
    "manager_token_file": str,
    "bot_token_file": str,
    "apps_dir": str,
    "textfile": str,
    "kept": str,
}
APP_KEYS = {"label": str, "id": str, "from_bot": bool, "manifest": dict}
NAME = re.compile(r"[a-z_][a-z0-9_]*")
APP_ID = re.compile(r"A[A-Z0-9]+")
NOT_MANAGED = "app_not_owned_by_manager_app"
# The manager app's methods, each with the user scope its token needs (the manager app's
# manifest: docs/slurm-cluster/cluster-bot.md); the bot token's scopes are the cluster bot's.
MANAGER_SCOPES = {
    "apps.manifest.export": "app_configurations:read",
    "apps.connectManager": "app_configurations:write",
    "apps.manifest.update": "app_configurations:write",
}
NO_ANSWER, NO_APP_ID = "no_answer", "no_app_id"
# Where a manifest keeps its scopes: a drift there is new scopes, the token's after a reinstall.
SCOPES_PATH = "oauth_config.scopes"
REINSTALL = (
    "[WARNING] Its scopes changed: reinstall the app from its OAuth & Permissions page so its token has them."
)
TOKEN_HELP = (
    "slack_manager_token is the manager app's user token (app_configurations:read and :write), "
    "of a person who owns this app"
)


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS)
    for name in ("manager_token_file", "apps_dir", "textfile"):
        if not os.path.isabs(cfg[name]):
            raise config.ConfigError(f"{path}: {name}: {cfg[name]!r} is no absolute path")
    for name in ("bot_token_file", "kept"):
        if cfg[name] and not os.path.isabs(cfg[name]):
            raise config.ConfigError(f"{path}: {name}: {cfg[name]!r} is no absolute path")
    return cfg


def app(text, where):
    """The app in TEXT (its file's JSON); ConfigError naming WHERE when it is no app."""
    try:
        entry = json.loads(text)
    except ValueError as e:
        raise config.ConfigError(f"{where}: not JSON: {e}") from None
    if not isinstance(entry, dict) or set(entry) != set(APP_KEYS):
        raise config.ConfigError(f"{where}: an app is {{{', '.join(APP_KEYS)}}}")
    for name, kind in APP_KEYS.items():
        if not isinstance(entry[name], kind):
            raise config.ConfigError(f"{where}: {name} is not a {kind.__name__}")
    if entry["id"] and not APP_ID.fullmatch(entry["id"]):
        raise config.ConfigError(f"{where}: id {entry['id']!r} is no app ID (A...)")
    if not entry["id"] and not entry["from_bot"]:
        raise config.ConfigError(f"{where}: no id, and not found from the bot (from_bot)")
    return entry


def apps(directory, pending=None, pending_text=""):
    """{name: app} of DIRECTORY's files, PENDING's from PENDING_TEXT instead of its file. A
    directory that cannot be read raises: taken for one without apps, none would be kept and
    the run a success."""
    out = {}
    for path in map(Path, listed(directory, ".json")):
        if path.stem != pending:
            out[path.stem] = app(path.read_text(), path)
    if pending is not None:
        out[pending] = app(pending_text, f"{pending} (pending)")
    for name in out:
        if not NAME.fullmatch(name):
            raise config.ConfigError(f"{directory}: {name!r} is no app name (lowercase, digits, underscores)")
    return dict(sorted(out.items()))


def _empty(value):
    return value is None or value is False or value == "" or value == [] or value == {}


def _same_list(ours, theirs):
    def as_key(item):
        return json.dumps(item, sort_keys=True)

    return sorted(map(as_key, ours)) == sorted(map(as_key, theirs))


def drift(ours, theirs, path=""):
    """The dotted paths where THEIRS (apps.manifest.export's manifest) differs from OURS.
    A key one side lacks counts as an empty value there (Slack's export states settings
    the deploy's manifest leaves at their default, and adds its _metadata); a list is a
    set (scopes, redirect URLs and commands in any order)."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        out = []
        for name in sorted(set(ours) | set(theirs)):
            if not path and name == "_metadata":
                continue
            where = f"{path}.{name}" if path else name
            if name not in theirs:
                out += [] if _empty(ours[name]) else [where]
            elif name not in ours:
                out += [] if _empty(theirs[name]) else [where]
            else:
                out += drift(ours[name], theirs[name], where)
        return out
    if isinstance(ours, list) and isinstance(theirs, list):
        return [] if _same_list(ours, theirs) else [path]
    if _empty(ours) and _empty(theirs):
        return []
    return [] if ours == theirs else [path]


class Unkept(Exception):
    """An app that could not be kept; PROBLEM is the metric's word for why."""

    def __init__(self, problem, message):
        super().__init__(message)
        self.problem = problem


def _problem(error):
    """The metric's word for a Slack Error: Slack's own code, or no_answer."""
    return re.sub(r"[^a-z0-9_]", "_", error.code.lower())[:64] if error.code else NO_ANSWER


def app_id(entry, bot):
    """The app's A... ID: its own, or the bot token's app's (auth.test, bots.info)."""
    if entry["id"]:
        return entry["id"]
    if bot is None:
        raise Unkept(NO_APP_ID, "its ID is not known (no bot token to find it from)")
    try:
        found = bot.call("bots.info", bot=bot.call("auth.test").get("bot_id") or "")
    except slack.Error as e:
        raise Unkept(NO_APP_ID, f"its ID is not known ({e})") from None
    found = (found.get("bot") or {}).get("app_id") or ""
    if not APP_ID.fullmatch(found):
        raise Unkept(NO_APP_ID, "its ID is not known (the bot token's bot names no app)")
    return found


def keep(entry, manager, bot=None, check=False):
    """What keeping ENTRY as its manifest did (with CHECK: would do), as a dict: id, drift
    (the settings that differed), connected, updated, scopes_changed, and problem
    and error when it could not be kept."""
    out = {"id": "", "drift": [], "connected": False, "updated": False, "scopes_changed": False,
           "problem": "", "error": ""}  # fmt: skip
    try:
        out["id"] = app_id(entry, bot)
        try:
            theirs = manager.call("apps.manifest.export", app_id=out["id"])
        except slack.Error as e:
            if e.code != NOT_MANAGED:
                raise
            out["connected"] = True
            if check:
                theirs = {}  # connected by the real run; its whole manifest shows meanwhile
            else:
                manager.call("apps.connectManager", app_id=out["id"])
                theirs = manager.call("apps.manifest.export", app_id=out["id"])
        out["drift"] = drift(entry["manifest"], theirs.get("manifest") or {})
        if out["drift"] and not check:
            manager.call("apps.manifest.update", app_id=out["id"], manifest=json.dumps(entry["manifest"]))
            out["updated"] = True
            out["scopes_changed"] = any(p.startswith(SCOPES_PATH) for p in out["drift"])
    except Unkept as e:
        out["problem"], out["error"] = e.problem, str(e)
    except slack.Error as e:
        out["problem"], out["error"] = _problem(e), f"{e}. {TOKEN_HELP}"
    return out


def said(entry, result, check=False):
    """What the run says of one app: a line, with the reinstall warning when due."""
    name = f"The {entry['label']} app" + (f" ({result['id']})" if result["id"] else "")
    if result["problem"]:
        return f"{name} could not be kept as its manifest: {result['error']}"
    if not result["drift"]:
        return f"{name} is its manifest."
    first = ""
    if result["connected"]:
        first = f"{'would be' if check else 'was'} connected to the manager app and "
    verb = "would take" if check else "now has"
    line = f"{name} {first}{verb} its manifest's {', '.join(result['drift'])}."
    return f"{line} {REINSTALL}" if result["scopes_changed"] else line


def metrics(results, now):
    """{prom key: value} of {name: result}."""
    values = {key("slack_apps_last_success_timestamp_seconds"): int(now)}
    for name, result in results.items():
        values[key("slack_app_kept", app=name)] = 0 if result["problem"] else 1
        values[key("slack_app_drift_settings", app=name)] = len(result["drift"])
        if result["problem"]:
            values[key("slack_app_problem", app=name, problem=result["problem"])] = 1
    return values


def _token(path):
    try:
        return Path(path).read_text().strip()
    except OSError as e:
        raise config.ConfigError(f"{path}: cannot be read: {e.strerror}") from None


def run(cfg, check=False, strict=False, pending=None, pending_text="", now=None, client=slack.Slack):
    """Keep every app of CFG; the exit status."""
    declared = apps(cfg["apps_dir"], pending, pending_text)
    manager = client(_token(cfg["manager_token_file"]))
    bot = client(_token(cfg["bot_token_file"])) if cfg["bot_token_file"] else None
    results = {name: keep(entry, manager, bot, check) for name, entry in declared.items()}
    for name, result in results.items():
        print(said(declared[name], result, check), file=sys.stderr if result["problem"] else sys.stdout)
    if not check:
        now = time.time() if now is None else now
        write_textfile(cfg["textfile"], render(metrics(results, now)), cfg["kept"])
    problems = {r["problem"] for r in results.values() if r["problem"]}
    # Not answered passes: the unit runs again (deepops_calendar_retry), the deploy fails.
    if NO_ANSWER in problems:
        return UNKNOWN
    return CANNOT_RUN if strict and problems else OK


def main(argv=None):
    ap = argparse.ArgumentParser(prog="slack-apps", description=__doc__.split("\n")[0])
    ap.add_argument("config")
    ap.add_argument("--check", action="store_true", help="read Slack, change nothing, write no metrics")
    ap.add_argument("--strict", action="store_true", help="exit non-zero when Slack refused an app")
    ap.add_argument("--pending", metavar="NAME", help="read the app NAME's file from standard input")
    args = ap.parse_args(argv)
    if args.pending is not None and not NAME.fullmatch(args.pending):
        ap.error(f"--pending {args.pending!r} is no app name")
    return run_main(
        "slack-apps",
        lambda: run(
            load_config(args.config),
            check=args.check,
            strict=args.strict,
            pending=args.pending,
            pending_text=sys.stdin.read() if args.pending is not None else "",
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
