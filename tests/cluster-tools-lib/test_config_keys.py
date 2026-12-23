"""A config key leaves a cluster tool through CONFIG_RETIRED, never by deletion
(cluster_tools.config says why).

2026-11-29: scratch_space dropped burst_files, burst_share and burst_window from its keys.
The package reaches every host before the role that rewrites its config, so the new tool
refused gpu8's config, still written with them, and cluster-tools.yml stopped there. This
compares each tool's accepted keys with those of the commit the change goes onto: a key
accepted there must still be, or be retired, or have been retired for RETIRED_KEEP_DAYS.

The other way round it stopped a controller on 2026-12-16: the bill's config needed a new
key (energy) the one written before did not have. A key a tool did not know there is
optional, with the default that keeps what the older config meant.

2026-12-24: a source of the usage report (an entry of its config's list) lost its mounts,
which only a tool's outermost keys were compared for. A section's keys, <NAME>_KEYS as a
set or a dict (a tuple is a record's fields, no config), leave through <NAME>_RETIRED."""

import ast
import datetime
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "roles/cluster_tools_lib/files/cluster_tools"
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import importlib  # noqa: E402

from cluster_tools import config  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

# A tool's config, and a section of one a module of its own reads (usage_bill: bill).
NEEDED = ("CONFIG_KEYS", "KEYS")
NAMES = (*NEEDED, "CONFIG_OPTIONAL", "OPTIONAL", "CONFIG_RETIRED")


def schema(source):
    """{name: {key: value or None}} of NAMES in SOURCE, a module's text, read without
    running it: string keys of dict literals, through ** of another module-level dict."""
    tree = ast.parse(source)
    assigned = {
        node.targets[0].id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }

    def keys(value, seen=()):
        out = {}
        if isinstance(value, ast.Dict):
            for k, v in zip(value.keys, value.values):
                if k is None and isinstance(v, ast.Name) and v.id in assigned and v.id not in seen:
                    out.update(keys(assigned[v.id], seen + (v.id,)))
                elif isinstance(k, ast.Constant) and isinstance(k.value, str):
                    out[k.value] = v.value if isinstance(v, ast.Constant) else None
        return out

    return {name: keys(assigned[name]) for name in NAMES if name in assigned}


def sections(source):
    """{name: {"CONFIG_KEYS": keys, "CONFIG_RETIRED": {key: day}}} of the sections inside a
    config SOURCE, a module's text, checks: its <name>_KEYS and <name>_RETIRED."""
    out = {}
    for node in ast.parse(source).body:
        if not (
            isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
        ):
            continue
        found = re.fullmatch(r"([A-Z_]+)_(KEYS|RETIRED)", node.targets[0].id)
        if not found or found[1] == "CONFIG" or not isinstance(node.value, (ast.Set, ast.Dict)):
            continue
        value = node.value
        if isinstance(value, ast.Set):
            table = {k.value: None for k in value.elts if isinstance(k, ast.Constant)}
        else:
            table = {k.value: v.value if isinstance(v, ast.Constant) else None
                     for k, v in zip(value.keys, value.values) if isinstance(k, ast.Constant)}  # fmt: skip
        out.setdefault(found[1], {})[f"CONFIG_{found[2]}"] = table
    return {name: tables for name, tables in out.items() if "CONFIG_KEYS" in tables}


def accepted(found):
    return set().union(*(found.get(n, {}) for n in NAMES))


def newly_needed(before, after):
    """Keys AFTER cannot do without and BEFORE did not know: no config written until now
    has them."""
    return sorted(set().union(*(after.get(n, {}) for n in NEEDED)) - accepted(before))


def lost_keys(before, after, today):
    """Keys BEFORE accepted that AFTER does not, other than ones BEFORE had retired for
    RETIRED_KEEP_DAYS or more: [(key, why)]."""
    out = []
    for key in sorted(accepted(before) - accepted(after)):
        day = before.get("CONFIG_RETIRED", {}).get(key)
        if day:
            age = (today - datetime.date.fromisoformat(day)).days
            if age >= config.RETIRED_KEEP_DAYS:
                continue
            out.append((key, f"retired {day}, kept until {config.RETIRED_KEEP_DAYS} days have passed"))
        else:
            out.append((key, "deleted: move it to CONFIG_RETIRED with today's date"))
    return out


def git(*args):
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def base_commit():
    """The commit this tree's changes go onto: where HEAD left origin/main, or HEAD's
    parent on origin/main itself; None without that history (a copy, a shallow clone)."""
    head, main = git("rev-parse", "HEAD"), git("rev-parse", "--verify", "-q", "origin/main")
    if not head or not main:
        return None
    if head == main:
        return git("rev-parse", "--verify", "-q", "HEAD~1")
    return git("merge-base", "HEAD", "origin/main")


def tools():
    found = [ROOT / p for p in sorted(tracked(f"{PACKAGE}/*.py"))]
    return [p for p in found if any(schema(p.read_text()).get(n) for n in NEEDED)]


def modules():
    return [ROOT / p for p in sorted(tracked(f"{PACKAGE}/*.py"))]


class Reader(unittest.TestCase):
    def test_the_reader_sees_the_sections_inside_a_config(self):
        found = {
            f"{p.stem}.{name}": tables for p in modules() for name, tables in sections(p.read_text()).items()
        }
        self.assertIn("site_usage.SOURCE", found)
        self.assertGreaterEqual(len(found), 6, "a table written another way is not compared")
        for where, tables in found.items():
            module, name = where.split(".")
            live = importlib.import_module(f"cluster_tools.{module}")
            self.assertEqual(set(tables["CONFIG_KEYS"]), set(getattr(live, f"{name}_KEYS")), where)

    def test_the_reader_sees_what_each_tool_defines(self):
        for path in tools():
            module = importlib.import_module(f"cluster_tools.{path.stem}")
            found = schema(path.read_text())
            for name in NAMES:
                if hasattr(module, name):
                    self.assertEqual(
                        set(found.get(name, {})), set(getattr(module, name)), f"{path.name} {name}"
                    )


class Retired(unittest.TestCase):
    def test_a_retired_key_is_neither_needed_nor_read_and_has_its_day(self):
        today = datetime.date.today()
        for path in tools():
            found = schema(path.read_text())
            retired = found.get("CONFIG_RETIRED", {})
            if not retired:
                continue
            self.assertFalse(set(retired) & (set(found.get("CONFIG_KEYS", {})) | set(found.get("CONFIG_OPTIONAL", {}))),
                             f"{path.name}: a key retired and still read")  # fmt: skip
            for key, day in retired.items():
                self.assertLessEqual(datetime.date.fromisoformat(day), today, f"{path.name}: {key}")
            self.assertRegex(
                path.read_text(),
                r"require\([^)]*CONFIG_RETIRED",
                f"{path.name}: hands require() its retired keys",
            )

    def test_a_sections_retired_key_is_not_read_and_has_its_day(self):
        today = datetime.date.today()
        for path in modules():
            text = path.read_text()
            for name, tables in sections(text).items():
                retired = tables.get("CONFIG_RETIRED", {})
                self.assertFalse(set(retired) & set(tables["CONFIG_KEYS"]), f"{path.name}: {name}")
                for key, day in retired.items():
                    self.assertLessEqual(datetime.date.fromisoformat(day), today, f"{path.name}: {key}")
                if retired:
                    self.assertRegex(text, rf"without\([^)]*{name}_RETIRED", f"{path.name}: drops them")

    def test_require_takes_a_retired_key_and_hands_it_to_nothing(self):
        import json
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump({"a": 1, "old": 2}, f)
            f.flush()
            self.assertEqual(config.require(f.name, {"a": int}, retired={"old": "2026-11-29"}), {"a": 1})
            with self.assertRaises(config.ConfigError):
                config.require(f.name, {"a": int})

    def test_the_comparison_catches_a_deleted_key_and_lets_an_old_retired_one_go(self):
        today = datetime.date(2027, 3, 1)
        old = {"CONFIG_KEYS": {"a": None, "burst": None}}
        self.assertEqual([k for k, _ in lost_keys(old, {"CONFIG_KEYS": {"a": None}}, today)], ["burst"])
        retired = {"CONFIG_KEYS": {"a": None}, "CONFIG_RETIRED": {"burst": "2026-11-29"}}
        self.assertEqual(lost_keys(old, retired, today), [], "retired, not lost")
        self.assertEqual(
            lost_keys(retired, {"CONFIG_KEYS": {"a": None}}, today), [], "past the period: may go"
        )
        self.assertEqual(len(lost_keys(retired, {"CONFIG_KEYS": {"a": None}}, datetime.date(2026, 12, 1))), 1)


class History(unittest.TestCase):
    def test_no_key_leaves_a_tool_except_through_retirement(self):
        base = base_commit()
        if base is None:
            self.skipTest("no origin/main history here (scripts/push.sh and CI have it)")
        today, offenders = datetime.date.today(), []
        for path in tools():
            rel = path.relative_to(ROOT).as_posix()
            before = git("show", f"{base}:{rel}")
            if before is None:
                continue  # a tool new since the base
            for key, why in lost_keys(schema(before), schema(path.read_text()), today):
                offenders.append(f"{path.name}: {key}: {why}")
        self.assertEqual(offenders, [], f"keys a deployed config may still hold (base {base[:10]})")

    def test_no_key_leaves_a_section_except_through_retirement(self):
        base = base_commit()
        if base is None:
            self.skipTest("no origin/main history here (scripts/push.sh and CI have it)")
        today, offenders = datetime.date.today(), []
        for path in modules():
            before = git("show", f"{base}:{path.relative_to(ROOT).as_posix()}")
            now = sections(path.read_text())
            for name, tables in sections(before or "").items():
                for key, why in lost_keys(tables, now.get(name, {}), today):
                    why = why.replace("CONFIG_RETIRED", f"{name}_RETIRED")
                    offenders.append(f"{path.name}: {name}: {key}: {why}")
        self.assertEqual(offenders, [], f"keys a deployed config may still hold (base {base[:10]})")

    def test_it_would_have_caught_a_sources_mounts(self):
        before = sections('SOURCE_KEYS = {"name": str, "mounts": list}')["SOURCE"]
        day = datetime.date(2026, 12, 24)
        after = 'SOURCE_KEYS = {"name": str}'
        self.assertEqual([k for k, _ in lost_keys(before, sections(after)["SOURCE"], day)], ["mounts"])
        after += '\nSOURCE_RETIRED = {"mounts": "2026-12-24"}'
        self.assertEqual(lost_keys(before, sections(after)["SOURCE"], day), [])

    def test_no_tool_needs_a_key_no_config_has_yet(self):
        base = base_commit()
        if base is None:
            self.skipTest("no origin/main history here (scripts/push.sh and CI have it)")
        offenders = []
        for path in tools():
            before = git("show", f"{base}:{path.relative_to(ROOT).as_posix()}")
            if before is None:
                continue  # a tool new since the base: its config comes with it
            offenders += [
                f"{path.name}: {key}" for key in newly_needed(schema(before), schema(path.read_text()))
            ]
        self.assertEqual(offenders, [], "optional, with a default, while older configs lack it")

    def test_a_new_key_is_caught_only_where_it_is_needed(self):
        before = {"KEYS": {"dir": None}}
        self.assertEqual(newly_needed(before, {"KEYS": {"dir": None, "energy": None}}), ["energy"])
        self.assertEqual(newly_needed(before, {"KEYS": {"dir": None}, "OPTIONAL": {"energy": ""}}), [])

    def test_it_would_have_caught_the_burst_keys(self):
        before, after = (
            git("show", f"3c2e953b:{PACKAGE}/scratch_space.py"),
            git("show", f"23f1059f:{PACKAGE}/scratch_space.py"),
        )
        if before is None or after is None:
            self.skipTest("the 2026-11-29 commits are not in this history")
        lost = lost_keys(schema(before), schema(after), datetime.date(2026, 11, 29))
        self.assertEqual([k for k, _ in lost], ["burst_files", "burst_share", "burst_window"])


if __name__ == "__main__":
    unittest.main()
