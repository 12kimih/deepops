#!/usr/bin/env python3
"""cluster_tools.state with a database (configure): the named documents live there, their
files moved in once; every other path stays its file. The mariadb client is a stand-in
that keeps the table in a JSON file and takes only the statements the module sends."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import state  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402

FAKE = r"""#!/usr/bin/env python3
import json, os, re, sys
table = os.environ["FAKE_TABLE"]
rows = json.load(open(table)) if os.path.exists(table) else {}
sql = sys.stdin.read().strip().removesuffix(";")
with open(table + ".log", "a") as log:
    log.write(sql + "\n")
unhex = lambda h: bytes.fromhex(h).decode()
if sql == "SELECT name FROM documents":
    print("\n".join(rows))
elif m := re.fullmatch(r"SELECT HEX\(doc\) FROM documents WHERE name = UNHEX\('([0-9a-f]*)'\)", sql):
    doc = rows.get(unhex(m.group(1)))
    if doc is not None:
        print(doc.encode().hex().upper())
elif m := re.fullmatch(r"REPLACE INTO documents \(name, doc\) VALUES \(UNHEX\('([0-9a-f]*)'\), UNHEX\('([0-9a-f]*)'\)\)", sql):
    rows[unhex(m.group(1))] = unhex(m.group(2))
    json.dump(rows, open(table, "w"))
else:
    sys.exit(f"unexpected statement: {sql}")
"""


class StateDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        client = bin_dir / "mariadb"
        client.write_text(FAKE)
        client.chmod(client.stat().st_mode | stat.S_IXUSR)
        self.table = self.dir / "table.json"
        self.env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_TABLE": str(self.table)}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.addCleanup(self.restore)

    def restore(self):
        state.configure(None)
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def db(self, *paths):
        return {
            "database": "cluster_bot",
            "socket": "/run/mysqld/mysqld.sock",
            "documents": [str(p) for p in paths],
        }

    def rows(self):
        return {k: json.loads(v) for k, v in json.loads(self.table.read_text()).items()}

    def test_a_file_is_moved_in_once(self):
        pending = self.dir / "requests-pending.json"
        pending.write_text(json.dumps({"r1": {"who": "alice"}}))
        state.configure(self.db(pending, self.dir / "bans-seen.json"))
        self.assertEqual(self.rows(), {"requests-pending.json": {"r1": {"who": "alice"}}})
        pending.write_text(json.dumps({"r2": {}}))
        state.configure(self.db(pending))
        self.assertEqual(
            self.rows()["requests-pending.json"], {"r1": {"who": "alice"}}, "the database's stays"
        )

    def test_the_documents_are_read_and_written_there(self):
        seen = self.dir / "bans-seen.json"
        state.configure(self.db(seen))
        self.assertEqual(state.read(seen, {"none": True}), {"none": True})
        with state.locked(seen, {}) as doc:
            doc["10.0.0.1"] = 'it\'s "quoted"; DROP TABLE documents; -- 한글'
        self.assertFalse(seen.exists(), "no file is written")
        self.assertEqual(state.read(seen, {}), {"10.0.0.1": 'it\'s "quoted"; DROP TABLE documents; -- 한글'})
        state.write(seen, {"a": 1})
        self.assertEqual(self.rows()["bans-seen.json"], {"a": 1})

    def test_a_document_longer_than_an_argument_may_be(self):
        """Linux takes no argument over 128 KiB: the ban list as hex passed it, and every
        ban round failed from then on."""
        seen = self.dir / "bans-seen.json"
        state.configure(self.db(seen))
        doc = {f"192.0.2.{i % 256}/{i}": "a" * 60 for i in range(4000)}
        state.write(seen, doc)
        self.assertEqual(state.read(seen, {}), doc)

    def test_a_failed_change_writes_nothing_unless_partial(self):
        seen = self.dir / "bans-seen.json"
        state.configure(self.db(seen))
        state.write(seen, {"a": 1})
        with self.assertRaises(RuntimeError), state.locked(seen, {}) as doc:
            doc["b"] = 2
            raise RuntimeError
        self.assertEqual(state.read(seen, {}), {"a": 1})
        with self.assertRaises(RuntimeError), state.locked(seen, {}, partial=True) as doc:
            doc["b"] = 2
            raise RuntimeError
        self.assertEqual(state.read(seen, {}), {"a": 1, "b": 2})

    def test_a_database_that_does_not_answer_is_no_empty_document(self):
        seen = self.dir / "bans-seen.json"
        state.configure(self.db(seen))
        os.environ["FAKE_TABLE"] = str(self.dir / "missing" / "table.json")
        with self.assertRaises(state.StateError):
            state.read(seen, {})

    def test_other_paths_stay_files(self):
        prefs = self.dir / "prefs.json"
        state.configure(self.db(self.dir / "bans-seen.json"))
        state.write(prefs, {"muted": ["bob"]}, mode=0o644)
        self.assertEqual(json.loads(prefs.read_text()), {"muted": ["bob"]})
        self.assertNotIn("prefs.json", self.rows() if self.table.exists() else {})

    def test_a_document_that_cannot_be_written_is_named_and_stays(self):
        """The error named no file, or the temporary one, which nobody finds."""
        prefs = self.dir / "own" / "prefs.json"
        state.write(prefs, {"a": 1})
        for call in ("fsync", "replace"):
            full = OSError(28, "No space left on device")
            with mock.patch.object(os, call, side_effect=full), self.assertRaises(OSError) as error:
                state.write(prefs, {"a": 2})
            self.assertEqual(error.exception.filename, prefs, call)
        self.assertEqual(
            (json.loads(prefs.read_text()), os.listdir(prefs.parent)), ({"a": 1}, ["prefs.json"])
        )
        self.assertEqual(prefs.stat().st_mode & 0o777, 0o600)

    def test_names_must_be_one_each_and_the_database_plain(self):
        with self.assertRaises(ConfigError):
            state.configure(self.db(self.dir / "a" / "x.json", self.dir / "b" / "x.json"))
        with self.assertRaises(ConfigError):
            state.configure({**self.db(), "database": "bot; DROP"})

    def test_without_a_database_the_files(self):
        seen = self.dir / "bans-seen.json"
        state.configure({})
        state.write(seen, {"a": 1})
        self.assertEqual(json.loads(seen.read_text()), {"a": 1})
        self.assertFalse(self.table.exists())


if __name__ == "__main__":
    unittest.main()
