"""user_path_check: when the suite runs again, what it says, and what is kept of it."""

import hashlib
import json
import os

import world
from devices import broken_configs, config
from judge import NOW, Case

BOOT = "/proc/sys/kernel/random/boot_id"
DAY = 86400
CONFIG = {
    "suite": ["suite", "--tiers", "local"],
    "state_dir": "state",
    "textfile": "prom/paths.prom",
    "watched": ["packages", "record.json", "gone"],
    "period_days": 7,
    "timeout": 5,
}
SUITE = {
    "ok": True,
    "checks": [
        {"name": "login", "status": "ok", "reason": ""},
        {"name": "module", "status": "skip", "reason": "none"},
    ],
}
FAILED = {
    "ok": False,
    "checks": [
        {"name": "login", "what": "the environment of a login", "status": "fail", "reason": "no 셸"},
        {"name": 'a "job"', "what": 'a "job" 셸', "status": "fail", "reason": "exit 1\nline"},
        {"name": "module", "status": "ok"},
    ],
}


def fingerprint(boot, watched):
    """The digest of a host as the program's words say: each path, then the digest of its content
    or of what stands for it."""
    whole = hashlib.sha256()
    for path, said in ((BOOT, boot), *watched):
        whole.update(path.encode() + b"\0" + hashlib.sha256(said).digest())
    return whole.hexdigest()


SEEN = fingerprint(
    b"boot-1\n", (("packages", b"a 1\nb 2\n"), ("record.json", b"{}"), ("gone", b"FileNotFoundError"))
)


def cases():
    out = []

    def plain(name, args, files, script=None, boot="boot-1\n", **kw):
        said = script if script is not None else f"cat <<'EOF'\n{json.dumps(SUITE)}\nEOF\n"
        write = 'for a in "$@"; do [ "$last" != --textfile ] || echo "deepops_user_paths_ok{} 1" >"$a"; last=$a; done\n'
        spec = {
            "mounts": {"/proc": "proc"},
            "dirs": ["state"],
            "programs": {"suite": ("" if said.startswith("#") else write) + said},
        }
        given = {BOOT[1:]: boot, "packages": "a 1\nb 2\n", "record.json": "{}", **files}
        out.append(
            Case(
                name,
                "user_path_check",
                args,
                {},
                world.files(spec, **{k: v for k, v in given.items() if v is not None}),
                through=world.THROUGH,
                fakes="",
                **kw,
            )
        )

    def add(name, state=None, script=None, keys=None, files=None, **kw):
        kept = (
            {}
            if state is None
            else {"state/state.json": state if isinstance(state, str) else json.dumps(state)}
        )
        plain(
            name,
            ("config.json",),
            {**config(**{**CONFIG, **(keys or {})}), **kept, **(files or {})},
            script,
            **kw,
        )

    failing = f"cat <<'EOF'\n{json.dumps(FAILED, ensure_ascii=False)}\nEOF\nexit 1\n"
    for args in ((), ("config.json", "x"), ("-h",), ("none.json",)):
        plain(f"arguments {args}", args, config(**CONFIG))
    for name, keys in {
        "suite": {"suite": "x"},
        "watched": {"watched": "x"},
        "suite of null": {"suite": None},
        "watched of nothing": {"watched": None},
    }.items():
        plain(f"a wrong {name}", ("config.json",), config(**{**CONFIG, **keys}))
    lists = {"suite": ["suite"], "watched": []}
    broken_configs(plain, ("config.json",), {k: v for k, v in CONFIG.items() if k not in lists}, {
        "whole": lists, "a timeout of a fraction": {**lists, "timeout": 1.5}, "a period of a text": {**lists, "period_days": "7"},
    }, written=("textfile", "state_dir"))  # fmt: skip
    add("the first look")
    add("the first look, failing", script=failing)
    held = {"ran_on": SEEN, "ran_at": NOW - 60, "steps": {}, "seen": SEEN}

    def fault(runs, what="modules"):
        return {"what": what, "why": "why", "runs": runs}

    states = {
        "nothing changed": held, "changed, first seen now": {**held, "ran_on": "x", "seen": "y"}, "changed, seen before": {**held, "ran_on": "x"}, "the last run failed": {**held, "steps": {"login": fault(1)}}, "failed often": {**held, "steps": {"login": fault(41), "a": fault(2)}}, "another step failed": {**held, "steps": {"a": fault(1)}},
        "failed and changed": {**held, "steps": {"login": fault(2)}, "ran_on": "x", "seen": "y"}, "just before the period": {**held, "ran_at": NOW - 7 * DAY + 1}, "at the period": {**held, "ran_at": NOW - 7 * DAY}, "without a time": {k: v for k, v in held.items() if k != "ran_at"}, "of nothing": {}, "damaged": "{", "empty": "",
        "with more in it": {"other": [1, 2.5, None, "가"], **held}, "a time to come": {**held, "ran_at": NOW + DAY}, "of an earlier version": {**held, "ran_on": "x", "failed": {"z": "1"}, "failures": 1},
    }  # fmt: skip
    for name, state in states.items():
        add(f"a state: {name}", state)
        add(f"a state: {name}, the suite failing", state, failing)
    due = {**held, "ran_on": "x"}
    for period in (0, 0.5, 0.123456789, 1e-9, 30, 7.25, 1000000):
        add(f"a period of {period}", {**held, "ran_at": NOW - DAY}, keys={"period_days": period})
    changes = {
        "another boot": {"boot": "boot-2\n"},
        "another package": {"files": {"packages": "a 2\n"}},
        "a file there now": {"files": {"gone": ""}},
        "a file gone": {"files": {"record.json": None}},
        "a directory for a file": {"files": {"record.json": None, "record.json/x": ""}},
    }
    for name, change in changes.items():
        add(f"the host with {name}", held, **change)

    def large(top, size=1 << 20, at=1_700_000_000_123_456_789):
        with open(top / "packages", "wb") as f:
            f.truncate(size)
        os.utime(top / "packages", ns=(at, at))

    by_time = fingerprint(
        b"boot-1\n",
        (("packages", b"1700000000123456789"), ("record.json", b"{}"), ("gone", b"FileNotFoundError")),
    )
    add("a large file by its change", {**held, "ran_on": by_time, "seen": by_time}, prepare=large)
    add(
        "a file one byte below that",
        {**held, "ran_on": by_time, "seen": by_time},
        prepare=lambda top: large(top, (1 << 20) - 1),
    )
    add("a file nobody may read", held, prepare=lambda top: (top / "packages").chmod(0))
    for watched in ([], ["packages", "packages"], ["가"], ["./packages"]):
        add(f"watching {watched}", held, keys={"watched": watched})
    said = {
        "no JSON": "echo Traceback; echo 'why not' >&2; exit 1", "nothing": "exit 3", "no checks": "echo '{}'", "a list": "echo '[]'", "a long error": "printf 'x%.0s' {1..500} >&2; echo 끝 >&2; exit 2", "no check": "echo '{\"checks\": []}'",
        "too slow": "sleep 9", "a word before": f"echo x; echo '{json.dumps(SUITE)}'", "no words for a step": "echo '{\"checks\": [{\"name\": \"a\", \"status\": \"fail\", \"reason\": \"1\"}]}'", "no status": "echo '{\"checks\": [{\"name\": \"a\"}]}'", "a reason that is a number": "echo '{\"checks\": [{\"name\": \"a\", \"what\": \"it\", \"status\": \"fail\", \"reason\": 5}]}'", "one step twice": "echo '{\"checks\": [{\"name\": \"a\", \"what\": \"it\", \"status\": \"fail\", \"reason\": \"1\"}, {\"name\": \"a\", \"what\": \"it\", \"status\": \"fail\", \"reason\": \"2\"}]}'",
        "killed": "kill -9 $$", "no textfile": f"# none\necho '{json.dumps(SUITE)}'",
    }  # fmt: skip
    for name, script in said.items():
        add(f"the suite: {name}", due, script, keys={"timeout": 1} if name == "too slow" else None)
    add("no suite", due, keys={"suite": ["/none/suite"]})
    add("a suite that cannot run", due, keys={"suite": ["./packages", "x"]})
    add(
        "the suite's figures of an earlier run",
        held,
        files={"state/suite.prom": "deepops_user_paths_ok{} 0\nodd line\n"},
    )
    add("a state_dir made here", keys={"state_dir": "a/b"}, script="# x\nexit 1")
    add("a textfile that cannot be", held, keys={"textfile": "packages/x.prom"})
    add("a state that cannot be", held, keys={"state_dir": "packages"})
    return out


BREAKS = [
    ("user_path_check", 'return "the host changed" if state.get("seen") == seen else ""', 'return "the host changed"'),
    ("user_path_check", 'if state.get("steps"):', 'if len(state.get("steps", {})) > 1:'),
    ("user_path_check", ">= period_days * DAY", "> period_days * DAY"),
    ("user_path_check", "size < 1 << 20", "size <= 1 << 20"),
    ("user_path_check", 'str(path).encode() + b"\\0"', "str(path).encode()"),
    ("user_path_check", "for path in [boot_id, *watched]:", "for path in [*watched]:"),
    ("user_path_check", "said = type(e).__name__.encode()", 'said = b"OSError"'),
    ("user_path_check", ".strip()[-300:]", ".strip()[:300]"),
    ("user_path_check", 'if c["status"] == "fail"', 'if c["status"] != "ok"'),
    ("user_path_check", '.get("runs", 0) + 1', '.get("runs", 1) + 1'),
    ("user_path_check", "before.get(step, {})", "next(iter(before.values()), {})"),
    ("user_path_check", 'what=said["what"]', "what=step"),
    ("user_path_check", "{period_days:g}", "{period_days}"),
    ("user_path_check", "return suite_text + prom.render(values)", "return prom.render(values)"),
    ("user_path_check", 'in state.get("steps", {}).items()', 'in list(state.get("steps", {}).items())[:1]'),
    ("user_path_check", '    state["seen"] = seen', '    state["seen"] = state.get("seen") or seen'),
]  # fmt: skip
