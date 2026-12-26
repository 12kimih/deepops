"""bash 5.2 (Rocky Linux 10's sh, 5.2.26) prints a function's command substitution back
wrongly when a here-document sits in the middle of a list there, `x=$([ -n "$a" ] && cmd
<<'E' || true`: the function fails with "syntax error near unexpected token `||'" as it
runs, which `bash -n` does not say. bash 5.1 and 5.3 and dash take it. os-updates-metrics
ended so on Rocky Linux 10 (2026-12-26). Give the command and its here-document a function
of their own."""

import re
import sys
import unittest

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import shell_scripts  # noqa: E402

INSIDE = re.compile(r"""\$\([^)]*(?:&&|\|\|)[^)]*<<-?\s*(['"]?)\w+\1[^)]*(?:&&|\|\|)""")


class Heredoc(unittest.TestCase):
    def test_what_the_pattern_takes(self):
        self.assertTrue(INSIDE.search('x=$([ -n "$a" ] && python3 - "$a" 2>/dev/null <<\'PY\' || true'))
        self.assertFalse(INSIDE.search("x=$(cat <<'PY' || true"), "no list before it")
        self.assertFalse(INSIDE.search("x=$(true && cat <<'PY'"), "none after it")
        self.assertFalse(INSIDE.search('x=$(f "$a") && cat <<EOF || true'))

    def test_no_here_document_amid_a_list_in_a_command_substitution(self):
        offenders, scanned = [], 0
        for path, text in shell_scripts():
            scanned += 1
            for number, line in enumerate(text.splitlines(), 1):
                if INSIDE.search(line) and not line.lstrip().startswith("#"):
                    offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
        self.assertGreater(scanned, 5, "the scan found the repository's scripts")
        self.assertEqual(offenders, [], "give the command and its here-document a function of their own")


if __name__ == "__main__":
    unittest.main()
