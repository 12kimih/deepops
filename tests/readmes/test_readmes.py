"""scripts/docs/readmes.py: a README and its Korean translation say the same."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))
import readmes  # noqa: E402

ENGLISH = """# Thing

**English** | [한국어](README.ko.md)

Read [the guide](guide.md) before [the index](https://docs.example.org/).

## What is here

| Path | Contents |
|---|---|
| `guide.md` | The guide |

## Repositories

| Repository | Contents | Visibility |
|---|---|---|
| thing | This repository | Public |

## Use

1. Run it.

   ```bash
   run --now   # at once
   ```

| A | B |
|---|---|
| one | two |

## Documentation

| Guide | For |
|---|---|
| [the guide](guide.md) | Everyone |
"""
KOREAN = """# Thing

[English](README.md) | **한국어**

[목록](https://docs.example.org/)보다 [안내](guide.md)를 먼저 읽으세요.

## 저장소 내용

| 경로 | 내용 |
|---|---|
| `guide.md` | 안내 |

## 관련 저장소

| 저장소 | 내용 | 공개 범위 |
|---|---|---|
| thing | 이 저장소 | 공개 |

## 쓰기

1. 실행합니다.

   ```bash
   run --now   # 바로
   ```

| 가 | 나 |
|---|---|
| 하나 | 둘 |

## 문서

| 가이드 | 대상 |
|---|---|
| [안내](guide.md) | 모두 |
"""


class Pair(unittest.TestCase):
    def check(self, english=ENGLISH, korean=KOREAN):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "guide.md").write_text("x")
            for name, text in (("README.md", english), ("README.ko.md", korean)):
                if text is not None:
                    (root / name).write_text(text, encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                status = readmes.main([d])
            return status, out.getvalue() + err.getvalue()

    def test_a_translation_passes(self):
        self.assertEqual(self.check(), (0, ""))

    def test_what_only_one_language_has_is_found(self):
        for part, change in (
            ("headings", ("## Use", "## Use\n\n### More")),
            ("code blocks", ("run --now", "run --later")),
            ("links", ("[the guide](guide.md)", "the guide")),
            ("table rows", ("| one | two |", "| one | two |\n| three | four |")),
        ):
            with self.subTest(part=part):
                status, said = self.check(english=ENGLISH.replace(*change))
                self.assertEqual(status, 1)
                self.assertIn(f"{part}, number ", said)

    def test_each_file_alone(self):
        for change, want in (
            (("Run it.", "Run it — now."), "README.md:21: an em dash"),
            (("Run it.", "Pages 1–2."), "README.md:21: an en dash"),
            (("Run it.", "Run·it."), "README.md:21: a middle dot"),
            (("Run it.", "실행."), "README.md:21: Hangul"),
            (("**English** | ", ""), "README.md:3: not the language switch"),
        ):
            with self.subTest(want=want):
                status, said = self.check(english=ENGLISH.replace(*change))
                self.assertEqual(status, 1)
                self.assertIn(want, said)

    def test_every_readme_has_the_one_layout(self):
        last = "| [the guide](guide.md) | Everyone |\n"
        for change, want in (
            (("## Repositories", "## Repos"), "README.md: no `## Repositories` after"),
            (
                ("| Guide | For |", "| Read | Why |"),
                "README.md: `## Documentation` opens with no table headed Guide | For",
            ),
            ((last, last + "\n## License\n\nMIT.\n\n## Extra\n"), "only Contributing and License, not Extra"),
        ):
            with self.subTest(want=want):
                status, said = self.check(english=ENGLISH.replace(*change))
                self.assertEqual(status, 1)
                self.assertIn(want, said)
        own = (ENGLISH.replace("## Documentation", "## More\n\n## Documentation"),
               KOREAN.replace("## 문서", "## 더\n\n## 문서"))  # fmt: skip
        self.assertEqual(self.check(*own), (0, ""), "its own sections between")

    def test_a_link_to_a_missing_file_is_found_and_its_anchor_is_not_read(self):
        status, said = self.check(
            ENGLISH.replace("guide.md", "gone.md#a"), KOREAN.replace("guide.md", "gone.md#a")
        )
        self.assertEqual(status, 1)
        self.assertIn("README.md: links to gone.md, which is not there", said)
        self.assertEqual(
            self.check(ENGLISH.replace("guide.md", "guide.md#a"), KOREAN.replace("guide.md", "guide.md#a"))[
                0
            ],
            0,
        )

    def test_the_site_config_once_it_has_both(self):
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.dict(os.environ, {"DEEPOPS_CONFIG_DIR": f"{d}/config"}),
        ):
            for name in (d, f"{d}/config"):
                Path(name).mkdir(exist_ok=True)
                Path(name, "guide.md").write_text("x")
                Path(name, "README.md").write_text(ENGLISH, encoding="utf-8")
            Path(d, "README.ko.md").write_text(KOREAN, encoding="utf-8")
            self.assertEqual(readmes.main(["--site", d]), 0)
            Path(d, "config", "README.ko.md").write_text("# Other\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(readmes.main(["--site", d]), 1)
            self.assertIn("config/README.ko.md", out.getvalue())

    def test_a_missing_translation_is_said(self):
        status, said = self.check(korean=None)
        self.assertEqual(status, 2)
        self.assertIn("no README.ko.md", said)


if __name__ == "__main__":
    unittest.main()
