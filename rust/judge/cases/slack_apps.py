"""slack_apps: each app's manifest against Slack's copy of it."""

import json

from judge import Case
from slack_stub import Fault, World

MANIFEST = {"display_information": {"name": "Cluster bot"}, "features": {"bot_user": {"always_online": True}, "slash_commands": [{"command": "/a", "url": ""}, {"command": "/b"}]},
            "oauth_config": {"scopes": {"bot": ["chat:write", "commands"]}, "redirect_urls": []}, "settings": {"socket_mode_enabled": True, "token_rotation_enabled": False}}  # fmt: skip
APP = {"label": "cluster bot", "id": "A1", "from_bot": False, "manifest": MANIFEST}
REFUSED = "app_not_owned_by_manager_app"


def changed(**changes):
    """MANIFEST with the dotted (a__b) keys of CHANGES put in, None taken out."""
    made = json.loads(json.dumps(MANIFEST))
    for path, value in changes.items():
        *walk, last = path.split("__")
        at = made
        for key in walk:
            at = at.setdefault(key, {})
        at[last] = value
    return made


class Cases:
    def __init__(self):
        self.found = []

    def add(
        self,
        name,
        apps=None,
        slack=None,
        args=(),
        config=None,
        files=None,
        faults=(),
        managed=("A1", "A2"),
        stdin="",
        text=None,
        env=None,
    ):
        """APPS {file name: app or its text}; SLACK {ID: Slack's copy}."""
        world = World(manifests={"A1": MANIFEST} if slack is None else slack, managed=managed, faults=faults)
        given = {
            "manager_token_file": "{dir}/manager",
            "bot_token_file": "{dir}/bot",
            "apps_dir": "{dir}/apps",
            "textfile": "{dir}/metrics/apps.prom",
            "kept": "{dir}/kept/apps.prom",
            **(config or {}),
        }
        held = {
            f"apps/{n}.json": a if isinstance(a, str) else json.dumps(a)
            for n, a in ({"bot": APP} if apps is None else apps).items()
        }
        self.found.append(Case(name=name, program="slack_apps", args=("{dir}/c.json", *args), server=world, stdin=stdin, env={**world.env, **(env or {})},
                               files={"c.json": json.dumps(given) if text is None else text, "manager": "xoxp-1\n", "bot": " xoxb-1\n", **held, **(files or {})}))  # fmt: skip


def drifts(add):
    add("as it is written")
    same = changed(
        features__slash_commands=[{"command": "/b"}, {"url": "", "command": "/a"}],
        oauth_config__scopes__bot=["commands", "chat:write"],
        _metadata={"major_version": 1},
        settings__org_deploy_enabled=False,
        settings__x={},
        features__y=[],
        z=None,
        w="",
    )
    add("the same in other words", slack={"A1": same})
    del same["oauth_config"]["redirect_urls"], same["settings"]["token_rotation_enabled"]
    add("the same, defaults left out", slack={"A1": same})
    differ = (("a scope", {"oauth_config__scopes__bot": ["chat:write"]}), ("a setting more", {"settings__interactivity": {"is_enabled": True}}), ("a setting other", {"display_information__name": "other", "settings__socket_mode_enabled": 1}),
              ("a kind other", {"features": [], "settings": "x"}), ("no scopes at all", {"oauth_config__scopes": None}), ("a scope twice", {"oauth_config__scopes__bot": ["chat:write", "commands", "commands"]}), ("numbers", {"n": 0, "settings__m": 1.0, "k": [1, True]}),
              ("metadata below", {"settings___metadata": {"x": 1}}), ("a name in Korean", {"display_information__name": "클러스터 봇"}))  # fmt: skip
    for name, changes in differ:
        for args in ((), ("--check",)):
            add(f"{name} {' '.join(args)}", slack={"A1": changed(**changes)}, args=args)
    add("nothing there", slack={"A1": {}})
    add(
        "two apps",
        {"bot": APP, "alerts": {**APP, "id": "A2", "label": "알림"}},
        {"A1": changed(x="y"), "A2": MANIFEST},
    )
    add("no apps", {})
    add("a directory of apps that is none", {}, files={"apps": "x"})
    add("not a manifest's file", {"bot": APP}, files={"apps/readme.txt": "x"})


def connecting(add):
    for args in ((), ("--check",), ("--strict",)):
        said = " ".join(args)
        add(f"not managed yet {said}", managed=(), args=args)
        add(f"not managed, and changed {said}", slack={"A1": {}}, managed=(), args=args)
        add(
            f"not managed, not to be connected {said}",
            managed=(),
            args=args,
            faults=[Fault("apps.connectManager", 0, error="not_allowed_token_type")],
        )
        add(f"unknown to Slack {said}", {"bot": {**APP, "id": "A9"}}, args=args)
        for method in ("apps.manifest.export", "apps.manifest.update"):
            for fault in (
                {"error": "Invalid Auth-é"},
                {"status": 500},
                {"status": 403},
                {"error": "x" * 80},
                {"body": b"[]"},
            ):
                add(
                    f"{method} {fault} {said}",
                    slack={"A1": {}},
                    args=args,
                    faults=[Fault(method, 0, **fault)],
                    files={"now": "1798240000"},
                    env={"JUDGE_NOW": "{dir}/now"},
                )
    add(
        "no manifest in the answer",
        faults=[Fault("apps.manifest.export", 0, body=b'{"ok": true, "manifest": null}')],
    )
    found = {"bot": {**APP, "id": "", "from_bot": True}}
    add("found from the bot", found)
    for name, faults in (
        ("no bot", [Fault("auth.test", 0, error="invalid_auth")]),
        ("no app", [Fault("bots.info", 0, body=b'{"ok": true, "bot": {"app_id": "x"}}')]),
        ("no answer", [Fault("bots.info", 0, body=b'{"ok": true}')]),
        ("a bot unknown", [Fault("auth.test", 0, body=b'{"ok": true}')]),
    ):
        add(f"found from the bot: {name}", found, faults=faults)
        add(f"found from the bot: {name}, strict", found, faults=faults, args=("--strict",))
    add("found from no bot", found, config={"bot_token_file": ""})
    add("found from a bot whose token is not there", found, config={"bot_token_file": "{dir}/none"})
    both = {"a": {**APP, "id": "A8"}, "b": {**APP, "id": "A2"}, "c": APP}
    add(
        "one refused, one silent, one kept",
        both,
        {"A1": MANIFEST, "A2": MANIFEST},
        args=("--strict",),
        faults=[Fault("apps.manifest.export", 1, status=400)],
    )


def calls(add):
    text = json.dumps({**APP, "label": "pending"})
    add("a pending app whose file is broken", {"bot": "{"}, args=("--pending", "bot"), stdin=text)
    for name, args, stdin in (
        ("a pending app", ("--pending", "bot"), text),
        ("a pending app that is new", ("--pending", "new", "--check"), text),
        ("a pending app that is none", ("--pending", "bot"), "{"),
        ("a pending app of a bad name", ("--pending", "Bot!"), text),
        ("a pending app of no name", ("--pending", ""), text),
    ):
        add(name, args=args, stdin=stdin)
    for args in (("-h",), ("--bogus",), ("x",), ("--pending",), ("--check=1",), ("--ch",)):
        add(f"called with {args}", args=args)
    broken = (("no JSON", "{"), ("a list", "[]"), ("a key less", json.dumps({k: v for k, v in APP.items() if k != "id"})), ("a key more", {**APP, "x": 1}), ("a label that is a number", {**APP, "label": 1}), ("a manifest that is a list", {**APP, "manifest": []}), ("from_bot in words", {**APP, "from_bot": "yes"}),
              ("an ID that is none", {**APP, "id": "B1"}), ("an ID with a line end", {**APP, "id": "A1\n"}), ("no ID", {**APP, "id": ""}))  # fmt: skip
    for name, app in broken:
        add(f"an app's file: {name}", {"bot": app})
    for name in ("Bot", "9a", "a-b", "_x", "a1_"):
        add(f"an app named {name}", {name: APP})
    for key, value in (
        ("apps_dir", "apps"),
        ("bot_token_file", "x"),
        ("kept", ""),
        ("kept", "x"),
        ("textfile", ""),
        ("manager_token_file", "{dir}/none"),
        ("manager_token_file", 1),
        ("apps_dir", "{dir}/none"),
        ("extra", 1),
    ):
        add(f"config with {key} {value!r}", config={key: value})
    add("no config", text="", args=("--check",))
    add("a textfile that cannot be written", files={"file": ""}, config={"textfile": "{dir}/file/x.prom"})


def cases():
    found = Cases()
    for part in (drifts, connecting, calls):
        part(found.add)
    return found.found


BREAKS = [
    ("slack_apps", 'if not path and name == "_metadata":', 'if name == "_metadata":'),
    ("slack_apps", 'return value is None or value is False or value == ""', 'return value is None or value == ""'),
    ("slack_apps", "return sorted(map(as_key, ours)) == sorted(map(as_key, theirs))", "return ours == theirs"),
    ("slack_apps", 'if out["drift"] and not check:', 'if out["drift"]:'),
    ("slack_apps", "if e.code != NOT_MANAGED:", "if True:"),
    ("slack_apps", "theirs = {}  # connected", 'theirs = {"manifest": entry["manifest"]}  # connected'),
    ("slack_apps", 'any(p.startswith(SCOPES_PATH)', 'any(p == SCOPES_PATH'),
    ("slack_apps", '"_", error.code.lower())[:64]', '"_", error.code)[:64]'),
    ("slack_apps", "if NO_ANSWER in problems:", "if False:"),
    ("slack_apps", "if strict and problems", "if problems"),
    ("slack_apps", "if path.stem != pending:", "if True:"),
    ("slack_apps", 'file=sys.stderr if result["problem"] else sys.stdout', "file=sys.stdout"),
    ("slack_apps", 'APP_ID.fullmatch(entry["id"])', 'APP_ID.match(entry["id"])'),
    ("slack_apps", 'if entry["id"] and not APP_ID', 'if not APP_ID'),
    ("slack_apps", 'render(metrics(results, now)), cfg["kept"])', "render(metrics(results, now)))"),
    ("files", "    except FileNotFoundError:\n        return []", "    except OSError:\n        return []"),
]  # fmt: skip
