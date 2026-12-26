"""cluster_tools.pin_watch: a pinned download compared with what its URL serves now
(2026-12-09: the installed agent rules were pinned behind the published ones, and named a
command removed days before; nothing said so)."""

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import pin_watch as pw  # noqa: E402
from cluster_tools import prom  # noqa: E402

OLD, NEW = hashlib.sha256(b"old").hexdigest(), hashlib.sha256(b"new").hexdigest()


class PinWatch(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def declare(self, name, **entry):
        (self.dir / f"{name}.json").write_text(json.dumps(entry))

    def run_it(self, served):
        """main() over the declarations, the URLs serving SERVED {url: bytes or an OSError}:
        (exit status, textfile values, stderr)."""

        def get(url):
            body = served[url]
            if isinstance(body, OSError):
                raise body
            return hashlib.sha256(body).hexdigest()

        out, err = self.dir / "out.prom", io.StringIO()
        with mock.patch.object(pw, "fetch", get), contextlib.redirect_stderr(err):
            status = pw.main([str(self.dir), str(out)])
        return status, {k: float(v) for k, v in prom.parse(out.read_text()).items()}, err.getvalue()

    def test_a_pin_the_published_file_moved_past_reads_0_with_both_digests(self):
        self.declare("rules", url="https://docs.example/a.md", sha256=OLD)
        status, values, _ = self.run_it({"https://docs.example/a.md": b"new"})
        self.assertEqual(status, 0)
        self.assertEqual(values[("pinned_download_published_matches", (("name", "rules"),))], 0)
        self.assertEqual(
            values[
                ("pinned_download_info", (("name", "rules"), ("pinned", OLD[:12]), ("published", NEW[:12])))
            ],
            1,
        )

    def test_the_pinned_file_still_published_reads_1(self):
        self.declare("rules", url="https://docs.example/a.md", sha256=OLD)
        _, values, _ = self.run_it({"https://docs.example/a.md": b"old"})
        self.assertEqual(values[("pinned_download_published_matches", (("name", "rules"),))], 1)
        self.assertEqual(values[("pinned_download_readable", (("name", "rules"),))], 1)

    def test_a_url_that_does_not_answer_is_unreadable_and_says_no_match(self):
        self.declare("rules", url="https://docs.example/a.md", sha256=OLD)
        status, values, err = self.run_it({"https://docs.example/a.md": OSError("HTTP 404 Not Found")})
        self.assertEqual(status, 0, "a metric, not a failure")
        self.assertEqual(values[("pinned_download_readable", (("name", "rules"),))], 0)
        self.assertNotIn(("pinned_download_published_matches", (("name", "rules"),)), values)
        self.assertIn("HTTP 404", err)

    def test_a_malformed_declaration_fails_the_run(self):
        for name, entry in (("Bad-Name", {"url": "https://x/", "sha256": OLD}),
                            ("plain", {"url": "http://x/", "sha256": OLD}),
                            ("ended\n", {"url": "https://x/", "sha256": OLD}),
                            ("line", {"url": "https://x/", "sha256": OLD + "\n"}),
                            ("short", {"url": "https://x/", "sha256": "abc"})):  # fmt: skip
            with self.subTest(name=name):
                for p in self.dir.glob("*.json"):
                    p.unlink()
                self.declare(name, **entry)
                status, values, err = self.run_it({})
                self.assertEqual((status, values), (1, {}))
                self.assertIn(name, err)


if __name__ == "__main__":
    unittest.main()
