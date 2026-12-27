# Korean glossary

Everything people read from the cluster in Korean (Slack messages, DMs, the bot, the
usage and disk reports, alerts, comments, the admin docs and the user docs) uses one word
for each thing. The list is `scripts/deepops/terms_ko.yml`. Under `terms`, each entry
names:

- `use`: its one word, the same in titles and sentences, and `not`: the variants
  refused anywhere (regular expressions over a line, always phrases, so a common verb
  in its own sense passes). An entry has no second form: two names for one thing
  (`중단 노드` in headings beside `쓸 수 없는 노드` in sentences, 2026-11-27) read as a
  broken promise of one word, so the other name goes under `not`,
  and the loader refuses a `title` field;
- `title_not`: phrases refused in titles only (`하는 일` is `역할` in a table header);
- `code`: the constant code sends the word through (`usage_report.IDLE_JOB`,
  `DOWN_TITLE`), which must hold that word;
- `why`, and optionally `scope`: path prefixes the entry applies to (the bot's
  `roles/cluster_bot/`).

The last entries refuse wording rather than a name: translationese that is nearly always
wrong in these texts (`되어집니다`, `피할 수 없이`). How Korean is written here is
[korean-style.md](korean-style.md), whose table marks what the glossary refuses; a phrase
with a correct use (`~을 통해` for a route) stays in that guide and never becomes an entry.

Under `titles`, `endings` refuses a sentence ending (-다, -요, -까, -죠) at the end of a
title, and `exempt` lists files whose titles may be sentences, each with why. Today one:
the user docs' troubleshooting page, whose headings are the readers' own questions
(FAQ). Notice titles are not exempt: they are nouns (`사용 규정 변경 안내`).

A title is, by format: a Markdown heading, a bold-only line or a list item's bold lead,
a table header row, a Slack guide's `title`, `table` and `bookmark` (front matter of
`scripts/docs/site/guides/*.md`); in Python a Slack header block, a modal title, a `**bold**` lead in a
string, a form field's label, a button and a `table()` header; a Grafana dashboard's or
panel's `title`; an alert's `summary`. Code blocks hold no titles.

Each repository checks its own files at its own commit, so none waits on another's
checkout:

- deepops: `tests/slack-text/test_terms.py` (every tracked file);
- the site config: its commit hook (`scripts/deepops/config-pre-commit.sh`) runs
  `scripts/deepops/terms.py --site` over the staged tree, which also refuses the name of a
  retired command (`scripts/deepops/retired_names.py`);
- the user docs: `scripts/docs/site_facts.py` exports the list (`terms` and `titles` in
  the public `site.json`) and their own test applies it.

`scripts/deepops/terms.py` prints each offending line (with paths, just those). To change
a word, edit its entry and the texts in the same commit; the check lists every line
still using the old one.
