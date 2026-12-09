"""cluster_tools.prom: the textfile format, escaping and the round trip."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import files, prom  # noqa: E402


class Prom(unittest.TestCase):
    def test_series_escapes_label_values(self):
        self.assertEqual(prom.series("m", {"p": 'a"b\\c\nd'}, 1), 'm{p="a\\"b\\\\c\\nd"} 1')

    def test_render_is_sorted_and_parse_inverts_it(self):
        values = {prom.key("b", x="2"): 3, prom.key("a"): 1, prom.key("b", x='q"uote'): 4}
        text = prom.render(values)
        self.assertEqual(text.splitlines()[0], "a{} 1")
        self.assertEqual(prom.parse(text), {k: str(v) for k, v in values.items()})

    def test_a_label_may_have_any_name(self):
        """host-evidence writes a label called "name" (as node_exporter's unit series) and
        reads its own file back: the first failed unit on a host ended every later run."""
        values = {prom.key("m", name="a.service", labels="b", self="c"): 1}
        self.assertEqual(prom.parse(prom.render(values)), {k: str(v) for k, v in values.items()})

    def test_a_name_that_is_not_utf8_is_written_with_its_bytes_shown(self):
        """A file name's bytes that are no UTF-8 come from os as surrogates, which no text
        file takes: one folder named so stopped the scratch purge's metrics and the weekly
        disk scan, whoever made it."""
        odd = os.fsdecode(b"run\xff")
        line = prom.series("m", {"path": odd}, 1)
        self.assertEqual(line, 'm{path="run\\\\xff"} 1')
        self.assertEqual(prom.parse(line + "\n"), {prom.key("m", path="run\\xff"): "1"})
        self.assertEqual(prom.label_value("a\ud800"), "a\\\\ud800", "a lone surrogate os never makes")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.prom")
            files.write_textfile(path, prom.render({prom.key("m", path=odd): 1}))
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), 'm{path="run\\\\xff"} 1\n')

    def test_parse_skips_comments(self):
        self.assertEqual(prom.parse("# HELP m x\n# TYPE m gauge\nm{} 2\n"), {prom.key("m"): "2"})


if __name__ == "__main__":
    unittest.main()
