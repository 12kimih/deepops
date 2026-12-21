"""The Korean glossary (scripts/deepops/terms_ko.yml): one word for each thing people
read, in every text the repositories keep (Slack messages, DMs, the bot, reports,
comments, docs, tests): this repository's here, the site config's in its own commit hook
(terms.py --site), each at its own commit. The owner asked for it on 2026-11-27, after "GPU를
쓰지 않는 잡" read as a CPU-only job and "기다리는 잡" sat beside "대기 중인 잡". The user
docs apply the same list from site.json (scripts/docs/site_facts.py terms)."""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import retired_names  # noqa: E402
import terms  # noqa: E402
from cluster_tools import disk_report, rules, usage_report  # noqa: E402

ENTRIES = terms.load()


class Glossary(unittest.TestCase):
    def test_no_refused_variant_is_left_here(self):
        self.assertEqual(terms.scan(), [], "use the glossary's word (scripts/deepops/terms_ko.yml)")

    def test_the_site_config_is_judged_as_committed_never_by_its_checkout(self):
        """A check that read the shared config clone failed every session until the owner
        synced it (2026-11-27): the site is read at the rev its hook names, from git."""
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            subprocess.run(["git", "init", "-q", tmp], check=True)
            (site / "a.md").write_text("대기 중인 잡\n")
            subprocess.run([*git, "add", "a.md"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "a"], check=True)
            (site / "a.md").write_text("기다리는 잡\n")  # in the checkout only
            env = {"DEEPOPS_CONFIG_DIR": tmp, "DEEPOPS_SITE_REV": ""}
            with unittest.mock.patch.dict("os.environ", env):
                self.assertEqual(terms.scan_site(), [], "HEAD passes; the unstaged edit is not read")
                subprocess.run([*git, "add", "a.md"], check=True)
                tree = subprocess.run(
                    [*git, "write-tree"], capture_output=True, text=True, check=True
                ).stdout.strip()
                env["DEEPOPS_SITE_REV"] = tree
                with unittest.mock.patch.dict("os.environ", env):
                    self.assertEqual(len(terms.scan_site()), 1, "the staged tree, as the hook names it")

    def test_the_site_config_names_no_retired_command(self):
        """The site config's hook refuses a retired command's name (no
        text sends people to a command that is gone), as deepops' and the docs' own checks."""
        old, new = next(iter(retired_names.RETIRED.items()))
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            subprocess.run(["git", "init", "-q", tmp], check=True)
            (Path(tmp) / "a.md").write_text(f"`{old}`로 확인합니다.\n`{old}.py`, #{old}\n")
            subprocess.run([*git, "add", "a.md"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "a"], check=True)
            with unittest.mock.patch.dict("os.environ", {"DEEPOPS_CONFIG_DIR": tmp, "DEEPOPS_SITE_REV": ""}):
                self.assertEqual(terms.scan_site(), [f"config/a.md:1: {old!r} -> {new}"])

    def test_each_word_passes_every_entry_that_applies_where_it_does(self):
        for e in ENTRIES:
            for other in ENTRIES:
                if other["scope"] and other["scope"] != e["scope"]:
                    continue  # a scoped rule refuses a word only on its paths
                for p in other["patterns"] + other["title_patterns"]:
                    self.assertIsNone(p.search(e["use"]), f"{e['use']!r} refused by {p.pattern!r}")

    def test_the_variants_are_caught_and_their_words_pass(self):
        caught = {
            "GPU를 쓰지 않는 잡": "GPU 유휴 잡",
            "할당받은 GPU를 쓰지 않는 잡": "GPU 유휴 잡",
            "6시간 동안 GPU를 쓰지 않은 잡": "할당받은 GPU를 6시간 동안 쓰지 않은 잡",
            "기다리는 잡": "대기 중인 잡",
            "대기 잡의 우선순위": "대기 중인 잡의 우선순위",
            "돌던 잡은 계속 돕니다": "실행 중이던 잡은 계속 실행됩니다",
            "환경변수": "환경 변수",
            "명단에 추가": "명부에 추가",
            "한 노드에 먼저 실행": "한 노드에서 먼저 실행",
            "`config`에 적어도": "`config`에 적더라도",
            "idle GPU jobs": "jobs leaving their GPUs idle",
            "SSH 공개 키": "SSH 공개키",
            "새 Slurm 잡은 제출되지 않습니다": "새 Slurm 잡을 제출할 수 없습니다",
            "오래 쉬는 GPU": "GPU 유휴 잡",
            "로그인 노드 제한": "로그인 노드 한도",
            "쉰 GPU시간": "GPU 유휴 시간",
            "90 GPU시간 쉼 (75%)": "유휴 90 (75%)",
            "2/4 쉬는 중": "2/4 유휴",
            "쉼: 사용률이 0%였던 시간": "GPU 유휴 시간: 사용률이 0%였던 시간",
            "확인 없이 진행하는 모드에서도": "자동 승인 모드에서도",
            "쓸 수 없는 노드 3대": "중단 노드 3대",
            "사용 불가 노드": "중단 노드",
            "경고 수준을 넘은 사용량": "경고 수준 초과 사용자",
            "경고 수준 초과 사용량": "경고 수준 초과 사용자",
            "명부 외 계정": "시스템 및 기타 계정",
            "중단 노드 (drain, down)": "중단 노드",
            "정리하면 좋을 폴더": "정리 후보 폴더",
            "명부에 없는 계정": "시스템 및 기타 계정",
            "매시간 고칩니다": "매시간 갱신됩니다",
            "봇이 늘 최신으로 고쳐 두는 글": "봇이 늘 최신으로 갱신하는 글",
            "하루 한 메시지를 매시간 고쳐 쓰고": "하루 한 메시지를 매시간 갱신하고",
            "사람별 점유": "사용자별 점유",
            "**Slurm 잡 알림**": "**잡 알림**",
            "| 계정 이름 |": "| 아이디 |",
            "사용자별 자원 제한": "사용자별 자원 한도",
        }
        for old, new in caught.items():
            self.assertFalse(
                any(
                    p.search(f"`config/` 안의 파일을 {verb}")
                    for e in ENTRIES
                    for p in e["patterns"]
                    for verb in ("고칩니다", "고쳐 주세요")
                ),  # fmt: skip
                "editing a file stays 고치다",
            )
            self.assertTrue(any(p.search(old) for e in ENTRIES if not e["scope"] for p in e["patterns"]), old)
            self.assertFalse(
                any(p.search(new) for e in ENTRIES if not e["scope"] for p in e["patterns"]), new
            )

    def test_translationese_is_refused_and_its_correct_neighbours_pass(self):
        """Each wording the style guide marks as checked (docs/deepops/korean-style.md), and
        the correct sentences closest to it: a check that cries wolf gets its pattern cut."""

        def refused(text):
            return bool(terms.check_texts(ENTRIES, [("a.md", text)]))

        for text in (
            "자동으로 취소되어집니다",
            "화면에 보여지는 값",
            "둘로 나뉘어진 노드",
            "관리자에 의해 취소된 잡",
            "잡을 제출함에 있어서",
            "잡 제출에 있어 주의할 점",
            "급하고 피할 수 없이 필요할 때만",
            "같은 때에 실행되는 잡",
            "둘 가운데 한 곳",
            "'내 잡 가운데'",
            "권한을 가지고 있습니다",
            "두 계정을 모두 갖습니다",
            "여러 개를 요청하는 것이 가능합니다",
            "GPU를 필요로 하는 잡",
            "등록하지 않으면 안 됩니다",
            "한도가 남았음에도 불구하고",
            "성공적으로 저장되었습니다",
            "현재 점검 중에 있습니다",
            "금번 점검",
            "익일 재개",
            "상기 내용",
        ):
            self.assertTrue(refused(text), text)
        for text in (
            "취소되어 지금은 실행되지 않습니다",
            "설정을 보여 줍니다",
            "법에 의해 보호됩니다",
            "메모리 위에 있어 잡의 메모리로 셉니다",
            "`/home`에 있어서 모든 노드에서 보입니다",
            "설정은 한 파일의 관리에 있어요",
            "화면 가운데 버튼",
            "표는 가운데 정렬",
            "한가운데 있는 노드",
            "데이터를 가지고 나갈 때",
            "모든 조건을 갖춘 잡",
            "같은 때 시작한 잡",
            "가능한 것이 없으면",
            "필요한 만큼 요청하세요",
            "로그인하지 않으면 안 보입니다",
            "목록 중에 있는 파일",
            "VPN을 통해 접속합니다",
            "요청에 대한 응답",
            "종료일로부터 30일 뒤",
        ):
            self.assertFalse(refused(text), text)

    def test_the_style_guide_marks_exactly_what_the_glossary_refuses(self):
        """korean-style.md's table says which wordings are checked: a marked row is refused
        by the glossary, an unmarked one is not, and what either says to write passes."""

        def refused(text):
            return any(p.search(text) for e in ENTRIES if not e["scope"] for p in e["patterns"])

        guide = (ROOT / "docs/deepops/korean-style.md").read_text()
        table = guide.split("| 피할 표현 | 쓸 표현 | 검사 |", 1)[1].split("\n\n", 1)[0]
        rows = [[c.strip() for c in r.strip("|").split("|")] for r in table.strip().splitlines()[1:]]
        self.assertGreater(len(rows), 15)
        for wrong, right, mark in rows:
            self.assertIn(mark, ("O", ""), wrong)
            for text in wrong.split(", "):
                self.assertEqual(refused(text), mark == "O", text)
            self.assertFalse(refused(right), right)

    def test_a_scoped_entry_applies_on_its_paths_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "roles/cluster_bot").mkdir(parents=True)
            bot, docs = root / "roles/cluster_bot/x.py", root / "guide.md"
            bot.write_text("새 프로젝트\n")
            docs.write_text("uv 새 프로젝트\n")
            found = terms.violations(ENTRIES, [bot, docs], root)
        self.assertEqual([v.split(":")[0] for v in found], ["roles/cluster_bot/x.py"])

    def titled(self, rel, text):
        return terms.title_violations(ENTRIES, rel, text.split("\n"))

    def test_one_thing_has_one_name_in_titles_and_sentences(self):
        """The 2026-11-27 split (중단 노드 in a title, 쓸 수 없는 노드 in
        a sentence) is retired; the word is the same in both, the other name refused."""
        for text in ("## 중단 노드\n\n중단 노드는 잡을 받지 않습니다.\n", 'x = f"평균 {DOWN_TITLE} {n}대"\n'):
            path = "a.py" if text.startswith("x") else "a.md"
            self.assertEqual(terms.check_texts(ENTRIES, [(path, text)]), [], text)
        for text in ("## 쓸 수 없는 노드\n", "쓸 수 없는 노드는 잡을 받지 않습니다.\n"):
            self.assertTrue(terms.check_texts(ENTRIES, [("a.md", text)]), text)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.yml"
            path.write_text("terms:\n  - use: a b\n    title: c\n    not: [d]\n    why: x\n")
            with self.assertRaisesRegex(ValueError, "one word per thing"):
                terms.load(path)

    def test_the_cards_labels_are_titles(self):
        """cluster_tools.cards builds every report (2026-11-27): its header, part label and
        fact label are titles, also when the label sits on the call's next line."""
        self.assertTrue(self.titled("a.py", 'b = cards.part("설정 바꾸는 법", x)\n'))
        self.assertTrue(self.titled("a.py", 'b = cards.part(\n    "설정 바꾸는 법",\n    x,\n)\n'))
        self.assertTrue(self.titled("a.py", '        ("설정 바꾸는 법", "3대", "warn"),\n'))
        self.assertTrue(self.titled("a.py", 'b = cards.title("규정이 바뀝니다")\n'))
        self.assertFalse(self.titled("a.py", 'b = cards.part(f"{DOWN_TITLE} (drain)", x)\n'))

    def test_a_title_ends_no_sentence_unless_its_file_is_exempt(self):
        self.assertTrue(self.titled("a.md", "# 사용 규정이 바뀝니다\n"))
        self.assertTrue(self.titled("a.py", 'field("p", "어디에 둘까요", {})\n'))
        self.assertFalse(self.titled("a.md", "# 사용 규정 변경 안내\n"))
        self.assertFalse(
            self.titled("a.md", "## 로그인 노드 사용 규칙 (중요)\n"), "a parenthetical is no ending"
        )
        self.assertFalse(self.titled("a.md", "## GPU 유휴 잡 { #old-anchor }\n"), "an old anchor is no text")
        self.assertTrue(
            self.titled("a.md", "## 설정이 바뀝니다 { #old }\n"), "the title before it still counts"
        )
        self.assertFalse(self.titled("a.md", "```bash\n# 확인합니다\n```\n"), "a comment in code is no title")
        exempt = ENTRIES.titles["exempt"][0]["path"]
        self.assertFalse(self.titled(exempt, "### 밖에서 접속이 안 돼요\n"))

    def test_the_title_idioms_have_their_nouns_in_titles_only(self):
        self.assertTrue(self.titled("a.md", "| 명령 | 하는 일 |\n|---|---|\n"))
        self.assertTrue(self.titled("a.md", "## 설정을 바꾸는 법\n"))
        self.assertFalse(
            self.titled("a.md", "| 명령 | 역할 |\n|---|---|\n| a | 잡이 하는 일을 보여 줍니다 |\n")
        )

    def test_the_rules_that_act_on_a_person_have_the_glossarys_titles(self):
        """Usage, the bot and the docs title each rule alike."""

        def found(title):
            return terms.check_texts(ENTRIES, [("a.md", f"## {title}\n")])

        old = ("쉬는 GPU", "스크래치 정리", "공유 스토리지 I/O", "낼 수 있는 잡 수", "구성원 기간")
        for title in old:
            self.assertTrue(found(title), title)
        words = {e["use"] for e in ENTRIES}
        for title in (r.title for r in rules.RULES):
            self.assertIn(title, words)
            self.assertFalse(found(title), title)
        self.assertFalse(found("공유 스토리지 I/O 줄이기"), "the old title alone")

    def test_an_entry_needs_a_word_variants_and_a_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.yml"
            path.write_text("terms:\n  - use: a\n    not: [b]\n")
            with self.assertRaises(ValueError):
                terms.load(path)

    def test_the_reports_name_is_the_glossarys(self):
        self.assertEqual(usage_report.IDLE_JOB, terms.term(ENTRIES, "idle_job"))
        for e in filter(lambda e: e.get("code"), ENTRIES):
            module = next(m for m in (usage_report, disk_report, rules) if hasattr(m, e["code"]))
            self.assertEqual(getattr(module, e["code"]), e["use"], f"{module.__name__}.{e['code']}")

    def test_the_user_docs_get_the_same_list(self):
        spec = importlib.util.spec_from_file_location("site_facts", ROOT / "scripts/docs/site_facts.py")
        sf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sf)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            (config / "group_vars").mkdir(parents=True)
            out = sf.public(sf.facts(config))["terms"]
        self.assertEqual(out, terms.public(ENTRIES))
        self.assertEqual(sf.public(sf.facts(config))["titles"], terms.public_titles(ENTRIES))
        self.assertNotIn("patterns", out[0], "plain data: the docs compile it themselves")


if __name__ == "__main__":
    unittest.main()
