"""Every text the cluster shows people is a noun phrase: titles, labels, statuses, notes, figures, the status messages, DMs, the
Home tab and the commands' output. Sentences stay only where the owner kept them, each
kind named below with its decision: forms, help, and the replies to a request (a
validation, a refusal, a result). One check over everything:

- every Korean literal in the roles' code, templates and texts (the pieces any message
  is built from, user data never being a literal), by the function it is in;
- every message the channel renderers post today, rendered (tests/cluster-bot/
  restyle_cases.py), as it reads;
- one title for every status message's top list (cards.TOP_TITLE).

A sentence end (…니다, …세요, …어요, …까요, …다.) or a clause (a condition, …면; a
clause before a noun) outside ALLOWED fails, naming the file, function and text."""

import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "tests" / "cluster-bot"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
from repo_scan import tracked  # noqa: E402

# A sentence's end: polite (…니다, …세요, …어요, …까요) or plain (…한다, …었다, …이다).
# "보다" (than) and nouns that end in 다 are no ending: the plain forms are listed.
SENTENCE = re.compile(
    r"(?:니다|세요|어요|아요|해요|까요|습니까|한다|된다|있다|없다|었다|았다|였다|이다|는다)"
    r"(?=[.!?:]?(?:\s|$|['\"`)\]*]))"
)
# A clause where a noun phrase belongs (the rows' rule, tests/cluster-tools-lib/
# test_rules.py): a condition, or a clause before a noun.
CLAUSE = re.compile(
    r"[가-힣](?:하|되|이|으|오|지|르|라|리|키|우|추|주)면(?![가-힣])|[가-힣]는 [가-힣]+ (?:없음|있음)|끝나는|이어지"
)

# Where a sentence stays, and why: (file, function) -> kind. The kinds are the owner's.
KINDS = {
    "form": "a form's words to the person filling it in stay polite sentences "
    "(forms, help and validation stay sentences)",
    "help": "help, how to ask or to get an account, stays polite sentences",
    "reply": "the reply to a person's request (a validation, a refusal, a result) stays a polite sentence",
    "earlier": "an earlier message's words, matched to be found or replaced, never shown "
    "(cluster_bot.restyle)",
}
BOT = "roles/cluster_bot/files/cluster_bot/"
ALLOWED = {
    (BOT + "accounts.py", "decide"): "reply",
    (BOT + "accounts_blocks.py", "join_form"): "form",
    (BOT + "accounts_blocks.py", "leave_form"): "form",
    (BOT + "app.py", "<module>"): "reply",  # NOT_IN_ROSTER
    (BOT + "app.py", "data_command"): "reply",
    (BOT + "app.py", "decide"): "reply",
    (BOT + "app.py", "increase_ask"): "reply",
    (BOT + "app.py", "increase_command"): "reply",
    (BOT + "app.py", "join_command"): "reply",
    (BOT + "app.py", "leave_command"): "reply",
    (BOT + "app.py", "project_command"): "reply",
    (BOT + "app.py", "project_join"): "reply",
    (BOT + "app.py", "project_manage_submit"): "reply",
    (BOT + "app.py", "project_new_submit"): "reply",
    (BOT + "app.py", "unban_command"): "reply",
    (BOT + "app.py", "unban_submit"): "reply",
    (BOT + "bans.py", "_old_list"): "earlier",
    (BOT + "bans.py", "decide"): "reply",
    (BOT + "bans_blocks.py", "unban_form"): "form",
    (BOT + "data.py", "check"): "reply",
    (BOT + "data.py", "decide"): "reply",
    (BOT + "data_blocks.py", "form"): "form",
    (BOT + "home_blocks.py", "help_text"): "help",  # an example question, as a person asks it
    (BOT + "increase.py", "decide"): "reply",
    (BOT + "increase_blocks.py", "ask_form"): "form",
    (BOT + "increase_blocks.py", "back_form"): "form",
    (BOT + "onboarding.py", "join_text"): "help",
    (BOT + "projects.py", "_project"): "reply",
    (BOT + "projects.py", "decide"): "reply",
    (BOT + "projects_blocks.py", "join_form"): "form",
    (BOT + "projects_blocks.py", "new_form"): "form",
    (BOT + "projects_blocks.py", "purpose_form"): "form",
    (BOT + "remove.py", "<module>"): "reply",  # the replies to an administrator's delete
    (BOT + "remove.py", "decide"): "reply",
    (BOT + "remove.py", "run"): "reply",
    (BOT + "restyle.py", "<module>"): "earlier",
    (BOT + "restyle.py", "said"): "earlier",
    (BOT + "sshkeys.py", "_strings"): "reply",
    (BOT + "sshkeys.py", "parse"): "reply",
}
# What people read: the roles' code, templates and texts (the docs are prose, checked for
# their titles by scripts/deepops/terms.py).
SOURCES = ("roles/*/files/**", "roles/*/templates/**", "roles/*/defaults/*.yml", "roles/*/vars/*.yml")


def _korean(text):
    return bool(re.search("[가-힣]", text))


def _flagged(text):
    """The sentence end or clause in TEXT, line by line, or None."""
    for line in text.splitlines():
        m = SENTENCE.search(line) or CLAUSE.search(line)
        if m:
            return line.strip()
    return None


def literals(path):
    """[(function, lineno, text)] of each Korean literal in the Python file PATH, its
    docstrings (English, for the code's readers) left out."""
    tree = ast.parse(path.read_text())
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    out = []

    def visit(node, fn):
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(child, ast.Constant) and isinstance(child.value, str) and id(child) not in docs:
                if _korean(child.value):
                    out.append((name, child.lineno, child.value))
            visit(child, name)

    visit(tree, "<module>")
    return out


def offenders(paths, allowed=ALLOWED):
    """["file:line function: text"] of each sentence or clause outside ALLOWED in PATHS."""
    found = []
    for path in paths:
        rel = str(path.relative_to(ROOT))
        if path.suffix == ".py":
            for fn, line, text in literals(path):
                hit = _flagged(text)
                if hit and (rel, fn) not in allowed:
                    found.append(f"{rel}:{line} {fn}: {hit}")
        elif path.suffix in (".yml", ".yaml", ".j2", ".sh", ".txt", "") and path.is_file():
            for line, row in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if row.lstrip().startswith("#") or not _korean(row):
                    continue
                hit = _flagged(row)
                if hit:
                    found.append(f"{rel}:{line}: {hit}")
    return found


def rendered():
    """{case: [text a channel renderer shows today]} (restyle_cases: every renderer that
    posts in a channel, today's code)."""
    import restyle_cases
    from cluster_tools import rich

    pkg = restyle_cases.Package("cluster_tools")
    out = {}
    for case, make in restyle_cases.CASES.items():
        make = restyle_cases.TODAY.get(case, make)
        texts = []
        for m in make(pkg):
            texts.append(m["text"])
            for b in m["blocks"]:
                texts.append(b["text"]["text"] if b["type"] == "header" else rich.markdown(b))
        out[case] = texts
    return out


# A line that names a command or a page to look at, in what a message shows: the step
# every DM ended with until 2026-12-04, and a pointer to the docs.
STEP = re.compile(r"(?m)^\s*(?:내 현황:|자세히:|점유율 계산 방법:)")
# The pieces in the code that wrote such a line into a message.
STEP_WRITERS = ("check_note(", "_step(")


class NoMessageNamesAStep(unittest.TestCase):
    """A message states facts only, a
    public record and a person's DM alike. The line every DM ended with ("내 현황:
    `usage ...`") was the same in each and read by no one; where a person stands is the
    Home tab's and `usage`'s, and what a rule is, its page's in the docs."""

    def test_no_rendered_message_has_a_step_line(self):
        cases = rendered()
        self.assertGreaterEqual(
            set(cases), {"status", "day", "weekly", "disk", "io-dm", "dm-log", "dm-log-entry"}
        )
        found = [(case, text) for case, texts in cases.items() for text in texts if STEP.search(text)]
        self.assertEqual(found, [])

    def test_no_code_writes_a_step_line(self):
        """No writer is left: neither the rules' note nor a card's step block."""
        from cluster_tools import cards, rules

        self.assertFalse(hasattr(rules, "check_note"))
        self.assertFalse(hasattr(cards, "step") or hasattr(cards, "_step"))
        users = [str(p.relative_to(ROOT)) for p in tracked("roles/*/files/**/*.py")
                 if any(w in p.read_text() for w in STEP_WRITERS)]  # fmt: skip
        self.assertEqual(users, [])


class NounPhrases(unittest.TestCase):
    def test_every_literal_is_a_noun_phrase_but_where_the_owner_kept_sentences(self):
        paths = [p for p in tracked(*SOURCES) if p.suffix in (".py", ".yml", ".yaml", ".j2")]
        self.assertGreater(len(paths), 100, "the scan reads the roles")
        self.assertEqual(offenders(paths), [])

    def test_every_allowance_is_a_kind_and_still_needed(self):
        """An allowance names one of KINDS, and its function still holds a sentence: one
        left after its sentence went would let the next slip in unseen."""
        self.assertEqual({k for k in ALLOWED.values()} - set(KINDS), set())
        stale = []
        for (rel, fn), _ in ALLOWED.items():
            texts = [t for f, _, t in literals(ROOT / rel) if f == fn]
            if not any(_flagged(t) for t in texts):
                stale.append((rel, fn))
        self.assertEqual(stale, [])

    def test_every_channel_message_reads_as_noun_phrases(self):
        found = [f"{case}: {_flagged(t)}" for case, texts in rendered().items() for t in texts if _flagged(t)]
        self.assertEqual(found, [])

    def test_every_status_messages_top_list_has_the_one_title(self):
        """One title, the people listed; the message's own title says
        what is measured."""
        from cluster_tools import cards

        titles = set()
        for texts in rendered().values():
            for t in texts:
                titles |= set(re.findall(r"\*\*((?:Top|[^*\n]*상위)[^*\n]*)\*\*", t))
        self.assertEqual(titles, {cards.TOP_TITLE})
        others = [(rel, line, text) for rel in tracked("roles/*/files/**/*.py") if BOT + "restyle.py" != str(rel.relative_to(ROOT))
                  for _, line, text in literals(rel) if re.fullmatch(r"[^\n]*상위", text) and text != cards.TOP_TITLE]  # fmt: skip
        self.assertEqual(others, [], "a top list's title is cards.TOP_TITLE, written nowhere else")

    def test_every_section_title_is_one_of_the_tables(self):
        """Every part's and group's title is "[qualifier] [subject]" with
        no count, unit or parentheses, written once in cards.TITLES (a place's list led by
        the place's name, cards.titled), or a place's own name; English admin titles aside."""
        from cluster_tools import cards

        titles = set(cards.TITLES.values())
        place = re.compile(r"\S+:/\S*")
        wrong = set()
        for case, texts in rendered().items():
            for t in texts:
                for line in t.split("\n"):
                    head = re.fullmatch(r"\*\*([^*\n]+)\*\*", line)
                    if not head or not _korean(head[1]):
                        continue
                    name = head[1]
                    lead, _, rest = name.partition(" ")
                    if name in titles or (place.fullmatch(lead) and rest in titles) or place.fullmatch(name):
                        continue
                    wrong.add(f"{case}: {name}")
        self.assertEqual(sorted(wrong), [], "a title is one of cards.TITLES")

    def test_a_sentence_or_a_clause_is_caught(self):
        """The check fails on a sentence end or a clause, and passes noun phrases."""
        for text in ("한도에 닿았습니다", "공간을 비워 주세요", "GPU 유휴가 2시간 이어지면 취소", "끝나는 날 없음",
                     "잡을 제출할 수 없다."):  # fmt: skip
            self.assertTrue(_flagged(text), text)
        for text in ("한도(10T) 도달", "어제보다 +10G", "상위 사용자", "종료일 없음", "260시간 (유휴 12%)",
                     "내 현황: `usage storage`", "화면 기준"):  # fmt: skip
            self.assertIsNone(_flagged(text), text)


if __name__ == "__main__":
    unittest.main()
